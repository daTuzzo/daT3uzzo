"""The native macOS capture helper and how the recorder uses it. Fake helpers stand in for
ScreenCaptureKit, so no test reads the screen or the speakers."""
import base64
import faulthandler
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from dat3uzzo import config, mac_capture, screen_preview, screen_recorder as recorder, ui


class Socket:
    def __init__(self, *incoming):
        self.incoming = list(incoming)
        self.sent = []
        self.close_code = None

    async def recv(self):
        return self.incoming.pop(0)

    async def send(self, data):
        self.sent.append(data)


def setUpModule():
    # A hang here would only show as a cancelled CI job. Print every thread's stack instead.
    faulthandler.dump_traceback_later(300, exit=True)
    unittest.addModuleCleanup(faulthandler.cancel_dump_traceback_later)


def fake_helper(folder: Path, body: str) -> Path:
    """A stand-in for the compiled helper: a Python script that gets the same arguments."""
    path = folder / "capture-fake"
    path.write_text(f"#!{sys.executable}\nimport sys, time\nargs = sys.argv[1:]\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


class Support(unittest.TestCase):
    def test_needs_macos_13(self):
        for system, version, expected in (("darwin", "13.0", True), ("darwin", "27.3", True),
                                          ("darwin", "12.6.1", False), ("darwin", "", False),
                                          ("linux", "14.0", False), ("win32", "14.0", False)):
            with (patch.object(sys, "platform", system),
                  patch.object(mac_capture.platform, "mac_ver", return_value=(version, ("", "", ""), ""))):
                self.assertEqual(mac_capture.supported(), expected, (system, version))

    def test_no_compiler_without_the_command_line_tools(self):
        # The /usr/bin shims would open the install dialog, so swiftc is never looked up then.
        with (patch.object(subprocess, "run", return_value=Mock(returncode=2, stdout="")),
              patch.object(shutil, "which") as which):
            self.assertIsNone(mac_capture.compiler())
        which.assert_not_called()
        with (patch.object(subprocess, "run", side_effect=OSError("no xcode-select"))):
            self.assertIsNone(mac_capture.compiler())


@unittest.skipIf(os.name == "nt", "fake helpers are POSIX scripts")
class Building(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(mac_capture, "supported", return_value=True))

    def compiler(self, body):
        return [str(fake_helper(self.folder, body))]

    def test_builds_once_and_removes_older_versions(self):
        old = self.folder / "bin" / "capture-000000000000"
        old.parent.mkdir()
        old.write_text("old")
        swiftc = self.compiler("open(args[args.index('-o') + 1], 'w').write('built')\n"
                               "import os; os.chmod(args[args.index('-o') + 1], 0o755)")
        with patch.object(mac_capture, "compiler", return_value=swiftc) as find:
            built = mac_capture.build(self.folder / "bin")
            self.assertEqual(built, mac_capture.binary_path(self.folder / "bin"))
            self.assertEqual(built.read_text(), "built")
            self.assertFalse(old.exists())
            self.assertEqual(mac_capture.build(self.folder / "bin"), built)
        find.assert_called_once()
        self.assertEqual([p.name for p in built.parent.iterdir()], [built.name])

    def test_a_failed_build_leaves_nothing(self):
        swiftc = self.compiler("open(args[args.index('-o') + 1], 'w').write('half'); sys.exit(1)")
        with patch.object(mac_capture, "compiler", return_value=swiftc):
            self.assertIsNone(mac_capture.build(self.folder / "bin"))
        self.assertEqual(list((self.folder / "bin").iterdir()), [])
        with patch.object(mac_capture, "compiler", return_value=None):
            self.assertIsNone(mac_capture.build(self.folder / "bin"))

    def test_a_slow_compiler_is_stopped_with_its_workers(self):
        # The fake compiler starts a worker that holds the error pipe, then hangs.
        swiftc = self.compiler("import subprocess\n"
                               "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                               "time.sleep(60)")
        started = time.monotonic()
        with patch.object(mac_capture, "compiler", return_value=swiftc):
            self.assertIsNone(mac_capture.build(self.folder / "bin", timeout=1))
        self.assertLess(time.monotonic() - started, 10)
        self.assertIn("longer than 1 s", mac_capture.last_error)

    def test_source_changes_need_a_new_build(self):
        path = mac_capture.binary_path(self.folder)
        path.write_text("built")
        path.chmod(0o755)
        self.assertEqual(mac_capture.binary(self.folder), path)
        with patch.object(mac_capture, "SOURCE", self.folder / "changed.swift"):
            (self.folder / "changed.swift").write_text("// changed")
            self.assertIsNone(mac_capture.binary(self.folder))


@unittest.skipIf(os.name == "nt", "fake helpers are POSIX scripts")
class Helper(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_windows_keeps_only_well_formed_entries(self):
        items = [{"id": 5, "pid": 77, "app": "Finder", "title": "Applications", "icon": "UE5H"},
                 {"id": 6, "pid": 78, "app": "Notes", "title": ""},
                 {"id": 0, "pid": 1, "app": "bad"}, {"id": "7", "pid": 1}, {"id": 8, "pid": -1}, "junk"]
        exe = fake_helper(self.folder, f"assert args[0] == 'windows'\nprint({json.dumps(json.dumps(items))})")
        self.assertEqual(mac_capture.windows(exe=exe), [
            {"id": 5, "pid": 77, "app": "Finder", "title": "Applications", "icon": "UE5H"},
            {"id": 6, "pid": 78, "app": "Notes", "title": "", "icon": None}])
        failing = fake_helper(self.folder, "print('screen recording permission denied', file=sys.stderr); sys.exit(1)")
        self.assertEqual(mac_capture.windows(exe=failing), [])
        with patch.object(mac_capture, "binary", return_value=None):
            self.assertEqual(mac_capture.windows(), [])

    def test_shot_returns_only_a_jpeg(self):
        jpeg = fake_helper(self.folder, "assert args == ['shot', '42']\nsys.stdout.buffer.write(b'\\xff\\xd8jpeg')")
        self.assertEqual(mac_capture.shot(42, exe=jpeg), base64.b64encode(b"\xff\xd8jpeg").decode())
        other = fake_helper(self.folder, "sys.stdout.buffer.write(b'PNG')")
        self.assertIsNone(mac_capture.shot(42, exe=other))

    def test_read_size_stops_at_the_line(self):
        import io
        stream = io.BytesIO(b"952 716\n\x01\x02")
        self.assertEqual(mac_capture.read_size(stream), (952, 716))
        self.assertEqual(stream.read(), b"\x01\x02")
        for bad in (b"", b"952\n", b"951 716\n", b"0 0\n", b"9000 2\n", b"a b\n", b"1" * 40):
            self.assertIsNone(mac_capture.read_size(io.BytesIO(bad)), bad)


@unittest.skipIf(os.name == "nt", "fake helpers are POSIX scripts")
class Recorder(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(config, "data_dir", return_value=self.root))
        self.enterContext(patch.object(ui, "client_mods", return_value={}))
        self.enterContext(patch.object(recorder, "_platform", return_value="macos"))
        self.enterContext(patch.object(shutil, "which", return_value="/opt/homebrew/bin/ffmpeg"))
        ui.set_mod(ui.RECORDER, True)

    def native(self, body):
        exe = fake_helper(self.root, body)
        self.enterContext(patch.object(mac_capture, "binary", return_value=exe))
        return exe

    def test_capabilities_with_and_without_the_helper(self):
        self.native("")
        self.assertEqual(recorder.capabilities(), {"sources": ["display", "window"], "systemAudio": True})
        with (patch.object(mac_capture, "binary", return_value=None),
              patch.object(mac_capture, "build_in_background") as build,
              patch.object(recorder, "macos_loopback_device", return_value=None)):
            self.assertEqual(recorder.capabilities(), {"sources": ["display"], "systemAudio": False})
        build.assert_called_once()

    def test_window_sources_targets_and_details(self):
        items = [{"id": 5, "pid": 77, "app": "Finder", "title": "Applications", "icon": "UE5H"},
                 {"id": 6, "pid": 78, "app": "Notes", "title": ""}]
        self.native(f"print({json.dumps(json.dumps(items))})")
        avfoundation = Mock(return_value=("AVFoundation video devices:\n[1] Capture screen 0\n", 1))
        with patch.object(recorder, "_list_avfoundation_raw", avfoundation):
            self.assertEqual(recorder.sources(False), {"display-1": "Main display"})
            found = recorder.sources(True)
        self.assertEqual(found, {"display-1": "Main display", "window-5-77": "Applications", "window-6-78": "Notes"})
        self.assertEqual(recorder.target("window-5-77", found), "scwindow=5")
        self.assertEqual(recorder.target("main", found), "avfoundation=1")
        for gone in ("window-5-78", "window-9-77", "window-0-77"):
            with self.assertRaises(recorder.CaptureError):
                recorder.target(gone, {**found, "window-0-77": "zero"} if gone == "window-0-77" else found)
        self.assertEqual(recorder.app_details(found), {"window-5-77": {"app": "Finder", "icon": "UE5H"},
                                                       "window-6-78": {"app": "Notes", "icon": None}})

    def test_window_frames_reach_ffmpeg_as_raw_video(self):
        args = recorder.capture_args("scwindow=5", Path("/tmp/screen.ts"), size=(952, 716))
        self.assertEqual(args[:10], ["-f", "rawvideo", "-pix_fmt", "bgra", "-video_size", "952x716",
                                     "-framerate", "12", "-i", "pipe:0"])
        self.assertEqual(args[-1], "/tmp/screen.ts")
        for source, size in (("scwindow=5", None), ("scwindow=x", (2, 2))):
            with self.assertRaises(recorder.CaptureError):
                recorder.capture_args(source, Path("/tmp/screen.ts"), size=size)

    async def test_recording_a_window_pipes_the_helper_into_ffmpeg(self):
        self.native("assert args == ['video', '5']\n"
                    "sys.stdout.buffer.write(b'4 2\\n' + b'\\x01' * 32); sys.stdout.flush(); time.sleep(30)")
        seen = {}

        async def run(_exe, args, stdin=None):
            path = Path(args[-1])
            if path.name == "screen.ts":
                seen["args"], seen["frame"] = args, os.read(stdin.fileno(), 32)
            path.write_bytes(b"video")
            return Mock(returncode=None, wait=AsyncMock(return_value=0), kill=Mock())

        started = time.monotonic()
        spawn = subprocess.Popen
        children = []

        def track(*a, **kw):
            children.append(spawn(*a, **kw))
            return children[-1]

        ws = Socket("test", '{"action":"record","source":"window-5-77","mic":false}', "stop")
        with (patch.object(recorder, "sources", return_value={"window-5-77": "Applications"}),
              patch.object(recorder, "run_ffmpeg", run),
              patch.object(recorder.subprocess, "Popen", track)):
            await recorder.handler(ws, "test")
        self.assertEqual(json.loads(ws.sent[0])["type"], "ready", ws.sent)
        self.assertEqual(seen["args"][4:6], ["-video_size", "4x2"])
        self.assertEqual(seen["frame"], b"\x01" * 32)
        self.assertEqual(json.loads(ws.sent[-1]), {"type": "done"})
        self.assertIsNotNone(children[0].poll(), "the helper outlived the recording")
        self.assertLess(time.monotonic() - started, 10)
        self.assertFalse(list(self.root.glob("clip-*")))

    async def test_a_window_without_permission_says_so(self):
        self.native("print('screen recording permission denied', file=sys.stderr); sys.exit(1)")
        ws = Socket("test", '{"action":"record","source":"window-5-77","mic":false}')
        run = AsyncMock()
        with (patch.object(recorder, "sources", return_value={"window-5-77": "Applications"}),
              patch.object(recorder, "run_ffmpeg", run)):
            await recorder.handler(ws, "test")
        self.assertIn("Screen Recording permission", json.loads(ws.sent[0])["error"])
        run.assert_not_called()
        self.native("sys.exit(1)")
        ws = Socket("test", '{"action":"record","source":"window-5-77","mic":false}')
        with (patch.object(recorder, "sources", return_value={"window-5-77": "Applications"}),
              patch.object(recorder, "run_ffmpeg", run)):
            await recorder.handler(ws, "test")
        self.assertIn("window closed", json.loads(ws.sent[0])["error"])

    def test_system_audio_needs_no_loopback_device(self):
        self.native("assert args == ['audio']\n"
                    "sys.stdout.buffer.write(b'\\x01\\x02' * 800 + b'\\x03'); sys.stdout.flush()\n"
                    # The pause lets the recorder read half a sample first.
                    "time.sleep(.2)\n"
                    "sys.stdout.buffer.write(b'\\x04'); sys.stdout.flush()\n"
                    "open(__file__ + '.sent', 'w').close(); time.sleep(30)")
        sent = self.root / "capture-fake.sent"
        with patch.object(recorder, "macos_loopback_device") as loopback:
            # A start in the future keeps the bytes in place. The time alignment pads only real gaps.
            with recorder.system_track(self.root, time.monotonic() + 60):
                deadline = time.monotonic() + 5
                while not sent.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
        self.assertTrue(sent.exists(), "the fake helper did not send its audio")
        loopback.assert_not_called()
        self.assertEqual((self.root / "System.pcm").read_bytes(), b"\x01\x02" * 800 + b"\x03\x04")

    def test_window_previews_use_the_helper(self):
        with (patch.object(screen_preview, "_platform", return_value="macos"),
              patch.object(mac_capture, "shot", return_value="JPEG") as shot):
            self.assertEqual(screen_preview.preview("window-5-77"), "JPEG")
            self.assertIsNone(screen_preview.preview("window-0-77"))
        shot.assert_called_once_with(5)


class AudioTiming(unittest.TestCase):
    def test_continuous_takes_keep_system_audio_in_time_past_five_minutes(self):
        rate = recorder.RATE
        with tempfile.TemporaryFile() as file:
            recorder._write_at_time(file, b"\x01\x02" * 10, time.monotonic() - 400, seconds=900)
            self.assertGreater(file.tell() // 2, (recorder.LIMIT + 1) * rate)
            self.assertLessEqual(file.tell() // 2, 401 * rate)


@unittest.skipUnless(sys.platform == "darwin" and mac_capture.supported() and mac_capture.compiler(),
                     "needs macOS 13 and the Xcode command line tools")
class RealBuild(unittest.TestCase):
    def test_the_swift_source_compiles_and_runs(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        started = time.monotonic()
        exe = mac_capture.build(folder, timeout=240)
        self.assertIsNotNone(exe, mac_capture.last_error)
        print(f"\n  swiftc built the capture program in {time.monotonic() - started:.0f} s", file=sys.stderr)
        proc = subprocess.run([str(exe), "nonsense"], capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("usage: capture", proc.stderr)

    @unittest.skipIf(platform.machine() == "arm64", "the build above is for Apple silicon already")
    def test_the_swift_source_also_compiles_for_apple_silicon(self):
        # CI builds on an Intel Mac (#39). This also checks the oldest macOS that the recorder supports.
        target = "arm64-apple-macosx" + ".".join(map(str, mac_capture.MIN_MACOS))
        proc = subprocess.run([*mac_capture.compiler(), "-typecheck", "-swift-version", "5", "-target", target,
                               str(mac_capture.SOURCE)], capture_output=True, text=True, timeout=240)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
