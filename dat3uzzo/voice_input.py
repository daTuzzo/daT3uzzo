"""One local socket per recording. Only a successful draft commit can persist the buffer."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from websockets.exceptions import ConnectionClosed

from . import config, ui, voice_alignment, voice_context, voice_speakers, voice_store, voice_train

_decoder = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dictation")
_training = asyncio.Lock()
_setting_up = asyncio.Lock()
log = logging.getLogger("dat3uzzo")
active_captures = 0


def training_python():
    return config.data_dir() / "voice-training" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def ready():
    if not training_python().is_file():
        return False
    with voice_store.archive() as db:
        rows = voice_train.examples(db)
    try:
        voice_train.split(rows)
    except ValueError:
        return False
    return True


def train():
    # Keep the optional GPU runtime out of the resident helper.
    process = subprocess.run(
        [str(training_python()), "-m", "dat3uzzo.voice_train", "--device", "cuda"],
        cwd=config.PROJECT_ROOT, capture_output=True, timeout=120, check=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    return json.loads(process.stdout)


@lru_cache(maxsize=1)
def _model():
    import vosk
    vosk.SetLogLevel(-1)
    return vosk.Model(str(config.data_dir() / voice_store.MODEL_NAME))


def desktop_kind(mic):
    """Each desktop microphone colours a voice in its own way, so it gets its own voiceprint."""
    return "desktop " + mic if isinstance(mic, str) and re.fullmatch(r"Mic [A-F0-9]{6}", mic) else "desktop"


def available():
    from importlib.util import find_spec
    return (config.data_dir() / voice_store.MODEL_NAME / "am" / "final.mdl").is_file() and bool(find_spec("vosk"))


def recognize(recognizer, data):
    if recognizer is None:
        from vosk import KaldiRecognizer
        recognizer = KaldiRecognizer(_model(), 16000)
        recognizer.SetWords(True)
    if data is None:
        result = recognizer.FinalResult()
    elif recognizer.AcceptWaveform(data):
        result = recognizer.Result()
    else:
        return recognizer, []
    return recognizer, json.loads(result).get("result", [])


async def handler(ws, token):
    try:
        # Keep the install token out of URLs and request logs.
        first = await asyncio.wait_for(ws.recv(), 5)
        if not isinstance(first, str) or not token or not hmac.compare_digest(first, token):
            return
        msg = json.loads(await asyncio.wait_for(ws.recv(), 5))
        if not ui.active(ui.VOICE_CUES) or not isinstance(msg, dict):
            return
        if msg.get("action") == "context.put":
            await ws.send(json.dumps({"ok": voice_context.put(msg)}))
            return
        if msg.get("action") == "context.lookup":
            result = await asyncio.to_thread(voice_context.lookup, thread=msg.get("thread"),
                                             message=msg.get("message"), with_time=True, detailed=True)
            await ws.send(json.dumps(result or {"note": None}))
            return
        capture = msg.get("action") == "capture"
        training = msg.get("action") == "train"
        report = None
        if training:
            if _training.locked():
                return
            async with _training:
                if not await asyncio.to_thread(ready):
                    return
                report = await asyncio.to_thread(train)
        speaking, problem = msg.get("action") in ("voices", "voice.name", "voice.forget", "voice.was", "voice.undo"), None
        if msg.get("action") == "voices" and msg.get("on") is True:
            if _setting_up.locked():
                return
            async with _setting_up:
                problem = await asyncio.to_thread(voice_speakers.setup)
        if speaking:
            await asyncio.to_thread(voice_speakers.control, msg)
        state = await asyncio.to_thread(voice_store.control,
                                        {"action": "status"} if capture or training or speaking else msg)
        if msg.get("action") == "erase":
            voice_context.clear()
            await asyncio.to_thread(voice_speakers.control, msg)
        if not capture:
            state.update(canTrain=await asyncio.to_thread(ready), report=report,
                         voices=dict(await asyncio.to_thread(voice_speakers.summary), problem=problem))
        timing = state["timing"] and available()
        from importlib.util import find_spec
        align = timing and find_spec("pocketsphinx") is not None
        if capture:
            state["voices"] = await asyncio.to_thread(voice_speakers.active)
        voices = capture and state["voices"]
        await ws.send(json.dumps(dict(state, available=available(), align=align)))
        if not capture or not (state["saving"] or timing or voices):
            return

        global active_captures
        pcm = bytearray()
        timings = []
        scanner, unscanned = voice_speakers.Scanner(), bytearray()
        recognizer = None
        stopped = False
        length = 0
        active_captures += 1
        try:
            while True:
                frame = await asyncio.wait_for(ws.recv(), 180 if stopped else 30)
                if not ui.active(ui.VOICE_CUES):
                    return
                if isinstance(frame, bytes):
                    length += len(frame)
                    if stopped or not frame or len(frame) % 2 or length > voice_store.MAX_PCM:
                        return
                    if state["saving"] or align:
                        pcm.extend(frame)
                    if voices:
                        # Compare voices while the person speaks, so Stop leaves only the last seconds.
                        unscanned.extend(frame)
                        if len(unscanned) >= 128000:
                            voice_speakers.executor.submit(scanner.push, bytes(unscanned))
                            unscanned.clear()
                elif frame == "stop" and not stopped and length:
                    stopped = True
                    frame = None
                    if voices:
                        voice_speakers.executor.submit(scanner.push, bytes(unscanned))
                elif stopped:
                    data = json.loads(frame)
                    if data.get("action") == "align" and align:
                        align = False
                        try:
                            matched = await asyncio.get_running_loop().run_in_executor(
                                _decoder, voice_alignment.desktop, data.get("raw"), data.get("peaks"), pcm, timings)
                        except Exception:
                            matched = []
                        await ws.send(json.dumps({"aligned": matched}))
                        if not (state["saving"] or voices):
                            return
                        continue
                    if data.get("action") == "voices" and voices:
                        voices = False
                        try:
                            speakers = await asyncio.get_running_loop().run_in_executor(
                                voice_speakers.executor, voice_speakers.report, data.get("raw"), scanner,
                                desktop_kind(data.get("mic")), timings)
                            fit = (speakers or {}).pop("fit", "")
                            log.info("desktop speakers: %.0f s of audio, %s, closest saved voices %s", length / 32000,
                                     " ".join(f"{v['voice']}={v['percent']}%" for v in (speakers or {}).get("voices", []))
                                     or "none", fit or "none")
                        except Exception:
                            speakers = None
                        await ws.send(json.dumps({"speakers": speakers}))
                        if not (state["saving"] or align):
                            return
                        continue
                    if not state["saving"] or data.get("action") != "commit" or data.get("bytes") != length:
                        return
                    saved = await asyncio.to_thread(voice_store.store, state["generation"], data, pcm, timings)
                    await ws.send(json.dumps({"saved": saved}))
                    return
                else:
                    return
                if timing:
                    try:
                        recognizer, words = await asyncio.get_running_loop().run_in_executor(
                            _decoder, recognize, recognizer, frame)
                    except Exception:
                        timing = False
                        await ws.send('{"timingError":true}')
                    else:
                        if words:
                            timings.extend(words)
                            await ws.send(json.dumps({"words": words}))
                if stopped and not (state["saving"] or align or voices):
                    return
        finally:
            active_captures = max(0, active_captures - 1)
    except (TimeoutError, ConnectionClosed):
        return
    except Exception:
        # No message bodies, transcripts or native decoder errors in the log.
        await ws.close(code=1011, reason="Dictation helper unavailable")
