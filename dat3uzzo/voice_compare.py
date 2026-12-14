"""Compare saved acoustic estimates by recording source, without fetching message text or audio."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict, deque
from contextlib import closing
from statistics import median, mean

from . import config, voice_context


def records():
    path = config.t3_home() / "userdata" / "statev2.sqlite"
    query = """WITH recent AS (
        SELECT rowid AS seq, created_at, payload_json FROM orchestration_v2_projection_messages
        WHERE role='user' ORDER BY rowid DESC LIMIT 5000
    )
    SELECT seq, json_extract(r.value,'$.contextId'), json_extract(r.value,'$.payload')
    FROM recent, json_each(payload_json, '$.context.records') AS r
    WHERE r.type='object' AND json_extract(r.value,'$.kind')='voice-cues'
    ORDER BY created_at, seq, r.key"""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
        yield from db.execute(query)


def compare(rows):
    seen, groups, batch = set(), defaultdict(list), []
    pool, history = deque(maxlen=32), defaultdict(lambda: deque(maxlen=32))
    errors = defaultdict(list)
    last = None
    skipped = 0

    def finish():
        # Hold out the entire message. Takes from the same draft cannot predict one another.
        for key, values in batch:
            prior = list(history[key])
            if len(prior) == 32 and any(source != key for source, _ in pool):
                choices = {"pooled32": [hz for _, hz in pool],
                           "same6": prior[-6:], "same16": prior[-16:], "same32": prior}
                errors[key].append({name: abs(median(hz) - values["medianHz"])
                                    for name, hz in choices.items()})
        for key, values in batch:
            groups[key].append(values)
            history[key].append(values["medianHz"])
            pool.append((key, values["medianHz"]))
        batch.clear()

    for seq, identifier, payload in rows:
        if seq != last:
            finish()
            last = seq
        if not identifier or identifier in seen:
            continue
        seen.add(identifier)
        try:
            data = json.loads(payload)
            parts = data.get("segments", [data])
            for part in parts[:128]:
                take = voice_context._take(part)
                source, e = take.get("source"), take.get("estimates", {})
                if (not source or e.get("quality") != "estimated" or
                        (e.get("durationSeconds") or 0) < 4 or (e.get("medianHz") or 0) <= 0):
                    skipped += 1
                    continue
                key = source["device"] + " / " + source["microphone"]
                batch.append((key, e))
        except (ValueError, KeyError, TypeError, AttributeError):
            skipped += 1
    finish()
    result = {}
    for key, clips in groups.items():
        medians = {}
        for name in ("medianHz", "paceWpm", "pitchSpanSt", "levelRangeDb", "brightnessDb"):
            values = [row[name] for row in clips if row.get(name) is not None]
            if values:
                medians[name] = round(median(values), 2)
        held = errors[key]
        result[key] = {"usable": len(clips), "medians": medians, "heldOutTakes": len(held)}
        if len(held) >= 6:
            result[key]["meanAbsoluteErrorHz"] = {
                name: round(mean(row[name] for row in held), 2) for name in held[0]}
    return {"sources": result, "unassignedOrUnusable": skipped}


if __name__ == "__main__":
    print(json.dumps(compare(records()), indent=2))
