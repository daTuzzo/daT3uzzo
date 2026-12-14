"""Verify short transcript spans against the original audio, on the dictation worker."""
from __future__ import annotations

import re
from functools import lru_cache

RATE = 16000
HOP = 320
RADIUS = 24000


@lru_cache(maxsize=1)
def _decoder():
    from pocketsphinx import Decoder
    return Decoder(lm=None, loglevel="FATAL")


def _recognize(model, vocabulary, pcm, offset):
    from vosk import KaldiRecognizer
    import json
    # A new recognizer per window keeps the Kaldi frame clock local to this clip.
    recognizer = KaldiRecognizer(model, RATE, json.dumps([*vocabulary, "[unk]"]))
    recognizer.SetWords(True)
    recognizer.AcceptWaveform(pcm)
    words = json.loads(recognizer.FinalResult()).get("result", [])
    for w in words:
        w["start"] += offset
        w["end"] += offset
    return words


def _verify(tokens, words, center, pcm, offset):
    hits = [j for j, w in enumerate(words) if w["start"] + .03 <= center <= w["end"] - .03]
    if len(hits) != 1 or not .88 <= words[hits[0]]["conf"] <= 1:
        return
    j = hits[0]
    # Only force an exact, contiguous piece of the original transcript. Forcing
    # unrelated words into a window would still produce plausible-looking times.
    for size in range(5, 1, -1):
        for left in range(max(0, size - 3), min(size - 1, 2) + 1):
            if j < left:
                continue
            group = words[j-left:j-left+size]
            if len(group) != size or any(not .7 <= w["conf"] <= 1 or
                    not offset <= w["start"] < w["end"] <= offset + len(pcm) / (2 * RATE) for w in group):
                continue
            if any(not -.01 <= b["start"] - a["end"] < .4 for a, b in zip(group, group[1:])):
                continue
            names = [w["word"] for w in group]
            if not all(isinstance(w, str) and len(w) <= 28 and re.fullmatch(r"[a-z]+(?:'[a-z]+)*", w) for w in names):
                continue
            phrase = " ".join(names)
            if " " + phrase + " " not in tokens:
                continue
            decoder = _decoder()
            if not all(decoder.lookup_word(w) for w in names):
                continue
            start = max(0, round((group[0]["start"] - offset - .04) * RATE))
            end = round((group[-1]["end"] - offset + .04) * RATE)
            decoder.set_align_text(phrase)
            decoder.start_utt()
            try:
                decoder.process_raw(pcm[start*2:end*2], full_utt=True)
            finally:
                decoder.end_utt()
            segments = [s for s in decoder.seg() or [] if not s.word.startswith(("<", "["))]
            if [s.word.split("(")[0] for s in segments] != names:
                return
            aligned = segments[left]
            # The decoder's default frame rate is 100 Hz, with inclusive end frames.
            origin = offset + start / RATE
            if origin + aligned.start_frame / 100 + .03 <= center <= origin + (aligned.end_frame + 1) / 100 - .03:
                return group
            return


def align(raw, windows, timings=None, model=None):
    """Desktop supplies streamed timings. The phone supplies only the peak windows."""
    if not isinstance(raw, str) or not 0 < len(raw) <= 60000 or not 1 <= len(windows) <= 3:
        return []
    words = re.findall(r"[^\W_]+(?:'[^\W_]+)*", raw.lower().replace("’", "'"))
    tokens = " " + " ".join(words) + " "
    if timings is None:
        vocab = [w for w in dict.fromkeys(words) if len(w) <= 28 and w.isascii()
                 and model.vosk_model_find_word(w) >= 0]
        if not 2 <= len(vocab) <= 2048:
            return []
    verified = []
    for i, pcm in windows:
        if type(i) is not int or not 0 <= i < RATE * 900 // HOP or not 0 < len(pcm) <= RADIUS * 4 or len(pcm) % 2:
            continue
        sample = (i + 1) * HOP
        offset = max(0, sample - RADIUS) / RATE
        candidates = timings if timings is not None else _recognize(model, vocab, pcm, offset)
        try:
            group = _verify(tokens, candidates, sample / RATE, pcm, offset)
        except RuntimeError:
            # A decoder can fail on a clipped phrase. Keep other verified peaks.
            _decoder.cache_clear()
            continue
        if group:
            verified.append({"i": i, "words": group})
    return verified


def desktop(raw, peaks, audio, timings):
    if not isinstance(peaks, list) or not 1 <= len(peaks) <= 3:
        return []
    windows = []
    for i in peaks:
        if type(i) is int and 0 <= i < len(audio) // (2 * HOP):
            sample = (i + 1) * HOP
            windows.append((i, bytes(audio[max(0, sample - RADIUS)*2:(sample + RADIUS)*2])))
    return align(raw, windows, timings)
