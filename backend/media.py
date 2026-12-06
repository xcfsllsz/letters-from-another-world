import asyncio
import base64
import binascii
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from .db import read_session, read_world, stamp
from .model import drop_bracketed_proxy_entries

PHOTO_STYLES = {
    'anime': ('日式动画电影的场景原画，赛璐璐上色，柔和的自然光，干净的色块与线条；'
              '只画环境与物品，画面里没有任何人物或人形，不出现任何文字、字幕、标牌、水印。'),
    'photo': ('第一人称视角的实拍照片，自然光，浅景深，35mm 胶片质感，'
              '画面里没有人，不出现任何文字、字幕、标牌、水印。'),
}
PHOTO_NEGATIVES = {
    'anime': ('人物, 男孩, 女孩, 人形, 人脸, 面部, 眼睛, 真人, 照片, 写实, '
              '文字, 字幕, 标牌, 水印, 拼贴, 分屏'),
    'photo': '文字, 字幕, 标牌, 水印, 人脸, 人像, 拼贴, 分屏, 证件照, 图表, 数据',
}


class MilestoneMedia:
    def __init__(self, database):
        drop_bracketed_proxy_entries()
        self.database = database
        self.root = database.path.parent / 'photos'
        self.origin = os.getenv('IMAGE_BASE_URL', '').rstrip('/')
        self.key = os.getenv('IMAGE_API_KEY', '')
        self.model = os.getenv('IMAGE_MODEL', '')
        self.limit = max(0, int(os.getenv('MAX_IMAGE_CALLS_PER_CHAPTER', '5')))
        self.daily = max(0, int(os.getenv('MAX_IMAGE_CALLS_PER_DAY', '30')))
        self.size = os.getenv('IMAGE_SIZE', '1024x1024')
        self.steps = max(1, int(os.getenv('IMAGE_STEPS', '20')))
        self.style = os.getenv('IMAGE_API_STYLE', 'openai').strip().lower()
        self.art = os.getenv('IMAGE_ART', 'anime').strip().lower()
        if self.art not in PHOTO_STYLES:
            self.art = 'anime'
        # 国内生图服务走代理反而更容易断连，默认直连；需要代理时置 1。
        default_proxy = '1' if self.style != 'siliconflow' and 'siliconflow' not in self.origin else '0'
        self.use_proxy = os.getenv('IMAGE_USE_PROXY', default_proxy).strip() == '1'
        # 生图在后台队列里跑，不阻塞世界推进，所以给模型留出比文本更长的时限。
        self.timeout = max(5, int(os.getenv('IMAGE_TIMEOUT_SECONDS', '45')))

    @property
    def configured(self):
        return bool(self.origin and self.model)

    def claim(self):
        now = datetime.now(UTC)
        with self.database.connection(write=True) as db:
            db.execute('''UPDATE image_jobs SET status='FAILED' WHERE status='RUNNING' AND started_at<?''',
                       (stamp(now - timedelta(seconds=self.timeout * 3 + 10)),))
            event = db.execute(
                '''SELECT e.* FROM event_logs e LEFT JOIN image_jobs j ON j.event_id=e.id
                   WHERE e.is_milestone=1 AND e.image_url IS NULL AND j.event_id IS NULL AND e.created_at>=?
                   ORDER BY e.id LIMIT 1''', (stamp(now - timedelta(minutes=2)),),
            ).fetchone()
            if event is None:
                return None
            count = db.execute(
                '''SELECT COUNT(*) FROM image_jobs j JOIN event_logs e ON e.id=j.event_id
                   WHERE e.session_id=? AND e.chapter_index=? AND j.status<>'SKIPPED' ''',
                (event['session_id'], event['chapter_index']),
            ).fetchone()[0]
            daily = db.execute(
                "SELECT COUNT(*) FROM image_jobs WHERE started_at>=? AND status<>'SKIPPED'",
                (stamp(now.replace(hour=0, minute=0, second=0, microsecond=0)),),
            ).fetchone()[0]
            exhausted = count >= self.limit or daily >= self.daily
            db.execute('INSERT INTO image_jobs VALUES (?,?,?)',
                       (event['id'], 'SKIPPED' if exhausted else 'RUNNING', stamp(now)))
            if exhausted:
                return None
            config, _ = read_world(db, read_session(db, event['session_id']))
        detail = json.loads(event['event_detail_json'] or '{}')
        location = next((place.name for place in config.locations if place.id == detail.get('location_id')), config.world_meta.name)
        facts = {'地点': location, '行动': event['reason'], '结果': event['outcome'],
                 '奇遇': [entry['name'] for entry in detail.get('events', [])],
                 '终章': detail.get('ending'), '世界': config.world_meta.world_summary}
        return event['id'], event['session_id'], facts, config.character_init.appearance_anchor

    async def dispatch(self):
        if not self.configured:
            return
        slot = self.claim()
        if not slot:
            return
        event_id, sid, facts, appearance = slot
        image = await self.generate(facts, appearance)
        if image and not self.database.url:
            self.root.mkdir(parents=True, exist_ok=True)
            target = self.root / f'{event_id}.{image[0]}'
            target.write_bytes(image[1])
        with self.database.connection(write=True) as db:
            db.execute('UPDATE image_jobs SET status=? WHERE event_id=?', ('READY' if image else 'FAILED', event_id))
            if image:
                if self.database.url:
                    db.execute('INSERT INTO event_photos (event_id,extension,content) VALUES (?,?,?)',
                               (event_id, image[0], image[1]))
                url = f'/api/session/{sid}/media/{event_id}'
                db.execute('UPDATE event_logs SET image_url=? WHERE id=? AND session_id=?', (url, event_id, sid))
                db.execute('UPDATE chat_messages SET image_url=? WHERE session_id=? AND related_event_id=? AND message_kind IN (?,?)',
                           (url, sid, event_id, 'report', 'ending'))

    def build_prompt(self, facts):
        """把已经落盘的事件事实写成一句场景描述。
        直接把 JSON 丢给模型会得到一张"文字表格"照片：模型会把键值当文字画出来。"""
        scene = '，'.join(part for part in (facts['地点'], *facts['奇遇']) if part)
        world = facts.get('世界') or ''
        world = f'世界设定：{world.rstrip("。")}。' if world else ''
        # 动画画风里写「站在…」很容易被画成一个人物特写，改用无人场景的说法。
        framing = f'站在{scene}' if self.art == 'photo' else f'{scene} 的无人场景'
        return f'{world}画面：{framing}。{PHOTO_STYLES[self.art]}'

    async def generate(self, facts, appearance):
        prompt = self.build_prompt(facts)
        headers = {'Authorization': f'Bearer {self.key}'} if self.key else {}
        payload = {'model': self.model, 'prompt': prompt, 'n': 1}
        if self.style == 'siliconflow' or 'siliconflow' in self.origin:
            # 硅基流动用 image_size，并且直接返回一小时有效的图片 URL。
            # 关掉平台水印保持画面干净；界面上每张图都带「AI 生成示意图」标注。
            payload['image_size'] = self.size
            payload['num_inference_steps'] = self.steps
            payload['negative_prompt'] = PHOTO_NEGATIVES[self.art]
            headers['X-Enable-Watermark'] = '0'
        else:
            payload.update(size=self.size, response_format='b64_json')
        for attempt in range(3):
            try:
                async with asyncio.timeout(self.timeout), httpx.AsyncClient(
                        timeout=self.timeout, trust_env=self.use_proxy) as client:
                    response = await client.post(self.origin + '/images/generations', headers=headers, json=payload)
                    response.raise_for_status()
                    image = await self.read_image(client, response.json())
                break
            except (httpx.ConnectError, httpx.ConnectTimeout):
                # 连不上说明请求没到服务端，重试不会重复计费。
                if attempt == 2:
                    return None
                image = None
            except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError, KeyError, IndexError, binascii.Error):
                return None
        if image is None:
            return None
        if image.startswith(b'\x89PNG\r\n\x1a\n'):
            return 'png', image
        if image.startswith(b'\xff\xd8\xff'):
            return 'jpg', image
        return None

    async def read_image(self, client, body):
        """兼容两种回包：data[0].b64_json（OpenAI 风格）与 images[0].url（硅基流动）。"""
        entries = body.get('data') or body.get('images') or []
        if not entries:
            return None
        entry = entries[0]
        if isinstance(entry.get('b64_json'), str):
            data = entry['b64_json']
            return base64.b64decode(data, validate=True) if len(data) <= 10_000_000 else None
        if isinstance(entry.get('url'), str):
            async with client.stream('GET', entry['url']) as download:
                download.raise_for_status()
                chunks, size = [], 0
                async for chunk in download.aiter_bytes():
                    size += len(chunk)
                    if size > 12_000_000:
                        return None
                    chunks.append(chunk)
            return b''.join(chunks)
        return None

    def file(self, event_id):
        return next((path for path in self.root.glob(f'{event_id}.*') if path.suffix in ('.jpg', '.png')), None)
