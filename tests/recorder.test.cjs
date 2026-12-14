"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const { webcrypto } = require("node:crypto");
const screenContext = require("../web/screen-recorder.js");
const voice = fs.readFileSync(require.resolve("../web/lib/delivery.js"), "utf8");

const name = "Screen-window-mic-system-9876543210abcdef.mp4";
const file = { version: 1, kind: "file", name, label: name, mimeType: "video/mp4",
  attachmentId: "pending-1", contextId: "file_1" };
const spoken = "Inspect the recording.";
const text = spoken + " [" + name + "](t3-context://v1/file/file_1)";
const msg = { text, messageId: "m", context: { version: 1, records: [file] },
  attachments: [{ id: "pending-1", name, type: "file", mimeType: file.mimeType }] };
const base = { commandId: "c", threadId: "t" };
function frame(extra = {}) {
  return JSON.stringify({ _tag: "Request", tag: "orchestration.dispatchCommand",
    payload: { ...base, type: "message.dispatch", ...msg, ...extra } });
}

test("launch and steer preserve the clip, voice cues and draft, including a retry", () => {
  for (const launch of [true, false]) {
    class Socket {
      url = "ws://localhost/ws";
      send(data) { return screenContext(data) ?? data; }
    }
    const remember = vm.runInNewContext(voice + "\nvoiceDelivery()", {
      window: { WebSocket: Socket }, URL, crypto: webcrypto, setTimeout() {}
    });
    const data = launch ? JSON.stringify({ _tag: "Request", tag: "orchestration.launchThread",
      payload: { ...base, initialMessage: msg } }) : frame({ deliveryIntent: "steer" });
    remember(launch ? "draft" : "env:t", spoken, "Measured microphone", {});
    const socket = new Socket();
    const sent = socket.send(data);
    assert.equal(socket.send(data), sent);
    assert.equal(socket.send(sent), sent);
    const c = JSON.parse(sent).payload;
    const out = launch ? c.initialMessage : c;
    assert.deepEqual(out.attachments, msg.attachments);
    assert.ok(out.text.startsWith(text));
    const [existing, cues, recording] = out.context.records;
    assert.deepEqual(existing, file);
    assert.equal(cues.kind, "voice-cues");
    assert.equal(cues.payload.measurements, "Measured microphone");
    assert.equal(recording.kind, "screen-recording");
    assert.ok(out.text.includes("t3-context://v1/screen-recording/" + recording.contextId));
    assert.deepEqual(recording.payload.clips, [{ file: name, source: "window", audio: ["Microphone", "System output"] }]);
  }
});

test("no guidance for a removed clip, ordinary attachment, guest or automation", () => {
  for (const extra of [{ scheduledTaskId: "later" }, { senderThreadId: "other" },
    { text: "/help" }, { attachments: [] }, { guestMessageId: "guest" },
    { context: { version: 2, records: [file] } }, { context: { version: 1, records: Array(200).fill(file) } },
    { context: { version: 1, records: [{ ...file, name: "notes.mp4" }] } }])
    assert.equal(screenContext(frame(extra)), undefined);
  assert.equal(screenContext(new ArrayBuffer(16)), undefined);
});

test("video without dictation has no microphone track in its guide", () => {
  const name = "Screen-display-0123456789abcdef.mp4";
  const sent = screenContext(frame({ context: { version: 1, records: [{ ...file, name }] },
    attachments: [{ ...msg.attachments[0], name }] }));
  assert.deepEqual(JSON.parse(sent).payload.context.records[1].payload.clips[0].audio, []);
});
