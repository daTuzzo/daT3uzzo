"use strict";
const http = require("node:http");
const { readFileSync } = require("node:fs");
const { createHash } = require("node:crypto");
const { phoneProfile, MAX_BODY } = require("./phone-audio.cjs");

const PATH = "/api/voice/cloud/openai/transcribe";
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

function relay(enabled, publish, upstream = 3773) {
  const profiles = new Map();
  let pending = 0, requests = 0, measured = 0;
  return http.createServer((req, res) => {
    if (req.url === "/health" && req.method === "GET" && !req.headers["x-forwarded-for"]) {
      res.writeHead(200, { "content-type": "application/json", "cache-control": "no-store" });
      return res.end(JSON.stringify({ relay: process.pid, parent: process.ppid, requests, measured }));
    }
    if (req.url.split("?")[0] !== PATH || !["POST", "OPTIONS"].includes(req.method)) {
      return res.writeHead(404).end();
    }
    requests++;
    const receivedAt = Date.now();
    const h = headers(req.headers);
    // T3 authenticates the unchanged request. Browser uploads are measured in the composer.
    const capture = req.method === "POST" && pending < 2 && h.authorization && h["x-forwarded-for"] &&
      !h.origin && !h["sec-fetch-mode"] && !h["content-encoding"] &&
      /CFNetwork|Darwin|T3Code/i.test(h["user-agent"] || "") &&
      Number(h["content-length"] || 0) <= MAX_BODY && enabled();
    let audio, released = false, analyzing = false;
    if (capture) {
      pending++;
      h["accept-encoding"] = "identity";
      audio = collect(req, MAX_BODY);
    }
    function release() {
      if (capture && !released) pending--;
      released = true;
    }
    function failure() {
      release();
      if (res.headersSent) res.destroy();
      else res.writeHead(502).end();
    }
    const outgoing = http.request({ host: HOST, port: upstream, method: req.method,
      path: req.url, headers: h, timeout: 140000 }, reply => {
      reply.on("error", failure);
      res.writeHead(reply.statusCode, headers(reply.headers));
      if (capture && reply.statusCode === 200 && !reply.headers["content-encoding"]) {
        const response = collect(reply, MAX_REPLY);
        reply.once("end", async () => {
          analyzing = true;
          try {
            const body = audio(), json = response();
            if (!body || !json || !enabled() || res.destroyed) return;
            const key = createHash("sha256").update(h.authorization).digest("hex");
            const observe = profiles.get(key) || phoneProfile();
            profiles.delete(key);
            profiles.set(key, observe);
            if (profiles.size > 8) profiles.delete(profiles.keys().next().value);
            const data = await observe(body, json, () => released, receivedAt);
            if (data && enabled()) {
              publish(data);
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
}

if (require.main === module) {
  function enabled() {
    try {
      const state = JSON.parse(readFileSync(process.argv[2], "utf8").replace(/^\uFEFF/, ""));
      return state.enabled !== false && state.mods?.["voice-cues"] === true && state.mods?.["phone-relay"] === true;
    } catch { return false; }
  }
  const server = relay(enabled, data => process.stdout.write(JSON.stringify(data) + "\n"));
  server.listen(47614, HOST);
  process.stdin.on("end", () => server.close(() => process.exit(0))).resume();
}

module.exports = { relay, PATH };
