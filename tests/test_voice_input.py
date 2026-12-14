"""Exercise the local protocol with a private test directory and synthetic PCM."""
import asyncio
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from dat3uzzo import config, phone, server, ui, voice_alignment, voice_context, voice_input, voice_store


class WordAlignment(unittest.TestCase):
    def test_both_decoders_must_place_the_peak_inside_the_same_word(self):
        pcm = bytes(32000)
        first = dict(word="check", start=.04, end=.30, conf=.95)
        last = dict(word="this", start=.31, end=.59, conf=.94)
        with patch.object(voice_alignment, "_decoder") as factory:
            decoder = factory.return_value
            def run(words, text="Check this."):
                return voice_alignment.desktop(text, [9], pcm, words)

            for words in ([dict(first, conf=.7), last], [first, dict(last, conf=.5)],
                          [dict(first, end=.21), last], [first, dict(last, start=.15)],
                          [first, dict(last, end=1.1)], [first, dict(last, start=.75, end=.95)]):
                self.assertEqual(run(words), [])
            self.assertEqual(run([first, last], "Check that."), [])
            factory.assert_not_called()
            decoder.seg.return_value = [SimpleNamespace(word="check", start_frame=0, end_frame=29),
                                        SimpleNamespace(word="this", start_frame=31, end_frame=59)]
            self.assertEqual(run([first, last]), [{"i": 9, "words": [first, last]}])
            decoder.set_align_text.assert_called_once_with("check this")
            decoder.seg.return_value[0].end_frame = 19
            self.assertEqual(run([first, last]), [])
            self.assertEqual(voice_alignment.desktop("Check this", [True, -1, 150], pcm, [first, last]), [])


class DictationConnection(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": folder}))
        self.enterContext(patch.object(server, "TOKEN", "isolated-test"))
        ui.set_mod(ui.VOICE_CUES, True)
        voice_store.control({"action": "saving", "on": True})
        host = await self.enterAsyncContext(serve(server.handler, "127.0.0.1", 0,
                                                  process_request=server.process_request))
        self.url = f"ws://127.0.0.1:{host.sockets[0].getsockname()[1]}/dictation"

    async def test_exact_context_by_thread_message_and_cli(self):
        self.enterContext(patch.dict(os.environ, {"DAT3UZZO_T3_HOME": os.environ["LOCALAPPDATA"],
                                                  "T3CODE_THREAD_ID": "one",
                                                  "DAT3UZZO_PORT": str(urlsplit(self.url).port),
                                                  "PYTHONIOENCODING": "utf-8"}))
        server.TOKEN = config.token()
        voice_context.clear()
        self.addCleanup(voice_context.clear)
        notes = "[Voice cues · ~140 wpm · rising finish]"
        text = "Please check this\none carefully."
        data = {"action": "context.put", "digest": hashlib.sha256(text.encode()).hexdigest(), "note": notes}
        folder = config.t3_home() / "userdata"
        folder.mkdir()
        db = self.enterContext(closing(sqlite3.connect(folder / "statev2.sqlite")))
        db.execute("""CREATE TABLE orchestration_v2_projection_messages(
                   thread_id, message_id, created_at, role, payload_json)""")

        def add(owner, key, words=text, offset=0, role="user"):
            created = datetime.fromtimestamp(time.time() + offset, timezone.utc).isoformat()
            db.execute("INSERT INTO orchestration_v2_projection_messages VALUES(?,?,?,?,?)",
                       (owner, key, created, role, json.dumps({"text": words})))
            db.commit()

        async def send(payload):
            async with connect(self.url) as ws:
                await ws.send(server.TOKEN)
                await ws.send(json.dumps(payload))
                return json.loads(await ws.recv())

        add("two", "other")
        add("one", "old", offset=-1000)
        add("one", "edited", text + " more")
        add("one", "reply", role="assistant")
        self.assertEqual(await send(dict(data, thread="one")), {"ok": True})
        for mid in ("other", "old", "edited", "reply", "absent"):
            self.assertIsNone(voice_context.lookup(message=mid))
        add("one", "sent", " " + text.replace("\n", "\r\n") + " ")
        timed = (await send({"action": "context.lookup", "message": "sent"}))["note"]
        when = db.execute("SELECT created_at FROM orchestration_v2_projection_messages WHERE message_id='sent'").fetchone()[0]
        self.assertEqual(timed, notes[:-1] + datetime.fromisoformat(when).astimezone().strftime(" · sent %H:%M host local time]"))
        command = await asyncio.create_subprocess_exec(
            sys.executable, str(config.PROJECT_ROOT / "tools/voice-context.py"), stdout=asyncio.subprocess.PIPE)
        output, _ = await command.communicate()
        self.assertEqual(output.decode().strip(), timed)
        db.executescript("""
            CREATE TABLE orchestration_v2_projection_threads(thread_id, active_provider_thread_id);
            CREATE TABLE orchestration_v2_projection_provider_threads(thread_id, provider_thread_id, payload_json);
            INSERT INTO orchestration_v2_projection_threads VALUES('one', 'connected');
            INSERT INTO orchestration_v2_projection_provider_threads VALUES(
              'one', 'connected', '{"nativeThreadRef":{"nativeId":"session"}}');
        """)

        async def hook(name="UserPromptSubmit", prompt=text, session="session"):
            command = await asyncio.create_subprocess_exec(
                sys.executable, str(config.PROJECT_ROOT / "tools/voice-context.py"), "--hook",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
            output, _ = await command.communicate(json.dumps({
                "hook_event_name": name, "prompt": prompt, "session_id": session
            }).encode())
            self.assertEqual(command.returncode, 0)
            return json.loads(output)

        for event in ("UserPromptSubmit", "BeforeAgent"):
            result = (await hook(event))["hookSpecificOutput"]
            self.assertEqual(result["hookEventName"], event)
            self.assertIn(timed, result["additionalContext"])
            self.assertNotIn(text, result["additionalContext"])
        self.assertEqual(await hook(prompt="A different request"), {})
        self.assertEqual(await hook(session="unknown"), {})
        self.assertEqual(await hook(name="Stop"), {})
        self.assertEqual(await hook(prompt=text + notes), {})
        voice_context.clear()
        estimates = {"quality": "uncertain", "flags": ["low bandwidth"], "medianHz": 121.5}
        self.assertTrue(voice_context.put(dict(data, estimates=estimates), from_relay=True))
        fallback = (await hook())["hookSpecificOutput"]["additionalContext"]
        self.assertIn('"medianHz": 121.5', fallback)
        self.assertIn('"sentLocal":', fallback)
        self.assertIn('"low bandwidth"', fallback)
        self.assertNotIn(text, fallback)
        add("one", "repeat", offset=1)
        self.assertIsNone(voice_context.lookup(thread="one"))
        voice_context.clear()
        add("phone", "mobile", offset=2)
        self.assertTrue(voice_context.put(data))
        self.assertEqual(voice_context.lookup(thread="phone"), notes)
        self.assertIsNone(voice_context.lookup(thread="two"))
        voice_context.clear()
        for _ in range(2):
            voice_context.put(data)
        self.assertIsNone(voice_context.lookup(message="mobile"))
        voice_context.clear()
        voice_context.put(data)
        with patch.object(voice_context.time, "time", return_value=time.time() + 86401):
            self.assertIsNone(voice_context.lookup(message="mobile"))
        self.assertFalse(voice_context.put(dict(data, note="unrelated text")))
        context_id = "vc_" + "a" * 24
        payload = {"text": text + f" [Voice](t3-context://v1/voice-cues/{context_id})",
                   "context": {"records": [{"kind": "voice-cues", "contextId": context_id,
                                            "payload": {"measurements": notes[:-1] + " · possible emphasis at 3.1s (+7 dB)]"}}]}}
        db.execute("INSERT INTO orchestration_v2_projection_messages VALUES(?,?,?,?,?)",
                   ("one", "attached", datetime.now(timezone.utc).isoformat(), "user", json.dumps(payload)))
        db.commit()
        voice_context.clear()
        self.assertEqual(voice_context.lookup(message="attached"), notes)
        self.assertEqual(await hook(prompt=payload["text"]), {})
        records = payload["context"]["records"]
        parts = [{"range": {"start": i * 10, "end": i * 10 + 5}, "take": i + 1,
                  "measurements": notes, "estimates": dict(estimates, recordedLocal=f"09:0{i}:00",
                                                           paceWpm=100 + i, arbitrary="exclude"),
                  "source": {"device": "iPhone", "microphone": "private name", "inputKey": "exclude"}}
                 for i in range(3)]
        records[0]["payload"] = {"scope": "dictated portion only", "segments": parts[:2]}
        second = "vc_" + "b" * 24
        records.append({"kind": "voice-cues", "contextId": second, "payload": parts[2]})
        payload["text"] += f" [Voice](t3-context://v1/voice-cues/{second})"
        db.execute("INSERT INTO orchestration_v2_projection_messages VALUES(?,?,?,?,?)",
                   ("one", "mixed", datetime.now(timezone.utc).isoformat(), "user", json.dumps(payload)))
        db.commit()
        groups = await send({"action": "context.lookup", "message": "mixed"})
        self.assertEqual(groups["scope"], "dictated portion only")
        self.assertEqual([p["estimates"]["paceWpm"] for p in groups["segments"]], [100, 101, 102])
        self.assertEqual(groups["segments"][1]["estimates"]["recordedLocal"], "09:01:00")
        self.assertEqual(groups["segments"][2]["source"], {"device": "iPhone", "microphone": "unknown"})
        self.assertNotIn("exclude", json.dumps(groups))
        self.assertNotIn(text, json.dumps(groups))
        # The recorder adds its reference after the voice links when the draft is sent.
        recording = "sr_0123456789abcdef"
        records.append({"kind": "screen-recording", "contextId": recording, "payload": {}})
        payload["text"] += f"\n\n[Recording](t3-context://v1/screen-recording/{recording})"
        for mid, suffix in (("clip", ""), ("edited-clip", " more text")):
            db.execute("INSERT INTO orchestration_v2_projection_messages VALUES(?,?,?,?,?)",
                       ("one", mid, datetime.now(timezone.utc).isoformat(), "user",
                        json.dumps(dict(payload, text=payload["text"] + suffix))))
        db.commit()
        clip = await send({"action": "context.lookup", "message": "clip"})
        self.assertEqual(clip.get("segments"), groups["segments"])
        self.assertIsNone(voice_context.lookup(message="edited-clip"))
        self.assertEqual(voice_store.control({"action": "status"})["count"], 0)

    async def capture(self):
        ws = await self.enterAsyncContext(connect(self.url))
        await ws.send(server.TOKEN)
        await ws.send('{"action":"capture"}')
        self.assertTrue(json.loads(await ws.recv())["saving"])
        await ws.send(bytes(16000))
        return ws

    async def test_switch_origin_and_authentication(self):
        url = urlsplit(self.url)
        self.assertEqual(server._route(url, "allowed").status_code, 403)
        async with connect(self.url) as ws:
            await ws.send("incorrect")
            with self.assertRaises(ConnectionClosed):
                await ws.recv()
        ui.set_master(False)
        self.assertEqual(server._route(url, "local").status_code, 503)

    async def test_cancel_incomplete_and_disabled(self):
        ws = await self.capture()
        await ws.close()
        ws = await self.capture()
        await ws.send("stop")
        await ws.send('{"action":"commit","bytes":42}')
        with self.assertRaises(ConnectionClosed):
            await ws.recv()
        ws = await self.capture()
        ui.set_mod(ui.VOICE_CUES, False)
        await ws.send("stop")
        with self.assertRaises(ConnectionClosed):
            await ws.recv()
        self.assertEqual(voice_store.control({"action": "status"})["count"], 0)

    async def test_forced_alignment_does_not_require_saving(self):
        voice_store.control({"action": "saving", "on": False})
        voice_store.control({"action": "timing", "on": True})
        words = [{"word": "check", "start": .1, "end": .42, "conf": 1}]
        matches = [{"i": 10, "words": words}]
        with patch.object(voice_input, "available", return_value=True), \
                patch("importlib.util.find_spec", return_value=True), \
                patch.object(voice_input, "recognize", side_effect=[(None, words), (None, [])]), \
                patch.object(voice_input.voice_alignment, "desktop", return_value=matches) as align:
            async with connect(self.url) as ws:
                await ws.send(server.TOKEN)
                await ws.send('{"action":"capture"}')
                self.assertTrue(json.loads(await ws.recv())["align"])
                await ws.send(bytes(16000))
                await ws.send("stop")
                self.assertEqual(json.loads(await ws.recv())["words"], words)
                await ws.send('{"action":"align","raw":"check this","peaks":[10]}')
                self.assertEqual(json.loads(await ws.recv()), {"aligned": matches})
                align.assert_called_once_with("check this", [10], bytes(16000), words)
        self.assertEqual(voice_store.control({"action": "status"})["count"], 0)

    async def test_timing_preference_gates_phone_without_saving_or_loading_a_decoder(self):
        with patch.object(phone, "configured", return_value=True), patch.object(voice_input, "available", return_value=True), \
                patch.object(voice_input, "_model") as model, patch.object(phone, "find_spec", return_value=True), \
                patch.object(voice_alignment, "align", return_value=[]) as align:
            data = {"raw": "Check this.", "windows": [{"i": 9, "pcm": "AAA="}]}
            self.assertEqual(phone._align(data), [])
            model.assert_not_called()
            voice_store.control({"action": "timing", "on": True})
            phone._align(data)
            align.assert_called_once_with("Check this.", [(9, bytes(2))], model=model.return_value)
            voice_store.control({"action": "timing", "on": False})
            phone._align(data)
            model.assert_called_once()
            self.assertEqual(voice_store.control({"action": "status"})["count"], 0)

    async def test_commit_queued_during_alignment_survives_decoder_failure(self):
        voice_store.control({"action": "timing", "on": True})
        with patch.object(voice_input, "available", return_value=True), \
                patch("importlib.util.find_spec", return_value=True), \
                patch.object(voice_input, "recognize", return_value=(None, [])), \
                patch.object(voice_alignment, "desktop", side_effect=RuntimeError):
            ws = await self.capture()
            await ws.send("stop")
            await ws.send('{"action":"align","raw":"check this","peaks":[10]}')
            await ws.send(json.dumps(dict(action="commit", bytes=16000, id="a"*32,
                                          raw="check this", cleaned="Check this.", measurements=None)))
            self.assertEqual(json.loads(await ws.recv()), {"aligned": []})
            self.assertEqual(json.loads(await ws.recv()), {"saved": True})

    async def test_training_requires_eligible_examples(self):
        with patch.object(voice_input, "train") as run:
            async with connect(self.url) as ws:
                await ws.send(server.TOKEN)
                await ws.send('{"action":"train"}')
                with self.assertRaises(ConnectionClosed):
                    await ws.recv()
            run.assert_not_called()

    async def test_commit_and_no_audio_readback(self):
        ws = await self.capture()
        await ws.send("stop")
        await ws.send(json.dumps(dict(action="commit", bytes=16000, id="a"*32,
                                      raw="test one", cleaned="Test one.", measurements=None,
                                      draft="typed text")))
        self.assertEqual(json.loads(await ws.recv()), {"saved": True})
        with voice_store.archive() as db:
            data, pcm = db.execute("SELECT data,pcm FROM samples").fetchone()
            self.assertNotIn("typed text", data)
            self.assertEqual(len(pcm), 16000)
        async with connect(self.url) as ws:
            await ws.send(server.TOKEN)
            await ws.send('{"action":"status"}')
            status = json.loads(await ws.recv())
            self.assertEqual(status["count"], 1)
            self.assertFalse({"data", "pcm", "raw", "cleaned"} & set(status))
