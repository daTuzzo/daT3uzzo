"""python -m dat3uzzo [serve|install|uninstall [--keep-cache]|status|patch|unpatch]
python -m dat3uzzo ui on|off|status       the daT3uzzo master switch
python -m dat3uzzo ui mod <id> on|off     one add-on's switch
python -m dat3uzzo allow-origin <url>     let a T3 Code page on another origin load the add-ons
python -m dat3uzzo deny-origin <url>      take that back
python -m dat3uzzo origins                the allowed origins, the userscript and the extension
python -m dat3uzzo extension              write the browser extension folder
python -m dat3uzzo frontend [build|status|disable|clean]  custom frontend folder for desktop (Windows, macOS, Linux)
python -m dat3uzzo client status|rebuild|apply|restore    client patches (debugging; the helper does it all)
python -m dat3uzzo update [--check]       check for or apply a daT3uzzo update
python -m dat3uzzo launch [app]           open T3 Code with the add-ons on macOS
python -m dat3uzzo restart                the helper itself: stop it, start it outside any process tree"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from . import audio_cache, client_patch, config, desktop, frontend, migrate, origins, patcher, ui, updater
from .tts import keys as tts_keys

STARTUP_LINK = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup/daT3uzzo.lnk"
UI_LINKS = {"off": f"{ui.NAME} off.lnk", "on": f"{ui.NAME} on.lnk"}
RELOAD_KEY = "Cmd+R" if sys.platform == "darwin" else "Ctrl+R"


def health() -> dict | None:
    try:
        with urllib.request.urlopen(f"http://{config.HOST}:{config.PORT}/health", timeout=1.5) as r:
            data = json.loads(r.read())
            return data if data.get("name") == config.APP_ID else None
    except (OSError, ValueError):
        return None


def pythonw() -> Path:
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return candidate if candidate.exists() else exe


def start_detached() -> bool:
    """Start the helper outside the caller's process tree and job object.

    A shell that T3 Code started (an agent's terminal) runs inside T3 Code's job object, and a plain
    child of it would die when T3 Code quits, just when the client patch autopilot must swap. So on
    Windows, Explorer opens the Startup shortcut, as at logon. Without the shortcut, WMI's
    Win32_Process.Create starts pythonw; WMI's provider host is its parent."""
    if os.name == "nt":
        no_window = subprocess.CREATE_NO_WINDOW
        if STARTUP_LINK.exists():
            subprocess.Popen(["explorer.exe", str(STARTUP_LINK)], creationflags=no_window)
        else:
            line = f'"{pythonw()}" -m dat3uzzo serve'
            script = ("Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments "
                      f"@{{CommandLine={_ps_quote(line)}; CurrentDirectory={_ps_quote(str(config.PROJECT_ROOT))}}}"
                      " | Out-Null")
            subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                           check=False, creationflags=no_window)
    else:
        subprocess.Popen([str(pythonw()), "-m", "dat3uzzo", "serve"], cwd=str(config.PROJECT_ROOT),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True, start_new_session=True)
    for _ in range(60):
        time.sleep(0.25)
        if health():
            return True
    return False


def stop() -> bool:
    if not health():
        return True
    try:
        urllib.request.urlopen(f"http://{config.HOST}:{config.PORT}/shutdown?token={config.token()}", timeout=2).read()
    except OSError:
        pass
    for _ in range(40):
        time.sleep(0.25)
        if not health():
            return True
    return False


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def add_autostart() -> None:
    STARTUP_LINK.parent.mkdir(parents=True, exist_ok=True)
    script = (
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({_ps_quote(str(STARTUP_LINK))});"
        f"$s.TargetPath={_ps_quote(str(pythonw()))};$s.Arguments='-m dat3uzzo serve';"
        f"$s.WorkingDirectory={_ps_quote(str(config.PROJECT_ROOT))};$s.WindowStyle=7;"
        "$s.Description='daT3uzzo helper for T3 Code add-ons';$s.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], check=True)


def remove_autostart() -> None:
    STARTUP_LINK.unlink(missing_ok=True)


def desktop_dir() -> Path:
    if os.name == "nt":  # the real Desktop folder, also when OneDrive moved it
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    return Path.home() / "Desktop"


def add_ui_shortcuts() -> list[Path]:
    """Desktop shortcuts that flip the master switch in a console window that closes after 3 s."""
    exe = Path(sys.executable).with_name("python.exe")
    exe = exe if exe.exists() else Path(sys.executable)
    links = [desktop_dir() / name for name in UI_LINKS.values()]
    script = "".join(
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({_ps_quote(str(link))});"
        f"$s.TargetPath={_ps_quote(str(exe))};$s.Arguments='-m dat3uzzo ui {word} --hold 3';"
        f"$s.WorkingDirectory={_ps_quote(str(config.PROJECT_ROOT))};$s.WindowStyle=1;"
        f"$s.Description={_ps_quote(f'Turn {ui.NAME} {word} (T3 Code add-ons), then press Ctrl+R in T3 Code')};$s.Save();"
        for word, link in zip(UI_LINKS, links)
    )
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], check=True)
    return links


def remove_ui_shortcuts() -> None:
    for name in UI_LINKS.values():
        (desktop_dir() / name).unlink(missing_ok=True)


def cmd_serve(_args) -> int:
    if health():
        return 0  # one helper per machine
    from . import server
    server.setup_logging()
    try:
        asyncio.run(server.run())
    except OSError as e:  # port taken by something else
        server.log.error("cannot listen on %s:%s: %s", config.HOST, config.PORT, e)
        return 1
    return 0


def cmd_status(_args) -> int:
    h = health()
    print(f"helper:     {'running, pid ' + str(h['pid']) if h else 'not running'} (port {config.PORT})")
    print(f"preset:     OpenAI Realtime, {config.MODEL}, T3 Code's OpenAI key (the page can choose another)")
    store = tts_keys.KeyStore()
    for provider in ("openai", "xai", "openrouter", "elevenlabs"):
        t3 = tts_keys.t3_key_state(provider)
        own = "saved" if store.has(provider) else "none"
        print(f"key {provider + ':':12}T3 Code {t3 or 'n/a'}, separate key {own}")
    saved = audio_cache.stats()
    print(f"saved audio: {saved['bytes'] / 1e6:.0f} MB of {saved['cap'] / 1e6:.0f} MB, {saved['pieces']} pieces")
    print(f"autostart:  {'yes' if STARTUP_LINK.exists() else 'no'}")
    if sys.platform == "darwin":
        from . import mac_launch
        print(f"launcher:   {mac_launch.launcher_path() if mac_launch.launcher_path().exists() else 'not installed'}")
        if mac_launch.read_state():
            print("launcher:   legacy session running with the add-ons")
        else:
            app, source = mac_launch.target()
            if app and mac_launch.legacy(app, source):
                print("launcher:   use T3 Code with daT3uzzo or run python -m dat3uzzo launch")
        from . import mac_capture
        if mac_capture.supported():
            print("capture:    " + ("app windows and system audio" if mac_capture.binary() else
                                    "displays only; run install with the Xcode command line tools"))
    if migrate.pending():
        print("migration:  parts of the first release (t3-read-aloud) are left; run install again")
    block = patcher.loader_block(config.PORT, config.token())
    for asar in desktop.find_asars():
        version = client_patch.archive_version(asar) or "unknown version"
        print(f"desktop:    {desktop.channel(asar)} {version} in {asar.parent.parent}: {desktop.state(asar, block)}")
    if not desktop.PATCH_DESKTOP:
        print(f"desktop:    {desktop.NOT_PATCHED}")
        for line in frontend.status_lines():
            print(line)
    elif frontend.read_meta() or (frontend.frontend_dir() / "index.html").is_file() or frontend.is_active_in_t3():
        for line in frontend.status_lines():
            print(line)
    allowed = origins.load()
    print(f"origins:    {len(allowed)} allowed{': ' + ', '.join(allowed) if allowed else ''}")
    for path in patcher.index_files(config.t3_home()):
        print(f"server:     {path.parent.parent.name}: {desktop.page_state(path.read_text(encoding='utf-8'), block)}")
    cur = updater.current_info()
    upd_state = updater.read_state()
    ver = f"{cur['short']} ({cur['date']})" if cur else "unknown"
    auto = "on" if upd_state["auto_update"] else "off"
    print(f"update:     {ver}, automatic updates {auto}")
    last_upd = upd_state.get("last_update")
    if isinstance(last_upd, dict) and last_upd.get("message"):
        print(f"last update: {last_upd['message']}")
    print(f"log:        {config.data_dir() / 'dat3uzzo.log'}")
    return 0


def print_ui(view: dict) -> None:
    print(f"{ui.NAME} is {'on' if view['enabled'] else 'off'}")
    for m in view["mods"]:
        state = "on" if m["on"] else "off"
        if m["on"] and not view["enabled"]:
            state = f"on, but inactive while {ui.NAME} is off"
        print(f"  {m['id']}: {state}  [{' + '.join(m['kinds'])}] {m['label']}")
    print(f"switches: {ui.state_file()}")


def cmd_ui(args) -> int:
    words = args.args
    if words in (["on"], ["off"]):
        query = {"enabled": words}
    elif len(words) == 3 and words[0] == "mod":
        query = {"mod": [words[1]], "on": [words[2]]}
    elif words in ([], ["status"]):
        query = {}
    else:
        print("usage: python -m dat3uzzo ui on|off|status, or ui mod <id> on|off", file=sys.stderr)
        return 2
    try:
        try:
            view = ui.apply_query(query)
        except ValueError as e:
            print(f"{e}. Add-ons: {', '.join(m.id for m in ui.find_mods())}", file=sys.stderr)
            return 2
        except OSError as e:
            print(f"could not save {ui.state_file()}: {e}", file=sys.stderr)
            return 1
        print_ui(view)
        if query:
            print(f"Press {RELOAD_KEY} in T3 Code.")
        return 0
    finally:
        if args.hold > 0:  # the desktop shortcuts: keep the console open long enough to read it
            print(f"This window closes in {args.hold:g} seconds.", flush=True)
            time.sleep(args.hold)


def print_origins() -> None:
    allowed = origins.load()
    print(f"Allowed origins ({len(allowed)}):" if allowed else "Allowed origins: none yet")
    for origin in allowed:
        print(f"  {origin}")
    print(f"userscript: http://127.0.0.1:{config.PORT}{origins.USERSCRIPT_PATH}"
          " (open it in a browser with Tampermonkey or Violentmonkey)")
    folder = origins.extension_dir()
    if folder.exists():
        print(f"extension:  {folder} (after a change, press Reload on it in chrome://extensions)")
    else:
        print("extension:  run `python -m dat3uzzo extension` to write it")


def cmd_origin(args) -> int:
    if len(args.args) != 1:
        print(f"usage: python -m dat3uzzo {args.command} <url>, for example https://app.t3.codes",
              file=sys.stderr)
        return 2
    change = origins.allow if args.command == "allow-origin" else origins.deny
    try:
        origin, changed = change(args.args[0])
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    except OSError as e:
        print(f"could not save {origins.state_file()}: {e}", file=sys.stderr)
        return 1
    adding = args.command == "allow-origin"
    if changed:
        print(f"{'allowed' if adding else 'removed'}: {origin}")
    else:
        print(f"no change: {origin} {'is already allowed' if adding else 'was not allowed'}")
    if changed and origins.extension_dir().exists():
        origins.write_extension(config.PORT)
    print_origins()
    if changed:
        print("The helper uses the new list at once. Update the userscript or reload the extension, then reload the page.")
    return 0


def cmd_origins(_args) -> int:
    print_origins()
    return 0


def cmd_frontend(args) -> int:
    return frontend.cmd(args.args, app_override=args.app, auto=args.auto)


def cmd_client(args) -> int:
    return client_patch.cmd(args.args, args.hold)


def _fmt_commit(info: dict | None) -> str:
    if not info:
        return "unknown"
    subj = info.get("subject") or ""
    base = f"{info.get('short', '?')} ({info.get('date', '?')})"
    return f"{base} {subj}".rstrip()


def _print_subjects(subjects: list[str], more: int = 0) -> None:
    if not subjects:
        return
    print("changes:")
    for subj in subjects:
        print(f"  - {subj}")
    if more > 0:
        word = "commit" if more == 1 else "commits"
        print(f"  - and {more} more {word}")


def cmd_update(args) -> int:
    """Check for or apply a daT3uzzo update from origin/<default branch>."""
    if args.check:
        res = updater.check()
        if not res["ok"]:
            print(f"error: {res['error']}", file=sys.stderr)
            return 1
        branch = res["branch"] or "detached HEAD"
        default_branch = res["default_branch"] or "unknown"
        print(f"branch:     {branch} (default: {default_branch})")
        print(f"current:    {_fmt_commit(res['current'])}")
        print(f"available:  {_fmt_commit(res['available'])}")
        if res["refusal_reasons"]:
            if res["update_available"]:
                word = "commit" if res["behind"] == 1 else "commits"
                print(f"status:     {res['behind']} new {word} available (cannot apply automatically)")
            else:
                print("status:     cannot apply update automatically")
            _print_subjects(res["subjects"], res.get("more_subjects", 0))
            print("reasons:")
            for reason in res["refusal_reasons"]:
                print(f"  - {reason}")
        elif res["update_available"]:
            word = "commit" if res["behind"] == 1 else "commits"
            print(f"status:     {res['behind']} new {word} available")
            _print_subjects(res["subjects"], res.get("more_subjects", 0))
        else:
            print("status:     up to date")
        return 0

    res = updater.apply(source="cli")
    status = res.get("status")
    if status == "up_to_date":
        print(res["message"])
        return 0
    if status == "refused":
        print(f"current:    {_fmt_commit(res.get('from'))}")
        if res.get("to"):
            print(f"available:  {_fmt_commit(res.get('to'))}")
        print("refused: cannot apply update", file=sys.stderr)
        for reason in res.get("refusal_reasons") or [res.get("error", "")]:
            if reason:
                print(f"  - {reason}", file=sys.stderr)
        return 1
    if status == "updated":
        old = res.get("from") or {}
        new = res.get("to") or {}
        print(f"updated:    {old.get('short', '?')} ({old.get('date', '?')}) -> "
              f"{new.get('short', '?')} ({new.get('date', '?')})")
        _print_subjects(res.get("subjects") or [], int(res.get("more_subjects") or 0))
        if res.get("deps_updated"):
            print(f"deps:       updated {', '.join(res['deps_updated'])}")
        for note in res.get("notes") or []:
            print(f"note:       {note}")
        print(f"helper:     {res.get('helper', 'restarted')}")
        print(f"Reload T3 Code ({RELOAD_KEY}) to use updated browser add-ons.")
        return 0
    print(f"error: {res.get('message', 'Update failed.')}", file=sys.stderr)
    return 1


def cmd_restart(_args) -> int:
    """Stop the helper and start it again outside the caller's process tree. T3 Code is not touched."""
    if not stop():
        print("helper: did not stop; end it in Task Manager")
        return 1
    print("helper: stopped")
    if start_detached() or (time.sleep(1.0) is None and start_detached()):
        h = health()
        print(f"helper: started, pid {h['pid'] if h else '?'}")
        return 0
    print("helper: did not start; see the log")
    return 1


def cmd_extension(_args) -> int:
    folder = origins.write_extension(config.PORT)
    print(f"extension: {folder}")
    print("Load it once: chrome://extensions (or edge://extensions), turn on Developer mode, Load unpacked, pick that folder.")
    print_origins()
    return 0


def cmd_launch(args) -> int:
    if sys.platform != "darwin" or len(args.args) > 1:
        print("macOS usage: python -m dat3uzzo launch [app]", file=sys.stderr)
        return 2
    from . import mac_launch

    def fail(text: str) -> int:
        print(text, file=sys.stderr)
        if args.ask:
            mac_launch.tell(text)
        return 1

    app, source = mac_launch.target(args.args[0] if args.args else None)
    if not app or not mac_launch.bundle_info(app):
        return fail("Cannot find the selected T3 Code app. Run python -m dat3uzzo launch <path-to-app>.")
    if not mac_launch.legacy(app, source):
        if not source:
            return fail(f"Cannot read the T3 Code client in {app}. Check the installation.")
        if frontend.read_meta().get("enabled") is False:
            return fail("Custom frontend disabled. Run python -m dat3uzzo frontend to enable it.")
        try:
            result = frontend.build(source=source)
        except (frontend.FrontendError, OSError) as exc:
            return fail(f"Cannot build the custom frontend: {exc}")
        if not health() and not start_detached():
            return fail("The helper did not start. Check dat3uzzo.log.")
        if subprocess.run(["open", str(app)], check=False).returncode:
            return fail(f"Could not open {app}.")
        if not frontend.is_active_in_t3(result.dest):
            text = "\n".join(frontend.setup_instructions(result.dest, version=result.version))
            print(text)
            if args.ask:
                mac_launch.tell(text)
        return 0

    if not health() and not start_detached():
        return fail("The helper did not start. Check dat3uzzo.log.")
    if mac_launch.read_state():
        return subprocess.run(["open", "-b", mac_launch.BUNDLE_ID], check=False).returncode
    if mac_launch.is_running():
        if not args.ask:
            return fail("Quit T3 Code (Cmd+Q), then run launch again.")
        if not mac_launch.ask("T3 Code is open. Quit it and reopen with the add-ons?", "Quit and reopen"):
            return 1
        if not mac_launch.quit_app():
            return fail("T3 Code did not quit. Quit it yourself, then open the launcher again.")
    keeper = mac_launch.start_keeper(app)
    if keeper is None:
        return fail(f"T3 Code did not start. See {config.data_dir() / 'mac-launcher.log'}.")
    print(f"T3 Code {mac_launch.version(app)} started with the add-ons (keeper pid {keeper}).")
    return 0


def cmd_keep(args) -> int:
    if sys.platform != "darwin" or len(args.args) != 1:
        return 2
    import logging
    from . import mac_launch
    app, source = mac_launch.target(args.args[0])
    if not app or not mac_launch.bundle_info(app) or not mac_launch.legacy(app, source):
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return mac_launch.keep(app)


def cmd_patch(_args) -> int:
    block = patcher.loader_block(config.PORT, config.token())
    for asar in desktop.find_asars():
        print(f"desktop {asar.parent.parent.name}: {desktop.patch_asar(asar, block)}")
    if frontend.should_watch():
        try:
            res = frontend.sync_if_enabled(block)
            if res.outcome != "skipped":
                print(f"frontend {res.version or 'unknown'}: {res.outcome} ({res.dest})")
        except frontend.FrontendError as e:
            print(f"frontend: {e}", file=sys.stderr)
    for version, outcome in patcher.patch_all(config.t3_home(), block).items():
        print(f"server {version}: {outcome}")
    return 0


def cmd_unpatch(_args) -> int:
    for asar in desktop.find_asars():
        print(f"desktop {asar.parent.parent.name}: {desktop.unpatch_asar(asar)}")
    for version, outcome in patcher.unpatch_all(config.t3_home()).items():
        print(f"server {version}: {outcome}")
    return 0


def cmd_install(args) -> int:
    try:
        kept = migrate.run()  # first: it moves the old token, which the patch step reads
    except (migrate.MigrationFailed, OSError) as e:
        print(f"migration: stopped: {e}", file=sys.stderr)
        return 1
    cmd_patch(args)
    legacy = False
    if sys.platform == "darwin":
        from . import mac_launch
        app, source = mac_launch.target()
        if app and mac_launch.bundle_info(app):
            legacy = mac_launch.legacy(app, source)
        try:
            print(f"launcher:  {mac_launch.write_launcher(app)}")
        except (OSError, subprocess.SubprocessError) as e:
            print(f"launcher: {e}. Use python -m dat3uzzo launch instead.", file=sys.stderr)
        from . import mac_capture
        if mac_capture.supported():
            if not mac_capture.binary():
                print("capture:   building app window and system audio capture (under a minute)", flush=True)
            if mac_capture.build():
                print("capture:   app windows and system audio ready")
            elif mac_capture.last_error:
                print(f"capture:   displays only. The build failed: {mac_capture.last_error}")
            else:
                print("capture:   displays only. For app windows and system audio, install the Xcode "
                      "command line tools (xcode-select --install) and run install again.")
    if os.name == "nt":
        add_autostart()
        print(f"autostart: {STARTUP_LINK}")
        for link in add_ui_shortcuts():
            print(f"shortcut:  {link}")
    else:  # the Startup folder and .lnk shortcuts are Windows only
        print("autostart: Windows only. Start the helper at login with: python -m dat3uzzo serve")
        if legacy:
            print("This release needs the launcher. Open T3 Code with daT3uzzo in ~/Applications.")
        elif frontend.read_meta().get("enabled") is not False:
            try:
                res = frontend.build()
                print(f"frontend:  {res.dest} ({res.outcome}, {res.version or 'unknown version'})")
                for line in frontend.setup_instructions(res.dest, active=frontend.is_active_in_t3(res.dest),
                                                        version=res.version):
                    print(line)
            except frontend.FrontendError as e:
                print(f"frontend:  {e}")
    if health():
        print("helper: already running")
    elif start_detached():
        print("helper: started")
    else:
        print("helper: did not start; see the log")
        return 1
    if not legacy:
        print(f"Reload T3 Code ({RELOAD_KEY}) once to load the add-ons.")
    if kept:
        print(f"migration: {len(kept)} old entries stayed in {migrate.old_dir()}; see the lines above")
    return 0


def cmd_uninstall(args) -> int:
    from . import phone
    try:
        phone.disable()
    except (OSError, subprocess.SubprocessError, KeyError, ValueError):
        print("Phone routing could not be restored. The helper is still installed.", file=sys.stderr)
        return 1
    try:
        migrate.run()  # an old helper, its state and its shortcut go too
    except (migrate.MigrationFailed, OSError) as e:
        print(f"migration: stopped: {e}", file=sys.stderr)
        return 1
    print("helper: " + ("stopped" if stop() else "still running; end it in Task Manager"))
    # Stopped first, so its autopilot cannot swap the patch back in. A refusal leaves everything else
    # installed, and a second run finishes the job.
    if not client_patch.restore_for_uninstall():
        return 1
    if os.name == "nt":
        remove_autostart()
        print("autostart: removed")
        remove_ui_shortcuts()
        print(f"shortcuts: removed {', '.join(UI_LINKS.values())}")
    if sys.platform == "darwin":
        from . import mac_launch
        if mac_launch.remove_launcher():
            print("launcher: removed")
    cmd_unpatch(args)
    if frontend.read_meta() or frontend.frontend_dir().exists():
        was_active = frontend.is_active_in_t3()
        frontend.disable(remove_files=True)
        print(f"frontend: removed {frontend.frontend_dir()}")
        if was_active:
            print("In T3 Code, open View > Restore Bundled Frontend to return to the built-in page.")
    remove_cache(args.keep_cache)
    print(f"Reload T3 Code ({RELOAD_KEY}) to drop the buttons.")
    return 0


def remove_cache(keep: bool) -> None:
    """Saved audio goes only when the person agrees: --keep-cache keeps it, a console asks, and a run
    with no console keeps it."""
    folder = config.data_dir() / "cache"
    if not folder.exists():
        return
    size = audio_cache.stats()["bytes"]
    if keep:
        print(f"saved audio: kept ({size / 1e6:.0f} MB in {folder})")
        return
    answer = ""
    if sys.stdin and sys.stdin.isatty():
        answer = input(f"Delete the saved audio ({size / 1e6:.0f} MB in {folder})? [y/N] ").strip().lower()
    if answer in ("y", "yes"):
        audio_cache.delete_all()
        print("saved audio: deleted")
    else:
        print(f"saved audio: kept ({folder})")


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m dat3uzzo")
    ap.add_argument("command", nargs="?", default="serve",
                    choices=["serve", "install", "uninstall", "status", "patch", "unpatch", "ui",
                             "allow-origin", "deny-origin", "origins", "extension", "frontend", "client", "update",
                             "restart", "launch", "keep"])
    ap.add_argument("args", nargs="*", help="for ui: on, off, status, or mod <id> on|off; "
                                            "for allow-origin and deny-origin: the page's URL; "
                                            "for frontend: build, status, disable or clean; "
                                            "for client: status, rebuild, apply or restore")
    ap.add_argument("--app", default=None, help="for frontend: path to T3 Code app, AppImage or server.asar")
    ap.add_argument("--auto", action="store_true", help="for frontend: clear a saved --app path and auto-detect")
    ap.add_argument("--hold", type=float, default=0, help=argparse.SUPPRESS)
    ap.add_argument("--keep-cache", action="store_true", help="for uninstall: keep the saved audio")
    ap.add_argument("--check", action="store_true", help="for update: check for updates without applying")
    ap.add_argument("--ask", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.ask and args.command != "launch":
        ap.error("--ask is only used with launch")
    if args.check and args.command != "update":
        ap.error("--check is only used with update")
    if args.args and args.command not in ("ui", "allow-origin", "deny-origin", "frontend", "client", "launch", "keep"):
        ap.error(f"{args.command} takes no arguments")
    if (args.app is not None or args.auto) and args.command != "frontend":
        ap.error("--app and --auto are for the frontend command only")
    if args.app is not None and args.auto:
        ap.error("choose either --app or --auto, not both")
    if args.command not in ("install", "uninstall") and migrate.first_run():
        # Any other command would create new state files (a token, client-patches.json) that the
        # migration would then keep instead of the old ones.
        print(f"The first release's state is in {migrate.old_dir()}. Run `python -m dat3uzzo install` "
              "first: it moves it.", file=sys.stderr)
        return 1
    return {
        "serve": cmd_serve, "install": cmd_install, "uninstall": cmd_uninstall,
        "status": cmd_status, "patch": cmd_patch, "unpatch": cmd_unpatch, "ui": cmd_ui,
        "allow-origin": cmd_origin, "deny-origin": cmd_origin, "origins": cmd_origins,
        "extension": cmd_extension, "frontend": cmd_frontend, "client": cmd_client, "update": cmd_update,
        "restart": cmd_restart, "launch": cmd_launch, "keep": cmd_keep,
    }[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
