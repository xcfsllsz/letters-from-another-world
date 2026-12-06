from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from backend.db import Database, pending_decision, read_session, read_world
from backend.dsl import WorldConfig, load_preset
from backend.engine import WorldEngine, WorldState
from backend.executor import Claim, SessionExecutor


def walk(engine, state, *actions):
    events = set()
    for action in actions:
        name, params = (action, {}) if isinstance(action, str) else action
        result = engine.execute(state, name, params, seen_events=events)
        assert result.adjudication == 'APPROVED', result.checks
        events.update(event['event_id'] for event in result.events)
        state = result.state
    return result


def move(location):
    return 'move', {'target_location_id': location}


@pytest.mark.parametrize(('seed', 'outcome'), [(1, 'SUCCESS'), (2, 'FAILURE')])
def test_cultivation(seed, outcome):
    config = load_preset('cultivation')
    engine = WorldEngine(config)
    result = walk(engine, WorldState.initial(config, seed), move('cave_abode'),
                  'meditate', 'meditate', 'meditate', 'rest', 'break_through_foundation')
    assert result.outcome == outcome
    assert result.state.attributes['spirit_stone'] == 2
    assert (result.ending is not None) == (outcome == 'SUCCESS')
    assert result.state.rng_step == 5


def test_low_lifespan_is_terminal():
    spec = load_preset('cultivation').model_dump()
    spec['state_schema']['lifespan']['init'] = 1
    config = WorldConfig.model_validate(spec)
    result = walk(WorldEngine(config), WorldState.initial(config, 1), 'observe')
    assert result.ending['kind'] == 'failure'
    assert result.state.attributes['lifespan'] == 0


def test_kanshan_and_rule_change():
    config = load_preset('kanshan_drift')
    engine = WorldEngine(config)
    start = WorldState.initial(config, 1)
    assert engine.execute(start, 'charge_portal', {}).adjudication == 'REJECTED'
    result = walk(engine, start, ('work', {'job_id': 'copy_notes'}), move('library'), 'debate_gatekeeper',
                  move('portal'), 'charge_portal', 'charge_portal', 'return_home')
    assert result.state.attributes['portal_charge'] == 100
    assert result.ending['kind'] == 'success'

    spec = config.model_dump()
    spec['jobs'][0]['reward_amount'] = 17
    custom = WorldConfig.model_validate(spec)
    result = walk(WorldEngine(custom), WorldState.initial(custom, 1), ('work', {'job_id': 'copy_notes'}))
    assert result.state.attributes['knowledge_coin'] == 25


def test_trade_and_rule_rejections():
    config = load_preset('kanshan_drift')
    engine = WorldEngine(config)
    start = WorldState.initial(config, 1)
    at_shop = walk(engine, start, move('market')).state
    params = {'shop_id': 'salt_stall', 'item_id': 'portal_core', 'quantity': 1, 'direction': 'buy'}
    declined = engine.execute(at_shop, 'trade', params)
    assert declined.adjudication == 'REJECTED'
    assert declined.state is at_shop and not declined.diff and not declined.dice
    assert [(c.have, c.need) for c in declined.checks if not c.passed] == [(8, 30)]
    for attack in ({**params, 'cost': 0}, {**params, 'quantity': -1},
                   {**params, 'shop_id': 'unknown'}, {**params, 'item_id': 'unknown'}):
        assert engine.execute(at_shop, 'trade', attack).adjudication == 'REJECTED'
    assert engine.execute(start, *move('portal')).adjudication == 'REJECTED'
    assert engine.execute(start, 'social', {'npc_id': 'gatekeeper_wang', 'topic': '你好'}).adjudication == 'REJECTED'
    assert engine.execute(start, 'unknown', {}).adjudication == 'REJECTED'
    assert engine.execute(start, 'charge_portal', {'success': True}).adjudication == 'REJECTED'
    work = 'work', {'job_id': 'copy_notes'}
    bought = walk(engine, start, work, work, work, move('market'), ('trade', params)).state
    assert (bought.attributes['knowledge_coin'], bought.inventory['portal_core'],
            bought.shop_stocks['salt_stall']['portal_core']) == (8, 1, 1)
    assert walk(engine, bought, ('trade', {**params, 'direction': 'sell'})).state.attributes['knowledge_coin'] == 23


@pytest.mark.parametrize(('field', 'value'), [
    ('world_events', [{'event_id': 'foreign', 'name': '测试', 'trigger': 'on_tick', 'location_id': 'missing',
                       'conditions': [], 'probability': 1, 'once': False, 'effects': [],
                       'is_milestone': False, 'ask_user': False}]),
    ('chapter_step_budget', True),
])
def test_schema_rejects_invalid_values(field, value):
    spec = load_preset('kanshan_drift').model_dump()
    spec[field] = value
    with pytest.raises(ValidationError):
        WorldConfig.model_validate(spec)


def test_schema_rejects_invalid_rules_and_references():
    for modify in (
        lambda data: data['items'][0].update(base_price=-1),
        lambda data: data['dynamic_actions'][0].update(success_probability=1.1),
        lambda data: data['dynamic_actions'][0]['conditions'][0].update(value={'eval': '1'}),
        lambda data: data['dynamic_actions'][0]['conditions'][0].update(field='unknown'),
        lambda data: data['dynamic_actions'][0].update(conditions=[]),
        lambda data: data['state_schema']['stage'].update(init='unknown'),
        lambda data: data['locations'].append(data['locations'][0]),
    ):
        spec = load_preset('kanshan_drift').model_dump()
        modify(spec)
        with pytest.raises(ValidationError):
            WorldConfig.model_validate(spec)


def test_restart_race_and_stale_worker(tmp_path):
    now = datetime(2026, 12, 5, tzinfo=UTC)
    db = Database(tmp_path / 'world.db')
    db.initialize()
    sid = db.create_session('alice', load_preset('kanshan_drift'), seed=1, now=now)
    clock = lambda: now
    executor = SessionExecutor(db, clock=clock)
    claim = executor.claim(sid, 'DEMO_SKIP')
    executor.commit(claim, {'action_id': 'move', 'params': {'target_location_id': 'library'}})
    with db.connection() as con:
        pending_id = pending_decision(con, sid)['decision_id']
        assert read_world(con, read_session(con, sid))[1].rng_step == 1
    restarted = Database(db.path)
    restarted.initialize()
    worker = SessionExecutor(restarted, clock=clock)
    now += timedelta(seconds=180)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda kind: worker.claim(sid, kind, hours=3, decision_id=pending_id),
                                ('TICK', 'DEMO_SKIP', 'USER_REPLY')))
    assert sum(isinstance(entry, Claim) for entry in results) == 1
    old = next(entry for entry in results if isinstance(entry, Claim))
    now += timedelta(seconds=61)
    assert worker.recover() == 1
    new = worker.claim(sid, 'TICK')
    intent = {'action_id': 'debate_gatekeeper', 'params': {}}
    assert worker.commit(old, intent)['status'] == 'STALE'
    assert worker.commit(new, intent)['outcome'] == 'SUCCESS'
    with db.connection() as con:
        assert con.execute('SELECT COUNT(*) FROM event_logs WHERE decision_id=?', (pending_id,)).fetchone()[0] == 1
        state = read_world(con, read_session(con, sid))[1]
        assert state.rng_step == 2
        assert state.attributes['research_score'] == 50


def test_atomic_rollback(tmp_path, monkeypatch):
    db = Database(tmp_path / 'world.db')
    db.initialize()
    sid = db.create_session('alice', load_preset('kanshan_drift'), seed=1)
    executor = SessionExecutor(db)
    claim = executor.claim(sid, 'DEMO_SKIP')

    def fail_after_state_change(*args, **kwargs):
        raise RuntimeError('test transaction rollback')

    monkeypatch.setattr(executor, 'write_report', fail_after_state_change)
    with pytest.raises(RuntimeError):
        executor.commit(claim, {'action_id': 'move', 'params': {'target_location_id': 'library'}})
    with db.connection() as con:
        assert con.execute('SELECT COUNT(*) FROM event_logs').fetchone()[0] == 0
        assert read_world(con, read_session(con, sid))[1] == claim.state


def test_chapter_continue_preserves_state(tmp_path):
    spec = load_preset('kanshan_drift').model_dump()
    spec['chapter_step_budget'] = 1
    db = Database(tmp_path / 'world.db')
    db.initialize()
    sid = db.create_session('alice', WorldConfig.model_validate(spec), seed=1)
    executor = SessionExecutor(db)
    claim = executor.claim(sid, 'DEMO_SKIP')
    assert executor.commit(claim, {'action_id': 'rest', 'params': {}})['lifecycle'] == 'CHAPTER_ENDED'
    assert executor.next_chapter(sid) == 2
    assert executor.next_chapter(sid) is None
    with db.connection() as con:
        session = read_session(con, sid)
        state = read_world(con, session)[1]
        assert state.virtual_hour == 9 and state.step_count == 0 and session['total_steps'] == 1
