"use strict";
const http = require("node:http");
const { readFileSync } = require("node:fs");
const { createHash } = require("node:crypto");
const { phoneProfile, MAX_BODY, pcmPieces } = require("./phone-audio.cjs");
const { voiceMeasured } = require("../web/lib/delivery.js");
const { peer, phoneChat, attachChat } = require("./phone-chat.cjs");
const { MAX_BYTES } = require("./phone-preview.cjs");

const PATH = "/api/voice/cloud/openai/transcribe";
const HISTORY = "/api/orchestration/threads/";
const HOST = "127.0.0.1";
const MAX_REPLY = 256 * 1024;

function headers(source) {
  const result = { ...source };
  for (const name of ["connection", "keep-alive", "transfer-encoding", "upgrade", "proxy-connection",
    "proxy-authorization", "proxy-authenticate", "te", "trailer", ...(source.connection || "").split(",")])
    delete result[name.trim().toLowerCase()];
  return result;
}

function collect(stream, maximum) {
  let chunks = [], size = 0;
  stream.on("data", chunk => {
    size += chunk.length;
    if (size > maximum) chunks = null;
    else chunks.push(chunk);
  });
  return () => chunks && stream.complete ? Buffer.concat(chunks, size) : null;
}

// Older pages can arrive outside the chat socket. Transform only authenticated
// mobile JSON responses. Stream large or unsupported replies unchanged.
function historyResponse(reply, res, chat, id, proof) {
  const h = headers(reply.headers);
  const chunks = [];
  let size = 0;
  function accumulate(chunk) {
    chunks.push(chunk);
    size += chunk.length;
    if (size <= MAX_BYTES) return;
    reply.removeListener("data", accumulate);
    res.writeHead(reply.statusCode, h);
    for (const buffered of chunks) res.write(buffered);
    chunks.length = 0;
    reply.pipe(res);
  }
  reply.on("data", accumulate);
  reply.once("end", () => {
    if (res.headersSent || res.destroyed || !reply.complete) return;
    const bytes = Buffer.concat(chunks, size);
    const output = chat.history(id, proof, bytes);
    if (output) {
      h["content-length"] = String(output.length);
      h["cache-control"] = "private, no-store";
      for (const name of ["etag", "last-modified", "digest", "content-md5"]) delete h[name];
    }
    res.writeHead(reply.statusCode, h);
    res.end(output || bytes);
  });
}

function profileKey(h, id) {
  return (h.dpop && id) || createHash("sha256").update(h.authorization).digest("hex");
}

function relay(enabled, publish, upstream = 3773, align) {
  const profiles = new Map();
  const chat = phoneChat(enabled, { connected: () => { if (enabled()) align?.warm?.(); } });
  let pending = 0, requests = 0, measured = 0;
  const server = http.createServer((req, res) => {
    if (req.url === "/health" && req.method === "GET" && !req.headers["x-forwarded-for"]) {
      res.writeHead(200, { "content-type": "application/json", "cache-control": "no-store" });
      return res.end(JSON.stringify({ relay: process.pid, parent: process.ppid, requests, measured, ...chat.stats }));
    }
    const path = req.url.split("?")[0];
    const history = path.startsWith(HISTORY) && req.headers["x-forwarded-for"] &&
      ["GET", "HEAD", "OPTIONS"].includes(req.method);
    if (!history && (path !== PATH || !["POST", "OPTIONS"].includes(req.method))) {
      return res.writeHead(404).end();
    }
    if (!history) requests++;
    const receivedAt = Date.now();
    const h = headers(req.headers);
    // T3 authenticates the unchanged request. Browser uploads are measured in the composer.
    const mobile = h.authorization && h["x-forwarded-for"] && !h.origin && !h["sec-fetch-mode"] &&
      /CFNetwork|Darwin|T3Code/i.test(h["user-agent"] || "");
    const preview = history && mobile && req.method === "GET" &&
      /^[^/]+(?:\/(?:history|bounded))?$/.test(path.slice(HISTORY.length)) && peer(h);
    if (preview) h["accept-encoding"] = "identity";
    const capture = req.method === "POST" && pending < 2 && mobile && !h["content-encoding"] &&
      Number(h["content-length"] || 0) <= MAX_BODY && enabled();
    let audio, released = false, analyzing = false;
    if (capture) {
      pending++;
      h["accept-encoding"] = "identity";
      audio = collect(req, MAX_BODY);
      // Compare voices during transcription, only for a phone T3 already accepted: an earlier
      // upload, or the chat connection that is open now.
      req.once("end", () => {
        const id = peer(h);
        if (chat.active(id) || profiles.has(profileKey(h, id))) hear(audio());
      });
    }
    let voices;
    function hear(body) {
      if (!voices && body && align?.voices && enabled()) voices = align.voices(pcmPieces(body), receivedAt);
      return voices;
    }
    function release() {
      if (capture && !released) pending--;
      released = true;
      voices?.drop();
    }
    function failure() {
      release();
      if (res.headersSent) res.destroy();
      else res.writeHead(502).end();
    }
    const outgoing = http.request({ host: HOST, port: upstream, method: req.method,
      path: req.url, headers: h, timeout: 140000 }, reply => {
      reply.on("error", failure);
      if (preview && reply.statusCode === 200 && !reply.headers["content-encoding"] &&
          /^application\/json\b/i.test(reply.headers["content-type"] || "") &&
          Number(reply.headers["content-length"] || 0) <= MAX_BYTES)
        return historyResponse(reply, res, chat, preview, h.dpop);
      res.writeHead(reply.statusCode, headers(reply.headers));
      if (capture && reply.statusCode === 200 && !reply.headers["content-encoding"]) {
        const response = collect(reply, MAX_REPLY);
        reply.once("end", async () => {
          analyzing = true;
          try {
            const body = audio(), json = response();
            if (!body || !json || !enabled() || res.destroyed) return;
            const id = peer(h);
            const key = profileKey(h, id);
            const observe = profiles.get(key) || phoneProfile(align);
            profiles.delete(key);
            profiles.set(key, observe);
            if (profiles.size > 8) profiles.delete(profiles.keys().next().value);
            const job = observe(body, json, () => released, receivedAt, hear(body)?.finish);
            chat.track(id, job);
            const data = await job;
            if (data && enabled()) {
              // A paired socket binds its own record. Avoid leaving an unclaimed
              // fallback that identical text in a different thread could pick up.
              if (!chat.active(id)) {
                const fallback = () => {
                  if (!enabled() || chat.active(id)) return;
                  const { measurements, estimates, speakers } = voiceMeasured(data);
                  publish({ digest: data.digest, note: measurements, estimates, speakers,
                    source: { device: "Mobile", microphone: "unknown" } });
                };
                if (data.who?.ready) data.who.ready.then(fallback).catch(() => {});
                else fallback();
              }
              measured++;
            }
          } catch { /* a failed measurement cannot change a successful transcription */ }
          finally { release(); }
        });
      }
      reply.pipe(res);
    });
    outgoing.on("timeout", () => outgoing.destroy());
    outgoing.on("error", failure);
    req.on("error", () => outgoing.destroy());
    res.once("close", () => {
      if (!res.writableFinished) outgoing.destroy();
      if (!analyzing || !res.writableFinished) release();
    });
    req.pipe(outgoing);
  });
  attachChat(server, upstream, headers, chat);
  return server;
}

// The relay already has private pipes to its parent. No additional listener or token.
function phoneTiming(input, output) {
  const waiting = new Map(), hearing = new Map();
  let sequence = 0;
  const lines = require("node:readline").createInterface({ input });
  lines.on("line", line => {
    try {
      const { align, words, voice, speakers } = JSON.parse(line);
      if (voice) hearing.get(voice)?.(speakers);
      else waiting.get(align)?.(words);
    } catch { /* optional timing */ }
  });
  function voices(pieces, receivedAt = Date.now()) {
    const voice = ++sequence;
    let asked = false, dropped = false, first = true;
    if (output.writableNeedDrain) return { finish: async () => null, drop() {} };
    for (const pcm of pieces) {
      output.write(JSON.stringify({ voice, first, receivedAt, pcm: pcm.toString("base64") }) + "\n");
      first = false;
    }
    return {
      finish: raw => new Promise(resolve => {
        asked = true;
        function finish(speakers) {
          clearTimeout(timer);
          hearing.delete(voice);
          resolve(speakers ?? null);
        }
        const timer = setTimeout(finish, 60000).unref();
        hearing.set(voice, finish);
        output.write(JSON.stringify({ voice, raw }) + "\n");
      }),
      drop() {
        if (!asked && !dropped) output.write(JSON.stringify({ voice, drop: true }) + "\n");
        dropped = true;
      },
    };
  }
  return Object.assign((raw, windows) => new Promise(resolve => {
    if (waiting.size >= 2 || output.writableNeedDrain) return resolve([]);
    const align = ++sequence;
    function finish(words) {
      clearTimeout(timer);
      waiting.delete(align);
      resolve(words);
    }
    const timer = setTimeout(finish, 10000).unref();
    waiting.set(align, finish);
    output.write(JSON.stringify({ align, raw, windows }) + "\n");
  }), { voices, warm() { output.write('{"warm":true}\n'); } });
}

if (require.main === module) {
  function enabled() {
    try {
      const state = JSON.parse(readFileSync(process.argv[2], "utf8").replace(/^\uFEFF/, ""));
      return state.enabled !== false && state.mods?.["voice-cues"] === true && state.mods?.["phone-relay"] === true;
    } catch { return false; }
  }
  const server = relay(enabled, data => process.stdout.write(JSON.stringify(data) + "\n"),
    3773, phoneTiming(process.stdin, process.stdout));
  server.listen(47614, HOST);
  process.stdin.on("end", () => server.close(() => process.exit(0))).resume();
}

module.exports = { relay, PATH, HISTORY, phoneTiming };
