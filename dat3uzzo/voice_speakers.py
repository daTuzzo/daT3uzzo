"""Tell the voices in a dictation apart. Audio and voiceprints never leave this computer.

Pitch and pace overlap too much between people, so this compares neural voiceprints of short
windows. Chat context only receives a letter or a name the user typed, never a voiceprint.
"""
from __future__ import annotations

import argparse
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
MATCH, NEW = 0.45, 0.35  # between the two, the voice stays unclear
MAX_VOICES, MAX_TURNS, MAX_MICS = 12, 40, 6
WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")

executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voices")
_lock = threading.Lock()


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
                    "last": data.get("last")}
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return {"on": False, "next": 0, "voices": [], "last": None}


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
    return {"available": available(), "on": data["on"],
            "last": last and {"voice": last["voice"], "at": time.strftime("%H:%M", time.localtime(last["at"])),
                              "seconds": round(last["seconds"])}, "voices": [
        {"id": v["id"], "name": v.get("name"), "usual": v is usual, "takes": v["takes"],
         "minutes": round(v["seconds"] / 60, 1)} for v in data["voices"]]}


def control(msg):
    with _lock:
        data = _read()
        action = msg["action"]
        if action == "voices" and type(msg.get("on")) is bool:
            data["on"] = msg["on"]
        elif action in ("voice.name", "voice.forget", "voice.was"):
            voice = next((v for v in data["voices"] if v["id"] == msg.get("voice")), None)
            if voice is None:
                raise ValueError("Unknown voice")
            if action == "voice.forget":
                data["voices"].remove(voice)
                data["last"] = None
            elif action == "voice.was":
                _correct(data, voice)
            else:
                # The name goes into chat context, so keep it to a plain label.
                name = " ".join(re.sub(r"[^\w '’.-]", " ", str(msg.get("name") or "")).split())[:32]
                voice["name"] = name or None
        elif action == "erase":
            data.update(voices=[], next=0, last=None)
        else:
            raise ValueError("Unknown action")
        _write(data)


def _correct(data, voice):
    """The person says who the last recording was. Undo a wrong match, then learn the right one."""
    import numpy as np
    last = data["last"]
    if not last:
        raise ValueError("No recording to correct")
    before = last["before"]
    if before and last["voice"] != voice["id"]:
        for n, saved in enumerate(data["voices"]):
            if saved["id"] == before["id"]:
                if before["prints"]:
                    data["voices"][n] = before
                else:
                    data["voices"].remove(saved)
                break
    if last["voice"] != voice["id"] or voice["prints"] == (before or {}).get("prints"):
        _blend(voice, last["kind"], np.array(last["print"]), last["seconds"])
        if last["voice"] != voice["id"]:
            voice["takes"] += 1
            voice["seconds"] += last["seconds"]
    data["last"] = None


def _usual(voices):
    return max(voices, key=lambda v: v["seconds"], default=None)


def _letter(n):
    return chr(65 + n % 26) + (str(n // 26 + 1) if n >= 26 else "")


# --- audio to windows -------------------------------------------------------------------------

class Scanner:
    """Voiceprint of each overlapping window. push() can run while the person still speaks."""

    def __init__(self):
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


def _split(E):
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
    return labels if float(a @ b) < SPLIT else None


def _prints(voice):
    import numpy as np
    return [np.array(p, dtype=np.float32) for p in voice["prints"].values()]


def _score(voice, vector):
    return max((float(p @ vector) for p in _prints(voice)), default=-1.0)


def _groups(E):
    """People found in the take itself, without saved voices."""
    import numpy as np
    groups, done = [np.arange(len(E))], []
    while groups and len(groups) + len(done) < 4:
        group = groups.pop(0)
        labels = _split(E[group])
        if labels is None:
            done.append(group)
        else:
            groups += [group[labels == 0], group[labels == 1]]
    return np.stack([_unit(E[g].mean(0)) for g in done + groups])


def segment(E, voices=()):
    """Label each window. Voices saved earlier can claim shorter turns than an unknown voice."""
    import numpy as np
    centers = _groups(E)
    alone = _decode(E @ centers.T) if len(centers) > 1 else np.zeros(len(E), int)
    prints = [np.stack(p) for p in map(_prints, voices) if p]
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
        smooth = [levels[k:k + 5].mean() for k in range(max(0, a), max(a + 1, b))]
        change = (max(0, a) + int(np.argmin(smooth)) + 2.5) * FRAME / RATE if smooth else starts[i]
        turns[-1][2] = change
        turns.append([int(labels[i]), change, None])
    turns[-1][2] = len(levels) * FRAME / RATE
    return turns


def _heard(voice, kind):
    return voice.get("heard", {}).get(kind, voice["seconds"] if kind in voice["prints"] else 0.0)


def _teaches(voice, kind, best, second, spoken, people, rivals):
    """Whether a matched part is clean enough to update a voiceprint."""
    if kind in voice["prints"]:
        enough = _heard(voice, kind) >= 45
        # Without a voiceprint of the others on this microphone, a mix of two people is hard to spot.
        if enough and any(kind not in v["prints"] for v in rivals):
            return False
        # On a microphone it knows, a voice scores high. A part that mixes two people scores lower,
        # or resembles the other person too.
        return best >= (0.75 if enough else MATCH) and best - second >= 0.25
    # The first take on a new microphone. One microphone makes different people sound more alike,
    # so somebody who already has a voiceprint on it scores close behind.
    return people == 1 and spoken >= 8 and best >= 0.55 and best - second >= 0.08


def _blend(voice, kind, center, spoken):
    """Desktop, phone and every desktop microphone keep their own running average."""
    import numpy as np
    old, heard = voice["prints"].get(kind), _heard(voice, kind)
    mean = center * spoken + (np.array(old) * min(heard, 300.0) if old else 0)
    voice["prints"][kind] = [round(float(x), 5) for x in _unit(mean)]
    voice.setdefault("heard", {})[kind] = round(heard + spoken, 1)
    for extra in [k for k in voice["prints"] if k not in ("desktop", "phone", kind)][:-MAX_MICS]:
        del voice["prints"][extra]


def identify(scan, kind, learn=True):
    """Name the voices of one take and remember them. Returns voices and turns, or None."""
    import numpy as np
    if not scan.windows:
        return None
    E = np.stack([w[2] for w in scan.windows])
    seconds = np.array([w[1] for w in scan.windows]) * HOP / WINDOW
    with _lock:
        data = _read()
        saved = data["voices"]
        labels = segment(E, saved)
        found, taken, fit, saved_before = {}, set(), [], list(saved)
        for label in sorted(set(labels.tolist()), key=lambda k: -seconds[labels == k].sum()):
            own = labels == label
            center, spoken = _unit(E[own].mean(0)), float(seconds[own].sum())
            scores = sorted(((_score(v, center), n) for n, v in enumerate(saved)), reverse=True)
            best, index = scores[0] if scores else (-1.0, None)
            second = scores[1][0] if len(scores) > 1 else -1.0
            fit.append(" ".join(f"{saved[n]['id']}:{s:.2f}" for s, n in scores[:3]) or "-")
            voice = None
            if best >= MATCH:
                voice = saved[index]
            elif best < NEW and own.sum() >= MIN_WINDOWS and spoken >= MIN_SECONDS and learn:
                voice = {"id": _letter(data["next"]), "name": None, "takes": 0, "seconds": 0.0, "prints": {}}
                data["next"] += 1
                saved.append(voice)
            if voice is not None and learn:
                before = json.loads(json.dumps(voice))
                rivals = [v for v in saved if v is not voice and (v.get("name") or v["seconds"] >= 30)]
                if own.sum() >= MIN_WINDOWS and (not voice["prints"] or _teaches(
                        voice, kind, best, second, spoken, len(set(labels.tolist())), rivals)):
                    _blend(voice, kind, center, spoken)
                if voice["id"] not in taken:
                    voice["takes"] += 1
                voice["seconds"] += spoken
            if learn and own.all() and own.sum() >= MIN_WINDOWS:
                # Kept until the next take, so the person can say who this was.
                data["last"] = {"kind": kind, "print": [round(float(x), 5) for x in center], "seconds": spoken,
                                "voice": voice["id"] if voice else None, "at": time.time(),
                                "before": before if voice else None}
            if voice is not None:
                taken.add(voice["id"])
            found[label] = voice
        usual = _usual(saved)
        if learn:
            while len(saved) > MAX_VOICES:
                spare = [v for v in saved if not v.get("name") and v["id"] not in taken and v is not usual]
                if not spare:
                    break
                saved.remove(min(spare, key=lambda v: v["seconds"]))
            _write(data)
    def key(label):
        return found[label]["id"] if found[label] else "?"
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
                           **({"usual": True} if voice is not None and voice is usual else {})})
    for v in voices:
        v["percent"] = round(100 * v.pop("share"))
    result = {"voices": voices, "turns": turns, "fit": " | ".join(fit)}
    # One voice that also resembles somebody else can be a mix of both that the decoder missed.
    if len(voices) == 1 and len(scores) > 1 and scores[1][0] >= MATCH and scores[0][0] < 0.8:
        other = saved_before[scores[1][1]]
        result["maybe"] = {"voice": other["id"], **({"name": other["name"]} if other.get("name") else {})}
    return result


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
        if stop - turn["first"] < 3 and not (turn["first"] in edges and stop in edges):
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
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 60000 or scan.broken:
        return None
    take = identify(scan, kind, learn)
    if not take:
        return None
    turns = take["turns"]
    result = {k: take[k] for k in ("voices", "fit", "maybe") if k in take}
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
    with archive() as db:
        ids = [r[0] for r in db.execute(
            "SELECT id FROM samples WHERE length(pcm) > 160000 ORDER BY created DESC LIMIT ?", (limit,))]
    for key in reversed(ids):
        with archive() as db:
            pcm = db.execute("SELECT pcm FROM samples WHERE id=?", (key,)).fetchone()[0]
        scan = Scanner()
        scan.push(pcm[:60 * RATE * 2])
        identify(scan, "desktop")


def main():
    parser = argparse.ArgumentParser(description="Tell voices apart in dictation")
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("status", "install", "on", "off"):
        sub.add_parser(name)
    sub.add_parser("learn").add_argument("--limit", type=int, default=40)
    naming = sub.add_parser("name")
    naming.add_argument("voice")
    naming.add_argument("name", nargs="*")
    sub.add_parser("forget").add_argument("voice")
    sub.add_parser("was").add_argument("voice")
    args = parser.parse_args()
    if args.action == "install":
        print(setup() or "Ready.")
    elif args.action == "was":
        control({"action": "voice.was", "voice": args.voice})
    elif args.action in ("on", "off"):
        control({"action": "voices", "on": args.action == "on"})
    elif args.action == "learn":
        learn(args.limit)
    elif args.action == "name":
        control({"action": "voice.name", "voice": args.voice, "name": " ".join(args.name)})
    elif args.action == "forget":
        control({"action": "voice.forget", "voice": args.voice})
    print(json.dumps(summary(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
