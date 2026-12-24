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
    details: dict | None = None


_recent: deque[Cue] = deque(maxlen=128)
_lock = Lock()


def clear():
    with _lock:
        _recent.clear()


def _valid(note):
    return isinstance(note, str) and re.fullmatch(r"\[Voice cues · [^\[\]\r\n]{1,768}\]", note)


def _numbers(data, keys):
    return {k: data[k] for k in keys if k in data and
            (data[k] is None or (type(data[k]) in (int, float) and abs(data[k]) <= 1000000))}


def _take(part):
    """Only display known fields. The source record can come from another client."""
    note = part.get("measurements")
    if not _valid(note):
        raise ValueError("Invalid voice note")
    # Older records may have timed peaks with no matched word. Leave history intact.
    note = re.sub(r" · possible emphasis at [^·\]]+(?= · |\])", "", note)
    if note == "[Voice cues]":
        raise ValueError("No usable voice cues")
    result = {"measurements": note}
    source = part.get("source") or {}
    if source.get("device") in ("Desktop", "Browser", "Mobile", "iPhone", "iPad", "iOS device",
                                 "Android device", "Android phone", "Android tablet"):
        mic = source.get("microphone")
        known = isinstance(mic, str) and re.fullmatch(r"Mic [A-F0-9]{6}", mic)
        result["source"] = {"device": source["device"], "microphone": mic if known else "unknown"}
    e = part.get("estimates") or {}
    if e.get("quality") in ("estimated", "uncertain"):
        common = ("medianHz", "paceWpm", "pitchSpanSt", "quietPercent", "levelRangeDb", "brightnessDb")
        values = _numbers(e, common + ("durationSeconds", "wordCount", "spokenMilliseconds", "pauses",
                          "pitchDriftSt", "finishSt", "rhythmPeaksPerActiveSecond", "periodicityPercent",
                          "jitterPercent", "shimmerPercent", "harmonicBalanceDb"))
        values["quality"] = e["quality"]
        values["flags"] = [flag for flag in ("low bandwidth", "abrupt change", "sustained drift",
                           "below recent bandwidth", "too short") if flag in (e.get("flags") or [])]
        if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d", str(e.get("recordedLocal"))):
            values["recordedLocal"] = e["recordedLocal"]
        if isinstance(e.get("recent"), dict):
            values["recent"] = _numbers(e["recent"], common + ("count",))
        result["estimates"] = values
    if isinstance(part.get("range"), dict):
        result["range"] = _numbers(part["range"], ("start", "end", "lineStart", "lineEnd"))
    if type(part.get("take")) is int and 1 <= part["take"] <= 128:
        result["take"] = part["take"]
    speakers = _speakers(part.get("speakers"))
    if speakers:
        result["speakers"] = speakers
    return result


def _speakers(data):
    if not isinstance(data, dict) or not isinstance(data.get("who"), list):
        return None

    def label(value):
        return isinstance(value, str) and re.fullmatch(
            r"(?:[\w '’.-]{1,40}|unclear: [\w '’.-]{1,32} or [\w '’.-]{1,32})", value)
    who = [{"speaker": w["speaker"], "percent": w["percent"], **({"usual": True} if w.get("usual") is True else {})}
           for w in data["who"][:8] if isinstance(w, dict) and label(w.get("speaker"))
           and type(w.get("percent")) is int and 0 <= w["percent"] <= 100]
    turns = [{"speaker": t["speaker"], "starts": t["starts"], **({"rough": True} if t.get("rough") is True else {})}
             for t in (data.get("turns") or [])[:40] if isinstance(t, dict) and label(t.get("speaker"))
             and isinstance(t.get("starts"), str) and 0 < len(t["starts"]) <= 160]
    maybe = data.get("maybe")
    return {"who": who, **({"turns": turns} if turns else {}),
            **({"maybe": maybe} if label(maybe) else {})} if who else None


def _details(parts, mixed):
    if not 1 <= len(parts) <= 128:
        raise ValueError("Invalid take count")
    scope = "dictated portion only" if mixed or len(parts) > 1 else "dictation"
    if len(parts) == 1:
        return dict(_take(parts[0]), scope=scope)
    return {"scope": scope, "measurements": f"[Voice cues · {len(parts)} dictated sections]",
            "segments": [_take(p) for p in parts]}


def put(data, *, from_relay=False):
    digest, note, thread = (data.get(key) for key in ("digest", "note", "thread"))
    if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        return False
    if not _valid(note):
        return False
    if thread is not None and not (isinstance(thread, str) and 0 < len(thread) <= 256):
        return False
    try:
        parts = data.get("segments")
        details = _details(parts if parts is not None else [dict(data, measurements=note)], parts is not None)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    with _lock:
        _recent.append(Cue(digest, details["measurements"], thread, time.time(), details=details))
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


def lookup(*, thread=None, message=None, with_time=False, detailed=False):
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

        def display(note, details=None):
            timed = f"{note[:-1]} · sent {local} host local time]" if with_time else note
            if not detailed:
                return timed
            return {**(details or {}), "note": timed, "sentLocal": local}

        data = json.loads(payload)
        text = data["text"].strip().replace("\r\n", "\n").replace("\r", "\n")
        # A recorder link can follow the voice links. Keep the original text for digest matching.
        tail = text
        clip = re.search(r"\n\n\[Recording\]\(t3-context://v1/screen-recording/(sr_[a-f0-9]{16})\)$", text)
        if clip and any(r.get("kind") == "screen-recording" and r.get("contextId") == clip[1]
                        for r in data["context"]["records"]):
            tail = text[:clip.start()].rstrip()
        refs = []
        while ref := re.search(r"\[Voice\]\(t3-context://v1/voice-cues/(vc_[a-f0-9]{24})\)$", tail):
            refs.append(ref[1])
            if len(refs) > 128:
                return None
            tail = tail[:ref.start()].rstrip()
        if refs:
            records = {r["contextId"]: r["payload"] for r in data["context"]["records"]
                       if r.get("kind") == "voice-cues"}
            parts, mixed = [], False
            for key in reversed(refs):
                fields = records[key]
                mixed |= fields.get("scope") == "dictated portion only"
                parts.extend(fields.get("segments", [fields]))
            details = _details(parts, mixed)
            return display(details["measurements"], details)
        digest = hashlib.sha256(text.encode()).hexdigest()
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        return None
    with _lock:
        for cue in _recent:
            if cue.message == mid:
                return display(cue.note, cue.details) if cue.digest == digest else None
        # A queued Send can beat analysis by a few seconds. An unscoped phone
        # upload or new draft needs a more distinctive match and a shorter window.
        matches = [cue for cue in _recent if not cue.message and cue.digest == digest
                   and (cue.thread == owner or (cue.thread is None and len(text) >= 16))
                   and -5 <= sent - cue.received <= (600 if cue.thread else 120)]
        if len(matches) != 1:
            return None
        matches[0].message = mid
        return display(matches[0].note, matches[0].details)
