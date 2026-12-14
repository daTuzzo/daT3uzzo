"""Open T3 Code on macOS. Only releases before the custom frontend menu need a keeper.

macOS seals the files in T3 Code.app with its code signature, and Electron ignores NODE_OPTIONS
--require in a packaged app. So the Windows way (one edited page in the archive) has no macOS
counterpart. Chromium's DevTools pipe has one: started with --remote-debugging-pipe, the app reads
DevTools commands from its file descriptor 3 and answers on 4. Only the process that started the app
holds those pipes, so no port opens and no other program can connect.

The keeper is that process. It starts the app, auto-attaches to each new page and registers the
same loader that the Windows patch puts in the page's <head>; it runs on each new document that
T3 Code serves from t3code://app. The keeper does nothing else, so it stays small and stable: the
app quits when the pipe closes, so the keeper lives exactly as long as the app.

The app is spawned with responsibility disclaimed, as Launch Services does. macOS then asks for
the microphone on behalf of T3 Code itself, not the keeper or the terminal that started it.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import plistlib
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import config, frontend, patcher

BUNDLE_ID = "com.t3tools.t3code"  # Stable ("T3 Code (Beta)") and Nightly share it
PAGE_PREFIXES = ("t3code://app/", "t3code-dev://app/")  # ElectronProtocol.ts: <scheme>://app
LAUNCHER_NAME = "T3 Code with daT3uzzo.app"
log = logging.getLogger("dat3uzzo.mac")


# ---- finding the app ----------------------------------------------------------------------------

def app_dirs() -> list[Path]:
    return [Path("/Applications"), Path.home() / "Applications"]


def bundle_info(app: Path) -> dict | None:
    try:
        with (app / "Contents" / "Info.plist").open("rb") as f:
            info = plistlib.load(f)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    return info if isinstance(info, dict) and info.get("CFBundleIdentifier") == BUNDLE_ID else None


def find_apps(dirs: list[Path] | None = None) -> list[Path]:
    """Every T3 Code desktop app in /Applications and ~/Applications: Stable is "T3 Code (Beta).app"
    and Nightly "T3 Code (Nightly).app". Both have the bundle id com.t3tools.t3code."""
    found = []
    for d in dirs if dirs is not None else app_dirs():
        for app in sorted(d.glob("T3 Code*.app")):
            if bundle_info(app):
                found.append(app)
    return found


def executable(app: Path) -> Path:
    info = bundle_info(app) or {}
    return app / "Contents" / "MacOS" / info.get("CFBundleExecutable", app.stem)


def channel(app: Path) -> str:
    return "Nightly" if "(Nightly)" in app.name else "Stable"


def version(app: Path) -> str:
    return str((bundle_info(app) or {}).get("CFBundleShortVersionString", "unknown version"))


def target(path: str | None = None) -> tuple[Path | None, frontend.AppSource | None]:
    """Use the same install as the frontend watcher. A saved path must not silently switch apps."""
    if path:
        app = Path(path).expanduser().resolve()
        return app, frontend.resolve_source(app)
    sources = frontend.find_sources(platform="darwin")
    if sources:
        return Path(sources[0].label), sources[0]
    chosen = os.environ.get(frontend.APP_ENV, "").strip() or frontend.read_meta().get("source_override")
    if chosen:
        return Path(chosen).expanduser(), None
    apps = find_apps()
    return (apps[0] if apps else None), None


def legacy(app: Path, source: frontend.AppSource | None) -> bool:
    return frontend.needs_legacy_launcher((source and source.version) or version(app))


def is_running() -> bool:
    """Launch Services knows the app also when the keeper started it. This never starts the app."""
    try:
        out = subprocess.run(["osascript", "-e", f'application id "{BUNDLE_ID}" is running'],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.stdout.strip() == "true"


def quit_app(timeout: float = 30) -> bool:
    """Ask the app to quit, as Cmd+Q does, and wait for it. Only on the person's request."""
    subprocess.run(["osascript", "-e", f'tell application id "{BUNDLE_ID}" to quit'],
                   capture_output=True, timeout=timeout)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not is_running():
            return True
        time.sleep(0.5)
    return False


# ---- the loader ---------------------------------------------------------------------------------

def page_source(port: int, token: str) -> str:
    """The loader of the Windows page patch, for T3 Code's own page only. Previews, sign-in pages
    and other windows get nothing. A page that already has the loader keeps its own."""
    test = "||".join(f'location.href.indexOf("{p}")===0' for p in PAGE_PREFIXES)
    return f"if(({test})&&!window.__DAT3UZZO__){{{patcher.loader_script(port, token)}\n}}"


# ---- the DevTools pipe --------------------------------------------------------------------------

class Injector:
    """Speaks just enough of the DevTools protocol: attach to each new target, and register the
    loader on pages. Targets wait for the debugger when they start, so the loader is in place
    before T3 Code's page loads. Every target is released at once, also when a command fails."""

    def __init__(self, write, source):
        self._write = write  # bytes -> None
        self._source = source  # () -> str, read again for each new page
        self._next = 0
        self._buf = b""
        self.pages = 0

    def send(self, method: str, params: dict | None = None, session: str | None = None) -> int:
        self._next += 1
        msg = {"id": self._next, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self._write(json.dumps(msg).encode() + b"\0")
        return self._next

    def start(self) -> None:
        self.send("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True})

    def feed(self, data: bytes) -> None:
        self._buf += data
        while b"\0" in self._buf:
            raw, self._buf = self._buf.split(b"\0", 1)
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if isinstance(msg, dict):
                self.handle(msg)

    def handle(self, msg: dict) -> None:
        if msg.get("method") != "Target.attachedToTarget":
            if "error" in msg:
                log.debug("devtools: %s", msg["error"])
            return
        params = msg.get("params") or {}
        session = params.get("sessionId")
        if not session:
            return
        kind = (params.get("targetInfo") or {}).get("type")
        try:
            if kind == "page":
                source = self._source()
                self.send("Page.enable", {}, session)  # without it, the script misses the first document
                self.send("Page.addScriptToEvaluateOnNewDocument", {"source": source}, session)
                self.pages += 1
        except OSError:
            raise  # the pipe: the app is quitting
        except Exception:  # a page without add-ons beats a window that waits for ever
            log.exception("could not register the loader")
        finally:
            if params.get("waitingForDebugger", True):
                self.send("Runtime.runIfWaitingForDebugger", {}, session)


# ---- spawning the app ---------------------------------------------------------------------------

POSIX_SPAWN_SETSID = 0x0400  # <spawn.h> on macOS
POSIX_SPAWN_CLOEXEC_DEFAULT = 0x4000


def _libc():
    return ctypes.CDLL(None, use_errno=True)


def _high(fd: int) -> int:
    """A copy above 9, so the dup2 actions below never map a descriptor onto itself."""
    import fcntl  # not on Windows, where this module is never used
    return fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10)


def spawn(argv: list[str], fds: dict[int, int], env: dict[str, str] | None = None,
          flags: int = POSIX_SPAWN_SETSID | POSIX_SPAWN_CLOEXEC_DEFAULT, disclaim: bool = True) -> int:
    """posix_spawn with the child's descriptors set to exactly `fds` (child fd -> our fd), in a new
    session, with responsibility disclaimed (macOS: the child answers for its own permissions)."""
    libc = _libc()
    attr = ctypes.c_void_p()
    actions = ctypes.c_void_p()
    libc.posix_spawnattr_init(ctypes.byref(attr))
    libc.posix_spawn_file_actions_init(ctypes.byref(actions))
    copies = []
    try:
        libc.posix_spawnattr_setflags(ctypes.byref(attr), ctypes.c_short(flags))
        set_disclaim = getattr(libc, "responsibility_spawnattrs_setdisclaim", None) if disclaim else None
        if set_disclaim is not None:
            set_disclaim(ctypes.byref(attr), ctypes.c_int(1))
        for child_fd, our_fd in sorted(fds.items()):
            copy = _high(our_fd)
            copies.append(copy)
            libc.posix_spawn_file_actions_adddup2(ctypes.byref(actions), copy, child_fd)
        args = [a.encode() for a in argv]
        c_argv = (ctypes.c_char_p * (len(args) + 1))(*args, None)
        pairs = [f"{k}={v}".encode() for k, v in (env if env is not None else os.environ).items()]
        c_env = (ctypes.c_char_p * (len(pairs) + 1))(*pairs, None)
        pid = ctypes.c_int()
        rc = libc.posix_spawn(ctypes.byref(pid), args[0], ctypes.byref(actions), ctypes.byref(attr), c_argv, c_env)
        if rc:
            raise OSError(rc, os.strerror(rc), argv[0])
        return pid.value
    finally:
        for copy in copies:
            os.close(copy)
        libc.posix_spawn_file_actions_destroy(ctypes.byref(actions))
        libc.posix_spawnattr_destroy(ctypes.byref(attr))


def responsible_pid(pid: int) -> int | None:
    """The process macOS holds responsible for `pid`'s permissions (a private but stable call)."""
    fn = getattr(_libc(), "responsibility_get_pid_responsible_for_pid", None)
    if fn is None:
        return None
    fn.restype = ctypes.c_int
    value = fn(ctypes.c_int(pid))
    return value if value > 0 else None


# ---- the keeper ---------------------------------------------------------------------------------

def state_file() -> Path:
    return config.data_dir() / "mac-launcher.json"


def read_state() -> dict | None:
    if os.name != "posix":  # signal 0 can terminate a Windows process
        return None
    try:
        data = json.loads(state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        os.kill(int(data["keeper"]), 0)
        os.kill(int(data["app_pid"]), 0)
    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        return None
    return data


def keep(app: Path, log_file: Path | None = None) -> int:
    """Start the app on the DevTools pipe and serve it until the app exits. Runs as its own process."""
    signal.signal(signal.SIGHUP, signal.SIG_IGN)  # a closed terminal must not end the app
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    to_app_r, to_app_w = os.pipe()
    from_app_r, from_app_w = os.pipe()
    out = os.open(str(log_file or os.devnull), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    null = os.open(os.devnull, os.O_RDONLY)
    try:
        pid = spawn([str(executable(app)), "--remote-debugging-pipe"],
                    {0: null, 1: out, 2: out, 3: to_app_r, 4: from_app_w})
    finally:
        for fd in (to_app_r, from_app_w, out, null):
            os.close(fd)
    log.info("started %s, pid %s", app.name, pid)
    try:
        state_file().write_text(json.dumps({"keeper": os.getpid(), "app_pid": pid, "app": str(app)}), encoding="utf-8")
    except OSError:
        pass

    def write(data: bytes) -> None:
        view = memoryview(data)
        while view:
            n = os.write(to_app_w, view)
            view = view[n:]

    injector = Injector(write, lambda: page_source(config.PORT, config.token()))
    try:
        injector.start()
        while True:
            ready, _, _ = select.select([from_app_r], [], [], 5)
            if not ready:
                if os.waitpid(pid, os.WNOHANG)[0]:
                    break
                continue
            data = os.read(from_app_r, 1 << 16)
            if not data:
                break
            injector.feed(data)
    except OSError as e:  # the app closed the pipe while we wrote: it is quitting
        log.info("pipe closed: %s", e)
    finally:
        os.close(to_app_w)
        os.close(from_app_r)
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        try:
            if json.loads(state_file().read_text(encoding="utf-8")).get("keeper") == os.getpid():
                state_file().unlink()
        except (OSError, ValueError):
            pass
    log.info("%s quit; %d page(s) served", app.name, injector.pages)
    # An update quits the app and its installer opens the new version through Launch Services,
    # without the keeper. Say so, instead of letting the add-ons vanish without a word.
    for _ in range(12):
        time.sleep(5)
        if read_state() or frontend.is_active_in_t3():
            break
        if is_running():
            notify('Open "T3 Code with daT3uzzo" to load the add-ons after a restart. '
                   'On current releases, follow the one-time setup in the View menu.')
            break
    return 0


def notify(text: str) -> None:
    script = f'display notification "{text.replace(chr(34), chr(39))}" with title "daT3uzzo"'
    subprocess.run(["osascript", "-e", script], capture_output=True, check=False)


def start_keeper(app: Path) -> int | None:
    """Start the keeper outside the caller's session (a terminal or the launcher app),
    then wait until it has started T3 Code. Returns the keeper's pid, or None."""
    log_file = config.data_dir() / "mac-launcher.log"
    with open(log_file, "ab") as out:
        proc = subprocess.Popen([sys.executable, "-m", "dat3uzzo", "keep", str(app)], cwd=str(config.PROJECT_ROOT),
                                stdin=subprocess.DEVNULL, stdout=out, stderr=out, close_fds=True,
                                start_new_session=True)
    for _ in range(40):
        time.sleep(0.25)
        state = read_state()
        if state and state.get("keeper") == proc.pid:
            return proc.pid
        if proc.poll() is not None:
            return None
    return None


# ---- the launcher app ---------------------------------------------------------------------------

def launcher_path() -> Path:
    return Path.home() / "Applications" / LAUNCHER_NAME


def launcher_script(python: str, root: str) -> str:
    """AppleScript for the launcher app: `python -m dat3uzzo launch --ask` from the project folder."""
    def quote(s: str) -> str:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return (
        "on run\n"
        "\tdo shell script \"export PATH=/opt/homebrew/bin:/usr/local/bin:$PATH && cd \""
        f" & quoted form of {quote(root)} & \" && \" & quoted form of {quote(python)}"
        " & \" -m dat3uzzo launch --ask >/dev/null 2>&1\"\n"
        "end run\n"
    )


def _our_launcher(target: Path) -> bool:
    if target.is_symlink() or not target.is_dir():
        return False
    script = target / "Contents" / "Resources" / "Scripts" / "main.scpt"
    if not script.is_file():
        return False
    result = subprocess.run(["osadecompile", str(script)], capture_output=True, text=True, timeout=10)
    return result.returncode == 0 and " -m dat3uzzo launch --ask " in result.stdout


def write_launcher(app: Path | None) -> Path:
    """~/Applications/T3 Code with daT3uzzo.app, with T3 Code's icon when the app is installed."""
    target = launcher_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or (target.exists() and not _our_launcher(target)):
        raise OSError(f"Cannot replace an unrelated app at {target}")
    script = launcher_script(sys.executable, str(config.PROJECT_ROOT))
    subprocess.run(["osacompile", "-o", str(target), "-e", script], check=True, capture_output=True)
    icon = app / "Contents" / "Resources" / "icon.icns" if app else None
    if icon and icon.exists():
        (target / "Contents" / "Resources" / "applet.icns").write_bytes(icon.read_bytes())
        subprocess.run(["touch", str(target)], check=False)  # Finder picks up the new icon
    return target


def remove_launcher() -> bool:
    import shutil
    target = launcher_path()
    if not _our_launcher(target):
        return False
    shutil.rmtree(target)
    return True


def ask(text: str, ok: str) -> bool:
    """A dialog with Cancel and `ok`. True when the person picks `ok`."""
    def quote(s: str) -> str:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    script = (f"display dialog {quote(text)} buttons {{\"Cancel\", {quote(ok)}}} default button {quote(ok)}"
              " with title \"daT3uzzo\" with icon caution")
    try:
        out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        return False
    return f"button returned:{ok}" in out.stdout


def tell(text: str) -> None:
    script = 'on run argv\n display alert "daT3uzzo" message (item 1 of argv)\nend run'
    subprocess.run(["osascript", "-e", script, text], capture_output=True, check=False)
