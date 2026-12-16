"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const splitRecordingMic = require("../web/lib/recording-mic.js");

const limit = 300 * 16000;

function fixture(t, key = { prepared: {}, cloudProvider: "cloud" }) {
  const calls = [];
  const take = {
    get locale() { return "en"; },
    get streaming() { return this.stream; },
    async transcribe(uri, { signal }) {
      assert.equal(this, take);
      assert.equal(signal, controller.transcriptionAbortController.signal);
      const pcm = new Float32Array(await (await fetch(uri, { signal })).arrayBuffer());
      calls.push({ uri, samples: pcm.length, first: pcm[0], last: pcm.at(-1) });
      if (take.onCall) await take.onCall(calls.length);
      return " " + pcm[0] + " ";
    }
  };
  const controller = { transcription: take, transcriptionAbortController: new AbortController() };
  const session = { state: { phase: "recording" }, ownerKey: "env:thread",
    key: { ...key, grantId: "grant" }, controller };
  function recording(...frames) {
    const uri = URL.createObjectURL(new Blob(frames, { type: "application/octet-stream" }));
    t.after(() => URL.revokeObjectURL(uri));
    return uri;
  }
  const finish = uri => {
    session.state.phase = "transcribing";
    return take.transcribe(uri, { signal: controller.transcriptionAbortController.signal });
  };
  return { session, take, calls, recording, finish };
}

test("one native take starts batch transcription during capture and joins the exact tail once", async t => {
  const { session, take, calls, recording, finish } = fixture(t);
  const frame = new Float32Array(limit - 1);
  frame[0] = 1;
  const last = Float32Array.of(2, 3, 4);
  const uri = recording(frame, last);
  const started = Promise.withResolvers();
  take.onCall = () => started.resolve();
  splitRecordingMic(session, frame);
  const wrapped = take.transcribe;
  splitRecordingMic(session);
  assert.equal(take.transcribe, wrapped);
  assert.equal(calls.length, 0);
  splitRecordingMic(session, last);
  await started.promise;
  assert.equal(session.state.phase, "recording");
  assert.equal(calls.length, 1);
  assert.equal(await finish(uri), "1 3");
  assert.deepEqual(calls.map(c => [c.samples, c.first, c.last]), [[limit, 1, 2], [2, 3, 4]]);
  for (const call of calls) await assert.rejects(fetch(call.uri));
  assert.equal((await fetch(uri)).ok, true);
});

test("an exact boundary on device waits for the pending request without submitting it again", async t => {
  const { session, take, calls, recording, finish } = fixture(t, { prepared: null });
  const frame = new Float32Array(limit);
  frame[0] = 5;
  const gate = Promise.withResolvers();
  take.onCall = () => gate.promise;
  splitRecordingMic(session, frame);
  const result = finish(recording(frame));
  gate.resolve();
  assert.equal(await result, "5");
  assert.equal(calls.length, 1);
});

test("a failed batch stays retryable without resending successful audio", async t => {
  const { session, take, calls, recording, finish } = fixture(t);
  const a = new Float32Array(limit), b = new Float32Array(limit);
  a[0] = 1;
  b[0] = 2;
  const uri = recording(a, b, Float32Array.of(3));
  take.onCall = n => { if (n === 2) throw new Error("failed"); };
  splitRecordingMic(session, a);
  splitRecordingMic(session, b);
  await assert.rejects(finish(uri), /failed/);
  await assert.rejects(fetch(calls[1].uri));
  session.controller.transcriptionAbortController.abort();
  session.controller.transcriptionAbortController = new AbortController();
  assert.equal(await finish(uri), "1 2 3");
  assert.deepEqual(calls.map(c => c.first), [1, 2, 2, 3]);
});

test("the native batch Blob splits without a live worklet tap", async t => {
  const { session, recording, calls, finish } = fixture(t, { prepared: {} });
  const frame = new Float32Array(limit);
  frame[0] = 6;
  splitRecordingMic(session);
  assert.equal(await finish(recording(frame, Float32Array.of(7))), "6 7");
  assert.deepEqual(calls.map(c => c.samples), [limit, 1]);
});

test("a browser without Blob range support still sends only the outstanding audio", async t => {
  const { session, recording, calls, finish } = fixture(t);
  const frame = new Float32Array(limit);
  frame[0] = 4;
  const uri = recording(frame, Float32Array.of(5));
  const nativeFetch = fetch;
  t.mock.method(globalThis, "fetch", (url, options) => nativeFetch(url, { signal: options?.signal }));
  splitRecordingMic(session, frame);
  assert.equal(await finish(uri), "4 5");
  assert.deepEqual(calls.map(c => c.samples), [limit, 1]);
});

test("short dictation keeps its original URI and result", async t => {
  const { session, recording, calls, finish } = fixture(t);
  const frame = Float32Array.of(1, 2);
  const uri = recording(frame);
  splitRecordingMic(session, frame);
  assert.equal(await finish(uri), " 1 ");
  assert.equal(calls[0].uri, uri);
});

test("stale grants, changed owners and aborts stop the remaining requests", async t => {
  for (const invalidate of [
    s => { s.key.grantId = "different"; },
    s => { s.ownerKey = "other"; },
    s => { s.disposed = true; },
    s => s.controller.transcriptionAbortController.abort()
  ]) {
    const { session, take, calls, recording, finish } = fixture(t);
    take.onCall = () => invalidate(session);
    const frame = new Float32Array(limit);
    splitRecordingMic(session, frame);
    await assert.rejects(finish(recording(frame, Float32Array.of(8))));
    assert.equal(calls.length, 1);
    await assert.rejects(fetch(calls[0].uri));
  }
});

test("native streaming and unknown clients remain untouched", t => {
  const { session, take } = fixture(t);
  const original = take.transcribe;
  take.stream = {};
  splitRecordingMic(session, Float32Array.of(1));
  assert.equal(take.transcribe, original);
  take.stream = null;
  Object.freeze(take);
  for (const value of [session, null, {}, { controller: {} }]) splitRecordingMic(value);
  assert.equal(take.transcribe, original);
});

function install(session, AudioWorkletNode = class { port = new EventTarget(); }) {
  const ref = { input: { ownerKey: session.ownerKey }, session };
  const editor = { __reactFiber$test: { memoizedState: { memoizedState: { current: ref } } } };
  const page = {
    document: { querySelectorAll: () => [editor] },
    AudioWorkletNode, MessageEvent, Float32Array, Uint8Array, URL, fetch, Blob, DOMException
  };
  page.window = page;
  const script = ["../web/lib/recording-mic.js", "../web/long-dictation.js"]
    .map(file => fs.readFileSync(require.resolve(file), "utf8")).join("\n");
  vm.runInNewContext(script, page);
  session.state.phase = "preparing";
  return page;
}

test("standalone dictation sees the native microphone worklet without a video recorder", async t => {
  const { session, take, calls, recording, finish } = fixture(t);
  const page = install(session);
  const node = new page.AudioWorkletNode({}, "t3-pcm-capture");
  const meter = new page.AudioWorkletNode({}, "t3-pcm-capture", { processorOptions: { meterOnly: true } });
  session.state.phase = "recording";
  const frame = new Float32Array(8000).fill(0.5);
  const original = take.transcribe;
  meter.port.dispatchEvent(new MessageEvent("message", { data: frame }));
  assert.equal(take.transcribe, original);
  const started = Promise.withResolvers();
  take.onCall = () => started.resolve();
  const frames = Array(600).fill(frame);
  for (const data of frames) node.port.dispatchEvent(new MessageEvent("message", { data }));
  await started.promise;
  assert.equal(session.state.phase, "recording");
  session.state.phase = "transcribing";
  const tail = Float32Array.of(0.75);
  node.port.dispatchEvent(new MessageEvent("message", { data: tail }));
  node.port.dispatchEvent(new MessageEvent("message", { data: "stopped" }));
  assert.equal(await finish(recording(...frames, tail)), "0.5 0.75");
  assert.deepEqual(calls.map(c => c.samples), [limit, 1]);
});

function stable(session, duration = 300) {
  const connected = new Set(), nodes = [], input = {
    connect(node) { connected.add(node); }, disconnect(node) { connected.delete(node); }
  };
  const context = { createMediaStreamSource: () => input, destination: {} };
  let timer, limits = 0, stops = 0, packets = 0;
  class Worklet {
    constructor() {
      nodes.push(this);
      this.port = new EventTarget();
      this.port.postMessage = data => {
        this.active = data === "start";
        if (data === "stop") this.send("stopped");
      };
      this.port.close = () => { this.closed = true; };
    }
    send(data) {
      const event = new MessageEvent("message", { data });
      if (this === node) this.port.dispatchEvent(event);
      else this.port.onmessage(event);
    }
    connect() {}
    disconnect() {}
  }
  const recorder = { record({ forDuration }) {
    node.port.postMessage("start");
    timer = forDuration;
  } };
  const record = recorder.record;
  session.controller.dependencies = { recorder };
  const page = install(session, Worklet);
  const node = new page.AudioWorkletNode(context, "t3-pcm-capture", { channelCount: 1 });
  node.port.addEventListener("message", ({ data }) => {
    if (data === "limit") limits++;
    if (data === "stopped") stops++;
    if (data instanceof Float32Array) {
      packets++;
      session.controller.transcription.streaming?.feed(data);
    }
  });
  context.createMediaStreamSource({}).connect(node);
  recorder.record({ forDuration: duration });
  session.state.phase = "recording";
  return { node, nodes, timer, record, recorder, connected,
    counts: () => ({ limits, stops, packets }),
    rollover(index, chunk) {
      assert.equal(nodes[index].active, true);
      for (let i = 0; i < 600; i++) nodes[index].send(chunk);
      assert.ok(connected.has(nodes[index + 1]));
      assert.ok(!nodes[index + 1].active);
      nodes[index].active = false;
      nodes[index].send("limit");
      assert.equal(nodes[index + 1].active, true);
      assert.ok(!connected.has(nodes[index]));
    }
  };
}

test("stable bypasses only the known timer and passes successor audio and Stop through the same port", async t => {
  const { session, calls, finish, recording } = fixture(t);
  const s = stable(session);
  assert.equal(s.timer, undefined);
  assert.equal(s.recorder.record, s.record);
  const a = new Float32Array(8000).fill(0.125), b = new Float32Array(8000).fill(0.25);
  s.rollover(0, a);
  s.rollover(1, b);
  const last = Float32Array.of(0.5);
  s.nodes[2].send(last);
  s.node.port.postMessage("stop");
  assert.deepEqual(s.counts(), { limits: 0, stops: 1, packets: 1201 });
  assert.equal(await finish(recording(...Array(600).fill(a), ...Array(600).fill(b), last)), "0.125 0.25 0.5");
  assert.deepEqual(calls.map(c => c.samples), [limit, limit, 1]);
  assert.equal(s.connected.size, 0);
});

test("stable closes a full stream once and sends only later PCM through native batch", async t => {
  const { session, take, calls } = fixture(t, { prepared: {} });
  let streamed = 0, closed = 0;
  take.stream = {
    feed(data) { if (!closed) streamed += data.length; },
    async finish() { closed++; return "first"; }
  };
  const s = stable(session);
  s.rollover(0, new Float32Array(8000));
  assert.equal(streamed, limit);
  assert.equal(closed, 1);
  s.rollover(1, new Float32Array(8000).fill(0.5));
  session.state.phase = "transcribing";
  s.nodes[2].send(Float32Array.of(0.75));
  s.node.port.postMessage("stop");
  const text = await take.stream.finish({ signal: session.controller.transcriptionAbortController.signal });
  assert.equal(text, "first 0.5 0.75");
  assert.equal(closed, 1);
  assert.equal(streamed, limit);
  assert.deepEqual(calls.map(c => c.samples), [limit, 1]);
});

test("other limits still run native record, and cancelling a stable take releases its extra processor", t => {
  assert.equal(stable(fixture(t).session, 90).timer, 90);
  const { session } = fixture(t);
  const s = stable(session);
  s.rollover(0, new Float32Array(8000));
  session.controller.transcriptionAbortController.abort();
  assert.equal(s.nodes[1].closed, true);
  assert.equal(s.connected.size, 0);
});

test("stable keeps the native limit if a second worklet is unavailable", t => {
  const { session } = fixture(t);
  const s = stable(session);
  s.node.constructor = class { constructor() { throw new Error("Cannot connect"); } };
  s.node.send(new Float32Array(295 * 16000));
  s.node.send("limit");
  s.node.port.postMessage("stop");
  assert.deepEqual(s.counts(), { limits: 1, stops: 1, packets: 1 });
});
