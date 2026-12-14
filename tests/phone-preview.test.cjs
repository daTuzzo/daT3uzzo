"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { phonePreview, previewRecord } = require("../dat3uzzo/phone-preview.cjs");
const { voiceRecord } = require("../web/lib/delivery.js");

const row = voiceRecord({
  note: "[Voice cues · ~120 wpm · 10.0s spoken span · median pitch 150 Hz · pitch span 6 semitones · 2 pauses, longest 1.2s at 4.5s (20% quiet) · possible emphasis at 7.0s (+8 dB)]",
  estimates: { quality: "estimated", flags: [], durationSeconds: 10, paceWpm: 120, pauses: 2,
    quietPercent: 20, medianHz: 150.4, pitchSpanSt: 6, pitchDriftSt: null, finishSt: null,
    levelRangeDb: 8, rhythmPeaksPerActiveSecond: 3, periodicityPercent: 95,
    jitterPercent: 1.25, shimmerPercent: 6.25, harmonicBalanceDb: -2 }
});
row.payload.sentLocal = "12:00";
const text = "Test this message. [Voice](t3-context://v1/voice-cues/" + row.contextId + ")";
const other = { version: 1, kind: "mention", contextId: "file", label: "Readme", path: "README.md" };
const message = { text, role: "user", context: { version: 1, records: [other, row] } };
const frame = Buffer.from(JSON.stringify({ _tag: "Chunk", requestId: "7", values: [{ messages: [message] }] }));

test("the Voice chip opens a short, selectable stock sheet without touching the message", () => {
  const sheet = previewRecord(row);
  assert.equal(sheet.kind, "terminal");
  assert.equal(sheet.contextId, row.contextId);
  assert.equal(sheet.label, "Voice");
  assert.equal("payload" in sheet, false);
  assert.match(sheet.terminalLabel, /12:00/);
  assert.equal(sheet.lineEnd, sheet.text.split("\n").length);
  assert.ok(sheet.text.split("\n").every(line => line.length <= 31));
  assert.doesNotMatch(sheet.text, /emphasis|7\.0s|\+8 dB/);
  for (const value of ["120 wpm", "150.4 Hz", "6 st", "20%", "1.2s at 4.5s", "1.25%"])
    assert.ok(sheet.text.includes(value), value);
  assert.doesNotMatch(sheet.text, /null|undefined|NaN|Finish|Drift|Test this message/);
  assert.equal(row.kind, "voice-cues");
});

test("uncertain audio is labelled before numbers and never invents missing values", () => {
  const copy = structuredClone(row);
  copy.payload.measurements = "[Voice cues · ~180 wpm · recording quality uncertain]";
  copy.payload.estimates = { quality: "uncertain", flags: ["low bandwidth"], paceWpm: 180, medianHz: null, pauses: 0 };
  const { text } = previewRecord(copy);
  assert.match(text, /^Uncertain recording\nLow bandwidth/);
  assert.match(text, /180 wpm/);
  assert.doesNotMatch(text, /pitch|Hz|undefined|null|NaN/i);
  assert.match(text, /Pauses +0/);
});

test("the sheet includes timing, pitch movement and personal comparisons only when available", () => {
  const copy = structuredClone(row);
  copy.payload.scope = "dictated portion only";
  copy.payload.measurements = "[Voice cues · median pitch 150 Hz (2 st vs recent 8) · under 1 min since prior usable clip · 1.5 st vs similar time 4 days · -0.5 st vs similar gaps 3 days · pause 0.6s at 5.2s (5% quiet) · possible emphasis on “sample” at 3.2s (+6 dB) · possible emphasis at 10.1s (+7 dB)]";
  Object.assign(copy.payload.estimates, { durationSeconds: 12, pauses: 1, quietPercent: 5,
    pitchDriftSt: -2.5, finishSt: 3.2, recent: { count: 8, medianHz: 134, paceWpm: 142,
      pitchSpanSt: 4.1, quietPercent: 15 } });
  const { text } = previewRecord(copy);
  for (const value of ["Dictated portion only", "0.6s at 5.2s", "under 1 min", "8 clips", "134 Hz",
      "142 wpm", "4.1 st", "15%", "sample", "3.2s", "-2.5 st", "+3.2 st", "1.5 st", "-0.5 st"])
    assert.ok(text.includes(value), value);
  assert.doesNotMatch(text, /10\.1s/);
  assert.ok(text.split("\n").every(line => line.length <= 31));
});

test("show a verified contraction and wrap its context without an orphaned time", () => {
  const copy = structuredClone(row);
  copy.payload.measurements = "[Voice cues · possible emphasis on “doesn't” in “this doesn't change the conclusion” (+11 dB)]";
  const { text } = previewRecord(copy);
  assert.match(text, /“doesn't” +\+11 dB/);
  assert.match(text.replace(/\s+/g, " "), /this doesn't change the conclusion/);
  assert.ok(text.split("\n").every(line => line.length <= 31));
});

test("history and live messages get a view only on the way to mobile, round trips recover the original", () => {
  const view = phonePreview({});
  const delivered = JSON.parse(view.receive(frame, false)[0]);
  const msg = delivered.values[0].messages[0];
  assert.equal(msg.text, text);
  assert.deepEqual(msg.context.records[0], other);
  assert.equal(msg.context.records[1].kind, "terminal");
  const resent = Buffer.from(JSON.stringify({ _tag: "Request", tag: "orchestration.launchThread",
    payload: { initialMessage: msg } }));
  assert.deepEqual(JSON.parse(view.restore(resent)).payload.initialMessage, message);
  assert.deepEqual(JSON.parse(frame).values[0].messages[0], message);
  for (const data of [Buffer.from('{"_tag":"Pong"}'), Buffer.from('{"invalid":"voice-cues"'),
    Buffer.from(JSON.stringify({ _tag: "Request", payload: message })),
    Buffer.from(JSON.stringify({ _tag: "Chunk", values: [{ text: JSON.stringify(row) }] }))])
    assert.equal(view.receive(data, false)[0], data);
});

test("split history preserves Unicode and subsequent frames, including a split through the type name", () => {
  const view = phonePreview({}, true);
  const raw = frame.toString().replace("Test this message.", "🎙️".repeat(12000));
  const split = raw.lastIndexOf("voice-cues") + 4;
  assert.deepEqual(view.receive(Buffer.from("\x1e" + raw.slice(0, split)), false), []);
  const parts = view.receive(Buffer.from(raw.slice(split)), false);
  assert.ok(parts.length > 1);
  assert.ok(parts.every(part => part.length <= 49152));
  const joined = parts.map((p, i) => p.toString().slice(i < parts.length - 1 ? 1 : 0)).join("");
  const m = JSON.parse(joined).values[0].messages[0];
  assert.equal(m.text, JSON.parse(raw).values[0].messages[0].text);
  assert.equal(m.context.records[1].kind, "terminal");
  const first = Buffer.from("\x1eunrelated"), last = Buffer.from("data");
  assert.deepEqual(view.receive(first, false), []);
  assert.deepEqual(view.receive(last, false), [first, last]);
  assert.deepEqual(view.receive(last, false), [last]);
});

test("exit snapshots and deduplicated turn items work without converting unbound or assistant context", () => {
  const view = phonePreview({});
  const items = [{ type: "user_message", text: "", textOmitted: true, context: message.context },
    { ...message, text: "unrelated" }, { ...message, role: "assistant" }];
  const data = Buffer.from(JSON.stringify({ _tag: "Exit", exit: { _tag: "Success", value: { items } } }));
  const seen = JSON.parse(view.receive(data, false)[0]).exit.value.items;
  assert.equal(seen[0].context.records[1].kind, "terminal");
  assert.deepEqual(seen.slice(1), items.slice(1));
  assert.equal(view.receive(Buffer.from("malformed"), true)[0].toString(), "malformed");
  for (const invalid of [{}, { ...row, version: 2 }, { ...row, kind: "terminal" },
    { ...row, payload: { ...row.payload, estimates: null } }]) assert.equal(previewRecord(invalid), undefined);
});

test("paste can replace the reference id, but changes to a sheet or an unrelated RPC pass through", () => {
  const view = phonePreview({});
  const pasted = JSON.parse(view.receive(frame, false)[0]).values[0].messages[0];
  const record = pasted.context.records[1];
  pasted.text = pasted.text.replace(row.contextId, "fresh-id");
  record.contextId = "fresh-id";
  const command = tag => Buffer.from(JSON.stringify({ _tag: "Request", tag,
    payload: { type: "queued-run.edit", ...pasted } }));
  const restored = JSON.parse(view.restore(command("orchestration.dispatchCommand"))).payload;
  assert.deepEqual(restored.context.records[1], { ...row, contextId: "fresh-id" });
  const otherRequest = command("different");
  assert.equal(view.restore(otherRequest), otherRequest);
  record.text += "\nchanged";
  const changed = command("orchestration.dispatchCommand");
  assert.equal(view.restore(changed), changed);
});

test("oversized history passes through in order and the next message still gets a preview", () => {
  const view = phonePreview({}, true);
  const huge = Buffer.alloc(8 * 1024 * 1024 + 1, 32);
  huge[0] = 30;
  const prefix = Buffer.from("\x1eprefix");
  assert.deepEqual(view.receive(prefix, false), []);
  const flushed = view.receive(huge, false);
  assert.equal(flushed.length, 2);
  assert.equal(flushed[0], prefix);
  assert.equal(flushed[1], huge);
  assert.equal(view.receive(frame, false)[0], frame);
  assert.equal(JSON.parse(view.receive(frame, false)[0]).values[0].messages[0].context.records[1].kind, "terminal");
});

test("private mobile history renders desktop takes, preserving other clients, errors and oversized replies", async t => {
  const { relay, HISTORY } = require("../dat3uzzo/phone-relay.cjs");
  const http = require("node:http");
  const { once } = require("node:events");
  const listen = async server => {
    server.listen(0, "127.0.0.1");
    await once(server, "listening");
    t.after(() => { server.closeAllConnections(); server.close(); });
    return server.address().port;
  };
  const desktop = structuredClone(message);
  desktop.context.records[1].payload.source = { device: "Desktop", microphone: "Mic BBAAFF" };
  const page = JSON.stringify({ messages: [desktop] });
  const seen = [];
  let status = 200, body = page;
  const port = await listen(http.createServer((req, res) => {
    seen.push([req.url, req.headers.authorization]);
    res.writeHead(status, { "content-type": "application/json; charset=utf-8", etag: "original" });
    res.write(body.slice(0, 7));
    res.end(body.slice(7));
  }));
  const address = "http://127.0.0.1:" + await listen(relay(() => true, () => {}, port));
  const get = (suffix, extra = {}) => new Promise((resolve, reject) => {
    const url = address + HISTORY + "thread" + suffix;
    http.get(url, { headers: { authorization: "Bearer synthetic", "x-forwarded-for": "192.0.2.1",
      "user-agent": "T3/1 CFNetwork Darwin", ...extra } }, reply => {
      const chunks = [];
      reply.on("data", chunk => chunks.push(chunk));
      reply.on("end", () => resolve([reply, Buffer.concat(chunks).toString()]));
    }).on("error", reject);
  });
  for (const suffix of ["/history?cursor=abc", "/bounded", ""]) {
    const [reply, value] = await get(suffix);
    assert.deepEqual(seen.at(-1), [HISTORY + "thread" + suffix, "Bearer synthetic"]);
    assert.equal(reply.headers.etag, undefined);
    assert.equal(Number(reply.headers["content-length"]), Buffer.byteLength(value));
    const projected = JSON.parse(value).messages[0];
    assert.equal(projected.text, text);
    assert.match(projected.context.records[1].text, /Desktop · Mic BBAAFF/);
  }
  assert.equal((await get("/history", { origin: "https://example.invalid" }))[1], page);
  assert.equal((await get("/transcript"))[1], page);
  status = 401;
  const [reply, error] = await get("/history");
  assert.equal(reply.statusCode, 401);
  assert.equal(error, page);
  status = 200;
  body = " ".repeat(9 * 1024 * 1024) + page;
  assert.equal((await get("/history"))[1], body);
  const stats = await (await fetch(address + "/health")).json();
  assert.equal(stats.historyPreviews, 3);
  assert.equal(stats.requests, 0);
});
