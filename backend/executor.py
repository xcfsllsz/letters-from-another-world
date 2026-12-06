import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from .db import add_message, encode, pending_decision, read_session, read_world, stamp, state_values, utc_now
from .engine import WorldEngine


def bigrams(text):
    """中文没有空格，用相邻两字当关键词：便宜、无依赖，20 步一章的规模够用。"""
    compact = ''.join(char for char in str(text) if char.isalnum())
    return {compact[index:index + 2] for index in range(len(compact) - 1)}


def rank_memories(rows, focus, limit=5):
    """按相关度、重要度、新近度给记忆打分，替代「只取最新 8 条」。

    参考 Generative Agents 的 recency/importance/relevance 加权检索：旧但重要、
    或与眼前这句话相关的记忆，不会被最新几条挤掉。rows 需按 id 倒序传入。
    """
    focal = bigrams(' '.join(focus)) if focus else set()
    total = max(1, len(rows))
    scored = []
    for index, row in enumerate(rows):
        overlap = len(focal & bigrams(row['summary'])) / len(focal) if focal else 0.0
        recency = 1.0 - index / total
        importance = min(3, max(1, int(row['importance'] or 1))) / 3
        scored.append((3 * overlap + importance + 0.5 * recency, index, row['summary']))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [summary for _, _, summary in scored[:limit]]


@dataclass
class Claim:
    session_id: str
    execution_id: str
    version: int
    config: object
    state: object
    decision: dict | None
    advice: list[dict]
    memories: list[str]
    fallback: bool
    wait_until: int | None
    trigger: str


class SessionExecutor:
    def __init__(self, database, *, clock=utc_now, lease_seconds=60, wait_hours=3):
        self.database = database
        self.clock = clock
        self.lease_seconds = lease_seconds
        self.wait_hours = wait_hours

    def claim(self, session_id, trigger='TICK', *, hours=1, decision_id=None):
        now = self.clock()
        at = stamp(now)
        with self.database.connection(write=True) as db:
            session = read_session(db, session_id)
            if session is None or session['lifecycle'] != 'ACTIVE':
                return 'INACTIVE'
            if session['active_execution_id']:
                return 'BUSY'
            pending = pending_decision(db, session_id)
            if trigger == 'USER_REPLY' and (
                pending is None or pending['decision_id'] != decision_id or pending['deadline_at'] <= at
            ):
                return 'NO_DECISION'
            if trigger == 'TICK':
                due = pending['deadline_at'] if pending else session['next_tick_at']
                if due is None or due > at:
                    return 'WAITING'
                trigger = 'TIMEOUT' if pending else 'TICK'

            config, state = read_world(db, session)
            wait_until = None
            if pending and trigger in ('TIMEOUT', 'DEMO_SKIP'):
                wait_until = pending['deadline_virtual_hour']
            if pending and trigger == 'DEMO_SKIP' and state.virtual_hour + hours < wait_until:
                self.advance_wait(db, session, pending, state, now, hours)
                return 'WAIT_ADVANCED'

            execution_id = uuid4().hex
            lease_until = stamp(now + timedelta(seconds=self.lease_seconds))
            updated = db.execute(
                """UPDATE sessions SET active_execution_id = ?, lease_until = ?
                   WHERE session_id = ? AND lifecycle = 'ACTIVE'
                     AND active_execution_id IS NULL AND state_version = ?""",
                (execution_id, lease_until, session_id, session['state_version']),
            )
            if updated.rowcount != 1:
                raise RuntimeError('session claim lost during write transaction')
            if pending:
                claimed = db.execute(
                    """UPDATE pending_decisions SET status = 'RESOLVING', execution_id = ?,
                         trigger_source = ?, resolving_at = ?
                       WHERE decision_id = ? AND session_id = ? AND status = 'PENDING'""",
                    (execution_id, trigger, at, pending['decision_id'], session_id),
                )
                if claimed.rowcount != 1:
                    raise RuntimeError('pending decision claim lost during write transaction')
            advice_cutoff = pending['deadline_at'] if pending and trigger == 'TIMEOUT' else at
            messages = db.execute(
                '''SELECT id, content, related_decision_id FROM chat_messages WHERE session_id = ?
                     AND sender = 'user' AND consumed_execution_id IS NULL
                     AND created_at < ?
                   ORDER BY id DESC LIMIT 8''', (session_id, advice_cutoff),
            ).fetchall()
            memories = rank_memories(db.execute(
                '''SELECT summary, importance FROM memories WHERE session_id = ? ORDER BY id DESC LIMIT 200''',
                (session_id,),
            ).fetchall(), [message['content'] for message in messages])
            force_fallback = session['recovery_count'] > 0 or bool(pending and pending['retry_count'] >= 2)
            return Claim(session_id, execution_id, session['state_version'], config, state,
                         dict(pending) if pending else None, [dict(row) for row in reversed(messages)],
                         memories, force_fallback, wait_until, trigger)

    def advance_wait(self, db, session, pending, state, now, hours):
        session_id = session['session_id']
        target = state.virtual_hour + hours
        real_delta = timedelta(seconds=hours * session['time_scale_seconds'])
        deadline = stamp(max(now, datetime.fromisoformat(pending['deadline_at']) - real_delta))
        db.execute('UPDATE pending_decisions SET deadline_at = ? WHERE decision_id = ?', (deadline, pending['decision_id']))
        db.execute('UPDATE world_states SET virtual_day = ?, virtual_hour = ? WHERE session_id = ?',
                   (target // 24 + 1, target % 24, session_id))
        db.execute('UPDATE sessions SET state_version = state_version + 1, updated_at = ? WHERE session_id = ?',
                   (stamp(now), session_id))

    def choose_fallback(self, engine, state):
        available = engine.list_available_actions(state)
        return next(option for option in available if option['action_id'] in ('rest', 'observe'))

    def commit(self, claim, intent, *, agent_fallback=False, retry_illegal=True, defer_report=False):
        now = self.clock()
        at = stamp(now)
        sid = claim.session_id
        with self.database.connection(write=True) as db:
            session = read_session(db, sid)
            if (
                session is None or session['lifecycle'] != 'ACTIVE'
                or session['active_execution_id'] != claim.execution_id
                or session['lease_until'] <= at or session['state_version'] != claim.version
            ):
                return {'status': 'STALE'}
            pending = pending_decision(db, sid)
            if claim.decision and (
                pending is None or pending['decision_id'] != claim.decision['decision_id']
                or pending['status'] != 'RESOLVING' or pending['execution_id'] != claim.execution_id
            ):
                return {'status': 'STALE'}
            config, state = read_world(db, session)
            engine = WorldEngine(config)
            seen = self.seen_events(db, sid)
            actor = 'system' if claim.fallback or agent_fallback else 'character'
            if claim.fallback:
                intent = self.choose_fallback(engine, state)
            result = engine.execute(state, intent['action_id'], intent['params'],
                                    seen_events=seen, wait_until=claim.wait_until)
            attempt = None
            if result.adjudication == 'REJECTED' and retry_illegal:
                attempt = {
                    'action_id': result.action_id, 'params': result.params, 'reason': result.reason,
                    'adjudication_result': 'REJECTED', 'outcome': 'NOT_EXECUTED', 'state_diff': {},
                    'checks': [asdict(check) for check in result.checks],
                }
                fallback = self.choose_fallback(engine, state)
                result = engine.execute(state, fallback['action_id'], fallback['params'],
                                        seen_events=seen, wait_until=claim.wait_until)
                actor = 'system'
            return self.settle(db, session, claim, pending, state, result, engine, actor, attempt, now,
                               defer_report=defer_report)

    @staticmethod
    def seen_events(db, sid):
        rows = db.execute(
            'SELECT event_detail_json FROM event_logs WHERE session_id = ? AND event_detail_json IS NOT NULL', (sid,),
        )
        return {
            event['event_id'] for row in rows for event in json.loads(row[0]).get('events', [])
        }

    def settle(self, db, session, claim, pending, before, result, engine, actor, attempt, now, defer_report=False):
        report = None
        sid = claim.session_id
        state = result.state
        executed = result.adjudication == 'APPROVED'
        version = claim.version + int(executed)
        lifecycle = 'ACTIVE'
        pet_status = session['pet_status']
        next_tick = session['next_tick_at']
        at = stamp(now)
        ending = result.ending
        if executed:
            db.execute(
                '''UPDATE world_states SET virtual_day=?, virtual_hour=?, location_id=?, dynamic_state_json=?,
                   inventory_json=?, shop_stocks_json=?, npc_affinity_json=? WHERE session_id=?''',
                (*state_values(state), sid),
            )
            pet_status = {
                'rest': 'RESTING', 'move': 'EXPLORING', 'work': 'WORKING_OR_READING',
                'observe': 'EXPLORING', 'social': 'IDLE', 'trade': 'IDLE',
            }.get(result.action_id, 'TRAINING_OR_HAPPY')
            next_tick = stamp(now + timedelta(seconds=session['time_scale_seconds']))
        if ending:
            lifecycle = 'CHAPTER_ENDED' if ending['kind'] == 'chapter' else 'TERMINAL'
            pet_status, next_tick = 'CHAPTER_ENDED', None

        decision_id = pending['decision_id'] if pending and executed else None
        event_id = db.execute(
            '''INSERT INTO event_logs(
                 session_id, execution_id, virtual_time, action_id, actor, params_json, conditions_checked_json,
                 rng_roll, adjudication_result, reason, state_diff_json, is_milestone, outcome,
                 event_detail_json, rng_step_before, rng_step_after,
                 state_version_before, state_version_after, chapter_index, decision_id, created_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id''',
            (sid, claim.execution_id, f'Day {state.virtual_hour // 24 + 1} · {state.virtual_hour % 24:02d}:00',
             result.action_id, actor, encode(result.params), encode([asdict(check) for check in result.checks]),
             result.dice[0]['roll'] if result.dice else None, result.adjudication, result.reason,
             encode(result.diff), int(result.milestone), result.outcome,
             encode({'events': result.events, 'dice': result.dice, 'ending': ending, 'attempt': attempt,
                     'trigger': 'RECOVERY' if claim.fallback else claim.trigger, 'location_id': state.location_id}),
             before.rng_step, state.rng_step, claim.version, version, session['chapter_index'], decision_id, at),
        ).fetchone()[0]
        if decision_id:
            db.execute(
                '''UPDATE pending_decisions SET status=?, resolved_at=?, trigger_source=?
                   WHERE decision_id=? AND execution_id=?''',
                ('FAILED_FALLBACK' if claim.fallback or attempt else 'RESOLVED', at,
                 'RECOVERY' if claim.fallback else claim.trigger, decision_id, claim.execution_id),
            )
        elif pending:
            db.execute(
                '''UPDATE pending_decisions SET status='PENDING', execution_id=NULL, resolving_at=NULL
                   WHERE decision_id=? AND execution_id=?''', (pending['decision_id'], claim.execution_id),
            )
        if executed:
            for message in claim.advice:
                db.execute(
                    'UPDATE chat_messages SET consumed_execution_id=? WHERE id=? AND session_id=?',
                    (claim.execution_id, message['id'], sid),
                )
            report = self.write_report(db, sid, event_id, result, claim, defer=defer_report)
            if not ending and self.create_question(db, sid, result, engine, now, session['time_scale_seconds']):
                pet_status = 'WAITING_FOR_USER'
        db.execute(
            '''UPDATE sessions SET active_execution_id=NULL, lease_until=NULL, state_version=?, rng_step=?,
                   step_count=?, total_steps=total_steps+?, pet_status=?, next_tick_at=?, lifecycle=?,
                   ending_json=?, updated_at=?, recovery_count=0
               WHERE session_id=? AND active_execution_id=?''',
            (version, state.rng_step, state.step_count, int(executed), pet_status, next_tick, lifecycle,
             encode(ending) if ending else None, at, sid, claim.execution_id),
        )
        return {'status': result.adjudication, 'outcome': result.outcome,
                'event_id': event_id, 'virtual_hour': state.virtual_hour, 'lifecycle': lifecycle,
                'report': report}

    def write_report(self, db, sid, event_id, result, claim, *, defer=False):
        """记录这次经历该发的信。defer=True 时先不落信，交给调用方用模型重写，
        但世界事件的记忆与「现实事项已回访」的标记照常写入。"""
        ending = result.ending
        if not (ending or result.milestone or claim.decision or result.state.step_count % 4 == 0):
            return None
        moment = result.events[0]['name'] if result.events else result.reason
        line = f'刚才的经历：{moment}。'
        if result.outcome == 'FAILURE':
            line = f'我试了试{result.reason}，这次没有成功。'
        ending_name = ending['name'] if ending else None
        if ending:
            line += f'至此，{ending_name}。'
        if claim.decision and claim.trigger == 'USER_REPLY':
            line = '我收到你的建议了。' + line
        follow_up = None
        if result.state.step_count % 4 == 0:
            memory = db.execute(
                '''SELECT id, summary FROM memories WHERE session_id=? AND memory_type='user_real_life'
                   AND followed_up_at IS NULL ORDER BY id DESC LIMIT 1''', (sid,),
            ).fetchone()
            if memory:
                follow_up = memory['summary'][:80]
                line += f'你上次提到「{follow_up}」，后来怎么样了？'
                db.execute('UPDATE memories SET followed_up_at=? WHERE id=?', (stamp(self.clock()), memory['id']))
        message_id = None
        if not defer:
            message_id = add_message(db, sid, 'character', line, kind='ending' if ending else 'report', event_id=event_id)
        db.execute(
            "INSERT INTO memories(session_id, memory_type, summary, importance) VALUES (?, 'world_event', ?, ?)",
            (sid, f'{moment} · {result.outcome}', 2 if result.milestone else 1),
        )
        return {'message_id': message_id, 'kind': 'ending' if ending else 'report', 'event_id': event_id,
                'moment': moment, 'outcome': result.outcome, 'follow_up': follow_up,
                'ending': ending_name, 'template': line}

    def create_question(self, db, sid, result, engine, now, tick_seconds):
        event = next((entry for entry in result.events if entry['ask_user']), None)
        if event is None or pending_decision(db, sid):
            return False
        choices = engine.list_available_actions(result.state)
        meaningful = [choice for choice in choices if choice['action_id'] not in ('observe', 'rest')]
        if len(meaningful) < 2:
            return False
        decision_id = uuid4().hex
        deadline = now + timedelta(seconds=self.wait_hours * tick_seconds)
        prompts = [{'action_id': choice['action_id'], 'name': choice['name'], 'params': choice['params']}
                   for choice in meaningful[:8]]
        db.execute(
            '''INSERT INTO pending_decisions(
                decision_id, session_id, prompt_context_json, deadline_at, deadline_virtual_hour, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)''',
            (decision_id, sid, encode({'event': event['name'], 'options': prompts}), stamp(deadline),
             result.state.virtual_hour + self.wait_hours, stamp(now)),
        )
        names = '、'.join(option['name'] for option in prompts[:3])
        add_message(db, sid, 'character', f'我遇到了新情况：{event["name"]}。我在想要不要试试{names}。你怎么看？',
                    kind='question', decision_id=decision_id)
        return True

    def recover(self):
        now = stamp(self.clock())
        with self.database.connection(write=True) as db:
            expired = db.execute(
                'SELECT session_id, active_execution_id FROM sessions WHERE lease_until<=? AND active_execution_id IS NOT NULL',
                (now,),
            ).fetchall()
            for row in expired:
                sid, old_id = row['session_id'], row['active_execution_id']
                committed = db.execute('SELECT 1 FROM event_logs WHERE execution_id=?', (old_id,)).fetchone()
                pending = pending_decision(db, sid)
                retry = (0 if pending or committed else 1)
                if pending and pending['execution_id'] == old_id:
                    db.execute(
                        '''UPDATE pending_decisions SET status=?, execution_id=?, resolving_at=NULL,
                           retry_count=retry_count+?, resolved_at=?
                           WHERE session_id=? AND execution_id=? AND status='RESOLVING' ''',
                        ('RESOLVED' if committed else 'PENDING', old_id if committed else None, int(not committed),
                         now if committed else None, sid, old_id),
                    )
                db.execute(
                    '''UPDATE sessions SET active_execution_id=NULL, lease_until=NULL,
                           recovery_count=recovery_count+? WHERE session_id=? AND active_execution_id=? AND lease_until<=?''',
                    (retry, sid, old_id, now),
                )
            return len(expired)

    def next_chapter(self, sid):
        now = self.clock()
        with self.database.connection(write=True) as db:
            changed = db.execute(
                """UPDATE sessions SET lifecycle='ACTIVE', ending_json=NULL, pet_status='IDLE', step_count=0,
                       state_version=state_version+1, chapter_index=chapter_index+1, next_tick_at=?, updated_at=?
                   WHERE session_id=? AND lifecycle='CHAPTER_ENDED' AND active_execution_id IS NULL RETURNING chapter_index""",
                (stamp(now), stamp(now), sid),
            ).fetchone()
            if changed:
                add_message(db, sid, 'character', '新的一章开始了。上次说到哪里来着？')
            return changed[0] if changed else None
