"""Native capture on macOS: app windows and system audio through ScreenCaptureKit.

FFmpeg on macOS records whole displays only, and hears system audio only through a loopback
device such as BlackHole. mac_capture.swift fills both gaps. The helper compiles it once with
the Xcode command line tools into the data folder. Without them the recorder keeps its display
only behavior.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import os
import platform
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path

from . import config

log = logging.getLogger("dat3uzzo")

SOURCE = Path(__file__).with_name("mac_capture.swift")
MIN_MACOS = (13, 0)  # system audio capture in ScreenCaptureKit
PREFIX = "capture-"
_lock = threading.Lock()
_started = False
last_error = ""  # why the last build failed, for install and the tests


def supported() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        version = tuple(int(part) for part in platform.mac_ver()[0].split(".")[:2])
    except ValueError:
        return False
    return len(version) == 2 and version >= MIN_MACOS


def binary_path(folder: Path | None = None) -> Path:
    digest = hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:12]
    return (folder or config.data_dir() / "bin") / f"{PREFIX}{digest}"


def binary(folder: Path | None = None) -> Path | None:
    """The compiled helper for the current source, or None."""
    if not supported():
        return None
    path = binary_path(folder)
    return path if path.is_file() and os.access(path, os.X_OK) else None


def compiler() -> list[str] | None:
    """swiftc, only when the command line tools are installed. The /usr/bin shims would
    otherwise open the system's install dialog from a background helper."""
    try:
        proc = subprocess.run(["xcode-select", "-p"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode or not Path(proc.stdout.strip()).is_dir():
        return None
    swiftc = shutil.which("swiftc")
    return [swiftc] if swiftc else None


def build(folder: Path | None = None, timeout: float = 300) -> Path | None:
    """Compile the helper once per source version. Returns None when it cannot be built."""
    global last_error
    with _lock:
        if found := binary(folder):
            return found
        if not supported() or not (cmd := compiler()):
            return None
        path = binary_path(folder)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        try:
            # Its own process group: on a timeout the compiler's worker processes end too, and
            # nothing keeps the error pipe open.
            proc = subprocess.Popen(
                [*cmd, "-O", "-swift-version", "5", "-o", str(tmp), str(SOURCE)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                text=True, errors="replace", start_new_session=True)
        except OSError as e:
            last_error = f"could not start swiftc: {e}"
            log.warning("mac capture: build failed: %s", last_error)
            return None
        try:
            _, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            err = f"swiftc took longer than {timeout:.0f} s"
        if proc.returncode or not tmp.is_file():
            last_error = (err or "").strip()[-500:] or f"swiftc exited with {proc.returncode}"
            log.warning("mac capture: build failed: %s", last_error)
            with contextlib.suppress(OSError):
                tmp.unlink()
            return None
        last_error = ""
        os.replace(tmp, path)
        for old in path.parent.glob(PREFIX + "*"):
            if old != path:
                with contextlib.suppress(OSError):
                    old.unlink()
        log.info("mac capture: built %s", path.name)
        return path


def build_in_background() -> None:
    """Start one build for this process when the helper is missing. Never blocks."""
    global _started
    if _started or not supported() or binary():
        return
    _started = True
    threading.Thread(target=build, name="mac-capture-build", daemon=True).start()


def windows(icons: bool = False, exe: Path | None = None) -> list[dict]:
    """App windows on screen: id, pid, app, title, and icon (base64 PNG) when asked."""
    exe = exe or binary()
    if not exe:
        return []
    try:
        proc = subprocess.run([str(exe), "windows", *(["--icons"] if icons else [])],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=8)
        items = json.loads(proc.stdout) if proc.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    out = []
    for item in items if isinstance(items, list) else []:
        if (isinstance(item, dict) and isinstance(item.get("id"), int) and item["id"] > 0
                and isinstance(item.get("pid"), int) and item["pid"] > 0):
            out.append({"id": item["id"], "pid": item["pid"], "app": str(item.get("app") or ""),
                        "title": str(item.get("title") or ""),
                        "icon": item.get("icon") if isinstance(item.get("icon"), str) else None})
    return out


def shot(window_id: int, exe: Path | None = None, max_bytes: int = 350_000) -> str | None:
    """A base64 JPEG still of one window, or None."""
    exe = exe or binary()
    if not exe:
        return None
    try:
        proc = subprocess.run([str(exe), "shot", str(int(window_id))], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    data = proc.stdout
    if proc.returncode or not data or len(data) > max_bytes or not data.startswith(b"\xff\xd8"):
        return None
    return base64.b64encode(data).decode("ascii")


def read_size(stream, limit: int = 32) -> tuple[int, int] | None:
    """Read the "<width> <height>" line byte by byte, so no frame data is consumed."""
    line = b""
    while len(line) < limit:
        byte = stream.read(1)
        if not byte:
            return None
        if byte == b"\n":
            break
        line += byte
    parts = line.split()
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return None
    width, height = int(parts[0]), int(parts[1])
    if not (2 <= width <= 4096 and 2 <= height <= 4096) or width % 2 or height % 2:
        return None
    return width, height
