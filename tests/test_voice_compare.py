import json
import unittest

from dat3uzzo.voice_compare import compare


def part(device, hz):
    return {"source": {"device": device, "microphone": "unknown"},
            "measurements": "[Voice cues · synthetic]",
            "estimates": {"quality": "estimated", "medianHz": hz, "durationSeconds": 8, "paceWpm": 120}}


class CompareInputs(unittest.TestCase):
    def test_only_earlier_messages_and_same_held_out_targets(self):
        rows = [(i, f"id{i}", json.dumps(part("iPhone" if i % 2 else "Desktop", 125 if i % 2 else 95)))
                for i in range(80)]
        result = compare(rows)
        for group in result["sources"].values():
            self.assertEqual(group["usable"], 40)
            self.assertEqual(group["heldOutTakes"], 8)
            self.assertEqual(group["meanAbsoluteErrorHz"],
                             {"pooled32": 15, "same6": 0, "same16": 0, "same32": 0})

    def test_count_takes_once_and_skip_missing_sources_and_uncertain_audio(self):
        clip = part("iPhone", 120)
        bad = part("iPhone", 400)
        bad["estimates"]["quality"] = "uncertain"
        data = json.dumps({"segments": [clip, bad, part("unknown device", 90), clip]})
        result = compare([(1, "id", data), (2, "id", data)])
        self.assertEqual(result["unassignedOrUnusable"], 2)
        group = result["sources"]["iPhone / unknown"]
        self.assertEqual(group["usable"], 2)
        self.assertNotIn("meanAbsoluteErrorHz", group)
