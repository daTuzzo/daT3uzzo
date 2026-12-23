"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const { webcrypto } = require("node:crypto");
const { setImmediate: next } = require("node:timers/promises");
const script = ["../web/lib/recording-turns.js", "../web/screen-recorder.js"]
  .map(file => fs.readFileSync(require.resolve(file), "utf8")).join("\n");

function page({ browser = false, system = true, systemText = true, mic = false, apple = false,
    reject = false, firstGrant = false, busy = false, silent = false, share = true, deferred = false,
    dialogue = false, chips = false, sendShortcut = "enter", prompt = "Check this." } = {}) {
  let socket, clock = 1, handler, stopped = 0, port, pickerCount = 0, controls, scan, frozen = false;
  const pressed = [], listeners = {};
  const requests = [], files = [], warnings = [], commits = [], transcribed = [], timers = new Set();
  const options = { source: "main", mic, system, systemText };
  const button = () => ({ click() { this.onclick?.({ isTrusted: true }); } });
  const buttons = [button(), button(), button()];
  const element = () => ({ style: {}, dataset: {}, isConnected: true, setAttribute() {}, removeAttribute() {},
    getBoundingClientRect: () => ({ top: 50, left: 10 }), querySelectorAll: () => buttons,
    querySelector: () => ({}), append: el => warnings.push(el.textContent), remove() { this.isConnected = false; } });
  const actions = { before(bar) { controls = bar; },
    parentElement: { querySelector: () => controls?.isConnected ? controls : null } };
  const send = { disabled: false, dispatchEvent: event => pressed.push(event) };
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
        transcribed.push(values[0] * 32);
        return "Speaker " + transcribed.length + "\nSecond line";
      } }) }), releaseRecording() {}
    } };
    // T3 stops the mic, freezes the draft and releases the send with the transcript.
    queueSubmission(owner, submit) {
      this.queued = submit;
      this.state.phase = "transcribing";
      frozen = true;
      port?.("stopped");
      return true;
    }
    dispose() { this.disposed = true; }
  }
  const session = new Session({ prepared: apple ? null : {}, grantId: "granted" });
  const micRequests = [];
  let closedFeed = false;
  if (dialogue) {
    session.controller.transcriptionAbortController = new AbortController();
    session.controller.dependencies = {
      recorder: { prepareToRecordAsync() {} },
      getTranscriber: () => ({ prepare: async () => {
        await Promise.resolve();
        return { streaming: closedFeed ? null : {}, transcribe: async uri => {
          micRequests.push((await (await fetch(uri)).arrayBuffer()).byteLength);
          return micRequests.length === 1 ? "Look here." : "Wait.";
        } };
      } }),
      releaseRecording() { closedFeed = true; }
    };
  }
  const input = {
    ownerKey: "env:1", persistentDraft: {}, readDraft: () => ({ text: prompt }),
    commitDraft(text, selection) {
      commits.push({ text, selection });
      if (deferred) queueMicrotask(() => { prompt = text; });
      else prompt = text;
    }
  };
  const ref = { input, session: firstGrant ? null : session, clientSettings: {} };
  const attachment = { dispatchEvent() {
    files.push(...this.files);
    if (chips) prompt += this.files.map(file => " [" + file.name + "](t3-context://v1/file/x)").join("");
  } };
  const form = {
    isConnected: true, __reactFiber$test: { memoizedState: { memoizedState: { current: ref },
      next: { memoizedState: { sendShortcut } } } },
    contains: () => true,
    querySelector(selector) {
      if (selector.startsWith("input")) return frozen ? null : attachment;
      if (selector.includes("submit")) return send;
      if (selector.includes("Start voice")) return { async click() {
        ref.session = session;
        session.ownerKey = input.ownerKey;
        session.state.phase = "preparing";
        if (dialogue) session.controller.transcription =
          await session.controller.dependencies.getTranscriber().prepare({});
        const node = new context.AudioWorkletNode({}, "t3-pcm-capture");
        port = data => node.port.dispatchEvent(new MessageEvent("message", { data }));
        session.state.phase = "recording";
        if (dialogue) {
          // Two mic turns, the second starting before the playback reply ends.
          clock += 2200;
          const audio = new Float32Array(2 * 16000);
          audio.fill(.1, 0, 6400);
          audio.fill(.2, 24000);
          port(audio);
          return;
        }
        port?.(Float32Array.of(0.5));
      } };
      if (selector.includes("Stop voice")) return { click() {
        stopped++;
        session.state.phase = busy || dialogue ? "transcribing" : "idle";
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
      async decodeAudioData() { return { numberOfChannels: 1, length: 3200,
        getChannelData: () => new Float32Array(3200).fill(0.25) }; }
    },
    MediaStream: class {}, MediaRecorder: Recorder, AudioWorkletNode: class { port = new EventTarget(); },
    __DAT3UZZO__: { port: 1234, token: "test", screenCapture: !browser },
    pickerCSS: "", recordingPicker: picker, browserRecordingPicker: picker,
    addEventListener(type, fn) { listeners[type] = fn; }, requestAnimationFrame: fn => queueMicrotask(fn),
    MutationObserver: class { constructor(fn) { scan = fn; } observe() {} },
    MouseEvent: class extends Event { constructor(type, init) { super(type, init); this.ctrlKey = init.ctrlKey; } },
    KeyboardEvent: class extends Event { constructor(type, init) { super(type, init); this.key = init.key; } },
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
  if (dialogue) {
    const micScript = ["../web/lib/recording-mic.js", "../web/long-dictation.js"]
      .map(file => fs.readFileSync(require.resolve(file), "utf8")).join("\n");
    vm.runInNewContext("(function(){\n" + micScript + "\n})();", context);
  }
  vm.runInNewContext(script, context);
  buttons[0].click();
  function receive(item) {
    socket.onmessage({ data: item instanceof ArrayBuffer ? item : JSON.stringify(item) });
  }
  return {
    session, ref, files, commits, warnings, transcribed, requests, recorders, micRequests, pressed,
    mutate() { scan(); },
    // Presses Send, or a key in the editor, and reports whether the recorder kept it from T3.
    press(type, { menu = false, ...keys } = {}) {
      let kept = false;
      const target = { isConnected: true, dispatchEvent: event => pressed.push(event), closest: selector =>
        selector === 'button[type="submit"]' ? type === "click" : menu && selector.includes("activedescendant") };
      listeners[type]({ type, target, ...keys, preventDefault() { kept = true; }, stopImmediatePropagation() {} });
      return kept;
    },
    release(words) {
      if (words) prompt += " " + words;
      session.state.phase = "idle";
      session.queued(prompt);
      setImmediate(() => { frozen = false; });
    },
    fail(errorCode) { session.state = { phase: "error", errorCode }; frozen = false; },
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
        const pcm = dialogue ? new Int16Array(2 * 16000).fill(1000, 16000) :
          new Int16Array(3200).fill(silent ? 0 : part * 1024);
        receive({ type: "system-pcm", part, size: pcm.byteLength });
        receive(pcm.buffer);
      }
      if (!legacy) receive({ type: "part", part, duration: 270 });
    },
    done() { receive({ type: "done" }); }, lost() { socket.onclose(); },
    stop() { buttons[0].click(); }, cancel() { buttons[2].click(); },
    edit(text) { prompt = text; }, clean() { for (const t of timers) clearTimeout(t); }
  };
}

async function settle(check) {
  for (let i = 0; i < 100 && !check(); i++) await next();
  assert.ok(check(), "recording did not settle");
}

test("the recorder and native mic produce one timestamped exchange, with no second mic transcription", async t => {
  const p = page({ mic: true, dialogue: true });
  t.after(() => p.clean());
  p.ready();
  await settle(() => p.micRequests.length === 1);
  p.stop();
  const controller = p.session.controller;
  const words = await controller.transcription.transcribe("blob:take", {
    signal: controller.transcriptionAbortController.signal
  });
  assert.equal(words, "Look here. Wait.");
  p.edit("Check this. " + words);
  p.session.state.phase = "idle";
  p.part(1);
  p.done();
  await settle(() => p.files.length);
  assert.equal(p.micRequests.length, 2);
  assert.equal(p.transcribed.length, 1);
  assert.equal(p.commits.length, 1);
  assert.deepEqual(p.prompt.trim().split("\n"), [
    "Check this. Look here. Wait.", "",
    "Recording timeline (approximate MM:SS.s from start)",
    "> [00:00.2-00:00.6] Microphone | Look here.",
    "> [00:01.0-00:02.0] System audio | Speaker 1",
    "> Second line",
    "> [00:01.7-00:02.2] Microphone | Wait."
  ]);
});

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
  assert.match(p.prompt, /^Check this\. Native mic and latest edit\.\n\nRecording timeline/);
  assert.match(p.prompt, /00:00\.0-.*System audio \| Speaker 1\n> Second line[\s\S]+04:30\.0-.*Speaker 2[\s\S]+09:00\.0-.*Speaker 3/);
  assert.equal(p.commits.length, 1);
  assert.equal(p.commits[0].selection.end, p.prompt.length);
});

test("Apple Speech needs a valid grant but no environment connection", async t => {
  const p = page({ apple: true });
  t.after(() => p.clean());
  p.ready(); p.stop(); p.part(1); p.done();
  await settle(() => p.files.length);
  assert.match(p.prompt, /Recording timeline[\s\S]+System audio \| Speaker 1/);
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
  assert.match(p.prompt, /System audio \| Speaker 1/);
});

test("a deferred editor commit is visible before attachment and does not create a duplicate file", async t => {
  const p = page({ deferred: true });
  t.after(() => p.clean());
  p.ready(); p.stop(); p.part(1); p.done();
  await settle(() => p.files.length);
  assert.match(p.prompt, /System audio \| Speaker 1/);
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
  assert.match(p.prompt, /System audio \| Speaker 1[\s\S]+System audio \| Speaker 2/);
});

const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
async function sent(check) {
  for (let i = 0; i < 60 && !check(); i++) await wait(20);
  assert.ok(check(), "the message was not sent");
}
const video = { mic: false, system: false, systemText: false, chips: true };

test("a send pressed while T3 dictates waits for the clip, whichever finishes first", async t => {
  for (const clipFirst of [false, true]) {
    const p = page({ ...video, mic: true }), out = [];
    t.after(() => p.clean());
    p.ready();
    await next();
    p.session.queueSubmission("env:1", text => out.push({ text, files: p.files.length }));
    assert.ok(p.requests.includes("stop"));
    p.mutate(); // T3 took the file picker away. The live controls must survive that.
    await next();
    if (clipFirst) { p.part(1); p.done(); p.release("Words."); }
    else {
      p.release("Words.");
      await wait(20);
      assert.deepEqual(out, []);
      p.part(1); p.done();
    }
    await sent(() => out.length);
    await wait(80);
    assert.equal(out.length, 1);
    assert.equal(out[0].files, 1);
    assert.match(out[0].text, /^Check this\. Words\. \[Screen-display-mic-/);
    assert.deepEqual(p.warnings, []);
    assert.equal(Object.hasOwn(p.session, "queueSubmission"), false);
  }
});

test("Send without dictation goes out with the clip on desktop and in the browser", async t => {
  for (const browser of [false, true]) {
    for (const [type, keys, repeated] of [["click", { ctrlKey: true }, "click"], ["submit", {}, "click"],
      ["keydown", { key: "Enter" }, "click"], ["keydown", { key: "Enter", ctrlKey: true }, "keydown"]]) {
      const p = page({ ...video, browser });
      t.after(() => p.clean());
      if (browser) await next(); else p.ready();
      assert.equal(p.press(type, keys), true);
      assert.equal(p.pressed.length, 0);
      if (!browser) { p.part(1); p.done(); }
      await sent(() => p.pressed.length);
      assert.equal(p.files.length, 1);
      assert.equal(p.pressed.length, 1);
      assert.equal(p.pressed[0].type, repeated);
      if (type === "click") assert.equal(p.pressed[0].ctrlKey, true);
      assert.deepEqual(p.warnings, []);
    }
  }
});

test("Send while the clip is saving still waits for it, and Stop alone never sends", async t => {
  for (const send of [true, false]) {
    const p = page(video);
    t.after(() => p.clean());
    p.ready();
    p.stop();
    if (send) assert.equal(p.press("click"), true);
    p.part(1); p.done();
    await settle(() => p.files.length);
    await wait(150);
    assert.equal(p.pressed.length, send ? 1 : 0);
  }
});

test("Send before the recording starts does nothing", async t => {
  const p = page(video);
  t.after(() => p.clean());
  assert.equal(p.press("click"), true);
  p.ready();
  assert.equal(p.requests.includes("stop"), false);
});

test("Enter keeps its other meanings during a recording", async t => {
  for (const [option, keys] of [[{ sendShortcut: "mod-enter" }], [{}, { shiftKey: true }], [{}, { menu: true }],
    [{ sendShortcut: "mod-enter-multiline", prompt: "Two\nlines" }]]) {
    const p = page({ ...video, ...option });
    t.after(() => p.clean());
    p.ready();
    assert.equal(p.press("keydown", { key: "Enter", ...keys }), false);
    assert.equal(p.requests.includes("stop"), false);
  }
  // Without T3's setting Enter could be a new line, so it only stops.
  const p = page({ ...video, sendShortcut: null });
  t.after(() => p.clean());
  p.ready();
  p.press("keydown", { key: "Enter" });
  p.part(1); p.done();
  await settle(() => p.files.length);
  await wait(120);
  assert.equal(p.pressed.length, 0);
});

test("a message never goes out without its words or its footage", async t => {
  const failures = {
    transcript(p) { p.fail("transcription-failed"); p.part(1); p.done(); },
    footage(p) { p.release("Words."); p.part(1); p.lost(); },
    discard(p) { p.cancel(); p.release("Words."); }
  };
  for (const [name, fail] of Object.entries(failures)) {
    const p = page({ ...video, mic: true }), out = [];
    t.after(() => p.clean());
    p.ready();
    await next();
    p.session.queueSubmission("env:1", text => out.push(text));
    fail(p);
    await sent(() => p.warnings.length);
    await wait(120);
    assert.deepEqual(out, [], name);
    assert.match(p.warnings[0], /Your message was not sent\. It is still in the draft\.$/, name);
    assert.equal(p.files.length, name === "discard" ? 0 : 1, name);
  }
});

test("a silent recording still goes out, although T3 drops its queued send", async t => {
  const p = page({ ...video, mic: true }), out = [];
  t.after(() => p.clean());
  p.ready();
  await next();
  p.session.queueSubmission("env:1", text => out.push(text));
  p.fail("no-speech");
  p.part(1); p.done();
  await sent(() => out.length);
  assert.match(out[0], /^Check this\. \[Screen-display-mic-/);
});
