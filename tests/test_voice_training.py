"""Only synthetic features. No device recording or live profile required."""
import importlib.util
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from dat3uzzo import voice_store as store, voice_train


def sample(index, value=1):
    return dict(id=f"{index:032x}", raw="first take", cleaned="First take.",
                measurements={}, vector=[value] * 12)


class VoiceArchive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": temp.name}))

    def test_saving_is_explicit_and_erase_invalidates_inflight_recordings(self):
        self.assertFalse(store.store(0, sample(1), b"12", []))
        version = store.control(dict(action="saving", on=True))["generation"]
        self.assertTrue(store.store(version, sample(1), b"12", []))
        with store.archive() as db:
            data, pcm = db.execute("SELECT data,pcm FROM samples").fetchone()
        self.assertEqual(pcm, b"12")
        self.assertEqual(json.loads(data)["cleaned"], "First take.")
        self.assertEqual(store.control(dict(action="erase"))["count"], 0)
        self.assertFalse(store.store(version, sample(2), b"12", []))
        self.assertEqual(store.control(dict(action="status"))["count"], 0)

    def test_bound_and_controls(self):
        version = store.control(dict(action="saving", on=True))["generation"]
        with patch.object(store, "CAP", 1024 * 1024):
            for i in range(3):
                self.assertTrue(store.store(version, sample(i), bytes(400000), []))
        with store.archive() as db:
            keys = db.execute("SELECT id FROM samples ORDER BY created").fetchall()
        self.assertEqual(keys, [(sample(1)["id"],), (sample(2)["id"],)])
        label = dict(action="label", id=sample(2)["id"], label="Neutral")
        self.assertEqual(store.control(label)["tagged"], 1)
        self.assertEqual(store.control(dict(label, label=None))["tagged"], 0)
        with self.assertRaises(ValueError):
            store.control(dict(label, label="Unknown"))
        store.control(dict(action="saving", on=False))
        self.assertFalse(store.store(version, sample(4), bytes(32), []))

    def test_rejects_insufficient_or_adjacent_takes(self):
        with self.assertRaises(ValueError):
            voice_train.split([])
        with self.assertRaises(ValueError):
            voice_train.split([(str(i), i, store.LABELS[i % 2], "[]") for i in range(20)])

    def test_examples_follow_only_the_most_recent_labelled_input(self):
        version = store.control(dict(action="saving", on=True))["generation"]
        for i, mic in enumerate((None, "Mic ABC123", "Mic FED321", "Mic ABC123")):
            row = sample(i)
            if mic:
                row["measurements"]["source"] = {"device": "Desktop", "microphone": mic}
            store.store(version, row, bytes(32), [])
            store.control(dict(action="label", id=row["id"], label="Neutral"))
        with store.archive() as db:
            rows = voice_train.examples(db)
            self.assertEqual([r[0] for r in rows], [sample(1)["id"], sample(3)["id"]])

    @unittest.skipUnless(importlib.util.find_spec("torch"), "optional training runtime")
    def test_fit_and_refuse_contradictory_labels(self):
        version = store.control(dict(action="saving", on=True))["generation"]
        for i in range(18):
            label = ("Neutral", "Sarcastic")[i % 2]
            row = sample(i, 2 * (i % 2) - 1)
            with patch.object(store.time, "time", return_value=(i // 6) * 3600 + i):
                store.store(version, row, bytes(32), [])
            store.control(dict(action="label", id=row["id"], label=label))
        device = os.environ.get("TEST_VOICE_DEVICE", "cpu")
        report = voice_train.train(device)
        self.assertTrue(report["activated"])
        self.assertEqual(report["held"], 6)
        self.assertEqual(report["correct"], report["held"])
        self.assertIsNotNone(store.control(dict(action="status"))["model"])
        state = store.control(dict(action="label", id=sample(17)["id"], label="Neutral"))
        self.assertIsNone(state["model"])
        self.assertFalse(voice_train.train(device)["activated"])
