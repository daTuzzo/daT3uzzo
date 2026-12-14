"""Self-update for daT3uzzo: check, safe fast-forward pull, dependency sync, helper restart and
optional automatic updates.

State lives in %LOCALAPPDATA%\\dat3uzzo\\update.json (or ~/.local/share/dat3uzzo/update.json).
Automatic updates are off by default. When on, the helper checks when T3 Code updates and about
once a day, and applies updates only when no add-on is busy.

Safety rules:
- Fetch origin, then fast-forward only to origin/<default branch>.
- Refuse whenever the clone has uncommitted changes, sits on a branch other than the default, has
  local commits not on origin, or has a Git operation in progress. Never stash, reset, merge or
  discard anything.
- Reinstall Python dependencies into .venv if requirements.txt changed; run npm ci in dat3uzzo/ if
  dat3uzzo/package-lock.json changed.
- Verify the pulled Python package imports cleanly before stopping the running helper. If any step
  fails after the pull, report it clearly and keep the helper running on its current code.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from . import config

log = logging.getLogger("dat3uzzo.updater")

DAILY_SECONDS = 24 * 3600
TICK_SECONDS = 30.0
T3_UPDATE_COOLDOWN = 60.0
MAX_SUBJECTS = 10
GIT_TIMEOUT = 60.0
DEP_TIMEOUT = 300.0
PREFLIGHT_TIMEOUT = 30.0
RESTART_STALE_SECONDS = 60.0

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
_DETACHED_FLAGS = (
    (subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    if os.name == "nt" else 0
)

_APPLY_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()

# Runtime coordination for the background watcher and HTTP requests.
_RUNTIME: dict = {
    "running": False,
    "phase": "",
    "deferred_reason": "",
    "deferred_sha": "",
}
_t3_loop: asyncio.AbstractEventLoop | None = None
_t3_event: asyncio.Event | None = None
_t3_reason: str = ""
_t3_last_at: float = 0.0


# ---------------------------------------------------------------- state persistence

def state_file() -> Path:
    return config.data_dir() / "update.json"


def read_state(path: Path | None = None) -> dict:
    """Read update.json safely. Automatic updates default to False if missing or malformed."""
    path = path or state_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    last_check = data.get("last_check")
    last_update = data.get("last_update")
    return {
        "auto_update": data.get("auto_update") is True,
        "last_check": last_check if isinstance(last_check, dict) else None,
        "last_update": last_update if isinstance(last_update, dict) else None,
    }


def write_state(state: dict, path: Path | None = None) -> None:
    """Write update.json atomically via a temporary file."""
    path = path or state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "auto_update": state.get("auto_update") is True,
        "last_check": state.get("last_check") if isinstance(state.get("last_check"), dict) else None,
        "last_update": state.get("last_update") if isinstance(state.get("last_update"), dict) else None,
    }
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    try:
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.05)
    finally:
        tmp.unlink(missing_ok=True)


def _update_state(mutator: Callable[[dict], None], path: Path | None = None) -> dict:
    with _STATE_LOCK:
        state = read_state(path)
        mutator(state)
        write_state(state, path)
        return state


def set_auto_update(on: bool, path: Path | None = None) -> dict:
    """Enable or disable automatic updates (off by default)."""
    def _set(state: dict) -> None:
        state["auto_update"] = bool(on)
    return _update_state(_set, path)


# ---------------------------------------------------------------- git helpers

def _run_git(repo: Path, *args: str, timeout: float = GIT_TIMEOUT) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        creationflags=_NO_WINDOW,
    )


def _first_error_line(proc: subprocess.CompletedProcess) -> str:
    text = (proc.stderr or proc.stdout or "").strip()
    if not text:
        return f"exit code {proc.returncode}"
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:240] if lines else f"exit code {proc.returncode}"


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    word = singular if count == 1 else (plural or singular + "s")
    return f"{count} {word}"


def _commit_info(repo: Path, rev: str) -> dict | None:
    proc = _run_git(repo, "show", "-s", "--format=%H\x1f%h\x1f%cs\x1f%s", rev)
    if proc.returncode != 0:
        return None
    parts = proc.stdout.strip().split("\x1f", 3)
    if len(parts) != 4:
        return None
    return {"sha": parts[0], "short": parts[1], "date": parts[2], "subject": parts[3]}


def _current_branch(repo: Path) -> str | None:
    proc = _run_git(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def _default_branch(repo: Path, *, allow_network: bool = True) -> str | None:
    proc = _run_git(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if proc.returncode == 0:
        name = proc.stdout.strip()
        if name.startswith("origin/"):
            return name[len("origin/"):]
    if allow_network:
        ls = _run_git(repo, "ls-remote", "--symref", "origin", "HEAD")
        if ls.returncode == 0:
            for line in ls.stdout.splitlines():
                if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
                    return line[len("ref: refs/heads/"):-len("\tHEAD")].strip()
    for candidate in ("main", "master"):
        if _run_git(repo, "show-ref", "--verify", "--quiet", f"refs/remotes/origin/{candidate}").returncode == 0:
            return candidate
    return None


def _git_in_progress(repo: Path) -> bool:
    proc = _run_git(repo, "rev-parse", "--git-dir")
    if proc.returncode != 0:
        return False
    raw = proc.stdout.strip()
    git_dir = Path(raw) if Path(raw).is_absolute() else (repo / raw)
    markers = ("MERGE_HEAD", "REBASE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "BISECT_LOG")
    return any((git_dir / name).exists() for name in markers)


def _working_tree_status(repo: Path) -> tuple[int, int] | None:
    """Return (modified_or_staged_count, untracked_count) from git status --porcelain."""
    proc = _run_git(repo, "status", "--porcelain=v1", "--untracked-files=normal")
    if proc.returncode != 0:
        return None
    modified = 0
    untracked = 0
    for line in proc.stdout.splitlines():
        if not line:
            continue
        if line.startswith("?? "):
            untracked += 1
        else:
            modified += 1
    return (modified, untracked)


def _ahead_behind(repo: Path, remote_ref: str) -> tuple[int, int] | None:
    proc = _run_git(repo, "rev-list", "--left-right", "--count", f"HEAD...{remote_ref}")
    if proc.returncode != 0:
        return None
    parts = proc.stdout.strip().split()
    if len(parts) != 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def _new_subjects(repo: Path, remote_ref: str, limit: int = MAX_SUBJECTS) -> list[str]:
    proc = _run_git(repo, "log", f"-n{limit}", "--format=%s", f"HEAD..{remote_ref}")
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def current_info(repo: Path | None = None) -> dict | None:
    """Fast local inspection of the current commit and branch (no network)."""
    repo = repo or config.PROJECT_ROOT
    if not shutil.which("git"):
        return None
    try:
        info = _commit_info(repo, "HEAD")
    except (OSError, subprocess.SubprocessError):
        return None
    if info is None:
        return None
    info["branch"] = _current_branch(repo)
    return info


def _collect_refusal_reasons(
    repo: Path,
    branch: str | None,
    default_branch: str,
    ahead: int,
    behind: int,
) -> list[str]:
    reasons: list[str] = []
    if _git_in_progress(repo):
        reasons.append("A Git merge, rebase or cherry-pick is in progress.")
    status = _working_tree_status(repo)
    if status is None:
        reasons.append("Could not verify local changes with git status.")
    modified, untracked = status or (0, 0)
    if modified and untracked:
        reasons.append(
            f"Uncommitted changes in the repository ({_plural(modified, 'modified or staged file')} "
            f"and {_plural(untracked, 'untracked file')})."
        )
    elif modified:
        reasons.append(
            f"Uncommitted changes in the repository ({_plural(modified, 'modified or staged file')})."
        )
    elif untracked:
        reasons.append(
            f"Untracked files in the repository ({_plural(untracked, 'untracked file')})."
        )
    if branch is None:
        reasons.append(f"HEAD is detached instead of on the default branch '{default_branch}'.")
    elif branch != default_branch:
        reasons.append(f"Checked out on branch '{branch}' instead of the default branch '{default_branch}'.")
    if ahead > 0:
        if branch == default_branch:
            if behind > 0:
                reasons.append(
                    f"Local branch '{default_branch}' has {_plural(ahead, 'local commit')} not on "
                    f"origin/{default_branch} and is {_plural(behind, 'commit')} behind."
                )
            else:
                reasons.append(
                    f"Local branch '{default_branch}' has {_plural(ahead, 'local commit')} not on "
                    f"origin/{default_branch}."
                )
        else:
            reasons.append(
                f"HEAD has {_plural(ahead, 'local commit')} not on origin/{default_branch}."
            )
    return reasons


# ---------------------------------------------------------------- check

def check(
    repo: Path | None = None,
    *,
    save: bool = True,
    now: Callable[[], float] = time.time,
    path: Path | None = None,
) -> dict:
    """Fetch origin and inspect current commit, available commit, new subjects and refusal checks."""
    repo = repo or config.PROJECT_ROOT
    checked_at = now()

    def _fail(msg: str, current: dict | None = None, branch: str | None = None) -> dict:
        res = {
            "at": checked_at,
            "ok": False,
            "branch": branch,
            "default_branch": None,
            "current": current,
            "available": None,
            "ahead": 0,
            "behind": 0,
            "up_to_date": False,
            "update_available": False,
            "subjects": [],
            "more_subjects": 0,
            "can_apply": False,
            "refusal_reasons": [],
            "error": msg,
        }
        if save:
            _update_state(lambda s: s.__setitem__("last_check", res), path)
        return res

    if not shutil.which("git"):
        return _fail("Git is not installed or not on PATH.")
    try:
        inside = _run_git(repo, "rev-parse", "--is-inside-work-tree")
    except (OSError, subprocess.SubprocessError) as e:
        return _fail(f"Could not run Git: {e}")
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return _fail("This daT3uzzo folder is not a Git clone.")

    current = _commit_info(repo, "HEAD")
    branch = _current_branch(repo)
    if current is None:
        return _fail("Could not read the current Git commit.", branch=branch)

    remote = _run_git(repo, "remote", "get-url", "origin")
    if remote.returncode != 0:
        return _fail("No 'origin' remote is configured in this Git clone.", current=current, branch=branch)

    try:
        fetch = _run_git(repo, "fetch", "origin")
    except subprocess.TimeoutExpired:
        return _fail("Timed out while fetching from origin.", current=current, branch=branch)
    except (OSError, subprocess.SubprocessError) as e:
        return _fail(f"Could not fetch from origin: {e}", current=current, branch=branch)
    if fetch.returncode != 0:
        return _fail(f"git fetch origin failed: {_first_error_line(fetch)}", current=current, branch=branch)

    default_branch = _default_branch(repo, allow_network=True)
    if not default_branch:
        return _fail("Could not determine the default branch of origin.", current=current, branch=branch)

    remote_ref = f"refs/remotes/origin/{default_branch}"
    available = _commit_info(repo, remote_ref)
    if available is None:
        return _fail(f"Could not find origin/{default_branch} after fetching.", current=current, branch=branch)

    counts = _ahead_behind(repo, remote_ref)
    if counts is None:
        return _fail(f"Could not compare HEAD with origin/{default_branch}.", current=current, branch=branch)
    ahead, behind = counts
    subjects = _new_subjects(repo, remote_ref) if behind > 0 else []
    more_subjects = max(0, behind - len(subjects))
    reasons = _collect_refusal_reasons(repo, branch, default_branch, ahead, behind)

    res = {
        "at": checked_at,
        "ok": True,
        "branch": branch,
        "default_branch": default_branch,
        "current": current,
        "available": available,
        "ahead": ahead,
        "behind": behind,
        "up_to_date": behind == 0 and ahead == 0 and branch == default_branch and not reasons,
        "update_available": behind > 0,
        "subjects": subjects,
        "more_subjects": more_subjects,
        "can_apply": len(reasons) == 0,
        "refusal_reasons": reasons,
        "error": "",
    }
    if save:
        _update_state(lambda s: s.__setitem__("last_check", res), path)
    return res


# ---------------------------------------------------------------- dependency & preflight runners

def _venv_python(repo: Path, *, windowless: bool = False) -> Path | None:
    if os.name == "nt":
        if windowless:
            cand = repo / ".venv" / "Scripts" / "pythonw.exe"
            if cand.is_file():
                return cand
        cand = repo / ".venv" / "Scripts" / "python.exe"
        if cand.is_file():
            return cand
    else:
        cand = repo / ".venv" / "bin" / "python"
        if cand.is_file():
            return cand
    if sys.prefix != sys.base_prefix:
        exe = Path(sys.executable)
        if windowless and os.name == "nt":
            pw = exe.with_name("pythonw.exe")
            if pw.is_file():
                return pw
        if exe.is_file():
            return exe
    return None


def _default_pip_runner(repo: Path) -> tuple[bool, str]:
    py = _venv_python(repo)
    if py is None:
        return False, f"could not find .venv in {repo} to install requirements.txt"
    req = repo / "requirements.txt"
    try:
        proc = subprocess.run(
            [str(py), "-m", "pip", "install", "-r", str(req)],
            cwd=str(repo),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=DEP_TIMEOUT,
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return False, "pip install timed out"
    except OSError as e:
        return False, str(e)
    if proc.returncode != 0:
        return False, _first_error_line(proc)
    return True, ""


def _default_npm_runner(repo: Path) -> tuple[bool, str]:
    pkg_dir = repo / "dat3uzzo"
    npm = shutil.which("npm")
    if not npm:
        if (pkg_dir / "node_modules").exists():
            return False, "npm is not on PATH, so Node dependencies in dat3uzzo/ could not be updated"
        return True, "skipped: Node.js is not installed and dat3uzzo/node_modules is not in use"
    try:
        proc = subprocess.run(
            [npm, "ci", "--ignore-scripts"],
            cwd=str(pkg_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=DEP_TIMEOUT,
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return False, "npm ci timed out"
    except OSError as e:
        return False, str(e)
    if proc.returncode != 0:
        return False, _first_error_line(proc)
    return True, ""


def _default_preflight_runner(repo: Path) -> tuple[bool, str]:
    py = _venv_python(repo) or Path(sys.executable)
    env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
    try:
        proc = subprocess.run(
            [str(py), "-B", "-c", "import dat3uzzo, dat3uzzo.server, dat3uzzo.__main__"],
            cwd=str(repo),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PREFLIGHT_TIMEOUT,
            env=env,
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return False, "startup check timed out"
    except OSError as e:
        return False, str(e)
    if proc.returncode != 0:
        return False, _first_error_line(proc)
    return True, ""


# ---------------------------------------------------------------- helper restart & busy checks

def busy_reason() -> str | None:
    """Return a plain-English reason if any add-on or helper job is currently busy, else None."""
    sr = sys.modules.get("dat3uzzo.screen_recorder")
    if sr is not None:
        lock = getattr(sr, "_busy", None)
        if lock is not None and lock.locked():
            return "a screen recording is in progress"
    srv = sys.modules.get("dat3uzzo.server")
    if srv is not None and getattr(srv, "active_speaks", 0) > 0:
        return "read-aloud is speaking"
    vi = sys.modules.get("dat3uzzo.voice_input")
    if vi is not None:
        tlock = getattr(vi, "_training", None)
        if tlock is not None and tlock.locked():
            return "voice training is in progress"
        if getattr(vi, "active_captures", 0) > 0:
            return "voice dictation is in progress"
    cp = sys.modules.get("dat3uzzo.client_patch")
    if cp is not None:
        pilot = getattr(cp, "AUTOPILOT", None)
        if pilot is not None:
            if getattr(pilot, "restarting", False):
                return "T3 Code is restarting for a client patch"
            if callable(getattr(pilot, "building", None)) and pilot.building():
                return "a client patch build is in progress"
    return None


def spawn_helper_restart(repo: Path | None = None) -> tuple[bool, str]:
    """From inside the running helper, spawn `python -m dat3uzzo restart` completely detached so
    it cleanly stops this process and starts the updated helper outside any process tree."""
    repo = repo or config.PROJECT_ROOT
    from . import __main__ as cli
    exe = _venv_python(repo, windowless=True) or cli.pythonw()
    try:
        if os.name == "nt":
            subprocess.Popen(
                [str(exe), "-m", "dat3uzzo", "restart"],
                cwd=str(repo),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=_DETACHED_FLAGS,
            )
        else:
            subprocess.Popen(
                [str(exe), "-m", "dat3uzzo", "restart"],
                cwd=str(repo),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                start_new_session=True,
            )
    except OSError as e:
        return False, str(e)
    return True, "restarting the helper"


def cli_restart_helper() -> tuple[bool, str]:
    """Restart the helper from the CLI if it is running, reusing __main__.stop and start_detached."""
    from . import __main__ as cli
    if not cli.health():
        return True, "was not running"
    if not cli.stop():
        return False, "the helper did not stop; it is still running"
    if not cli.start_detached():
        time.sleep(1.0)
        if not cli.start_detached():
            return False, "the helper stopped and did not start again; check dat3uzzo.log"
    h = cli.health()
    return True, f"restarted, pid {h['pid'] if h else '?'}"


def on_helper_started(path: Path | None = None) -> None:
    """When the new helper starts after a self-update, mark a pending 'restarting' record as done."""
    def _finish(state: dict) -> None:
        last = state.get("last_update")
        if not isinstance(last, dict):
            return
        if last.get("status") == "restarting" and last.get("restart_from_pid") != os.getpid():
            last = dict(last)
            last["status"] = "updated"
            last.pop("restart_from_pid", None)
            old_short = (last.get("from") or {}).get("short", "?")
            new_short = (last.get("to") or {}).get("short", "?")
            count = int(last.get("commit_count") or len(last.get("subjects") or []))
            last["message"] = (
                f"Updated from {old_short} to {new_short} ({_plural(count, 'commit')}) and restarted the helper."
            )
            state["last_update"] = last
            log.info("self-update complete: now running %s (pid %d)", new_short, os.getpid())

    try:
        _update_state(_finish, path)
    except OSError as e:
        log.warning("could not finalize update.json on startup: %s", e)


# ---------------------------------------------------------------- apply

def apply(
    repo: Path | None = None,
    *,
    source: str = "manual",
    check_busy: Callable[[], str | None] | None = None,
    restart_fn: Callable[[], tuple[bool, str]] | None = None,
    pip_runner: Callable[[Path], tuple[bool, str]] | None = None,
    npm_runner: Callable[[Path], tuple[bool, str]] | None = None,
    preflight_runner: Callable[[Path], tuple[bool, str]] | None = None,
    now: Callable[[], float] = time.time,
    save: bool = True,
    path: Path | None = None,
    defer_restart_marker: bool = False,
) -> dict:
    """Safely fetch, fast-forward to origin/<default branch>, update changed dependencies,
    verify imports, and restart the helper."""
    repo = repo or config.PROJECT_ROOT
    if not _APPLY_LOCK.acquire(blocking=False):
        return {
            "ok": False,
            "status": "busy",
            "source": source,
            "at": now(),
            "message": "An update or check is already running.",
            "error": "already running",
        }
    try:
        _RUNTIME["running"] = True
        _RUNTIME["phase"] = "checking"

        if check_busy is not None:
            busy = check_busy()
            if busy:
                return {
                    "ok": False,
                    "status": "busy",
                    "source": source,
                    "at": now(),
                    "message": f"Cannot update right now: {busy}.",
                    "error": busy,
                }

        chk = check(repo, save=save, now=now, path=path)
        if not chk["ok"]:
            result = {
                "ok": False,
                "status": "failed",
                "source": source,
                "at": now(),
                "from": chk.get("current"),
                "to": None,
                "subjects": [],
                "more_subjects": 0,
                "commit_count": 0,
                "deps_updated": [],
                "message": chk["error"],
                "error": chk["error"],
            }
            if save:
                _update_state(lambda s: s.__setitem__("last_update", result), path)
            return result

        # Always refuse unsafe repository states before touching anything.
        if not chk["can_apply"]:
            reasons = chk["refusal_reasons"]
            summary = " ".join(reasons)
            result = {
                "ok": False,
                "status": "refused",
                "source": source,
                "at": now(),
                "from": chk["current"],
                "to": chk["available"],
                "subjects": chk["subjects"],
                "more_subjects": chk["more_subjects"],
                "commit_count": chk["behind"],
                "deps_updated": [],
                "refusal_reasons": reasons,
                "message": f"Refused to update: {summary}",
                "error": summary,
            }
            if save and (source != "auto" or chk["behind"] > 0):
                _update_state(lambda s: s.__setitem__("last_update", result), path)
            return result

        if not chk["update_available"]:
            cur = chk["current"]
            result = {
                "ok": True,
                "status": "up_to_date",
                "source": source,
                "at": now(),
                "from": cur,
                "to": cur,
                "subjects": [],
                "more_subjects": 0,
                "commit_count": 0,
                "deps_updated": [],
                "message": f"daT3uzzo is already up to date ({cur['short']}, {cur['date']}).",
                "error": "",
            }
            if save and source != "auto":
                _update_state(lambda s: s.__setitem__("last_update", result), path)
            return result

        default_branch = chk["default_branch"]
        remote_ref = f"refs/remotes/origin/{default_branch}"
        old_commit = chk["current"]
        target_commit = chk["available"]
        subjects = list(chk["subjects"])
        more_subjects = int(chk["more_subjects"])
        commit_count = int(chk["behind"])

        # Re-verify working tree cleanliness and ahead/behind immediately before fast-forwarding.
        recheck_counts = _ahead_behind(repo, remote_ref)
        if recheck_counts is None or recheck_counts != (chk["ahead"], chk["behind"]):
            recheck_reasons = ["Could not confirm the same branch history. Check for updates again."]
        else:
            recheck_reasons = _collect_refusal_reasons(repo, _current_branch(repo), default_branch, *recheck_counts)
        if recheck_reasons:
            summary = " ".join(recheck_reasons)
            result = {
                "ok": False,
                "status": "refused",
                "source": source,
                "at": now(),
                "from": old_commit,
                "to": target_commit,
                "subjects": subjects,
                "more_subjects": more_subjects,
                "commit_count": commit_count,
                "deps_updated": [],
                "refusal_reasons": recheck_reasons,
                "message": f"Refused to update: {summary}",
                "error": summary,
            }
            if save:
                _update_state(lambda s: s.__setitem__("last_update", result), path)
            return result

        _RUNTIME["phase"] = "pulling"
        try:
            merge = _run_git(repo, "merge", "--ff-only", target_commit["sha"])
        except (OSError, subprocess.SubprocessError) as e:
            merge = None
            merge_err = str(e)
        else:
            merge_err = _first_error_line(merge) if merge.returncode != 0 else ""

        if merge is None or merge.returncode != 0:
            result = {
                "ok": False,
                "status": "failed",
                "source": source,
                "at": now(),
                "from": old_commit,
                "to": target_commit,
                "subjects": subjects,
                "more_subjects": more_subjects,
                "commit_count": commit_count,
                "deps_updated": [],
                "message": f"Fast-forward pull failed: {merge_err}. The helper stayed running on its previous code.",
                "error": merge_err,
            }
            if save:
                _update_state(lambda s: s.__setitem__("last_update", result), path)
            return result

        new_commit = _commit_info(repo, "HEAD") or target_commit
        diff_proc = _run_git(repo, "diff", "--name-only", old_commit["sha"], new_commit["sha"])
        changed_files = (
            {line.strip() for line in diff_proc.stdout.splitlines() if line.strip()}
            if diff_proc.returncode == 0 else set()
        )

        deps_updated: list[str] = []
        notes: list[str] = []

        if "requirements.txt" in changed_files:
            _RUNTIME["phase"] = "installing Python dependencies"
            ok, detail = (pip_runner or _default_pip_runner)(repo)
            if not ok:
                result = {
                    "ok": False,
                    "status": "failed",
                    "source": source,
                    "at": now(),
                    "from": old_commit,
                    "to": new_commit,
                    "subjects": subjects,
                    "more_subjects": more_subjects,
                    "commit_count": commit_count,
                    "deps_updated": deps_updated,
                    "message": (
                        f"Pulled {new_commit['short']}, but updating Python dependencies failed: {detail}. "
                        "The helper stayed running on its previous code."
                    ),
                    "error": detail,
                }
                if save:
                    _update_state(lambda s: s.__setitem__("last_update", result), path)
                return result
            deps_updated.append("requirements.txt")

        if "dat3uzzo/package-lock.json" in changed_files:
            _RUNTIME["phase"] = "installing Node dependencies"
            ok, detail = (npm_runner or _default_npm_runner)(repo)
            if not ok:
                result = {
                    "ok": False,
                    "status": "failed",
                    "source": source,
                    "at": now(),
                    "from": old_commit,
                    "to": new_commit,
                    "subjects": subjects,
                    "more_subjects": more_subjects,
                    "commit_count": commit_count,
                    "deps_updated": deps_updated,
                    "message": (
                        f"Pulled {new_commit['short']}, but running npm ci in dat3uzzo/ failed: {detail}. "
                        "The helper stayed running on its previous code."
                    ),
                    "error": detail,
                }
                if save:
                    _update_state(lambda s: s.__setitem__("last_update", result), path)
                return result
            if detail.startswith("skipped:"):
                notes.append(detail)
            else:
                deps_updated.append("dat3uzzo/package-lock.json")

        _RUNTIME["phase"] = "verifying new code"
        ok, detail = (preflight_runner or _default_preflight_runner)(repo)
        if not ok:
            result = {
                "ok": False,
                "status": "failed",
                "source": source,
                "at": now(),
                "from": old_commit,
                "to": new_commit,
                "subjects": subjects,
                "more_subjects": more_subjects,
                "commit_count": commit_count,
                "deps_updated": deps_updated,
                "message": (
                    f"Pulled {new_commit['short']}, but the new code failed its startup check: {detail}. "
                    "The helper stayed running on its previous code."
                ),
                "error": detail,
            }
            if save:
                _update_state(lambda s: s.__setitem__("last_update", result), path)
            return result

        # Refresh last_check now that HEAD is at new_commit.
        refreshed_check = {
            **chk,
            "at": now(),
            "current": new_commit,
            "available": new_commit,
            "ahead": 0,
            "behind": 0,
            "up_to_date": True,
            "update_available": False,
            "subjects": [],
            "more_subjects": 0,
            "can_apply": True,
            "refusal_reasons": [],
            "error": "",
        }

        # Re-check busy right before restarting in automatic mode so we never interrupt a job that
        # started during pip/npm install.
        if source == "auto" and check_busy is not None:
            busy = check_busy()
            if busy:
                result = {
                    "ok": False,
                    "status": "deferred",
                    "source": source,
                    "at": now(),
                    "from": old_commit,
                    "to": new_commit,
                    "subjects": subjects,
                    "more_subjects": more_subjects,
                    "commit_count": commit_count,
                    "deps_updated": deps_updated,
                    "notes": notes,
                    "message": (
                        f"Pulled {new_commit['short']}, waiting to restart the helper because {busy}."
                    ),
                    "error": busy,
                }
                if save:
                    def _save_deferred(s: dict) -> None:
                        s["last_check"] = refreshed_check
                        s["last_update"] = result
                    _update_state(_save_deferred, path)
                return result

        _RUNTIME["phase"] = "restarting helper"
        restart = restart_fn or (
            (lambda: spawn_helper_restart(repo)) if defer_restart_marker else cli_restart_helper
        )

        # Persist state before spawning an asynchronous self-restart, because this process may stop
        # immediately once the restart helper hits /shutdown.
        pre_status = "restarting" if defer_restart_marker else "updated"
        pre_msg = (
            f"Updated from {old_commit['short']} to {new_commit['short']} "
            f"({_plural(commit_count, 'commit')}). Restarting the helper."
        )
        result = {
            "ok": True,
            "status": pre_status,
            "source": source,
            "at": now(),
            "from": old_commit,
            "to": new_commit,
            "subjects": subjects,
            "more_subjects": more_subjects,
            "commit_count": commit_count,
            "deps_updated": deps_updated,
            "notes": notes,
            "message": pre_msg,
            "error": "",
        }
        if defer_restart_marker:
            result["restart_from_pid"] = os.getpid()

        if save:
            def _save_pre(s: dict) -> None:
                s["last_check"] = refreshed_check
                s["last_update"] = result
            _update_state(_save_pre, path)

        restarted, restart_detail = restart()
        if not restarted:
            result = {
                **result,
                "ok": False,
                "status": "failed",
                "message": (
                    f"Pulled {new_commit['short']}, but restarting the helper failed: {restart_detail}."
                ),
                "error": restart_detail,
            }
            result.pop("restart_from_pid", None)
            if save:
                _update_state(lambda s: s.__setitem__("last_update", result), path)
            return result

        if not defer_restart_marker:
            suffix = (
                f"Helper {restart_detail}."
                if restart_detail == "was not running"
                else f"Restarted the helper ({restart_detail})."
            )
            result = {
                **result,
                "status": "updated",
                "helper": restart_detail,
                "message": (
                    f"Updated from {old_commit['short']} to {new_commit['short']} "
                    f"({_plural(commit_count, 'commit')}). {suffix}"
                ),
            }
            if save:
                _update_state(lambda s: s.__setitem__("last_update", result), path)
        else:
            result["helper"] = restart_detail

        return result
    finally:
        _RUNTIME["running"] = False
        _RUNTIME["phase"] = ""
        _APPLY_LOCK.release()


# ---------------------------------------------------------------- helper API & view

def view(
    repo: Path | None = None,
    *,
    check_busy: Callable[[], str | None] | None = None,
    path: Path | None = None,
    now: Callable[[], float] = time.time,
) -> dict:
    """State payload for Settings > General > daT3uzzo and GET /update/state."""
    repo = repo or config.PROJECT_ROOT
    check_busy = check_busy or busy_reason
    state = read_state(path)
    last_update = state.get("last_update")
    # If a previous self-restart never stopped this process, surface a clear failure after a minute.
    if (
        isinstance(last_update, dict)
        and last_update.get("status") == "restarting"
        and last_update.get("restart_from_pid") == os.getpid()
        and now() - float(last_update.get("at") or 0) > RESTART_STALE_SECONDS
    ):
        failed = dict(last_update)
        failed["status"] = "failed"
        failed["ok"] = False
        failed.pop("restart_from_pid", None)
        failed["message"] = "The helper did not finish restarting. Run python -m dat3uzzo restart."
        failed["error"] = "restart timed out"
        try:
            _update_state(lambda s: s.__setitem__("last_update", failed), path)
        except OSError:
            pass
        last_update = failed

    return {
        "auto_update": state["auto_update"],
        "running": bool(_RUNTIME["running"]),
        "phase": str(_RUNTIME["phase"]),
        "busy": check_busy(),
        "deferred_reason": str(_RUNTIME["deferred_reason"]),
        "current": current_info(repo),
        "last_check": state["last_check"],
        "last_update": last_update,
    }


def request_check(repo: Path | None = None, path: Path | None = None) -> tuple[bool, str]:
    """Start a non-blocking update check in a background thread."""
    if _RUNTIME["running"] or _APPLY_LOCK.locked():
        return False, "An update or check is already running."

    def _run() -> None:
        if not _APPLY_LOCK.acquire(blocking=False):
            return
        try:
            _RUNTIME["running"] = True
            _RUNTIME["phase"] = "checking"
            res = check(repo, save=True, path=path)
            if res["ok"]:
                log.info(
                    "update check: current=%s available=%s behind=%d can_apply=%s",
                    (res["current"] or {}).get("short"),
                    (res["available"] or {}).get("short"),
                    res["behind"],
                    res["can_apply"],
                )
            else:
                log.warning("update check failed: %s", res["error"])
        except Exception as e:  # noqa: BLE001
            log.warning("update check crashed: %s", e)
        finally:
            _RUNTIME["running"] = False
            _RUNTIME["phase"] = ""
            _APPLY_LOCK.release()

    threading.Thread(target=_run, name="dat3uzzo-update-check", daemon=True).start()
    return True, "Checking for updates."


def request_apply(
    repo: Path | None = None,
    *,
    check_busy: Callable[[], str | None] | None = None,
    path: Path | None = None,
) -> tuple[bool, str]:
    """Start a non-blocking manual update in a background thread."""
    check_busy = check_busy or busy_reason
    if _RUNTIME["running"] or _APPLY_LOCK.locked():
        return False, "An update or check is already running."
    busy = check_busy()
    if busy:
        return False, f"Cannot update right now: {busy}."

    def _run() -> None:
        try:
            res = apply(
                repo,
                source="manual",
                check_busy=check_busy,
                defer_restart_marker=True,
                path=path,
            )
            log.info("manual update finished: status=%s %s", res.get("status"), res.get("message"))
        except Exception as e:  # noqa: BLE001
            log.warning("manual update crashed: %s", e)

    threading.Thread(target=_run, name="dat3uzzo-update-apply", daemon=True).start()
    return True, "Updating daT3uzzo."


# ---------------------------------------------------------------- T3 update hook & auto watcher

def notify_t3_update(reason: str = "T3 Code updated") -> None:
    """In-memory hook for the page, custom frontend and client patch watchers.
    Safe to call from any thread; does no disk or network I/O."""
    global _t3_reason, _t3_last_at
    now = time.monotonic()
    if now - _t3_last_at < T3_UPDATE_COOLDOWN:
        return
    _t3_last_at = now
    _t3_reason = reason
    loop = _t3_loop
    ev = _t3_event
    if loop is not None and ev is not None:
        try:
            loop.call_soon_threadsafe(ev.set)
        except RuntimeError:
            pass


class AutoUpdater:
    """Background automatic update controller. Off by default unless update.json has auto_update=True."""

    def __init__(
        self,
        repo: Path | None = None,
        *,
        check_busy: Callable[[], str | None] | None = None,
        restart_fn: Callable[[], tuple[bool, str]] | None = None,
        pip_runner: Callable[[Path], tuple[bool, str]] | None = None,
        npm_runner: Callable[[Path], tuple[bool, str]] | None = None,
        preflight_runner: Callable[[Path], tuple[bool, str]] | None = None,
        now: Callable[[], float] = time.time,
        daily_seconds: float = DAILY_SECONDS,
        path: Path | None = None,
        defer_restart_marker: bool = True,
    ):
        self.repo = repo or config.PROJECT_ROOT
        self.check_busy = check_busy or busy_reason
        self.restart_fn = restart_fn
        self.pip_runner = pip_runner
        self.npm_runner = npm_runner
        self.preflight_runner = preflight_runner
        self.now = now
        self.daily_seconds = daily_seconds
        self.path = path
        self.defer_restart_marker = defer_restart_marker
        self.deferred_sha: str = ""
        self.deferred_restart: bool = False
        self.last_failed_sha: str = ""
        self.last_refused_sha: str = ""

    def tick(self, *, t3_updated: bool = False, trigger_reason: str = "") -> str:
        """Evaluate once whether an automatic check or deferred apply should run.
        Returns a short outcome label for logging and tests."""
        state = read_state(self.path)
        if not state["auto_update"]:
            self.deferred_sha = ""
            self.deferred_restart = False
            _RUNTIME["deferred_reason"] = ""
            _RUNTIME["deferred_sha"] = ""
            return "off"

        if _RUNTIME["running"] or _APPLY_LOCK.locked():
            return "running"

        # If a previous auto-update already pulled and passed checks, and only deferred the
        # helper restart because an add-on became busy in the meantime, finish the restart now.
        if self.deferred_restart:
            busy = self.check_busy()
            if busy:
                _RUNTIME["deferred_reason"] = busy
                return "deferred"
            self.deferred_restart = False
            _RUNTIME["deferred_reason"] = ""
            restart = self.restart_fn or (lambda: spawn_helper_restart(self.repo))
            last = state.get("last_update") or {}
            if self.defer_restart_marker:
                pending = {**last, "status": "restarting", "restart_from_pid": os.getpid()}
                _update_state(lambda s: s.__setitem__("last_update", pending), self.path)
            ok, detail = restart()
            if ok:
                log.info("auto-update: resumed deferred helper restart (%s)", detail)
                return "restarted"
            log.warning("auto-update: deferred helper restart failed: %s", detail)
            return "failed"

        # If an update was already discovered and deferred while busy, apply as soon as idle.
        if self.deferred_sha:
            busy = self.check_busy()
            if busy:
                _RUNTIME["deferred_reason"] = busy
                return "deferred"
            _RUNTIME["deferred_reason"] = ""
            _RUNTIME["deferred_sha"] = ""
            target_sha = self.deferred_sha
            self.deferred_sha = ""
            return self._apply_auto(target_sha)

        last_check = state.get("last_check") or {}
        last_at = float(last_check.get("at") or 0.0)
        due_daily = (self.now() - last_at) >= self.daily_seconds
        if not t3_updated and not due_daily:
            return "idle"

        why = trigger_reason or ("T3 Code updated" if t3_updated else "daily check")
        log.info("auto-update: checking for updates (%s)", why)
        chk = check(self.repo, save=True, now=self.now, path=self.path)
        if not chk["ok"]:
            log.warning("auto-update check failed: %s", chk["error"])
            return "check-failed"

        if not chk["update_available"]:
            self.last_failed_sha = ""
            self.last_refused_sha = ""
            return "up-to-date"

        avail_sha = (chk.get("available") or {}).get("sha") or ""
        if not chk["can_apply"]:
            if avail_sha != self.last_refused_sha or t3_updated or due_daily:
                self.last_refused_sha = avail_sha
                reasons = chk["refusal_reasons"]
                summary = " ".join(reasons)
                rec = {
                    "ok": False,
                    "status": "refused",
                    "source": "auto",
                    "at": self.now(),
                    "from": chk["current"],
                    "to": chk["available"],
                    "subjects": chk["subjects"],
                    "more_subjects": chk["more_subjects"],
                    "commit_count": chk["behind"],
                    "deps_updated": [],
                    "refusal_reasons": reasons,
                    "message": f"Refused automatic update: {summary}",
                    "error": summary,
                }
                _update_state(lambda s: s.__setitem__("last_update", rec), self.path)
                log.info("auto-update refused: %s", summary)
            return "refused"

        if avail_sha and avail_sha == self.last_failed_sha and not t3_updated and not due_daily:
            return "skipped-failed"

        busy = self.check_busy()
        if busy:
            self.deferred_sha = avail_sha
            _RUNTIME["deferred_reason"] = busy
            _RUNTIME["deferred_sha"] = avail_sha
            log.info("auto-update deferred until idle: %s", busy)
            return "deferred"

        return self._apply_auto(avail_sha)

    def _apply_auto(self, target_sha: str) -> str:
        res = apply(
            self.repo,
            source="auto",
            check_busy=self.check_busy,
            restart_fn=self.restart_fn,
            pip_runner=self.pip_runner,
            npm_runner=self.npm_runner,
            preflight_runner=self.preflight_runner,
            now=self.now,
            save=True,
            path=self.path,
            defer_restart_marker=self.defer_restart_marker,
        )
        status = res.get("status")
        if status == "busy":
            self.deferred_sha = target_sha
            _RUNTIME["deferred_reason"] = str(res.get("error") or "")
            _RUNTIME["deferred_sha"] = target_sha
            return "deferred"
        if status == "deferred":
            self.deferred_restart = True
            _RUNTIME["deferred_reason"] = str(res.get("error") or "")
            return "deferred"
        if status in ("updated", "restarting"):
            self.last_failed_sha = ""
            self.last_refused_sha = ""
            log.info("auto-update applied: %s", res.get("message"))
            return "updated"
        if status == "refused":
            self.last_refused_sha = target_sha
            return "refused"
        if status == "up_to_date":
            return "up-to-date"
        self.last_failed_sha = target_sha
        log.warning("auto-update failed: %s", res.get("message"))
        return "failed"


async def watch(
    repo: Path | None = None,
    *,
    interval: float = TICK_SECONDS,
    check_busy: Callable[[], str | None] | None = None,
    path: Path | None = None,
) -> None:
    """Background task inside the helper: handles T3 update triggers, daily checks, and deferred applies."""
    global _t3_loop, _t3_event, _t3_reason
    loop = asyncio.get_running_loop()
    event = asyncio.Event()
    _t3_loop = loop
    _t3_event = event
    if _t3_reason:  # Another watcher can report a change before this task starts.
        event.set()
    auto = AutoUpdater(repo=repo, check_busy=check_busy, path=path, defer_restart_marker=True)
    try:
        while True:
            t3_fired = event.is_set()
            reason = _t3_reason if t3_fired else ""
            if t3_fired:
                event.clear()
                _t3_reason = ""
            try:
                await asyncio.to_thread(auto.tick, t3_updated=t3_fired, trigger_reason=reason)
            except Exception:  # noqa: BLE001 - never kill the watcher
                log.exception("auto-update tick failed")
            try:
                await asyncio.wait_for(event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
    finally:
        if _t3_event is event:
            _t3_event = None
            _t3_loop = None
