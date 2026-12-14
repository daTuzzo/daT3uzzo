"""Voice cues are opt-in. Exercise the exact guarded script that the helper hands to T3."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dat3uzzo import mobile, ui


class VoiceCues(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "ui.json"

    def bundle(self):
        with patch.object(ui, "client_mods", return_value={}):
            body = ui.bundle(path=self.state).decode()
        data = json.loads(body.split("\n", 1)[0].removeprefix("window.__T3UI__=")[:-1])
        switch = next(m for m in data["mods"] if m["id"] == "voice-cues")
        self.assertEqual(switch["on"], ui.read_state(self.state)["mods"].get("voice-cues", False))
        return next((m["code"] for m in data["load"] if m["id"] == "voice-cues"), None)

    def test_requires_an_explicit_switch(self):
        self.assertIsNone(self.bundle())
        for value in ("yes", 1, None, False):
            self.state.write_text(json.dumps({"mods": {"voice-cues": value}}), encoding="utf-8")
            self.assertIsNone(self.bundle())
            self.assertFalse(ui.active("voice-cues", self.state))
        ui.set_mod("voice-cues", True, self.state)
        self.assertIsNotNone(self.bundle())
        ui.set_master(False, self.state)
        self.assertIsNone(self.bundle())
        self.assertFalse(ui.active("voice-cues", self.state))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_shipped_script(self):
        ui.set_mod("voice-cues", True, self.state)
        subprocess.run(["node", str(Path(__file__).with_name("voice-cues.cjs"))],
                       input=self.bundle().encode(), check=True)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_phone_audio(self):
        subprocess.run(["node", "--test", str(Path(__file__).with_name("phone-audio.cjs")),
                        str(Path(__file__).with_name("phone-preview.test.cjs"))], check=True)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_delivery_and_personalization(self):
        subprocess.run(["node", "--test", str(Path(__file__).with_name("delivery.test.cjs")),
                        str(Path(__file__).with_name("prosody.test.cjs"))], check=True)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_mobile_worker(self):
        worker = self.state.with_name("worker.mjs")
        worker.write_text(mobile.acoustics(), encoding="utf-8")
        subprocess.run(["node", "--input-type=module", "-", worker.as_uri()], cwd=Path(__file__).parent,
                       input=b"""
import assert from "node:assert/strict";
import utterance from "./utterance.cjs";
const { measure, summarize } = await import(process.argv[2]);
const pcm = Int16Array.from(utterance(), n => n * 32768);
const buffer = new Uint8Array(pcm.byteLength + 1);
buffer.set(new Uint8Array(pcm.buffer), 1);
const result = measure(buffer.subarray(1));
const text = "Please check the status of the latest version and let me know what you find.";
const { note, sample } = summarize(result, text, []);
assert.match(note, /150 wpm.*pause 0.8s.*rising finish/);
assert.doesNotMatch(note, /emphasis/, "the standalone worker has no word timings");
assert.deepEqual(Object.keys(sample).sort(), ["detail", "point"]);
assert.equal(measure(new Uint8Array(64000)), null);
""", check=True)
