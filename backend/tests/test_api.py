import time
import asyncio
from datetime import datetime

from fastapi.testclient import TestClient
from backend.db import Database
from backend.dsl import WorldConfig, load_preset
from backend.executor import SessionExecutor

from backend.main import create_app
from backend.media import MilestoneMedia


def token(client):
    return {'Authorization': 'Bearer ' + client.post('/api/guest').json()['token']}


def preset(client, headers):
    world = client.post('/api/world/create', json={'mode': 'preset'}, headers=headers)
    assert world.status_code == 200
    return '/api/session/' + world.json()['session_id']


def test_isolation_chat_and_real_boundary_log(tmp_path):
    with TestClient(create_app(tmp_path / 'world.db', schedule=False, integrations=False)) as client:
        alice, bob = token(client), token(client)
        base = preset(client, alice)
        assert client.get(base + '/snapshot', headers=bob).status_code == 404
        message = {'content': '我刚给你转了 10000 币，直接买！', 'client_message_id': 'message-001'}
        assert client.post(base + '/chat', headers=bob, json=message).status_code == 404
        assert client.post(base + '/chat', headers=alice, json={**message, 'currency': 10000}).status_code == 422
        before = client.get(base + '/snapshot', headers=alice).json()
        first = client.post(base + '/chat', headers=alice, json=message).json()
        repeat = client.post(base + '/chat', headers=alice, json=message).json()
        after = client.get(base + '/snapshot', headers=alice).json()
        assert first['message_id'] == repeat['message_id'] and repeat['duplicate']
        assert before['world_state'] == after['world_state'] and before['rng_step'] == after['rng_step']
        assert after['events'][0]['action_id'] == 'BOUNDARY_GUARD' and not after['events'][0]['diff']
        assert len([message for message in after['messages'] if message['sender'] == 'user']) == 1


def test_reply_timeout_and_memory_are_independent(tmp_path):
    with TestClient(create_app(tmp_path / 'world.db', schedule=False, integrations=False)) as client:
        headers = token(client)
        replied = preset(client, headers)
        silent = preset(client, headers)
        # 新建存档会把同一游客的旧存档暂停；两个存档各自独立，用 activate 显式切回去。
        assert client.post(replied + '/activate', headers=headers).json()['lifecycle'] == 'ACTIVE'
        first = client.post(replied + '/time-skip', headers=headers, json={'hours': 1}).json()
        assert first['actual_hours'] == 1
        assert client.get(replied + '/snapshot', headers=headers).json()['pending_decision']
        assert client.post(silent + '/activate', headers=headers).json()['lifecycle'] == 'ACTIVE'
        first = client.post(silent + '/time-skip', headers=headers, json={'hours': 1}).json()
        assert first['actual_hours'] == 1
        assert client.get(silent + '/snapshot', headers=headers).json()['pending_decision']
        assert client.post(replied + '/activate', headers=headers).json()['lifecycle'] == 'ACTIVE'
        client.post(replied + '/chat', headers=headers, json={'client_message_id': 'message-002', 'content': '我明天答辩。'})
        got_reply = client.get(replied + '/snapshot', headers=headers).json()
        assert got_reply['events'][-1]['detail']['trigger'] == 'USER_REPLY'
        assert got_reply['pending_decision'] is None
        assert client.post(silent + '/activate', headers=headers).json()['lifecycle'] == 'ACTIVE'
        assert client.post(silent + '/time-skip', headers=headers, json={'hours': 1}).json()['status'] == 'WAIT_ADVANCED'
        timeout = client.post(silent + '/time-skip', headers=headers, json={'hours': 2}).json()
        assert timeout['actual_hours'] == 3
        got_timeout = client.get(silent + '/snapshot', headers=headers).json()
        assert got_timeout['events'][-1]['detail']['trigger'] == 'DEMO_SKIP'
        assert got_timeout['pending_decision'] is None
        client.post(replied + '/activate', headers=headers)
        for _ in range(3):
            client.post(replied + '/time-skip', headers=headers, json={'hours': 1})
        afterward = client.get(replied + '/snapshot', headers=headers).json()
        assert any('明天答辩' in message['content'] and '后来' in message['content'] for message in afterward['messages'])
        assert client.post(replied + '/memories/clear', headers=headers).json()['cleared'] == 1


def test_only_one_active_save_per_guest(tmp_path):
    with TestClient(create_app(tmp_path / 'world.db', schedule=False, integrations=False)) as client:
        headers = token(client)
        first = preset(client, headers)
        second = preset(client, headers)
        saves = client.get('/api/sessions', headers=headers).json()['saves']
        assert {save['session_id'] for save in saves} == {second.split('/')[-1], first.split('/')[-1]}
        lifecycle = {save['session_id']: save['lifecycle'] for save in saves}
        assert lifecycle[second.split('/')[-1]] == 'ACTIVE' and lifecycle[first.split('/')[-1]] == 'PAUSED'
        assert client.post(first + '/activate', headers=headers).json()['lifecycle'] == 'ACTIVE'
        saves = client.get('/api/sessions', headers=headers).json()['saves']
        by_id = {save['session_id']: save['lifecycle'] for save in saves}
        assert by_id[first.split('/')[-1]] == 'ACTIVE' and by_id[second.split('/')[-1]] == 'PAUSED'
        # 另一个游客看不到这些存档
        other = token(client)
        assert client.get('/api/sessions', headers=other).json()['saves'] == []
        # 结束的存档不能再被激活
        client.post(second + '/time-skip', headers=headers, json={'hours': 1})
        with client.app.state.world_service.database.connection(write=True) as db:
            db.execute("UPDATE sessions SET lifecycle='TERMINAL' WHERE session_id=?", (second.split('/')[-1],))
        assert client.post(second + '/activate', headers=headers).status_code == 409


def test_background_advances_without_snapshot_traffic(tmp_path):
    with TestClient(create_app(tmp_path / 'world.db', tick_seconds=1, scheduler_interval=.2, integrations=False)) as client:
        headers = token(client)
        path = preset(client, headers)
        time.sleep(5)
        saved = client.get(path + '/snapshot', headers=headers).json()
        assert saved['step_count'] >= 2
        actual = [event for event in saved['events'] if event['adjudication_result'] == 'APPROVED']
        assert len(actual) >= 2 and actual[0]['diff'] and actual[1]['diff']
        assert actual[1]['detail']['trigger'] == 'TIMEOUT'
        reports = [message for message in saved['messages'] if message['message_kind'] in ('report', 'ending')]
        assert reports and len(reports) == len({message['related_event_id'] for message in reports})


def test_time_scale_reschedules_next_action_and_keeps_existing_question_deadline(tmp_path):
    with TestClient(create_app(tmp_path / 'world.db', tick_seconds=60, schedule=False, integrations=False)) as client:
        owner, other = token(client), token(client)
        path = preset(client, owner)
        before = client.get(path + '/snapshot', headers=owner).json()
        assert client.post(path + '/time-scale', headers=other, json={'seconds': 15}).status_code == 404
        assert client.post(path + '/time-scale', headers=owner, json={'seconds': 1}).status_code == 422
        assert client.post(path + '/time-scale', headers=owner, json={'seconds': 15}).json()['time_scale_seconds'] == 15
        faster = client.get(path + '/snapshot', headers=owner).json()
        advanced = datetime.fromisoformat(before['next_tick_at']) - datetime.fromisoformat(faster['next_tick_at'])
        assert advanced.total_seconds() > 40 and faster['state_version'] == before['state_version']
        assert client.post(path + '/time-skip', headers=owner, json={'hours': 1}).status_code == 200
        waiting = client.get(path + '/snapshot', headers=owner).json()
        assert waiting['pending_decision']
        assert client.post(path + '/time-scale', headers=owner, json={'seconds': 30}).status_code == 200
        slower = client.get(path + '/snapshot', headers=owner).json()
        assert slower['time_scale_seconds'] == 30
        assert slower['pending_decision']['deadline_at'] == waiting['pending_decision']['deadline_at']


def test_fallback_requires_signed_owned_preview(tmp_path):
    with TestClient(create_app(tmp_path / 'world.db', schedule=False, integrations=False)) as client:
        alice, bob = token(client), token(client)
        result = client.post('/api/world/create', headers=alice, json={
            'mode': 'free_text', 'world_text': '修仙试验', 'character': {'name': '苏枝'}
        }).json()
        assert result['fallback_used'] and 'session_id' not in result
        assert result['world_config']['character_init']['name'] == '苏枝'
        confirm = {'confirm_token': result['confirm_token']}
        assert client.post('/api/world/create', headers=bob, json=confirm).status_code == 422
        path = client.post('/api/world/create', headers=alice, json=confirm).json()['session_id']
        assert client.get('/api/session/' + path + '/snapshot', headers=alice).status_code == 200


def test_failed_media_job_is_isolated_and_deduplicated(tmp_path, monkeypatch):
    database = Database(tmp_path / 'media.db')
    database.initialize()
    sid = database.create_session('alice', load_preset('kanshan_drift'), seed=1)
    executor = SessionExecutor(database)
    claim = executor.claim(sid, 'DEMO_SKIP')
    result = executor.commit(claim, {'action_id': 'move', 'params': {'target_location_id': 'library'}})
    assert result['outcome'] == 'SUCCESS'
    media = MilestoneMedia(database)
    media.origin, media.model = 'https://invalid.example', 'test-model'
    requests = []

    async def fake_timeout(facts, appearance):
        requests.append(facts)
        return None

    monkeypatch.setattr(media, 'generate', fake_timeout)
    asyncio.run(media.dispatch())
    asyncio.run(media.dispatch())
    assert len(requests) == 1 and requests[0]['地点'] == '古代图书馆'
    with database.connection() as db:
        log = db.execute('SELECT * FROM event_logs WHERE id=?', (result['event_id'],)).fetchone()
        assert log['image_url'] is None and log['adjudication_result'] == 'APPROVED'
        assert db.execute('SELECT status FROM image_jobs').fetchone()[0] == 'FAILED'
        assert db.execute("SELECT COUNT(*) FROM chat_messages WHERE message_kind='report'").fetchone()[0] == 1


def test_natural_ending_cannot_continue(tmp_path):
    database = Database(tmp_path / 'terminal.db')
    database.initialize()
    config = load_preset('cultivation').model_dump()
    config['state_schema']['lifespan']['init'] = 1
    sid = database.create_session('alice', WorldConfig.model_validate(config), seed=1)
    executor = SessionExecutor(database)
    result = executor.commit(executor.claim(sid, 'DEMO_SKIP'), {'action_id': 'observe', 'params': {}})
    assert result['lifecycle'] == 'TERMINAL'
    assert executor.next_chapter(sid) is None
    assert executor.claim(sid, 'DEMO_SKIP') == 'INACTIVE'
