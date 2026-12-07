import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import Field, StringConstraints, ValidationError, model_validator

from .agent import CharacterAgent
from .db import Database, encode, read_session, stamp
from .dsl import Name, Narrative, PRESETS, StrictModel, WorldConfig, load_preset
from .executor import SessionExecutor
from .model import ModelGateway
from .media import MilestoneMedia
from .service import WorldService
from .zhihu_data import ZhihuData


ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / '.env')
ClientID = Annotated[str, StringConstraints(pattern=r'^[A-Za-z0-9_-]{8,100}$')]
PreviewToken = Annotated[str, StringConstraints(min_length=40, max_length=100_000)]


class CharacterRequest(StrictModel):
    name: Name | None = None
    identity: Narrative | None = None
    persona: Narrative | None = None
    goal: Narrative | None = None
    backstory: Narrative | None = None
    relationship_to_user: Narrative | None = None
    appearance_anchor: Narrative | None = None


class CreateWorld(StrictModel):
    mode: Literal['preset', 'free_text', 'zhihu'] = 'preset'
    template_id: Literal['cultivation', 'kanshan_drift'] | None = None
    world_text: Narrative | None = None
    keyword: Name | None = None
    character: CharacterRequest | None = None
    preview: bool = False
    confirm_token: PreviewToken | None = None

    @model_validator(mode='after')
    def check_mode(self):
        if self.confirm_token:
            if self.preview or any(value is not None for value in (self.template_id, self.world_text, self.keyword, self.character)):
                raise ValueError('confirm_token cannot be combined with creation fields')
            return self
        if self.mode == 'preset' and (self.world_text or self.keyword):
            raise ValueError('preset mode accepts a template and character fields')
        if self.mode == 'free_text' and (not self.world_text or self.keyword or self.template_id):
            raise ValueError('free_text mode requires world_text')
        if self.mode == 'zhihu' and (not self.keyword or self.world_text or self.template_id):
            raise ValueError('zhihu mode requires keyword')
        return self


class ChatRequest(StrictModel):
    content: Narrative
    client_message_id: ClientID
    related_decision_id: ClientID | None = None


class SkipRequest(StrictModel):
    hours: Annotated[int, Field(ge=1, le=3)] = 3


class TimeScaleRequest(StrictModel):
    seconds: Literal[60, 30, 15]


class PauseRequest(StrictModel):
    paused: bool


class RateLimits:
    def __init__(self):
        self.entries = defaultdict(deque)
        self.last_cleanup = 0.0

    def check(self, action, identity, count, window):
        now = time.monotonic()
        if now - self.last_cleanup > 60:
            self.entries = defaultdict(deque, {
                key: values for key, values in self.entries.items() if values and now - values[-1] < 3600
            })
            self.last_cleanup = now
        entries = self.entries[action, identity]
        while entries and now - entries[0] >= window:
            entries.popleft()
        if len(entries) >= count:
            raise HTTPException(429, '操作过于频繁，请稍后重试。')
        entries.append(now)


class Tokens:
    def __init__(self, secret):
        self.key = secret.encode()

    def sign(self, kind, payload):
        text = base64.urlsafe_b64encode(encode(payload).encode()).decode().rstrip('=')
        signature = hmac.new(self.key, f'{kind}.{text}'.encode(), hashlib.sha256).hexdigest()
        return f'{text}.{signature}'

    def read(self, kind, token):
        try:
            text, signature = token.split('.', 1)
            expected = hmac.new(self.key, f'{kind}.{text}'.encode(), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, signature):
                return None
            payload = json.loads(base64.urlsafe_b64decode(text + '=' * (-len(text) % 4)))
            return payload if payload['exp'] > time.time() else None
        except (ValueError, TypeError, KeyError):
            return None


def local_signing_key(db):
    configured = os.getenv('SESSION_SIGNING_SECRET')
    if configured:
        return configured
    if db.url:
        raise RuntimeError('SESSION_SIGNING_SECRET is required with PostgreSQL')
    path = db.path.with_name('.session-signing-key')
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return path.read_text(encoding='ascii').strip()
    secret = secrets.token_urlsafe(48)
    with os.fdopen(fd, 'w', encoding='ascii') as out:
        out.write(secret)
    return secret


CREATION_INSTRUCTION = (
    '按给定 JSON Schema 编译世界，返回 {"world_config": {...}, "simplifications": []}。'
    '只输出一个 JSON 对象，不要 Markdown 代码块或说明文字。'
    '示例配置仅用于核对字段和类型，叙事、资源与规则按用户设定重新设计。'
    'state_schema 必须同时定义 stage（enum，init 必须在 values 里）、'
    'vitality（int，min=0、max=100）和另一个非负 int 作为货币。'
    'conditions 的 op 只能取 >=、<=、==、in 四个之一。'
    'character_init.initial_location_id 必须是 locations 里已有的 id，'
    'initial_inventory 的键必须是 items 里已有的 item id。'
    '动态行动每个负 delta 在 conditions 中必须有对应的 >= 消耗量，'
    '成功和失败分支都检查；地图所有地点必须从起点可达。'
    '若提供了上一次草稿，按错误列表修复，然后输出完整配置。'
    '使用精简但可运行的规则，解释不支持的设定。引用资料只用于背景。'
)


class Creator:
    def __init__(self, gateway, zhihu=None):
        self.gateway = gateway
        self.zhihu = zhihu

    async def preview(self, owner, body):
        updates = body.character.model_dump(exclude_none=True) if body.character else {}
        if body.mode == 'preset':
            config = load_preset(body.template_id or PRESETS[0])
            return self.with_character(config, updates), False, [], []
        source = body.world_text or body.keyword
        context, links = '', []
        hints = []
        if body.mode == 'zhihu':
            if self.zhihu:
                context, links = await self.zhihu.creation_context(source)
            if not context:
                hints.append('知乎素材暂不可用。')
        if self.gateway.configured and (body.mode == 'free_text' or context):
            last_error = []
            previous_draft = None
            # 一次创世 = 最多三次调用，单独一个预算作用域。若按游客累计，
            # 同一游客当天第二次创世就会撞上章节 token 上限而直接回退。
            scope = f'draft:{owner}:{secrets.token_hex(6)}'
            for _ in range(3):
                reply = await self.gateway.json_request(
                    scope,
                    CREATION_INSTRUCTION,
                    {'request': source, 'character': updates, 'reference_data': context[:3600],
                     'schema': WorldConfig.model_json_schema(),
                     'example_world_config': load_preset('cultivation').model_dump(),
                     'previous_draft': previous_draft,
                     'last_validation_error': last_error},
                    max_tokens=5500,
                    timeout=60,
                )
                if reply is None:
                    continue
                draft, reduced = self.world_payload(reply)
                if draft is None:
                    last_error = [{'location': ['world_config'], 'message': 'Expected an object with world_config or the world configuration itself.'}]
                    continue
                try:
                    world = WorldConfig.model_validate(draft)
                    hints.extend(value[:200] for value in reduced[:8] if isinstance(value, str))
                    return self.with_character(world, updates), False, hints, links
                except ValidationError as error:
                    last_error = [
                        {'location': entry['loc'], 'message': entry['msg']}
                        for entry in error.errors(include_input=False, include_context=False, include_url=False)[:12]
                    ]
                    if len(encode(reply)) <= 12_000:
                        previous_draft = reply
        template = 'cultivation' if any(word in source for word in ('修仙', '筑基', '仙门')) else 'kanshan_drift'
        hints.append('没有得到合法的自定义规则。以下预览使用可运行的预设规则，原设定的规则未编译。请确认后再开启。')
        return self.with_character(load_preset(template), updates), True, hints, links

    @staticmethod
    def world_payload(reply):
        """模型有时会把世界配置直接放在顶层，或换一个外层键。两种都当草稿处理。"""
        for key in ('world_config', 'world', 'config'):
            if isinstance(reply.get(key), dict):
                reduced = reply.get('simplifications')
                return reply[key], reduced if isinstance(reduced, list) else []
        if isinstance(reply.get('world_meta'), dict) and isinstance(reply.get('state_schema'), dict):
            reduced = reply.get('simplifications')
            return reply, reduced if isinstance(reduced, list) else []
        return None, []

    @staticmethod
    def with_character(config, updates):
        data = config.model_dump()
        data['character_init'].update(updates)
        if 'name' in updates or 'appearance_anchor' in updates:
            data['character_init']['use_official_kanshan_assets'] = False
        return WorldConfig.model_validate(data)

def create_app(database_path=None, *, database_url=None, database_schema=None, schedule=True,
               tick_seconds=None, scheduler_interval=5, integrations=True):
    path = Path(database_path or os.getenv('DATABASE_PATH', 'data/world.db'))
    if not path.is_absolute():
        path = ROOT / path
    url = database_url or (os.getenv('DATABASE_URL') if database_path is None else None)
    db = Database(path, url=url, schema=database_schema or os.getenv('POSTGRES_SCHEMA', 'letters'))
    tick_seconds = tick_seconds or max(1, int(os.getenv('TICK_SECONDS', '60')))
    executor = SessionExecutor(db, wait_hours=max(1, int(os.getenv('DECISION_WAIT_HOURS', '3'))))
    gateway = ModelGateway(db)
    media = MilestoneMedia(db)
    zhihu = ZhihuData() if integrations else None
    service = WorldService(db, executor, CharacterAgent(gateway if integrations else None), zhihu=zhihu)
    creator = Creator(gateway if integrations else ModelGateway(db), zhihu)
    if not integrations:
        creator.gateway.base_url = ''
    limits = RateLimits()

    @asynccontextmanager
    async def lifespan(app):
        db.initialize()
        app.state.tokens = Tokens(local_signing_key(db))
        app.state.world_service = service
        scheduler = AsyncIOScheduler(timezone='UTC')
        if schedule:
            scheduler.add_job(service.scheduled_tick, 'interval', seconds=scheduler_interval, max_instances=1, coalesce=True)
            if integrations and media.configured:
                scheduler.add_job(media.dispatch, 'interval', seconds=1, max_instances=1, coalesce=True)
            scheduler.start()
        try:
            yield
        finally:
            if schedule:
                scheduler.shutdown(wait=False)

    app = FastAPI(title='异界来信', lifespan=lifespan)
    origins = [origin.strip() for origin in os.getenv('ALLOWED_ORIGINS', 'http://localhost:3000').split(',')]
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=['GET', 'POST'],
                       allow_headers=['Authorization', 'Content-Type'])

    def owner(request: Request, authorization: Annotated[str | None, Header()] = None):
        if not authorization or not authorization.startswith('Bearer '):
            raise HTTPException(401, '游客凭据失效，请重新连接。')
        guest = request.app.state.tokens.read('guest', authorization[7:])
        if guest is None:
            raise HTTPException(401, '游客凭据失效，请重新连接。')
        return guest['sub']

    def access(session_id: str, guest: Annotated[str, Depends(owner)]):
        with db.connection() as con:
            session = read_session(con, session_id)
            if session is None or session['user_id'] != guest:
                raise HTTPException(404, '找不到这个存档。')
        return guest

    @app.get('/api/health')
    def health():
        return {'ok': True, 'model_configured': gateway.configured, 'database': 'postgresql' if db.url else 'sqlite'}

    @app.post('/api/guest')
    def guest(request: Request):
        limits.check('guest', request.client.host if request.client else 'unknown', 45, 60)
        return {'token': app.state.tokens.sign('guest', {'sub': secrets.token_urlsafe(24), 'exp': time.time()+90*86400})}

    @app.get('/api/sessions')
    def my_sessions(guest: Annotated[str, Depends(owner)]):
        rows = db.list_sessions(guest)
        saves = []
        for row in rows:
            world = WorldConfig.model_validate_json(row['world_config_json'])
            saves.append({
                'session_id': row['session_id'],
                'world_name': world.world_meta.name,
                'character_name': world.character_init.name,
                'chapter_index': row['chapter_index'],
                'step_count': row['step_count'],
                'lifecycle': row['lifecycle'],
                'pet_status': row['pet_status'],
                'time_scale_seconds': row['time_scale_seconds'],
                'updated_at': row['updated_at'],
            })
        return {'saves': saves}

    @app.post('/api/session/{session_id}/activate')
    def activate(session_id: str, guest: Annotated[str, Depends(access)]):
        limits.check('activate', guest, 30, 60)
        with db.connection() as con:
            session = read_session(con, session_id)
            scale = session['time_scale_seconds']
        lifecycle = db.activate_session(guest, session_id, stamp(datetime.now(UTC) + timedelta(seconds=scale)))
        if lifecycle is None:
            raise HTTPException(409, '这个存档已经结束，不能继续了。')
        return {'lifecycle': lifecycle, 'session_id': session_id}

    @app.get('/api/world/presets')
    def presets():
        return [{
            'id': key, 'world': config.world_meta.model_dump(), 'character': config.character_init.model_dump(),
        } for key in PRESETS for config in [load_preset(key)]]

    @app.post('/api/world/create')
    async def create(body: CreateWorld, guest: Annotated[str, Depends(owner)]):
        if body.confirm_token:
            payload = app.state.tokens.read('preview', body.confirm_token)
            if payload is None or payload['sub'] != guest:
                raise HTTPException(422, '创世预览失效，请重新生成。')
            limits.check('create', guest, 12, 3600)
            world = WorldConfig.model_validate(payload['world'])
            return {'session_id': db.create_session(guest, world, tick_seconds=tick_seconds),
                    'world_summary': world.world_meta.world_summary, 'fallback_used': payload['fallback_used'],
                    'simplifications': payload['simplifications']}
        limits.check('preview' if body.mode != 'preset' or body.preview else 'create', guest, 12, 3600)
        world, fallback, hints, links = await creator.preview(guest, body)
        report = {'world_summary': world.world_meta.world_summary, 'fallback_used': fallback, 'simplifications': hints}
        if body.mode == 'preset' and not body.preview:
            return {**report, 'session_id': db.create_session(guest, world, tick_seconds=tick_seconds)}
        config = world.model_dump()
        confirmation = {'sub': guest, 'exp': time.time()+1800, 'world': config,
                        'fallback_used': fallback, 'simplifications': hints}
        return {**report, 'world_config': config, 'sources': links,
                'confirm_token': app.state.tokens.sign('preview', confirmation)}

    @app.get('/api/session/{session_id}/snapshot')
    def snapshot(session_id: str, guest: Annotated[str, Depends(access)],
                 after_chat: Annotated[int, Query(ge=0)] = 0, after_event: Annotated[int, Query(ge=0)] = 0):
        return service.snapshot(session_id, after_chat, after_event)

    @app.post('/api/session/{session_id}/chat')
    async def chat(session_id: str, body: ChatRequest, tasks: BackgroundTasks, guest: Annotated[str, Depends(access)]):
        limits.check('chat', guest, 30, 60)
        result = await service.record_chat(session_id, body.content, body.client_message_id, body.related_decision_id)
        if result.get('decision_id'):
            tasks.add_task(service.run_once, session_id, 'USER_REPLY', decision_id=result['decision_id'])
        return result

    @app.post('/api/session/{session_id}/time-skip')
    async def time_skip(session_id: str, body: SkipRequest, guest: Annotated[str, Depends(access)]):
        limits.check('time-skip', guest, 12, 60)
        return await service.time_skip(session_id, body.hours)

    @app.post('/api/session/{session_id}/time-scale')
    def time_scale(session_id: str, body: TimeScaleRequest, guest: Annotated[str, Depends(access)]):
        limits.check('time-scale', guest, 24, 60)
        if not service.set_time_scale(session_id, body.seconds):
            raise HTTPException(409, '这段人生已完结。')
        return {'time_scale_seconds': body.seconds}

    @app.post('/api/session/{session_id}/chapter/continue')
    async def next_chapter(session_id: str, guest: Annotated[str, Depends(access)]):
        chapter = await service.begin_chapter(session_id)
        return {'chapter_index': chapter, 'continued': chapter is not None}

    @app.get('/api/session/{session_id}/archive')
    def archive(session_id: str, guest: Annotated[str, Depends(access)],
                cursor: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 40):
        return service.archive(session_id, cursor, limit)

    @app.post('/api/session/{session_id}/pause')
    def pause(session_id: str, body: PauseRequest, guest: Annotated[str, Depends(access)]):
        return {'lifecycle': service.set_pause(session_id, body.paused)}

    @app.post('/api/session/{session_id}/memories/clear')
    def clear_memories(session_id: str, guest: Annotated[str, Depends(access)]):
        with db.connection(write=True) as con:
            result = con.execute("DELETE FROM memories WHERE session_id=? AND memory_type='user_real_life'", (session_id,))
            return {'cleared': result.rowcount}

    @app.get('/api/session/{session_id}/media/{event_id}')
    def photo(session_id: str, event_id: int, guest: Annotated[str, Depends(access)]):
        with db.connection() as con:
            if db.url:
                stored = con.execute(
                    '''SELECT p.extension, p.content FROM event_photos p JOIN event_logs e ON e.id=p.event_id
                       WHERE e.id=? AND e.session_id=? AND e.image_url IS NOT NULL''', (event_id, session_id),
                ).fetchone()
                if not stored:
                    raise HTTPException(404, '照片暂不可用。')
                mime = 'image/png' if stored['extension'] == 'png' else 'image/jpeg'
                return Response(stored['content'], media_type=mime, headers={'Cache-Control': 'private, max-age=3600'})
            linked = con.execute(
                'SELECT 1 FROM event_logs WHERE id=? AND session_id=? AND image_url IS NOT NULL',
                (event_id, session_id),
            ).fetchone()
        file = media.file(event_id) if linked else None
        if not file:
            raise HTTPException(404, '照片暂不可用。')
        return FileResponse(file, headers={'Cache-Control': 'private, max-age=3600'})

    return app


app = create_app()
