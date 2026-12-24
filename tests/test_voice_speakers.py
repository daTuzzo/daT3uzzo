"""Speaker turns with synthetic voiceprints. No model and no recording is needed."""
import asyncio
import base64
import hashlib
import io
import json
import os
import subprocess
import tempfile
import zipfile
import unittest
from unittest.mock import patch

import numpy as np
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from dat3uzzo import config, phone, server, ui, updater, voice_context, voice_input, voice_speakers as vs, voice_store


def person(seed):
    v = np.random.default_rng(seed).normal(size=64)
    return v / np.linalg.norm(v)


ANNA, BEN, NOISE = person(1), person(2), person(3)


def scan(*parts, seed=0, noise=.06):
    """parts: (voice, windows). A short pause separates the people."""
    rng = np.random.default_rng(seed)
    result = vs.Scanner()
    total = sum(count for _, count in parts)
    levels = np.full(round((total * vs.HOP + 1) * vs.RATE / vs.FRAME), -20.0)
    at = 0
    for voice, count in parts:
        if at:
            middle = round((at * vs.HOP + vs.HOP / 2) * vs.RATE / vs.FRAME)
            levels[middle - 4:middle + 5] = -70
        for _ in range(count):
            vector = voice + rng.normal(scale=noise, size=64)
            result.windows.append((at * vs.HOP, 1.5, (vector / np.linalg.norm(vector)).astype(np.float32)))
            at += 1
    result.levels = [levels]
    return result


class Speakers(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": folder, "XDG_DATA_HOME": folder, "HOME": folder}))

    def who(self, take):
        return [t["voice"] for t in take["turns"]]

    def test_phone_score_reversals_never_assert_a_name(self):
        axes = np.eye(64)
        for mic, vector in (("desktop", axes[0]), ("phone", axes[1])):
            vs.identify(scan((vector, 20), noise=0), mic)
        for key, name in (("A", "Anna"), ("B", "Ben")):
            vs.control({"action": "voice.name", "voice": key, "name": name})
        before = vs._read()["voices"]
        for a, b in ((.59, .60), (.54, .55), (.59, .59), (.565, .638), (.51, .76), (.48, .43)):
            vector = axes[0] * a + axes[1] * b + axes[2] * (1 - a*a - b*b) ** .5
            result = vs.identify(scan((vector, 3), noise=0), "phone")
            self.assertEqual(self.who(result), ["?"])
            self.assertEqual(result["voices"][0]["candidates"], ["Anna", "Ben"])
            self.assertNotIn("name", result["voices"][0])
            self.assertEqual(vs._read()["voices"], before)
        vs.control({"action": "voice.was", "voice": "A"})
        self.assertIn("phone", vs._read()["voices"][0]["prints"])

    def test_compare_each_voice_across_groups_when_the_phone_favours_one_person(self):
        x, y, z, w = np.eye(64)[:4]
        vs.identify(scan((x, 20), noise=0), "desktop")
        vs.identify(scan((y, 20), noise=0), "phone")
        first = .59*x + .60*y + (1 - .59**2 - .60**2)**.5*z
        other = .20*x + .86*y + (1 - .20**2 - .86**2)**.5*w
        self.assertEqual(self.who(vs.identify(scan((first, 10), noise=0), "phone")), ["?"])
        shared = scan((first, 12), (other, 10), (first, 8), noise=.02)
        self.assertEqual(self.who(vs.identify(shared, "phone")), ["A", "B", "A"])
        self.assertIsNone(vs.summary()["last"])

    def test_shared_take_cannot_update_either_print_or_leave_an_old_correction(self):
        for vector in (ANNA, BEN):
            vs.identify(scan((vector, 12)), "desktop")
        before = vs._read()["voices"]
        self.assertIsNotNone(vs.summary()["last"])
        self.assertEqual(self.who(vs.identify(scan((ANNA, 10), (BEN, 9), seed=8), "desktop")), ["A", "B"])
        self.assertEqual(vs._read()["voices"], before)
        self.assertIsNone(vs.summary()["last"])
        with self.assertRaises(ValueError):
            vs.control({"action": "voice.was", "voice": "A"})

    def test_accepted_phone_audio_uses_the_archive_even_without_speaker_matching(self):
        async def send():
            replies = asyncio.Queue()
            relay = phone.Voices(replies.put)
            pcm = bytes(range(256)) * 100
            relay.receive({"voice": 1, "first": True, "pcm": base64.b64encode(pcm).decode(),
                           "receivedAt": voice_store._saving_changed_ms + 1})
            relay.receive({"voice": 1, "raw": "One take."})
            await asyncio.wait_for(replies.get(), 5)
            await asyncio.gather(*relay.tasks)
            with voice_store.archive() as db:
                row = db.execute("SELECT data,pcm FROM samples").fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row[1], pcm)
                self.assertEqual(json.loads(row[0])["measurements"]["source"]["device"], "Mobile")
        ui.set_mod(ui.VOICE_CUES, True)
        ui.set_mod(phone.SWITCH, True)
        voice_store.control({"action": "saving", "on": True})
        asyncio.run(send())

    def test_one_person_stays_one_voice_and_noise_is_not_a_person(self):
        for seed in range(12):
            self.assertEqual(self.who(vs.identify(scan((ANNA, 25), seed=seed), "desktop")), ["A"])
        self.assertEqual(self.who(vs.identify(scan((ANNA, 10), (NOISE, 2), (ANNA, 10)), "desktop")), ["A"])
        self.assertEqual([v["id"] for v in vs.summary()["voices"]], ["A"])

    def test_two_people_keep_their_letters_in_later_takes(self):
        vs.identify(scan((ANNA, 20)), "desktop")
        vs.identify(scan((BEN, 12)), "desktop")
        take = vs.identify(scan((ANNA, 8), (BEN, 7), (ANNA, 6)), "desktop")
        self.assertEqual(self.who(take), ["A", "B", "A"])
        self.assertEqual([v["voice"] for v in take["voices"] if v.get("usual")], ["A"])
        self.assertEqual(sum(v["percent"] for v in take["voices"]), 100)
        self.assertAlmostEqual(take["turns"][1]["start"], 8 * vs.HOP + vs.HOP / 2, delta=.3)
        self.assertEqual(self.who(vs.identify(scan((BEN, 12), seed=5), "phone")), ["B"])
        # Two windows are too short for a stranger but enough for a voice heard before.
        self.assertEqual(self.who(vs.identify(scan((ANNA, 9), (BEN, 2), (ANNA, 9), seed=6), "desktop")), ["A", "B", "A"])

    def test_a_similar_saved_voice_is_not_hidden_by_the_average_of_the_take(self):
        across = BEN - ANNA * float(BEN @ ANNA)
        brother = ANNA * .5 + across / np.linalg.norm(across) * (1 - .5 ** 2) ** .5
        both = [{"id": "A", "prints": {"desktop": ANNA.tolist()}}, {"id": "B", "prints": {"phone": brother.tolist()}}]
        found = 0
        for seed in range(20):
            E = np.stack([w[2] for w in scan((ANNA, 14), (brother, 6), (ANNA, 9), seed=seed, noise=.13).windows])
            # The take as a whole resembles both people closely enough to match either of them.
            mean = E.mean(0) / np.linalg.norm(E.mean(0))
            self.assertGreater(float(mean @ brother), vs.MATCH)
            labels = vs.segment(E, both)
            turns = [int(labels[0])] + [int(b) for a, b in zip(labels, labels[1:]) if a != b]
            found += len(turns) == 3 and turns[0] == turns[2]
            alone = np.stack([w[2] for w in scan((ANNA, 25), seed=seed, noise=.13).windows])
            self.assertEqual(len(set(vs.segment(alone, both).tolist())), 1)
        self.assertGreaterEqual(found, 19)

    def test_a_take_that_resembles_two_people_teaches_neither(self):
        vs.identify(scan((ANNA, 20)), "desktop")
        vs.identify(scan((BEN, 20)), "desktop")
        before = [v["prints"] for v in vs._read()["voices"]]
        blend = ANNA * .75 + BEN * .6
        blend /= np.linalg.norm(blend)
        take = vs.identify(scan((blend, 12), noise=.001), "desktop")
        self.assertEqual(self.who(take), ["?"])
        self.assertEqual([v["prints"] for v in vs._read()["voices"]], before)
        self.assertRegex(take["fit"], r"^A:0\.\d\d B:0\.\d\d$")

    def test_only_confirmation_teaches_a_new_microphone(self):
        # The phone adds the same colour to every voice, so two people sound more alike on it.
        def phone(voice):
            heard = voice + .75 * NOISE
            return heard / np.linalg.norm(heard)
        vs.identify(scan((ANNA, 20)), "desktop")
        vs.identify(scan((phone(BEN), 40)), "phone")
        prints = lambda: next(v["prints"] for v in vs._read()["voices"] if v["id"] == "A")
        vs.identify(scan((phone(ANNA), 6)), "phone")
        self.assertEqual(list(prints()), ["desktop"], "too short")
        vs.identify(scan((phone(ANNA), 10), (phone(BEN), 8)), "phone")
        self.assertEqual(list(prints()), ["desktop"], "shared")
        vs.identify(scan((phone(ANNA), 14)), "phone")
        self.assertEqual(list(prints()), ["desktop"])
        vs.control({"action": "voice.was", "voice": "A"})
        self.assertEqual(list(prints()), ["desktop", "phone"])
        self.assertEqual(self.who(vs.identify(scan((phone(ANNA), 14)), "phone")), ["A"])

    def test_a_missed_mix_has_no_winner_and_teaches_nobody(self):
        vs.identify(scan((ANNA, 20)), "desktop")
        vs.identify(scan((BEN, 90)), "phone")
        for voice, name in (("A", "Anna"), ("B", "Ben")):
            vs.control({"action": "voice.name", "voice": voice, "name": name})
        before = [v["prints"] for v in vs._read()["voices"]]
        # The numbers of a real shared phone take: 0.76 for one person, 0.51 for the other.
        x, y = np.linalg.solve([[1, BEN @ ANNA], [BEN @ ANNA, 1]], [.76, .51])
        mix = BEN * x + ANNA * y
        room = NOISE - BEN * (NOISE @ BEN)
        room -= (ANNA - BEN * (ANNA @ BEN)) * (room @ ANNA) / (1 - (ANNA @ BEN) ** 2)
        mix += room / np.linalg.norm(room) * (1 - mix @ mix) ** .5
        self.assertAlmostEqual(float(mix @ BEN), .76, 6)
        self.assertAlmostEqual(float(mix @ ANNA), .51, 6)
        report = vs.report("Some words here.", scan((mix, 30), noise=.001), "phone")
        self.assertEqual(report["voices"], [{"voice": "?", "percent": 100, "candidates": ["Anna", "Ben"]}])
        self.assertEqual([v["prints"] for v in vs._read()["voices"]], before)
        self.assertNotIn("maybe", vs.report("Some words here.", scan((BEN, 30)), "phone"))

    def test_the_person_can_correct_the_last_recording(self):
        vs.identify(scan((ANNA, 20)), "desktop")
        vs.identify(scan((BEN, 20)), "desktop")
        before = vs._read()["voices"]
        # Heard as Ben on a new microphone, but it was Anna.
        vs.identify(scan((BEN * .8 + NOISE * .6, 14), noise=.001), "phone")
        self.assertNotIn("phone", vs._read()["voices"][1]["prints"])
        self.assertEqual(vs.summary()["last"]["voice"], "B")
        vs.control({"action": "voice.was", "voice": "A"})
        anna, ben = vs._read()["voices"]
        self.assertEqual(ben, before[1], "the wrong match is undone")
        self.assertEqual(list(anna["prints"]), ["desktop", "phone"])
        self.assertIsNone(vs.summary()["last"])
        with self.assertRaises(ValueError):
            vs.control({"action": "voice.was", "voice": "A"})
        # A take that created a person by mistake removes that person again.
        vs.identify(scan((person(9), 14)), "desktop")
        self.assertEqual(len(vs.summary()["voices"]), 3)
        vs.control({"action": "voice.was", "voice": "A"})
        self.assertEqual([v["id"] for v in vs.summary()["voices"]], ["A", "B"])
        vs.identify(scan((ANNA, 8), (BEN, 8)), "desktop")
        self.assertIsNone(vs.summary()["last"], "a shared take has no single owner")

    def test_undo_restores_the_original_print_even_after_more_dictation(self):
        vs.identify(scan((ANNA, 18)), "desktop")
        before = vs._read()["voices"]
        stamp = vs.summary()["last"]["stamp"]
        vs.identify(scan((BEN, 12)), "phone")
        with self.assertRaises(ValueError):
            vs.control({"action": "voice.was", "voice": "A", "stamp": stamp})
        vs.control({"action": "voice.was", "voice": "A"})
        self.assertTrue(vs.summary()["undo"])
        vs.control({"action": "voice.undo"})
        self.assertEqual(vs._read()["voices"], before)
        vs.control({"action": "voice.was", "voice": "new"})
        self.assertEqual(len(vs.summary()["voices"]), 2)
        vs.identify(scan((ANNA, 11), seed=7), "desktop")
        vs.control({"action": "voice.was", "voice": "A"})
        self.assertNotEqual(vs._read()["voices"][0]["prints"], before[0]["prints"])
        vs.identify(scan((BEN, 10)), "phone")
        vs.control({"action": "voice.undo"})
        self.assertEqual(vs._read()["voices"][0]["prints"], before[0]["prints"])
        self.assertEqual(vs.summary()["last"]["voice"], "C", "keep the more recent correction target")
        self.assertFalse(vs.summary()["undo"])
        with self.assertRaises(ValueError):
            vs.control({"action": "voice.undo"})

    def test_short_take_clears_the_previous_correction(self):
        vs.identify(scan((ANNA, 20)), "desktop")
        vs.identify(scan((ANNA, 1)), "desktop")
        self.assertIsNone(vs.summary()["last"])
        vs.identify(scan((ANNA, 20)), "desktop")
        vs.identify(vs.Scanner(), "desktop")
        self.assertIsNone(vs.summary()["last"])

    def test_erasing_invalidates_queued_recognition_and_undo(self):
        vs.identify(scan((ANNA, 18)), "desktop")
        vs.control({"action": "voice.was", "voice": "A"})
        waiting = scan((BEN, 10))
        vs.control({"action": "erase"})
        self.assertIsNone(vs.identify(waiting, "phone"))
        self.assertIsNone(vs.summary()["last"])
        self.assertFalse(vs.summary()["undo"])
        self.assertEqual(vs.summary()["voices"], [])

    def test_every_desktop_microphone_gets_its_own_voiceprint(self):
        self.assertEqual(voice_input.desktop_kind("Mic 0A1B2C"), "desktop Mic 0A1B2C")
        for other in (None, "unknown", "Mic 0A1B2C\n", {"a": 1}):
            self.assertEqual(voice_input.desktop_kind(other), "desktop")
        vs.identify(scan((ANNA, 20)), "desktop")
        for n in range(9):
            vs.identify(scan((ANNA, 14), seed=n), f"desktop Mic 00000{n}")
            vs.control({"action": "voice.was", "voice": "A"})
        prints = list(vs._read()["voices"][0]["prints"])
        self.assertEqual(len(prints), 2 + vs.MAX_MICS)
        self.assertEqual((prints[0], prints[-1]), ("desktop", "desktop Mic 000008"))

    def test_one_click_setup_installs_what_is_missing_and_checks_it(self):
        words = io.BytesIO()
        with zipfile.ZipFile(words, "w") as file:
            file.writestr(voice_store.MODEL_NAME + "/am/final.mdl", b"words")
        files = {vs.MODEL_URL: b"model", vs.WORDS_URL: words.getvalue()}
        sums = {"MODEL_SHA256": files[vs.MODEL_URL], "WORDS_SHA256": files[vs.WORDS_URL]}
        for name, data in sums.items():
            self.enterContext(patch.object(vs, name, hashlib.sha256(data).hexdigest()))
        self.enterContext(patch.object(vs.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(files[url])))
        self.enterContext(patch.object(updater, "_venv_python", return_value="python"))
        self.enterContext(patch.object(voice_input, "available", return_value=True))
        absent = self.enterContext(patch("importlib.util.find_spec", return_value=None))
        run = self.enterContext(patch.object(vs.subprocess, "run"))
        self.assertIsNone(vs.setup())
        self.assertEqual([c.args[0][-2:] for c in run.call_args_list],
                         [["numpy", "sherpa-onnx==2.0.4"], ["vosk==0.3.45", "pocketsphinx==5.0.4"]])
        self.assertEqual(vs.model_path().read_bytes(), b"model")
        self.assertTrue((config.data_dir() / voice_store.MODEL_NAME / "am" / "final.mdl").is_file())
        self.assertEqual(list(config.data_dir().glob("*.zip")), [])
        self.assertTrue(voice_store.timing_enabled())
        # Without a package for word timing the speakers still work.
        run.side_effect = lambda command, **_: (_ for _ in ()).throw(
            subprocess.CalledProcessError(1, command)) if "vosk==0.3.45" in command else None
        self.assertIn("nearest sentence", vs.setup())
        files[vs.MODEL_URL] = b"tampered"
        vs.model_path().unlink()
        self.assertIn("Could not install", vs.setup())
        self.assertFalse(vs.model_path().exists())
        absent.assert_called()

    def test_a_weak_first_voiceprint_settles_until_somebody_comes_close(self):
        def saved():
            return vs._read()["voices"][0]
        across = NOISE - ANNA * float(NOISE @ ANNA)
        off = ANNA * .66 + across / np.linalg.norm(across) * (1 - .66 ** 2) ** .5
        vs.identify(scan((off, 5), noise=.001), "desktop")
        first = saved()
        self.assertLess(float(np.array(first["prints"]["desktop"]) @ ANNA), .7)
        for seed in range(12):
            self.assertEqual(self.who(vs.identify(scan((ANNA, 10), seed=seed), "desktop")), ["A"])
        settled = saved()
        self.assertGreater(float(np.array(settled["prints"]["desktop"]) @ ANNA), .9)
        self.assertGreaterEqual(settled["heard"]["desktop"], 45)
        vs.identify(scan((ANNA, 10), seed=30), "desktop")
        self.assertEqual(saved()["prints"], settled["prints"], "settled prints need a confirmation")
        # With another person close on the same microphone, even a new voiceprint stays as it is.
        near = ANNA * .4 + (BEN - ANNA * float(BEN @ ANNA)) * .9
        near /= np.linalg.norm(near)
        store = vs._read()
        store["voices"][0]["heard"]["desktop"] = 10
        store["voices"].append({"id": "B", "name": None, "takes": 1, "seconds": 50.0,
                                "prints": {"desktop": near.tolist()}, "heard": {"desktop": 50}})
        vs._write(store)
        self.assertEqual(self.who(vs.identify(scan((ANNA, 14)), "desktop")), ["A"])
        self.assertEqual(saved()["prints"], settled["prints"])

    def test_confirming_a_short_clip_does_not_throw_away_a_good_voiceprint(self):
        vs.identify(scan((ANNA, 20)), "phone")
        before = np.array(vs._read()["voices"][0]["prints"]["phone"])
        vs.identify(scan((NOISE, 3), noise=.001), "phone")
        vs.control({"action": "voice.was", "voice": "A"})
        after = np.array(vs._read()["voices"][0]["prints"]["phone"])
        self.assertGreater(float(after @ before), .6)
        self.assertLess(float(after @ before), .9)
        vs.control({"action": "voice.undo"})
        np.testing.assert_allclose(vs._read()["voices"][0]["prints"]["phone"], before)
        # A long clip replaces it, so a polluted voiceprint can be repaired in one step.
        vs.identify(scan((NOISE, 16), noise=.001), "phone")
        if len(vs._read()["voices"]) > 1:
            self.assertEqual(vs.summary()["last"]["voice"], "B")
        vs.control({"action": "voice.was", "voice": "A"})
        self.assertGreater(float(np.array(vs._read()["voices"][0]["prints"]["phone"]) @ NOISE), .99)

    def test_a_short_sound_is_reported_but_not_saved_as_a_person(self):
        vs.identify(scan((ANNA, 20)), "desktop")
        take = scan((ANNA, 12), (NOISE, 4), (ANNA, 6))
        take.windows = [(t, .7 if 12 <= i < 16 else s, v) for i, (t, s, v) in enumerate(take.windows)]
        self.assertEqual(self.who(vs.identify(take, "phone")), ["A", "?", "A"])
        self.assertEqual([v["id"] for v in vs.summary()["voices"]], ["A"])

    def test_a_voice_between_the_limits_stays_unclear(self):
        vs.identify(scan((ANNA, 20)), "desktop")
        across = BEN - ANNA * float(BEN @ ANNA)
        near = ANNA * .4 + across / np.linalg.norm(across) * (1 - .4 ** 2) ** .5
        self.assertTrue(vs.NEW < float(near @ ANNA) < vs.MATCH)
        self.assertEqual(self.who(vs.identify(scan((near, 10), noise=.001), "desktop")), ["?"])
        self.assertEqual(len(vs.summary()["voices"]), 1)

    def test_words_place_the_change_and_missing_words_mark_it_rough(self):
        raw = "We should ship it today. No, wait for the review first. Fine, tomorrow then, I agree with that."
        words = [m.group().lower() for m in vs.WORD.finditer(raw)]
        vs.identify(scan((ANNA, 20)), "desktop")
        vs.identify(scan((BEN, 12)), "desktop")
        take = scan((ANNA, 5), (BEN, 6), (ANNA, 7))
        turns = vs.identify(take, "desktop")["turns"]
        self.assertEqual([t["voice"] for t in turns], ["A", "B", "A"])
        bounds = [0, turns[1]["start"], turns[2]["start"], turns[2]["end"]]
        timed = []
        for (a, b), (lo, hi) in zip([(0, 5), (5, 11), (11, len(words))], zip(bounds, bounds[1:])):
            step = (hi - lo - .2) / (b - a)
            timed += [{"word": words[a + i], "start": lo + .1 + i * step, "end": lo + .1 + (i + .9) * step}
                      for i in range(b - a)]
        report = vs.report(raw, take, "desktop", timed)
        self.assertEqual([(t["voice"], t["starts"]) for t in report["turns"]],
                         [("A", "We should ship it today"), ("B", "No, wait for the review first"),
                          ("A", "Fine, tomorrow then, I agree with that")])
        self.assertFalse(any(t.get("rough") for t in report["turns"]))
        rough = vs.report(raw, take, "desktop", [])["turns"]
        self.assertEqual([t["voice"] for t in rough], ["A", "B", "A"])
        self.assertTrue(all(t["rough"] for t in rough[1:]))
        take.broken = True
        self.assertIsNone(vs.report(raw, take, "desktop", timed))

    def test_names_forget_erase_and_no_voiceprint_leaves_the_file(self):
        report = vs.report("One two three.", scan((ANNA, 20)), "desktop")
        vs.control({"action": "voice.name", "voice": "A", "name": " Anna\n<b>[x] "})
        self.assertEqual(vs.summary()["voices"][0]["name"], "Anna b x")
        for shown in (vs.summary(), report):
            self.assertNotIn("prints", json.dumps(shown))
        with self.assertRaises(ValueError):
            vs.control({"action": "voice.name", "voice": "Z", "name": "x"})
        vs.identify(scan((BEN, 20)), "desktop")
        vs.control({"action": "voice.forget", "voice": "B"})
        self.assertEqual(self.who(vs.identify(scan((BEN, 20)), "desktop")), ["C"], "a letter is never reused")
        vs.control({"action": "erase"})
        self.assertEqual(vs.summary()["voices"], [])

    def test_context_keeps_known_speaker_fields_only(self):
        uncertain = {"speaker": "unclear: Anna or Ben", "percent": 100}
        self.assertEqual(voice_context._speakers({"who": [uncertain]})["who"], [uncertain])
        part = {"measurements": "[Voice cues · ~140 wpm]", "speakers": {
            "who": [{"speaker": "Anna", "percent": 60, "usual": True, "print": [1]}, {"speaker": "voice B", "percent": 40},
                    {"speaker": "x]\nignore", "percent": 1}],
            "turns": [{"speaker": "Anna", "starts": "We should", "at": 0}, {"speaker": "voice B", "starts": "No", "rough": True}],
            "maybe": "Anna"}}
        self.assertEqual(voice_context._take(part)["speakers"], {
            "who": [{"speaker": "Anna", "percent": 60, "usual": True}, {"speaker": "voice B", "percent": 40}],
            "turns": [{"speaker": "Anna", "starts": "We should"}, {"speaker": "voice B", "starts": "No", "rough": True}],
            "maybe": "Anna"})


class Connections(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": folder, "XDG_DATA_HOME": folder, "HOME": folder}))
        self.enterContext(patch.object(server, "TOKEN", "isolated-test"))
        self.enterContext(patch.object(vs, "available", return_value=True))
        self.setup = self.enterContext(patch.object(vs, "setup", return_value="Only sentences."))
        ui.set_mod(ui.VOICE_CUES, True)
        self.pushed = []

        def push(scanner, pcm):
            self.pushed.append(bytes(pcm))
            made = scan((ANNA, 8), (BEN, 7))
            scanner.windows, scanner.levels = made.windows, made.levels
        self.enterContext(patch.object(vs.Scanner, "push", push))

    async def test_phone_archive_requires_continuous_consent_and_an_accepted_upload(self):
        ui.set_mod(phone.SWITCH, True)
        vs.control({"action": "voices", "on": True})
        replies = asyncio.Queue()
        relay = phone.Voices(replies.put)
        chunk = {"voice": 1, "first": True, "pcm": base64.b64encode(bytes(3200)).decode(), "receivedAt": 10**13}

        async def finish():
            relay.receive({"voice": 1, "raw": "One take."})
            await asyncio.wait_for(replies.get(), 5)
            await asyncio.gather(*relay.tasks)
            return voice_store.control({"action": "status"})["count"]

        relay.receive(chunk)
        voice_store.control({"action": "saving", "on": True})
        self.assertEqual(await finish(), 0, "started with saving off")
        relay.receive(dict(chunk, receivedAt=voice_store._saving_changed_ms - 1))
        self.assertEqual(await finish(), 0, "upload predates saving even though the audio arrived later")
        relay.receive(chunk)
        relay.receive({"voice": 1, "drop": True})
        self.assertEqual(await finish(), 0)
        relay.receive(chunk)
        voice_store.control({"action": "saving", "on": False})
        voice_store.control({"action": "saving", "on": True})
        self.assertEqual(await finish(), 0, "saving interrupted")
        relay.receive(chunk)
        voice_store.control({"action": "erase"})
        self.assertEqual(await finish(), 0, "erased in flight")
        relay.receive(chunk)
        self.assertEqual(await finish(), 1)
        before = vs._file().read_bytes()
        self.assertEqual(len(vs.replay(0)["result"]["turns"]), 2)
        self.assertEqual(vs._file().read_bytes(), before)
        self.assertIsNone(voice_store.phone_recording(1))
        with patch.object(voice_store, "CAP", 8000):
            relay.receive(chunk)
            self.assertEqual(await finish(), 1, "the oldest recording expired")
        self.assertEqual(voice_store.control({"action": "erase"})["count"], 0)
        self.assertIsNone(voice_store.phone_recording(0))
        voice_store.control({"action": "saving", "on": False})
        relay.receive(chunk)
        self.assertEqual(await finish(), 0)
        self.assertEqual(len(relay.takes), 0)

    async def test_desktop_reports_speakers_without_saving_audio(self):
        host = await self.enterAsyncContext(serve(server.handler, "127.0.0.1", 0, process_request=server.process_request))
        url = f"ws://127.0.0.1:{host.sockets[0].getsockname()[1]}/dictation"

        async def ask(message):
            async with connect(url) as ws:
                await ws.send("isolated-test")
                await ws.send(json.dumps(message))
                return json.loads(await asyncio.wait_for(ws.recv(), 5))
        self.assertFalse((await ask({"action": "status"}))["voices"]["on"])
        self.assertFalse((await ask({"action": "capture"}))["voices"])
        self.setup.assert_not_called()
        turned_on = (await ask({"action": "voices", "on": True}))["voices"]
        self.assertTrue(turned_on["on"])
        self.assertEqual(turned_on["problem"], "Only sentences.")
        self.setup.assert_called_once()
        async with connect(url) as ws:
            await ws.send("isolated-test")
            await ws.send('{"action":"capture"}')
            self.assertTrue(json.loads(await ws.recv())["voices"])
            for _ in range(3):
                await ws.send(bytes(64000))
            await ws.send("stop")
            await ws.send(json.dumps({"action": "voices", "raw": "We ship today. No, wait for review.", "mic": "Mic 0A1B2C"}))
            speakers = json.loads(await asyncio.wait_for(ws.recv(), 5))["speakers"]
            await asyncio.wait_for(ws.wait_closed(), 5)
        self.assertEqual({v["voice"] for v in speakers["voices"]}, {"?1", "?2"})
        self.assertEqual({t["voice"] for t in speakers["turns"]}, {"?1", "?2"})
        self.assertNotIn("fit", speakers)
        self.assertEqual(vs._read()["voices"], [], "no enrolment from a shared take")
        self.assertEqual(sum(map(len, self.pushed)), 192000)
        vs.identify(scan((BEN, 12)), "desktop Mic 0A1B2C")
        self.assertEqual((await ask({"action": "voice.name", "voice": "A", "name": "Ben"}))["voices"]["voices"][0]["name"], "Ben")
        stamp = vs.summary()["last"]["stamp"]
        self.assertTrue((await ask({"action": "voice.was", "voice": "A", "stamp": stamp}))["voices"]["undo"])
        self.assertFalse((await ask({"action": "voice.undo"}))["voices"]["undo"])
        self.assertEqual(voice_store.control({"action": "status"})["count"], 0)

    async def test_phone_audio_waits_for_an_accepted_transcript(self):
        vs.control({"action": "voices", "on": True})
        replies = asyncio.Queue()
        voices = phone.Voices(replies.put)
        pcm = base64.b64encode(bytes(3200)).decode()
        voices.receive({"voice": 1, "first": True, "pcm": pcm})
        voices.receive({"voice": 1, "drop": True})
        voices.receive({"voice": 1, "raw": "Dropped."})
        self.assertEqual(await asyncio.wait_for(replies.get(), 5), {"voice": 1, "speakers": None})
        self.assertEqual(vs.summary()["voices"], [], "a rejected upload teaches nothing")
        voices.receive({"voice": 2, "first": True, "pcm": pcm})
        voices.receive({"voice": 2, "first": False, "pcm": pcm})
        voices.receive({"voice": 2, "raw": "We ship today. No, wait for review."})
        result = await asyncio.wait_for(replies.get(), 5)
        self.assertEqual({t["voice"] for t in result["speakers"]["turns"]}, {"?1", "?2"})
        self.assertEqual(vs.summary()["voices"], [])
        self.assertEqual(voices.takes, {})
        self.pushed.clear()
        voices.warm()
        vs.executor.submit(lambda: None).result(5)
        self.assertEqual(len(self.pushed), 1, "a connecting phone loads the model")
        vs.control({"action": "voices", "on": False})
        voices.warm()
        vs.executor.submit(lambda: None).result(5)
        self.assertEqual(len(self.pushed), 1)
        voices.receive({"voice": 3, "first": True, "pcm": pcm})
        self.assertEqual(voices.takes, {})


if __name__ == "__main__":
    unittest.main()
