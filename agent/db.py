"""SQLite ledger: which footage exists and which seconds were already used."""
import sqlite3
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,          -- Dropbox path (display)
    product TEXT NOT NULL,              -- sub-folder name
    content_hash TEXT,
    duration REAL,
    width INTEGER, height INTEGER,
    has_audio INTEGER,
    indexed_at TEXT,
    missing INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    start REAL NOT NULL,
    end REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'free',  -- free | reserved | used
    run_id INTEGER,
    clip_no INTEGER
);
CREATE INDEX IF NOT EXISTS seg_status ON segments(status, source_id);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    run_date TEXT,
    started_at TEXT,
    product TEXT,
    status TEXT,                         -- running | done | partial | exhausted | failed
    note TEXT
);
CREATE TABLE IF NOT EXISTS products (
    name TEXT PRIMARY KEY,               -- folder name in Dropbox
    notes TEXT,                          -- from <product>/ข้อมูลสินค้า.txt
    info_hash TEXT,
    first_seen TEXT
);
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    run_id INTEGER,
    clip_no INTEGER,
    channel_id TEXT,
    asset_id TEXT,
    buffer_post_id TEXT,
    caption TEXT,
    overlay_json TEXT,
    created_at TEXT
);
"""


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def connect():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con
