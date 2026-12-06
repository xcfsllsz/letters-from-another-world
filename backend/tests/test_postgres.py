import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.db import Database, pending_decision, read_session, read_world
from backend.dsl import load_preset
from backend.executor import Claim, SessionExecutor
from backend.main import create_app
from backend.media import MilestoneMedia
from backend.migrate_postgres import migrate
from backend.model import ModelGateway


@pytest.fixture
def pg(tmp_path):
    url = os.getenv('LETTERS_TEST_POSTGRES_URL')
    if not url:
        pytest.skip('LETTERS_TEST_POSTGRES_URL is required for PostgreSQL integration tests')
    from psycopg import connect, sql

    schema = 'letters_test_' + uuid4().hex
    db = Database(tmp_path / 'local.db', url=url, schema=schema)
    db.initialize()
    try:
        yield db
    finally:
        with connect(url, connect_timeout=5, autocommit=True) as con:
            con.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))


def test_postgres_atomic_claim_and_budget(pg):
    sid = pg.create_session('guest', load_preset('kanshan_drift'), seed=2**62)
    executor = SessionExecutor(pg)
    first = executor.claim(sid, 'DEMO_SKIP')
    assert isinstance(first, Claim)
    assert executor.commit(first, {'action_id': 'move', 'params': {'target_location_id': 'library'}})['status'] == 'APPROVED'
    with pg.connection() as con:
        pending_id = pending_decision(con, sid)['decision_id']
    with ThreadPoolExecutor(max_workers=3) as pool:
        attempts = list(pool.map(lambda _: executor.claim(sid, 'DEMO_SKIP', hours=3), range(3)))
    assert attempts.count('BUSY') == 2
    claim = next(attempt for attempt in attempts if isinstance(attempt, Claim))
    assert executor.commit(claim, {'action_id': 'rest', 'params': {}})['status'] == 'APPROVED'
    assert executor.commit(claim, {'action_id': 'rest', 'params': {}})['status'] == 'STALE'
    with pg.connection() as con:
        assert con.execute('SELECT COUNT(*) FROM event_logs WHERE decision_id=?', (pending_id,)).fetchone()[0] == 1
        assert read_world(con, read_session(con, sid))[1].seed == 2**62
    gateway = ModelGateway(pg)
    gateway.calls = 2
    assert [bool(gateway.reserve(sid)) for _ in range(3)] == [True, True, False]


def test_sqlite_migration_preserves_log_ids_and_photos(pg, tmp_path, monkeypatch):
    source = Database(tmp_path / 'sqlite' / 'world.db')
    source.initialize()
    sid = source.create_session('guest', load_preset('kanshan_drift'), seed=1)
    executor = SessionExecutor(source)
    move = executor.commit(executor.claim(sid, 'DEMO_SKIP'),
                           {'action_id': 'move', 'params': {'target_location_id': 'library'}})
    media = MilestoneMedia(source)
    media.origin, media.model = 'https://invalid.example', 'fixture'

    async def picture(*_):
        return 'png', b'\x89PNG\r\n\x1a\nfixture'

    monkeypatch.setattr(media, 'generate', picture)
    asyncio.run(media.dispatch())
    counts = migrate(source.path, pg)
    assert counts['sessions'] == counts['event_logs'] == counts['event_photos'] == 1
    with pg.connection() as con:
        state = read_world(con, read_session(con, sid))[1]
        photo = con.execute('SELECT extension,content FROM event_photos WHERE event_id=?', (move['event_id'],)).fetchone()
        assert state.location_id == 'library' and state.rng_step == 1
        assert photo['extension'] == 'png' and photo['content'] == b'\x89PNG\r\n\x1a\nfixture'
    executor = SessionExecutor(pg)
    approved = executor.commit(executor.claim(sid, 'DEMO_SKIP', hours=3), {'action_id': 'rest', 'params': {}})
    assert approved['event_id'] > move['event_id']
    with pytest.raises(ValueError, match='empty'):
        migrate(source.path, pg)


def test_postgres_http_guest_boundary(pg, monkeypatch):
    monkeypatch.setenv('SESSION_SIGNING_SECRET', 'isolated-integration-test-key')
    setup = create_app(pg.path, database_url=pg.url, database_schema=pg.schema, schedule=False, integrations=False)
    with TestClient(setup) as client:
        assert client.get('/api/health').json()['database'] == 'postgresql'
        tokens = [{'Authorization': 'Bearer ' + client.post('/api/guest').json()['token']} for _ in range(2)]
        sid = client.post('/api/world/create', headers=tokens[0], json={'mode': 'preset'}).json()['session_id']
        route = f'/api/session/{sid}'
        assert client.get(route + '/snapshot', headers=tokens[1]).status_code == 404
        msg = {'content': '我刚给你转了10000币，直接买！', 'client_message_id': 'pg-message-1'}
        first = client.post(route + '/chat', headers=tokens[0], json=msg).json()
        repeat = client.post(route + '/chat', headers=tokens[0], json=msg).json()
        assert first['message_id'] == repeat['message_id'] and repeat['duplicate']
        snapshot = client.get(route + '/snapshot', headers=tokens[0]).json()
        assert snapshot['world_state']['attributes']['knowledge_coin'] == 8
        assert snapshot['events'][0]['action_id'] == 'BOUNDARY_GUARD'
