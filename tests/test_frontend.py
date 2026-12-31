"""Custom frontend mode: per-OS discovery, ASAR/AppImage extraction, updates, safety and CLI."""
import asyncio
import contextlib
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dat3uzzo import __main__ as cli
from dat3uzzo import config, desktop, frontend, patcher, ui

HTML_V1 = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <script>
      (() => {
        // Filler comment line 1 so in-place Windows server.asar patch has room for the loader block.
        // Filler comment line 2 so in-place Windows server.asar patch has room for the loader block.
        // Filler comment line 3 so in-place Windows server.asar patch has room for the loader block.
        // Filler comment line 4 so in-place Windows server.asar patch has room for the loader block.
        // Filler comment line 5 so in-place Windows server.asar patch has room for the loader block.
        const X = 1;
      })();
    </script>
    <script type="module" src="/assets/app-v1.js"></script>
  </head>
  <body><div id="root"></div></body>
</html>
"""

HTML_V2 = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <script type="module" src="/assets/app-v2.js"></script>
  </head>
  <body><div id="root"></div></body>
</html>
"""


def make_full_asar(
    path: Path,
    files: dict[str, bytes],
    *,
    unpacked: dict[str, bytes] | None = None,
    links: dict[str, str] | None = None,
) -> None:
    """Build a valid Electron ASAR archive with arbitrary files, unpacked siblings and internal links."""
    path.parent.mkdir(parents=True, exist_ok=True)
    header: dict = {"files": {}}
    blobs: list[bytes] = []
    offset = 0

    def place(rel: str, meta: dict) -> None:
        node = header
        parts = rel.split("/")
        for part in parts[:-1]:
            node = node["files"].setdefault(part, {"files": {}})
        node["files"][parts[-1]] = meta

    for rel, data in sorted(files.items()):
        sha = hashlib.sha256(data).hexdigest()
        place(rel, {
            "size": len(data),
            "offset": str(offset),
            "integrity": {"algorithm": "SHA256", "hash": sha, "blockSize": 4194304, "blocks": [sha]},
        })
        blobs.append(data)
        offset += len(data)

    if unpacked:
        unpacked_root = path.with_name(path.name + ".unpacked")
        for rel, data in sorted(unpacked.items()):
            out = unpacked_root.joinpath(*rel.split("/"))
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            place(rel, {"size": len(data), "unpacked": True})

    if links:
        for rel, target in sorted(links.items()):
            place(rel, {"link": target})

    js = json.dumps(header).encode("utf-8")
    payload = struct.pack("<I", len(js)) + js + b"\0" * ((4 - len(js) % 4) % 4)
    header_pickle = struct.pack("<I", len(payload)) + payload
    path.write_bytes(
        struct.pack("<I", 4) + struct.pack("<I", len(header_pickle)) + header_pickle + b"".join(blobs)
    )


def make_client_asar(
    path: Path,
    *,
    version: str = "0.1.16-nightly.20261208.5905",
    html: str = HTML_V1,
    assets: dict[str, bytes] | None = None,
    unpacked_assets: dict[str, bytes] | None = None,
    links: dict[str, str] | None = None,
    pkg_name: str = "t3code",
) -> None:
    files = {
        "package.json": json.dumps({"name": pkg_name, "version": version}).encode("utf-8"),
        "apps/server/dist/bin.mjs": b"// server entry\n",
        "apps/server/dist/client/index.html": html.encode("utf-8"),
    }
    for rel, data in (assets or {"assets/app-v1.js": b"console.log('v1');\n"}).items():
        files[f"apps/server/dist/client/{rel}"] = data
    unpacked = {f"apps/server/dist/client/{rel}": data for rel, data in (unpacked_assets or {}).items()}
    make_full_asar(path, files, unpacked=unpacked or None, links=links)


def make_fake_elf_appimage(path: Path, squash_payload: bytes = b"SQUASH") -> int:
    """Minimal 64-bit ELF header followed immediately by SquashFS 'hsqs' magic at the section table end."""
    # e_ident (16): magic + ELFCLASS64 (2) + ELFDATA2LSB (1) + version (1) + padding
    ident = b"\x7fELF\x02\x01\x01" + b"\x00" * 9
    e_shoff = 64
    e_shentsize = 64
    e_shnum = 1
    elf_head = (
        ident
        + struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, 0, 0, e_shoff, 0, 64, 0, 0, e_shentsize, e_shnum, 0)
    )
    assert len(elf_head) == 64
    section_table = b"\x00" * (e_shentsize * e_shnum)
    offset = len(elf_head) + len(section_table)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(elf_head + section_table + frontend.SQUASHFS_MAGIC + squash_payload)
    return offset


class FrontendBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.appdata = self.root / "appdata"
        self.t3_home = self.root / "t3home"
        self.appdata.mkdir()
        self.t3_home.mkdir()
        self.env = mock.patch.dict(os.environ, {
            "LOCALAPPDATA": str(self.appdata),
            "DAT3UZZO_T3_HOME": str(self.t3_home),
            frontend.APP_ENV: "",
        })
        self.env.start()
        self.block = patcher.loader_block(47613, "a" * 48)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()


class Discovery(FrontendBase):
    def test_windows_finds_nightly_and_stable(self):
        win_app = self.appdata / "Programs" / "t3code"
        asar = win_app / "resources" / "server.asar"
        make_client_asar(asar, version="0.1.16-nightly.20261208.5905")
        (win_app / "T3 Code (Nightly).exe").write_bytes(b"MZ")
        sources = frontend.find_sources(platform="win32", env={"LOCALAPPDATA": str(self.appdata)})
        self.assertEqual(len(sources), 1)
        self.assertEqual((sources[0].path, sources[0].kind, sources[0].channel, sources[0].version),
                         (asar, "asar", "Nightly", "0.1.16-nightly.20261208.5905"))

        (win_app / "T3 Code (Nightly).exe").unlink()
        (win_app / "T3 Code (Beta).exe").write_bytes(b"MZ")
        make_client_asar(asar, version="0.1.16")
        sources = frontend.find_sources(platform="win32", env={"LOCALAPPDATA": str(self.appdata)})
        self.assertEqual((sources[0].channel, sources[0].version), ("Stable", "0.1.16"))

    def test_archive_header_is_parsed_once_until_the_file_changes(self):
        asar = self.root / "server.asar"
        make_client_asar(asar, version="1.0.0")
        os.utime(asar, ns=(1, 1))
        with mock.patch.object(frontend.json, "loads", wraps=json.loads) as loads:
            before = frontend.read_asar_header(asar)
            frontend.read_asar_header(asar)
            self.assertEqual(loads.call_count, 1)
        size = asar.stat().st_size
        make_client_asar(asar, version="2.0.0")  # same size, new mtime: an app update
        self.assertEqual(asar.stat().st_size, size)
        self.assertNotEqual(frontend.read_asar_header(asar), before)
        self.assertEqual(frontend.asar_version(asar), "2.0.0")

    def test_macos_finds_app_bundle_in_system_and_user_applications(self):
        sys_apps = self.root / "Applications"
        user_apps = self.root / "home" / "Applications"
        beta_asar = sys_apps / "T3 Code (Beta).app" / "Contents" / "Resources" / "app.asar"
        nightly_asar = user_apps / "T3 Code (Nightly).app" / "Contents" / "Resources" / "app.asar"
        make_client_asar(beta_asar, version="0.1.16")
        make_client_asar(nightly_asar, version="0.1.17-nightly.20261214.1")
        # Make nightly strictly newer so ordering is deterministic.
        os.utime(beta_asar, (1_700_000_000, 1_700_000_000))
        os.utime(nightly_asar, (1_700_000_100, 1_700_000_100))

        sources = frontend.find_sources(platform="darwin", mac_roots=[sys_apps, user_apps])
        self.assertEqual([s.version for s in sources], ["0.1.17-nightly.20261214.1", "0.1.16"])
        self.assertEqual([s.channel for s in sources], ["Nightly", "Stable"])
        self.assertTrue(sources[0].label.endswith("T3 Code (Nightly).app"))

    def test_linux_prefers_deb_then_mounted_appimage_then_appimage_file(self):
        opt = self.root / "opt"
        tmp_mounts = self.root / "tmp"
        user_apps = self.root / "home" / "Applications"

        deb_asar = opt / "T3 Code (Beta)" / "resources" / "app.asar"
        make_client_asar(deb_asar, version="0.1.16")

        # Valid T3 AppImage mount and an unrelated mount that must be ignored.
        mount_t3 = tmp_mounts / ".mount_T3CodeABC123" / "resources" / "app.asar"
        make_client_asar(mount_t3, version="0.1.16-nightly.20261210.1")
        mount_other = tmp_mounts / ".mount_OtherApp999" / "resources" / "app.asar"
        make_full_asar(mount_other, {"package.json": b'{"name":"other"}', "index.html": b"<html/>"})

        appimage = user_apps / "T3-Code-Nightly-x64.AppImage"
        make_fake_elf_appimage(appimage)

        sources = frontend.find_sources(
            platform="linux",
            linux_opt_roots=[opt],
            linux_mount_root=tmp_mounts,
            linux_appimage_dirs=[user_apps],
        )
        self.assertEqual([s.kind for s in sources], ["asar", "asar", "appimage"])
        self.assertEqual(sources[0].path, deb_asar)
        self.assertEqual(sources[1].path, mount_t3)
        self.assertEqual(sources[2].path, appimage)

    def test_discovery_ignores_downloads_and_keeps_a_missing_override(self):
        home = self.root / "home"
        img = home / "Downloads" / "T3-Code-0.1.16-x64.AppImage"
        make_fake_elf_appimage(img)
        opts = dict(platform="linux", home=home, env={}, linux_opt_roots=[], linux_mount_root=self.root)
        self.assertEqual(frontend.find_sources(**opts), [])
        self.assertEqual(frontend.find_sources(**opts, override=img)[0].path, img)
        make_fake_elf_appimage(home / "Applications" / img.name)
        frontend.write_meta({"source_override": str(self.root / "missing.AppImage")})
        self.assertEqual(frontend.find_sources(**opts), [])

    def test_resolve_source_handles_bundle_dir_asar_appimage_and_client_dir(self):
        bundle = self.root / "T3 Code.app"
        asar = bundle / "Contents" / "Resources" / "app.asar"
        make_client_asar(asar, version="0.1.16")
        self.assertEqual(frontend.resolve_source(bundle).path, asar)
        self.assertEqual(frontend.resolve_source(asar.parent).path, asar)
        self.assertEqual(frontend.resolve_source(asar).path, asar)

        img = self.root / "T3-Code-0.1.16-x64.AppImage"
        make_fake_elf_appimage(img)
        resolved = frontend.resolve_source(img)
        self.assertEqual((resolved.kind, resolved.version), ("appimage", "0.1.16"))

        nightly_img = self.root / "T3-Code-0.1.16-nightly.20261208.5905-arm64.AppImage"
        make_fake_elf_appimage(nightly_img)
        resolved_nightly = frontend.resolve_source(nightly_img)
        self.assertEqual(
            (resolved_nightly.kind, resolved_nightly.channel, resolved_nightly.version),
            ("appimage", "Nightly", "0.1.16-nightly.20261208.5905"),
        )

        client_dir = self.root / "versions" / "0.1.16" / "client"
        client_dir.mkdir(parents=True)
        (client_dir / "index.html").write_text(HTML_V1, encoding="utf-8")
        self.assertEqual(frontend.resolve_source(client_dir).kind, "dir")


class BuildAndSync(FrontendBase):
    def test_extracts_client_and_unpacked_assets_and_injects_loader(self):
        asar = self.root / "T3 Code (Nightly).app" / "Contents" / "Resources" / "app.asar"
        make_client_asar(
            asar,
            version="0.1.16-nightly.20261208.5905",
            assets={"assets/app-v1.js": b"console.log('ok');", "assets/style.css": b"body{}"},
            unpacked_assets={"assets/font.woff2": b"WOFF2DATA"},
            links={"apps/server/dist/client/assets/alias.css": "apps/server/dist/client/assets/style.css"},
        )
        src = frontend.resolve_source(asar)
        res = frontend.build(source=src, block=self.block)
        self.assertEqual(res.outcome, "built")
        self.assertEqual(res.version, "0.1.16-nightly.20261208.5905")
        self.assertEqual(res.files, 5)

        dest = res.dest
        index = (dest / "index.html").read_text(encoding="utf-8")
        self.assertIn(self.block, index)
        self.assertLess(index.index(patcher.END), index.index("</head>"))
        self.assertEqual((dest / "assets" / "app-v1.js").read_bytes(), b"console.log('ok');")
        self.assertEqual((dest / "assets" / "font.woff2").read_bytes(), b"WOFF2DATA")
        self.assertEqual((dest / "assets" / "alias.css").read_bytes(), b"body{}")
        self.assertFalse((dest / "assets" / "alias.css").is_symlink())
        # Non-client server files must not leak into custom-frontend/.
        self.assertFalse((dest / "package.json").exists())
        self.assertFalse((dest / "bin.mjs").exists())

        # Second build with no changes is a no-op.
        res2 = frontend.build(source=src, block=self.block)
        self.assertEqual(res2.outcome, "current")

        # Never creates or touches T3 Code's desktop-settings.json.
        self.assertFalse(frontend.desktop_settings_file().exists())

    def test_rebuilds_on_version_change_and_cleans_stale_assets(self):
        asar = self.root / "opt" / "T3 Code" / "resources" / "app.asar"
        make_client_asar(asar, version="0.1.16", html=HTML_V1, assets={"assets/old-chunk.js": b"old"})
        res1 = frontend.build(source=frontend.resolve_source(asar), block=self.block)
        self.assertEqual(res1.outcome, "built")
        self.assertTrue((res1.dest / "assets" / "old-chunk.js").is_file())

        # Simulate T3 Code auto-updating app.asar to 0.1.17.
        make_client_asar(asar, version="0.1.17", html=HTML_V2, assets={"assets/new-chunk.js": b"new"})
        os.utime(asar, (asar.stat().st_atime, asar.stat().st_mtime + 10))
        res2 = frontend.build(source=frontend.resolve_source(asar), block=self.block)
        self.assertEqual(res2.outcome, "built")
        self.assertEqual(res2.version, "0.1.17")
        self.assertTrue((res2.dest / "assets" / "new-chunk.js").is_file())
        self.assertFalse((res2.dest / "assets" / "old-chunk.js").exists())
        index = (res2.dest / "index.html").read_text(encoding="utf-8")
        self.assertIn("app-v2.js", index)
        self.assertEqual(index.count(patcher.START), 1)

    def test_rebuilds_when_loader_block_changes(self):
        asar = self.root / "app.asar"
        make_client_asar(asar, version="0.1.16")
        src = frontend.resolve_source(asar)
        frontend.build(source=src, block=self.block)
        other_block = patcher.loader_block(47614, "b" * 48)
        res = frontend.build(source=src, block=other_block)
        self.assertEqual(res.outcome, "built")
        index = (res.dest / "index.html").read_text(encoding="utf-8")
        self.assertIn("b" * 48, index)
        self.assertNotIn("a" * 48, index)
        self.assertEqual(index.count(patcher.START), 1)

    def test_extracts_cleanly_from_already_patched_windows_server_asar(self):
        win_app = self.appdata / "Programs" / "t3code"
        asar = win_app / "resources" / "server.asar"
        make_client_asar(asar, version="0.1.16", html=HTML_V1)
        (win_app / "T3 Code (Beta).exe").write_bytes(b"MZ")
        with mock.patch.object(desktop, "PATCH_DESKTOP", True):
            self.assertEqual(desktop.patch_asar(asar, self.block), "patched")
        # Build custom frontend from that patched server.asar: clean single block, no padding spaces.
        res = frontend.build(source=frontend.resolve_source(asar), block=self.block)
        index = (res.dest / "index.html").read_text(encoding="utf-8")
        self.assertEqual(index.count(patcher.START), 1)
        self.assertNotIn(patcher.END + "   ", index)

    def test_rejects_escaping_link_and_missing_unpacked_file(self):
        asar = self.root / "bad-link.asar"
        make_client_asar(asar, links={"apps/server/dist/client/evil.js": "package.json"})
        with self.assertRaises(frontend.FrontendError):
            frontend.build(source=frontend.resolve_source(asar), block=self.block)

        asar2 = self.root / "missing-unpacked.asar"
        make_client_asar(asar2, unpacked_assets={"assets/font.woff2": b"DATA"})
        (asar2.with_name(asar2.name + ".unpacked") / "apps" / "server" / "dist" / "client" / "assets" / "font.woff2").unlink()
        with self.assertRaises(frontend.FrontendError):
            frontend.build(source=frontend.resolve_source(asar2), block=self.block)

    def test_discovered_appimage_is_not_executed_when_extractor_is_missing(self):
        img = self.root / "T3-Code-0.1.16-x64.AppImage"
        make_fake_elf_appimage(img)
        with (mock.patch.object(os, "access", return_value=True),
              mock.patch.object(shutil, "which", return_value=None),
              mock.patch.object(subprocess, "run") as run):
            with self.assertRaisesRegex(frontend.FrontendError, "unsquashfs"):
                frontend.build(source=frontend.resolve_source(img), block=self.block)
            run.assert_not_called()

    def test_elf_squashfs_offset_and_appimage_build_via_unsquashfs(self):
        img = self.root / "T3-Code-0.1.16-x64.AppImage"
        expected_offset = make_fake_elf_appimage(img)
        self.assertEqual(frontend._elf_squashfs_offset(img), expected_offset)

        def fake_run(args, **kwargs):
            # Simulate unsquashfs extracting resources/app.asar into -d <dir>.
            d_idx = args.index("-d")
            out_root = Path(args[d_idx + 1])
            make_client_asar(out_root / "resources" / "app.asar", version="0.1.16")
            return subprocess.CompletedProcess(args, 0, "", "")

        with mock.patch.object(shutil, "which", return_value="unsquashfs"), \
                mock.patch.object(subprocess, "run", side_effect=fake_run):
            res = frontend.build(source=frontend.resolve_source(img), block=self.block)
        self.assertEqual(res.outcome, "built")
        self.assertEqual(res.version, "0.1.16")
        self.assertIn(self.block, (res.dest / "index.html").read_text(encoding="utf-8"))

    def test_windows_stays_opt_in_by_default(self):
        asar = self.root / "server.asar"
        make_client_asar(asar, version="0.1.16")
        src = frontend.resolve_source(asar)
        self.assertFalse(frontend.should_watch(platform="win32"))
        res = frontend.sync_if_enabled(self.block, finder=lambda: [src], platform="win32")
        self.assertEqual(res.outcome, "skipped")
        self.assertFalse(frontend.frontend_dir().exists())

    def test_missing_source_preserves_existing_custom_frontend(self):
        asar = self.root / "app.asar"
        make_client_asar(asar, version="0.1.16")
        res = frontend.build(source=frontend.resolve_source(asar), block=self.block)
        self.assertTrue((res.dest / "index.html").is_file())
        # AppImage closed -> no source found -> existing folder stays intact!
        skipped = frontend.sync_if_enabled(self.block, finder=lambda: [], platform="linux")
        self.assertEqual(skipped.outcome, "skipped")
        self.assertTrue((res.dest / "index.html").is_file())

    def test_update_replaces_archive_without_changing_size_or_mtime(self):
        asar = self.root / "server.asar"
        update = self.root / "update.asar"
        make_client_asar(asar, version="1.0.0", assets={"assets/app-v1.js": b"v1"})
        make_client_asar(update, version="2.0.0", html=HTML_V1.replace("app-v1", "app-v2"),
                         assets={"assets/app-v2.js": b"v2"})
        for path in (asar, update):
            os.utime(path, (1_700_000_000, 1_700_000_000))
        self.assertEqual(asar.stat().st_size, update.stat().st_size)
        frontend.build(source=frontend.resolve_source(asar), block=self.block)
        os.replace(update, asar)
        result = frontend.sync_if_enabled(self.block, finder=lambda: [frontend.resolve_source(asar)])
        self.assertEqual(result.version, "2.0.0")
        self.assertFalse((result.dest / "assets/app-v1.js").exists())
        self.assertEqual((result.dest / "assets/app-v2.js").read_bytes(), b"v2")

    def test_watch_rebuilds_when_installed_app_updates(self):
        asar = self.root / "app.asar"
        make_client_asar(asar, version="0.1.16", html=HTML_V1)
        notify = mock.Mock()
        finder = lambda: [frontend.resolve_source(asar)]
        frontend.build(source=finder()[0], block=patcher.loader_block(47613, "b" * 48))
        # A new helper token also forces a rebuild. Only a T3 version change triggers a check.
        frontend.sync_if_enabled(self.block, finder=finder, on_t3_update=notify)
        notify.assert_not_called()

        async def scenario() -> str:
            task = asyncio.create_task(
                frontend.watch(self.block, interval=0.1, finder=finder, platform="darwin", on_t3_update=notify)
            )
            await asyncio.sleep(0.2)
            make_client_asar(asar, version="0.1.17", html=HTML_V2, assets={"assets/app-v2.js": b"v2"})
            os.utime(asar, (asar.stat().st_atime, asar.stat().st_mtime + 10))
            await asyncio.sleep(0.4)
            task.cancel()
            return (frontend.frontend_dir() / "index.html").read_text(encoding="utf-8")

        html = asyncio.run(scenario())
        self.assertIn("app-v2.js", html)
        self.assertIn(self.block, html)
        self.assertEqual(frontend.read_meta()["version"], "0.1.17")
        notify.assert_called_once_with("T3 Code desktop updated to 0.1.17")


class TrustAndOffSwitch(FrontendBase):
    def test_reads_desktop_settings_without_modifying_it(self):
        asar = self.root / "app.asar"
        make_client_asar(asar, version="0.1.16")
        res = frontend.build(source=frontend.resolve_source(asar), block=self.block)
        self.assertFalse(frontend.is_active_in_t3())

        settings_path = frontend.desktop_settings_file()
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        original = json.dumps({"customFrontend": {"directory": str(res.dest)}, "updateChannel": "nightly"})
        settings_path.write_text(original, encoding="utf-8")

        self.assertTrue(frontend.is_active_in_t3())
        summary = frontend.ui_summary()
        self.assertTrue(summary["active"])
        self.assertTrue(summary["built"])
        self.assertEqual(summary["version"], "0.1.16")
        # Confirm desktop-settings.json was never altered.
        self.assertEqual(settings_path.read_text(encoding="utf-8"), original)

    def test_ui_off_switch_disables_addons_while_custom_frontend_is_active(self):
        asar = self.root / "app.asar"
        make_client_asar(asar, version="0.1.16")
        res = frontend.build(source=frontend.resolve_source(asar), block=self.block)
        settings_path = frontend.desktop_settings_file()
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(json.dumps({"customFrontend": {"directory": str(res.dest)}}), encoding="utf-8")

        ui.set_master(False)
        with mock.patch.object(ui, "client_mods", return_value={}):
            body = ui.bundle()
        head = body.decode("utf-8").split("\n", 1)[0]
        data = json.loads(head[len("window.__T3UI__="):-1])
        self.assertFalse(data["enabled"])
        self.assertEqual(data["load"], [])
        self.assertTrue(data["frontend"]["active"])
        self.assertEqual(data["frontend"]["version"], "0.1.16")

        if shutil.which("node"):
            out = self.root / "bundle.js"
            out.write_bytes(body)
            subprocess.run(["node", "--check", str(out)], check=True, capture_output=True)


class FrontendCli(FrontendBase):
    def run_cli(self, *words):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["dat3uzzo", *words]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_frontend_build_status_disable_clean_and_override(self):
        asar = self.root / "custom-loc" / "resources" / "app.asar"
        make_client_asar(asar, version="0.1.16")

        code, out, err = self.run_cli("frontend", "--app", str(asar.parent.parent))
        self.assertEqual(code, 0, err)
        self.assertIn("View > Use Custom Frontend...", out)
        self.assertIn("Trust and Use", out)
        self.assertIn("View > Restore Bundled Frontend", out)
        self.assertIn(str(frontend.frontend_dir()), out)
        self.assertEqual(frontend.read_meta()["source_override"], str(asar.parent.parent))
        # Must never write desktop-settings.json.
        self.assertFalse(frontend.desktop_settings_file().exists())

        code, out, _ = self.run_cli("frontend", "status")
        self.assertEqual(code, 0)
        self.assertIn("0.1.16", out)
        self.assertIn("View > Use Custom Frontend...", out)

        code, out, _ = self.run_cli("frontend", "disable")
        self.assertEqual(code, 0)
        self.assertFalse(frontend.read_meta()["enabled"])
        self.assertTrue((frontend.frontend_dir() / "index.html").is_file())

        code, out, _ = self.run_cli("frontend", "clean")
        self.assertEqual(code, 0)
        self.assertFalse(frontend.frontend_dir().exists())
        self.assertFalse(frontend.meta_file().exists())

    def test_cli_validation(self):
        self.assertEqual(self.run_cli("frontend", "sideways")[0], 2)
        self.assertEqual(self.run_cli("status", "--app", "/tmp/x")[0], 2)
        self.assertEqual(self.run_cli("frontend", "--app", "/tmp/x", "--auto")[0], 2)

    def test_auto_clears_saved_override(self):
        asar_a = self.root / "loc-a" / "resources" / "app.asar"
        asar_b = self.appdata / "Programs" / "t3code" / "resources" / "server.asar"
        make_client_asar(asar_a, version="0.1.15")
        make_client_asar(asar_b, version="0.1.16")
        (asar_b.parent.parent / "T3 Code (Beta).exe").write_bytes(b"MZ")

        code, out, err = self.run_cli("frontend", "--app", str(asar_a))
        self.assertEqual(code, 0, err)
        self.assertIn("Update to Stable 0.1.16", out)
        self.assertNotIn("Trust and Use", out)
        self.assertIn("lacks the custom frontend menu", self.run_cli("frontend", "status")[1])
        self.assertEqual(frontend.read_meta()["version"], "0.1.15")
        self.assertEqual(frontend.read_meta()["source_override"], str(asar_a))

        with mock.patch.object(sys, "platform", "win32"):
            code, _, err = self.run_cli("frontend", "--auto")
        self.assertEqual(code, 0, err)
        self.assertIsNone(frontend.read_meta()["source_override"])
        self.assertEqual(frontend.read_meta()["version"], "0.1.16")

    def test_first_nightly_with_a_frontend_menu(self):
        for build, available in ((5905, False), (5927, True)):
            version = f"0.1.16-nightly.20261208.{build}"
            steps = frontend.setup_instructions(self.root, platform="darwin", version=version)
            self.assertEqual("Trust and Use" in " ".join(steps), available)

    def test_status_reports_frontend_when_configured_or_non_windows(self):
        with mock.patch.object(cli, "health", return_value=None), \
                mock.patch.object(desktop, "find_asars", return_value=[]):
            # On Windows without custom frontend set up, status omits the frontend line.
            with mock.patch.object(desktop, "PATCH_DESKTOP", True):
                code, out, _ = self.run_cli("status")
                self.assertEqual(code, 0)
                self.assertNotIn("frontend:", out)

            # On macOS/Linux, status prints desktop note and frontend status.
            with mock.patch.object(desktop, "PATCH_DESKTOP", False), \
                    mock.patch.object(frontend, "find_sources", return_value=[]):
                code, out, _ = self.run_cli("status")
                self.assertEqual(code, 0)
                self.assertIn("python -m dat3uzzo frontend", out)
                self.assertIn("frontend:", out)


if __name__ == "__main__":
    unittest.main()
