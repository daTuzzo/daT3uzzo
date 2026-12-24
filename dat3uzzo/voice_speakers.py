"""Tell the voices in a dictation apart. Audio and voiceprints never leave this computer.

Pitch and pace overlap too much between people, so this compares neural voiceprints of short
windows. Chat context only receives a letter or a name the user typed, never a voiceprint.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import tempfile
import subprocess
import threading
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from functools import lru_cache

from . import config

MODEL = "nemo_en_titanet_small.onnx"
MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/" + MODEL)
MODEL_SHA256 = "ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e"
WORDS_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
WORDS_SHA256 = "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498"
RATE = 16000
FRAME = 480
WINDOW, HOP = 1.6, 0.8
SWITCH_COST = 0.5       # evidence needed before the decoder changes voice
MIN_WINDOWS = 4         # an unknown second voice needs about 3 s of speech
MIN_SECONDS = 2.5       # less actual sound than this is reported, but not saved as a person
SPLIT = 0.5             # two groups closer than this are one person
MATCH, NEW = 0.55, 0.35
MAX_VOICES, MAX_TURNS, MAX_MICS = 12, 40, 6
WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")

executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voices")
_lock = threading.Lock()
_generation = 0


def model_path():
    return config.data_dir() / MODEL


def available():
    from importlib.util import find_spec
    return model_path().is_file() and bool(find_spec("sherpa_onnx")) and bool(find_spec("numpy"))


@lru_cache(maxsize=1)
def _extractor():
    import sherpa_onnx
    return sherpa_onnx.SpeakerEmbeddingExtractor(sherpa_onnx.SpeakerEmbeddingExtractorConfig(
        model=str(model_path()), num_threads=2, provider="cpu"))


def _unit(v):
    import numpy as np
    return v / (np.linalg.norm(v, axis=-1, keepdims=True) + 1e-9)


# --- saved voices -----------------------------------------------------------------------------

def _file():
    return config.data_dir() / "dictation" / "voices.json"


def _read():
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
        if isinstance(data.get("voices"), list):
            return {"on": data.get("on") is True, "next": int(data.get("next", 0)), "voices": data["voices"],
                    "last": data.get("last"), "undo": data.get("undo")}
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return {"on": False, "next": 0, "voices": [], "last": None, "undo": None}


def _write(data):
    path = _file()
    path.parent.mkdir(mode=0o700, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix="voices-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(data, file)
        os.replace(name, path)
    except BaseException:
        os.unlink(name)
        raise


def active():
    return _read()["on"] and available()


def summary():
    """For the settings page. Voiceprints stay in the file."""
    data = _read()
    usual, last = _usual(data["voices"]), data["last"]
    return {"available": available(), "on": data["on"], "undo": bool(data["undo"]),
            "last": last and {"voice": last["voice"], "at": time.strftime("%H:%M", time.localtime(last["at"])),
                              "stamp": last["at"], "seconds": round(last["seconds"])}, "voices": [
        {"id": v["id"], "name": v.get("name"), "usual": v is usual, "takes": v["takes"],
         "minutes": round(v["seconds"] / 60, 1)} for v in data["voices"]]}


def control(msg):
    global _generation
    with _lock:
        data = _read()
        action = msg["action"]
        if action == "voices" and type(msg.get("on")) is bool:
            data["on"] = msg["on"]
            if not data["on"]:
                _clear_last(data)
        elif action == "voice.was":
            last = data["last"]
            if not last or msg.get("stamp", last["at"]) != last["at"]:
                raise ValueError("Recording no longer available")
            _correct(data, msg["voice"])
        elif action == "voice.undo":
            undo = data["undo"]
            if not undo:
                raise ValueError("No lesson to undo")
            _restore(data, undo["before"])
            last = data["last"] or undo.get("take")
            if last and last["voice"] == undo["before"]["id"]:
                last.update(voice=None, before=None)
            data.update(undo=None, last=last)
        elif action in ("voice.name", "voice.forget"):
            voice = next((v for v in data["voices"] if v["id"] == msg.get("voice")), None)
            if voice is None:
                raise ValueError("Unknown voice")
            if action == "voice.forget":
                data["voices"].remove(voice)
                data.update(last=None, undo=None)
            else:
                # The name goes into chat context, so keep it to a plain label.
                name = " ".join(re.sub(r"[^\w '’.-]", " ", str(msg.get("name") or "")).split())[:32]
                voice["name"] = name or None
        elif action == "erase":
            data.update(voices=[], next=0, last=None, undo=None)
        else:
            raise ValueError("Unknown action")
        _write(data)
        if action in ("erase", "voice.forget") or (action == "voices" and not data["on"]):
            _generation += 1


def _restore(data, before):
    voice = next(v for v in data["voices"] if v["id"] == before["id"])
    if before["prints"]:
        name = voice.get("name")
        voice.clear()
        voice.update(copy.deepcopy(before), name=name)
    else:
        data["voices"].remove(voice)


def _new_voice(data):
    if len(data["voices"]) >= MAX_VOICES:
        raise ValueError("Forget a voice before adding another")
    voice = {"id": _letter(data["next"]), "name": None, "takes": 0, "seconds": 0.0, "prints": {}}
    data["next"] += 1
    data["voices"].append(voice)
    return voice


def _correct(data, key):
    """Only explicit confirmation can replace an existing print, including a polluted one."""
    last = data["last"]
    before = last.get("before")
    if before and (before["prints"] or key != last["voice"]):
        _restore(data, before)
    voice = _new_voice(data) if key == "new" else next((v for v in data["voices"] if v["id"] == key), None)
    if not voice:
        raise ValueError("Unknown voice")
    prior = before if before and key == last["voice"] else copy.deepcopy(voice)
    data["undo"] = {"before": prior, "take": dict(last, voice=None, before=None)}
    # A short clip is too weak to stand alone, so it only pulls the old print halfway.
    keep = 0.0 if last["seconds"] >= 8 else last["seconds"]
    _enrol(voice, last["kind"], last["print"], last["seconds"], keep)
    voice.update(takes=prior["takes"] + 1, seconds=prior["seconds"] + last["seconds"])
    data["last"] = None


def _usual(voices):
    return max(voices, key=lambda v: v["seconds"], default=None)


def _letter(n):
    return chr(65 + n % 26) + (str(n // 26 + 1) if n >= 26 else "")


# --- audio to windows -------------------------------------------------------------------------

class Scanner:
    """Voiceprint of each overlapping window. push() can run while the person still speaks."""

    def __init__(self):
        self.generation = _generation
        self.pending, self.frames, self.levels, self.windows, self.next = b"", [], [], [], 0
        self.broken = False

    def push(self, pcm):
        try:
            self._push(pcm)
        except Exception:
            # A gap in the audio would shift every later turn.
            self.broken = True
            raise

    def _push(self, pcm):
        import numpy as np
        data = self.pending + bytes(pcm)
        size = len(data) // (FRAME * 2) * FRAME * 2
        self.pending = data[size:]
        if not size:
            return
        x = np.frombuffer(data[:size], np.int16).astype(np.float32).reshape(-1, FRAME) / 32768
        self.frames.append(x)
        self.levels.append(20 * np.log10(np.sqrt((x ** 2).mean(1)) + 1e-6))
        self._run()

    def _run(self):
        import numpy as np
        if len(self.frames) > 1:
            self.frames, self.levels = [np.concatenate(self.frames)], [np.concatenate(self.levels)]
        frames, levels = self.frames[0], self.levels[0]
        voiced = levels > np.percentile(levels, 90) - 22
        while True:
            start = self.next * HOP
            a, b = round(start * RATE / FRAME), round((start + WINDOW) * RATE / FRAME)
            if b > len(frames):
                return
            self.next += 1
            keep = voiced[a:b]
            if keep.sum() * FRAME < 0.6 * RATE:
                continue
            stream = _extractor().create_stream()
            stream.accept_waveform(RATE, frames[a:b][keep].reshape(-1))
            stream.input_finished()
            vector = np.array(_extractor().compute(stream), dtype=np.float32)
            self.windows.append((start, float(keep.sum() * FRAME / RATE), _unit(vector)))


# --- windows to turns -------------------------------------------------------------------------

def _decode(score):
    import numpy as np
    count, voices = score.shape
    best, back = score[0].copy(), np.zeros((count, voices), int)
    for i in range(1, count):
        j = int(np.argmax(best))
        back[i] = np.where(best >= best[j] - SWITCH_COST, np.arange(voices), j)
        best = np.maximum(best, best[j] - SWITCH_COST) + score[i]
    path = np.zeros(count, int)
    path[-1] = int(np.argmax(best))
    for i in range(count - 1, 0, -1):
        path[i - 1] = back[i][path[i]]
    return path


def _split(E, prints=()):
    """The best two-voice reading of these windows, or None when one voice explains them."""
    import numpy as np
    if len(E) < 2 * MIN_WINDOWS:
        return None
    padded = np.concatenate([E[:1], E, E[-1:]])
    smooth = _unit(padded[:-2] + padded[1:-1] + padded[2:])
    a = smooth[np.argmin(smooth @ _unit(E.mean(0)))]
    b = smooth[np.argmin(smooth @ a)]
    labels = None
    for _ in range(12):
        update = _decode(E @ np.stack([a, b]).T)
        if min((update == 0).sum(), (update == 1).sum()) < MIN_WINDOWS:
            return None
        if labels is not None and (update == labels).all():
            break
        labels = update
        a, b = _unit(E[labels == 0].mean(0)), _unit(E[labels == 1].mean(0))
    if float(a @ b) < SPLIT:
        return labels
    if len(prints) >= 2:
        # A shared channel can pull both groups towards one print. Keep the split
        # only if two different saved voices distinguish opposite groups.
        left, right = np.array([[(p @ c).max() for p in prints] for c in (a, b)])
        if ((left >= .50) & (left - right >= .12)).any() and ((right >= .50) & (right - left >= .12)).any():
            return labels
    return None


def _prints(voice, kind=None):
    import numpy as np
    prints = voice["prints"]
    values = [prints[kind]] if kind in prints else prints.values()
    return [np.asarray(p, dtype=np.float32) for p in values]


def _groups(E, prints):
    """Cluster the take, using saved voices to check a close first split."""
    import numpy as np
    groups, done = [np.arange(len(E))], []
    while groups and len(groups) + len(done) < 4:
        group = groups.pop(0)
        labels = _split(E[group], prints if len(group) == len(E) else ())
        if labels is None:
            done.append(group)
        else:
            groups += [group[labels == 0], group[labels == 1]]
    return np.stack([_unit(E[g].mean(0)) for g in done + groups])


def segment(E, voices=(), kind=None):
    """Label each window. Voices saved earlier can claim shorter turns than an unknown voice."""
    import numpy as np
    prints = [np.stack(_prints(v, kind)) for v in voices if v["prints"]]
    centers = _groups(E, prints)
    alone = _decode(E @ centers.T) if len(centers) > 1 else np.zeros(len(E), int)
    if not prints:
        return alone
    # Every saved voice competes for every window. The average of a group that mixes two people
    # resembles both, so it cannot show which saved voices are present.
    fresh = [c for c in centers if max(float((p @ c).max()) for p in prints) < NEW]
    score = np.stack([(E @ p.T).max(1) for p in prints] + [E @ c for c in fresh], 1)
    states = list(range(score.shape[1]))
    while len(states) > 1:
        labels = _decode(score[:, states])
        weak = []
        for n, state in enumerate(states):
            own = labels == n
            rest = np.delete(score[:, states], n, 1).max(1)
            lead = float((score[own, state] - rest[own]).mean()) if own.any() else -1.0
            if lead < 0.12 or not (own[1:] & own[:-1]).any():
                weak.append((lead, n))
        if not weak:
            break
        states.pop(min(weak)[1])
    if len(states) == 1:
        return alone
    # Compare again inside the take, where everyone shares one microphone and room.
    for _ in range(3):
        centers = np.stack([_unit(E[labels == n].mean(0)) for n in range(len(states))])
        update = _decode(E @ centers.T)
        if len(set(update.tolist())) < len(states):
            break
        labels = update
    return labels


def _turns(scan, labels):
    """Merge windows into turns and move each change to the quietest nearby moment."""
    import numpy as np
    levels = scan.levels[0]
    starts = [w[0] for w in scan.windows]
    turns = [[int(labels[0]), 0.0, None]]
    for i in range(1, len(labels)):
        if labels[i] == labels[i - 1]:
            continue
        lo = starts[i - 1] + WINDOW / 2 - 0.4
        hi = max(starts[i] + WINDOW / 2 + 0.4, lo + 0.3)
        a, b = round(lo * RATE / FRAME), min(len(levels) - 5, round(hi * RATE / FRAME))
        middle = (starts[i - 1] + starts[i] + WINDOW) / 2
        # With no dip in level, keep the midpoint between window centres.
        frame = min(range(a, b), key=lambda k: (levels[k:k + 5].mean(),
                                               abs((k + 2.5) * FRAME / RATE - middle)), default=None)
        change = (frame + 2.5) * FRAME / RATE if frame is not None else middle
        turns[-1][2] = change
        turns.append([int(labels[i]), change, None])
    turns[-1][2] = len(levels) * FRAME / RATE
    return turns


def _enrol(voice, kind, vector, spoken, keep=0.0):
    """Set a voiceprint. keep is the weight in seconds of the one already there."""
    import numpy as np
    prints = voice["prints"]
    mean = np.asarray(vector) * spoken + (np.asarray(prints[kind]) * keep if keep and kind in prints else 0)
    prints[kind] = [round(float(x), 5) for x in _unit(mean)]
    heard = voice.setdefault("heard", {})
    heard[kind] = round(spoken + (keep if kind in prints else 0), 1)
    for extra in [k for k in prints if k not in ("desktop", "phone", kind)][:-MAX_MICS]:
        del prints[extra]
        heard.pop(extra, None)


def _settles(voice, kind, scores, spoken):
    """The first take makes a weak voiceprint. Let it grow to 45 s, only while nobody else saved
    comes close. After that, or near another person, only a confirmation changes it."""
    heard = voice.get("heard", {}).get(kind)
    rival = scores[1][0] if len(scores) > 1 else -1
    return heard is not None and heard < 45 and spoken >= MIN_SECONDS and scores[0][0] >= .60 and rival < NEW


def _match(scores, saved, kind, count):
    """Compare like microphones first. A plausible rival can veto a one-speaker reading."""
    if not scores:
        return None, []
    best, index = scores[0]
    second = scores[1][0] if len(scores) > 1 else -1
    same = len(scores) > 1 and all(kind in saved[n]["prints"] for _, n in scores[:2])
    lead = .12 if same and count >= MIN_WINDOWS else .20
    # A mixed take can have a large lead and still resemble both people.
    mixed = second >= .45 and best < .80
    if kind in saved[index]["prints"] and not same:
        # A rival known only on another input is at a disadvantage on this one.
        mixed = second >= NEW
    if mixed and same:
        # Even a solo voice projects onto a similar print. Only count the excess as a rival.
        a, b = (_prints(saved[n], kind)[0] for _, n in scores[:2])
        mixed = second - best * float(a @ b) >= .18
    # With one person saved there is no rival to compare, so a short take needs a closer match.
    minimum = MATCH if len(scores) >= 2 or count >= MIN_WINDOWS else .60
    if count >= 2 and best >= minimum and best - second >= lead and not mixed:
        return saved[index], []
    candidates = [saved[n].get("name") or "voice " + saved[n]["id"]
                  for score, n in scores[:2] if score >= NEW]
    return None, sorted(candidates) if len(candidates) == 2 else []


def _contrast(groups, found, fits, saved):
    """On a shared mic, compare each speaker's scores across two distinct groups."""
    for label, other in (groups, groups[::-1]):
        if found[label] or not found[other] or len(fits[label]) < 2:
            continue
        # A microphone may favour one print in both groups. Require an independent
        # lead for each person over the other group, never assign by elimination.
        (a, i), (b, j) = fits[label][:2]
        if saved[i] is found[other]:
            (a, i), (b, j) = (b, j), (a, i)
        if saved[j] is not found[other] or a < .50 or a < b - .06:
            continue
        if len(fits[label]) > 2 and a - fits[label][2][0] < .12:
            continue
        scores = {n: score for score, n in fits[other]}
        if a - scores[i] >= .20 and scores[j] - b >= .12:
            found[label] = saved[i]


def identify(scan, kind, learn=True):
    """Match against a fixed set of voices. A shared take cannot teach even one of them."""
    import numpy as np
    if not scan.windows or scan.broken:
        if learn:
            with _lock:
                data = _read()
                if scan.generation == _generation and (data["last"] or data["undo"]):
                    _clear_last(data)
                    _write(data)
        return None
    E = np.stack([w[2] for w in scan.windows])
    seconds = np.array([w[1] for w in scan.windows]) * HOP / WINDOW
    with _lock:
        # Forget and erase must also invalidate work still waiting on the CPU.
        if learn and scan.generation != _generation:
            return None
        data = _read()
        saved = data["voices"]
        labels = segment(E, saved, kind)
        groups = sorted(set(labels.tolist()), key=lambda k: -seconds[labels == k].sum())
        single = len(groups) == 1
        found, uncertain, fit, fits = {}, {}, [], {}
        if learn:
            _clear_last(data)
        for label in groups:
            own = labels == label
            center, spoken = _unit(E[own].mean(0)), float(seconds[own].sum())
            scores = sorted(((max(float(p @ center) for p in _prints(v, kind)), n)
                             for n, v in enumerate(saved) if v["prints"]), reverse=True)
            fit.append(" ".join(f"{saved[n]['id']}:{s:.2f}" for s, n in scores[:3]) or "-")
            voice, candidates = _match(scores, saved, kind, own.sum())
            fits[label] = scores
            if learn and single and len(E) >= 2:
                novel = not scores or scores[0][0] < NEW
                if novel and len(E) >= MIN_WINDOWS and spoken >= MIN_SECONDS and len(saved) < MAX_VOICES:
                    voice = _new_voice(data)
                before = copy.deepcopy(voice)
                if voice:
                    if not voice["prints"]:
                        _enrol(voice, kind, center, spoken)
                    elif not novel and _settles(voice, kind, scores, spoken):
                        _enrol(voice, kind, center, spoken, voice["heard"][kind])
                    voice["takes"] += 1
                    voice["seconds"] += spoken
                data["last"] = {"kind": kind, "print": [round(float(x), 5) for x in center], "seconds": spoken,
                                "voice": voice["id"] if voice else None, "at": time.time(), "before": before}
            found[label] = voice
            uncertain[label] = candidates
        if len(groups) == 2 and all((labels == k).sum() >= 2 for k in groups):
            _contrast(groups, found, fits, saved)
        uncertain = {k: v for k, v in uncertain.items() if not found[k]}
        usual = _usual(saved)
        if learn:
            _write(data)
    def key(label):
        if found[label]:
            return found[label]["id"]
        return "?" if len(uncertain) == 1 else "?" + str(label + 1)
    turns = []
    for label, start, end in _turns(scan, labels):
        if turns and turns[-1]["voice"] == key(label):
            turns[-1]["end"] = end
        else:
            turns.append({"voice": key(label), "start": start, "end": end})
    total = float(seconds.sum())
    voices = []
    for label, voice in found.items():
        share = float(seconds[labels == label].sum()) / total
        same = next((v for v in voices if v["voice"] == key(label)), None)
        if same:
            same["share"] += share
        else:
            voices.append({"voice": key(label), "share": share,
                           **({"name": voice["name"]} if voice and voice.get("name") else {}),
                           **({"candidates": uncertain[label]} if uncertain.get(label) else {}),
                           **({"usual": True} if voice is not None and voice is usual else {})})
    for v in voices:
        v["percent"] = round(100 * v.pop("share"))
    return {"voices": voices, "turns": turns, "fit": " | ".join(fit)}


def _clear_last(data):
    data["last"] = None
    if data["undo"]:
        data["undo"].pop("take", None)


# --- turns to words ---------------------------------------------------------------------------

def _norm(word):
    return word.lower().replace("’", "'")


def place(raw, scan, turns, words_near):
    """Find the first transcript word of each turn. words_near(time) returns timed words."""
    import numpy as np
    tokens = [(m.start(), m.end(), _norm(m.group())) for m in WORD.finditer(raw)]
    if not tokens or len(turns) < 2:
        return []
    levels = scan.levels[0]
    voiced = np.cumsum(levels > np.percentile(levels, 90) - 22)
    ends = {i + 1 for i in range(len(tokens) - 1) if re.search(r"[.?!…]", raw[tokens[i][1]:tokens[i + 1][0]])}
    names = [t[2] for t in tokens]
    positions, floor = [0], 0
    for turn in turns[1:]:
        at = turn["start"]
        expected = len(tokens) * voiced[min(len(voiced) - 1, round(at * RATE / FRAME))] / max(1, voiced[-1])
        near = words_near(at)
        left = [w["word"] for w in near if (w["start"] + w["end"]) / 2 < at][-7:]
        right = [w["word"] for w in near if (w["start"] + w["end"]) / 2 >= at][:7]
        best, exact = None, False
        reach = 12 + 0.2 * len(tokens)
        for p in range(max(floor + 1, int(expected - reach)), min(len(tokens) - 1, int(expected + reach)) + 1):
            hits = sum(b.size for b in SequenceMatcher(
                None, left, names[max(floor, p - 9):p], autojunk=False).get_matching_blocks())
            hits += sum(b.size for b in SequenceMatcher(
                None, right, names[p:p + 9], autojunk=False).get_matching_blocks())
            # Words next to the change decide between neighbours. A repeated phrase goes to the closer copy.
            edge = 0.6 * (bool(left) and names[p - 1] == left[-1]) + 0.6 * (bool(right) and names[p] == right[0])
            value = hits + edge + 0.3 * (p in ends) - abs(p - expected) / (reach * 2)
            if best is None or value > best[0]:
                best, exact = (value, p), hits >= 4
        if best is None:
            positions.append(None)
            continue
        p = best[1]
        if not exact:
            # Without matching words, only the share of speech so far is known.
            p = min(ends or range(floor + 1, len(tokens)), key=lambda e: abs(e - expected))
        else:
            p = min((e for e in ends if abs(e - p) <= 2), key=lambda e: abs(e - p), default=p)
        if p <= floor:
            positions.append(None)
            continue
        positions.append(p if exact else -p)
        floor = p
    result = []
    for turn, p in zip(turns, positions):
        if p is not None:
            result.append({"voice": turn["voice"], "first": abs(p), **({"rough": True} if p < 0 else {})})
    # One or two words cut out of a sentence are a timing error, a whole short sentence is a reply.
    edges, kept = ends | {0, len(tokens)}, []
    for i, turn in enumerate(result):
        stop = result[i + 1]["first"] if i + 1 < len(result) else len(tokens)
        if (not turn["voice"].startswith("?") and stop - turn["first"] < 3
                and not (turn["first"] in edges and stop in edges)):
            if not kept and i + 1 < len(result):
                result[i + 1]["first"] = turn["first"]
        elif not kept or kept[-1]["voice"] != turn["voice"]:
            kept.append(turn)
    for i, turn in enumerate(kept):
        first = turn.pop("first")
        stop = kept[i + 1]["first"] if i + 1 < len(kept) else len(tokens)
        turn["at"] = tokens[first][0]
        turn["starts"] = " ".join(raw[tokens[first][0]:tokens[min(first + 8, stop) - 1][1]].split())
    return kept if len(kept) > 1 else []


def report(raw, scan, kind, timings=None, recognize=None, learn=True):
    """Everything the chat context may contain for one take."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 60000:
        return None
    take = identify(scan, kind, learn)
    if not take:
        return None
    turns = take["turns"]
    result = {k: take[k] for k in ("voices", "fit") if k in take}
    if len(turns) > 1:
        result["changes"] = len(turns) - 1

        def near(at):
            words = [w for w in timings or [] if at - 3 <= w["start"] and w["end"] <= at + 3]
            return words if words or recognize is None else recognize(at)
        placed = place(raw, scan, turns, near) if len(turns) <= MAX_TURNS else []
        if placed:
            result["turns"] = placed
    return result


def recognizer(model, raw, pcm):
    """Word times around one change, limited to the words of the transcript."""
    from .voice_alignment import _recognize
    vocabulary = [w for w in dict.fromkeys(_norm(m.group()) for m in WORD.finditer(raw))
                  if len(w) <= 28 and w.isascii() and model.vosk_model_find_word(w) >= 0]

    def near(at):
        lo, hi = max(0, round((at - 3) * RATE)), round((at + 3) * RATE)
        return _recognize(model, vocabulary, bytes(pcm[lo * 2:hi * 2]), lo / RATE) if len(vocabulary) > 1 else []
    return near


# --- command line -----------------------------------------------------------------------------

def _download(url, sha256):
    data = urllib.request.urlopen(url, timeout=120).read()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError("A downloaded voice model does not match its checksum.")
    return data


def install():
    model_path().write_bytes(_download(MODEL_URL, MODEL_SHA256))


def _packages(needed):
    """Install missing optional packages into the helper's own environment."""
    from importlib import invalidate_caches
    from importlib.util import find_spec
    from .updater import _venv_python
    missing = [spec for module, spec in needed.items() if not find_spec(module)]
    if not missing:
        return
    python = _venv_python(config.PROJECT_ROOT)
    if python is None:
        raise ValueError("No Python environment to install into.")
    subprocess.run([str(python), "-m", "pip", "install", "--prefer-binary", *missing], check=True, timeout=600,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    invalidate_caches()


def setup():
    """Everything one click needs. Returns a sentence for the settings page when a part is missing."""
    from . import voice_input, voice_store
    try:
        _packages({"numpy": "numpy", "sherpa_onnx": "sherpa-onnx==2.0.4"})
        if not model_path().is_file():
            install()
    except (OSError, ValueError, subprocess.SubprocessError):
        return "Could not install the voice model. Check the connection and try again."
    try:
        _packages({"vosk": "vosk==0.3.45", "pocketsphinx": "pocketsphinx==5.0.4"})
        if not (config.data_dir() / voice_store.MODEL_NAME / "am" / "final.mdl").is_file():
            archive = config.data_dir() / (voice_store.MODEL_NAME + ".zip")
            archive.write_bytes(_download(WORDS_URL, WORDS_SHA256))
            try:
                with zipfile.ZipFile(archive) as file:
                    file.extractall(config.data_dir())
            finally:
                archive.unlink()
        if voice_input.available():
            voice_store.control({"action": "timing", "on": True})
            return None
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.SubprocessError):
        pass
    return "Word timing is not available on this computer, so a turn starts at the nearest sentence."


def learn(limit):
    """Build voiceprints from the saved recordings, oldest first."""
    from .voice_store import archive
    from .voice_input import desktop_kind
    with archive() as db:
        ids = [r[0] for r in db.execute(
            "SELECT id FROM samples WHERE length(pcm) > 160000 ORDER BY created DESC LIMIT ?", (limit,))]
    for key in reversed(ids):
        with archive() as db:
            row = db.execute("SELECT pcm,json_extract(data,'$.measurements.source') FROM samples WHERE id=?",
                             (key,)).fetchone()
        if not row:
            continue
        source = json.loads(row[1]) if row[1] else {}
        kind = "phone" if source.get("device") == "Mobile" else desktop_kind(source.get("microphone"))
        scan = Scanner()
        scan.push(row[0][:60 * RATE * 2])
        identify(scan, kind)


def replay(offset):
    """Use the relay's chunk size and today's prints. Do not teach or expose text."""
    from .voice_store import phone_recording
    row = phone_recording(offset)
    if not row:
        raise ValueError("No such phone recording")
    created, pcm = row
    scan = Scanner()
    chunk = 15 * RATE * 2
    for start in range(0, len(pcm), chunk):
        scan.push(pcm[start:start + chunk])
    return {"at": time.strftime("%Y-%m-%d %H:%M", time.localtime(created)),
            "seconds": len(pcm) / (2 * RATE), "result": identify(scan, "phone", learn=False)}


def main():
    parser = argparse.ArgumentParser(description="Tell voices apart in dictation")
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("status", "install", "on", "off", "undo"):
        sub.add_parser(name)
    sub.add_parser("learn").add_argument("--limit", type=int, default=40)
    sub.add_parser("replay").add_argument("--offset", type=int, default=0, help="phone takes back from the newest")
    naming = sub.add_parser("name")
    naming.add_argument("voice")
    naming.add_argument("name", nargs="*")
    sub.add_parser("forget").add_argument("voice")
    sub.add_parser("was").add_argument("voice")
    args = parser.parse_args()
    if args.action == "install":
        print(setup() or "Ready.")
    elif args.action == "undo":
        control({"action": "voice.undo"})
    elif args.action == "was":
        control({"action": "voice.was", "voice": args.voice})
    elif args.action in ("on", "off"):
        control({"action": "voices", "on": args.action == "on"})
    elif args.action == "learn":
        learn(args.limit)
    elif args.action == "replay":
        print(json.dumps(replay(args.offset), indent=2, ensure_ascii=False))
        return
    elif args.action == "name":
        control({"action": "voice.name", "voice": args.voice, "name": " ".join(args.name)})
    elif args.action == "forget":
        control({"action": "voice.forget", "voice": args.voice})
    print(json.dumps(summary(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
