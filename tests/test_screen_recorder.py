"""Exercise the capture boundary without accessing a screen, microphone or speaker."""
import base64
import contextlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from array import array
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlsplit

from dat3uzzo import config, mac_capture, origins, patcher, screen_preview, screen_recorder as recorder, server, ui


def setUpModule():
    # These tests cover the FFmpeg paths. tests/test_mac_capture.py covers the native macOS helper.
    for name in ("binary", "build_in_background"):
        patcher_ = patch.object(mac_capture, name, return_value=None)
        patcher_.start()
        unittest.addModuleCleanup(patcher_.stop)


class Socket:
    def __init__(self, *messages):
        self.messages = iter(messages)
        self.sent = []

    async def recv(self):
        return next(self.messages)

    async def send(self, data):
        self.sent.append(data)


class Recorder(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(config, "data_dir", return_value=self.root))
        self.enterContext(patch.object(ui, "client_mods", return_value={}))
        self.enterContext(patch.object(recorder, "_platform", return_value="windows"))

    def test_explicit_opt_in_and_local_only(self):
        route = urlsplit("/screen-recorder")
        for value in (None, "true", 1, False):
            ui.state_file().write_text(json.dumps({"mods": {ui.RECORDER: value}}))
            self.assertFalse(ui.active(ui.RECORDER))
            self.assertNotIn(b"__T3_SCREEN_RECORDER__", ui.bundle())
        self.assertEqual(server._route(route, "local").status_code, 503)
        ui.set_mod(ui.RECORDER, True)
        self.assertIn(b"__T3_SCREEN_RECORDER__", ui.bundle())
        self.assertFalse(ui.active(ui.VOICE_CUES))
        self.assertEqual(server._route(route, "allowed").status_code, 403)
        self.assertIsNone(server._route(route, "none"))
        ui.set_master(False)
        self.assertEqual(server._route(route, "local").status_code, 503)

    async def test_source_discovery_needs_authentication(self):
        ui.set_mod(ui.RECORDER, True)
        with patch.object(recorder, "sources", return_value={"window-88-9": "Window"}) as query:
            for first in ("wrong", b"test", None):
                ws = Socket(first, '{"action":"sources"}')
                await recorder.handler(ws, "test")
                self.assertEqual(ws.sent, [])
            query.assert_not_called()
            ws = Socket("test", '{"action":"sources"}')
            await recorder.handler(ws, "test")
            self.assertEqual(json.loads(ws.sent[0])["sources"], query.return_value)

    def test_target_is_an_available_handle_with_the_same_process(self):
        choices = {"display-91": "Left", "display-34": "Main display", "window-10-88": "Main display"}
        self.assertEqual(recorder.target("main", choices), "hmonitor=34")
        self.assertEqual(recorder.target("display-91", choices), "hmonitor=91")
        self.assertEqual(recorder.target("window-10-88", choices), "hwnd=10")
        for source in ("window-10-89", "display-7", "window-10:monitor_idx=1", ""):
            with self.assertRaises(recorder.CaptureError):
                recorder.target(source, choices)

    async def test_cancel_and_invalid_audio_stop_only_the_owned_child(self):
        ui.set_mod(ui.RECORDER, True)

        class FakeCapture:
            returncode = None

            def kill(self):
                self.returncode = 1

            async def wait(self):
                return self.returncode

        async def run(_exe, args):
            Path(args[-1]).write_bytes(b"frame")
            return child

        for last in ("cancel", b"odd"):
            child = FakeCapture()
            ws = Socket("test", '{"action":"record","source":"main","mic":true}', last)
            with (patch.object(recorder, "sources", return_value={"display-1": "Main display"}),
                  patch.object(shutil, "which", return_value="ffmpeg"),
                  patch.object(recorder, "run_ffmpeg", run)):
                await recorder.handler(ws, "test")
            self.assertEqual(json.loads(ws.sent[0])["type"], "ready")
            self.assertEqual(len(ws.sent), 1 if last == "cancel" else 2)
            self.assertEqual(child.returncode, 1)
            self.assertFalse(list(self.root.glob("clip-*")))

    async def test_only_opted_in_loopback_reaches_the_transcriber(self):
        ui.set_mod(ui.RECORDER, True)
        mic_samples, system_samples = b"\x00\x10", b"\x00\x20"

        @contextlib.contextmanager
        def loopback(folder, start):
            (folder / "System.pcm").write_bytes(system_samples)
            yield

        async def run(_exe, args):
            path = Path(args[-1])
            path.write_bytes(b"video")
            if path.suffix == ".mp4" and mic:
                self.assertEqual((path.parent / "Microphone.pcm").read_bytes(), mic_samples)
            return Mock(returncode=None, wait=AsyncMock(return_value=0))

        for mic, system, enabled in ((False, True, True), (True, True, True),
                                     (True, False, True), (True, True, False), (False, True, None)):
            request = dict(action="record", source="main", system=system, mic=mic)
            if enabled is not None:
                request["systemText"] = enabled
            ws = Socket("test", json.dumps(request), *([mic_samples] if mic else []), "stop")
            clock = Mock()
            clock.monotonic.side_effect = range(20)
            with (patch.object(recorder, "time", clock),
                  patch.object(recorder, "sources", return_value={"display-1": "Main display"}),
                  patch.object(shutil, "which", return_value="ffmpeg"),
                  patch.object(recorder, "run_ffmpeg", run),
                  patch.object(recorder, "system_track", loopback)):
                await recorder.handler(ws, "test")
            frames = [json.loads(data) if isinstance(data, str) else data for data in ws.sent]
            self.assertEqual(frames[1:3], [{"type": "clip", "size": 5}, b"video"])
            extra = [{"type": "system-pcm", "size": 2}, system_samples] if system and enabled else []
            self.assertEqual(frames[3:], [*extra, {"type": "done"}])
            self.assertFalse(list(self.root.glob("clip-*")))

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_composer(self):
        subprocess.run(["node", "--test", str(Path(__file__).with_name("recorder.test.cjs"))], check=True)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_mp4_contains_two_independently_decodable_tracks(self):
        def run(*args):
            return subprocess.check_output(["ffmpeg", "-v", "error", "-nostdin", *args], timeout=15)

        run("-f", "lavfi", "-i", "testsrc2=s=160x90:r=12:d=1", "-c:v", "libx264",
            "-f", "mpegts", self.root / "screen.ts")
        tracks = [("Microphone", recorder.RATE, 0), ("System", recorder.RATE, 0)]
        for (name, rate, _), hz in zip(tracks, (200, 600)):
            pcm = array("h", (int(12000 * math.sin(2 * math.pi * hz * i / rate)) for i in range(rate)))
            (self.root / (name + ".pcm")).write_bytes(pcm.tobytes())
        run(*recorder.mux_args(self.root, tracks, 1))
        clip = self.root / "clip.mp4"
        streams = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries", "stream=codec_name:stream_tags=handler_name",
            "-of", "json", clip], timeout=10))["streams"]
        self.assertEqual([s["codec_name"] for s in streams], ["h264", "aac", "aac"])
        self.assertEqual([s["tags"]["handler_name"] for s in streams[1:]], ["Microphone", "System"])
        run("-xerror", "-i", clip, "-map", "0", "-f", "null", "-")
        for index, hz in enumerate((200, 600)):
            audio = array("h", run("-i", clip, "-map", f"0:a:{index}", "-f", "s16le", "-"))
            section = audio[4000:12000]
            crossings = sum(a < 0 <= b for a, b in zip(section, section[1:]))
            self.assertAlmostEqual(crossings * 2, hz, delta=4)


AVFOUNDATION_WITH_LOOPBACK = """\
[AVFoundation indev @ 0x7f8b1c004a80] AVFoundation video devices:
[AVFoundation indev @ 0x7f8b1c004a80] [0] FaceTime HD Camera
[AVFoundation indev @ 0x7f8b1c004a80] [1] Capture screen 0
[AVFoundation indev @ 0x7f8b1c004a80] [2] Capture screen 1
[AVFoundation indev @ 0x7f8b1c004a80] AVFoundation audio devices:
[AVFoundation indev @ 0x7f8b1c004a80] [0] MacBook Pro Microphone
[AVFoundation indev @ 0x7f8b1c004a80] [1] BlackHole 2ch
"""

AVFOUNDATION_NO_LOOPBACK = """\
[AVFoundation input device @ 0x7f9a0010] AVFoundation video devices:
[AVFoundation input device @ 0x7f9a0010] [0] Capture screen 0
[AVFoundation input device @ 0x7f9a0010] AVFoundation audio devices:
[AVFoundation input device @ 0x7f9a0010] [0] Mac mini Microphone
"""

XRANDR_DUAL = """\
Screen 0: minimum 8 x 8, current 4480 x 1440, maximum 32767 x 32767
DP-1 connected primary 2560x1440+1920+0 (normal left inverted right x axis y axis) 597mm x 336mm
   2560x1440    144.00*+
HDMI-1-0 connected 1920x1080+0+360 (normal left inverted right x axis y axis) 527mm x 296mm
   1920x1080     60.00*+
HDMI-2 connected (normal left inverted right x axis y axis)
   1920x1080     60.00
DP-2 disconnected primary (normal left inverted right x axis y axis)
"""

XRANDR_NO_PRIMARY = """\
Screen 0: minimum 320 x 200, current 3840 x 1080, maximum 16384 x 16384
DP-1 connected 1920x1080+0+0 (normal left inverted right x axis y axis) 527mm x 296mm
DP-2 connected 1920x1080+1920+0 (normal left inverted right x axis y axis) 527mm x 296mm
"""

WMCTRL_SAMPLE = """\
0x03c00003  0 12345  myhost Mozilla Firefox
0x0420000a  0 23456  myhost screen_recorder.py - daT3uzzo - Visual Studio Code
0x01e00004 -1 1111   myhost xfce4-panel
0x04a00001  1 34567  myhost T3 Code (Nightly)
0x04b00002  0 45678  myhost
"""

XWININFO_SAMPLE = """\
xwininfo: Window id: 0x6b2 (the root window) (has no name)

  Root window id: 0x6b2 (the root window) (has no name)
  Parent window id: 0x0 (none)
     5 children:
     0x3c00003 "Mozilla Firefox": ("Navigator" "firefox")  1920x1040+0+40  +0+40
        1 child:
        0x3c00004 (has no name): ()  1x1+-1+-1  +-1+39
     0x420000a "Read \\"Notes\\": Draft": ("code" "Code")  1280x800+100+100  +100+100
     0x2200005 (has no name): ("some-helper" "Helper")  1x1+0+0  +0+0
     0x2400009 "Tiny popup": ("app" "App")  10x10+0+0  +0+0
"""

PACTL_INFO_SAMPLE = """\
Server String: /run/user/1000/pulse/native
Library Protocol Version: 35
Default Sink: alsa_output.pci-0000_00_1f.3.analog-stereo
Default Source: alsa_input.pci-0000_00_1f.3.analog-stereo
"""


def _completed(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


class CrossPlatformCapabilities(unittest.TestCase):
    def test_windows_capabilities(self):
        with patch.object(sys, "platform", "win32"):
            self.assertEqual(recorder.capabilities(), {"sources": ["display", "window"], "systemAudio": True})

    def test_macos_capabilities_with_and_without_loopback(self):
        with (patch.object(sys, "platform", "darwin"),
              patch.object(shutil, "which", return_value="/opt/homebrew/bin/ffmpeg"),
              patch.object(subprocess, "run", return_value=_completed(stderr=AVFOUNDATION_WITH_LOOPBACK, returncode=1))):
            self.assertEqual(recorder.capabilities(), {"sources": ["display"], "systemAudio": True})
        with (patch.object(sys, "platform", "darwin"),
              patch.object(shutil, "which", return_value="/opt/homebrew/bin/ffmpeg"),
              patch.object(subprocess, "run", return_value=_completed(stderr=AVFOUNDATION_NO_LOOPBACK, returncode=1))):
            self.assertEqual(recorder.capabilities(), {"sources": ["display"], "systemAudio": False})
        with (patch.object(sys, "platform", "darwin"),
              patch.object(shutil, "which", return_value=None)):
            self.assertIsNone(recorder.capabilities())

    def test_linux_x11_capabilities(self):
        env = {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0", "WAYLAND_DISPLAY": ""}
        which_all = lambda name: f"/usr/bin/{name}" if name in ("ffmpeg", "xrandr", "wmctrl", "pactl") else None
        with (patch.object(sys, "platform", "linux"),
              patch.dict(os.environ, env, clear=False),
              patch.object(shutil, "which", side_effect=which_all),
              patch.object(subprocess, "run", return_value=_completed(stdout="alsa_output.0.analog-stereo\n"))):
            self.assertEqual(recorder.capabilities(), {"sources": ["display", "window"], "systemAudio": True})

        # Fallback to xwininfo + pactl info when wmctrl and get-default-sink are unavailable
        which_fallback = lambda name: f"/usr/bin/{name}" if name in ("ffmpeg", "xrandr", "xwininfo", "pactl") else None
        run_results = [_completed(returncode=1), _completed(stdout=PACTL_INFO_SAMPLE, returncode=0)]
        with (patch.object(sys, "platform", "linux"),
              patch.dict(os.environ, {"XDG_SESSION_TYPE": "", "DISPLAY": ":0", "WAYLAND_DISPLAY": ""}, clear=False),
              patch.object(shutil, "which", side_effect=which_fallback),
              patch.object(subprocess, "run", side_effect=run_results)):
            self.assertEqual(recorder.capabilities(), {"sources": ["display", "window"], "systemAudio": True})

        # A local X11 display requires both tools. Otherwise browsers can still share.
        for installed in ({"ffmpeg"}, {"xrandr"}, {"ffmpeg", "xrandr"}):
            with (patch.object(sys, "platform", "linux"),
                  patch.dict(os.environ, env, clear=False),
                  patch.object(shutil, "which", side_effect=lambda name: name if name in installed else None)):
                expected = {"sources": ["display"], "systemAudio": False} if len(installed) == 2 else None
                self.assertEqual(recorder.capabilities(), expected)

        # pactl returns @DEFAULT_SINK@ / (none)
        with (patch.object(sys, "platform", "linux"),
              patch.dict(os.environ, env, clear=False),
              patch.object(shutil, "which", side_effect=which_all),
              patch.object(subprocess, "run", side_effect=[
                  _completed(stdout="@DEFAULT_SINK@\n"), _completed(stdout="Default Sink: (none)\n")])):
            self.assertEqual(recorder.capabilities(), {"sources": ["display", "window"], "systemAudio": False})

    def test_linux_wayland_and_unsupported_capabilities(self):
        for env in (
            {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"},
            {"XDG_SESSION_TYPE": "", "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"},
            {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "", "DISPLAY": ""},
            {"XDG_SESSION_TYPE": "tty", "WAYLAND_DISPLAY": "", "DISPLAY": ""},
            {"XDG_SESSION_TYPE": "", "WAYLAND_DISPLAY": "", "DISPLAY": ""},
        ):
            with patch.object(sys, "platform", "linux"), patch.dict(os.environ, env, clear=False):
                self.assertIsNone(recorder.capabilities(), env)
        with patch.object(sys, "platform", "freebsd14"):
            self.assertIsNone(recorder.capabilities())

    def test_disabled_and_remote_bundles_do_not_probe_devices(self):
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(config, "data_dir", return_value=Path(tmp)),
              patch.object(ui, "screen_capture") as probe):
            ui.bundle()
            ui.set_mod(ui.RECORDER, True)
            remote = server._route(urlsplit("/dat3uzzo.js"), "allowed")
            self.assertIn(b'"screenCapture": null', remote.body)
            ui.set_master(False)
            ui.bundle()
            probe.assert_not_called()

    def test_injected_config_carries_screen_capture_capabilities(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(config, "data_dir", return_value=Path(tmp)))
        ui.set_mod(ui.RECORDER, True)
        cases = (
            ("win32", {}, {"sources": ["display", "window"], "systemAudio": True}),
            ("linux", {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}, None),
        )
        for plat, env, expected in cases:
            with patch.object(sys, "platform", plat), patch.dict(os.environ, env, clear=False):
                block = patcher.loader_block(47613, "a" * 48)
                prefix = origins.token_prefix(47613, "a" * 48)
                ui._CAPTURE = None
                head = ui.bundle().decode().split("\n", 1)[0]
            ui._CAPTURE = None
            # Patched desktop pages have fixed room, so the flag travels in the served bundle instead.
            self.assertNotIn("screenCapture", block)
            self.assertIn(f'"screenCapture": {json.dumps(expected)}', head)
            self.assertNotIn("screenCapture", prefix)
            if shutil.which("node"):
                script = block.split("<script>", 1)[1].split("</script>", 1)[0]
                for code in (script, prefix):
                    subprocess.run(["node", "-e", f"new Function({json.dumps(code)})"], check=True)


class CrossPlatformSourcesAndArgs(unittest.TestCase):
    def test_parse_avfoundation_devices_and_loopback(self):
        video, audio = recorder.parse_avfoundation_devices(AVFOUNDATION_WITH_LOOPBACK)
        self.assertEqual(video, [(0, "FaceTime HD Camera"), (1, "Capture screen 0"), (2, "Capture screen 1")])
        self.assertEqual(audio, [(0, "MacBook Pro Microphone"), (1, "BlackHole 2ch")])
        self.assertEqual(recorder.find_macos_loopback(audio), (1, "BlackHole 2ch"))
        self.assertEqual(recorder.find_macos_loopback([(0, "Mic"), (2, "Soundflower (2ch)")]), (2, "Soundflower (2ch)"))
        self.assertEqual(recorder.find_macos_loopback([(0, "Loopback Audio")]), (0, "Loopback Audio"))
        self.assertIsNone(recorder.find_macos_loopback([(0, "MacBook Pro Microphone")]))

    def test_macos_sources_target_and_capture_args(self):
        with (patch.object(sys, "platform", "darwin"),
              patch.object(shutil, "which", return_value="/usr/local/bin/ffmpeg"),
              patch.object(subprocess, "run", return_value=_completed(stderr=AVFOUNDATION_WITH_LOOPBACK, returncode=1))):
            found = recorder.sources(True)
            self.assertEqual(found, {"display-1": "Main display", "display-2": "Display 2"})
            self.assertEqual(recorder.target("main", found), "avfoundation=1")
            self.assertEqual(recorder.target("display-2", found), "avfoundation=2")
            for bad in ("display-0", "display-9", "window-1-2", "display-1:0", ""):
                with self.assertRaises(recorder.CaptureError):
                    recorder.target(bad, found)

        # Device index 0 (no camera) is valid on macOS
        with (patch.object(sys, "platform", "darwin"),
              patch.object(shutil, "which", return_value="/usr/local/bin/ffmpeg"),
              patch.object(subprocess, "run", return_value=_completed(stderr=AVFOUNDATION_NO_LOOPBACK, returncode=1))):
            found = recorder.sources(False)
            self.assertEqual(found, {"display-0": "Main display"})
            self.assertEqual(recorder.target("main", found), "avfoundation=0")

        args = recorder.capture_args("avfoundation=1", Path("/tmp/screen.ts"))
        self.assertEqual(args[:8], ["-f", "avfoundation", "-capture_cursor", "1", "-framerate", "12", "-i", "1:none"])
        self.assertIn("-vf", args)
        # The encoder must see 12 fps, not AVFoundation's 1,000,000 (see EncoderRate below).
        self.assertTrue(args[args.index("-vf") + 1].startswith("fps=12,"))
        self.assertIn("libx264", args)
        self.assertEqual(args[-2:], ["mpegts", str(Path("/tmp/screen.ts"))])

        audio_args = recorder.system_audio_args("macos", "1", Path("/tmp/System.pcm"))
        self.assertEqual(audio_args, ["-f", "avfoundation", "-i", ":1", "-ac", "1", "-ar", "16000",
                                      "-f", "s16le", "-t", "302", str(Path("/tmp/System.pcm"))])

    def test_macos_sources_permission_and_missing_ffmpeg_errors(self):
        with patch.object(sys, "platform", "darwin"), patch.object(shutil, "which", return_value=None):
            with self.assertRaisesRegex(recorder.CaptureError, "Install FFmpeg"):
                recorder.sources(False)
        perm_stderr = "[AVFoundation indev @ 0x1] Operation not permitted\n"
        with (patch.object(sys, "platform", "darwin"),
              patch.object(shutil, "which", return_value="/usr/local/bin/ffmpeg"),
              patch.object(subprocess, "run", return_value=_completed(stderr=perm_stderr, returncode=1))):
            with self.assertRaisesRegex(recorder.CaptureError, "Screen Recording permission"):
                recorder.sources(False)

    def test_parse_xrandr_wmctrl_and_xwininfo(self):
        monitors = recorder.parse_xrandr(XRANDR_DUAL)
        self.assertEqual(monitors, [
            {"name": "DP-1", "primary": True, "width": 2560, "height": 1440, "x": 1920, "y": 0},
            {"name": "HDMI-1-0", "primary": False, "width": 1920, "height": 1080, "x": 0, "y": 360},
        ])
        no_primary = recorder.parse_xrandr(XRANDR_NO_PRIMARY)
        self.assertTrue(no_primary[0]["primary"])
        self.assertFalse(no_primary[1]["primary"])

        wm = recorder.parse_wmctrl(WMCTRL_SAMPLE)
        self.assertEqual(wm, [
            {"id": 0x03c00003, "pid": 12345, "title": "Mozilla Firefox"},
            {"id": 0x0420000a, "pid": 23456, "title": "screen_recorder.py - daT3uzzo - Visual Studio Code"},
            {"id": 0x04a00001, "pid": 34567, "title": "T3 Code (Nightly)"},
        ])

        xw = recorder.parse_xwininfo(XWININFO_SAMPLE)
        self.assertEqual(xw, [
            {"id": 0x3c00003, "pid": 0, "app": "firefox", "title": "Mozilla Firefox"},
            {"id": 0x420000a, "pid": 0, "app": "Code", "title": 'Read "Notes": Draft'},
        ])

    def test_linux_x11_sources_target_and_capture_args(self):
        env = {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":1", "WAYLAND_DISPLAY": ""}

        def fake_run(cmd, **_kwargs):
            if cmd[0].endswith("xrandr"):
                return _completed(stdout=XRANDR_DUAL)
            if cmd[0].endswith("wmctrl"):
                return _completed(stdout=WMCTRL_SAMPLE)
            if cmd[0].endswith("xwininfo"):
                return _completed(stdout=XWININFO_SAMPLE)
            raise AssertionError(cmd)

        with (patch.object(sys, "platform", "linux"),
              patch.dict(os.environ, env, clear=False),
              patch.object(shutil, "which", side_effect=lambda n: f"/usr/bin/{n}"),
              patch.object(subprocess, "run", side_effect=fake_run)):
            found = recorder.sources(True)
            self.assertEqual(found, {
                "display-0-2560x1440+1920+0": "Main display · 2560 × 1440",
                "display-1-1920x1080+0+360": "Display 2 (left) · 1920 × 1080",
                f"window-{0x03c00003}-12345": "Mozilla Firefox",
                f"window-{0x0420000a}-23456": "screen_recorder.py - daT3uzzo - Visual Studio Code",
                f"window-{0x04a00001}-34567": "T3 Code (Nightly)",
            })
            self.assertEqual(recorder.target("main", found), "x11display=2560x1440+1920+0")
            self.assertEqual(recorder.target("display-1-1920x1080+0+360", found), "x11display=1920x1080+0+360")
            self.assertEqual(recorder.target(f"window-{0x03c00003}-12345", found), "x11window=0x3c00003")
            for bad in ("display-0-1920x1080+0+0", "window-999-1", ""):
                with self.assertRaises(recorder.CaptureError):
                    recorder.target(bad, found)

            disp_args = recorder.capture_args("x11display=1920x1080+0+360", Path("/tmp/screen.ts"))
            self.assertEqual(disp_args[:10], [
                "-f", "x11grab", "-framerate", "12", "-draw_mouse", "1",
                "-video_size", "1920x1080", "-i", ":1+0,360",
            ])
            win_args = recorder.capture_args("x11window=0x3c00003", Path("/tmp/screen.ts"))
            self.assertEqual(win_args[:10], [
                "-f", "x11grab", "-framerate", "12", "-draw_mouse", "1",
                "-window_id", "0x3c00003", "-i", ":1",
            ])
            self.assertNotIn("-video_size", win_args)

        audio_args = recorder.system_audio_args("linux-x11", "alsa_output.0.monitor", Path("/tmp/System.pcm"))
        self.assertEqual(audio_args, ["-f", "pulse", "-i", "alsa_output.0.monitor", "-ac", "1", "-ar", "16000",
                                      "-f", "s16le", "-t", "302", str(Path("/tmp/System.pcm"))])

    def test_linux_x11_falls_back_to_xwininfo_only_when_wmctrl_unavailable(self):
        env = {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0", "WAYLAND_DISPLAY": ""}

        # wmctrl missing -> uses xwininfo
        def run_xwininfo(cmd, **_kwargs):
            return _completed(stdout=XRANDR_NO_PRIMARY if cmd[0].endswith("xrandr") else XWININFO_SAMPLE)

        with (patch.object(sys, "platform", "linux"),
              patch.dict(os.environ, env, clear=False),
              patch.object(shutil, "which", side_effect=lambda n: None if n == "wmctrl" else f"/usr/bin/{n}"),
              patch.object(subprocess, "run", side_effect=run_xwininfo)):
            found = recorder.sources(True)
            self.assertIn(f"window-{0x3c00003}-0", found)
            self.assertEqual(found[f"window-{0x420000a}-0"], 'Read "Notes": Draft')

        # wmctrl succeeds with 0 windows -> does NOT fall back to xwininfo
        calls = []

        def run_empty_wmctrl(cmd, **_kwargs):
            calls.append(cmd[0])
            return _completed(stdout=XRANDR_NO_PRIMARY if cmd[0].endswith("xrandr") else "")

        with (patch.object(sys, "platform", "linux"),
              patch.dict(os.environ, env, clear=False),
              patch.object(shutil, "which", side_effect=lambda n: f"/usr/bin/{n}"),
              patch.object(subprocess, "run", side_effect=run_empty_wmctrl)):
            found = recorder.sources(True)
            self.assertFalse(any(k.startswith("window-") for k in found))
            self.assertFalse(any("xwininfo" in c for c in calls))

    def test_windows_capture_args_unchanged(self):
        args = recorder.capture_args("hmonitor=34", Path("C:/tmp/screen.ts"))
        self.assertEqual(args[0], "-filter_complex")
        self.assertTrue(args[1].startswith("gfxcapture=hmonitor=34:max_framerate=12:resize_mode=scale_aspect:display_border=1,"))
        self.assertEqual(args[-2:], ["mpegts", str(Path("C:/tmp/screen.ts"))])


def _has_libx264() -> bool:
    exe = shutil.which("ffmpeg")
    if not exe:
        return False
    try:
        proc = subprocess.run([exe, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return "libx264" in proc.stdout


@unittest.skipUnless(_has_libx264(), "needs FFmpeg with libx264")
class EncoderRate(unittest.TestCase):
    """AVFoundation's screen input reports 1,000,000 fps while frames arrive at 12 per second.
    This feeds the production encoder settings such a stream and checks the picture keeps its bits."""

    def p_frame_qp(self, vf: str, encode: list[str]) -> float:
        with tempfile.TemporaryDirectory() as tmp:
            source = subprocess.Popen(
                ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=12",
                 "-t", "20", "-f", "rawvideo", "-pix_fmt", "uyvy422", "-"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                # The rate the stream claims, with the timestamps of real 12 fps capture.
                encoder = subprocess.run(
                    ["ffmpeg", "-nostdin", "-hide_banner", "-v", "info", "-f", "rawvideo", "-pix_fmt", "uyvy422",
                     "-video_size", "1280x720", "-framerate", "1000000", "-i", "-",
                     "-vf", "setpts=N/(12*TB)," + vf, *encode, str(Path(tmp) / "screen.ts")],
                    stdin=source.stdout, capture_output=True, text=True, timeout=120)
            finally:
                source.stdout.close()
                source.wait(timeout=30)
        match = re.search(r"frame P:\s*\d+\s+Avg QP:\s*([\d.]+)", encoder.stderr)
        self.assertIsNotNone(match, encoder.stderr[-2000:])
        return float(match.group(1))

    def test_the_display_encoder_sees_12_fps(self):
        args = recorder.capture_args("avfoundation=1", Path("/tmp/screen.ts"))
        at = args.index("-vf")
        vf, encode = args[at + 1], args[at + 2:-1]
        self.assertLess(self.p_frame_qp(vf, encode), 30)
        # Without the declared rate, x264 starves: QP near its maximum of 51, then flat gray.
        self.assertGreater(self.p_frame_qp(vf.removeprefix("fps=12,"), encode), 40)


class CrossPlatformRuntimeAndPreviews(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(config, "data_dir", return_value=self.root))
        self.enterContext(patch.object(ui, "client_mods", return_value={}))
        ui.set_mod(ui.RECORDER, True)

    async def test_linux_wayland_reports_unsupported_for_sources_record_and_previews(self):
        env = {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}
        with patch.object(sys, "platform", "linux"), patch.dict(os.environ, env, clear=False):
            for payload in ('{"action":"sources"}', '{"action":"record","source":"main"}'):
                ws = Socket("test", payload)
                await recorder.handler(ws, "test")
                self.assertIn("Wayland", json.loads(ws.sent[0])["error"])
            ws = AsyncMock()
            with patch.object(recorder.asyncio, "create_subprocess_exec") as spawn:
                await recorder.previews(ws, ["display-0-1920x1080+0+0"])
            spawn.assert_not_called()

    async def test_macos_screen_recording_permission_error_reported_clearly(self):
        async def fail_capture(_exe, args):
            Path(args[-1]).with_suffix(".err").write_text(
                "[AVFoundation indev @ 0x1] Cannot open screen capture device: Input/output error\n",
                encoding="utf-8",
            )
            return Mock(returncode=1, wait=AsyncMock(return_value=1))

        ws = Socket("test", '{"action":"record","source":"main","mic":false,"system":false}')
        with (patch.object(sys, "platform", "darwin"),
              patch.object(shutil, "which", return_value="/opt/homebrew/bin/ffmpeg"),
              patch.object(recorder, "sources", return_value={"display-1": "Main display"}),
              patch.object(recorder, "run_ffmpeg", fail_capture)):
            await recorder.handler(ws, "test")
        self.assertIn("Screen Recording permission", json.loads(ws.sent[0])["error"])

    def test_system_track_errors_and_ffmpeg_cleanup(self):
        # macOS without loopback device
        with (patch.object(sys, "platform", "darwin"),
              patch.object(shutil, "which", return_value="/opt/homebrew/bin/ffmpeg"),
              patch.object(recorder, "macos_loopback_device", return_value=None)):
            with self.assertRaisesRegex(recorder.CaptureError, "BlackHole"):
                with recorder.system_track(self.root, 0.0):
                    pass

        # Linux X11 without PulseAudio/PipeWire monitor
        env = {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0", "WAYLAND_DISPLAY": ""}
        with (patch.object(sys, "platform", "linux"),
              patch.dict(os.environ, env, clear=False),
              patch.object(shutil, "which", return_value="/usr/bin/ffmpeg"),
              patch.object(recorder, "linux_pulse_monitor", return_value=None)):
            with self.assertRaisesRegex(recorder.CaptureError, "PulseAudio or PipeWire"):
                with recorder.system_track(self.root, 0.0):
                    pass

        # Linux X11 spawns ffmpeg -f pulse and truncates odd-byte PCM on exit
        fake_proc = Mock()
        fake_proc.poll.return_value = None
        fake_proc.wait.return_value = 0

        def fake_popen(cmd, **_kwargs):
            self.assertIn("-f", cmd)
            self.assertIn("pulse", cmd)
            self.assertIn("sink.monitor", cmd)
            Path(cmd[-1]).write_bytes(b"\x01\x02\x03")
            return fake_proc

        with (patch.object(sys, "platform", "linux"),
              patch.dict(os.environ, env, clear=False),
              patch.object(shutil, "which", return_value="/usr/bin/ffmpeg"),
              patch.object(recorder, "linux_pulse_monitor", return_value="sink.monitor"),
              patch.object(subprocess, "Popen", side_effect=fake_popen)):
            with recorder.system_track(self.root, 0.0):
                pass
        fake_proc.terminate.assert_called_once()
        self.assertEqual((self.root / "System.pcm").read_bytes(), b"\x01\x02")

    def test_preview_args_and_jpeg_output_per_platform(self):
        with patch.object(sys, "platform", "darwin"):
            self.assertIn("1:none", screen_preview.preview_args("display-1"))
            self.assertIsNone(screen_preview.preview_args("window-1-2"))

        env = {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":2", "WAYLAND_DISPLAY": ""}
        with patch.object(sys, "platform", "linux"), patch.dict(os.environ, env, clear=False):
            d_args = screen_preview.preview_args("display-0-1920x1080+0+0")
            self.assertIn(":2+0,0", d_args)
            self.assertIn("1920x1080", d_args)
            w_args = screen_preview.preview_args(f"window-{0x3c00003}-123")
            self.assertIn("0x3c00003", w_args)
            self.assertIn(":2", w_args)

            jpeg = b"\xff\xd8\xff\xe0fakejpeg"
            with (patch.object(shutil, "which", return_value="/usr/bin/ffmpeg"),
                  patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=jpeg))):
                self.assertEqual(screen_preview.preview("display-0-1920x1080+0+0"),
                                 base64.b64encode(jpeg).decode("ascii"))
            # Non-JPEG or failure returns None
            with (patch.object(shutil, "which", return_value="/usr/bin/ffmpeg"),
                  patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=b"bad"))):
                self.assertIsNone(screen_preview.preview("display-0-1920x1080+0+0"))

        wayland = {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}
        with patch.object(sys, "platform", "linux"), patch.dict(os.environ, wayland, clear=False):
            self.assertIsNone(screen_preview.preview_args("display-0-1920x1080+0+0"))
            self.assertIsNone(screen_preview.preview("display-0-1920x1080+0+0"))
