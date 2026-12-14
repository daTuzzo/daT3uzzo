"""Unit and scratch-repo tests for daT3uzzo self-update, refusal cases, busy checks, auto-update,
HTTP endpoints, and the `update [--check]` CLI."""
import asyncio
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from websockets.datastructures import Headers
from websockets.http11 import Request

from dat3uzzo import __main__ as cli
from dat3uzzo import client_patch, config, patcher, server, updater, voice_input

TOKEN = "u" * 48


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.com",
        "GIT_TERMINAL_PROMPT": "0",
    }
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
    )
    return proc.stdout.strip()


class ScratchRepoMixin:
    """Creates a throwaway bare origin, an author clone, and a user clone in a temp directory."""

    def make_repos(self, default_branch: str = "main"):
        root = Path(self.tmp.name)
        origin = root / "origin.git"
        author = root / "author"
        clone = root / "clone"
        origin.mkdir()
        _git(origin, "init", "--bare", f"--initial-branch={default_branch}")
        _git(root, "clone", str(origin), str(author))
        _git(author, "checkout", "-B", default_branch)
        (author / "README.md").write_text("initial\n", encoding="utf-8")
        (author / "requirements.txt").write_text("websockets==15.0.1\n", encoding="utf-8")
        (author / "dat3uzzo").mkdir()
        (author / "dat3uzzo" / "package-lock.json").write_text('{"name":"test"}\n', encoding="utf-8")
        _git(author, "add", ".")
        _git(author, "commit", "-m", "feat: initial commit")
        _git(author, "push", "-u", "origin", default_branch)
        _git(root, "clone", str(origin), str(clone))
        return origin, author, clone

    def push_commit(self, author: Path, files: dict[str, str], message: str, branch: str = "main") -> str:
        for rel, content in files.items():
            target = author / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        _git(author, "add", ".")
        _git(author, "commit", "-m", message)
        _git(author, "push", "origin", branch)
        return _git(author, "rev-parse", "HEAD")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.appdata = self.root / "appdata"
        self.patches = [
            mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.appdata)}),
            mock.patch.object(server, "TOKEN", TOKEN),
        ]
        for p in self.patches:
            p.start()
        updater._RUNTIME.update(running=False, phase="", deferred_reason="", deferred_sha="")

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()


class State(Base):
    def test_missing_or_invalid_state_defaults_auto_update_off(self):
        path = updater.state_file()
        self.assertFalse(path.exists())
        self.assertEqual(
            updater.read_state(),
            {"auto_update": False, "last_check": None, "last_update": None},
        )
        for bad in ("{broken", "[1,2]", "null", '{"auto_update": "yes"}'):
            path.write_text(bad, encoding="utf-8")
            self.assertFalse(updater.read_state()["auto_update"], bad)

    def test_set_auto_update_is_atomic_and_round_trips(self):
        updater.set_auto_update(True)
        self.assertTrue(updater.read_state()["auto_update"])
        updater.set_auto_update(False)
        self.assertFalse(updater.read_state()["auto_update"])
        names = [p.name for p in updater.state_file().parent.iterdir() if p.name.startswith("update.json")]
        self.assertEqual(names, ["update.json"])

    def test_on_helper_started_marks_restarting_as_updated(self):
        updater.write_state({
            "auto_update": True,
            "last_check": None,
            "last_update": {
                "ok": True,
                "status": "restarting",
                "restart_from_pid": os.getpid() + 99999,
                "source": "auto",
                "at": 1000.0,
                "from": {"short": "aaa1111", "date": "2026-12-10"},
                "to": {"short": "bbb2222", "date": "2026-12-14"},
                "subjects": ["feat: one", "fix: two"],
                "commit_count": 2,
                "message": "Updated from aaa1111 to bbb2222 (2 commits). Restarting the helper.",
            },
        })
        updater.on_helper_started()
        last = updater.read_state()["last_update"]
        self.assertEqual(last["status"], "updated")
        self.assertNotIn("restart_from_pid", last)
        self.assertIn("restarted the helper", last["message"])


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class GitUpdater(Base, ScratchRepoMixin):
    def test_failed_status_refuses_to_change_checkout(self):
        _, author, clone = self.make_repos()
        head = _git(clone, "rev-parse", "HEAD")
        self.push_commit(author, {"README.md": "v2"}, "fix: change contents")
        run = updater._run_git

        def fail_status(repo, *args, **kwargs):
            if args[0] == "status":
                return subprocess.CompletedProcess(args, 128, "", "cannot read index")
            return run(repo, *args, **kwargs)

        with mock.patch.object(updater, "_run_git", side_effect=fail_status):
            result = updater.apply(clone, restart_fn=lambda: (False, "unexpected restart"),
                                   preflight_runner=lambda repo: (True, ""))
        self.assertEqual(result["status"], "refused")
        self.assertIn("git status", result["message"])
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), head)

    def test_check_up_to_date(self):
        _, _, clone = self.make_repos()
        res = updater.check(clone)
        self.assertTrue(res["ok"])
        self.assertTrue(res["up_to_date"])
        self.assertFalse(res["update_available"])
        self.assertTrue(res["can_apply"])
        self.assertEqual(res["refusal_reasons"], [])
        self.assertEqual(res["default_branch"], "main")
        self.assertEqual(res["branch"], "main")
        self.assertEqual(len(res["current"]["date"]), 10)
        self.assertEqual(res["current"]["sha"], res["available"]["sha"])

    def test_check_and_apply_fast_forward_without_dep_changes(self):
        _, author, clone = self.make_repos()
        self.push_commit(author, {"README.md": "v2\n"}, "feat: add greeting")
        new_sha = self.push_commit(author, {"README.md": "v3\n"}, "fix: polish readme")

        chk = updater.check(clone)
        self.assertTrue(chk["ok"])
        self.assertTrue(chk["update_available"])
        self.assertTrue(chk["can_apply"])
        self.assertEqual(chk["behind"], 2)
        self.assertEqual(chk["subjects"], ["fix: polish readme", "feat: add greeting"])

        pip_calls = []
        npm_calls = []
        preflight_calls = []
        restart_calls = []

        res = updater.apply(
            clone,
            source="manual",
            pip_runner=lambda r: (pip_calls.append(r) or True, ""),
            npm_runner=lambda r: (npm_calls.append(r) or True, ""),
            preflight_runner=lambda r: (preflight_calls.append(r) or True, ""),
            restart_fn=lambda: (restart_calls.append(1) or True, "restarted, pid 4242"),
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "updated")
        self.assertEqual(res["to"]["sha"], new_sha)
        self.assertEqual(res["subjects"], ["fix: polish readme", "feat: add greeting"])
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), new_sha)
        self.assertEqual(pip_calls, [])
        self.assertEqual(npm_calls, [])
        self.assertEqual(len(preflight_calls), 1)
        self.assertEqual(len(restart_calls), 1)
        saved = updater.read_state()
        self.assertEqual(saved["last_update"]["status"], "updated")
        self.assertTrue(saved["last_check"]["up_to_date"])

    def test_apply_reinstalls_python_and_node_deps_when_lockfiles_change(self):
        _, author, clone = self.make_repos()
        self.push_commit(
            author,
            {
                "requirements.txt": "websockets==15.0.1\nnum2words==0.5.14\n",
                "dat3uzzo/package-lock.json": '{"name":"test","version":"2"}\n',
            },
            "chore: bump dependencies",
        )
        pip_calls = []
        npm_calls = []
        res = updater.apply(
            clone,
            source="cli",
            pip_runner=lambda r: (pip_calls.append(r) or True, ""),
            npm_runner=lambda r: (npm_calls.append(r) or True, ""),
            preflight_runner=lambda r: (True, ""),
            restart_fn=lambda: (True, "was not running"),
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "updated")
        self.assertEqual(pip_calls, [clone])
        self.assertEqual(npm_calls, [clone])
        self.assertEqual(res["deps_updated"], ["requirements.txt", "dat3uzzo/package-lock.json"])

    def test_refuses_uncommitted_modified_files_and_preserves_changes(self):
        _, author, clone = self.make_repos()
        old_sha = _git(clone, "rev-parse", "HEAD")
        self.push_commit(author, {"README.md": "upstream\n"}, "feat: upstream change")
        (clone / "README.md").write_text("local edit\n", encoding="utf-8")

        restart_calls = []
        res = updater.apply(
            clone,
            source="manual",
            preflight_runner=lambda r: (True, ""),
            restart_fn=lambda: (restart_calls.append(1) or True, "restarted"),
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "refused")
        self.assertTrue(any("Uncommitted changes" in r for r in res["refusal_reasons"]))
        self.assertEqual((clone / "README.md").read_text(encoding="utf-8"), "local edit\n")
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), old_sha)
        self.assertEqual(restart_calls, [])

    def test_refuses_untracked_files_and_preserves_them(self):
        _, author, clone = self.make_repos()
        old_sha = _git(clone, "rev-parse", "HEAD")
        self.push_commit(author, {"README.md": "upstream\n"}, "feat: upstream change")
        notes = clone / "scratch-notes.txt"
        notes.write_text("keep me\n", encoding="utf-8")

        res = updater.apply(clone, source="manual", preflight_runner=lambda r: (True, ""),
                            restart_fn=lambda: (True, "restarted"))
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "refused")
        self.assertTrue(any("Untracked files" in r for r in res["refusal_reasons"]))
        self.assertEqual(notes.read_text(encoding="utf-8"), "keep me\n")
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), old_sha)

    def test_refuses_non_default_branch(self):
        _, author, clone = self.make_repos()
        self.push_commit(author, {"README.md": "upstream\n"}, "feat: upstream change")
        _git(clone, "checkout", "-b", "feat/my-branch")
        old_sha = _git(clone, "rev-parse", "HEAD")

        res = updater.apply(clone, source="manual", preflight_runner=lambda r: (True, ""),
                            restart_fn=lambda: (True, "restarted"))
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "refused")
        self.assertTrue(any("feat/my-branch" in r and "main" in r for r in res["refusal_reasons"]))
        self.assertEqual(_git(clone, "symbolic-ref", "--short", "HEAD"), "feat/my-branch")
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), old_sha)

    def test_refuses_detached_head(self):
        _, author, clone = self.make_repos()
        self.push_commit(author, {"README.md": "upstream\n"}, "feat: upstream change")
        old_sha = _git(clone, "rev-parse", "HEAD")
        _git(clone, "checkout", "--detach", old_sha)

        res = updater.apply(clone, source="manual", preflight_runner=lambda r: (True, ""),
                            restart_fn=lambda: (True, "restarted"))
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "refused")
        self.assertTrue(any("detached" in r for r in res["refusal_reasons"]))
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), old_sha)

    def test_refuses_local_commits_not_on_origin(self):
        _, author, clone = self.make_repos()
        self.push_commit(author, {"README.md": "upstream\n"}, "feat: upstream change")
        (clone / "local.txt").write_text("my commit\n", encoding="utf-8")
        _git(clone, "add", "local.txt")
        _git(clone, "commit", "-m", "feat: local unpushed work")
        local_sha = _git(clone, "rev-parse", "HEAD")

        res = updater.apply(clone, source="manual", preflight_runner=lambda r: (True, ""),
                            restart_fn=lambda: (True, "restarted"))
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "refused")
        self.assertTrue(any("local commit" in r and "origin/main" in r for r in res["refusal_reasons"]))
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), local_sha)

    def test_reports_multiple_refusal_reasons_together(self):
        _, author, clone = self.make_repos()
        self.push_commit(author, {"README.md": "upstream\n"}, "feat: upstream change")
        _git(clone, "checkout", "-b", "wip")
        (clone / "local.txt").write_text("commit\n", encoding="utf-8")
        _git(clone, "add", "local.txt")
        _git(clone, "commit", "-m", "wip commit")
        (clone / "README.md").write_text("dirty\n", encoding="utf-8")

        chk = updater.check(clone)
        self.assertTrue(chk["ok"])
        self.assertFalse(chk["can_apply"])
        joined = " ".join(chk["refusal_reasons"])
        self.assertIn("Uncommitted changes", joined)
        self.assertIn("branch 'wip'", joined)
        self.assertIn("local commit", joined)

    def test_post_pull_pip_failure_keeps_helper_running(self):
        _, author, clone = self.make_repos()
        new_sha = self.push_commit(author, {"requirements.txt": "badpkg==999\n"}, "chore: add pkg")
        restarted = []
        res = updater.apply(
            clone,
            source="manual",
            pip_runner=lambda r: (False, "No matching distribution found"),
            preflight_runner=lambda r: (True, ""),
            restart_fn=lambda: (restarted.append(1) or True, "restarted"),
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "failed")
        self.assertIn("updating Python dependencies failed", res["message"])
        self.assertIn("stayed running", res["message"])
        self.assertEqual(restarted, [])
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), new_sha)

    def test_post_pull_npm_failure_keeps_helper_running(self):
        _, author, clone = self.make_repos()
        self.push_commit(author, {"dat3uzzo/package-lock.json": '{"broken":true}\n'}, "chore: npm lock")
        restarted = []
        res = updater.apply(
            clone,
            source="manual",
            npm_runner=lambda r: (False, "npm ERR! code EUSAGE"),
            preflight_runner=lambda r: (True, ""),
            restart_fn=lambda: (restarted.append(1) or True, "restarted"),
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "failed")
        self.assertIn("running npm ci in dat3uzzo/ failed", res["message"])
        self.assertIn("stayed running", res["message"])
        self.assertEqual(restarted, [])

    def test_post_pull_preflight_failure_keeps_helper_running(self):
        _, author, clone = self.make_repos()
        self.push_commit(author, {"README.md": "v2\n"}, "feat: broken syntax")
        restarted = []
        res = updater.apply(
            clone,
            source="manual",
            preflight_runner=lambda r: (False, "SyntaxError: invalid syntax"),
            restart_fn=lambda: (restarted.append(1) or True, "restarted"),
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "failed")
        self.assertIn("failed its startup check", res["message"])
        self.assertIn("stayed running", res["message"])
        self.assertEqual(restarted, [])

    def test_tracks_non_main_default_branch(self):
        _, author, clone = self.make_repos(default_branch="trunk")
        new_sha = self.push_commit(author, {"README.md": "v2\n"}, "feat: trunk update", branch="trunk")
        res = updater.apply(
            clone,
            source="manual",
            preflight_runner=lambda r: (True, ""),
            restart_fn=lambda: (True, "restarted"),
        )
        self.assertTrue(res["ok"])
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), new_sha)
        self.assertEqual(updater.read_state()["last_check"]["default_branch"], "trunk")


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class AutoUpdate(Base, ScratchRepoMixin):
    def test_auto_update_off_by_default_does_nothing(self):
        _, author, clone = self.make_repos()
        old_sha = _git(clone, "rev-parse", "HEAD")
        self.push_commit(author, {"README.md": "v2\n"}, "feat: new")
        auto = updater.AutoUpdater(
            clone,
            check_busy=lambda: None,
            preflight_runner=lambda r: (True, ""),
            restart_fn=lambda: (True, "restarted"),
            defer_restart_marker=False,
        )
        self.assertEqual(auto.tick(t3_updated=True), "off")
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), old_sha)

    def test_auto_update_triggers_on_t3_update_and_daily_interval(self):
        _, author, clone = self.make_repos()
        updater.set_auto_update(True)
        clock = [100_000.0]
        restarts = []
        auto = updater.AutoUpdater(
            clone,
            check_busy=lambda: None,
            preflight_runner=lambda r: (True, ""),
            restart_fn=lambda: (restarts.append(1) or True, "restarted"),
            now=lambda: clock[0],
            defer_restart_marker=False,
        )
        # First check runs because no last_check exists yet.
        self.assertEqual(auto.tick(), "up-to-date")
        # Push a commit; before 24h elapse a normal tick stays idle.
        sha1 = self.push_commit(author, {"README.md": "v2\n"}, "feat: after t3 update")
        clock[0] += 3600.0
        self.assertEqual(auto.tick(), "idle")
        # T3 Code update event triggers check and apply immediately.
        self.assertEqual(auto.tick(t3_updated=True, trigger_reason="T3 Code updated"), "updated")
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), sha1)
        self.assertEqual(len(restarts), 1)
        self.assertEqual(updater.read_state()["last_update"]["source"], "auto")

        # Push another commit; advance clock 24h -> daily check applies it.
        sha2 = self.push_commit(author, {"README.md": "v3\n"}, "feat: daily update")
        clock[0] += updater.DAILY_SECONDS + 10.0
        self.assertEqual(auto.tick(), "updated")
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), sha2)
        self.assertEqual(len(restarts), 2)

    def test_auto_update_defers_while_busy_then_applies_when_idle(self):
        _, author, clone = self.make_repos()
        updater.set_auto_update(True)
        old_sha = _git(clone, "rev-parse", "HEAD")
        new_sha = self.push_commit(author, {"README.md": "v2\n"}, "feat: wait for idle")
        busy_state = ["a screen recording is in progress"]
        restarts = []
        auto = updater.AutoUpdater(
            clone,
            check_busy=lambda: busy_state[0],
            preflight_runner=lambda r: (True, ""),
            restart_fn=lambda: (restarts.append(1) or True, "restarted"),
            defer_restart_marker=False,
        )
        self.assertEqual(auto.tick(t3_updated=True), "deferred")
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), old_sha)
        self.assertEqual(restarts, [])
        self.assertEqual(updater._RUNTIME["deferred_reason"], "a screen recording is in progress")

        # Still busy on next tick.
        self.assertEqual(auto.tick(), "deferred")
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), old_sha)

        # Recording finishes -> applies on next tick.
        busy_state[0] = None
        self.assertEqual(auto.tick(), "updated")
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), new_sha)
        self.assertEqual(len(restarts), 1)

    def test_auto_update_refuses_dirty_repo_without_touching_work(self):
        _, author, clone = self.make_repos()
        updater.set_auto_update(True)
        old_sha = _git(clone, "rev-parse", "HEAD")
        self.push_commit(author, {"README.md": "upstream\n"}, "feat: upstream")
        (clone / "README.md").write_text("uncommitted work\n", encoding="utf-8")
        auto = updater.AutoUpdater(
            clone,
            check_busy=lambda: None,
            preflight_runner=lambda r: (True, ""),
            restart_fn=lambda: (True, "restarted"),
            defer_restart_marker=False,
        )
        self.assertEqual(auto.tick(t3_updated=True), "refused")
        self.assertEqual(_git(clone, "rev-parse", "HEAD"), old_sha)
        self.assertEqual((clone / "README.md").read_text(encoding="utf-8"), "uncommitted work\n")
        last = updater.read_state()["last_update"]
        self.assertEqual(last["status"], "refused")
        self.assertEqual(last["source"], "auto")


class BusyAndHooks(Base):
    def test_frontend_update_before_watcher_start_reaches_first_check(self):
        async def scenario():
            started = asyncio.Event()
            loop = asyncio.get_running_loop()
            with mock.patch.object(updater.AutoUpdater, "tick",
                                   side_effect=lambda **kw: loop.call_soon_threadsafe(started.set)) as tick:
                updater.notify_t3_update("T3 Code desktop updated to 0.1.16")
                task = asyncio.create_task(updater.watch())
                try:
                    await asyncio.wait_for(started.wait(), timeout=3)
                    tick.assert_called_once_with(t3_updated=True, trigger_reason="T3 Code desktop updated to 0.1.16")
                finally:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task

        with mock.patch.object(updater, "_t3_last_at", -100.0), mock.patch.object(updater, "_t3_reason", ""):
            asyncio.run(scenario())

    def test_busy_reason_checks_subsystems(self):
        self.assertIsNone(updater.busy_reason())

        with mock.patch.object(server, "active_speaks", 1):
            self.assertEqual(updater.busy_reason(), "read-aloud is speaking")

        with mock.patch.object(voice_input, "active_captures", 1):
            self.assertEqual(updater.busy_reason(), "voice dictation is in progress")

        fake_lock = mock.MagicMock()
        fake_lock.locked.return_value = True
        fake_sr = mock.MagicMock(_busy=fake_lock)
        with mock.patch.dict(sys.modules, {"dat3uzzo.screen_recorder": fake_sr}):
            self.assertEqual(updater.busy_reason(), "a screen recording is in progress")

        fake_pilot = mock.MagicMock(restarting=False)
        fake_pilot.building.return_value = True
        with mock.patch.object(client_patch, "AUTOPILOT", fake_pilot):
            self.assertEqual(updater.busy_reason(), "a client patch build is in progress")

    def test_patcher_watch_fires_on_t3_update_for_new_server_version(self):
        events = []

        async def scenario(home: Path) -> None:
            block = patcher.loader_block(47613, "c" * 48)
            task = asyncio.create_task(
                patcher.watch(home, block, interval=0.05, desktop_asars=lambda: [], on_t3_update=events.append)
            )
            await asyncio.sleep(0.15)
            index = home / "runtime/versions/2.1.0/client/index.html"
            index.parent.mkdir(parents=True)
            index.write_text("<html><head><title>new</title></head></html>", encoding="utf-8")
            await asyncio.sleep(0.25)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        asyncio.run(scenario(self.root / "t3"))
        self.assertTrue(any("2.1.0" in e for e in events), events)

    def test_client_patch_after_update_fires_on_t3_update(self):
        events = []
        pilot = client_patch.Autopilot(
            lister=lambda: [],
            now=lambda: 1000.0,
            on_t3_update=events.append,
        )
        # First seen version: not an update.
        pilot.after_update("1.0.0", True, "original", False, False, 1000.0, True, self.root)
        self.assertEqual(events, [])
        # Version changes: update detected!
        pilot.after_update("1.1.0", True, "original", False, False, 1010.0, True, self.root)
        self.assertEqual(events, ["T3 Code updated from 1.0.0 to 1.1.0"])


class Endpoints(Base):
    def get(self, path: str):
        return server.process_request(None, Request(path, Headers()))

    def test_update_endpoints_require_token(self):
        for p in ("/update/state", "/update/check", "/update/apply", "/update/auto?on=1"):
            self.assertEqual(self.get(p).status_code, 403, p)
            self.assertEqual(self.get(f"{p}{'&' if '?' in p else '?'}token={'x' * 48}").status_code, 403, p)

    def test_update_auto_endpoint_toggles_setting(self):
        r = self.get(f"/update/auto?token={TOKEN}&on=1")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(json.loads(r.body)["auto_update"])
        self.assertTrue(updater.read_state()["auto_update"])

        r = self.get(f"/update/auto?token={TOKEN}&on=0")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(json.loads(r.body)["auto_update"])

        self.assertEqual(self.get(f"/update/auto?token={TOKEN}").status_code, 400)
        self.assertEqual(self.get(f"/update/auto?token={TOKEN}&on=maybe").status_code, 400)

    def test_update_apply_returns_409_when_busy(self):
        with mock.patch.object(updater, "busy_reason", return_value="a screen recording is in progress"):
            r = self.get(f"/update/apply?token={TOKEN}")
        self.assertEqual(r.status_code, 409)
        self.assertIn("screen recording", json.loads(r.body)["message"])

    def test_update_state_returns_view(self):
        r = self.get(f"/update/state?token={TOKEN}")
        self.assertEqual(r.status_code, 200)
        data = json.loads(r.body)
        self.assertIn("auto_update", data)
        self.assertIn("current", data)
        self.assertIn("last_check", data)
        self.assertIn("last_update", data)


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class Cli(Base, ScratchRepoMixin):
    def run_cli(self, *words):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["dat3uzzo", *words]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_cli_update_check_and_apply_on_scratch_repo(self):
        _, author, clone = self.make_repos()
        self.push_commit(author, {"README.md": "v2\n"}, "feat: cli update subject")

        with mock.patch.object(config, "PROJECT_ROOT", clone), \
                mock.patch.object(updater, "_default_preflight_runner", return_value=(True, "")), \
                mock.patch.object(updater, "cli_restart_helper", return_value=(True, "restarted, pid 777")):
            code, out, err = self.run_cli("update", "--check")
            self.assertEqual(code, 0, err)
            self.assertIn("1 new commit available", out)
            self.assertIn("feat: cli update subject", out)

            code, out, err = self.run_cli("update")
            self.assertEqual(code, 0, err)
            self.assertIn("updated:", out)
            self.assertIn("feat: cli update subject", out)
            self.assertIn("restarted, pid 777", out)

            code, out, err = self.run_cli("update")
            self.assertEqual(code, 0, err)
            self.assertIn("already up to date", out)

    def test_cli_update_refuses_dirty_repo(self):
        _, author, clone = self.make_repos()
        self.push_commit(author, {"README.md": "v2\n"}, "feat: new")
        (clone / "README.md").write_text("dirty\n", encoding="utf-8")

        with mock.patch.object(config, "PROJECT_ROOT", clone):
            code, out, err = self.run_cli("update")
        self.assertEqual(code, 1)
        self.assertIn("refused", err)
        self.assertIn("Uncommitted changes", err)

    def test_cli_rejects_check_flag_on_other_commands(self):
        code, _, err = self.run_cli("status", "--check")
        self.assertEqual(code, 2)
        self.assertIn("--check", err)


class UiControls(unittest.TestCase):
    def test_ui_control_contains_required_update_labels_and_no_em_dashes(self):
        script = (config.PROJECT_ROOT / "dat3uzzo" / "ui_control.js").read_text(encoding="utf-8")
        self.assertIn("Check for updates", script)
        self.assertIn("Update now", script)
        self.assertIn("Update daT3uzzo automatically", script)
        self.assertNotIn("\u2014", script)

    def test_updater_module_contains_no_em_dashes(self):
        src = (config.PROJECT_ROOT / "dat3uzzo" / "updater.py").read_text(encoding="utf-8")
        self.assertNotIn("\u2014", src)


if __name__ == "__main__":
    unittest.main()
