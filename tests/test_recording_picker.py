"""Exercise the local picker without reading pixels from the desktop."""
import asyncio
import json
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from dat3uzzo import screen_recorder as recorder


class RecordingPicker(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_quick_selection(self):
        subprocess.run(["node", "--test", str(Path(__file__).with_name("recording-picker.test.cjs"))], check=True)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_long_dictation_and_video(self):
        subprocess.run(["node", "--test", str(Path(__file__).with_name("recording-mic.test.cjs")),
                        str(Path(__file__).with_name("recording-turns.test.cjs")),
                        str(Path(__file__).with_name("recording-flow.test.cjs"))], check=True)

    async def test_old_source_request_skips_app_metadata(self):
        choices = {"window-22-3": "Sample"}
        with (patch.object(recorder.ui, "active", return_value=True),
              patch.object(recorder, "sources", return_value=choices),
              patch.object(recorder, "app_details", return_value={}) as info):
            for token, details in (("bad", True), ("test", False), ("test", True)):
                ws = AsyncMock()
                ws.recv.side_effect = [token, json.dumps({"action": "sources", "details": details})]
                await recorder.handler(ws, "test")
                if token == "bad":
                    ws.send.assert_not_called()
                else:
                    response = json.loads(ws.send.call_args.args[0])
                    self.assertEqual(response["sources"], choices)
                    self.assertEqual("apps" in response, details)
            info.assert_called_once_with(choices)

    async def test_only_visible_valid_sources_reach_the_worker(self):
        ws = AsyncMock()
        ws.close_code = None
        ws.wait_closed.side_effect = asyncio.Event().wait
        worker = Mock(returncode=0, wait=AsyncMock(), stdout=AsyncMock())
        worker.stdout.readline.return_value = b'{"id":"window-22-3","image":null}\n'
        with (patch.object(recorder, "_platform", return_value="windows"),
              patch.object(recorder.ui, "active", return_value=True),
              patch.object(recorder, "sources", return_value={"window-22-3": "Sample"}),
              patch.object(asyncio, "create_subprocess_exec", return_value=worker) as spawn):
            for ids in (None, [], ["window-22-4"], [False], ["main"], ["window-22-3"] * 7):
                await recorder.previews(ws, ids)
            spawn.assert_not_called()
            await recorder.previews(ws, ["window-22-3", "window-22-4", "window-22-3"])
            self.assertEqual(spawn.call_args.args[3:], ("window-22-3",))
            ws.send.assert_awaited_once()
            worker.wait.assert_awaited_once()
