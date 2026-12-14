"""Small, in-memory stills for the local Windows recorder picker."""

from __future__ import annotations

import base64
import ctypes as c
import io
import json
import struct
import sys
from ctypes import wintypes as w
from pathlib import Path

from PIL import Image

user = c.WinDLL("user32")
gdi = c.WinDLL("gdi32")
kernel = c.WinDLL("kernel32")
for func in (gdi.CreateCompatibleDC, gdi.CreateDIBSection, gdi.SelectObject, kernel.OpenProcess,
             user.GetDC, user.GetClassLongPtrW):
    func.restype = w.HANDLE


def bitmap(width, height, paint, *, icon=False):
    """Use a top-down DIB so the copy has the same orientation as the source."""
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


def preview(key):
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
    user.SetProcessDPIAware()
    for source in sys.argv[1:]:
        try:
            frame = preview(source)
        except (OSError, ValueError):
            frame = None
        print(json.dumps({"id": source, "image": frame}), flush=True)
