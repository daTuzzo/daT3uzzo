// Pass the guarded script from test_voice_cues.py on stdin.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const code = fs.readFileSync(0, "utf8");
const analysis = require("../web/lib/prosody.js")(require("../web/lib/yin.js"));

const utterance = require("./utterance.cjs");

function analyze(samples, words = 15) {
  const stream = analysis.recording();
  for (let i = 0; i < samples.length; i += 1997) stream.push(samples.subarray(i, i + 1997));
  const result = stream.finish(words);
  assert.equal(stream.finish(words), null);
  return result;
}

const audio = utterance();
const basic = analyze(audio);
const clean = analysis.describe(basic);
assert.equal(clean.usable, true);
assert.ok(Math.abs(basic.hz - 125) < 15);
assert.match(clean.note, /150 wpm.*pause 0.8s at 2.4s.*rising finish/);
assert.ok(basic.accents.length);
assert.doesNotMatch(clean.note, /emphasis/);
assert.match(analysis.describe(analyze(utterance({ ending: -1 }))).note, /falling finish/);
assert.equal(analysis.describe(analyze(utterance({ gain: 0.1 }))).note, clean.note);
assert.equal(analyze(audio.subarray(0, 49000), 13).wpm, null);
const consonant = audio.map((x, i) => i > 26000 && i < 28800 ? x + 0.08 * Math.sin(i * 2.4) : x);
assert.equal(analysis.describe(analyze(consonant)).limited, false);
const interference = utterance({ pitch: 375, gain: 0.25, accent: false });
const quietHighTone = analyze(audio.map((x, i) => i > 70000 && i < 84500 ? interference[i] : x));
assert.ok(quietHighTone.span < 8, "weak high frequencies distorted the baseline pitch span");
assert.equal(analysis.describe(quietHighTone).usable, true);
assert.doesNotMatch(analysis.describe(analyze(utterance({ accent: false }))).note, /emphasis/);
for (const opts of [{ shift: true }, { muffled: true }]) {
  const result = analysis.describe(analyze(utterance(opts)));
  assert.equal(result.usable, false);
  assert.match(result.note, /recording quality uncertain/);
  assert.doesNotMatch(result.note, /emphasis|pitch|usual/);
}
assert.equal(analyze(new Float32Array(64000)), null);
assert.equal(analyze(audio.subarray(0, 10000)), null);
assert.equal(analyze(audio.map(x => Math.min(1, Math.max(-1, x * 30)))), null);
assert.equal(analyze(audio.map((x, i) => i === 25003 ? NaN : x)), null);
assert.equal(analysis.countWords("Test, one two! Три четири."), 5);

function modulated(wobble, jitter, shimmer, faster = false) {
  const pcm = new Float32Array(112000);
  let phase = 0;
  for (let i = 8000; i < 104000; i++) {
    const t = (i - 8000) / 16000, alternate = Math.floor(phase) % 2;
    const rate = 125 * (1 + jitter * alternate + wobble * Math.sin(2 * Math.PI * 5 * t));
    phase += rate / 16000;
    const beat = t < 2.4 ? t / 0.4 : 6 + (t - 2.4) / (faster ? 0.2 : 0.4);
    const level = (1 + shimmer * alternate) * (0.1 + 0.06 * Math.cos(beat * 2 * Math.PI));
    pcm[i] = level * (Math.sin(phase * 2 * Math.PI) + 0.18 * Math.sin(phase * 44 * Math.PI));
  }
  return analyze(pcm);
}
const steady = modulated(0, 0, 0);
const gradual = utterance({ accent: false }).map((x, i, a) => x * 10 ** (-1.6 * i / a.length));
assert.equal(analysis.describe(analyze(gradual)).limited, true);
assert.equal(steady.detail.wobble, null);
assert.equal(steady.detail.change, null);
assert.match(analysis.describe(modulated(0.045, 0, 0)).note, /5 Hz pitch oscillation/);
assert.match(analysis.describe(modulated(0, 0, 0, true)).note, /rhythm quickens/);
assert.ok(modulated(0, 0.02, 0).detail.jitter > steady.detail.jitter + 0.8);
assert.ok(modulated(0, 0, 0.12).detail.shimmer > steady.detail.shimmer + 5);
const context = {
  raw: "please, check this", cleaned: "Check this.",
  timings: [{ word: "check", start: 1.4, end: 2.0, conf: 0.99 },
    { word: "this", start: 2, end: 2.5, conf: 0.95 }]
};
assert.match(analysis.describe(basic, [], context).note, /on “check” in “check this”/);
for (const override of [{ raw: "check check this" }, { cleaned: "Review this." },
  { timings: [{ ...context.timings[0], conf: 0.5 }, context.timings[1]] }]) {
  assert.doesNotMatch(analysis.describe(basic, [], { ...context, ...override }).note, /emphasis/);
}
const vector = analysis.features(basic);
assert.equal(vector.length, 12);
const model = { mean: vector, scale: vector.map(() => 1), labels: ["Neutral", "Sarcastic"],
  weights: [vector.map(() => 0), vector.map(() => 0)], bias: [0, 3] };
assert.match(analysis.describe(basic, [], { model }).note, /self-tagged sarcastic/);
assert.doesNotMatch(analysis.describe(basic, [], { model: { ...model, bias: [0, 0] } }).note, /self-tagged/);
assert.doesNotMatch(analysis.describe(analyze(utterance(), 24), [], { model }).note, /self-tagged/);

const example = analyze(utterance({ pitch: 165 }), 22);
const samples = (label, point) => Array.from({ length: 6 }, () => ({ point, label }));
const neutral = samples("Neutral", basic.point);
const tagged = samples("Emphatic", example.point);
assert.doesNotMatch(analysis.describe(example, neutral.slice(1)).note, /usual/);
assert.match(analysis.describe(example, neutral).note, /faster than usual.*higher pitch than usual/);
assert.doesNotMatch(analysis.describe(example, neutral.concat(tagged.slice(1))).note, /self-tagged/);
assert.match(analysis.describe(example, neutral.concat(tagged)).note, /resembles self-tagged emphatic examples, uncertain/);
assert.doesNotMatch(analysis.describe(example, neutral.concat(tagged, { point: example.point, label: "Neutral" })).note, /self-tagged/);

function page(ownerKey = "draft", activeOwner = ownerKey, storageUnavailable = false, client, persistentDraft = {}) {
  const commits = [], raw = [], saved = new Map();
  const storage = {
    setItem(key, value) { if (storageUnavailable) throw Error(); saved.set(key, value); },
    getItem(key) { if (storageUnavailable) throw Error(); return saved.get(key); },
  };
  const dependencies = {
    postProcess: text => { raw.push(text); return client?.cleaned || "Clean text."; },
    commitDraft: (text, selection) => { commits.push({ text, selection }); },
  };
  const original = { ...dependencies };
  const controller = {
    dependencies, currentState: { phase: "preparing" }, operationToken: 1,
    transcriptionAbortController: new AbortController(), capturedDraft: { ownerKey: activeOwner },
  };
  const session = { ownerKey: activeOwner, controller, state: controller.currentState };
  const ref = { current: { session, input: { ownerKey, persistentDraft } } };
  const form = { __reactFiber$test: { return: { memoizedState: { memoizedState: ref } } } };
  const document = { querySelectorAll: s => s === "[data-voice-button]" ?
    client.rows.flatMap(r => r.bars.flatMap(b => b.children)) : s.includes("data-message-role") ? client.rows : [form] };
  const window = { AudioWorkletNode: class { port = new EventTarget(); } };
  if (client) {
    Object.assign(window, client.window);
    Object.assign(document, client.document);
  }
  vm.runInNewContext(code, { window, document, localStorage: storage, Float32Array, console, ...client?.globals });
  function capture(name = "t3-pcm-capture", options = {}, track, deferAudio = false) {
    if (controller.transcriptionAbortController.signal.aborted) {
      controller.transcriptionAbortController = new AbortController();
      controller.operationToken++;
    }
    const node = new window.AudioWorkletNode({}, name, options);
    if (track) assert.equal(new window.MediaStreamAudioSourceNode(track).connect(node), node);
    const { port } = node;
    const send = data => port.dispatchEvent(Object.assign(new Event("message"), { data }));
    function record() {
      send(0.82);
      for (let i = 0; i < audio.length; i += 8000) send(audio.slice(i, i + 8000));
      send("stopped");
    }
    if (deferAudio) return record;
    record();
  }
  function finish(text, cursor, rawText = "Here are fifteen words used to test a recording before the cleanup removes most words.") {
    const cleaned = dependencies.postProcess(rawText, { draft: { ownerKey: activeOwner } });
    assert.equal(raw.at(-1), rawText);
    const draft = text ?? cleaned;
    const start = cursor ?? draft.length;
    dependencies.commitDraft(draft, { start, end: start });
    controller.transcriptionAbortController.abort();
    assert.deepEqual(dependencies, original);
    return commits.at(-1);
  }
  return { capture, finish, saved, commits, controller, session, settings: window.__T3_VOICE_CUES__.settings };
}

const p = page();
p.capture();
const message = p.finish();
assert.equal(p.commits.length, 1);
assert.equal(message.text, "Clean text.");
assert.equal(message.selection.start, message.text.length);
assert.equal(p.saved.size, 1);
const [stored] = JSON.parse([...p.saved.values()][0]);
const { start, end, offset, ...metrics } = stored.detail;
assert.equal(end - start, 7000);
assert.equal(offset, new Date(start).getTimezoneOffset());
assert.deepEqual({ ...stored, detail: metrics }, { point: basic.point, detail: basic.detail, label: null,
  source: { device: "Browser", microphone: "unknown" } });
for (const mode of ["cancel", "different owner", "later operation", "meter", "other processor", "command", "question", "non-chat"]) {
  const q = mode === "question" ? page("thread:question-answer") :
    mode === "non-chat" ? page("thread", "comment") : page();
  q.capture(mode === "other processor" ? "playback" : undefined, { processorOptions: { meterOnly: mode === "meter" } });
  if (mode === "cancel") q.controller.transcriptionAbortController.abort();
  if (mode === "different owner") q.session.ownerKey = "elsewhere";
  if (mode === "later operation") q.controller.operationToken++;
  const text = mode === "command" ? "/help" : "Plain.";
  assert.equal(q.finish(text).text, text, mode);
  assert.equal(q.saved.size, 0);
}
const unavailable = page("draft", "draft", true);
unavailable.capture();
const inserted = unavailable.finish("Text in a draft", 4);
assert.equal(inserted.selection.start, 4);
assert.equal(inserted.text, "Text in a draft");
assert.equal(unavailable.saved.size, 0);

async function hiddenDelivery() {
  const { webcrypto, createHash } = require("node:crypto");
  const events = {}, windowEvents = {}, sent = Promise.withResolvers(), rendered = [], rows = [];
  let observe, focused, lookup, pending;
  const lookups = [];
  function element() {
    return {
      style: {}, attrs: {}, children: [], isConnected: true, offsetWidth: 310,
      setAttribute(k, v) { this.attrs[k] = v; },
      hasAttribute(k) { return k in this.attrs; },
      closest(s) {
        if (s === "[data-voice-button]" && this.hasAttribute("data-voice-button")) return this;
        return this.parentElement?.closest(s);
      },
      addEventListener(name, fn) { this[name] = fn; },
      append(...nodes) { for (const n of nodes) { n.parentElement = this; this.children.push(n); } },
      replaceChildren(...nodes) { this.children = []; this.append(...nodes); },
      contains(t) { return this === t || this.children.some(c => c.contains(t)); },
      remove() { this.isConnected = false; this.parentElement.children.splice(this.parentElement.children.indexOf(this), 1); },
      focus() { focused = this; },
      getBoundingClientRect: () => ({ top: 100, bottom: 124, right: 400 })
    };
  }
  function message(messageId, voice) {
    const row = { dataset: { messageId }, voice, closest: () => row,
      querySelector: s => s.includes("voice-cues/") && row.voice ? {} : null,
      querySelectorAll: s => s.includes("tabular-nums") ? row.bars : [] };
    row.bars = [element(), element()];
    for (const bar of row.bars) {
      bar.parentElement = row;
      bar.querySelector = s => s.includes("data-voice-button") ? bar.children[0] : { className: "native" };
    }
    rows.push(row);
    return row;
  }
  const row = message("test-message", true), typed = message("typed", false);
  const body = element();
  body.children = rendered;
  const click = b => b.click({ preventDefault() {}, stopPropagation() {} });
  const flush = () => new Promise(resolve => setImmediate(resolve));
  let verify, finishAlignment, finishVoices;
  const actions = [];
  const lessons = [];
  class Socket {
    readyState = 1;
    bufferedAmount = 0;
    constructor(url) {
      this.url = url;
      if (!url.includes("/ws?")) queueMicrotask(() => this.onopen());
    }
    send(input) {
      if (input === "private-test") return;
      if (ArrayBuffer.isView(input)) return;
      if (input === "stop") return actions.push(input);
      const request = JSON.parse(input);
      if (["status", "voice.was", "voice.undo"].includes(request.action)) {
        lessons.push(request);
        const undo = request.action === "voice.was";
        const voices = { on: true, available: true, undo, voices: [{ id: "A", name: "Anna", takes: 1, minutes: 1 }],
          last: undo ? null : { stamp: 42, seconds: 5, at: "12:00", voice: null } };
        this.onmessage({ data: JSON.stringify({ saving: true, count: 1, tagged: 0, size: 32000, voices }) });
      }
      if (request._tag === "Request") return request.payload;
      if (request.action === "capture") this.onmessage({ data: verify ?
        '{"saving":true,"timing":true,"available":true,"align":true,"voices":' + (verify === "voices") + "}" : '{"saving":false,"timing":false}' });
      if (request.action === "align") {
        actions.push("align");
        const words = [{ word: "clean", start: 1.4, end: 2, conf: 1 },
          { word: "text", start: 2, end: 2.4, conf: 1 }];
        finishAlignment = () => {
          this.onmessage({ data: JSON.stringify({ aligned: [{ i: request.peaks[0], words }] }) });
          this.onmessage({ data: '{"saved":true}' });
        };
      }
      if (request.action === "voices") {
        actions.push("voices");
        finishVoices = speakers => this.onmessage({ data: JSON.stringify({ speakers }) });
      }
      if (request.action === "commit") actions.push(request.cleaned);
      if (request.action === "context.put") {
        sent.resolve(request);
        this.onmessage({ data: '{"ok":true}' });
      }
      if (request.action === "context.lookup") {
        lookups.push(request);
        const reply = () => this.onmessage({ data: JSON.stringify(lookup) });
        if (pending) pending.then(reply);
        else reply();
      }
    }
    close() {}
  }
  const draft = page("env:thread", "env:thread", false, {
    globals: { WebSocket: Socket, crypto: webcrypto, TextEncoder, URL, location: { href: "t3code://app/chat" },
      setTimeout() {}, clearTimeout() {},
      MutationObserver: class { constructor(cb) { observe = cb; } observe() {} },
      innerWidth: 700, innerHeight: 500 },
    window: { addEventListener(key, fn) { windowEvents[key] = fn; }, WebSocket: Socket, crypto: webcrypto, desktopBridge: {},
      __DAT3UZZO__: { port: 47613, token: "private-test" } },
    rows,
    document: { addEventListener: (key, fn) => { events[key] = fn; }, body, createElement: element },
  });
  draft.capture();
  const text = "Typed part\r\nClean text.";
  assert.equal(draft.finish(text).text, text);
  const rpc = new Socket("ws://localhost/ws?frameParts=1");
  const wire = rpc.send(JSON.stringify({ _tag: "Request", tag: "orchestration.dispatchCommand",
    payload: { type: "message.dispatch", threadId: "thread", messageId: "test-message", commandId: "send", text } }));
  const cue = wire.context.records[0].payload;
  assert.equal(cue.measurements, clean.note);
  assert.equal(cue.estimates.medianHz, clean.measurements.medianHz);
  assert.equal(cue.estimates.paceWpm, 150);
  assert.doesNotMatch(wire.text, /median pitch|wpm|possible emphasis/);
  assert.equal(draft.commits[0].text, text);
  const request = await sent.promise;
  assert.equal(request.digest, createHash("sha256").update(text.replace("\r\n", "\n")).digest("hex"));
  assert.equal(request.thread, "thread");
  assert.deepEqual(request.segments[0].estimates, cue.estimates);
  assert.deepEqual(cue.source, { device: "Desktop", microphone: "unknown" });
  assert.equal(cue.estimates.wordCount, 15);
  assert.equal(cue.estimates.spokenMilliseconds, 6020);
  assert.match(cue.estimates.recordedLocal, /^\d\d:\d\d:\d\d$/);
  assert.doesNotMatch(JSON.stringify(request), /Typed part|Clean text/);
  lookup = { note: clean.note, sentLocal: "09:15", scope: "dictated portion only",
    segments: [{ ...cue, take: 1 }, { ...cue, take: 2, source: { device: "iPhone", microphone: "unknown" } }] };
  assert.equal(events.pointerover, undefined, "hover must not inspect messages");
  observe([{ target: row, addedNodes: [] }]);
  assert.deepEqual(row.bars.map(b => b.children.length), [1, 1], "one button per grouped layout");
  assert.deepEqual(typed.bars.map(b => b.children.length), [0, 0]);
  const [button, second] = row.bars.map(b => b.children[0]);
  assert.equal(button.className, "native");
  assert.equal(button.attrs["aria-label"], "Voice details");
  events.focusin?.({ target: button });
  assert.equal(rendered.length, 0);
  assert.deepEqual(lookups, []);
  await click(button);
  assert.deepEqual(lookups, [{ action: "context.lookup", message: "test-message" }]);
  assert.equal(button.attrs["aria-expanded"], "true");
  assert.equal(rendered.length, 1);
  assert.match(rendered[0].children[1].textContent, /150 wpm combined[\s\S]*Take 1[\s\S]*Desktop[\s\S]*Take 2[\s\S]*iPhone/);
  events.scroll({ target: rendered[0] });
  const panel = rendered[0];
  assert.equal(panel.style.top, "132px");
  button.getBoundingClientRect = () => ({ top: 350, bottom: 374, right: 400 });
  events.scroll({ target: body });
  assert.equal(rendered[0], panel, "timeline scroll keeps the panel open");
  assert.equal(panel.style.bottom, "158px");
  assert.equal(panel.style.top, "");
  events.focusin?.({ target: body });
  windowEvents.blur?.();
  button.getBoundingClientRect = () => ({ top: 80, bottom: 104, right: 400 });
  windowEvents.resize();
  assert.equal(rendered[0], panel);
  assert.equal(panel.style.top, "112px");
  assert.equal(panel.style.bottom, "");
  events.pointerdown({ target: panel.children[1] });
  events.keydown({ key: "ArrowDown" });
  assert.equal(rendered.length, 1);
  events.keydown({ key: "Escape", stopPropagation() {}, preventDefault() {} });
  assert.equal(rendered.length, 0);
  assert.equal(focused, button);
  assert.equal(button.attrs["aria-expanded"], "false");
  await click(button);
  events.pointerdown({ target: button });
  await click(button);
  assert.equal(rendered.length, 0, "click again closes");
  await click(second);
  events.pointerdown({ target: body });
  assert.equal(rendered.length, 0, "outside click closes");
  const late = Promise.withResolvers();
  pending = late.promise;
  const first = click(button);
  await flush();
  pending = null;
  const other = message("another-message", true);
  observe([{ target: body, addedNodes: [{ querySelectorAll: () => [other] }] }]);
  assert.equal(rendered.length, 1, "new messages leave the pending panel open");
  lookup = { note: clean.note.slice(0, -1) + " · possible emphasis at 3.1s (+7 dB)]" };
  await click(other.bars[0].children[0]);
  assert.deepEqual(lookups.at(-1), { action: "context.lookup", message: "another-message" });
  const latest = rendered[0];
  assert.match(latest.children[1].textContent, /150 wpm/);
  assert.doesNotMatch(latest.children[1].textContent, /emphasis/i);
  lookup = { note: "[Voice cues · stale]" };
  late.resolve();
  await first;
  assert.equal(rendered.length, 1);
  assert.equal(rendered[0], latest);
  assert.doesNotMatch(latest.children[1].textContent, /stale/);
  click(latest.children[0].children[1]);
  assert.equal(rendered.length, 0);
  lookup = {};
  await click(button);
  assert.match(rendered[0].children[1].textContent, /unavailable/);
  events.pointerdown({ target: second });
  assert.equal(rendered.length, 1);
  await click(second);
  assert.equal(rendered.length, 0, "the other layout toggles the same message");
  lookup = { note: clean.note };
  const loading = click(button);
  const original = rendered[0];
  row.dataset.messageId = "recycled";
  observe([{ target: row, addedNodes: [] }]);
  await loading;
  assert.equal(lookups.at(-1).message, "test-message");
  assert.equal(rendered[0], original);
  assert.match(original.children[1].textContent, /150 wpm/);
  assert.equal(button.attrs["aria-expanded"], "false");
  row.voice = false;
  observe([{ target: row, addedNodes: [] }]);
  assert.deepEqual(row.bars.map(b => b.children.length), [0, 0]);
  events.scroll({ target: body });
  assert.equal(original.style.top, "112px", "no waveform leaves the panel in place");
  const replacement = message("test-message", true);
  observe([{ target: replacement, addedNodes: [] }]);
  const next = replacement.bars[0].children[0];
  assert.equal(rendered[0], original);
  assert.equal(original.style.top, "132px");
  assert.equal(next.attrs["aria-expanded"], "true");
  events.pointerdown({ target: next });
  assert.equal(rendered[0], original);
  await click(next);
  assert.equal(rendered.length, 0, "replacement waveform closes the original panel");

  // A linked environment's message is not in this PC's database. Its row props carry the record.
  const linked = message("linked-message", true);
  const old = { ...cue, sentLocal: "21:40", scope: "dictation",
    measurements: clean.note.slice(0, -1) + " · possible emphasis at 3.1s (+7 dB)]" };
  linked.__reactFiber$test = { memoizedProps: {}, return: { memoizedProps: { row: { message: {
    id: "linked-message", text: "Words [Voice](t3-context://v1/voice-cues/vc_linked)",
    context: { version: 1, records: [{ kind: "file", contextId: "f" },
      { kind: "voice-cues", contextId: "vc_unreferenced", payload: { measurements: "[Voice cues · stale]" } },
      { kind: "voice-cues", contextId: "vc_linked", payload: old }] } } } } } };
  observe([{ target: linked, addedNodes: [] }]);
  const lookupCount = lookups.length;
  await click(linked.bars[0].children[0]);
  assert.equal(lookups.length, lookupCount, "the page record needs no helper lookup");
  assert.equal(rendered[0].children[0].children[0].textContent, "Voice cues · sent 21:40");
  assert.match(rendered[0].children[1].textContent, /150 wpm/);
  assert.doesNotMatch(rendered[0].children[1].textContent, /emphasis|stale/i);
  events.pointerdown({ target: body });
  assert.equal(rendered.length, 0);

  verify = true;
  const record = draft.capture(undefined, {}, null, true);
  await flush();
  record();
  assert.equal(draft.finish(text, text.length, "Well, clean text.").text, text);
  assert.deepEqual(actions, ["stop", "align", "Clean text."]);
  finishAlignment();
  await flush();
  const refined = rpc.send(JSON.stringify({ _tag: "Request", tag: "orchestration.dispatchCommand",
    payload: { type: "message.dispatch", threadId: "thread", messageId: "late", commandId: "late", text } }));
  assert.match(refined.context.records[0].payload.measurements, /on “clean” in “clean text”/);
  assert.doesNotMatch(refined.text, /emphasis/);

  // Someone else shares the next take. The report arrives after the draft but before Send.
  const baseline = JSON.parse([...draft.saved.entries()].find(([key]) => !key.endsWith(":inputs"))[1]).length;
  verify = "voices";
  const shared = draft.capture(undefined, {}, null, true);
  await flush();
  shared();
  draft.finish(text, text.length, "Well, clean text.");
  assert.equal(actions.at(-2), "voices");
  finishVoices({ voices: [{ voice: "A", usual: true, percent: 70 }, { voice: "B", percent: 30 }],
    turns: [{ voice: "A", starts: "Well" }, { voice: "B", starts: "clean text" }] });
  await flush();
  const both = rpc.send(JSON.stringify({ _tag: "Request", tag: "orchestration.dispatchCommand",
    payload: { type: "message.dispatch", threadId: "thread", messageId: "both", commandId: "both", text } }));
  const take = both.context.records[0].payload;
  assert.match(take.measurements, /2 speakers: voice A 70%, voice B 30%/);
  assert.deepEqual(take.speakers.turns.map(t => t.speaker), ["voice A", "voice B"]);
  assert.equal(JSON.parse([...draft.saved.entries()].find(([key]) => !key.endsWith(":inputs"))[1]).length, baseline,
    "a shared take leaves the usual voice's baseline alone");

  const settingsPanel = element();
  const nodes = el => [el, ...el.children.flatMap(nodes)];
  const find = text => nodes(settingsPanel).find(n => n.textContent === text);
  draft.settings(settingsPanel, {});
  await flush();
  assert.ok(nodes(settingsPanel).some(n => n.textContent?.includes("phone relay audio")));
  assert.ok(find("New voice"));
  click(find("Anna"));
  await flush();
  assert.deepEqual(lessons.at(-1), { action: "voice.was", voice: "A", stamp: 42 });
  click(find("Undo last speaker lesson"));
  await flush();
  assert.deepEqual(lessons.at(-1), { action: "voice.undo" });
  assert.ok(find("Anna"));
}

async function microphoneTakes() {
  const { webcrypto } = require("node:crypto");
  let now = new Date(2026, 0, 1, 10, 0, 7).getTime(), hashing;
  class Socket { url = "ws://localhost/ws"; send(data) { return JSON.parse(data).payload; } }
  class Input {
    constructor(track) { this.mediaStream = { getAudioTracks: () => [track] }; }
    connect(node) { return node; }
  }
  const client = {
    globals: { URL, TextEncoder, setTimeout() {}, clearTimeout() {}, Date: class extends Date { static now() { return now; } },
      crypto: { getRandomValues: a => webcrypto.getRandomValues(a),
        subtle: { digest: (...args) => hashing = webcrypto.subtle.digest(...args) } } },
    window: { MediaStreamAudioSourceNode: Input, WebSocket: Socket, desktopBridge: {} },
  };
  const draft = page("env:thread", "env:thread", false, client);
  let text = "Pasted words. ".repeat(100);
  // An uncalibrated first take must not change this mic's identity on the next one.
  const sizes = [2, 20, 10, 11, 12, 14, 16, 18, 19, 16];
  for (const [i, words] of sizes.entries()) {
    const id = i === 1 || i === 8 ? "private-second" : "private-first";
    draft.capture(undefined, {}, { getSettings: () => ({ deviceId: id }), label: "Private hardware" });
    await hashing;
    assert.ok(hashing);
    await new Promise(resolve => setImmediate(resolve));
    client.cleaned = "Take number " + i + ".";
    text += client.cleaned;
    assert.equal(draft.finish(text, text.length, "word ".repeat(words)).text, text);
    text += "\nPasted extra text.\n";
    now += 90000;
  }
  const wire = new Socket().send(JSON.stringify({ _tag: "Request", tag: "orchestration.dispatchCommand",
    payload: { type: "message.dispatch", threadId: "thread", messageId: "msg", commandId: "send", text } }));
  const payload = wire.context.records[0].payload, takes = payload.segments;
  assert.deepEqual(takes.map(t => t.estimates.wordCount), sizes);
  assert.deepEqual(takes.map(t => t.estimates.paceWpm), sizes.map(n => n < 4 ? null : Math.round(n * 60000 / 6020)));
  assert.deepEqual(takes.slice(0, 3).map(t => t.estimates.recordedLocal), ["10:00:00", "10:01:30", "10:03:00"]);
  assert.equal(payload.estimates, undefined);
  for (const [i, take] of takes.entries()) {
    assert.equal(text.slice(take.range.start, take.range.end), "Take number " + i + ".");
    assert.match(take.source.microphone, /^Mic [A-F0-9]{6}$/);
    assert.equal(take.estimates.recent?.count, i === 9 ? 6 : undefined);
  }
  assert.equal(takes[0].source.microphone, takes[2].source.microphone);
  assert.notEqual(takes[0].source.microphone, takes[1].source.microphone);
  assert.doesNotMatch(JSON.stringify(payload), /inputKey|private-|Private hardware|Pasted|word word/);
  assert.doesNotMatch([...draft.saved.values()][0], /private-|Private hardware|Pasted|word word/);
}
// An answer draft and a quote comment share the chat form's voice session.
function otherDrafts() {
  const { webcrypto } = require("node:crypto");
  class Socket { url = "ws://localhost/ws"; send(data) { return JSON.parse(data).payload; } }
  const client = { globals: { URL, TextEncoder, crypto: webcrypto, setTimeout() {}, clearTimeout() {} },
    window: { WebSocket: Socket, desktopBridge: {} } };
  const dispatch = payload => new Socket().send(JSON.stringify({ _tag: "Request",
    tag: "orchestration.dispatchCommand", payload: { threadId: "thread-1", commandId: "c", ...payload } }));
  const owner = encodeURIComponent('"env"') + ":question-" + encodeURIComponent('"thread-1"') + "-" +
    encodeURIComponent(JSON.stringify(["req-1", "q-1"]));
  const answer = page(owner, owner, false, client, null);
  answer.capture();
  const text = answer.finish().text;
  const reply = dispatch({ type: "runtime-request.respond", requestId: "req-1", answers: { "q-1": text } });
  assert.match(reply.answers["q-1"],
    /^Clean text\. \[Voice cues: Voice; ref=vc_[a-f0-9]{24}\]\n\n<t3_context version="1">/);
  const persisted = page(owner, owner, false, client);
  persisted.capture();
  persisted.finish();
  const plain = dispatch({ type: "runtime-request.respond", requestId: "req-1", commandId: "d",
    answers: { "q-1": text } });
  assert.equal(plain.answers["q-1"], text, "a thread draft never claims a question owner");

  const cite = JSON.stringify(["citation", "env", "thread-1", "assistant:1", 4, 20]);
  const comment = page("env:thread-1", cite, false, client);
  comment.capture();
  assert.equal(comment.finish().text, "Clean text.");
  const link = "[Assistant quote](t3-citation://v1/env/thread-1/assistant%3A1?" +
    new URLSearchParams({ text: "q", start: "4", end: "20", prefix: "", suffix: "", comment: "Clean text." }) + ")";
  const sent = dispatch({ type: "message.dispatch", messageId: "m", commandId: "s", text: link });
  assert.equal(sent.context.records[0].payload.measurements, clean.note);
  assert.match(sent.context.records[0].payload.meaning, /comment on the Assistant quote/);
  assert.equal(comment.saved.size, 1);
}
otherDrafts();

const watchdog = setTimeout(() => { throw Error("No hidden context received"); }, 15000);
hiddenDelivery().then(microphoneTakes).finally(() => clearTimeout(watchdog));
