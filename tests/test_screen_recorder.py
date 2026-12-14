"""Exercise the capture boundary without accessing a screen, microphone or speaker."""
import json
import math
import shutil
import subprocess
import tempfile
import unittest
from array import array
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from dat3uzzo import config, screen_recorder as recorder, server, ui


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
