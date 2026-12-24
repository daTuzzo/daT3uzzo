"""Private, per-install dictation samples. No browser route reads the saved text or audio."""
from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from contextlib import closing, contextmanager

from . import config

CAP = 512 * 1024**2
MAX_PCM = 900 * 32000
_saving_changed_ms = 0
LABELS = ("Neutral", "Emphatic", "Frustrated", "Sarcastic", "Excited")
MODEL_NAME = "vosk-model-small-en-us-0.15"


@contextmanager
def archive():
    folder = config.data_dir() / "dictation"
    folder.mkdir(mode=0o700, exist_ok=True)
    file = folder / "archive.sqlite"
    with closing(sqlite3.connect(file)) as db:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA auto_vacuum=FULL")
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        db.execute(f"PRAGMA max_page_count={CAP // page_size}")
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS preferences(
                id INTEGER PRIMARY KEY, saving INTEGER DEFAULT 0, timing INTEGER DEFAULT 0,
                generation INTEGER DEFAULT 0, model TEXT)""")
            db.execute("INSERT OR IGNORE INTO preferences(id) VALUES(1)")
            db.execute("""CREATE TABLE IF NOT EXISTS samples(
                id TEXT PRIMARY KEY, created REAL, size INTEGER, label TEXT, vector TEXT,
                data TEXT, pcm BLOB)""")
            yield db
    if file.exists():
        file.chmod(0o600)


def phone_preferences(upload_ms=None):
    """Read the recording generation without creating or updating an archive."""
    path = config.data_dir() / "dictation" / "archive.sqlite"
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.1)) as db:
            timing, saving, generation = db.execute(
                "SELECT timing,saving,generation FROM preferences WHERE id=1").fetchone() or (0, 0, None)
            # An unpaired upload can reach this pipe only after transcription finishes.
            eligible = saving and type(upload_ms) is int and upload_ms > _saving_changed_ms
            return bool(timing), generation if eligible else None
    except sqlite3.Error:
        return False, None


def timing_enabled():
    return phone_preferences()[0]


def phone_recording(offset):
    """Local replay only. Never return saved audio over the helper socket."""
    path = config.data_dir() / "dictation" / "archive.sqlite"
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("""SELECT created,pcm FROM samples
            WHERE json_extract(data, '$.measurements.source.device')='Mobile'
            ORDER BY created DESC LIMIT 1 OFFSET ?""", (offset,)).fetchone()


def state(db):
    saving, timing, generation, model = db.execute(
        "SELECT saving,timing,generation,model FROM preferences WHERE id=1").fetchone()
    count, size, tagged = db.execute(
        "SELECT count(*),coalesce(sum(size),0),count(label) FROM samples").fetchone()
    return dict(saving=bool(saving), timing=bool(timing), generation=generation,
                count=count, size=size, tagged=tagged, model=json.loads(model) if model else None)


def sample_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
        raise ValueError("Invalid sample id")
    return value


def control(msg):
    global _saving_changed_ms
    with archive() as db:
        action = msg["action"]
        if action in ("saving", "timing") and type(msg.get("on")) is bool:
            db.execute(f"UPDATE preferences SET {action}=?, generation=generation+1", (msg["on"],))
        elif action == "erase":
            db.execute("DELETE FROM samples")
            db.execute("UPDATE preferences SET generation=generation+1, model=NULL")
        elif action == "label" and msg["label"] in (*LABELS, None):
            key = sample_id(msg["id"])
            previous = db.execute("SELECT label FROM samples WHERE id=?", (key,)).fetchone()
            db.execute("UPDATE samples SET label=? WHERE id=?", (msg["label"], key))
            if previous and previous[0] and previous[0] != msg["label"]:
                db.execute("UPDATE preferences SET model=NULL")
        elif action != "status":
            raise ValueError("Unknown action")
        if action in ("saving", "erase"):
            _saving_changed_ms = time.time_ns() // 1_000_000
        return state(db)


def store(generation, msg, pcm, timings):
    if not 0 < len(pcm) <= MAX_PCM or len(pcm) % 2:
        raise ValueError("Invalid audio")
    key = sample_id(msg["id"])
    data = {field: msg[field] for field in ("raw", "cleaned", "measurements")}
    if any(not isinstance(s, str) or not s.strip() or len(s) > 60000 for s in (data["raw"], data["cleaned"])):
        raise ValueError("Missing dictated text")
    vector = msg.get("vector")
    if vector is not None and not (isinstance(vector, list) and len(vector) == 12 and
                                   all(type(x) in (float, int) and math.isfinite(x) for x in vector)):
        raise ValueError("Invalid measurements")
    metadata = json.dumps(dict(data, timings=timings), allow_nan=False, ensure_ascii=False)
    size = len(pcm) + len(metadata.encode()) + 1024
    with archive() as db:
        before = state(db)
        if not before["saving"] or generation != before["generation"]:
            return False
        # Reserve space for database pages and indexes. The SQLite page limit is a hard stop.
        total, count = before["size"] + size, before["count"] + 1
        while total > CAP - min(CAP // 10, 8 * 1024**2) or count > 1024:
            oldest = db.execute("SELECT id,size,label FROM samples ORDER BY created LIMIT 1").fetchone()
            if not oldest:
                return False
            db.execute("DELETE FROM samples WHERE id=?", (oldest[0],))
            if oldest[2]:
                db.execute("UPDATE preferences SET model=NULL")
            total -= oldest[1]
            count -= 1
        db.execute("INSERT INTO samples VALUES(?,?,?,NULL,?,?,?)",
                   (key, time.time(), size, json.dumps(vector) if vector else None, metadata, pcm))
        return True
