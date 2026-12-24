"""Private T3 phone dictation and chat context through the local helper."""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import copy
import json
import logging
import os
import shutil
import subprocess
import time
import urllib.request
import uuid
from pathlib import Path
from importlib.util import find_spec

from . import ui, voice_alignment, voice_context, voice_input, voice_speakers, voice_store

SWITCH = "phone-relay"
PATH = "/api/voice/cloud/openai/transcribe"
BASE = "http://127.0.0.1:47614"
TARGET = {"Proxy": BASE + PATH}
CHAT = "/ws"
CHAT_TARGET = {"Proxy": BASE + CHAT}
HISTORY = "/api/orchestration/threads/"
HISTORY_TARGET = {"Proxy": BASE + HISTORY}
FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
pid = None


def configured():
    return ui.read_state()["mods"].get(SWITCH) is True


def _align(data):
    if not ui.active(ui.VOICE_CUES) or not configured() or not voice_input.available():
        return []
    if not voice_store.timing_enabled() or find_spec("pocketsphinx") is None:
        return []
    windows = [(w["i"], base64.b64decode(w["pcm"], validate=True)) for w in data["windows"]]
    return voice_alignment.align(data["raw"], windows, model=voice_input._model())


class Voices:
    """Buffer eligible uploads until the relay accepts the transcript or drops the take."""

    def __init__(self, reply):
        self.reply, self.takes, self.tasks = reply, {}, set()

    def receive(self, data):
        key = data["voice"]
        if data.get("drop"):
            self.takes.pop(key, None)
        elif "pcm" in data:
            if key not in self.takes:
                if not data.get("first") or not ui.active(ui.VOICE_CUES):
                    return
                generation = voice_store.phone_preferences(data.get("receivedAt"))[1]
                scanner = voice_speakers.Scanner() if voice_speakers.active() else None
                if scanner is None and generation is None:
                    return
                while len(self.takes) >= 2:
                    self.takes.pop(next(iter(self.takes)))
                self.takes[key] = (scanner, bytearray(), generation)
            scanner, pcm, _ = self.takes[key]
            chunk = base64.b64decode(data["pcm"], validate=True)
            if not chunk or len(chunk) % 2 or len(pcm) + len(chunk) > voice_store.MAX_PCM:
                self.takes.pop(key)
                return
            pcm.extend(chunk)
            if scanner:
                voice_speakers.executor.submit(scanner.push, chunk)
        elif "raw" in data:
            task = asyncio.create_task(self.finish(key, data["raw"], self.takes.pop(key, None)))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    @staticmethod
    def warm():
        """A phone connected. Load the models now, so its first take does not wait for them."""
        if ui.active(ui.VOICE_CUES) and voice_speakers.active():
            voice_speakers.executor.submit(voice_speakers.Scanner().push, bytes(2 * voice_speakers.RATE * 2))
            if voice_input.available() and voice_store.timing_enabled():
                voice_speakers.executor.submit(voice_input._model)

    async def finish(self, key, raw, take):
        speakers, started = None, time.monotonic()
        if take and take[0] and ui.active(ui.VOICE_CUES):
            def work():
                if not voice_speakers.active():
                    return None
                timed = voice_input.available() and voice_store.timing_enabled()
                near = voice_speakers.recognizer(voice_input._model(), raw, take[1]) if timed else None
                return voice_speakers.report(raw, take[0], "phone", recognize=near)
            with contextlib.suppress(Exception):
                speakers = await asyncio.get_running_loop().run_in_executor(voice_speakers.executor, work)
            # Numbers and letters only, to explain a missing or wrong speaker later.
            logging.getLogger("dat3uzzo").info(
                "phone speakers: %.0f s of audio, %d windows, %s, closest saved voices %s, %d changes, "
                "ready %.1f s after the text",
                len(take[1]) / 32000, len(take[0].windows),
                " ".join(f"{v['voice']}={v['percent']}%" for v in (speakers or {}).get("voices", [])) or "none",
                (speakers or {}).pop("fit", "") or "none",
                (speakers or {}).get("changes", 0), time.monotonic() - started)
        with contextlib.suppress(OSError, RuntimeError):
            await self.reply({"voice": key, "speakers": speakers})
        # Send never waits for disk. store rechecks saving and generation in the write transaction.
        if take and take[2] is not None and ui.active(ui.VOICE_CUES) and configured():
            msg = {"id": uuid.uuid4().hex, "raw": raw, "cleaned": raw,
                   "measurements": {"source": {"device": "Mobile", "microphone": "unknown"}}}
            try:
                await asyncio.to_thread(voice_store.store, take[2], msg, take[1], [])
            except Exception:
                logging.getLogger("dat3uzzo").warning("Could not archive phone recording")


async def watch():
    global pid
    while configured():
        try:
            worker = await asyncio.create_subprocess_exec(
                shutil.which("node") or "node", str(Path(__file__).with_name("phone-relay.cjs")),
                str(ui.state_file()), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=1024 * 1024,
                creationflags=FLAGS | (subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0))
            pid = worker.pid

            async def reply(message, worker=worker):
                worker.stdin.write((json.dumps(message) + "\n").encode())
                await worker.stdin.drain()
            voices = Voices(reply)
            try:
                async for line in worker.stdout:
                    data = json.loads(line)
                    if "warm" in data:
                        voices.warm()
                    elif "voice" in data:
                        voices.receive(data)
                        del data, line
                    elif "align" in data:
                        try:
                            words = await asyncio.get_running_loop().run_in_executor(voice_input._decoder, _align, data)
                        except Exception:
                            words = []
                        await reply({"align": data["align"], "words": words})
                        del data, line, words
                    elif ui.active(ui.VOICE_CUES):
                        voice_context.put(data, from_relay=True)
            finally:
                pid = None
                worker.stdin.close()
                try:
                    await asyncio.wait_for(worker.wait(), 3)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        worker.terminate()
                    await worker.wait()
        except (OSError, ValueError):
            pass
        logging.getLogger("dat3uzzo").warning("Phone relay unavailable, retrying")
        await asyncio.sleep(5)


def _serve(*args):
    output = subprocess.run(["tailscale", "serve", *args], capture_output=True, timeout=15,
                            stdin=subprocess.DEVNULL, check=True, creationflags=FLAGS)
    if "status" in args:
        return json.loads(output.stdout)


def handlers(state):
    hosts = [v for k, v in state.get("Web", {}).items() if k.endswith(":443")]
    if len(hosts) != 1:
        raise ValueError("Expected one private HTTPS server on port 443.")
    return hosts[0]["Handlers"]


def check(state, on, path=PATH):
    routes = handlers(state)
    if path not in (PATH, CHAT, HISTORY):
        raise ValueError("Unknown phone route.")
    if path in routes and routes[path] != {"Proxy": BASE + path}:
        raise ValueError("Another service owns the requested route.")
    if on and (routes.get("/") != {"Proxy": "http://127.0.0.1:3773"} or
               state.get("Foreground") or any(state.get("AllowFunnel", {}).values()) or
               any(p != "/" and p != path and (path.startswith(p.rstrip("/") + "/") or
                   p.rstrip("/") == path.rstrip("/") or p.startswith(path.rstrip("/") + "/")) for p in routes)):
        raise ValueError("Expected a private T3 root on port 3773 without a conflicting route.")
    return path in routes


def route(on, path=PATH):
    before = _serve("status", "--json")
    if check(before, on, path) == on:
        return
    target = {"Proxy": BASE + path}
    expected = copy.deepcopy(before)
    routes = handlers(expected)
    if on:
        routes[path] = target
    else:
        del routes[path]
    args = ["--https=443", "--set-path=" + path]
    _serve("--bg", *args, target["Proxy"] if on else "off")
    actual = _serve("status", "--json")
    if actual != expected:
        if on and handlers(actual).get(path) == target:
            _serve("--bg", *args, "off")
        raise ValueError("Serve configuration differed from the requested single path change.")


def listener():
    from .__main__ import health
    helper = health()
    if not helper or not helper.get("phone_pid"):
        return None
    try:
        with urllib.request.urlopen(BASE + "/health", timeout=0.5) as response:
            state = json.loads(response.read())
        if state["parent"] == helper["pid"] and state["relay"] == helper["phone_pid"]:
            return state
    except (OSError, KeyError, ValueError):
        pass
    return None


def disable():
    if configured():
        routes = handlers(_serve("status", "--json"))
        if routes.get(HISTORY) == HISTORY_TARGET:
            route(False, HISTORY)
        if routes.get(CHAT) == CHAT_TARGET:
            route(False, CHAT)
        route(False)
        ui.set_mod(SWITCH, False)


def main():
    from .__main__ import cmd_restart
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("on", "off", "status", "chat-on", "chat-off", "history-on", "history-off"))
    action = parser.parse_args().action
    if action == "off":
        if configured():
            disable()
            if cmd_restart(None):
                raise ValueError("Route removed. Helper restart failed.")
    elif action == "history-on":
        if (handlers(_serve("status", "--json")).get(CHAT) != CHAT_TARGET or
                "historyPreviews" not in (listener() or {})):
            raise ValueError("Enable the current chat relay before routing history.")
        route(True, HISTORY)
    elif action == "history-off":
        route(False, HISTORY)
    elif action == "chat-off":
        if handlers(_serve("status", "--json")).get(HISTORY) == HISTORY_TARGET:
            route(False, HISTORY)
        route(False, CHAT)
    elif action in ("on", "chat-on"):
        before = _serve("status", "--json")
        has_voice = check(before, True)
        if action == "chat-on":
            check(before, True, CHAT)
        if not shutil.which("node"):
            raise ValueError("Install Node.js before turning on the phone relay.")
        if not (Path(__file__).parent / "node_modules/ws/package.json").is_file():
            raise ValueError("Run npm ci --prefix dat3uzzo --ignore-scripts first.")
        if not configured() or "attached" not in (listener() or {}):
            ui.set_mod(SWITCH, True)
            if cmd_restart(None):
                raise ValueError("Could not start the helper.")
            for _ in range(40):
                if listener():
                    break
                time.sleep(0.2)
        if "attached" not in (listener() or {}):
            raise ValueError("Relay listener unavailable. Routing was left unchanged.")
        route(True)
        if action == "chat-on":
            try:
                route(True, CHAT)
            except (OSError, subprocess.SubprocessError, KeyError, ValueError):
                if not has_voice:
                    route(False)
                raise
    state = listener()
    current = _serve("status", "--json")
    routed = check(current, False)
    chat = handlers(current).get(CHAT) == CHAT_TARGET
    history = handlers(current).get(HISTORY) == HISTORY_TARGET
    print(json.dumps(dict(configured=configured(), routed=routed, listening=bool(state),
                          cues=ui.active(ui.VOICE_CUES), requests=(state or {}).get("requests", 0),
                          chatRouted=chat, mobileConnections=(state or {}).get("mobileConnections", 0),
                          historyRouted=history, historyPreviews=(state or {}).get("historyPreviews", 0),
                          lastMobileDevice=(state or {}).get("lastMobileDevice"), takes=(state or {}).get("takes", 0),
                          previews=(state or {}).get("previews", 0),
                          attached=(state or {}).get("attached", 0),
                          measured=(state or {}).get("measured", 0))))
    return int(routed != bool(state) or configured() != routed or (chat and "attached" not in (state or {}))
               or (history and (not chat or "historyPreviews" not in (state or {}))))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, subprocess.SubprocessError, KeyError, ValueError) as error:
        raise SystemExit(str(error) if isinstance(error, ValueError) else "Could not verify local routing.") from None
