"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const { webcrypto } = require("node:crypto");
const source = fs.readFileSync(require.resolve("../web/lib/delivery.js"), "utf8");
const text = "Please compare the first and last paragraphs.";
const note = "[Voice cues · median pitch 125 Hz · rising finish]";

function fixture() {
  class Socket {
    url = "ws://localhost:3000/ws?frameParts=1";
    send(input) { return input; }
  }
  const expire = [];
  const remember = vm.runInNewContext(source + "\nvoiceDelivery()", {
    window: { WebSocket: Socket }, URL, crypto: webcrypto, setTimeout: fn => expire.push(fn),
    Date: class extends Date { constructor() { super(2026, 4, 18, 6, 3); } },
  });
  const socket = new Socket();
  const send = frame => JSON.parse(socket.send(JSON.stringify(frame)));
  return { remember, expire, send, socket };
}
const message = { text, messageId: "msg", attachments: [] };
const frame = { _tag: "Request", tag: "orchestration.dispatchCommand", id: "4",
  payload: { type: "message.dispatch", commandId: "cmd", threadId: "one", createdBy: "user", ...message } };

test("start, steer, queue and retransmit carry one native record, leaving the draft alone", () => {
  for (const extra of [{}, { deliveryIntent: "steer" }, { explicitQueue: true }]) {
    const { remember, send } = fixture();
    const original = { version: 1, records: [{ kind: "mention", path: "README.md", contextId: "doc" }] };
    const request = { ...frame, payload: { ...frame.payload, ...extra, context: original } };
    remember("env:one", text, note);
    const sent = send(request);
    const [existing, voice] = sent.payload.context.records;
    assert.deepEqual(existing, original.records[0]);
    assert.equal(voice.payload.measurements, note);
    assert.equal(voice.payload.sentLocal, "06:03");
    assert.doesNotMatch(JSON.stringify(voice.payload), /2026|sleepy|tired/);
    assert.equal(sent.payload.text, text + " [Voice](t3-context://v1/voice-cues/" + voice.contextId + ")");
    assert.equal(request.payload.text, text);
    assert.deepEqual(send(request), sent);
    assert.deepEqual(send(sent), sent);
    assert.equal(send({ ...frame, payload: { ...frame.payload, messageId: "other" } }).payload.context, undefined);
  }
});

test("new chat attaches to the initial message only", () => {
  const { remember, send } = fixture();
  remember("draft", text, note);
  assert.deepEqual(send(frame), frame);
  const result = send({ ...frame, tag: "orchestration.launchThread",
    payload: { threadId: "new", commandId: "go", initialMessage: message } });
  assert.equal(result.payload.initialMessage.context.records[0].payload.measurements, note);
});

test("skip other threads, unrelated inputs, slash commands, stale or ambiguous drafts", () => {
  const { remember, send, expire, socket } = fixture();
  remember("env:one", text, note);
  for (const extra of [{ threadId: "two" }, { type: "queued-run.edit" }, { text: "/help" },
    { scheduledTaskId: "job" }, { guestMessageId: "guest" }, { text: text + " rewritten" },
    { context: { version: 2 } }, { context: { version: 1, records: Array(200).fill({}) } }]) {
    const input = { ...frame, payload: { ...frame.payload, ...extra } };
    assert.deepEqual(send(input), input);
  }
  assert.equal(socket.send("not JSON"), "not JSON");
  socket.url = "ws://localhost/dictation";
  assert.deepEqual(send(frame), frame);
  socket.url = "ws://localhost/ws";
  remember("other:one", text, note);
  assert.deepEqual(send(frame), frame);
  expire.forEach(fn => fn());
  assert.deepEqual(send(frame), frame);
});

test("a separate pasted paragraph does not erase the dictated cue", () => {
  const { remember, send } = fixture();
  remember("env:one", text, note);
  const result = send({ ...frame, payload: { ...frame.payload, text: text + "\n\nPasted text" } });
  assert.equal(result.payload.context.records[0].payload.scope, "dictated portion only");
});
