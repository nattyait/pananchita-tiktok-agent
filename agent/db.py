"""SQLite ledger (v2): which footage exists and what was already used.

sources  – every video in Dropbox. kind = talk (main clip, used whole, once)
           or broll (no speech; cut into short segments, each used once).
segments – pieces of broll sources.
images   – product photos that can be inserted (may repeat on later days,
           never twice in the same run).
"""
import sqlite3
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS brand_media_tags (content_hash TEXT PRIMARY KEY, product TEXT);
CREATE TABLE IF NOT EXISTS voice_snips (
    id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, product TEXT NOT NULL,
    start REAL NOT NULL, end REAL NOT NULL, text TEXT, visual_ref INTEGER DEFAULT 0,
    UNIQUE(source_id, start)
);
CREATE TABLE IF NOT EXISTS voice_uses (snip_id INTEGER, channel_id TEXT, run_id INTEGER, clip_no INTEGER, used_at TEXT);
CREATE TABLE IF NOT EXISTS hand_uses (seg_id INTEGER, run_id INTEGER, clip_no INTEGER, used_at TEXT);
CREATE TABLE IF NOT EXISTS vo_combos (product TEXT, combo TEXT, UNIQUE(product, combo));
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    product TEXT NOT NULL,
    content_hash TEXT,
    duration REAL,
    width INTEGER, height INTEGER,
    has_audio INTEGER,
    kind TEXT,                     -- talk | broll
    speech_json TEXT,              -- [[start, end], ...] seconds of speech
    speech_secs REAL,
    status TEXT DEFAULT 'free',    -- talk only: free | reserved | used | promo_expired
    run_id INTEGER,
    clip_no INTEGER,
    indexed_at TEXT,
    missing INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    start REAL NOT NULL,
    end REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'free',
    run_id INTEGER,
    clip_no INTEGER
);
CREATE INDEX IF NOT EXISTS seg_status ON segments(status, source_id);
CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    product TEXT NOT NULL,
    content_hash TEXT,
    use_count INTEGER DEFAULT 0,
    last_run_id INTEGER,
    missing INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS image_uses (
    image_id INTEGER, run_id INTEGER, clip_no INTEGER, at REAL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    run_date TEXT,
    started_at TEXT,
    product TEXT,
    status TEXT,
    note TEXT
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
    for table, col, decl in (("images", "promo", "TEXT"), ("images", "promo_checked", "INTEGER DEFAULT 0"),
                             ("images", "expired", "INTEGER DEFAULT 0"), ("sources", "transcript_json", "TEXT")):
        try:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        except sqlite3.OperationalError:
            pass  # already there
    con.commit()
    return con
