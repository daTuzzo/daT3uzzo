"""Windows capture for the local add-on. One authenticated socket owns one temporary clip."""
from __future__ import annotations

import asyncio
import contextlib
import ctypes
import hmac
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from websockets.exceptions import ConnectionClosed

from . import config, ui

LIMIT = 300
MAX_VIDEO = 42 * 1024 * 1024
MAX_CLIP = 48 * 1024 * 1024
RATE = 16000
_busy = asyncio.Lock()
_preview = asyncio.Lock()


class CaptureError(Exception):
    """Only these messages can go back to the composer."""


def sources(windows: bool) -> dict[str, str]:
    """Look up handles locally. An absent choice must never fall back to another window."""
    if os.name != "nt":
        raise CaptureError("Screen recording requires Windows.")
    from ctypes import wintypes as w

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("area", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]

    user = ctypes.windll.user32
    choices = {}

    @ctypes.WINFUNCTYPE(w.BOOL, w.HANDLE, w.HDC, ctypes.POINTER(w.RECT), w.LPARAM)
    def display(handle, _dc, _rect, _data):
        info = MonitorInfo(ctypes.sizeof(MonitorInfo))
        if user.GetMonitorInfoW(w.HANDLE(handle), ctypes.byref(info)):
            rect = info.area
            primary = info.flags & 1
            where = "left" if rect.right <= 0 else "right" if rect.left > 0 else "above" if rect.bottom <= 0 else "below"
            name = "Main display" if primary else f"Display {len(choices) + 1} ({where})"
            choices[f"display-{handle}"] = f"{name} · {rect.right - rect.left} × {rect.bottom - rect.top}"
        return True

    user.EnumDisplayMonitors(None, None, display, 0)
    if windows:
        @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        def window(handle, _data):
            hwnd = w.HWND(handle)
            if not user.IsWindowVisible(hwnd) or user.IsIconic(hwnd) or hwnd.value == user.GetShellWindow():
                return True
            cloaked = w.DWORD()
            ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)
            title, pid = ctypes.create_unicode_buffer(256), w.DWORD()
            if (not cloaked.value and user.GetWindowTextW(hwnd, title, len(title))
                    and user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))):
                choices[f"window-{handle}-{pid.value}"] = title.value
            return True

        user.EnumWindows(window, 0)
    return choices


def target(choice: str, choices: dict[str, str]) -> str:
    if choice == "main":
        choice = next((key for key, label in choices.items()
                       if key.startswith("display-") and label.startswith("Main display")), "")
    kind, _, rest = choice.partition("-")
    handle = rest.partition("-")[0]
    if choice not in choices or kind not in ("window", "display") or not handle.isdecimal() or not int(handle):
        raise CaptureError("Source unavailable. Restore it or choose another source.")
    return ("hwnd=" if kind == "window" else "hmonitor=") + handle


def app_details(choices):
    try:
        from .screen_preview import app_info
    except (ImportError, AttributeError):
        return {}
    details = {}
    for key in choices:
        if key.startswith("window-"):
            with contextlib.suppress(OSError, ValueError):
                details[key] = app_info(key)
    return details


async def previews(ws, ids):
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 6 or
            not all(isinstance(key, str) for key in ids) or _busy.locked()):
        return
    async with _preview:
        choices = await asyncio.to_thread(sources, any(key.startswith("window-") for key in ids))
        keys = [key for key in dict.fromkeys(ids) if key in choices]
        if not keys or _busy.locked() or ws.close_code is not None or not ui.active(ui.RECORDER):
            return
        worker = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "dat3uzzo.screen_preview", *keys, cwd=config.PROJECT_ROOT,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            limit=512 * 1024, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        closed = asyncio.create_task(ws.wait_closed())
        try:
            async with asyncio.timeout(3):
                for _ in keys:
                    read = asyncio.create_task(worker.stdout.readline())
                    try:
                        await asyncio.wait((read, closed), return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        if not read.done():
                            read.cancel()
                    if closed.done() or _busy.locked() or not ui.active(ui.RECORDER):
                        break
                    line = read.result()
                    if not line:
                        break
                    await ws.send(line.decode("ascii"))
        finally:
            closed.cancel()
            await terminate(worker)


def capture_args(source: str, path: Path) -> list[str]:
    graph = (f"gfxcapture={source}:max_framerate=12:resize_mode=scale_aspect:display_border=1,"
             r"hwdownload,format=bgra,scale=w=min(1600\,iw):h=min(1000\,ih):"
             "force_original_aspect_ratio=decrease:force_divisible_by=2:flags=fast_bilinear,format=yuv420p")
    # Static windows can block a graceful quit. A flushed transport stream needs no trailer.
    return ["-filter_complex", graph, "-fps_mode", "vfr", "-enc_time_base", "1:1000",
            "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-tune", "zerolatency",
            "-crf", "22", "-maxrate", "950k", "-bufsize", "1900k", "-g", "24",
            "-t", str(LIMIT + 2), "-fs", str(MAX_VIDEO), "-muxdelay", "0", "-flush_packets", "1",
            "-f", "mpegts", str(path)]


def mux_args(folder: Path, tracks: list[tuple[str, int, int]], duration: float) -> list[str]:
    args = ["-f", "mpegts", "-i", str(folder / "screen.ts")]
    maps = ["-map", "0:v:0", "-c:v", "copy"]
    for index, (name, rate, delay_ms) in enumerate(tracks):
        args += ["-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", str(folder / (name + ".pcm"))]
        maps += ["-map", f"{index + 1}:a:0", f"-filter:a:{index}", f"adelay={delay_ms}:all=1,apad",
                 f"-metadata:s:a:{index}", f"handler_name={name}", f"-disposition:a:{index}",
                 "default" if index == 0 else "0"]
    if tracks:
        maps += ["-c:a", "aac", "-b:a", "64k"]
    return args + maps + ["-t", f"{duration:.3f}", "-movflags", "+faststart", str(folder / "clip.mp4")]


@contextlib.contextmanager
def system_track(folder: Path, start: float):
    """The pinned Python binding exposes loopback through its native device configuration."""
    import miniaudio as ma

    class Loopback(ma.CaptureDevice):
        def __init__(self):
            ma.AbstractDevice.__init__(self)
            self.format = ma.SampleFormat.SIGNED16
            self.nchannels, self.sample_width = 1, 2
            self._ffi_handle = ma.ffi.new_handle(self)
            self._context = self._make_context([ma.Backend.WASAPI])
            cfg = ma.lib.ma_device_config_init(ma.lib.ma_device_type_loopback)
            cfg.sampleRate, cfg.capture.channels, cfg.capture.format = RATE, 1, self.format.value
            cfg.periodSizeInMilliseconds = 40
            cfg.pUserData = self._ffi_handle
            cfg.dataCallback = ma.lib._internal_data_callback
            if ma.lib.ma_device_init(self._context, ma.ffi.addressof(cfg), self._device) != ma.lib.MA_SUCCESS:
                self._device = None
                raise CaptureError("System audio unavailable. Check your Windows output device.")

    def receive(file):
        while True:
            samples = yield
            # WASAPI can stop delivering buffers while the speakers are silent.
            offset = min(int((time.monotonic() - start) * RATE), RATE * (LIMIT + 1)) - len(samples)
            if offset > file.tell() // 2 + RATE // 8:
                file.seek(offset * 2)
            file.write(samples)

    with (folder / "System.pcm").open("wb") as file, Loopback() as device:
        callback = receive(file)
        next(callback)
        device.start(callback)
        yield


async def run_ffmpeg(exe: str, args: list[str]):
    return await asyncio.create_subprocess_exec(
        exe, "-nostdin", "-v", "error", *args, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


async def terminate(process):
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    await process.wait()


async def record(ws, folder: Path, choice: str, mic: bool, system: bool, system_text: bool = False):
    exe = shutil.which("ffmpeg")
    if not exe:
        raise CaptureError("Install FFmpeg with gfxcapture and restart the helper.")
    choices = await asyncio.to_thread(sources, choice.startswith("window-"))
    source = target(choice, choices)
    path = folder / "screen.ts"
    process = await run_ffmpeg(exe, capture_args(source, path))
    tracks = []
    try:
        deadline = time.monotonic() + 8
        while not path.exists() or not path.stat().st_size:
            if process.returncode is not None or time.monotonic() > deadline:
                raise CaptureError("No video. Check the source and FFmpeg gfxcapture support.")
            await asyncio.sleep(.04)
        start = time.monotonic()
        with contextlib.ExitStack() as stack:
            if system:
                stack.enter_context(system_track(folder, start))
            if mic:
                audio = stack.enter_context((folder / "Microphone.pcm").open("wb"))
            await ws.send(json.dumps({"type": "ready", "seconds": LIMIT}))
            while True:
                if process.returncode is not None:
                    raise CaptureError("The capture source closed or recording stopped.")
                if not ui.active(ui.RECORDER):
                    return
                if time.monotonic() - start > LIMIT + 1 or path.stat().st_size >= MAX_VIDEO:
                    raise CaptureError("Recording limit reached. Try a shorter clip.")
                try:
                    data = await asyncio.wait_for(ws.recv(), 1)
                except TimeoutError:
                    continue
                if data == "cancel":
                    return
                if data == "stop":
                    break
                if (not mic or not isinstance(data, bytes) or not 0 < len(data) <= RATE * 2
                        or len(data) % 2 or audio.tell() + len(data) > RATE * 2 * LIMIT):
                    raise CaptureError("Invalid microphone stream.")
                if not tracks:
                    delay = time.monotonic() - start - len(data) / (2 * RATE)
                    tracks.append(("Microphone", RATE, max(0, round(delay * 1000))))
                audio.write(data)
            duration = time.monotonic() - start
    finally:
        await terminate(process)

    if mic and not tracks:
        raise CaptureError("No microphone samples arrived. Check T3 voice input.")
    if system:
        path = folder / "System.pcm"
        if not path.stat().st_size:
            path.write_bytes(b"\0\0")
        tracks.append(("System", RATE, 0))
    process = await run_ffmpeg(exe, mux_args(folder, tracks, duration))
    try:
        code = await asyncio.wait_for(process.wait(), 30)
    finally:
        await terminate(process)
    clip = folder / "clip.mp4"
    if code or not clip.exists() or not 0 < clip.stat().st_size <= MAX_CLIP:
        raise CaptureError("Could not finish the clip. Try a shorter recording.")
    if not ui.active(ui.RECORDER):
        return
    await ws.send(json.dumps({"type": "clip", "size": clip.stat().st_size}))
    with clip.open("rb") as file:
        while chunk := file.read(256 * 1024):
            await ws.send(chunk)
    if system and system_text:
        # Send only the isolated loopback samples. The browser owns T3's transcription grant.
        path = folder / "System.pcm"
        size = min(path.stat().st_size, int(duration * RATE) * 2, LIMIT * RATE * 2)
        await ws.send(json.dumps({"type": "system-pcm", "size": size}))
        with path.open("rb") as file:
            while size > 0 and (chunk := file.read(min(256 * 1024, size))):
                await ws.send(chunk)
                size -= len(chunk)
    await ws.send('{"type":"done"}')


async def handler(ws, token: str):
    try:
        first = await asyncio.wait_for(ws.recv(), 5)
        if not token or not isinstance(first, str) or not first.isascii() or not hmac.compare_digest(first, token):
            return
        msg = json.loads(await asyncio.wait_for(ws.recv(), 5))
        if not isinstance(msg, dict) or not ui.active(ui.RECORDER):
            return
        if msg.get("action") == "sources":
            choices = await asyncio.to_thread(sources, True)
            result = {"sources": choices}
            if msg.get("details") is True:
                result["apps"] = await asyncio.to_thread(app_details, choices)
            await ws.send(json.dumps(result))
            return
        if msg.get("action") == "previews":
            await previews(ws, msg.get("ids"))
            return
        if msg.get("action") != "record" or not isinstance(msg.get("source"), str):
            return
        if _busy.locked():
            raise CaptureError("A recording is already running.")
        async with _busy:
            with tempfile.TemporaryDirectory(dir=config.data_dir(), prefix="clip-") as tmp:
                await record(ws, Path(tmp), msg["source"], msg.get("mic") is True,
                             msg.get("system") is True, msg.get("systemText") is True)
    except ConnectionClosed:
        return
    except Exception as exc:
        # Never log microphone buffers, tokens, window titles or device diagnostics.
        message = str(exc) if isinstance(exc, CaptureError) else "Screen recorder unavailable."
        with contextlib.suppress(ConnectionClosed):
            await ws.send(json.dumps({"error": message}))
