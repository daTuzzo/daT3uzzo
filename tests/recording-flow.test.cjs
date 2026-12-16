"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const { webcrypto } = require("node:crypto");
const { setImmediate: next } = require("node:timers/promises");
const script = fs.readFileSync(require.resolve("../web/screen-recorder.js"), "utf8");

function page({ browser = false, system = true, systemText = true, mic = false, apple = false,
    reject = false, firstGrant = false, busy = false, silent = false, share = true, deferred = false,
    prompt = "Check this." } = {}) {
  let socket, clock = 1, handler, stopped = 0, port, pickerCount = 0;
  const requests = [], files = [], warnings = [], commits = [], transcribed = [], timers = new Set();
  const options = { source: "main", mic, system, systemText };
  const button = () => ({ click() { this.onclick?.({ isTrusted: true }); } });
  const buttons = [button(), button(), button()];
  const element = () => ({ style: {}, dataset: {}, isConnected: true, setAttribute() {}, removeAttribute() {},
    getBoundingClientRect: () => ({ top: 50, left: 10 }), querySelectorAll: () => buttons,
    querySelector: () => ({}), append: el => warnings.push(el.textContent), remove() {} });
  const actions = { before() {}, parentElement: { querySelector() {} } };
  class Transfer {
    files = [];
    items = { add: file => this.files.push(file) };
  }
  class Socket {
    readyState = 1;
    bufferedAmount = 0;
    constructor() { socket = this; }
    send(data) { requests.push(data); }
    close() { this.readyState = 3; }
  }
  class Session {
    constructor(key) { this.key = key; }
    state = { phase: "idle" };
    controller = { dependencies: {
      getTranscriber: () => ({ prepare: async () => ({ transcribe: async uri => {
        if (reject) throw new Error("offline");
        const values = new Float32Array(await (await fetch(uri)).arrayBuffer());
        transcribed.push(values[0] * 32768);
        return "Speaker " + transcribed.length + "\nSecond line";
      } }) }), releaseRecording() {}
    } };
    dispose() { this.disposed = true; }
  }
  const session = new Session({ prepared: apple ? null : {}, grantId: "granted" });
  const input = {
    ownerKey: "env:1", persistentDraft: {}, readDraft: () => ({ text: prompt }),
    commitDraft(text, selection) {
      commits.push({ text, selection });
      if (deferred) queueMicrotask(() => { prompt = text; });
      else prompt = text;
    }
  };
  const ref = { input, session: firstGrant ? null : session, clientSettings: {} };
  const attachment = { dispatchEvent() { files.push(...this.files); } };
  const form = {
    isConnected: true, __reactFiber$test: { memoizedState: { memoizedState: { current: ref } } },
    querySelector(selector) {
      if (selector.startsWith("input")) return attachment;
      if (selector.includes("Start voice")) return { click() {
        ref.session = session;
        session.ownerKey = input.ownerKey;
        session.state.phase = "preparing";
        new context.AudioWorkletNode({}, "t3-pcm-capture");
        session.state.phase = "recording";
        port?.(Float32Array.of(0.5));
      } };
      if (selector.includes("Stop voice")) return { click() {
        stopped++;
        session.state.phase = busy ? "transcribing" : "idle";
        port?.("stopped");
      } };
      return actions;
    }
  };
  const video = { getSettings: () => ({ displaySurface: "browser" }), addEventListener() {}, stop() {} };
  const stream = { getVideoTracks: () => [video], getAudioTracks: () => share ? [{}] : [], getTracks: () => [video] };
  const recorders = [];
  class Recorder extends EventTarget {
    static isTypeSupported() { return true; }
    constructor(stream, opts) {
      super();
      this.mimeType = opts?.mimeType ?? "audio/webm";
      recorders.push(this);
    }
    start() { this.state = "recording"; }
    stop() {
      this.state = "inactive";
      queueMicrotask(() => {
        this.ondataavailable?.({ data: new Blob(["clip"], { type: this.mimeType }) });
        this.dispatchEvent(new Event("stop"));
        this.onstop?.();
      });
    }
  }
  const picker = bar => { bar.hint = "Record display"; return () => options; };
  const context = {
    DataTransfer: Transfer, WebSocket: Socket, AbortController, AbortSignal, crypto: webcrypto, URL, fetch,
    ArrayBuffer, Float32Array, Int16Array, File, Blob, Event, innerWidth: 1200, innerHeight: 900,
    performance: { now: () => clock }, location: { href: browser ? "https://example.test/" : "t3code://app/" },
    navigator: { platform: "Win32", mediaDevices: {
      async getDisplayMedia() { pickerCount++; return stream; }, async getUserMedia() { return stream; }
    } },
    AudioContext: class {
      createMediaStreamDestination() { return { stream }; }
      createMediaStreamSource() { return { connect() {} }; }
      async close() {}
    },
    OfflineAudioContext: class {
      async decodeAudioData() { return { numberOfChannels: 1, length: 1, getChannelData: () => [0.25] }; }
    },
    MediaStream: class {}, MediaRecorder: Recorder, AudioWorkletNode: class {
      port = { addEventListener(type, receive) { port = data => receive({ data }); }, removeEventListener() {} };
    },
    __DAT3UZZO__: { port: 1234, token: "test", screenCapture: !browser },
    pickerCSS: "", recordingPicker: picker, browserRecordingPicker: picker,
    addEventListener() {}, requestAnimationFrame: fn => queueMicrotask(fn), MutationObserver: class { observe() {} },
    document: { head: { append() {} }, body: {}, createElement: element, querySelectorAll: () => [form] },
    setInterval(fn) { handler = fn; return 1; }, clearInterval() { handler = null; },
    setTimeout(fn, delay) {
      const t = setTimeout(fn, delay);
      t.unref();
      timers.add(t);
      return t;
    }, clearTimeout
  };
  context.window = context;
  vm.runInNewContext(script, context);
  buttons[0].click();
  function receive(item) {
    socket.onmessage({ data: item instanceof ArrayBuffer ? item : JSON.stringify(item) });
  }
  return {
    session, ref, files, commits, warnings, transcribed, requests, recorders,
    get prompt() { return prompt; }, get pickerCount() { return pickerCount; }, get stopped() { return stopped; },
    ready(continuous = true) {
      socket.onopen();
      receive({ type: "ready", seconds: continuous ? 27000 : 300, continuous, partSeconds: 270 });
    },
    step(ms) { clock += ms; handler?.(); },
    part(part, legacy = false) {
      receive({ type: "clip", part, size: 2 });
      receive(new ArrayBuffer(2));
      if (system && systemText) {
        receive({ type: "system-pcm", part, size: 2 });
        receive(Int16Array.of(silent ? 0 : part).buffer);
      }
      if (!legacy) receive({ type: "part", part, duration: 270 });
    },
    done() { receive({ type: "done" }); },
    stop() { buttons[0].click(); }, cancel() { buttons[2].click(); },
    edit(text) { prompt = text; }, clean() { for (const t of timers) clearTimeout(t); }
  };
}

async function settle(check) {
  for (let i = 0; i < 100 && !check(); i++) await next();
  assert.ok(check(), "recording did not settle");
}

test("capture crosses five and ten minutes, processes isolated playback before Stop and waits for dictation", async t => {
  const p = page({ mic: true, firstGrant: true, busy: true });
  t.after(() => p.clean());
  p.ready();
  assert.equal(JSON.parse(p.requests[1]).continuous, true);
  p.step(301000);
  p.part(1);
  await settle(() => p.transcribed.length === 1);
  p.step(305000);
  p.part(2);
  assert.equal(p.stopped, 0);
  assert.equal(p.files.length, 0);
  p.stop();
  assert.equal(p.stopped, 1);
  p.part(3);
  p.done();
  await settle(() => p.transcribed.length === 3);
  assert.equal(p.commits.length, 0);
  p.edit("Check this. Native mic and latest edit.");
  p.session.state.phase = "idle";
  await new Promise(resolve => setTimeout(resolve, 150));
  assert.deepEqual(p.transcribed, [1, 2, 3]);
  assert.deepEqual(p.files.map(f => f.type), ["video/mp4", "video/mp4", "video/mp4"]);
  assert.match(p.prompt, /^Check this\. Native mic and latest edit\.\n\nSystem audio \(quoted playback/);
  assert.match(p.prompt, /> Speaker 1\n> Second line[\s\S]+> Speaker 2[\s\S]+> Speaker 3/);
  assert.equal(p.commits.length, 1);
  assert.equal(p.commits[0].selection.end, p.prompt.length);
});

test("Apple Speech needs a valid grant but no environment connection", async t => {
  const p = page({ apple: true });
  t.after(() => p.clean());
  p.ready(); p.stop(); p.part(1); p.done();
  await settle(() => p.files.length);
  assert.match(p.prompt, /System audio \(quoted playback[\s\S]+> Speaker 1/);
  assert.deepEqual(p.warnings, []);
});

test("failure, absent grant, grant change, silence and opt-out never drop the video", async t => {
  for (const option of [{ reject: true }, { firstGrant: true }, { change: true }, { retained: true },
    { silent: true }, { systemText: false }]) {
    const p = page(option);
    t.after(() => p.clean());
    p.ready();
    if (option.change) p.ref.session = new p.session.constructor({ grantId: "other", prepared: {} });
    if (option.retained) p.ref.destinationSession = null; // Previous session still owns the mic.
    p.stop(); p.part(1); p.done();
    await settle(() => p.files.length);
    assert.deepEqual(p.transcribed, []);
    assert.equal(p.prompt, "Check this.");
    assert.equal(p.warnings.length, option.systemText === false ? 0 : 1);
  }
});

test("legacy helper still accepts a single clip", async t => {
  const p = page();
  t.after(() => p.clean());
  p.ready(false); p.stop(); p.part(1, true); p.done();
  await settle(() => p.files.length);
  assert.match(p.prompt, /> Speaker 1/);
});

test("a deferred editor commit is visible before attachment and does not create a duplicate file", async t => {
  const p = page({ deferred: true });
  t.after(() => p.clean());
  p.ready(); p.stop(); p.part(1); p.done();
  await settle(() => p.files.length);
  assert.match(p.prompt, /> Speaker 1/);
  assert.equal(p.files.length, 1);
});

test("when a draft cannot fit the quote, keep the full transcript alongside the video", async t => {
  const p = page({ prompt: "x".repeat(119900) });
  t.after(() => p.clean());
  p.ready(); p.stop(); p.part(1); p.done();
  await settle(() => p.files.length);
  assert.equal(p.commits.length, 0);
  assert.equal(p.files.length, 2);
  assert.match(await p.files[1].text(), /Speaker 1/);
  assert.match(p.warnings[0], /attached transcript/);
});

test("an absent audio share produces a warning and leaves the browser video usable", async t => {
  const p = page({ browser: true, share: false });
  t.after(() => p.clean());
  await next();
  p.stop();
  await settle(() => p.files.length);
  assert.equal(p.transcribed.length, 0);
  assert.equal(p.commits.length, 0);
  assert.equal(p.files.length, 1);
  assert.match(p.warnings[0], /shared no audio/);
});

test("cancel and switching drafts discard even completed parts", async t => {
  for (const change of [false, true]) {
    const p = page();
    t.after(() => p.clean());
    p.ready(); p.part(1);
    await settle(() => p.transcribed.length);
    if (change) { p.ref.input.ownerKey = "env:2"; p.step(200); }
    else p.cancel();
    await next();
    assert.equal(p.commits.length + p.files.length, 0);
  }
});

test("browser rotates without a second picker and puts playback into the prompt", async t => {
  const p = page({ browser: true });
  t.after(() => p.clean());
  await next();
  p.step(301000);
  await settle(() => p.transcribed.length === 1);
  assert.equal(p.files.length, 0);
  p.stop();
  await settle(() => p.files.length === 2);
  assert.equal(p.pickerCount, 1);
  assert.match(p.prompt, /> Speaker 1[\s\S]+> Speaker 2/);
});
