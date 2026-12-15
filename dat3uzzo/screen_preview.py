"""Small, in-memory stills for the local recorder picker."""

from __future__ import annotations

import base64
import ctypes as c
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

_PREVIEW_VF = r"scale=w=min(640\,iw):h=min(360\,ih):force_original_aspect_ratio=decrease"
_MAX_JPEG = 350_000
_X11_DISPLAY_KEY_RE = re.compile(r"^display-\d+-(\d+)x(\d+)\+(\d+)\+(\d+)$")
_X11_WINDOW_KEY_RE = re.compile(r"^window-(\d+)-(\d+)$")

if sys.platform == "win32":
    from ctypes import wintypes as w

    from PIL import Image

    user = c.WinDLL("user32")
    gdi = c.WinDLL("gdi32")
    kernel = c.WinDLL("kernel32")
    for func in (gdi.CreateCompatibleDC, gdi.CreateDIBSection, gdi.SelectObject, kernel.OpenProcess,
                 user.GetDC, user.GetClassLongPtrW):
        func.restype = w.HANDLE
else:
    w = Image = user = gdi = kernel = None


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


def bitmap(width, height, paint, *, icon=False):
    """Use a top-down DIB so the copy has the same orientation as the source."""
    if sys.platform != "win32" or Image is None:
        return None
    if width <= 0 or height <= 0 or width * height > 24_000_000:
        return None
    dc = w.HDC(gdi.CreateCompatibleDC(None))
    if not dc:
        return None
    header = struct.pack("<IiiHH24x", 40, width, -height, 1, 32)
    pixels = c.c_void_p()
    dib = w.HBITMAP(gdi.CreateDIBSection(dc, header, 0, c.byref(pixels), None, 0))
    try:
        if not dib or not gdi.SelectObject(dc, dib) or not paint(dc):
            return None
        gdi.GdiFlush()
        raw = c.string_at(pixels, width * height * 4)
    finally:
        gdi.DeleteDC(dc)
        if dib:
            gdi.DeleteObject(dib)

    data = io.BytesIO()
    if icon:
        image = Image.frombytes("RGBA", (width, height), raw, "raw", "BGRA")
        if not image.getbbox():
            return None
        image.save(data, "PNG")
    else:
        image = Image.frombytes("RGB", (width, height), raw, "raw", "BGRX")
        image.thumbnail((640, 360), Image.Resampling.BILINEAR)
        if not image.getbbox():
            return None
        image.save(data, "JPEG", quality=78)
    return base64.b64encode(data.getvalue()).decode("ascii")


def app_info(key):
    plat = _platform()
    if plat == "windows":
        _, handle, pid = key.split("-")
        hwnd = w.HWND(int(handle))
        app = ""
        process = w.HANDLE(kernel.OpenProcess(0x1000, False, int(pid)))  # limited query
        if process:
            try:
                path, size = c.create_unicode_buffer(1024), w.DWORD(1024)
                if kernel.QueryFullProcessImageNameW(process, 0, path, c.byref(size)):
                    app = Path(path.value).stem
            finally:
                kernel.CloseHandle(process)
        # Borrow the class icon, or ask the owner with a short timeout for per-window icons.
        handle = user.GetClassLongPtrW(hwnd, -14) or user.GetClassLongPtrW(hwnd, -34)
        if not handle:
            reply = c.c_size_t()
            user.SendMessageTimeoutW(hwnd, 0x7F, 1, 0, 2, 15, c.byref(reply))
            handle = reply.value
        icon = None
        if handle:
            icon = bitmap(32, 32, lambda dc: user.DrawIconEx(dc, 0, 0, w.HICON(handle), 32, 32, 0, None, 3),
                          icon=True)
        return {"app": app, "icon": icon}
    if plat == "linux-x11":
        match = _X11_WINDOW_KEY_RE.fullmatch(key)
        app = ""
        if match:
            pid = int(match.group(2))
            if pid > 0:
                try:
                    app = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    app = ""
        return {"app": app, "icon": None}
    return {"app": "", "icon": None}


def preview_args(key: str) -> list[str] | None:
    """FFmpeg arguments for a single scaled JPEG frame on macOS or Linux X11."""
    plat = _platform()
    if plat == "macos":
        kind, _, rest = key.partition("-")
        if kind != "display" or not rest.isdecimal():
            return None
        return [
            "-nostdin", "-v", "error", "-f", "avfoundation", "-capture_cursor", "1",
            "-framerate", "12", "-i", f"{int(rest)}:none", "-frames:v", "1",
            "-vf", _PREVIEW_VF, "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "6", "-",
        ]
    if plat == "linux-x11":
        display = os.environ.get("DISPLAY", "").strip() or ":0"
        match = _X11_DISPLAY_KEY_RE.fullmatch(key)
        if match:
            w_val, h_val, x_val, y_val = (int(v) for v in match.groups())
            if w_val <= 0 or h_val <= 0:
                return None
            return [
                "-nostdin", "-v", "error", "-f", "x11grab", "-draw_mouse", "1",
                "-video_size", f"{w_val}x{h_val}", "-i", f"{display}+{x_val},{y_val}", "-frames:v", "1",
                "-vf", _PREVIEW_VF, "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "6", "-",
            ]
        match = _X11_WINDOW_KEY_RE.fullmatch(key)
        if match:
            wid = int(match.group(1))
            if wid <= 0:
                return None
            return [
                "-nostdin", "-v", "error", "-f", "x11grab", "-draw_mouse", "1",
                "-window_id", hex(wid), "-i", display, "-frames:v", "1",
                "-vf", _PREVIEW_VF, "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "6", "-",
            ]
    return None


def _ffmpeg_preview(key: str) -> str | None:
    exe = shutil.which("ffmpeg")
    args = preview_args(key)
    if not exe or not args:
        return None
    try:
        proc = subprocess.run(
            [exe, *args],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    data = proc.stdout
    if proc.returncode != 0 or not data or len(data) > _MAX_JPEG or not data.startswith(b"\xff\xd8"):
        return None
    return base64.b64encode(data).decode("ascii")


def preview(key):
    plat = _platform()
    if plat == "macos" and key.startswith("window-"):
        match = _X11_WINDOW_KEY_RE.fullmatch(key)  # the same window-<id>-<pid> shape
        if not match or not int(match.group(1)):
            return None
        from . import mac_capture
        return mac_capture.shot(int(match.group(1)))
    if plat != "windows":
        return _ffmpeg_preview(key)
    kind, handle, *owner = key.split("-")
    handle = w.HANDLE(int(handle))
    if kind == "window":
        pid, rect = w.DWORD(), w.RECT()
        if (not user.GetWindowThreadProcessId(handle, c.byref(pid)) or owner != [str(pid.value)]
                or user.IsHungAppWindow(handle) or not user.GetWindowRect(handle, c.byref(rect))):
            return None
        # Print the window itself even when occluded. Never substitute a desktop crop.
        return bitmap(rect.right - rect.left, rect.bottom - rect.top,
                      lambda dc: user.PrintWindow(handle, dc, 2))  # PW_RENDERFULLCONTENT
    if kind == "display":
        info = c.create_string_buffer(40)
        struct.pack_into("<I", info, 0, 40)
        if not user.GetMonitorInfoW(handle, info):
            return None
        x, y, right, bottom = struct.unpack_from("<iiii", info, 4)
        screen = w.HDC(user.GetDC(None))
        if screen:
            try:
                return bitmap(right - x, bottom - y,
                              lambda dc: gdi.BitBlt(dc, 0, 0, right - x, bottom - y, screen, x, y, 0x00CC0020))
            finally:
                user.ReleaseDC(None, screen)
    return None


if __name__ == "__main__":
    # PrintWindow may wait on another application. The helper bounds this process's lifetime.
    if sys.platform == "win32":
        user.SetProcessDPIAware()
    for source in sys.argv[1:]:
        try:
            frame = preview(source)
        except (OSError, ValueError):
            frame = None
        print(json.dumps({"id": source, "image": frame}), flush=True)
