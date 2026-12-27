"""The two former desktop patches must load separately, including on an existing install."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dat3uzzo import client_patch as cp, ui


class BrowserUpgrades(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": folder}))
        self.lineage = {"id": "lineage-new-agent-visible",
                        "commits": ["5426a1c5c64d047ffe8a9153ddca856386969918"]}
        self.patches = [cp.USAGE_PERIODS, self.lineage]
        cp._write_json(cp.config_file(), {"repo": folder, "patches": self.patches})

    def test_retire_only_the_bundled_versions_and_preserve_switches(self):
        self.assertEqual(cp.load_config()["patches"], [])
        self.assertEqual(json.loads(cp.config_file().read_text())["patches"], self.patches)
        for enabled, disabled in (self.patches, self.patches[::-1]):
            ui.set_mod(enabled["id"], True)
            ui.set_mod(disabled["id"], False)
            page = json.loads(ui.bundle(local=False).split(b"\n", 1)[0].split(b"=", 1)[1][:-1])
            scripts = {m["id"] for m in page["load"]}
            self.assertIn(enabled["id"], scripts)
            self.assertNotIn(disabled["id"], scripts)
            for entry in self.patches:
                row = next(m for m in page["mods"] if m["id"] == entry["id"])
                self.assertEqual(row["kinds"], ["browser"])

    def test_unrelated_or_modified_patches_and_missing_files(self):
        with patch.object(ui, "web_dir", return_value=cp.config_file().parent):
            self.assertEqual(cp.load_config()["patches"], self.patches)
        other = [{"id": "other", "branch": "topic"},
                 {"id": "usage-periods", "commits": ["1234567"]},
                 dict(self.lineage, branch="topic")]
        cp._write_json(cp.config_file(), {"repo": "repo", "patches": other})
        self.assertEqual(cp.load_config()["patches"], other)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_periods(self):
        subprocess.run(["node", "--test", str(Path(__file__).with_name("usage-periods.test.cjs"))], check=True)
