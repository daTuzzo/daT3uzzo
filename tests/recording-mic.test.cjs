"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const splitRecordingMic = require("../web/lib/recording-mic.js");

const limit = 300 * 16000;
const timeline = Symbol.for("daT3uzzo.recordingTimeline");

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

test("a short partial response recovers the exact tail from the original recording", async t => {
  const { session, recording, calls, finish } = fixture(t);
  const frame = new Float32Array(limit).fill(1);
  const uri = recording(frame, Float32Array.of(2, 3));
  const nativeFetch = fetch;
  let ranges = 0;
  t.mock.method(globalThis, "fetch", async (url, options) => {
    if (url !== uri || !options?.headers?.Range) return nativeFetch(url, options);
    ranges++;
    // Some Blob implementations omit the inclusive end byte even on a 206.
    return new Response(new Uint8Array(7), { status: 206 });
  });
  splitRecordingMic(session, frame);
  assert.equal(await finish(uri), "1 2");
  assert.equal(ranges, 1);
  assert.deepEqual(calls.map(c => [c.samples, c.first, c.last]), [[limit, 1, 1], [2, 2, 3]]);
});

test("a truncated original cannot replace a broken partial response", async t => {
  const { session, recording, calls, finish } = fixture(t);
  const frame = new Float32Array(limit);
  const uri = recording(frame, Float32Array.of(8));
  const nativeFetch = fetch;
  let first = true;
  t.mock.method(globalThis, "fetch", async (url, options) => {
    if (url !== uri) return nativeFetch(url, options);
    if (first) {
      first = false;
      return nativeFetch(url, options);
    }
    return new Response(new Uint8Array(3), { status: options.headers ? 206 : 200 });
  });
  splitRecordingMic(session, frame);
  await assert.rejects(finish(uri), /Incomplete microphone audio/);
  assert.equal(calls.length, 1);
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

test("video sends timed speech while recording and flushes the last packet after Stop", async t => {
  const { session, calls, take, recording, finish } = fixture(t);
  const page = install(session);
  const node = new page.AudioWorkletNode({}, "t3-pcm-capture");
  const heard = [], recorded = [], started = Promise.withResolvers(), gate = Promise.withResolvers();
  let tail;
  take[timeline] = {
    split(pcm, final) {
      heard.push([pcm.length, final]);
      if (final) return [tail];
      if (!pcm[0]) return [];
      if (pcm[0] === 1) return [{ start: 0, end: 1, pcm }];
      tail = { start: 3, end: 4, pcm };
      return [];
    },
    record({ start, end }, text) { recorded.push([start, end, text]); }
  };
  take.onCall = n => { if (n === 1) { started.resolve(); return gate.promise; } };
  const send = data => node.port.dispatchEvent(new MessageEvent("message", { data }));
  const frames = [new Float32Array(16000).fill(1), new Float32Array(32000), new Float32Array(16000).fill(2)];
  session.state.phase = "recording";
  send(frames[0]);
  await started.promise;
  send(frames[1]);
  session.state.phase = "transcribing";
  send(frames[2]);
  send("stopped");
  const text = finish(recording(...frames));
  assert.equal(calls.length, 1);
  gate.resolve();
  assert.equal(await text, "1 2");
  assert.deepEqual(heard, [[16000, false], [32000, false], [16000, false], [0, true]]);
  assert.deepEqual(recorded, [[0, 1, "1"], [3, 4, "2"]]);
  assert.deepEqual(calls.map(c => c.samples), [16000, 16000]);
});

test("video resumes at a failed segment without repeating successful requests or timestamps", async t => {
  const { session, calls, take, recording, finish } = fixture(t, { prepared: null });
  let flushes = 0;
  const recorded = [];
  take[timeline] = {
    split(pcm, final) {
      if (final) { flushes++; return [{ start: 9, end: 10, pcm: Float32Array.of(3) }]; }
      return [{ start: 1, end: 2, pcm: pcm.slice(0, 1) }, { start: 4, end: 5, pcm: pcm.slice(1, 2) }];
    },
    record(segment, text) { recorded.push([segment.start, text]); }
  };
  take.onCall = n => { if (n === 2) throw new Error("offline"); };
  const audio = Float32Array.of(1, 2, 3), uri = recording(audio);
  splitRecordingMic(session, audio);
  await assert.rejects(finish(uri), /offline/);
  session.controller.transcriptionAbortController.abort();
  session.controller.transcriptionAbortController = new AbortController();
  assert.equal(await finish(uri), "1 2 3");
  assert.equal(flushes, 1);
  assert.deepEqual(calls.map(c => c.first), [1, 2, 2, 3]);
  assert.deepEqual(recorded, [[1, "1"], [4, "2"], [9, "3"]]);
  for (const call of calls) await assert.rejects(fetch(call.uri));
});

test("video waits for the native batch decision unless local streaming is already disabled", async t => {
  for (const mode of ["forced", "batch", "stream"]) {
    const { session, take, calls, recording, finish } = fixture(t, { prepared: {} });
    const started = Promise.withResolvers(), recorded = [];
    take[timeline] = {
      batch: mode === "forced",
      split: (pcm, final) => final ? [] : [{ start: 1, end: 2, pcm }],
      record: (segment, text) => recorded.push(text)
    };
    take.onCall = () => started.resolve();
    const frame = Float32Array.of(1);
    splitRecordingMic(session, frame);
    if (mode === "forced") await started.promise;
    else await new Promise(setImmediate);
    assert.equal(calls.length, mode === "forced" ? 1 : 0);
    if (mode === "stream") {
      take.stream = { finish: async () => "native" };
      splitRecordingMic(session, frame);
      assert.equal(await take.streaming.finish(), "native");
      assert.deepEqual(calls, []);
      assert.deepEqual(recorded, []);
    } else {
      assert.equal(await finish(recording(frame)), "1");
      assert.deepEqual(recorded, ["1"]);
      assert.equal(calls.length, 1);
    }
  }
});

test("a quiet video or blank recognition creates no microphone transcript entries", async t => {
  for (const quiet of [true, false]) {
    const { session, take, recording, finish } = fixture(t);
    const recorded = [];
    let sent = 0;
    take.transcribe = async () => { sent++; return "  "; };
    take[timeline] = {
      split: (pcm, final) => final || quiet ? [] : [{ start: 0, end: 1, pcm }],
      record: (segment, text) => recorded.push(text)
    };
    const frame = Float32Array.of(0);
    session.state.phase = "transcribing";
    splitRecordingMic(session, frame);
    assert.equal(await finish(recording(frame)), "");
    assert.equal(sent, quiet ? 0 : 1);
    assert.deepEqual(recorded, []);
  }
});

test("video uses the recording splitter's sample clock across a real pause", async t => {
  const { session, take, calls, recording, finish } = fixture(t);
  const recorded = [];
  take[timeline] = {
    split: require("../web/lib/recording-turns.js")(),
    record: ({ start, end }, text) => recorded.push([start, end, text])
  };
  const pcm = new Float32Array(24000).fill(0.5, 0, 4800).fill(0.25, 20800);
  splitRecordingMic(session, pcm.subarray(0, 16000));
  session.state.phase = "transcribing";
  splitRecordingMic(session, pcm.subarray(16000));
  assert.equal(await finish(recording(pcm)), "0.5 0");
  assert.deepEqual(calls.map(c => c.samples), [6720, 5120]);
  assert.deepEqual(recorded, [[0, 0.42, "0.5"], [1.18, 1.5, "0"]]);
});

test("revoked consent suppresses in-flight video text and all queued segments", async t => {
  const { session, take, calls, recording, finish } = fixture(t);
  const recorded = [];
  take[timeline] = {
    split: (pcm, final) => final ? [] : [{ start: 0, end: 1, pcm }, { start: 2, end: 3, pcm }],
    record: (segment, text) => recorded.push(text)
  };
  take.onCall = () => { session.key.grantId = null; };
  const pcm = Float32Array.of(1, 2);
  splitRecordingMic(session, pcm);
  await assert.rejects(finish(recording(pcm)), { name: "AbortError" });
  assert.equal(calls.length, 1);
  assert.deepEqual(recorded, []);
});

test("local video waits behind playback and rechecks consent before sending a queued segment", async t => {
  for (const revoked of [false, true]) {
    const { session, calls, take, recording, finish } = fixture(t, { prepared: {} });
    const playback = Promise.withResolvers(), recorded = [];
    let queued = 0;
    take[timeline] = {
      batch: true,
      run(send) { queued++; return playback.promise.then(send); },
      split: (pcm, final) => final ? [] : [{ start: 0, end: 1, pcm }],
      record: (segment, text) => recorded.push(text)
    };
    const frame = Float32Array.of(1);
    splitRecordingMic(session, frame);
    const result = finish(recording(frame));
    await new Promise(setImmediate);
    assert.equal(queued, 1);
    assert.equal(calls.length, 0);
    if (revoked) session.key.grantId = null;
    playback.resolve();
    if (revoked) await assert.rejects(result, { name: "AbortError" });
    else assert.equal(await result, "1");
    assert.equal(calls.length, revoked ? 0 : 1);
    assert.deepEqual(recorded, revoked ? [] : ["1"]);
  }
});
