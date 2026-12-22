"""Database layer.

- If the DATABASE_URL environment variable is set (e.g. a Neon / Supabase /
  Render Postgres connection string), the app uses that shared PostgreSQL
  database. This is how the hosted version works, so everyone sees the same data.
- Otherwise it falls back to a local SQLite file (data/raymont.db), handy for
  trying the app on one computer.

The rest of the app writes SQL with `?` placeholders and reads rows as
row["column"] (or row[0]); this module makes both databases behave the same.
"""
import os
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from flask import g

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("RAYMONT_DB", os.path.join(BASE_DIR, "data", "raymont.db"))
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
if DATABASE_URL.startswith("postgres://"):  # some hosts still hand out the old scheme
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]
IS_POSTGRES = DATABASE_URL.startswith("postgresql://")

TZ = ZoneInfo(os.environ.get("APP_TIMEZONE", "Australia/Brisbane"))


def now_local():
    """Current time in the college's time zone, as text (servers run on UTC)."""
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def today_local():
    return datetime.now(TZ).date()


def _schema():
    pk = "SERIAL PRIMARY KEY" if IS_POSTGRES else "INTEGER PRIMARY KEY"
    return f"""
CREATE TABLE IF NOT EXISTS units (
    id {pk},
    name TEXT NOT NULL,
    num_rooms INTEGER NOT NULL DEFAULT 8,
    beds_per_room INTEGER NOT NULL DEFAULT 1,
    gender_policy TEXT NOT NULL DEFAULT 'any',
    notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS users (
    id {pk},
    username TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    unit_id INTEGER REFERENCES units(id),
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS students (
    id {pk},
    student_code TEXT,
    name TEXT NOT NULL,
    email TEXT DEFAULT '',
    phone TEXT DEFAULT '',
    gender TEXT DEFAULT '',
    year_level TEXT DEFAULT '',
    course TEXT DEFAULT '',
    faculty TEXT DEFAULT '',
    hobbies TEXT DEFAULT '',
    personality TEXT DEFAULT '',
    sleep_schedule TEXT DEFAULT '',
    cleanliness TEXT DEFAULT '',
    noise_tolerance TEXT DEFAULT '',
    social_level TEXT DEFAULT '',
    home_location TEXT DEFAULT '',
    preferred_with TEXT DEFAULT '',
    avoid_with TEXT DEFAULT '',
    other_info TEXT DEFAULT '',
    extra_json TEXT DEFAULT '{{}}',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS allocations (
    student_id INTEGER PRIMARY KEY REFERENCES students(id) ON DELETE CASCADE,
    unit_id INTEGER REFERENCES units(id),
    room_number INTEGER,
    locked INTEGER NOT NULL DEFAULT 0,
    method TEXT DEFAULT '',
    reason TEXT DEFAULT '',
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS student_notes (
    id {pk},
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    unit_id INTEGER REFERENCES units(id),
    author_id INTEGER REFERENCES users(id),
    author_name TEXT,
    category TEXT NOT NULL DEFAULT 'General',
    severity TEXT NOT NULL DEFAULT 'Info',
    note TEXT NOT NULL,
    follow_up INTEGER NOT NULL DEFAULT 0,
    resolved INTEGER NOT NULL DEFAULT 0,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS rounds (
    id {pk},
    unit_id INTEGER NOT NULL REFERENCES units(id),
    author_id INTEGER REFERENCES users(id),
    author_name TEXT,
    round_date TEXT NOT NULL,
    start_time TEXT,
    end_time TEXT,
    areas_checked TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'All clear',
    observations TEXT DEFAULT '',
    actions_taken TEXT DEFAULT '',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS interviews (
    id {pk},
    status TEXT NOT NULL DEFAULT 'draft',
    name TEXT DEFAULT '',
    details_json TEXT DEFAULT '{{}}',
    summary TEXT DEFAULT '',
    transcript TEXT DEFAULT '',
    consent_at TEXT,
    student_id INTEGER REFERENCES students(id),
    author_id INTEGER REFERENCES users(id),
    author_name TEXT,
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS duty_weeks (
    id {pk},
    week_start TEXT NOT NULL,
    semester TEXT NOT NULL DEFAULT '',
    label TEXT DEFAULT '',
    needed INTEGER NOT NULL DEFAULT 2,
    notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS duty_prefs (
    user_id INTEGER NOT NULL REFERENCES users(id),
    week_id INTEGER NOT NULL REFERENCES duty_weeks(id) ON DELETE CASCADE,
    pref TEXT NOT NULL,
    updated_at TEXT,
    PRIMARY KEY (user_id, week_id)
);
CREATE TABLE IF NOT EXISTS duty_exceptions (
    user_id INTEGER NOT NULL REFERENCES users(id),
    semester TEXT NOT NULL,
    min_picks INTEGER NOT NULL,
    PRIMARY KEY (user_id, semester)
);
CREATE TABLE IF NOT EXISTS duty_assignments (
    week_id INTEGER NOT NULL REFERENCES duty_weeks(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    PRIMARY KEY (week_id, user_id)
);
CREATE TABLE IF NOT EXISTS activity_log (
    id {pk},
    at TEXT NOT NULL,
    user_id INTEGER REFERENCES users(id),
    user_name TEXT,
    role TEXT,
    kind TEXT NOT NULL,
    what TEXT NOT NULL,
    student_id INTEGER,
    ip TEXT DEFAULT '',
    device TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS activity_log_at ON activity_log (at);
"""


class Row(dict):
    """A dict that also allows row[0]-style access, like sqlite3.Row."""

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class Cursor:
    def __init__(self, cur):
        self._cur = cur

    def _wrap(self, row):
        if row is None:
            return None
        if isinstance(row, Row):
            return row
        cols = [d[0] for d in self._cur.description]
        return Row(zip(cols, row))

    def fetchone(self):
        return self._wrap(self._cur.fetchone())

    def fetchall(self):
        return [self._wrap(r) for r in self._cur.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class Connection:
    def __init__(self):
        if IS_POSTGRES:
            import psycopg
            self._conn = psycopg.connect(DATABASE_URL, connect_timeout=15)
        else:
            os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
            self._conn = sqlite3.connect(DB_PATH)
            self._conn.execute("PRAGMA foreign_keys = ON")

    def execute(self, sql, params=()):
        if IS_POSTGRES:
            sql = sql.replace("%", "%%").replace("?", "%s")
        cur = self._conn.cursor()
        cur.execute(sql, tuple(params))
        return Cursor(cur)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def connect():
    return Connection()


def get_db():
    if "db" not in g:
        g.db = connect()
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        try:
            if _exc is not None:
                conn.rollback()
        finally:
            conn.close()


def init_db():
    conn = connect()
    for stmt in _schema().split(";"):
        if stmt.strip():
            conn.execute(stmt)
    conn.commit()
    # columns added after the first release (safe to run every start)
    for col, decl in [("must_change_password", "INTEGER NOT NULL DEFAULT 0"),
                      ("reset_requested", "TEXT"),
                      ("last_login", "TEXT")]:
        try:
            if IS_POSTGRES:
                conn.execute(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {col} {decl}")
            else:
                cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)")]
                if col not in cols:
                    conn.execute(f"ALTER TABLE users ADD COLUMN {col} {decl}")
            conn.commit()
        except Exception:  # noqa: BLE001
            conn.rollback()
    if conn.execute("SELECT COUNT(*) FROM units").fetchone()[0] == 0:
        for i in range(1, 15):
            conn.execute("INSERT INTO units (id, name, num_rooms, beds_per_room) VALUES (?, ?, 8, 1)",
                         (i, f"Unit {i}"))
        if IS_POSTGRES:  # keep the id sequence ahead of the ids we inserted by hand
            conn.execute("SELECT setval(pg_get_serial_sequence('units','id'), (SELECT MAX(id) FROM units))")
        conn.commit()
    conn.close()


def get_setting(key, default=None):
    row = get_db().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    d = get_db()
    d.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    d.commit()
