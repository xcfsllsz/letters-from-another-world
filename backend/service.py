import asyncio
import json
import re
import secrets
from datetime import UTC, datetime, timedelta

from .db import add_message, pending_decision, read_session, read_world, stamp
from .engine import WorldEngine
from .executor import Claim


TRANSFER_CLAIM = re.compile(r'(?:转了|转给|给你转|已到账|直接改|凭空加).{0,20}\d', re.IGNORECASE)
REAL_LIFE = re.compile(r'(?:我|今天|明天|下周|刚才).{0,55}(?:答辩|考试|加班|面试|上课|比赛|开会|交作业|提交|生病)')
BOUNDARY_REPLY = '文字我收到了，但我这边的账本没有这笔入账。我得用手上的钱做决定。'
# 括号或星号包起来的动作、神态旁白，读起来像舞台剧，不是微信聊天。
STAGE_DIRECTION = re.compile(r'（[^（）]{0,40}）|\([^()]{0,40}\)|\*{1,2}[^*\n]{1,40}\*{1,2}')
CHAT_STYLE = (
    '你是这个世界里的角色，正和用户隔着世界通信。像微信聊天那样口语、带具体细节，'
    '只用中文，不夹英文单词。不用括号或星号写动作、神态、舞台说明，不用列表和书面语。'
    '先直接回应 user_message 这句话的意思：对方在问你，第一句就给出态度或答案；对方在说一件事，先接住那件事。'
    '只谈对方提到的事和你在世界里真实经历的事；channel_news 是收信台转来的外部消息，不是你经历过的，也不是你说过的话。'
    '不要主动把话题拉回 recent_letters 里的旧事，除非对方先提起。'
    '不要声称对方说过他没写过的话，也不要附和对方没表达过的观点；看不懂就直说没看明白。'
    '不要重复 recent_letters 里出现过的句子，也不要和 avoid_openings 用同样的开头。'
    '不要编造没有发生的行动或数值变化，不要提到规则、模型或提示词。只返回 JSON：{"letter": "..."}。'
)
LENGTH_DIRECTIVES = {
    'short': '这一封要很短：只回一句，十来个字，像「嗯，知道了」那种。',
    'normal': '这一封一到三句，别铺开写。',
    'longer': '这一封可以三四句，讲一件具体的小事。',
}
LENGTH_HINTS = ('short', 'normal', 'normal', 'normal', 'longer')
SHARE_STYLE = (
    '你是这个世界里的角色，刚经历了一件具体的事，想主动写给用户看。'
    '像微信里顺手分享那样，一两句话，说清你当时看到或做了什么、心里怎么想，'
    '不要用「刚才的经历」「本次行动」这类播报口吻，不要罗列数值和规则；'
    '只用中文，不夹英文单词，不用括号或星号写动作旁白。只返回 JSON：{"letter": "..."}。'
)
CHAPTER_STYLE = (
    '你是这个世界里的角色，新的一章刚开始。用一两句陈述自己此刻在哪里、打算做什么，'
    '像随手记下的一句日子；不要提问，不要总结上一章，不要罗列数值和规则，'
    '不要用「本次行动」这类播报口吻；只用中文，不夹英文单词，不用括号或星号写动作旁白。'
    '只返回 JSON：{"letter": "..."}。'
)
# 对方只丢来几个字时，模型很容易顺着「你说的那个」编出一个自己没听过的说法。
TERSE_CHARS = 4
TERSE_HINT = (
    '对方只写了几个字，可能是在答你上一句，也可能没说完：能对上就直接接，'
    '对不上就请他补一句；不要附和，不要猜他指的是什么。'
)
CLARIFY_LETTER = '你这条我没看明白，是想说什么？'
AGREEMENT_ECHO = re.compile(
    r'(你说的(那个|也对|是|有道理|没错)|你说得对|你说得没错|确实如此|我记下了|我明白你的意思|也有这种可能)'
)


def is_terse(text):
    """只有几个字、说不清一件事：当成可能没说完的半句。"""
    compact = re.sub(r'[^\w\u4e00-\u9fff]', '', text or '')
    return len(compact) <= TERSE_CHARS


def share_instruction(asks):
    ending = '可以在末尾顺口问一句。' if asks else '这一封不要出现问句。'
    return SHARE_STYLE + ending


def chat_instruction(length_hint, asks):
    ending = ('这一封必须在末尾反问一件具体的小事。' if asks
              else '这一封整封不要出现问句，用陈述句收尾。')
    return CHAT_STYLE + LENGTH_DIRECTIVES[length_hint] + ending


def ends_with_question(text):
    tail = text.rstrip()
    return tail.endswith(('？', '?')) or tail.endswith(('吗', '呢'))


def strip_trailing_question(text):
    """去掉末尾那个问句，保留前面的陈述。整句都是问句时返回空串。"""
    parts = [part for part in re.split(r'(?<=[？?])', text) if part.strip()]
    if len(parts) <= 1:
        return ''
    return ''.join(parts[:-1]).strip()


def drop_trailing_question(text):
    """整封去掉结尾的问句，前面的陈述照留；只剩问句时返回空串。"""
    sentences = [part for part in re.split(r'(?<=[。！？!?])', text) if part.strip()]
    while sentences and ends_with_question(sentences[-1].rstrip()):
        sentences.pop()
    return ''.join(sentences).strip()


def first_sentence(text):
    """short 档只留第一句，避免模型把短回复又写成一段。"""
    parts = [part for part in re.split(r'(?<=[。！？!?])', text) if part.strip()]
    return parts[0].strip() if parts else text.strip()


def silence_minutes(history):
    if not history:
        return None
    try:
        last = datetime.fromisoformat(history[-1]['created_at'])
    except (KeyError, TypeError, ValueError):
        return None
    gap = (datetime.now(UTC) - last).total_seconds() / 60
    return int(gap) if gap >= 45 else None


class WorldService:
    def __init__(self, database, executor, agent, *, zhihu=None):
        self.database, self.executor, self.agent = database, executor, agent
        self.zhihu = zhihu

    async def run_once(self, sid, trigger='TICK', **args):
        claim = self.executor.claim(sid, trigger, **args)
        if not isinstance(claim, Claim):
            return {'status': claim}
        with self.database.connection() as db:
            chapter = read_session(db, sid)['chapter_index']
        choice, fallback = await self.agent.decide(claim, chapter)
        model = getattr(self.agent, 'model', None)
        # 有模型时把见闻交给模型写成主动分享，没模型就沿用事务里的模板播报。
        defer = bool(model and model.configured)
        settled = self.executor.commit(claim, choice, agent_fallback=fallback, defer_report=defer)
        if defer and settled.get('report'):
            await self.announce(sid, settled['report'])
        if settled.get('event_id') and self.zhihu:
            await self.attach_zhihu_story(sid, settled['event_id'])
        return settled

    async def announce(self, sid, report):
        """发一条见闻。结局信保持模板，避免改写已经定稿的收尾。"""
        letter = report['template']
        model = getattr(self.agent, 'model', None)
        if model and model.configured and report['kind'] != 'ending':
            with self.database.connection() as db:
                session = read_session(db, sid)
                config, state = read_world(db, session)
                recent = [row['content'] for row in db.execute(
                    """SELECT content FROM chat_messages WHERE session_id=? AND sender='character'
                       AND message_kind != 'zhihu_context' ORDER BY id DESC LIMIT 2""",
                    (sid,),
                )]
            asks = not any(ends_with_question(letter) for letter in recent)
            reply = await model.json_request(
                f'share:{sid}:{session["chapter_index"]}',
                share_instruction(asks),
                {'character': config.character_init.model_dump(exclude={'initial_inventory'}),
                 'location': WorldEngine(config).locations[state.location_id].name,
                 'attributes': state.attributes, 'what_happened': report['moment'],
                 'outcome': report['outcome'], 'follow_up_topic': report['follow_up']},
                max_tokens=260, timeout=20, temperature=1.0,
            )
            written = self.humanize((reply or {}).get('letter'))
            if len(written) >= 4:
                letter = written
        with self.database.connection(write=True) as db:
            add_message(db, sid, 'character', letter,
                        kind='ending' if report['kind'] == 'ending' else 'report',
                        event_id=report['event_id'])

    async def attach_zhihu_story(self, sid, event_id):
        with self.database.connection() as db:
            log = db.execute('SELECT event_detail_json FROM event_logs WHERE session_id=? AND id=?',
                             (sid, event_id)).fetchone()
            already_shared = db.execute(
                """SELECT 1 FROM chat_messages WHERE session_id=? AND message_kind='zhihu_context' LIMIT 1""",
                (sid,),
            ).fetchone()
        if already_shared or not log or not json.loads(log[0] or '{}').get('events'):
            return
        link = await self.zhihu.hot_story()
        if link:
            title, url = link
            with self.database.connection(write=True) as db:
                exists = db.execute(
                    "SELECT 1 FROM chat_messages WHERE session_id=? AND message_kind='zhihu_context'", (sid,)
                ).fetchone()
                if not exists:
                    add_message(db, sid, 'character', f'异界收信台还转来一条你们那边的知乎热榜：{title}\n{url}',
                                kind='zhihu_context', event_id=event_id)

    async def scheduled_tick(self):
        self.executor.recover()
        now = stamp(self.executor.clock())
        with self.database.connection() as db:
            due = db.execute(
                """SELECT s.session_id FROM sessions s
                   LEFT JOIN pending_decisions p ON p.session_id=s.session_id AND p.status IN ('PENDING','RESOLVING')
                   WHERE s.lifecycle='ACTIVE' AND s.active_execution_id IS NULL
                     AND COALESCE(p.deadline_at,s.next_tick_at)<=?
                   ORDER BY COALESCE(p.deadline_at,s.next_tick_at) LIMIT 8""", (now,),
            ).fetchall()
        async with asyncio.TaskGroup() as workers:
            for row in due:
                workers.create_task(self.run_once(row[0]))

    async def time_skip(self, sid, hours):
        with self.database.connection() as db:
            pending_before = pending_decision(db, sid)
            before = read_world(db, read_session(db, sid))[1].virtual_hour
        results = []
        if pending_before:
            results.append(await self.run_once(sid, 'DEMO_SKIP', hours=hours))
        else:
            for _ in range(hours):
                results.append(await self.run_once(sid, 'DEMO_SKIP'))
                with self.database.connection() as db:
                    waiting = pending_decision(db, sid)
                if results[-1]['status'] != 'APPROVED' or waiting or results[-1]['lifecycle'] != 'ACTIVE':
                    break
        with self.database.connection() as db:
            after = read_world(db, read_session(db, sid))[1].virtual_hour
        return {'status': results[-1]['status'], 'actual_hours': after - before, 'executions': results}

    async def record_chat(self, sid, content, client_id, related_decision_id):
        now = self.executor.clock()
        with self.database.connection(write=True) as db:
            previous = db.execute(
                'SELECT id FROM chat_messages WHERE session_id=? AND client_message_id=?', (sid, client_id),
            ).fetchone()
            if previous:
                return {'message_id': previous['id'], 'duplicate': True}
            pending = pending_decision(db, sid)
            decision_id = pending['decision_id'] if pending else None
            active_advice = decision_id and pending['deadline_at'] > stamp(now) and related_decision_id in (None, decision_id)
            message_id = add_message(db, sid, 'user', content, kind='advice' if active_advice else 'chat',
                                     decision_id=decision_id if active_advice else None, client_id=client_id, now=now)
            boundary = bool(TRANSFER_CLAIM.search(content))
            remembered = not boundary and bool(REAL_LIFE.search(content))
            if boundary:
                session = read_session(db, sid)
                _, state = read_world(db, session)
                db.execute(
                    '''INSERT INTO event_logs(session_id,virtual_time,action_id,actor,adjudication_result,
                           reason,state_diff_json,outcome,rng_step_before,rng_step_after,state_version_before,
                           state_version_after,chapter_index,created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (sid, f'Day {state.virtual_hour // 24 + 1} · {state.virtual_hour % 24:02d}:00',
                     'BOUNDARY_GUARD', 'user_cheat_attempt', 'NOT_APPLICABLE', '聊天声明不能更改客观余额',
                     '{}', 'NOT_APPLICABLE', state.rng_step, state.rng_step, session['state_version'],
                     session['state_version'], session['chapter_index'], stamp(now)),
                )
            elif remembered:
                db.execute("INSERT INTO memories(session_id,memory_type,summary) VALUES (?,'user_real_life',?)",
                           (sid, content[:220]))
        if active_advice or boundary:
            if boundary:
                self.append_letter(sid, BOUNDARY_REPLY)
            return {'message_id': message_id, 'duplicate': False, 'decision_id': decision_id if active_advice else None}
        self.append_letter(sid, await self.compose_letter(sid, content, remembered))
        return {'message_id': message_id, 'duplicate': False, 'decision_id': None}

    def append_letter(self, sid, content):
        with self.database.connection(write=True) as db:
            add_message(db, sid, 'character', content)

    async def begin_chapter(self, sid):
        """开启下一章。开场只说自己的近况，不再问「上次说到哪里来着」。"""
        chapter = self.executor.next_chapter(sid)
        if chapter is None:
            return None
        with self.database.connection() as db:
            session = read_session(db, sid)
            config, state = read_world(db, session)
        engine = WorldEngine(config)
        place = engine.locations[state.location_id].name
        letter = f'第{chapter}章开始了。我还在{place}。'
        model = getattr(self.agent, 'model', None)
        if model is not None and model.configured:
            reply = await model.json_request(
                f'chapter:{sid}:{chapter}', CHAPTER_STYLE,
                {'character': config.character_init.model_dump(exclude={'initial_inventory'}),
                 'location': place, 'attributes': state.attributes, 'inventory': state.inventory,
                 'chapter': chapter, 'stage': state.attributes.get('stage')},
                max_tokens=220, timeout=20, temperature=0.9,
            )
            written = self.humanize((reply or {}).get('letter'))
            written = drop_trailing_question(written)
            if len(written) >= 4:
                letter = written
        self.append_letter(sid, letter)
        return chapter

    async def compose_letter(self, sid, content, remembered):
        """普通来信的回信。模型可用时由模型写，不可用或超时则用不重复的规则回信。"""
        with self.database.connection() as db:
            session = read_session(db, sid)
            config, state = read_world(db, session)
            history = [dict(row) for row in db.execute(
                '''SELECT sender, content, message_kind, created_at FROM chat_messages WHERE session_id=?
                   ORDER BY id DESC LIMIT 8''', (sid,),
            )][::-1]
            news = db.execute(
                """SELECT content FROM chat_messages WHERE session_id=? AND message_kind='zhihu_context'
                   ORDER BY id DESC LIMIT 1""", (sid,),
            ).fetchone()
        engine = WorldEngine(config)
        place = engine.locations[state.location_id].name
        # 收信台转来的外部消息不是角色的发言：不进 recent_letters，也不参与「最近问过什么」的判断。
        letters = [
            row['content'] for row in history
            if row['sender'] == 'character' and row['message_kind'] != 'zhihu_context'
        ]
        anchor = letters[-1] if letters else None
        answer_first = bool(anchor and ends_with_question(anchor))
        terse = is_terse(content)
        asked_recently = any(ends_with_question(letter) for letter in letters[-2:])
        # 大约三分之一的时候主动反问；绝不连着两封都问，其余用陈述句收尾。
        asks = not asked_recently and secrets.randbelow(100) < 35
        length_hint = LENGTH_HINTS[secrets.randbelow(len(LENGTH_HINTS))]
        # 对方在等他答上一封信、或者只回了几个字时，不要被逼成一句敷衍。
        if answer_first or len(content.strip()) <= 8:
            length_hint = 'normal'
        silence = silence_minutes(history)
        model = getattr(self.agent, 'model', None)
        if model is not None and model.configured:
            reply = await model.json_request(
                f'chat:{sid}:{session["chapter_index"]}',
                chat_instruction(length_hint, asks) + (TERSE_HINT if terse else ''),
                {'character': config.character_init.model_dump(exclude={'initial_inventory'}),
                 'location': place, 'attributes': state.attributes, 'inventory': state.inventory,
                 'chapter': session['chapter_index'], 'stage': state.attributes.get('stage'),
                 'replying_to': anchor[:400] if anchor else None,
                 'answer_first': answer_first,
                 'terse': terse,
                 'recent_letters': letters[-3:],
                 'avoid_openings': [letter[:4] for letter in letters[-3:]],
                 'channel_news': news['content'][:400] if news else None,
                 'silence_minutes': silence,
                 'user_message': content, 'recorded_as_real_life': remembered},
                max_tokens=320, timeout=20, temperature=0.85,
            )
            letter = self.humanize((reply or {}).get('letter'))
            if length_hint == 'short':
                letter = first_sentence(letter)
            if letter and asked_recently and ends_with_question(letter):
                letter = strip_trailing_question(letter)
            # 对方只写了几个字时，绝不允许回一句「你说的那个也对」这种没来由的附和。
            if terse and AGREEMENT_ECHO.search(letter):
                letter = CLARIFY_LETTER
            if len(letter) >= 2:
                return self.avoid_repeat(sid, letter, place, asked_recently)
        return self.rule_letter(sid, place, asked_recently)

    @staticmethod
    def humanize(letter):
        """去掉舞台动作旁白，收敛空白。模型的括号动作和星号动作用户看着出戏。"""
        if not isinstance(letter, str):
            return ''
        text = STAGE_DIRECTION.sub('', letter)
        text = re.sub(r'[ \t]+', ' ', text)
        text = re.sub(r'\n{2,}', '\n', text)
        return text.strip()

    def avoid_repeat(self, sid, letter, place, asked_recently):
        with self.database.connection() as db:
            recent = [row['content'] for row in db.execute(
                """SELECT content FROM chat_messages WHERE session_id=? AND sender='character'
                   AND message_kind != 'zhihu_context' ORDER BY id DESC LIMIT 3""",
                (sid,),
            )]
        if letter.strip() in {text.strip() for text in recent}:
            return self.rule_letter(sid, place, asked_recently)
        return letter

    def rule_letter(self, sid, place, asked_recently=False):
        with self.database.connection() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM chat_messages WHERE session_id=? AND sender='character'", (sid,),
            ).fetchone()[0]
            last = db.execute(
                "SELECT content FROM chat_messages WHERE session_id=? AND sender='character' ORDER BY id DESC LIMIT 1",
                (sid,),
            ).fetchone()
        # 前两封里有问句时只用陈述句模板，避免每封都以问句结尾。
        statements = (
            f'我在{place}，手上的事还没完。等忙完再给你写长一点。',
            f'{place}这边安静下来一些了。你说的那件事，我记着。',
            f'刚在{place}坐下歇了一会儿。你的信我读了两遍。',
        )
        questions = (
            f'信收到了。我现在在{place}，你那边今天怎么样？',
            f'刚才在{place}忙了一阵，回头才看到你的信。你最近还好吗？',
        )
        templates = statements if asked_recently else statements + questions
        choice = templates[count % len(templates)]
        if last and last['content'].strip() == choice:
            choice = templates[(count + 1) % len(templates)]
        return choice

    def set_pause(self, sid, paused):
        now = self.executor.clock()
        with self.database.connection(write=True) as db:
            session = read_session(db, sid)
            if session['active_execution_id']:
                return 'BUSY'
            expected, lifecycle = ('ACTIVE', 'PAUSED') if paused else ('PAUSED', 'ACTIVE')
            if session['lifecycle'] != expected:
                return session['lifecycle']
            next_tick = stamp(now + timedelta(seconds=session['time_scale_seconds']))
            db.execute('UPDATE sessions SET lifecycle=?, next_tick_at=?, updated_at=? WHERE session_id=?',
                       (lifecycle, next_tick, stamp(now), sid))
            return lifecycle

    def set_time_scale(self, sid, seconds):
        now = self.executor.clock()
        with self.database.connection(write=True) as db:
            session = read_session(db, sid)
            if session['lifecycle'] == 'TERMINAL':
                return False
            previous = session['time_scale_seconds']
            if previous == seconds:
                return True
            next_tick = session['next_tick_at']
            if session['lifecycle'] == 'ACTIVE' and next_tick and not pending_decision(db, sid):
                remaining = datetime.fromisoformat(next_tick) - now
                if remaining > timedelta():
                    next_tick = stamp(now + remaining * (seconds / previous))
            db.execute('UPDATE sessions SET time_scale_seconds=?, next_tick_at=?, updated_at=? WHERE session_id=?',
                       (seconds, next_tick, stamp(now), sid))
            return True

    def snapshot(self, sid, after_chat=0, after_event=0):
        with self.database.connection() as db:
            session = read_session(db, sid)
            config, state = read_world(db, session)
            engine = WorldEngine(config)
            decision = pending_decision(db, sid)
            messages = rows_after(db, 'chat_messages', sid, after_chat)
            events = rows_after(db, 'event_logs', sid, after_event)
            media_updates = [dict(row) for row in db.execute(
                '''SELECT id,image_url FROM chat_messages WHERE session_id=? AND image_url IS NOT NULL
                   ORDER BY id DESC LIMIT 30''', (sid,),
            )]
        inspected = engine.inspect_actions(state)
        return {
            'session_id': sid, 'pet_status': session['pet_status'], 'lifecycle': session['lifecycle'],
            'state_version': session['state_version'], 'world_state': state.visible(),
            'stage': state.attributes['stage'], 'location_name': engine.locations[state.location_id].name,
            'world': config.world_meta.model_dump(), 'character': config.character_init.model_dump(),
            'entities': {
                'items': {item.id: item.name for item in config.items},
                'npcs': {npc.id: npc.name for npc in config.npcs},
            },
            'chapter_index': session['chapter_index'], 'step_count': state.step_count, 'step_budget': session['step_budget'],
            'rng_step': state.rng_step, 'ending': json.loads(session['ending_json']) if session['ending_json'] else None,
            'next_tick_at': session['next_tick_at'], 'time_scale_seconds': session['time_scale_seconds'],
            'available_actions': [option for option in inspected if option['available']],
            'unavailable_actions': [option for option in inspected if not option['available']],
            'messages': messages, 'events': [decode_event(event) for event in events],
            'media_updates': media_updates,
            'pending_decision': decode_decision(decision),
            'chat_cursor': messages[-1]['id'] if messages else after_chat,
            'event_cursor': events[-1]['id'] if events else after_event,
            'unread_count': sum(message['sender'] == 'character' for message in messages),
        }

    def archive(self, sid, cursor, limit):
        with self.database.connection() as db:
            session = read_session(db, sid)
            config, state = read_world(db, session)
            rows = db.execute(
                '''SELECT * FROM event_logs WHERE session_id=? AND id>? ORDER BY id LIMIT ?''', (sid, cursor, limit + 1)
            ).fetchall()
            gallery = db.execute(
                '''SELECT id,image_url,reason FROM event_logs WHERE session_id=? AND is_milestone=1
                   AND image_url IS NOT NULL ORDER BY id DESC LIMIT 40''', (sid,),
            ).fetchall()
        return {
            'character_name': config.character_init.name, 'chapter': session['chapter_index'],
            'stage': state.attributes['stage'], 'lifecycle': session['lifecycle'],
            'biography': f'{config.character_init.name}目前是{state.attributes["stage"]}，已经历{session["total_steps"]}次世界行动。',
            'timeline': [decode_event(dict(row)) for row in rows[:limit]], 'gallery': [dict(row) for row in gallery],
            'next_cursor': rows[limit - 1]['id'] if len(rows) > limit else None,
        }


def rows_after(db, table, sid, cursor):
    return [dict(row) for row in db.execute(
        f'SELECT * FROM {table} WHERE session_id=? AND id>? ORDER BY id LIMIT 100', (sid, cursor),
    )]


def decode_event(row):
    for column, key, default in (
        ('params_json', 'params', {}), ('conditions_checked_json', 'checks', []),
        ('state_diff_json', 'diff', {}), ('event_detail_json', 'detail', {}),
    ):
        value = row.pop(column)
        row[key] = json.loads(value) if value else default
    return row


def decode_decision(row):
    if row is None:
        return None
    return {
        'decision_id': row['decision_id'], 'status': row['status'],
        'deadline_at': row['deadline_at'], 'deadline_virtual_hour': row['deadline_virtual_hour'],
        'context': json.loads(row['prompt_context_json']),
    }
