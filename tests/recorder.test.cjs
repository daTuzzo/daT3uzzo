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

test("a browser clip names its tab source and its single mixed audio stream", () => {
  const name = "Screen-tab-mic-system-mix-0123456789abcdef.webm";
  const sidecar = { ...file, name: "System-audio-0123456789abcdef.txt", mimeType: "text/plain",
    attachmentId: "pending-2", contextId: "file_2" };
  const sent = screenContext(frame({
    context: { version: 1, records: [{ ...file, name, mimeType: "video/webm" }, sidecar] },
    attachments: [{ ...msg.attachments[0], name, mimeType: "video/webm" },
      { id: "pending-2", name: sidecar.name, type: "file", mimeType: "text/plain" }]
  }));
  const out = JSON.parse(sent).payload;
  const recording = out.context.records.at(-1);
  assert.equal(recording.contextId, "sr_0123456789abcdef");
  assert.deepEqual(recording.payload.clips, [{ file: name, source: "tab",
    audio: ["Microphone and shared audio, mixed in one stream"], systemTranscriptFile: sidecar.name }]);
});

test("only a matching, attached transcript travels with its system track", () => {
  const sidecar = { ...file, mimeType: "text/plain", attachmentId: "pending-2", contextId: "file_2",
    name: "System-audio-9876543210abcdef.txt" };
  const attached = { id: sidecar.attachmentId, name: sidecar.name, type: "file", mimeType: sidecar.mimeType };
  for (const [description, extra, linked] of [
    ["present", attached, true], ["removed", null, false],
    ["replaced", { ...attached, id: "other" }, false]
  ]) {
    const data = frame({ attachments: extra ? [...msg.attachments, extra] : msg.attachments,
      context: { version: 1, records: [file, sidecar] } });
    const out = JSON.parse(screenContext(data)).payload;
    assert.equal(out.context.records.at(-1).payload.clips[0].systemTranscriptFile,
      linked ? sidecar.name : undefined, description);
    assert.ok(out.text.startsWith(text));
  }
});

test("adding a system transcript leaves microphone timing and word count unchanged", () => {
  function measure(withTranscript) {
    class Socket {
      url = "ws://localhost/ws";
      send(data) { return screenContext(data) ?? data; }
    }
    const remember = vm.runInNewContext(voice + "\nvoiceDelivery()", {
      window: { WebSocket: Socket }, URL, crypto: webcrypto, setTimeout() {}
    });
    const name = "System-audio-9876543210abcdef.txt";
    const sidecar = { ...file, name, mimeType: "text/plain", attachmentId: "sidecar", contextId: "file_2" };
    const data = frame(withTranscript ? {
      text: text + " [" + name + "](t3-context://v1/file/file_2)",
      attachments: [...msg.attachments, { id: "sidecar", name, type: "file", mimeType: sidecar.mimeType }],
      context: { version: 1, records: [file, sidecar] }
    } : {});
    remember("env:t", spoken, "Measured microphone", { wordCount: 3, spokenMilliseconds: 1500, paceWpm: 120 });
    const records = JSON.parse(new Socket().send(data)).payload.context.records;
    return records.find(record => record.kind === "voice-cues").payload;
  }
  const combined = measure(true);
  assert.equal(combined.estimates.paceWpm, 120);
  assert.deepEqual(combined, measure(false));
});

test("system transcription uses the existing destination and leaves the mic session alone", async () => {
  const { systemTranscript } = screenContext;
  const key = { prepared: {}, grantId: "current" }, signal = new AbortController().signal;
  const pcm = [Int16Array.of(-32768, 0).buffer, Int16Array.of(8192).buffer];
  const events = [];
  let fail = false, uri;
  class Session {
    constructor(key) { this.key = key; }
    controller = { dependencies: {
      getTranscriber: () => ({ prepare: async options => {
        assert.equal(this.key, key);
        assert.equal(options.signal, signal);
        assert.equal(this.target.readContext().cleanup, false);
        assert.equal(this.target.readContext().clientSettings.speechStreaming, false);
        assert.equal(this.target.commitDraft, undefined);
        events.push("prepare");
        return { transcribe: async url => {
          events.push("transcribe");
          uri = url;
          assert.deepEqual([...new Float32Array(await (await fetch(url)).arrayBuffer())], [-1, 0, 0.25]);
          if (fail) throw new Error("unavailable");
          return " Playback ";
        } };
      } }),
      releaseRecording: () => events.push("release")
    } };
    dispose() { this.disposed = true; events.push("dispose"); }
  }
  const session = new Session(key);
  const ref = { session, input: { ownerKey: "env:t" }, clientSettings: { speechStreaming: true } };
  assert.equal(await systemTranscript(ref, [new ArrayBuffer(16)], signal, () => true), "");
  await assert.rejects(systemTranscript(ref, pcm, signal, () => false));
  assert.deepEqual(events, []);
  assert.equal(await systemTranscript(ref, pcm, signal, () => true), "Playback");
  assert.deepEqual(events, ["prepare", "release", "transcribe", "dispose"]);
  await assert.rejects(fetch(uri));
  fail = true;
  await assert.rejects(systemTranscript(ref, pcm, signal, () => true), /unavailable/);
  assert.equal(events.at(-1), "dispose");
  await assert.rejects(fetch(uri));
  assert.equal(session.disposed, undefined);
  assert.equal(session.target, undefined);
  assert.equal(ref.clientSettings.speechStreaming, true);
});

test("the guide asks for frames stamped with their clip time on every platform", () => {
  for (const name of ["Screen-window-mic-0123456789abcdef.mp4", "Screen-display-0123456789abcdef.mp4",
    "Screen-tab-mic-system-mix-0123456789abcdef.webm"]) {
    const sent = screenContext(frame({ context: { version: 1, records: [{ ...file, name }] },
      attachments: [{ ...msg.attachments[0], name }] }));
    const { guide } = JSON.parse(sent).payload.context.records.at(-1).payload;
    assert.match(guide, /Burn each image's clip time into the image itself/);
    assert.match(guide, /text='%\{pts\\:hms\}'/);
    assert.match(guide, /If drawtext is missing, stamp the time with another local tool/);
    assert.match(guide, /Never inspect a frame without its time/);
    assert.match(guide, /Cite the burned-in times/);
  }
});
