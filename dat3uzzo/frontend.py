"""Build and maintain a custom frontend folder for T3 Code desktop (Windows, macOS and Linux).

T3 Code desktop (since View > Use Custom Frontend...) can serve its UI from a local folder at
t3code://app, watching index.html and reloading when it changes. That lets daT3uzzo load its
add-ons on macOS and Linux without breaking code signatures, AppImages or root-owned deb packages,
and also works as an opt-in alternative to in-place server.asar patching on Windows.

How it works:
- Finds the installed T3 Code desktop app archive (resources/server.asar on Windows,
  resources/app.asar on macOS and Linux, or a Linux AppImage).
- Extracts apps/server/dist/client/ (including any asar.unpacked files, such as fonts on macOS)
  into <data_dir>/custom-frontend/ and adds the same loader block patcher.py writes.
- Never writes T3 Code's desktop-settings.json: the user approves the folder once through T3 Code's
  own View > Use Custom Frontend... dialog ("Trust and Use").
- Keeps the folder matched to the installed T3 Code version: when T3 updates, the helper rebuilds
  the folder and replaces index.html last so T3 Code reloads cleanly.
- Reading ui.json on every /dat3uzzo.js request means every off switch still disables the add-ons,
  and View > Restore Bundled Frontend in T3 Code's native menu is always available as a fallback.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Mapping

from . import config, desktop, patcher

CLIENT_PARTS = ("apps", "server", "dist", "client")
CLIENT_PREFIX = "/".join(CLIENT_PARTS) + "/"
CLIENT_INDEX = CLIENT_PREFIX + "index.html"
FRONTEND_DIR_NAME = "custom-frontend"
META_FILE_NAME = "custom-frontend.json"
APP_ENV = "DAT3UZZO_T3_APP"
T3_PACKAGE_NAMES = frozenset({"t3code", "t3code-server", "@t3tools/desktop"})
SQUASHFS_MAGIC = b"hsqs"
log = logging.getLogger("dat3uzzo.frontend")


class FrontendError(Exception):
    """Building or locating the T3 Code desktop client failed."""


@dataclass(frozen=True)
class AppSource:
    path: Path
    kind: str  # "asar", "appimage", or "dir"
    channel: str  # "Nightly" or "Stable"
    version: str | None
    label: str


@dataclass(frozen=True)
class BuildResult:
    outcome: str  # "built", "current", "skipped"
    dest: Path
    source: AppSource | None = None
    version: str | None = None
    files: int = 0
    reason: str = ""


def frontend_dir() -> Path:
    """Stable, non-symlink folder that T3 Code loads as a custom frontend."""
    return config.data_dir() / FRONTEND_DIR_NAME


def meta_file() -> Path:
    return config.data_dir() / META_FILE_NAME


def read_meta(path: Path | None = None) -> dict:
    try:
        data = json.loads((path or meta_file()).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_meta(data: dict, path: Path | None = None) -> None:
    target = path or meta_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    try:
        for attempt in range(10):
            try:
                os.replace(tmp, target)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.05)
    finally:
        tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------- read-only T3 settings check

def desktop_settings_file(t3_home: Path | None = None) -> Path:
    """Where T3 Code stores desktop-settings.json. Read-only: daT3uzzo never writes this file."""
    return (t3_home or config.t3_home()) / "userdata" / "desktop-settings.json"


def t3_custom_frontend(t3_home: Path | None = None) -> dict | None:
    """Read T3 Code's saved customFrontend choice without ever modifying desktop-settings.json."""
    try:
        data = json.loads(desktop_settings_file(t3_home).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    cf = data.get("customFrontend") if isinstance(data, dict) else None
    return cf if isinstance(cf, dict) else None


def _same_path(a: Path, b: Path) -> bool:
    try:
        ra, rb = str(a.resolve()), str(b.resolve())
    except OSError:
        ra, rb = str(a), str(b)
    if os.name == "nt":
        return ra.casefold() == rb.casefold()
    return ra == rb


def is_active_in_t3(dest: Path | None = None, t3_home: Path | None = None) -> bool:
    """True when T3 Code's desktop-settings.json already points at our custom frontend folder."""
    cf = t3_custom_frontend(t3_home)
    directory = cf.get("directory") if cf else None
    if not isinstance(directory, str) or not directory.strip():
        return False
    return _same_path(Path(directory), dest or frontend_dir())


# ---------------------------------------------------------------- ASAR reading

_HEADERS: dict[Path, tuple[tuple[int, int, int, int], tuple[dict, int]]] = {}  # the watcher asks every 2 s


def read_asar_header(asar: Path) -> tuple[dict, int]:
    """Return (header_json, data_base_offset), cached until the archive changes or is replaced."""
    try:
        with asar.open("rb") as f:
            st = os.fstat(f.fileno())
            # An updater can replace the archive while preserving its size and timestamp.
            key = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
            cached = _HEADERS.get(asar)
            if cached and cached[0] == key:
                return cached[1]
            head = f.read(16)
            if len(head) < 16:
                raise FrontendError(f"archive is too short: {asar}")
            header_size = struct.unpack("<I", head[4:8])[0]
            json_len = struct.unpack("<I", head[12:16])[0]
            raw = f.read(json_len)
            if len(raw) < json_len:
                raise FrontendError(f"truncated archive header: {asar}")
            header = json.loads(raw.decode("utf-8"))
    except FrontendError:
        raise
    except (OSError, ValueError, struct.error, UnicodeDecodeError) as e:
        raise FrontendError(f"cannot read archive {asar}: {e}") from None
    if not isinstance(header, dict) or not isinstance(header.get("files"), dict):
        raise FrontendError(f"invalid archive header: {asar}")
    if len(_HEADERS) >= 8:
        _HEADERS.clear()
    _HEADERS[asar] = key, (header, 8 + header_size)
    return header, 8 + header_size


def _walk_node(header: dict, parts: Iterable[str]) -> dict | None:
    node: dict | None = header
    for part in parts:
        if not isinstance(node, dict):
            return None
        files = node.get("files")
        if not isinstance(files, dict):
            return None
        node = files.get(part)
    return node if isinstance(node, dict) else None


def asar_has_client(asar: Path) -> bool:
    try:
        header, _ = read_asar_header(asar)
    except FrontendError:
        return False
    node = _walk_node(header, (*CLIENT_PARTS, "index.html"))
    return isinstance(node, dict) and "files" not in node


def _read_asar_entry(asar: Path, f, base: int, header: dict, rel_parts: tuple[str, ...],
                     node: dict, seen_links: set[tuple[str, ...]] | None = None) -> bytes:
    if "link" in node:
        link_target = str(node["link"]).replace("\\", "/").strip("/")
        target_parts = tuple(p for p in link_target.split("/") if p)
        if not target_parts or any(p in (".", "..") for p in target_parts):
            raise FrontendError(f"unsafe link inside archive: {node['link']!r}")
        if target_parts[:len(CLIENT_PARTS)] != CLIENT_PARTS:
            raise FrontendError(f"client link escapes client folder: {node['link']!r}")
        seen = set(seen_links or ())
        if rel_parts in seen:
            raise FrontendError(f"circular link inside archive: {'/'.join(rel_parts)}")
        seen.add(rel_parts)
        target_node = _walk_node(header, target_parts)
        if not isinstance(target_node, dict) or "files" in target_node:
            raise FrontendError(f"broken link inside archive: {node['link']!r}")
        return _read_asar_entry(asar, f, base, header, target_parts, target_node, seen)
    if node.get("unpacked"):
        unpacked = asar.with_name(asar.name + ".unpacked").joinpath(*rel_parts)
        try:
            return unpacked.read_bytes()
        except OSError as e:
            raise FrontendError(f"missing unpacked client file {unpacked}: {e}") from None
    try:
        offset = int(node["offset"])
        size = int(node["size"])
    except (KeyError, TypeError, ValueError) as e:
        raise FrontendError(f"invalid archive entry for {'/'.join(rel_parts)}: {e}") from None
    f.seek(base + offset)
    data = f.read(size)
    if len(data) != size:
        raise FrontendError(f"truncated archive entry for {'/'.join(rel_parts)}")
    return data


def read_asar_package(asar: Path) -> dict:
    try:
        header, base = read_asar_header(asar)
        node = _walk_node(header, ("package.json",))
        if not isinstance(node, dict) or "files" in node:
            return {}
        with asar.open("rb") as f:
            raw = _read_asar_entry(asar, f, base, header, ("package.json",), node)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except (FrontendError, OSError, ValueError, UnicodeDecodeError):
        return {}


def asar_version(asar: Path) -> str | None:
    version = read_asar_package(asar).get("version")
    return version if isinstance(version, str) and version.strip() else None


def _collect_client_entries(node: dict, prefix: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], dict]]:
    out: list[tuple[tuple[str, ...], dict]] = []
    files = node.get("files")
    if not isinstance(files, dict):
        return out
    for name in sorted(files):
        if not name or name in (".", "..") or "/" in name or "\\" in name or "\0" in name:
            raise FrontendError(f"unsafe file name inside archive: {name!r}")
        child = files[name]
        if not isinstance(child, dict):
            continue
        rel = (*prefix, name)
        if "files" in child:
            out.extend(_collect_client_entries(child, rel))
        else:
            out.append((rel, child))
    return out


def _client_has_unpacked(header: dict) -> bool:
    client = _walk_node(header, CLIENT_PARTS)
    if not client:
        return False
    return any(bool(node.get("unpacked")) for _, node in _collect_client_entries(client))


# ---------------------------------------------------------------- AppImage extraction

def _elf_squashfs_offset(path: Path) -> int | None:
    """Standard Type 2 AppImage offset: end of the ELF section header table, verified by 'hsqs'."""
    try:
        with path.open("rb") as f:
            ident = f.read(64)
            if len(ident) < 52 or ident[:4] != b"\x7fELF":
                return None
            ei_class = ident[4]
            endian = "<" if ident[5] == 1 else ">" if ident[5] == 2 else ""
            if not endian:
                return None
            if ei_class == 2 and len(ident) >= 64:  # 64-bit ELF
                e_shoff = struct.unpack(endian + "Q", ident[40:48])[0]
                e_shentsize, e_shnum = struct.unpack(endian + "HH", ident[58:62])
            elif ei_class == 1:  # 32-bit ELF
                e_shoff = struct.unpack(endian + "I", ident[32:36])[0]
                e_shentsize, e_shnum = struct.unpack(endian + "HH", ident[46:50])
            else:
                return None
            offset = e_shoff + e_shentsize * e_shnum
            if offset <= 0:
                return None
            f.seek(offset)
            if f.read(4) == SQUASHFS_MAGIC:
                return offset
    except OSError:
        return None
    return None


def _find_extracted_asar(root: Path) -> Path | None:
    for rel in ("resources/server.asar", "resources/app.asar"):
        candidate = root / Path(*rel.split("/"))
        if candidate.is_file() and asar_has_client(candidate):
            return candidate
    return None


def extract_asar_from_appimage(appimage: Path, work_dir: Path) -> Path:
    """Extract resources/app.asar (or server.asar) from a Linux AppImage into work_dir."""
    squash_root = work_dir / "squashfs-root"
    # Discovery runs unattended. Treat an AppImage as data, even when it is executable.
    errors: list[str] = []
    unsquashfs = shutil.which("unsquashfs")
    offset = _elf_squashfs_offset(appimage)
    if unsquashfs and offset is not None:
        try:
            proc = subprocess.run(
                [unsquashfs, "-no-progress", "-f", "-o", str(offset), "-d", str(squash_root),
                 str(appimage), "resources/app.asar", "resources/server.asar"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            found = _find_extracted_asar(squash_root)
            if found:
                if _client_has_unpacked(read_asar_header(found)[0]):
                    subprocess.run(
                        [unsquashfs, "-no-progress", "-f", "-o", str(offset), "-d", str(squash_root),
                         str(appimage), f"resources/{found.name}.unpacked"],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        timeout=60,
                        check=False,
                    )
                return found
            if proc.returncode != 0:
                errors.append(f"unsquashfs exited {proc.returncode}")
        except (OSError, subprocess.SubprocessError) as e:
            errors.append(f"unsquashfs: {e}")

    detail = "; ".join(errors) if errors else "open T3 Code first or install squashfs-tools (unsquashfs)"
    raise FrontendError(f"could not read client files from AppImage {appimage}: {detail}")


# ---------------------------------------------------------------- per-OS discovery

_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)")
_APPIMAGE_SUFFIX_RE = re.compile(r"(?:-(?:x64|arm64|amd64|aarch64|universal))?\.appimage$", re.I)


def _version_from_name(name: str) -> str | None:
    cleaned = _APPIMAGE_SUFFIX_RE.sub("", name)
    m = _VERSION_RE.search(cleaned)
    return m.group(1) if m else None


def _channel_for(path: Path, version: str | None = None) -> str:
    if version and "-nightly" in version.lower():
        return "Nightly"
    text = str(path).lower()
    if "nightly" in text:
        return "Nightly"
    parent = path.parent.parent if path.parent.name.lower() == "resources" else path.parent
    try:
        if any("(nightly)" in p.name.lower() for p in parent.glob("T3 Code*.exe")):
            return "Nightly"
    except OSError:
        pass
    return "Stable"


def _label_for_asar(asar: Path) -> str:
    # /Applications/T3 Code (Nightly).app/Contents/Resources/app.asar -> .../T3 Code (Nightly).app
    res = asar.parent
    if res.name == "Resources" and res.parent.name == "Contents" and res.parent.parent.name.endswith(".app"):
        return str(res.parent.parent)
    if res.name.lower() == "resources":
        return str(res.parent)
    return str(asar)


def _asar_in_resources(resources_dir: Path) -> Path | None:
    for name in ("server.asar", "app.asar"):
        candidate = resources_dir / name
        if candidate.is_file() and asar_has_client(candidate):
            return candidate
    return None


def resolve_source(raw_path: Path | str) -> AppSource | None:
    """Resolve an explicit path (app bundle, install dir, resources dir, asar, AppImage or client dir)."""
    path = Path(raw_path).expanduser()
    if not path.exists():
        return None
    if path.is_file():
        lower = path.name.lower()
        if lower.endswith(".asar"):
            if not asar_has_client(path):
                return None
            ver = asar_version(path)
            return AppSource(path, "asar", _channel_for(path, ver), ver, _label_for_asar(path))
        if lower.endswith(".appimage"):
            ver = _version_from_name(path.name)
            return AppSource(path, "appimage", _channel_for(path, ver), ver, str(path))
        return None

    # Directory candidates: resources dir itself, install dir, macOS .app bundle, or extracted client dir.
    for res in (path, path / "resources", path / "Contents" / "Resources"):
        if res.is_dir():
            asar = _asar_in_resources(res)
            if asar:
                ver = asar_version(asar)
                return AppSource(asar, "asar", _channel_for(asar, ver), ver, _label_for_asar(asar))

    for client in (path, path / "client"):
        if (client / "index.html").is_file():
            ver = _version_from_name(path.name) or _version_from_name(client.parent.name)
            return AppSource(client, "dir", _channel_for(client, ver), ver, str(client))
    return None


def _mtime_key(source: AppSource) -> int:
    try:
        return source.path.stat().st_mtime_ns
    except OSError:
        return 0


def _is_t3_mount_asar(mount_dir: Path, asar: Path) -> bool:
    try:
        if mount_dir.is_symlink() or not asar.resolve().is_relative_to(mount_dir.resolve()):
            return False
        if hasattr(os, "getuid") and mount_dir.stat().st_uid != os.getuid():
            return False
    except OSError:
        return False
    pkg = read_asar_package(asar)
    return pkg.get("name") in T3_PACKAGE_NAMES


def find_sources(
    *,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    override: Path | str | None = None,
    use_saved_override: bool = True,
    meta_path: Path | None = None,
    mac_roots: Iterable[Path] | None = None,
    linux_opt_roots: Iterable[Path] | None = None,
    linux_mount_root: Path | None = None,
    linux_appimage_dirs: Iterable[Path] | None = None,
) -> list[AppSource]:
    """Find installed T3 Code desktop apps on this OS, ordered from highest to lowest priority."""
    plat = platform if platform is not None else sys.platform
    environ = env if env is not None else os.environ
    user_home = home if home is not None else Path.home()

    found: list[AppSource] = []
    seen: set[str] = set()

    def add(src: AppSource | None) -> None:
        if src is None:
            return
        try:
            key = str(src.path.resolve())
        except OSError:
            key = str(src.path)
        if plat == "win32":
            key = key.casefold()
        if key not in seen:
            seen.add(key)
            found.append(src)

    # 0. Explicit override: argument, env var, or saved in custom-frontend.json.
    saved_override = read_meta(meta_path).get("source_override") if use_saved_override else None
    selected = override or environ.get(APP_ENV, "").strip() or saved_override
    if selected:
        # If a selected app is temporarily absent, keep its last build instead of switching apps.
        add(resolve_source(selected))
        return found

    if plat == "win32":
        local_app = environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            programs = Path(local_app) / "Programs"
            candidates: list[AppSource] = []
            if programs.is_dir():
                for app_dir in sorted(programs.iterdir()):
                    if not app_dir.is_dir():
                        continue
                    try:
                        has_exe = any(app_dir.glob("T3 Code*.exe"))
                    except OSError:
                        has_exe = False
                    if not has_exe:
                        continue
                    asar = _asar_in_resources(app_dir / "resources")
                    if asar:
                        ver = asar_version(asar)
                        candidates.append(AppSource(asar, "asar", _channel_for(asar, ver), ver, str(app_dir)))
            for src in sorted(candidates, key=_mtime_key, reverse=True):
                add(src)

    elif plat == "darwin":
        roots = list(mac_roots) if mac_roots is not None else [Path("/Applications"), user_home / "Applications"]
        candidates = []
        for root in roots:
            if not root.is_dir():
                continue
            try:
                bundles = sorted(root.glob("T3 Code*.app"))
            except OSError:
                continue
            for bundle in bundles:
                asar = _asar_in_resources(bundle / "Contents" / "Resources")
                if asar:
                    ver = asar_version(asar)
                    candidates.append(AppSource(asar, "asar", _channel_for(asar, ver), ver, str(bundle)))
        for src in sorted(candidates, key=_mtime_key, reverse=True):
            add(src)

    elif plat.startswith("linux"):
        # Tier 1: deb / system installs under /opt and /usr/lib.
        opt_roots = list(linux_opt_roots) if linux_opt_roots is not None else [
            Path("/opt"), Path("/usr/lib"), Path("/usr/local/lib"),
        ]
        installed: list[AppSource] = []
        for root in opt_roots:
            if not root.is_dir():
                continue
            for pattern in ("T3 Code*", "t3code*"):
                try:
                    dirs = sorted(root.glob(pattern))
                except OSError:
                    continue
                for app_dir in dirs:
                    if not app_dir.is_dir():
                        continue
                    asar = _asar_in_resources(app_dir / "resources")
                    if asar:
                        ver = asar_version(asar)
                        installed.append(AppSource(asar, "asar", _channel_for(asar, ver), ver, str(app_dir)))
        for src in sorted(installed, key=_mtime_key, reverse=True):
            add(src)

        # Tier 2: running AppImage FUSE mounts in /tmp/.mount_*.
        mount_root = linux_mount_root if linux_mount_root is not None else Path("/tmp")
        mounted: list[AppSource] = []
        if mount_root.is_dir():
            try:
                mounts = sorted(mount_root.glob(".mount_*"))
            except OSError:
                mounts = []
            for mdir in mounts:
                if not mdir.is_dir() or (linux_mount_root is None and not mdir.is_mount()):
                    continue
                asar = _asar_in_resources(mdir / "resources")
                if asar and _is_t3_mount_asar(mdir, asar):
                    ver = asar_version(asar)
                    mounted.append(AppSource(asar, "asar", _channel_for(asar, ver), ver, f"AppImage ({mdir.name})"))
        for src in sorted(mounted, key=_mtime_key, reverse=True):
            add(src)

        # Tier 3: .AppImage files on disk (for when T3 Code is not running).
        appimage_dirs = list(linux_appimage_dirs) if linux_appimage_dirs is not None else [
            user_home / "Applications", user_home / ".local" / "bin",
        ]
        images: list[AppSource] = []
        for folder in appimage_dirs:
            if not folder.is_dir():
                continue
            try:
                entries = list(folder.iterdir())
            except OSError:
                continue
            for item in entries:
                if not item.is_file():
                    continue
                low = item.name.lower()
                if low.endswith(".appimage") and ("t3-code" in low or "t3 code" in low or "t3code" in low):
                    ver = _version_from_name(item.name)
                    images.append(AppSource(item, "appimage", _channel_for(item, ver), ver, str(item)))
        for src in sorted(images, key=_mtime_key, reverse=True):
            add(src)

    return found


# ---------------------------------------------------------------- building & syncing

def _patch_index_html(raw: bytes, block: str, recorded_sha: str = "") -> bytes:
    """Insert the loader block cleanly into index.html, starting from a backup if server.asar was patched."""
    source_bytes = raw
    if recorded_sha:
        backup = desktop.backup_path(recorded_sha)
        try:
            if backup.is_file():
                candidate = backup.read_bytes()
                if hashlib.sha256(candidate).hexdigest() == recorded_sha:
                    source_bytes = candidate
        except OSError:
            pass
    try:
        html = source_bytes.decode("utf-8")
    except UnicodeDecodeError as e:
        raise FrontendError(f"client index.html is not valid UTF-8: {e}") from None
    if patcher.has_block(html):
        # Remove any existing block plus in-place padding spaces from desktop.py before adding the clean block.
        html = desktop.ROOM_RE.sub("", html)
    new = patcher.patched_text(html, block)
    if new is None:
        raise FrontendError("client index.html has no </head> tag")
    return new.encode("utf-8")


def _stage_from_asar(asar: Path, staging: Path, block: str) -> tuple[str | None, int]:
    header, base = read_asar_header(asar)
    client = _walk_node(header, CLIENT_PARTS)
    if not client:
        raise FrontendError(f"archive has no {CLIENT_PREFIX}: {asar}")
    items = _collect_client_entries(client)
    if not any(rel == ("index.html",) for rel, _ in items):
        raise FrontendError(f"archive has no {CLIENT_INDEX}: {asar}")
    version = asar_version(asar)
    count = 0
    with asar.open("rb") as f:
        for rel, node in items:
            full_rel = (*CLIENT_PARTS, *rel)
            data = _read_asar_entry(asar, f, base, header, full_rel, node)
            if rel == ("index.html",):
                recorded = (node.get("integrity") or {}).get("hash", "")
                data = _patch_index_html(data, block, recorded_sha=recorded)
            out = staging.joinpath(*rel)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            count += 1
    return version, count


def _stage_from_dir(src_dir: Path, staging: Path, block: str) -> tuple[str | None, int]:
    if not (src_dir / "index.html").is_file():
        raise FrontendError(f"client folder has no index.html: {src_dir}")
    count = 0
    root_resolved = src_dir.resolve()
    for path in sorted(src_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(src_dir)
        # Never copy symlinks that escape the source directory.
        try:
            resolved = path.resolve()
            resolved.relative_to(root_resolved)
        except (OSError, ValueError):
            raise FrontendError(f"client file escapes source folder: {rel}") from None
        data = path.read_bytes()
        if rel.as_posix() == "index.html":
            data = _patch_index_html(data, block)
        out = staging / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        count += 1
    return _version_from_name(src_dir.name) or _version_from_name(src_dir.parent.name), count


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_bytes(data)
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


def _sync_staging_to_dest(staging: Path, dest: Path) -> None:
    """Update dest in place while keeping its directory inode intact, replacing index.html last.

    T3 Code watches dest/index.html's mtime and size to reload the window. Keeping dest itself in
    place avoids Windows watcher directory-lock errors, and replacing index.html last ensures every
    referenced JS/CSS asset is on disk before T3 reloads.
    """
    dest.mkdir(parents=True, exist_ok=True)
    staged_files = {p.relative_to(staging): p for p in staging.rglob("*") if p.is_file()}
    index_rel = Path("index.html")
    if index_rel not in staged_files:
        raise FrontendError("staged custom frontend is missing index.html")

    # 1. Write all non-index files first; skip files already identical on disk.
    for rel, src in sorted(staged_files.items()):
        if rel == index_rel:
            continue
        target = dest / rel
        data = src.read_bytes()
        try:
            if target.is_file() and target.stat().st_size == len(data) and target.read_bytes() == data:
                continue
        except OSError:
            pass
        _write_bytes_atomic(target, data)

    # 2. Replace index.html last so T3 Code reloads only after every asset is ready.
    dest_index = dest / index_rel
    old_sig = None
    try:
        st = dest_index.stat()
        old_sig = (int(st.st_mtime * 1000), st.st_size)
    except OSError:
        pass
    _write_bytes_atomic(dest_index, staged_files[index_rel].read_bytes())
    try:
        st = dest_index.stat()
        new_sig = (int(st.st_mtime * 1000), st.st_size)
        if old_sig is not None and new_sig == old_sig:
            # Ensure DesktopCustomFrontend's mtime:size check sees the rebuild even within the same ms.
            bump = st.st_mtime + 1.0
            os.utime(dest_index, (bump, bump))
    except OSError:
        pass

    # 3. Remove stale files and empty directories left over from earlier T3 Code versions.
    wanted = set(staged_files)
    for existing in sorted(dest.rglob("*"), reverse=True):
        rel = existing.relative_to(dest)
        if existing.is_file() or existing.is_symlink():
            if rel not in wanted:
                try:
                    existing.unlink()
                except OSError:
                    pass
        elif existing.is_dir():
            try:
                existing.rmdir()  # succeeds only when empty
            except OSError:
                pass


def _source_stat(source: AppSource) -> tuple[int, int]:
    target = source.path / "index.html" if source.kind == "dir" else source.path
    st = target.stat()
    return st.st_mtime_ns, st.st_size


def _block_sha(block: str) -> str:
    return hashlib.sha256(block.encode("utf-8")).hexdigest()


def needs_rebuild(source: AppSource, block: str, dest: Path | None = None, meta: dict | None = None) -> bool:
    """True when the built custom frontend folder is missing, outdated or has a different loader block."""
    dest = dest or frontend_dir()
    meta = read_meta() if meta is None else meta
    if not (dest / "index.html").is_file():
        return True
    if not meta:
        return True
    if meta.get("loader_sha256") != _block_sha(block):
        return True
    if meta.get("source_path") != str(source.path) or meta.get("source_kind") != source.kind:
        return True
    try:
        mtime_ns, size = _source_stat(source)
    except OSError:
        return True
    if meta.get("source_mtime_ns") != mtime_ns or meta.get("source_size") != size:
        return True
    if source.version and meta.get("version") != source.version:
        return True
    return False


def build(
    *,
    source: AppSource | None = None,
    block: str | None = None,
    dest: Path | None = None,
    meta_path: Path | None = None,
    set_override: str | None = None,
    clear_override: bool = False,
    force: bool = False,
    finder: Callable[[], list[AppSource]] | None = None,
) -> BuildResult:
    """Extract the installed T3 Code client, add the loader block, and sync to custom-frontend/."""
    dest = dest or frontend_dir()
    block = block if block is not None else patcher.loader_block(config.PORT, config.token())
    meta = read_meta(meta_path)
    if clear_override:
        meta.pop("source_override", None)
    elif set_override is not None:
        meta["source_override"] = set_override

    if source is None:
        if set_override:
            source = resolve_source(set_override)
            if source is None:
                raise FrontendError(f"no T3 Code client found at {set_override}")
        else:
            sources = finder() if finder is not None else find_sources(
                use_saved_override=not clear_override, meta_path=meta_path
            )
            if not sources:
                raise FrontendError(
                    "no installed T3 Code desktop app found; pass --app <path> to point at the app, "
                    "AppImage or resources/server.asar"
                )
            source = sources[0]

    if not force and not needs_rebuild(source, block, dest=dest, meta=meta):
        if not meta.get("enabled") or clear_override or set_override is not None:
            meta["enabled"] = True
            write_meta(meta, meta_path)
        return BuildResult("current", dest, source=source, version=meta.get("version") or source.version,
                           files=int(meta.get("files_count", 0)))

    mtime_ns, size = _source_stat(source)
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = dest.parent / f".{dest.name}.staging-{os.getpid()}-{threading.get_ident()}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    try:
        if source.kind == "asar":
            version, count = _stage_from_asar(source.path, staging, block)
        elif source.kind == "appimage":
            with tempfile.TemporaryDirectory(prefix="dat3uzzo-appimage-", dir=dest.parent) as tmp:
                extracted = extract_asar_from_appimage(source.path, Path(tmp))
                version, count = _stage_from_asar(extracted, staging, block)
        elif source.kind == "dir":
            version, count = _stage_from_dir(source.path, staging, block)
        else:
            raise FrontendError(f"unknown source kind: {source.kind}")

        _sync_staging_to_dest(staging, dest)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    version = version or source.version
    new_meta = {
        "enabled": True,
        "source_override": meta.get("source_override"),
        "source_path": str(source.path),
        "source_kind": source.kind,
        "source_label": source.label,
        "source_mtime_ns": mtime_ns,
        "source_size": size,
        "version": version,
        "channel": _channel_for(source.path, version),
        "loader_sha256": _block_sha(block),
        "files_count": count,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    write_meta(new_meta, meta_path)
    return BuildResult("built", dest, source=source, version=version, files=count)


def should_watch(meta_path: Path | None = None, dest: Path | None = None,
                 platform: str | None = None, t3_home: Path | None = None) -> bool:
    """Windows watches only after the user enables custom frontend mode; macOS/Linux watch when
    enabled or once a custom frontend folder exists (unless explicitly disabled)."""
    meta = read_meta(meta_path)
    if meta.get("enabled") is True:
        return True
    if meta.get("enabled") is False:
        return False
    plat = platform if platform is not None else sys.platform
    if plat == "win32":
        return False
    return ((dest or frontend_dir()) / "index.html").is_file() or is_active_in_t3(dest, t3_home)


def sync_if_enabled(
    block: str,
    *,
    dest: Path | None = None,
    meta_path: Path | None = None,
    finder: Callable[[], list[AppSource]] | None = None,
    platform: str | None = None,
    t3_home: Path | None = None,
    on_t3_update: Callable[[str], None] | None = None,
) -> BuildResult:
    """Check once and rebuild only when custom frontend mode is active and the source changed."""
    dest = dest or frontend_dir()
    if not should_watch(meta_path=meta_path, dest=dest, platform=platform, t3_home=t3_home):
        return BuildResult("skipped", dest, reason="disabled")
    sources = finder() if finder is not None else find_sources(platform=platform, meta_path=meta_path)
    if not sources:
        # Do not delete an existing custom-frontend folder when a Linux AppImage is closed.
        return BuildResult("skipped", dest, reason="no desktop app found")
    previous = read_meta(meta_path).get("version") if on_t3_update else None
    result = build(source=sources[0], block=block, dest=dest, meta_path=meta_path)
    if (on_t3_update and result.outcome == "built" and previous
            and result.version and result.version != previous):
        on_t3_update(f"T3 Code desktop updated to {result.version}")
    return result


async def watch(
    block: str,
    interval: float = 2.0,
    *,
    dest: Path | None = None,
    meta_path: Path | None = None,
    finder: Callable[[], list[AppSource]] | None = None,
    platform: str | None = None,
    t3_home: Path | None = None,
    on_t3_update: Callable[[str], None] | None = None,
) -> None:
    """Keep custom-frontend/ matched to the installed T3 Code version while the helper runs."""
    last_error = ""
    while True:
        try:
            result = await asyncio.to_thread(
                sync_if_enabled, block,
                dest=dest, meta_path=meta_path, finder=finder, platform=platform, t3_home=t3_home,
                on_t3_update=on_t3_update,
            )
            if result.outcome == "built":
                log.info("custom frontend rebuilt for %s (%d files) in %s",
                         result.version or "unknown version", result.files, result.dest)
                last_error = ""
        except FrontendError as e:
            msg = str(e)
            if msg != last_error:
                log.warning("custom frontend sync failed: %s", msg)
                last_error = msg
        except Exception:  # never let the watcher die
            log.exception("custom frontend watch tick failed")
        await asyncio.sleep(interval)


def disable(*, remove_files: bool = False, dest: Path | None = None, meta_path: Path | None = None) -> bool:
    """Stop automatic custom frontend rebuilds, and optionally remove the built folder."""
    dest = dest or frontend_dir()
    meta = read_meta(meta_path)
    had_anything = bool(meta) or dest.exists()
    if remove_files:
        shutil.rmtree(dest, ignore_errors=True)
        (meta_path or meta_file()).unlink(missing_ok=True)
    elif meta:
        meta["enabled"] = False
        write_meta(meta, meta_path)
    return had_anything


# ---------------------------------------------------------------- status & Settings UI summary

def ui_summary(dest: Path | None = None, meta_path: Path | None = None, t3_home: Path | None = None) -> dict:
    """Compact status shown in Settings > General > daT3uzzo (ui_control.js)."""
    dest = dest or frontend_dir()
    meta = read_meta(meta_path)
    built = (dest / "index.html").is_file()
    return {
        "dir": str(dest),
        "built": built,
        "enabled": bool(meta.get("enabled")),
        "version": meta.get("version"),
        "active": is_active_in_t3(dest, t3_home),
    }


def needs_legacy_launcher(version: str | None) -> bool:
    # The folder picker first shipped in Stable 0.1.16 and Nightly 20261208.5927.
    match = re.fullmatch(r"0\.1\.(\d+)(?:-nightly\.(\d+)\.(\d+))?", version or "")
    if not match:
        return False
    patch, date, build_number = match.groups()
    return int(patch) < 16 or (int(patch) == 16 and date is not None
                               and (int(date), int(build_number)) < (20261208, 5927))


def _upgrade_hint(version: str | None) -> str:
    if needs_legacy_launcher(version):
        return (f"T3 Code {version} lacks the custom frontend menu. Update to Stable 0.1.16 or later "
                "and run `python -m dat3uzzo frontend` again. You can also use T3 Code in a browser.")
    return ""


def status_lines(
    *,
    platform: str | None = None,
    dest: Path | None = None,
    meta_path: Path | None = None,
    t3_home: Path | None = None,
    finder: Callable[[], list[AppSource]] | None = None,
) -> list[str]:
    """Human-readable status lines for `status` and `frontend status`."""
    dest = dest or frontend_dir()
    meta = read_meta(meta_path)
    built = (dest / "index.html").is_file()
    active = is_active_in_t3(dest, t3_home)
    sources = finder() if finder is not None else find_sources(platform=platform, meta_path=meta_path)
    lines: list[str] = []
    hint = _upgrade_hint(sources[0].version if sources else meta.get("version"))
    if hint and not active:
        lines.append(f"frontend:   {hint}")
    elif built:
        ver = meta.get("version") or "unknown version"
        if active:
            state = "active in T3 Code"
        else:
            state = "ready; choose View > Use Custom Frontend... in T3 Code"
        if sources and sources[0].version and meta.get("version") and sources[0].version != meta.get("version"):
            state += f" (installed T3 Code is {sources[0].version}; run `python -m dat3uzzo frontend`)"
        lines.append(f"frontend:   {ver} in {dest} ({state})")
    elif meta.get("enabled"):
        lines.append(f"frontend:   enabled, not built yet ({dest})")
    else:
        lines.append("frontend:   not set up; run `python -m dat3uzzo frontend`")
    if sources:
        src = sources[0]
        ver = src.version or "unknown version"
        lines.append(f"app source: {src.channel} {ver} ({src.label})")
    else:
        lines.append("app source: none found automatically (use `python -m dat3uzzo frontend --app <path>`)")
    return lines


def setup_instructions(dest: Path, *, active: bool = False, platform: str | None = None,
                       version: str | None = None) -> list[str]:
    hint = _upgrade_hint(version)
    if hint and not active:
        return [hint]
    plat = platform if platform is not None else sys.platform
    menu_hint = "" if plat == "darwin" else " (press Alt to show the menu bar)"
    reload_key = "Cmd+R" if plat == "darwin" else "Ctrl+R"
    if active:
        return [
            "T3 Code is already set to use this custom frontend folder.",
            f"If the window does not reload by itself, press {reload_key} in T3 Code.",
            "To switch back at any time, even if the page is blank: View > Restore Bundled Frontend.",
        ]
    return [
        "One-time setup in T3 Code:",
        f"  1. Open View > Use Custom Frontend...{menu_hint}",
        f"  2. Paste or browse to: {dest}",
        "  3. Click Trust and Use.",
        "The helper keeps this folder matched to your installed T3 Code version automatically.",
        "To switch back at any time, even if the page is blank: View > Restore Bundled Frontend.",
    ]


def cmd(words: list[str], app_override: str | None = None, auto: bool = False) -> int:
    """CLI handler for `python -m dat3uzzo frontend [build|status|disable|clean] [--app <path>|--auto]`."""
    action = words[0] if words else "build"
    if len(words) > 1 or action not in ("build", "status", "disable", "clean"):
        print("usage: python -m dat3uzzo frontend [build|status|disable|clean] [--app <path>|--auto]",
              file=sys.stderr)
        return 2
    if action == "status":
        for line in status_lines():
            print(line)
        cf = t3_custom_frontend()
        if cf and not is_active_in_t3():
            other = cf.get("directory") or cf.get("server") or str(cf)
            print(f"t3 setting: customFrontend points elsewhere ({other})")
        return 0
    if action in ("disable", "clean"):
        removing = action == "clean"
        had = disable(remove_files=removing)
        if not had:
            print("frontend: nothing to remove")
        elif removing:
            print(f"frontend: removed {frontend_dir()} and stopped automatic rebuilds")
        else:
            print("frontend: stopped automatic rebuilds (folder kept)")
        if is_active_in_t3():
            print("In T3 Code, open View > Restore Bundled Frontend to return to the built-in page.")
        return 0

    try:
        res = build(set_override=app_override, clear_override=auto)
    except FrontendError as e:
        print(f"frontend: {e}", file=sys.stderr)
        return 1
    src = res.source
    ver = res.version or "unknown version"
    if src:
        print(f"source:   {src.channel} {ver} ({src.label})")
    print(f"folder:   {res.dest} ({res.outcome}, {res.files} files)")
    for line in setup_instructions(res.dest, active=is_active_in_t3(res.dest), version=res.version):
        print(line)
    return 0
