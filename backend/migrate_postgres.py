import argparse
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from dotenv import load_dotenv

from .db import Database, stamp


TABLES = ('sessions', 'world_states', 'pending_decisions', 'event_logs',
          'chat_messages', 'memories', 'image_jobs', 'model_usage')
IDENTITIES = ('event_logs', 'chat_messages', 'memories')
TIMES = {'created_at', 'updated_at', 'resolving_at', 'deadline_at', 'resolved_at',
         'next_tick_at', 'lease_until', 'followed_up_at', 'started_at'}


def utc_text(value):
    value = datetime.fromisoformat(value)
    return stamp(value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC))


def migrate(source, target):
    target.initialize()
    photos = source.parent / 'photos'
    counts = {}
    with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as local:
        local.row_factory = sqlite3.Row
        local.execute('BEGIN')
        tables = {row[0] for row in local.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not set(TABLES[:6]) <= tables:
            raise ValueError('SQLite source is missing a required application table')
        with target.connection(write=True) as cloud:
            if any(cloud.execute(f'SELECT 1 FROM {name} LIMIT 1').fetchone() for name in TABLES):
                raise ValueError('migration requires an empty PostgreSQL application schema')
            for name in TABLES:
                counts[name] = 0
                if name not in tables:
                    continue
                rows = local.execute(f'SELECT * FROM {name}')
                columns = [column[0] for column in rows.description]
                if any(not column.isidentifier() or not column.isascii() for column in columns):
                    raise ValueError('SQLite source contains an invalid column identifier')
                names = ','.join(f'"{column}"' for column in columns)
                params = ','.join('?' for _ in columns)
                for row in rows:
                    values = [utc_text(row[key]) if key in TIMES and row[key] else row[key] for key in columns]
                    cloud.execute(f'INSERT INTO {name} ({names}) VALUES ({params})', tuple(values))
                    counts[name] += 1
            counts['event_photos'] = 0
            for row in local.execute('SELECT id FROM event_logs WHERE image_url IS NOT NULL'):
                event_id = row[0]
                path = next((photos / f'{event_id}.{ext}' for ext in ('png', 'jpg')
                             if (photos / f'{event_id}.{ext}').is_file()), None)
                if not path:
                    raise ValueError(f'SQLite source is missing photo for event {event_id}')
                cloud.execute('INSERT INTO event_photos (event_id,extension,content) VALUES (?,?,?)',
                              (event_id, path.suffix[1:], path.read_bytes()))
                counts['event_photos'] += 1
            for name in IDENTITIES:
                cloud.execute(f"""SELECT setval(pg_get_serial_sequence(?, 'id'),
                                  COALESCE(MAX(id), 1), COUNT(*) > 0) FROM {name}""", (name,))
    return counts


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('sqlite_snapshot', type=Path)
    args = parser.parse_args()
    load_dotenv(Path(__file__).resolve().parents[1] / '.env')
    url = os.getenv('DATABASE_URL')
    if not url:
        parser.error('DATABASE_URL is required for the target PostgreSQL database')
    result = migrate(args.sqlite_snapshot, Database(args.sqlite_snapshot, url=url,
                                                    schema=os.getenv('POSTGRES_SCHEMA', 'letters')))
    print(', '.join(f'{name}={count}' for name, count in result.items()))
