"""Use generated images and samples only. No desktop or audio devices are opened."""
import asyncio
import contextlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from dat3uzzo import config, screen_recorder as recorder, ui
from tests.test_screen_recorder import Socket, _has_libx264


class ContinuousRecording(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=Path.home())))
        self.enterContext(patch.object(config, "data_dir", return_value=self.root))
        self.enterContext(patch.object(ui, "active", return_value=True))
        self.enterContext(patch.object(recorder, "_platform", return_value="windows"))
        self.enterContext(patch.object(recorder, "sources", return_value={"display-1": "Main display"}))

    def test_one_encoder_covers_all_platforms_and_both_audio_backends(self):
        for source in ("hmonitor=17", "hwnd=55", "avfoundation=1", "x11display=1600x900+0+0",
                       "x11window=0xff", "scwindow=5"):
            args = recorder.capture_args(source, self.root / "v-%03d.ts", 3, size=(952, 716))
            self.assertEqual(args[args.index("-t") + 1], "812")
            self.assertEqual(args[args.index("-segment_time") + 1], "270")
            self.assertIn("flush_packets=1", args)
            self.assertNotIn("-fs", args)
        for platform in ("linux-x11", "macos"):
            args = recorder.system_audio_args(platform, "1", self.root / "System.pcm", 810)
            self.assertEqual(args[args.index("-t") + 1], "812")

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs FFmpeg")
    def test_ffmpeg_overwrites_its_own_empty_loopback_file(self):
        def tone(_plat, _device, path, _seconds):
            return ["-f", "lavfi", "-i", "sine=frequency=523:sample_rate=16000:duration=1",
                    "-f", "s16le", str(path)]

        with (patch.object(recorder, "system_audio_args", tone),
              recorder._ffmpeg_system_track(self.root, "macos", "1", shutil.which("ffmpeg")) as child):
            self.assertEqual(child.wait(timeout=10), 0)
        pcm = (self.root / "System.pcm").read_bytes()
        self.assertEqual(len(pcm), recorder.RATE * 2)
        self.assertTrue(any(pcm))

    def test_audio_slices_are_sample_exact_with_delayed_microphone(self):
        dest = self.root / "part"
        dest.mkdir()
        mic, system = bytes(range(200)), bytes(reversed(range(200)))
        (self.root / "Microphone.pcm").write_bytes(mic)
        (self.root / "System.pcm").write_bytes(system)
        tracks = [("Microphone", 20, 250), ("System", 20, 0)]
        with patch.object(recorder, "PART_SECONDS", 2):
            for index, (duration, start, end) in enumerate(((2, 0, 80), (2, 80, 160), (1, 160, 200))):
                mapped = recorder._part_audio(self.root, dest, tracks, index, duration)
                self.assertEqual(mapped[0][2], 0 if index else 250)
                self.assertEqual((dest / "Microphone.pcm").read_bytes(), mic[max(0, start - 10):end - 10])
                self.assertEqual((dest / "System.pcm").read_bytes(), system[start:end])

    async def test_invalid_budget_cannot_open_a_device(self):
        with patch.object(recorder, "record") as start:
            for value in (0, 101, True, 2.5, "1"):
                ws = Socket("test", json.dumps(dict(action="record", source="main",
                                                   continuous=True, maxParts=value)))
                await recorder.handler(ws, "test")
                self.assertIn("part limit", json.loads(ws.sent[0])["error"])
            start.assert_not_called()

    async def test_limit_finishes_once_and_cancel_discards(self):
        clock = Mock()
        clock.monotonic.return_value = 0

        @contextlib.contextmanager
        def failed_loopback(folder, start, seconds):
            (folder / "System.pcm").touch()
            yield Mock(poll=Mock(return_value=1))

        async def capture(_exe, args):
            (Path(args[-1]).parent / "v-000.ts").write_bytes(b"frame")
            return child

        async def send(ws, _exe, _folder, tracks, duration, system_text, part):
            self.assertFalse(system_text)
            await ws.send(json.dumps(dict(type="part", part=part, duration=duration)))

        async def receive():
            clock.monotonic.return_value = 540
            return last

        for last in ("cancel", b"\x00\x01"):
            clock.monotonic.return_value = 0
            ws = Socket()
            ws.recv = receive
            child = Mock(returncode=None, wait=AsyncMock(return_value=0))
            with (patch.object(recorder, "time", clock), patch.object(shutil, "which", return_value="ffmpeg"),
                  patch.object(recorder, "run_ffmpeg", capture), patch.object(recorder, "_send_clip", send),
                  patch.object(recorder, "system_track", failed_loopback)):
                await recorder.record(ws, self.root, "main", True, True, False, 2)
            child.kill.assert_called_once()
            messages = [json.loads(packet) for packet in ws.sent]
            self.assertEqual(messages[0], dict(type="ready", continuous=True, seconds=540, partSeconds=270))
            self.assertEqual(messages[1]["type"], "warning")
            self.assertIn("System audio stopped", messages[1]["message"])
            self.assertEqual(messages[2:], [] if last == "cancel" else [
                dict(type="part", part=1, duration=270), dict(type="part", part=2, duration=270),
                dict(type="done")])

    @unittest.skipUnless(_has_libx264() and shutil.which("ffprobe"), "needs FFmpeg and ffprobe")
    async def test_motion_resumes_after_two_static_intervals_and_audio_keeps_flowing(self):
        clock = Mock()
        clock.monotonic.return_value = 0
        first_part = asyncio.Event()
        ws = Socket()
        tone = b"\x10\x23" * recorder.RATE

        async def receive():
            if not clock.monotonic():
                clock.monotonic.return_value = 1
                return b"\x11\x33" * recorder.RATE
            if clock.monotonic() == 1:
                clock.monotonic.return_value = 2.75
                return b"\x11\x33" * recorder.RATE
            # The first clip must reach the client before it requests stop.
            await first_part.wait()
            clock.monotonic.return_value = 7.5
            return "stop"

        async def send(packet):
            ws.sent.append(packet)
            if isinstance(packet, str) and json.loads(packet)["type"] == "part":
                first_part.set()

        @contextlib.contextmanager
        def loopback(folder, start, seconds):
            (folder / "System.pcm").write_bytes(tone * 8)
            yield

        async def run(exe, args):
            if "-segment_time" not in args:
                return await real_run(exe, args)
            child = await real_run(exe, [
                "-f", "lavfi", "-i", "testsrc2=s=160x90:r=12:d=7.5",
                "-vf", "select='not(between(t,.7,6.65))'", *recorder._encode_args(Path(args[-1]), 5)])
            self.assertEqual(await child.wait(), 0)
            return Mock(returncode=None, wait=AsyncMock(return_value=0))

        ws.recv, ws.send = receive, send
        real_run = recorder.run_ffmpeg
        with (patch.object(recorder, "time", clock), patch.object(recorder, "PART_SECONDS", 2),
              patch.object(recorder, "run_ffmpeg", run), patch.object(recorder, "system_track", loopback)):
            await asyncio.wait_for(recorder.record(ws, self.root, "main", True, True, True, 5), 20)
        messages = iter(ws.sent)
        self.assertEqual(json.loads(next(messages))["partSeconds"], 2)
        for part, duration in enumerate((2, 2, 2, 1.5), 1):
            header = json.loads(next(messages))
            self.assertEqual(header["type"], "clip")
            self.assertEqual(header["part"], part)
            clip = self.root / f"{part}.mp4"
            self.assertEqual(clip.write_bytes(next(messages)), header["size"])
            size = int(duration * recorder.RATE) * 2
            self.assertEqual(json.loads(next(messages)), dict(type="system-pcm", size=size, part=part))
            self.assertEqual(next(messages), (tone * 2)[:size])
            self.assertEqual(json.loads(next(messages)), dict(type="part", part=part, duration=duration))
            streams = json.loads(subprocess.check_output([
                "ffprobe", "-v", "error", "-show_entries", "stream=codec_name,duration",
                "-of", "json", clip], timeout=10))["streams"]
            self.assertEqual([s["codec_name"] for s in streams], ["h264", "aac", "aac"])
            for track in streams:
                self.assertAlmostEqual(float(track["duration"]), duration, delta=.08)
            subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-i", clip,
                            "-map", "0", "-f", "null", "-"], timeout=10, check=True)
        self.assertEqual(list(messages), ['{"type":"done"}'])
