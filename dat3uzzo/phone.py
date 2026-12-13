"""Private T3 phone dictation. Route one existing Serve path through the local helper."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import copy
import json
import logging
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

from . import ui, voice_context

SWITCH = "phone-relay"
PATH = "/api/voice/cloud/openai/transcribe"
BASE = "http://127.0.0.1:47614"
TARGET = {"Proxy": BASE + PATH}
FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
pid = None


def configured():
    return ui.read_state()["mods"].get(SWITCH) is True


async def watch():
    global pid
    while configured():
        try:
            worker = await asyncio.create_subprocess_exec(
                shutil.which("node") or "node", str(Path(__file__).with_name("phone-relay.cjs")),
                str(ui.state_file()), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=FLAGS | (subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0))
            pid = worker.pid
            try:
                async for line in worker.stdout:
                    data = json.loads(line)
                    if ui.active(ui.VOICE_CUES):
                        voice_context.put(data)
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


def check(state, on):
    routes = handlers(state)
    if PATH in routes and routes[PATH] != TARGET:
        raise ValueError("Another service owns the dictation route.")
    if on and (routes.get("/") != {"Proxy": "http://127.0.0.1:3773"} or
               state.get("Foreground") or any(state.get("AllowFunnel", {}).values()) or
               any(p != "/" and p != PATH and PATH.startswith(p.rstrip("/") + "/") for p in routes)):
        raise ValueError("Expected a private T3 root on port 3773 without a conflicting route.")
    return PATH in routes


def route(on):
    before = _serve("status", "--json")
    if check(before, on) == on:
        return
    expected = copy.deepcopy(before)
    routes = handlers(expected)
    if on:
        routes[PATH] = TARGET
    else:
        del routes[PATH]
    args = ["--https=443", "--set-path=" + PATH]
    _serve("--bg", *args, TARGET["Proxy"] if on else "off")
    actual = _serve("status", "--json")
    if actual != expected:
        if on and handlers(actual).get(PATH) == TARGET:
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
        route(False)
        ui.set_mod(SWITCH, False)


def main():
    from .__main__ import cmd_restart
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("on", "off", "status"))
    action = parser.parse_args().action
    if action == "off":
        if configured():
            disable()
            if cmd_restart(None):
                raise ValueError("Route removed. Helper restart failed.")
    elif action == "on":
        check(_serve("status", "--json"), True)
        if not shutil.which("node"):
            raise ValueError("Install Node.js before turning on the phone relay.")
        if not configured() or not listener():
            ui.set_mod(SWITCH, True)
            if cmd_restart(None):
                raise ValueError("Could not start the helper.")
            for _ in range(40):
                if listener():
                    break
                time.sleep(0.2)
        if not listener():
            raise ValueError("Relay listener unavailable. Routing was left unchanged.")
        route(True)
    state = listener()
    routed = check(_serve("status", "--json"), False)
    print(json.dumps(dict(configured=configured(), routed=routed, listening=bool(state),
                          cues=ui.active(ui.VOICE_CUES), requests=(state or {}).get("requests", 0),
                          measured=(state or {}).get("measured", 0))))
    return int(routed != bool(state) or configured() != routed)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, subprocess.SubprocessError, KeyError, ValueError) as error:
        raise SystemExit(str(error) if isinstance(error, ValueError) else "Could not verify local routing.") from None
