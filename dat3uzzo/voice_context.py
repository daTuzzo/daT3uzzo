"""Short-lived delivery notes. T3 owns the message and its text."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections import deque
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from threading import Lock

from . import config


@dataclass
class Cue:
    digest: str
    note: str
    thread: str | None
    received: float
    message: str | None = None


_recent: deque[Cue] = deque(maxlen=128)
_lock = Lock()


def clear():
    with _lock:
        _recent.clear()


def _valid(note):
    return isinstance(note, str) and re.fullmatch(r"\[Voice cues · [^\[\]\r\n]{1,768}\]", note)


def put(data):
    digest, note, thread = (data.get(key) for key in ("digest", "note", "thread"))
    if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        return False
    if not _valid(note):
        return False
    if thread is not None and not (isinstance(thread, str) and 0 < len(thread) <= 256):
        return False
    with _lock:
        _recent.append(Cue(digest, note, thread, time.time()))
    return True


def _message(thread, message):
    key = thread or message
    if bool(thread) == bool(message) or not isinstance(key, str) or len(key) > 256:
        return None
    path = config.t3_home() / "userdata" / "statev2.sqlite"
    query = """SELECT thread_id, message_id, created_at, payload_json
               FROM orchestration_v2_projection_messages WHERE role='user' AND """
    query += "thread_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1" if thread else "message_id=?"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
        return db.execute(query, (key,)).fetchone()


def lookup(*, thread=None, message=None, with_time=False):
    with _lock:
        while _recent and time.time() - _recent[0].received > 86400:
            _recent.popleft()
    try:
        row = _message(thread, message)
        if not row:
            return None
        owner, mid, created, payload = row
        instant = datetime.fromisoformat(created.replace("Z", "+00:00"))
        sent = instant.timestamp()
        local = instant.astimezone().strftime("%H:%M")

        def display(note):
            return f"{note[:-1]} · sent {local} host local time]" if with_time else note

        data = json.loads(payload)
        text = data["text"].strip().replace("\r\n", "\n").replace("\r", "\n")
        ref = re.search(r"\[Voice\]\(t3-context://v1/voice-cues/(vc_[a-f0-9]{24})\)$", text)
        if ref:
            for record in data.get("context", {}).get("records", []):
                if record.get("kind") == "voice-cues" and record.get("contextId") == ref[1]:
                    note = record.get("payload", {}).get("measurements")
                    return display(note) if _valid(note) else None
            return None
        digest = hashlib.sha256(text.encode()).hexdigest()
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        return None
    with _lock:
        for cue in _recent:
            if cue.message == mid:
                return display(cue.note) if cue.digest == digest else None
        # A queued Send can beat analysis by a few seconds. An unscoped phone
        # upload or new draft needs a more distinctive match and a shorter window.
        matches = [cue for cue in _recent if not cue.message and cue.digest == digest
                   and (cue.thread == owner or (cue.thread is None and len(text) >= 16))
                   and -5 <= sent - cue.received <= (600 if cue.thread else 120)]
        if len(matches) != 1:
            return None
        matches[0].message = mid
        return display(matches[0].note)
