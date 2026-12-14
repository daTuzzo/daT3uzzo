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

from dat3uzzo import __main__ as cli
from dat3uzzo import frontend, mac_launch, patcher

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


class Launch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = make_app(self.root, "T3 Code (Beta).app")
        self.enterContext(mock.patch.object(sys, "platform", "darwin"))
        self.enterContext(mock.patch.object(cli.migrate, "first_run", return_value=False))
        self.enterContext(mock.patch.object(cli, "health", return_value={"pid": 42}))
        self.enterContext(mock.patch.object(mac_launch, "read_state", return_value=None))
        self.running = self.enterContext(mock.patch.object(mac_launch, "is_running", return_value=False))
        self.quit = self.enterContext(mock.patch.object(mac_launch, "quit_app"))
        self.keeper = self.enterContext(mock.patch.object(mac_launch, "start_keeper", return_value=123))
        self.tell = self.enterContext(mock.patch.object(mac_launch, "tell"))
        self.open = self.enterContext(mock.patch.object(cli.subprocess, "run"))
        self.open.return_value.returncode = 0
        self.enterContext(mock.patch.object(frontend, "read_meta", return_value={}))
        self.active = self.enterContext(mock.patch.object(frontend, "is_active_in_t3", return_value=False))
        self.build = self.enterContext(mock.patch.object(frontend, "build", return_value=frontend.BuildResult(
            "built", self.root / "custom-frontend", version="0.1.16")))

    def launch(self, *args):
        with mock.patch.object(sys, "argv", ["dat3uzzo", "launch", *args]):
            return cli.main()

    def test_existing_icon_switches_to_native_after_upgrade_without_quitting(self):
        source = frontend.AppSource(self.app / "app.asar", "asar", "Stable", "0.1.16", str(self.app))
        with mock.patch.object(frontend, "find_sources", return_value=[source]):
            self.assertEqual(self.launch("--ask"), 0)
            self.build.assert_called_once_with(source=source)
            self.assertIn("Trust and Use", self.tell.call_args.args[0])
            self.tell.reset_mock()
            self.active.return_value = True
            self.assertEqual(self.launch("--ask"), 0)
            self.tell.assert_not_called()
        self.assertEqual(self.open.call_args.args[0], ["open", str(self.app)])
        self.running.assert_not_called()
        self.quit.assert_not_called()
        self.keeper.assert_not_called()

    def test_old_build_uses_keeper_and_never_quits_without_approval(self):
        self.assertEqual(self.launch(str(self.app)), 0)
        self.keeper.assert_called_once_with(self.app.resolve())
        self.running.return_value = True
        self.assertEqual(self.launch(str(self.app)), 1)
        self.quit.assert_not_called()
        self.build.assert_not_called()

    def test_never_falls_back_to_pipe_on_native_error_or_disable(self):
        app = make_app(self.root, "T3 Code (Nightly).app", version="0.1.16-nightly.20261208.5927")
        self.assertEqual(self.launch(str(app)), 1)  # missing archive
        source = frontend.AppSource(app / "app.asar", "asar", "Nightly", "0.1.17", str(app))
        with mock.patch.object(frontend, "find_sources", return_value=[source]):
            self.build.side_effect = frontend.FrontendError("bad archive")
            self.assertEqual(self.launch(), 1)
            with mock.patch.object(frontend, "read_meta", return_value={"enabled": False}):
                self.assertEqual(self.launch(), 1)
            self.build.assert_called_once()
        self.keeper.assert_not_called()

    def test_wrong_platform_or_bundle(self):
        with mock.patch.object(sys, "platform", "win32"):
            self.assertEqual(self.launch(), 2)
        self.assertEqual(self.launch(str(self.root)), 1)
        self.keeper.assert_not_called()
        self.open.assert_not_called()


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
    def test_preserves_unrelated_application(self):
        with tempfile.TemporaryDirectory() as d:
            path = make_app(Path(d), mac_launch.LAUNCHER_NAME, bundle_id="com.example.other")
            with mock.patch.object(mac_launch, "launcher_path", return_value=path):
                with self.assertRaises(OSError):
                    mac_launch.write_launcher(None)
                self.assertFalse(mac_launch.remove_launcher())
                self.assertTrue(path.is_dir())

    @unittest.skipUnless(sys.platform == "darwin", "macOS AppleScript compiler")
    def test_install_refresh_and_remove_icon(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / mac_launch.LAUNCHER_NAME
            with mock.patch.object(mac_launch, "launcher_path", return_value=path):
                self.assertEqual(mac_launch.write_launcher(None), path)
                self.assertEqual(mac_launch.write_launcher(None), path)
                self.assertTrue(mac_launch.remove_launcher())
                self.assertFalse(path.exists())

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
