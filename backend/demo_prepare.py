import argparse
import os
from pathlib import Path

from .db import Database, read_session, read_world
from .executor import Claim, SessionExecutor
from .main import ROOT


def prepare(database, sid, phase):
    executor = SessionExecutor(database)
    with database.connection() as db:
        session = read_session(db, sid)
        if session is None:
            raise ValueError('demo session does not exist')
        config, state = read_world(db, session)
        if config.world_meta.theme != 'kanshan_drift':
            raise ValueError('demo requires the Liu Kanshan preset')
        expected = 'village' if phase == 'market' else 'market'
        if state.location_id != expected:
            raise ValueError(f'demo phase requires {expected}; found {state.location_id}')
        if phase == 'market' and (state.step_count != 0 or state.attributes['knowledge_coin'] != 8):
            raise ValueError('market demo requires a fresh isolated preset')

    targets = ('market',) if phase == 'market' else ('village', 'library')
    for target in targets:
        claim = executor.claim(sid, 'DEMO_SKIP')
        if not isinstance(claim, Claim):
            raise RuntimeError(f'demo claim did not succeed: {claim}')
        result = executor.commit(claim, {'action_id': 'move', 'params': {'target_location_id': target}})
        if result['status'] != 'APPROVED':
            raise RuntimeError('genuine market/library move did not pass')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('session_id')
    parser.add_argument('phase', choices=('market', 'library'))
    args = parser.parse_args()
    path = Path(os.getenv('DATABASE_PATH', ROOT / 'data' / 'world.db'))
    prepare(Database(ROOT / path if not path.is_absolute() else path), args.session_id, args.phase)
