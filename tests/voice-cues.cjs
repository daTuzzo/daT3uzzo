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
assert.match(clean.note, /150 wpm.*pause 0.8s at 2.4s.*possible emphasis at 1.[123]s.*rising finish/);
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
assert.match(analysis.describe(basic, [], context).note, /on “check”/);
for (const override of [{ raw: "check check this" }, { cleaned: "Review this." },
  { timings: [{ ...context.timings[0], conf: 0.5 }, context.timings[1]] }]) {
  assert.doesNotMatch(analysis.describe(basic, [], { ...context, ...override }).note, /on “check”/);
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

function page(ownerKey = "draft", activeOwner = ownerKey, storageUnavailable = false, client) {
  const commits = [], raw = [], saved = new Map();
  const storage = {
    setItem(key, value) { if (storageUnavailable) throw Error(); saved.set(key, value); },
    getItem(key) { if (storageUnavailable) throw Error(); return saved.get(key); },
  };
  const dependencies = {
    postProcess: text => { raw.push(text); return "Clean text."; },
    commitDraft: (text, selection) => { commits.push({ text, selection }); },
  };
  const original = { ...dependencies };
  const controller = {
    dependencies, currentState: { phase: "preparing" }, operationToken: 1,
    transcriptionAbortController: new AbortController(), capturedDraft: { ownerKey },
  };
  const session = { ownerKey: activeOwner, controller, state: controller.currentState };
  const ref = { current: { session, input: { ownerKey, persistentDraft: {} } } };
  const form = { __reactFiber$test: { return: { memoizedState: { memoizedState: ref } } } };
  const document = { querySelectorAll: () => [form] };
  const window = { AudioWorkletNode: class { port = new EventTarget(); } };
  if (client) {
    Object.assign(window, client.window);
    Object.assign(document, client.document);
  }
  vm.runInNewContext(code, { window, document, localStorage: storage, Float32Array, console, ...client?.globals });
  function capture(name = "t3-pcm-capture", options = {}) {
    const { port } = new window.AudioWorkletNode({}, name, options);
    const send = data => port.dispatchEvent(Object.assign(new Event("message"), { data }));
    send(0.82);
    for (let i = 0; i < audio.length; i += 8000) send(audio.slice(i, i + 8000));
    send("stopped");
  }
  function finish(text, cursor) {
    const rawText = "Here are fifteen words used to test a recording before the cleanup removes most words.";
    const cleaned = dependencies.postProcess(rawText, { draft: { ownerKey } });
    assert.equal(raw.at(-1), rawText);
    const draft = text ?? cleaned;
    const start = cursor ?? draft.length;
    dependencies.commitDraft(draft, { start, end: start });
    controller.transcriptionAbortController.abort();
    assert.deepEqual(dependencies, original);
    return commits.at(-1);
  }
  return { capture, finish, saved, commits, controller, session };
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
assert.deepEqual({ ...stored, detail: metrics }, { point: basic.point, detail: basic.detail, label: null });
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
  const events = {}, sent = Promise.withResolvers(), rendered = [];
  let inspect;
  const row = { dataset: { messageId: "test-message" } };
  const body = { isConnected: true, closest: () => row, getBoundingClientRect: () => ({ top: 100, right: 400 }) };
  const event = { target: { closest: s => s === ".user-message-markdown" ? body : null } };
  class Socket {
    constructor(url) {
      this.url = url;
      if (!url.includes("/ws?")) queueMicrotask(() => this.onopen());
    }
    send(input) {
      if (input === "private-test") return;
      const request = JSON.parse(input);
      if (request._tag === "Request") return request.payload;
      if (request.action === "capture") this.onmessage({ data: '{"saving":false,"timing":false}' });
      if (request.action === "context.put") {
        sent.resolve(request);
        this.onmessage({ data: '{"ok":true}' });
      }
      if (request.action === "context.lookup") {
        assert.deepEqual(request, { action: "context.lookup", message: "test-message" });
        this.onmessage({ data: JSON.stringify({ note: clean.note }) });
      }
    }
    close() {}
  }
  const draft = page("env:thread", "env:thread", false, {
    globals: { WebSocket: Socket, crypto: webcrypto, TextEncoder, URL, location: { href: "t3code://app/chat" },
      setTimeout: (callback, ms) => { if (ms === 350) inspect = callback; }, clearTimeout() {},
      innerWidth: 700, innerHeight: 500 },
    window: { addEventListener() {}, WebSocket: Socket, crypto: webcrypto,
      __DAT3UZZO__: { port: 47613, token: "private-test" } },
    document: { addEventListener: (key, fn) => { events[key] = fn; }, body: { append: tip => rendered.push(tip) },
      createElement: () => ({ style: {}, setAttribute() {}, append() {}, remove() { rendered.pop(); } }) },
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
  assert.deepEqual(request, { action: "context.put", note: clean.note, thread: "thread",
    digest: createHash("sha256").update(text.replace("\r\n", "\n")).digest("hex") });
  events.pointerover(event);
  await inspect();
  assert.equal(rendered.length, 1);
  events.keydown();
  assert.equal(rendered.length, 0);
  events.pointerover(event);
  const pending = inspect();
  row.dataset.messageId = "recycled";
  await pending;
  assert.equal(rendered.length, 0);
}
const watchdog = setTimeout(() => { throw Error("No hidden context received"); }, 5000);
hiddenDelivery().finally(() => clearTimeout(watchdog));
