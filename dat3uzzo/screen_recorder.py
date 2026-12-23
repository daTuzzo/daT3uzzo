"""Cross-platform screen capture. One authenticated socket owns one temporary recording."""
from __future__ import annotations

import asyncio
import contextlib
import ctypes
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from websockets.exceptions import ConnectionClosed

from . import config, mac_capture, ui

LIMIT = 300
# Leave room for transcription and attachment limits, even with both AAC tracks.
PART_SECONDS = 270
MAX_PARTS = 100
MAX_VIDEO = 42 * 1024 * 1024
MAX_CLIP = 48 * 1024 * 1024
RATE = 16000
_busy = asyncio.Lock()
_preview = asyncio.Lock()

_SCALE_VF = (
    r"scale=w=min(1600\,iw):h=min(1000\,ih):"
    "force_original_aspect_ratio=decrease:force_divisible_by=2:flags=fast_bilinear,format=yuv420p"
)
_MACOS_SCREEN_RE = re.compile(r"^Capture screen\s+(\d+)$", re.I)
_MACOS_LOOPBACK_RE = re.compile(
    r"\b(?:blackhole|soundflower|loopback(?:\s+audio)?|vb-cable|background\s+music)\b",
    re.I,
)
_MACOS_PERM_RE = re.compile(
    r"permission\s+denied|not\s+permitted|not\s+authorized|unauthorized|"
    r"screen\s+recording|cannot\s+(?:open|create)\s+screen|"
    r"input/output\s+error|access\s+denied",
    re.I,
)
_XRANDR_RE = re.compile(r"^(\S+)\s+connected\s+(primary\s+)?(\d+)x(\d+)\+(\d+)\+(\d+)\b")
_XWININFO_RE = re.compile(
    r'^\s+(0x[0-9a-fA-F]+)\s+"((?:\\.|[^"\\])+)":\s+\(([^)]*)\)\s+(\d+)x(\d+)([+-]\d+)([+-]\d+)\b'
)
_X11_DISPLAY_KEY_RE = re.compile(r"^display-\d+-(\d+)x(\d+)\+(\d+)\+(\d+)$")
_X11_WINDOW_KEY_RE = re.compile(r"^window-(\d+)-\d+$")
_MACOS_WINDOW_KEY_RE = re.compile(r"^window-(\d+)-(\d+)$")
_WAYLAND_ERROR = "Screen recording is not supported on Linux Wayland. Use an X11 session."
_MACOS_PERM_ERROR = (
    "Screen Recording permission is required. Enable it in "
    "System Settings > Privacy & Security > Screen & System Audio Recording, then retry."
)


class CaptureError(Exception):
    """Only these messages can go back to the composer."""


def _platform() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        session = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
        if session == "wayland" or (session != "x11" and os.environ.get("WAYLAND_DISPLAY", "").strip()):
            return "linux-wayland"
        if os.environ.get("DISPLAY", "").strip():
            return "linux-x11"
        return "unsupported"
    return "unsupported"


def parse_avfoundation_devices(output: str) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """Parse video and audio devices from `ffmpeg -f avfoundation -list_devices true -i ""` output."""
    video: list[tuple[int, str]] = []
    audio: list[tuple[int, str]] = []
    section: list[tuple[int, str]] | None = None
    for line in output.splitlines():
        if "AVFoundation video devices:" in line:
            section = video
            continue
        if "AVFoundation audio devices:" in line:
            section = audio
            continue
        if section is None:
            continue
        match = re.search(r"(?:^|\]\s+)\[(\d+)\]\s+(.+?)\s*$", line)
        if match:
            section.append((int(match.group(1)), match.group(2)))
    return video, audio


def find_macos_loopback(audio_devices: list[tuple[int, str]]) -> tuple[int, str] | None:
    for idx, name in audio_devices:
        if _MACOS_LOOPBACK_RE.search(name):
            return idx, name
    return None


def _list_avfoundation_raw(exe: str | None = None) -> tuple[str, int]:
    exe = exe or shutil.which("ffmpeg")
    if not exe:
        return "", -1
    try:
        proc = subprocess.run(
            [exe, "-nostdin", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", timeout=5,
        )
        return proc.stderr or proc.stdout or "", proc.returncode
    except (OSError, subprocess.SubprocessError):
        return "", -1


def macos_loopback_device(exe: str | None = None) -> tuple[int, str] | None:
    output, code = _list_avfoundation_raw(exe)
    if code == -1 and not output:
        return None
    _, audio = parse_avfoundation_devices(output)
    return find_macos_loopback(audio)


def parse_xrandr(output: str) -> list[dict]:
    """Parse active connected displays from `xrandr --query` output."""
    monitors = []
    for line in output.splitlines():
        match = _XRANDR_RE.match(line)
        if not match:
            continue
        name, primary, w, h, x, y = match.groups()
        width, height = int(w), int(h)
        if width <= 0 or height <= 0:
            continue
        monitors.append({
            "name": name,
            "primary": bool(primary),
            "width": width,
            "height": height,
            "x": int(x),
            "y": int(y),
        })
    if monitors and not any(m["primary"] for m in monitors):
        origin = next((m for m in monitors if m["x"] == 0 and m["y"] == 0), monitors[0])
        origin["primary"] = True
    return monitors


def parse_wmctrl(output: str) -> list[dict]:
    """Parse windows from `wmctrl -lp` output (wid, desktop, pid, host, title)."""
    items = []
    for line in output.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 5:
            continue
        wid_str, desktop, pid_str, _host, title = parts
        title = title.strip()
        if not title or desktop == "-1":
            continue
        try:
            wid = int(wid_str, 16)
            pid = int(pid_str)
        except ValueError:
            continue
        if wid <= 0:
            continue
        items.append({"id": wid, "pid": max(0, pid), "title": title})
    return items


def parse_xwininfo(output: str) -> list[dict]:
    """Parse top-level named windows from `xwininfo -root -tree` output."""
    items = []
    for line in output.splitlines():
        match = _XWININFO_RE.match(line)
        if not match:
            continue
        wid_str, raw_title, raw_class, w, h, _x, _y = match.groups()
        width, height = int(w), int(h)
        if width < 64 or height < 64:
            continue
        try:
            wid = int(wid_str, 16)
        except ValueError:
            continue
        if wid <= 0:
            continue
        title = raw_title.replace(r'\"', '"').replace(r"\\", "\\").strip()
        if not title:
            continue
        classes = re.findall(r'"([^"]+)"', raw_class)
        app = classes[-1] if classes else ""
        items.append({"id": wid, "pid": 0, "app": app, "title": title})
    return items


def parse_pactl_default_sink(output: str) -> str | None:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if not lines:
        return None
    sink = lines[0]
    if sink.startswith("@") or sink.lower() == "(none)":
        return None
    return sink


def parse_pactl_info_sink(output: str) -> str | None:
    for line in output.splitlines():
        if line.lower().startswith("default sink:"):
            sink = line.split(":", 1)[1].strip()
            if sink and not sink.startswith("@") and sink.lower() != "(none)":
                return sink
    return None


def linux_pulse_monitor() -> str | None:
    pactl = shutil.which("pactl")
    if not pactl:
        return None
    try:
        proc = subprocess.run(
            [pactl, "get-default-sink"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", timeout=3,
        )
        if proc.returncode == 0:
            sink = parse_pactl_default_sink(proc.stdout)
            if sink:
                return f"{sink}.monitor"
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        proc = subprocess.run(
            [pactl, "info"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", timeout=3,
        )
        if proc.returncode == 0:
            sink = parse_pactl_info_sink(proc.stdout)
            if sink:
                return f"{sink}.monitor"
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def capabilities() -> dict | None:
    """Local recorder capabilities for the add-on bundle, or None for browser sharing only."""
    plat = _platform()
    if plat == "windows":
        return {"sources": ["display", "window"], "systemAudio": True}
    if plat == "macos":
        if not shutil.which("ffmpeg"):
            return None
        if mac_capture.binary():
            return {"sources": ["display", "window"], "systemAudio": True}
        mac_capture.build_in_background()
        return {"sources": ["display"], "systemAudio": macos_loopback_device() is not None}
    if plat == "linux-x11":
        if not shutil.which("ffmpeg") or not shutil.which("xrandr"):
            return None
        src = ["display"]
        if shutil.which("wmctrl") or shutil.which("xwininfo"):
            src.append("window")
        return {"sources": src, "systemAudio": linux_pulse_monitor() is not None}
    return None


def _windows_sources(windows: bool) -> dict[str, str]:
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


def _macos_sources(windows: bool = False) -> dict[str, str]:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise CaptureError("Install FFmpeg and restart the helper.")
    output, code = _list_avfoundation_raw(exe)
    if code == -1 and not output:
        raise CaptureError("Could not list macOS displays. Check FFmpeg.")
    video, _ = parse_avfoundation_devices(output)
    screens: list[tuple[int, int]] = []
    for dev_idx, name in video:
        match = _MACOS_SCREEN_RE.match(name)
        if match:
            screens.append((int(match.group(1)), dev_idx))
    if not screens:
        if _MACOS_PERM_RE.search(output):
            raise CaptureError(_MACOS_PERM_ERROR)
        raise CaptureError(
            "No macOS display found. Check Screen Recording permission in "
            "System Settings > Privacy & Security > Screen & System Audio Recording."
        )
    screens.sort()
    choices: dict[str, str] = {}
    for pos, (_screen_num, dev_idx) in enumerate(screens):
        choices[f"display-{dev_idx}"] = "Main display" if pos == 0 else f"Display {pos + 1}"
    if windows:
        for item in mac_capture.windows():
            choices[f"window-{item['id']}-{item['pid']}"] = item["title"] or item["app"]
    return choices


def _linux_x11_sources(windows: bool) -> dict[str, str]:
    xrandr = shutil.which("xrandr")
    if not xrandr:
        raise CaptureError("Install xrandr to list X11 displays.")
    try:
        proc = subprocess.run(
            [xrandr, "--query"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        raise CaptureError("Could not list X11 displays. Check DISPLAY and xrandr.") from None
    if proc.returncode != 0:
        raise CaptureError("Could not list X11 displays. Check DISPLAY and xrandr.")
    monitors = parse_xrandr(proc.stdout)
    if not monitors:
        raise CaptureError("No active X11 displays found.")
    primary = next(m for m in monitors if m["primary"])
    choices: dict[str, str] = {}
    for idx, mon in enumerate(monitors):
        w, h, x, y = mon["width"], mon["height"], mon["x"], mon["y"]
        if mon["primary"]:
            name = "Main display"
        else:
            if x + w <= primary["x"]:
                where = "left"
            elif x >= primary["x"] + primary["width"]:
                where = "right"
            elif y + h <= primary["y"]:
                where = "above"
            else:
                where = "below"
            name = f"Display {len(choices) + 1} ({where})"
        choices[f"display-{idx}-{w}x{h}+{x}+{y}"] = f"{name} · {w} × {h}"
    if windows:
        win_items: list[dict] = []
        wmctrl_ok = False
        wmctrl = shutil.which("wmctrl")
        if wmctrl:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                wproc = subprocess.run(
                    [wmctrl, "-lp"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace", timeout=5,
                )
                if wproc.returncode == 0:
                    wmctrl_ok = True
                    win_items = parse_wmctrl(wproc.stdout)
        if not wmctrl_ok:
            xwininfo = shutil.which("xwininfo")
            if xwininfo:
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    wproc = subprocess.run(
                        [xwininfo, "-root", "-tree"],
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        text=True, encoding="utf-8", errors="replace", timeout=5,
                    )
                    if wproc.returncode == 0:
                        win_items = parse_xwininfo(wproc.stdout)
        for item in win_items:
            choices[f"window-{item['id']}-{item['pid']}"] = item["title"]
    return choices


def sources(windows: bool) -> dict[str, str]:
    """Look up handles locally. An absent choice must never fall back to another window."""
    plat = _platform()
    if plat == "windows":
        return _windows_sources(windows)
    if plat == "macos":
        return _macos_sources(windows)
    if plat == "linux-x11":
        return _linux_x11_sources(windows)
    if plat == "linux-wayland":
        raise CaptureError(_WAYLAND_ERROR)
    raise CaptureError("Screen recording is not supported on this platform or session.")


def target(choice: str, choices: dict[str, str]) -> str:
    plat = _platform()
    if plat == "linux-wayland":
        raise CaptureError(_WAYLAND_ERROR)
    if plat == "unsupported":
        raise CaptureError("Screen recording is not supported on this platform or session.")
    if choice == "main":
        choice = next((key for key, label in choices.items()
                       if key.startswith("display-") and label.startswith("Main display")), "")
    if choice not in choices:
        raise CaptureError("Source unavailable. Restore it or choose another source.")
    if plat == "windows":
        kind, _, rest = choice.partition("-")
        handle = rest.partition("-")[0]
        if kind not in ("window", "display") or not handle.isdecimal() or not int(handle):
            raise CaptureError("Source unavailable. Restore it or choose another source.")
        return ("hwnd=" if kind == "window" else "hmonitor=") + handle
    if plat == "macos":
        m = _MACOS_WINDOW_KEY_RE.fullmatch(choice)
        if m and int(m.group(1)):
            return f"scwindow={int(m.group(1))}"
        kind, _, rest = choice.partition("-")
        if kind != "display" or not rest.isdecimal():
            raise CaptureError("Source unavailable. Restore it or choose another source.")
        return f"avfoundation={int(rest)}"
    if plat == "linux-x11":
        m = _X11_DISPLAY_KEY_RE.fullmatch(choice)
        if m:
            w, h, x, y = (int(v) for v in m.groups())
            if w > 0 and h > 0:
                return f"x11display={w}x{h}+{x}+{y}"
        m = _X11_WINDOW_KEY_RE.fullmatch(choice)
        if m:
            wid = int(m.group(1))
            if wid > 0:
                return f"x11window={hex(wid)}"
        raise CaptureError("Source unavailable. Restore it or choose another source.")
    raise CaptureError("Source unavailable. Restore it or choose another source.")


def app_details(choices):
    if _platform() == "macos":
        found = {f"window-{item['id']}-{item['pid']}": item for item in mac_capture.windows(icons=True)}
        return {key: {"app": found[key]["app"], "icon": found[key]["icon"]}
                for key in choices if key in found}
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
    plat = _platform()
    if plat in ("linux-wayland", "unsupported"):
        return
    if plat != "windows" and not shutil.which("ffmpeg"):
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
            async with asyncio.timeout(3 if plat == "windows" else 8):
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


def _encode_args(path: Path, parts: int = 0) -> list[str]:
    # Static windows can block a graceful quit. A flushed transport stream needs no trailer.
    video = ["-fps_mode", "vfr", "-enc_time_base", "1:1000",
            "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-tune", "zerolatency",
            "-crf", "22", "-maxrate", "950k", "-bufsize", "1900k", "-g", "24"]
    if parts:
        # Keep the source open. A static window may skip entire intervals, so
        # retain empty indices to keep later motion aligned with the audio.
        return video + ["-t", str(parts * PART_SECONDS + 2),
                        "-force_key_frames", f"expr:gte(t,n_forced*{PART_SECONDS})",
                        "-f", "segment", "-segment_time", str(PART_SECONDS),
                        "-segment_time_delta", "0.001", "-write_empty_segments", "1",
                        "-segment_format", "mpegts", "-segment_format_options", "flush_packets=1",
                        "-muxdelay", "0", str(path)]
    return video + ["-t", str(LIMIT + 2), "-fs", str(MAX_VIDEO), "-muxdelay", "0",
                    "-flush_packets", "1", "-f", "mpegts", str(path)]


def capture_args(source: str, path: Path, parts: int = 0, *, size: tuple[int, int] | None = None) -> list[str]:
    if source.startswith(("hwnd=", "hmonitor=")):
        graph = (f"gfxcapture={source}:max_framerate=12:resize_mode=scale_aspect:display_border=1,"
                 f"hwdownload,format=bgra,{_SCALE_VF}")
        return ["-filter_complex", graph, *_encode_args(path, parts)]
    if source.startswith("avfoundation="):
        index = source.removeprefix("avfoundation=")
        if not index.isdecimal():
            raise CaptureError("Source unavailable. Restore it or choose another source.")
        # AVFoundation reports its screen stream at 1,000,000 fps. x264 would spread the VBV
        # budget over that rate, pin QP at 51 and fade the picture to flat gray. fps=12 declares
        # the real rate to the encoder.
        return ["-f", "avfoundation", "-capture_cursor", "1", "-framerate", "12",
                "-i", f"{index}:none", "-vf", f"fps=12,{_SCALE_VF}", *_encode_args(path, parts)]
    if source.startswith("scwindow="):
        # mac_capture writes raw frames of a fixed size at 12 per second to FFmpeg's stdin.
        if not source.removeprefix("scwindow=").isdecimal() or not size:
            raise CaptureError("Source unavailable. Restore it or choose another source.")
        return ["-f", "rawvideo", "-pix_fmt", "bgra", "-video_size", f"{size[0]}x{size[1]}",
                "-framerate", "12", "-i", "pipe:0", "-vf", _SCALE_VF, *_encode_args(path, parts)]
    if source.startswith("x11display="):
        spec = source.removeprefix("x11display=")
        match = re.fullmatch(r"(\d+)x(\d+)\+(\d+)\+(\d+)", spec)
        if not match:
            raise CaptureError("Source unavailable. Restore it or choose another source.")
        w, h, x, y = match.groups()
        display = os.environ.get("DISPLAY", "").strip() or ":0"
        return ["-f", "x11grab", "-framerate", "12", "-draw_mouse", "1",
                "-video_size", f"{w}x{h}", "-i", f"{display}+{x},{y}",
                "-vf", _SCALE_VF, *_encode_args(path, parts)]
    if source.startswith("x11window="):
        wid = source.removeprefix("x11window=")
        if not re.fullmatch(r"0x[0-9a-fA-F]+", wid):
            raise CaptureError("Source unavailable. Restore it or choose another source.")
        display = os.environ.get("DISPLAY", "").strip() or ":0"
        return ["-f", "x11grab", "-framerate", "12", "-draw_mouse", "1",
                "-window_id", wid, "-i", display,
                "-vf", _SCALE_VF, *_encode_args(path, parts)]
    raise CaptureError("Source unavailable. Restore it or choose another source.")


def system_audio_args(plat: str, device: str, path: Path, seconds: int = LIMIT) -> list[str]:
    if plat == "macos":
        return ["-f", "avfoundation", "-i", f":{device}", "-ac", "1", "-ar", str(RATE),
                "-f", "s16le", "-t", str(seconds + 2), str(path)]
    if plat == "linux-x11":
        return ["-f", "pulse", "-i", device, "-ac", "1", "-ar", str(RATE),
                "-f", "s16le", "-t", str(seconds + 2), str(path)]
    raise CaptureError("System audio is not supported on this platform.")


def mux_args(folder: Path, tracks: list[tuple[str, int, int]], duration: float,
             video: Path | None = None) -> list[str]:
    source = video or folder / "screen.ts"
    args = ["-f", "concat" if source.suffix == ".ffconcat" else "mpegts", "-i", str(source)]
    maps = ["-map", "0:v:0", "-c:v", "copy"]
    if video is not None:
        # A window can stop changing before the boundary. Hold the final frame
        # for the rest of the part even when no audio track carries its duration.
        maps += ["-bsf:v", f"setts=duration='if(eq(NEXT_PTS,NOPTS),max(1,{duration:.3f}/TB-PTS),DURATION)'"]
    for index, (name, rate, delay_ms) in enumerate(tracks):
        args += ["-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", str(folder / (name + ".pcm"))]
        maps += ["-map", f"{index + 1}:a:0", f"-filter:a:{index}", f"adelay={delay_ms}:all=1,apad",
                 f"-metadata:s:a:{index}", f"handler_name={name}", f"-disposition:a:{index}",
                 "default" if index == 0 else "0"]
    if tracks:
        maps += ["-c:a", "aac", "-b:a", "64k"]
    return args + maps + ["-t", f"{duration:.3f}", "-movflags", "+faststart", str(folder / "clip.mp4")]


@contextlib.contextmanager
def _ffmpeg_system_track(folder: Path, plat: str, device: str, exe: str, seconds: int = LIMIT):
    pcm_path = folder / "System.pcm"
    pcm_path.touch()
    args = system_audio_args(plat, device, pcm_path, seconds)
    proc = subprocess.Popen(
        [exe, "-nostdin", "-y", "-v", "error", *args[:-1], "-flush_packets", "1", str(pcm_path)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        yield proc
    finally:
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    proc.kill()
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    proc.wait(timeout=2)
        with contextlib.suppress(OSError):
            size = pcm_path.stat().st_size
            if size % 2:
                with pcm_path.open("r+b") as f:
                    f.truncate(size - 1)


def _write_at_time(file, samples: bytes, start: float, seconds: int = LIMIT) -> None:
    """Write 16 kHz s16le samples where they belong in time. A gap of silence stays silent."""
    offset = min(int((time.monotonic() - start) * RATE), RATE * (seconds + 1)) - len(samples) // 2
    if offset > file.tell() // 2 + RATE // 8:
        file.seek(offset * 2)
    file.write(samples)


@contextlib.contextmanager
def _native_system_track(folder: Path, start: float, exe: Path, seconds: int = LIMIT):
    """System audio from ScreenCaptureKit through mac_capture, without a loopback device."""
    proc = subprocess.Popen([str(exe), "audio"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, bufsize=0)

    def pump(file):
        pending = b""
        while data := proc.stdout.read(RATE // 5):
            data, pending = pending + data, b""
            if len(data) % 2:
                data, pending = data[:-1], data[-1:]
            if file.tell() + len(data) <= RATE * 2 * (seconds + 1):
                _write_at_time(file, data, start, seconds)

    with (folder / "System.pcm").open("wb") as file:
        reader = threading.Thread(target=pump, args=(file,), name="mac-system-audio", daemon=True)
        reader.start()
        try:
            yield
        finally:
            _stop_feed(proc, then=lambda: reader.join(timeout=2))


@contextlib.contextmanager
def system_track(folder: Path, start: float, seconds: int = LIMIT):
    """Capture system audio as 16 kHz mono s16le PCM into System.pcm."""
    plat = _platform()
    if plat == "macos" and (native := mac_capture.binary()):
        with _native_system_track(folder, start, native, seconds):
            yield
        return
    if plat == "macos":
        exe = shutil.which("ffmpeg")
        if not exe:
            raise CaptureError("Install FFmpeg and restart the helper.")
        loopback = macos_loopback_device(exe)
        if not loopback:
            raise CaptureError("System audio on macOS requires a loopback audio device such as BlackHole.")
        with _ffmpeg_system_track(folder, plat, str(loopback[0]), exe, seconds) as proc:
            yield proc
        return
    if plat == "linux-x11":
        exe = shutil.which("ffmpeg")
        if not exe:
            raise CaptureError("Install FFmpeg and restart the helper.")
        monitor = linux_pulse_monitor()
        if not monitor:
            raise CaptureError("System audio unavailable. Check PulseAudio or PipeWire.")
        with _ffmpeg_system_track(folder, plat, monitor, exe, seconds) as proc:
            yield proc
        return
    if plat != "windows":
        raise CaptureError("System audio is not supported on this platform.")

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
            offset = min(int((time.monotonic() - start) * RATE), RATE * (seconds + 1)) - len(samples)
            if offset > file.tell() // 2 + RATE // 8:
                file.seek(offset * 2)
            file.write(samples)

    with (folder / "System.pcm").open("wb", buffering=0) as file, Loopback() as device:
        callback = receive(file)
        next(callback)
        device.start(callback)
        yield


def _startup_error(plat: str, err_path: Path) -> str:
    if plat == "windows":
        return "No video. Check the source and FFmpeg gfxcapture support."
    err_text = ""
    with contextlib.suppress(OSError):
        if err_path.exists():
            with err_path.open("rb") as f:
                err_text = f.read(4096).decode("utf-8", "replace")
    if plat == "macos":
        if _MACOS_PERM_RE.search(err_text):
            return _MACOS_PERM_ERROR
        return "No video. Check the display and macOS Screen Recording permission."
    if plat == "linux-x11":
        low = err_text.lower()
        if "x11grab" in low and ("unknown input format" in low or "not found" in low):
            return "FFmpeg does not have x11grab support. Install a full FFmpeg build and restart the helper."
        return "No video. Check the source and FFmpeg x11grab support."
    return "Screen recording is not supported on this platform or session."


async def run_ffmpeg(exe: str, args: list[str], stdin=None):
    err_file = None
    stderr = subprocess.DEVNULL
    if _platform() != "windows" and args:
        with contextlib.suppress(OSError):
            err_file = Path(args[-1]).with_suffix(".err").open("wb")
            stderr = err_file
    try:
        return await asyncio.create_subprocess_exec(
            exe, "-nostdin", "-v", "error", *args,
            stdin=subprocess.DEVNULL if stdin is None else stdin, stdout=subprocess.DEVNULL, stderr=stderr,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    finally:
        if err_file is not None:
            err_file.close()


def _stop_feed(proc, then=None) -> None:
    """End a mac_capture process, run `then` (a reader may still drain its output), close the pipe."""
    if proc is None:
        return
    if proc.poll() is None:
        with contextlib.suppress(OSError):
            proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                proc.wait(timeout=2)
    if then:
        then()
    with contextlib.suppress(OSError):
        proc.stdout.close()


async def _window_feed(folder: Path, source: str):
    """Start mac_capture for one window. Returns the process and its frame size."""
    exe = mac_capture.binary()
    if not exe:
        raise CaptureError("Source unavailable. Restore it or choose another source.")
    err_path = folder / "capture.err"
    with err_path.open("wb") as err_file:
        proc = subprocess.Popen([str(exe), "video", source.removeprefix("scwindow=")],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err_file, bufsize=0)
    reading = asyncio.ensure_future(asyncio.to_thread(mac_capture.read_size, proc.stdout))
    try:
        size = await asyncio.wait_for(asyncio.shield(reading), 8)
    except TimeoutError:
        size = None
    if size:
        return proc, size
    _stop_feed(proc)  # ends a read still waiting
    with contextlib.suppress(Exception):
        await reading
    err_text = ""
    with contextlib.suppress(OSError):
        err_text = err_path.read_bytes()[:4096].decode("utf-8", "replace")
    if "permission" in err_text:
        raise CaptureError(_MACOS_PERM_ERROR)
    raise CaptureError("No video. The window closed or cannot be captured.")


async def terminate(process):
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    await process.wait()


async def _finish(exe: str, args: list[str]):
    process = await run_ffmpeg(exe, args)
    try:
        if await asyncio.wait_for(process.wait(), 30):
            raise CaptureError("Could not finish the clip. Try a shorter recording.")
    finally:
        await terminate(process)


async def _part_video(exe: str, folder: Path, index: int) -> Path:
    """Keep the previous image when gfxcapture has no changed frames at a boundary."""
    video = folder / f"v-{index:03d}.ts"
    if not index:
        return video
    moving = video.exists() and video.stat().st_size
    if moving:
        probe = shutil.which("ffprobe")
        if not probe:
            return video
        process = await asyncio.create_subprocess_exec(
            probe, "-v", "error", "-f", "mpegts", "-show_entries", "format=start_time",
            "-of", "csv=p=0", str(video), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            out, _ = await asyncio.wait_for(process.communicate(), 5)
        finally:
            await terminate(process)
        if process.returncode or not out.strip() or out.strip() == b"N/A":
            return video
        gap = float(out) - index * PART_SECONDS
        if gap < .15:
            return video

    still = folder / "still.ts"
    if not still.exists():
        previous = folder / f"v-{index - 1:03d}.ts"
        await _finish(exe, ["-sseof", "-1", "-f", "mpegts", "-i", str(previous),
                            "-vf", "reverse", "-frames:v", "1", "-c:v", "libx264",
                            "-pix_fmt", "yuv420p", "-muxdelay", "0", "-f", "mpegts", str(still)])
    if not moving:
        return still
    timeline = folder / "timeline.ffconcat"
    timeline.write_text(f"ffconcat version 1.0\nfile still.ts\nduration {gap:.6f}\nfile {video.name}\n",
                        encoding="ascii")
    return timeline


def _part_audio(folder: Path, dest: Path, tracks: list[tuple[str, int, int]], index: int, duration: float):
    # Read each time range exactly once. Mic samples start after device startup,
    # while WASAPI writes silence into gaps using the recording clock.
    result = []
    for name, rate, delay_ms in tracks:
        start = index * PART_SECONDS * rate - round(delay_ms * rate / 1000)
        end = start + round(duration * rate)
        with (folder / f"{name}.pcm").open("rb") as audio:
            audio.seek(max(0, start) * 2)
            samples = audio.read(max(0, end - max(0, start)) * 2)
        (dest / f"{name}.pcm").write_bytes(samples[:len(samples) // 2 * 2] or b"\0\0")
        result.append((name, rate, delay_ms if not index else 0))
    return result


async def _send_clip(ws, exe: str, folder: Path, tracks: list[tuple[str, int, int]],
                     duration: float, system_text: bool, part: int = 0):
    meta = {}
    video = None
    if part:
        meta["part"] = part
        video = await _part_video(exe, folder, part - 1)
        if video.stat().st_size > MAX_VIDEO:
            raise CaptureError("Recording limit reached. Try a shorter clip.")
        stage = folder / "part"
        stage.mkdir(exist_ok=True)
        tracks = _part_audio(folder, stage, tracks, part - 1, duration)
        folder = stage
    await _finish(exe, mux_args(folder, tracks, duration, video))
    clip = folder / "clip.mp4"
    if not clip.exists() or not 0 < clip.stat().st_size <= MAX_CLIP:
        raise CaptureError("Could not finish the clip. Try a shorter recording.")
    if not ui.active(ui.RECORDER):
        return
    await ws.send(json.dumps({"type": "clip", "size": clip.stat().st_size, **meta}))
    with clip.open("rb") as file:
        while chunk := file.read(256 * 1024):
            await ws.send(chunk)
    if system_text:
        # Send only the isolated loopback samples. The browser owns T3's transcription grant.
        path = folder / "System.pcm"
        size = min(path.stat().st_size, int(duration * RATE) * 2, LIMIT * RATE * 2)
        await ws.send(json.dumps({"type": "system-pcm", "size": size, **meta}))
        with path.open("rb") as file:
            while size > 0 and (chunk := file.read(min(256 * 1024, size))):
                await ws.send(chunk)
                size -= len(chunk)
    if part:
        clip.unlink()
        if part > 1 and video.name != "still.ts":
            # A static capture may still have the last active file open on Windows.
            for old in folder.parent.glob("v-*.ts"):
                if old.name < f"v-{part - 1:03d}.ts":
                    old.unlink()
            (folder.parent / "still.ts").unlink(missing_ok=True)
        await ws.send(json.dumps({"type": "part", "part": part, "duration": duration}))


async def record(ws, folder: Path, choice: str, mic: bool, system: bool, system_text: bool = False,
                 parts: int = 0):
    plat = _platform()
    if plat == "linux-wayland":
        raise CaptureError(_WAYLAND_ERROR)
    if plat == "unsupported":
        raise CaptureError("Screen recording is not supported on this platform or session.")
    exe = shutil.which("ffmpeg")
    if not exe:
        msg = ("Install FFmpeg with gfxcapture and restart the helper."
               if plat == "windows" else "Install FFmpeg and restart the helper.")
        raise CaptureError(msg)
    choices = await asyncio.to_thread(sources, choice.startswith("window-"))
    source = target(choice, choices)
    limit = parts * PART_SECONDS if parts else LIMIT
    max_mic_bytes = (limit + 1 if parts else limit) * RATE * 2
    output = folder / ("v-%03d.ts" if parts else "screen.ts")
    first = folder / "v-000.ts" if parts else output
    feed = size = None
    try:
        if source.startswith("scwindow="):
            feed, size = await _window_feed(folder, source)
        args = capture_args(source, output, parts, size=size)
        process = await (run_ffmpeg(exe, args, stdin=feed.stdout) if feed else run_ffmpeg(exe, args))
    except BaseException:
        _stop_feed(feed)
        raise
    if feed:
        feed.stdout.close()  # FFmpeg holds its own end. Its exit closes the pipe and ends the feed.
    tracks = []
    sent = 0
    pending = None
    warning = False

    def send(duration, part):
        if mic and not tracks:
            raise CaptureError("No microphone samples arrived. Check T3 voice input.")
        current = tracks + ([("System", RATE, 0)] if system else [])
        return _send_clip(ws, exe, folder, current, duration, system and system_text, part)

    async def warn_audio():
        message = "System audio stopped. Check your output device."
        if not parts:
            raise CaptureError(message)
        await ws.send(json.dumps({"type": "warning", "message": message}))

    try:
        try:
            deadline = time.monotonic() + 8
            while not first.exists() or not first.stat().st_size:
                if process.returncode is not None or time.monotonic() > deadline:
                    raise CaptureError(_startup_error(plat, output.with_suffix(".err")))
                await asyncio.sleep(.04)
            start = time.monotonic()
            with contextlib.ExitStack() as stack:
                loopback = None
                if system:
                    stream = system_track(folder, start, limit) if parts else system_track(folder, start)
                    loopback = stack.enter_context(stream)
                if mic:
                    audio = stack.enter_context((folder / "Microphone.pcm").open("wb", buffering=0))
                ready = {"type": "ready", "seconds": limit}
                if parts:
                    ready.update(continuous=True, partSeconds=PART_SECONDS)
                await ws.send(json.dumps(ready))
                while True:
                    duration = time.monotonic() - start
                    if not ui.active(ui.RECORDER):
                        return
                    if loopback is not None and loopback.poll() is not None:
                        warning = True
                        loopback = None
                    if pending and pending.done():
                        await pending
                        pending = None
                    if warning and not pending:
                        await warn_audio()
                        warning = False
                    if parts and duration >= limit:
                        duration = limit
                        break
                    if process.returncode is not None:
                        raise CaptureError("The capture source closed or recording stopped.")
                    if not parts and (duration > LIMIT + 1 or first.stat().st_size >= MAX_VIDEO):
                        raise CaptureError("Recording limit reached. Try a shorter clip.")
                    if parts and not pending and duration >= (sent + 1) * PART_SECONDS + .5:
                        # Keep accepting mic buffers while FFmpeg muxes the previous part.
                        sent += 1
                        pending = asyncio.create_task(send(PART_SECONDS, sent))
                    try:
                        data = await asyncio.wait_for(ws.recv(), min(1, limit - duration) if parts else 1)
                    except TimeoutError:
                        continue
                    if data == "cancel":
                        return
                    if data == "stop":
                        duration = min(limit, time.monotonic() - start)
                        if loopback is not None and loopback.poll() is not None:
                            warning = True
                        break
                    if (not mic or not isinstance(data, bytes) or not 0 < len(data) <= RATE * 2
                            or len(data) % 2 or audio.tell() + len(data) > max_mic_bytes):
                        raise CaptureError("Invalid microphone stream.")
                    if not tracks:
                        delay = time.monotonic() - start - len(data) / (2 * RATE)
                        tracks.append(("Microphone", RATE, max(0, round(delay * 1000))))
                    audio.write(data)
        finally:
            await terminate(process)
            _stop_feed(feed)
        if pending:
            await pending
        if warning:
            await warn_audio()
        if not parts:
            if system and not (folder / "System.pcm").stat().st_size:
                (folder / "System.pcm").write_bytes(b"\0\0")
            await send(duration, 0)
        else:
            while sent < parts and sent * PART_SECONDS < duration:
                await send(min(PART_SECONDS, duration - sent * PART_SECONDS), sent + 1)
                sent += 1
        await ws.send('{"type":"done"}')
    finally:
        if pending:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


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
        parts = 0
        if msg.get("continuous") is True:
            parts = msg.get("maxParts", MAX_PARTS)
            if type(parts) is not int or not 1 <= parts <= MAX_PARTS:
                raise CaptureError("Invalid recording part limit.")
        if _busy.locked():
            raise CaptureError("A recording is already running.")
        async with _busy:
            with tempfile.TemporaryDirectory(dir=config.data_dir(), prefix="clip-") as tmp:
                await record(ws, Path(tmp), msg["source"], msg.get("mic") is True,
                             msg.get("system") is True, msg.get("systemText") is True, parts)
    except ConnectionClosed:
        return
    except Exception as exc:
        # Never log microphone buffers, tokens, window titles or device diagnostics.
        message = str(exc) if isinstance(exc, CaptureError) else "Screen recorder unavailable."
        with contextlib.suppress(ConnectionClosed):
            await ws.send(json.dumps({"error": message}))
