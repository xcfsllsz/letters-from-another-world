import json
import re
import secrets
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from .dsl import WorldConfig
from .engine import WorldState


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def utc_now():
    return datetime.now(UTC)


def stamp(value):
    return value.isoformat(timespec='microseconds')


class Database:
    def __init__(self, path, *, url=None, schema='letters'):
        self.path = Path(path)
        self.url = url
        self.schema = schema
        if url and not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', schema):
            raise ValueError('invalid PostgreSQL schema name')

    @contextmanager
    def postgres_connection(self, *, write=False, initialize=False):
        from psycopg import connect, sql

        with connect(self.url, connect_timeout=5, prepare_threshold=None, row_factory=postgres_row) as db:
            if write:
                db.execute("SET LOCAL lock_timeout = '5s'")
                # Match the short, serialized write transactions used by SQLite.
                db.execute("SELECT pg_advisory_xact_lock(hashtext(current_database()), hashtext(%s))",
                           ('letters:' + self.schema,))
            else:
                db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            if initialize:
                db.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sql.Identifier(self.schema)))
            db.execute(sql.SQL('SET LOCAL search_path TO {}, pg_catalog').format(sql.Identifier(self.schema)))
            yield PostgresQueries(db)

    @contextmanager
    def connection(self, *, write=False):
        if self.url:
            with self.postgres_connection(write=write) as db:
                yield db
            return
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA foreign_keys = ON')
            db.execute('PRAGMA busy_timeout = 5000')
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def initialize(self):
        schema = Path(__file__).with_name('schema.sql').read_text(encoding='utf-8')
        if self.url:
            with self.postgres_connection(write=True, initialize=True) as db:
                for statement in postgres_schema(schema).split(';'):
                    if statement.strip():
                        db.execute(statement)
                db.execute('''CREATE TABLE IF NOT EXISTS event_photos (
                    event_id BIGINT PRIMARY KEY REFERENCES event_logs(id),
                    extension TEXT NOT NULL CHECK(extension IN ('png', 'jpg')),
                    content BYTEA NOT NULL
                )''')
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        migrations = Path(__file__).with_name('migrate_v1_1.sql').read_text(encoding='utf-8')
        with closing(sqlite3.connect(self.path, timeout=5, isolation_level=None)) as db:
            db.execute('PRAGMA journal_mode = WAL')
            try:
                db.execute('BEGIN IMMEDIATE')
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
                for statement, table, column in re.findall(r'(ALTER TABLE (\w+) ADD COLUMN (\w+)[^;]+);', migrations):
                    if table in tables and column not in {row[1] for row in db.execute(f'PRAGMA table_info({table})')}:
                        db.execute(statement)
                for statement in schema.split(';'):
                    if statement.strip():
                        db.execute(statement)
                db.commit()
            except Exception:
                db.rollback()
                raise

    def create_session(self, user_id, config, *, tick_seconds=60, seed=None, now=None):
        session_id = uuid4().hex
        now = now or utc_now()
        state = WorldState.initial(config, secrets.randbits(63) if seed is None else seed)
        with self.connection(write=True) as db:
            # 一个游客同时只留一个在推进的存档：新建后把其它活跃存档暂停，避免旧存档在暗处继续跑。
            db.execute(
                """UPDATE sessions SET lifecycle='PAUSED', next_tick_at=NULL, updated_at=?
                   WHERE user_id=? AND lifecycle='ACTIVE' AND active_execution_id IS NULL""",
                (stamp(now), user_id),
            )
            db.execute(
                '''INSERT INTO sessions(
                    session_id, user_id, world_config_json, step_budget, rng_seed, next_tick_at,
                    time_scale_seconds, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                (session_id, user_id, config.model_dump_json(), config.chapter_step_budget, state.seed,
                 stamp(now + timedelta(seconds=tick_seconds)), tick_seconds, stamp(now), stamp(now)),
            )
            db.execute('INSERT INTO world_states VALUES (?, ?, ?, ?, ?, ?, ?, ?)', (session_id, *state_values(state)))
            add_message(db, session_id, 'character', f'这里是{config.character_init.name}。信号接通了，你听得到吗？')
        return session_id

    def list_sessions(self, user_id, limit=20):
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                '''SELECT session_id, world_config_json, chapter_index, step_count, lifecycle,
                          pet_status, time_scale_seconds, updated_at, created_at
                   FROM sessions WHERE user_id=? ORDER BY updated_at DESC LIMIT ?''',
                (user_id, limit),
            )]

    def activate_session(self, user_id, session_id, next_tick_at):
        """切回某个存档：把它恢复为 ACTIVE，并暂停同一游客的其它活跃存档。"""
        now = stamp(utc_now())
        with self.connection(write=True) as db:
            session = db.execute(
                'SELECT lifecycle FROM sessions WHERE session_id=? AND user_id=?', (session_id, user_id),
            ).fetchone()
            if session is None or session['lifecycle'] not in ('PAUSED', 'ACTIVE'):
                return None
            db.execute(
                """UPDATE sessions SET lifecycle='PAUSED', next_tick_at=NULL, updated_at=?
                   WHERE user_id=? AND session_id<>? AND lifecycle='ACTIVE' AND active_execution_id IS NULL""",
                (now, user_id, session_id),
            )
            db.execute(
                "UPDATE sessions SET lifecycle='ACTIVE', next_tick_at=?, updated_at=? WHERE session_id=?",
                (next_tick_at, now, session_id),
            )
            return 'ACTIVE'


class PostgresRow:
    def __init__(self, columns, values):
        self.columns = columns
        self.values = values

    def keys(self):
        return self.columns

    def __iter__(self):
        return iter(self.values)

    def __getitem__(self, key):
        return self.values[key if isinstance(key, int) else self.columns.index(key)]


def postgres_row(cursor):
    columns = [column.name for column in cursor.description] if cursor.description else []
    return lambda values: PostgresRow(columns, values)


class PostgresQueries:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, statement, params=None):
        # Application queries use SQLite-style positional parameters.
        return self.connection.execute(statement.replace('?', '%s') if params is not None else statement, params)


def postgres_schema(schema):
    timestamp = '''to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US') || '+00:00' '''
    return (schema
            .replace('INTEGER PRIMARY KEY AUTOINCREMENT', 'BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY')
            .replace('rng_seed INTEGER', 'rng_seed BIGINT')
            .replace('related_event_id INTEGER', 'related_event_id BIGINT')
            .replace('rng_roll REAL', 'rng_roll DOUBLE PRECISION')
            .replace('BOOLEAN DEFAULT 0', 'INTEGER DEFAULT 0')
            .replace('DATETIME DEFAULT CURRENT_TIMESTAMP', f'TEXT DEFAULT ({timestamp})')
            .replace('DATETIME', 'TEXT'))


def state_values(state):
    return (
        state.virtual_hour // 24 + 1, state.virtual_hour % 24, state.location_id,
        encode(state.attributes), encode(state.inventory), encode(state.shop_stocks), encode(state.npc_affinity),
    )


def read_session(db, session_id):
    return db.execute('SELECT * FROM sessions WHERE session_id = ?', (session_id,)).fetchone()


def read_world(db, session):
    row = db.execute('SELECT * FROM world_states WHERE session_id = ?', (session['session_id'],)).fetchone()
    if session['rng_algorithm'] != 'sha256_v1':
        raise ValueError('unsupported RNG algorithm')
    config = WorldConfig.model_validate_json(session['world_config_json'])
    state = WorldState(
        row['location_id'], json.loads(row['dynamic_state_json']), json.loads(row['inventory_json']),
        json.loads(row['shop_stocks_json']), json.loads(row['npc_affinity_json']),
        (row['virtual_day'] - 1) * 24 + row['virtual_hour'],
        session['rng_seed'], session['rng_step'], session['step_count'],
    )
    return config, state


def pending_decision(db, session_id):
    return db.execute(
        "SELECT * FROM pending_decisions WHERE session_id = ? AND status IN ('PENDING', 'RESOLVING')",
        (session_id,),
    ).fetchone()


def add_message(db, session_id, sender, content, *, kind='chat', decision_id=None, event_id=None, client_id=None, now=None):
    return db.execute(
        '''INSERT INTO chat_messages(
            session_id, sender, content, message_kind, related_decision_id, related_event_id, client_message_id, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id''',
        (session_id, sender, content, kind, decision_id, event_id, client_id, stamp(now or utc_now())),
    ).fetchone()[0]
