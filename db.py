"""SQLite storage. Everything lives in one local file (data/raymont.db)."""
import os
import sqlite3
from flask import g

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("RAYMONT_DB", os.path.join(BASE_DIR, "data", "raymont.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS units (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    num_rooms INTEGER NOT NULL DEFAULT 8,
    beds_per_room INTEGER NOT NULL DEFAULT 1,
    gender_policy TEXT NOT NULL DEFAULT 'any',   -- any | female | male
    notes TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL,                          -- admin | ra
    unit_id INTEGER REFERENCES units(id),
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY,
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
    extra_json TEXT DEFAULT '{}',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS allocations (
    student_id INTEGER PRIMARY KEY REFERENCES students(id) ON DELETE CASCADE,
    unit_id INTEGER REFERENCES units(id),
    room_number INTEGER,
    locked INTEGER NOT NULL DEFAULT 0,
    method TEXT DEFAULT '',
    reason TEXT DEFAULT '',
    updated_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS student_notes (
    id INTEGER PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    unit_id INTEGER REFERENCES units(id),
    author_id INTEGER REFERENCES users(id),
    author_name TEXT,
    category TEXT NOT NULL DEFAULT 'General',
    severity TEXT NOT NULL DEFAULT 'Info',
    note TEXT NOT NULL,
    follow_up INTEGER NOT NULL DEFAULT 0,
    resolved INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS rounds (
    id INTEGER PRIMARY KEY,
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
    created_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_db():
    if "db" not in g:
        g.db = connect()
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    conn = connect()
    conn.executescript(SCHEMA)
    if conn.execute("SELECT COUNT(*) FROM units").fetchone()[0] == 0:
        for i in range(1, 15):
            conn.execute(
                "INSERT INTO units (id, name, num_rooms, beds_per_room) VALUES (?, ?, 8, 1)",
                (i, f"Unit {i}"),
            )
    conn.commit()
    conn.close()


def get_setting(key, default=None):
    row = get_db().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    db = get_db()
    db.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    db.commit()
