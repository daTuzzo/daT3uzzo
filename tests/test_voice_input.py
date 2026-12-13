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
from unittest.mock import patch
from urllib.parse import urlsplit

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from dat3uzzo import config, server, ui, voice_context, voice_input, voice_store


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
                                            "payload": {"measurements": notes}}]}}
        db.execute("INSERT INTO orchestration_v2_projection_messages VALUES(?,?,?,?,?)",
                   ("one", "attached", datetime.now(timezone.utc).isoformat(), "user", json.dumps(payload)))
        db.commit()
        voice_context.clear()
        self.assertEqual(voice_context.lookup(message="attached"), notes)
        self.assertEqual(await hook(prompt=payload["text"]), {})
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
