"""The macOS launcher: finds the app, registers the loader over the DevTools pipe, spawns with the
right descriptors, and never leaves a window waiting for the debugger."""
import json
import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dat3uzzo import mac_launch, patcher

TOKEN = "f" * 48


def make_app(folder: Path, name: str, bundle_id: str = mac_launch.BUNDLE_ID, version: str = "0.1.15") -> Path:
    app = folder / name
    (app / "Contents" / "MacOS").mkdir(parents=True)
    info = {"CFBundleIdentifier": bundle_id, "CFBundleExecutable": name[:-4], "CFBundleShortVersionString": version}
    with (app / "Contents" / "Info.plist").open("wb") as f:
        plistlib.dump(info, f)
    return app


class Wire:
    """The app's side of the pipe: what the injector wrote, one decoded message per entry."""

    def __init__(self):
        self.raw = b""

    def write(self, data: bytes) -> None:
        self.raw += data

    @property
    def sent(self) -> list[dict]:
        return [json.loads(part) for part in self.raw.split(b"\0") if part]


def attached(kind: str, session: str = "S1", waiting: bool = True) -> bytes:
    msg = {"method": "Target.attachedToTarget",
           "params": {"sessionId": session, "waitingForDebugger": waiting,
                      "targetInfo": {"targetId": "T", "type": kind, "url": ""}}}
    return json.dumps(msg).encode() + b"\0"


class Finding(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_finds_stable_and_nightly_by_bundle_id(self):
        stable = make_app(self.root, "T3 Code (Beta).app")
        nightly = make_app(self.root, "T3 Code (Nightly).app", version="0.1.16-nightly.20261213.1")
        make_app(self.root, "T3 Code Helper.app", bundle_id="com.example.other")
        self.assertEqual(mac_launch.find_apps([self.root]), [stable, nightly])
        self.assertEqual(mac_launch.channel(stable), "Stable")
        self.assertEqual(mac_launch.channel(nightly), "Nightly")
        self.assertEqual(mac_launch.version(nightly), "0.1.16-nightly.20261213.1")
        self.assertEqual(mac_launch.executable(stable), stable / "Contents" / "MacOS" / "T3 Code (Beta)")

    def test_missing_or_broken_plist_is_not_an_app(self):
        (self.root / "T3 Code (Beta).app" / "Contents").mkdir(parents=True)
        (self.root / "T3 Code (Beta).app" / "Contents" / "Info.plist").write_bytes(b"not a plist")
        self.assertEqual(mac_launch.find_apps([self.root, self.root / "missing"]), [])


class Source(unittest.TestCase):
    def test_runs_the_page_loader_on_t3_pages_only(self):
        source = mac_launch.page_source(47613, TOKEN)
        self.assertIn(patcher.loader_script(47613, TOKEN), source)
        self.assertIn('location.href.indexOf("t3code://app/")===0', source)
        self.assertIn('location.href.indexOf("t3code-dev://app/")===0', source)
        self.assertIn("!window.__DAT3UZZO__", source)  # a patched page keeps its own loader

    def test_the_page_block_is_the_same_loader(self):
        block = patcher.loader_block(47613, TOKEN)
        self.assertEqual(block, f"{patcher.START}<script>{patcher.loader_script(47613, TOKEN)}</script>{patcher.END}")


class Injecting(unittest.TestCase):
    def setUp(self):
        self.wire = Wire()
        self.calls = 0

        def source():
            self.calls += 1
            return f"/*loader {self.calls}*/"
        self.injector = mac_launch.Injector(self.wire.write, source)

    def test_start_auto_attaches_and_pauses_new_targets(self):
        self.injector.start()
        self.assertEqual(self.wire.sent, [{"id": 1, "method": "Target.setAutoAttach", "params": {
            "autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}}])

    def test_a_page_gets_the_loader_before_it_runs(self):
        self.injector.feed(attached("page"))
        self.assertEqual([(m["method"], m.get("sessionId")) for m in self.wire.sent], [
            ("Page.enable", "S1"),
            ("Page.addScriptToEvaluateOnNewDocument", "S1"),
            ("Runtime.runIfWaitingForDebugger", "S1"),
        ])
        self.assertEqual(self.wire.sent[1]["params"], {"source": "/*loader 1*/"})
        self.assertEqual(self.injector.pages, 1)

    def test_the_loader_is_read_again_for_each_page(self):
        self.injector.feed(attached("page", "A") + attached("page", "B"))
        sources = [m["params"]["source"] for m in self.wire.sent if m["method"] == "Page.addScriptToEvaluateOnNewDocument"]
        self.assertEqual(sources, ["/*loader 1*/", "/*loader 2*/"])

    def test_other_targets_are_only_released(self):
        self.injector.feed(attached("service_worker", "W"))
        self.assertEqual([m["method"] for m in self.wire.sent], ["Runtime.runIfWaitingForDebugger"])

    def test_a_target_that_does_not_wait_is_left_alone(self):
        self.injector.feed(attached("other", waiting=False))
        self.assertEqual(self.wire.sent, [])

    def test_messages_split_across_reads_and_junk(self):
        data = b"not json\0" + json.dumps(["a list"]).encode() + b"\0" + attached("page")
        for i in range(0, len(data), 7):
            self.injector.feed(data[i:i + 7])
        self.assertEqual(self.injector.pages, 1)

    def test_a_failing_loader_still_releases_the_page(self):
        def broken():
            raise RuntimeError("token unreadable")
        injector = mac_launch.Injector(self.wire.write, broken)
        with self.assertLogs("dat3uzzo.mac", "ERROR"):
            injector.feed(attached("page"))
        self.assertEqual([m["method"] for m in self.wire.sent], ["Runtime.runIfWaitingForDebugger"])
        self.assertEqual(injector.pages, 0)

    def test_a_closed_pipe_stops_the_keeper(self):
        def closed(_data):
            raise BrokenPipeError(32, "Broken pipe")
        injector = mac_launch.Injector(closed, lambda: "")
        with self.assertRaises(OSError):
            injector.feed(attached("page"))


class Launcher(unittest.TestCase):
    def test_script_quotes_paths(self):
        script = mac_launch.launcher_script('/Users/a b/"q"/python', "/Users/a b/daT3uzzo")
        self.assertIn('quoted form of "/Users/a b/daT3uzzo"', script)
        self.assertIn('quoted form of "/Users/a b/\\"q\\"/python"', script)
        self.assertIn("-m dat3uzzo launch --ask", script)

    @unittest.skipUnless(os.name == "posix", "os.kill(pid, 0) ends the process on Windows")
    def test_state_needs_both_processes(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(mac_launch, "state_file", return_value=Path(d) / "s.json"):
            self.assertIsNone(mac_launch.read_state())
            (Path(d) / "s.json").write_text(json.dumps({"keeper": os.getpid(), "app_pid": os.getpid(), "app": "x"}))
            self.assertEqual(mac_launch.read_state()["app"], "x")
            (Path(d) / "s.json").write_text(json.dumps({"keeper": os.getpid(), "app_pid": 2 ** 22 + 7}))
            self.assertIsNone(mac_launch.read_state())


@unittest.skipUnless(sys.platform == "darwin", "posix_spawn attributes of macOS")
class Spawning(unittest.TestCase):
    def test_child_gets_exactly_the_given_descriptors_and_answers_for_itself(self):
        to_r, to_w = os.pipe()
        from_r, from_w = os.pipe()
        leak_r, leak_w = os.pipe()
        os.set_inheritable(leak_w, True)  # an inheritable descriptor the child must still not get
        script = (f"read line <&3; echo \"got $line\" >&4; "
                  f"if [ -e /dev/fd/{leak_w} ]; then echo leaked >&4; fi")
        pid = mac_launch.spawn(["/bin/sh", "-c", script], {3: to_r, 4: from_w})
        for fd in (to_r, from_w, leak_r, leak_w):
            os.close(fd)
        responsible = mac_launch.responsible_pid(pid)
        os.write(to_w, b"hello\n")
        os.close(to_w)
        out = b""
        while chunk := os.read(from_r, 1024):
            out += chunk
        os.close(from_r)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        self.assertEqual(out, b"got hello\n")
        if responsible is not None:
            self.assertEqual(responsible, pid)

    def test_spawn_failure_raises(self):
        with self.assertRaises(OSError):
            mac_launch.spawn(["/nonexistent/T3 Code"], {})


if __name__ == "__main__":
    unittest.main()
