"use strict";
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { analyze, phoneProfile } = require("../dat3uzzo/phone-audio.cjs");
const utterance = require("./utterance.cjs");

function request({ pcm = utterance(), float = false, translate = false } = {}) {
  const options = Buffer.from(JSON.stringify({
    speechLanguage: "auto", speechTranslateToEnglish: translate, speechCustomWords: [],
    speechRemoveFillerWords: true, speechSilenceFiltering: true
  }));
  const header = Buffer.alloc(4);
  header.writeUInt32LE(options.length + (float ? 0 : 0x80000000));
  const audio = float ? pcm : Int16Array.from(pcm, n => Math.round(n * 32768));
  return Buffer.concat([header, options, Buffer.from(audio.buffer)]);
}

const text = "Here are fifteen words used to test a recording before the cleanup removes most words.";
module.exports = { request, text };

test("phone PCM and float uploads preserve the desktop measurements", async () => {
  const { note, sample } = await analyze(request(), text, [], undefined, Date.now() - 60000);
  assert.match(note, /150 wpm.*pause 0.8s at 2.4s.*possible emphasis.*rising finish/);
  assert.deepEqual(Object.keys(sample).sort(), ["detail", "point"]);
  assert.equal((await analyze(request({ float: true }), text, [])).note, note);
  const rows = Array(6).fill(sample);
  const fast = await analyze(request({ pcm: utterance({pitch: 165}) }), text + " and seven more words at the end", rows);
  assert.match(fast.note, /faster than usual.*higher pitch than usual/);
  assert.doesNotMatch(fast.note, /self-tagged|frustrated|sarcastic/);
  const shifted = await analyze(request({pcm: utterance({shift: true})}), text, rows);
  assert.equal(shifted.sample, null);
  assert.match(shifted.note, /recording quality uncertain/);
});

test("skip cancellation, silence, unsuitable audio, translations, commands and duplicate notes", async () => {
  const body = request();
  for (const raw of ["", " /help", "!run", text + "\n[Voice cues · test]"]) {
    assert.equal(await analyze(body, raw, []), null);
  }
  const bad = request({float: true});
  bad.writeFloatLE(NaN, bad.length - 4);
  for (const data of [bad, body.subarray(0, 3), body.subarray(0, -1), request({translate: true}),
                     request({pcm: new Float32Array(50000)})]) {
    assert.equal(await analyze(data, text, []), null);
  }
  let iterations = 0;
  assert.equal(await analyze(body, text, [], () => ++iterations > 1), null);
});

test("paired profiles calibrate without labels and keep cues out of the transcript", async () => {
  const personal = phoneProfile(), other = phoneProfile();
  const body = request();
  const response = Buffer.from(JSON.stringify({ text, extra: true }));
  const unknown = Buffer.from("unexpected response");
  assert.equal(await personal(body, unknown), null);
  const malformed = Buffer.from(body);
  malformed[4] = 0xff;
  assert.equal(await personal(malformed, response), null);
  assert.equal(await personal(body, response, () => true), null);
  const higher = request({ pcm: utterance({pitch: 165}) });
  for (let i = 0; i < 6; i++) {
    const updated = await personal(body, response, undefined, Date.now() - (6 - i) * 60000);
    assert.deepEqual(Object.keys(updated).sort(), ["digest", "note"]);
    assert.match(updated.digest, /^[0-9a-f]{64}$/);
    assert.doesNotMatch(updated.note, /than usual|self-tagged/);
  }
  assert.match((await personal(higher, response)).note, /higher pitch than usual/);
  assert.doesNotMatch((await other(higher, response)).note, /than usual/);
  assert.deepEqual(JSON.parse(response), { text, extra: true });
});

test("the relay forwards once, preserves authentication and returns the original bytes", { timeout: 8000 }, async t => {
  const { relay, PATH } = require("../dat3uzzo/phone-relay.cjs");
  const http = require("node:http");
  const { once } = require("node:events");
  const { createHash } = require("node:crypto");
  const body = request();
  const payload = JSON.stringify({ text, test: true }, null, 2) + "\n";
  const received = [], notes = [];
  let status = 200, enabled = true, response = payload;
  const listen = async server => {
    server.listen(0, "127.0.0.1");
    await once(server, "listening");
    t.after(() => { server.close(); server.closeAllConnections(); });
    return server.address().port;
  };
  const upstream = await listen(http.createServer(async (req, res) => {
    const bytes = [];
    for await (const chunk of req) bytes.push(chunk);
    received.push({ url: req.url, headers: req.headers, body: Buffer.concat(bytes) });
    res.writeHead(status, { "content-type": "application/json", "x-test": "present" });
    res.write(response.slice(0, 3));
    res.end(response.slice(3));
  }));
  const ready = Promise.withResolvers();
  const port = await listen(relay(() => enabled, data => { notes.push(data); ready.resolve(); }, upstream));
  const path = PATH + "?model=test";
  const headers = { host: "test.invalid", authorization: "Bearer synthetic", dpop: "test",
    "user-agent": "T3/1 CFNetwork Darwin", "x-forwarded-for": "192.0.2.1",
    "x-forwarded-proto": "https", "content-type": "application/octet-stream" };
  const send = (extra = {}, url = path) => new Promise((resolve, reject) => {
    const req = http.request({ host: "127.0.0.1", port, method: "POST", path: url,
      headers: { ...headers, ...extra } }, res => {
      const chunks = [];
      res.on("data", chunk => chunks.push(chunk));
      res.on("end", () => resolve([res.statusCode, Buffer.concat(chunks).toString(), res.headers["x-test"]]));
    });
    req.on("error", reject);
    req.end(body);
  });
  assert.equal((await send({}, PATH + "/other"))[0], 404);
  assert.equal(received.length, 0);
  status = 401;
  assert.deepEqual(await send(), [401, payload, "present"]);
  status = 200;
  enabled = false;
  assert.deepEqual(await send(), [200, payload, "present"]);
  enabled = true;
  assert.deepEqual(await send({ origin: "https://test.invalid" }), [200, payload, "present"]);
  response = "malformed";
  assert.deepEqual(await send(), [200, response, "present"]);
  response = payload;
  assert.deepEqual(await send(), [200, payload, "present"]);
  await ready.promise;
  assert.equal(received.length, 5);
  for (const row of received) {
    assert.deepEqual(row.body, body);
    assert.equal(row.url, path);
    for (const [k, v] of Object.entries(headers)) assert.equal(row.headers[k], v);
  }
  assert.equal(notes.length, 1);
  assert.equal(notes[0].digest, createHash("sha256").update(text).digest("hex"));
  assert.match(notes[0].note, /150 wpm.*pause/);
  assert.equal((await (await fetch("http://127.0.0.1:" + port + "/health")).json()).measured, 1);
});
