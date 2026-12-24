"use strict";
const { hash, createPublicKey } = require("node:crypto");
const { ServerResponse } = require("node:http");
const { isIP } = require("node:net");
const { crc32 } = require("node:zlib");
const { WebSocket, WebSocketServer } = require("ws");
const { voiceFrame, voiceRecords, voiceBoundary, distinctVoiceSpans, attachVoiceRecord, voiceAnswerFrame,
  attachVoiceAnswers } = require("../web/lib/delivery.js");
const { phonePreview } = require("./phone-preview.cjs");

const digest = value => hash("sha256", value);

function mobileSource(query) {
  const os = query.get("clientOs"), type = query.get("clientDeviceType");
  const model = query.get("clientDeviceModel") || "";
  let device = "Mobile";
  if (os === "iOS") {
    const phone = type === "phone" || /^iPhone(?:\b|\d)/i.test(model);
    const tablet = type === "tablet" || /^iPad(?:\b|\d)/i.test(model);
    device = phone === tablet ? "iOS device" : phone ? "iPhone" : "iPad";
  } else if (os === "Android") {
    device = type === "tablet" ? "Android tablet" : type === "phone" ? "Android phone" : "Android device";
  }
  return { device, microphone: "unknown" };
}

function locateTakes(text, rows, source) {
  const byLength = new Map(), spans = [];
  let remaining = 4 * 1024 * 1024;
  for (const row of rows) {
    const { anchor, length } = row.data;
    if (!length || length > text.length) continue;
    const width = Math.min(12, length);
    if (!byLength.has(width)) byLength.set(width, new Map());
    const index = byLength.get(width);
    if (!index.has(anchor)) index.set(anchor, new Map());
    const group = index.get(anchor);
    if (!group.has(row.data.digest)) group.set(row.data.digest, { rows: [], positions: [] });
    group.get(row.data.digest).rows.push(row);
  }
  for (const [width, index] of byLength) {
    for (let start = 0; start + width <= text.length; start++) {
      const matches = index.get(crc32(text.slice(start, start + width)));
      if (!matches) continue;
      for (const [key, { rows, positions }] of matches) {
        const end = start + rows[0].data.length;
        if (positions.length > rows.length || end > text.length || !voiceBoundary(text, start, end)) continue;
        // A pasted block can repeat the same prefix thousands of times.
        remaining -= end - start;
        if (remaining < 0) return [];
        if (digest(text.slice(start, end)) === key) positions.push({ start, end });
      }
    }
    for (const group of index.values()) {
      for (const { rows, positions } of group.values()) {
        if (rows.length !== positions.length) continue;
        rows.sort((a, b) => a.order - b.order);
        positions.forEach((range, i) => spans.push({ ...range, row: rows[i],
          data: { ...rows[i].data, order: rows[i].order, source } }));
      }
    }
  }
  return distinctVoiceSpans(spans);
}

// T3 authenticates both requests. Only correlate successful requests from the same
// private peer and, for proof-bound connections, the same public device key.
function peer(headers, proof = headers.dpop) {
  const address = headers["x-forwarded-for"]?.split(",").at(-1).trim();
  if (!isIP(address)) return;
  if (!proof) return digest(address);
  try {
    const header = JSON.parse(Buffer.from(proof.split(".", 1)[0], "base64url"));
    const key = createPublicKey({ format: "jwk", key: header.jwk });
    return digest(address + "/" + key.export({ type: "spki", format: "der" }).toString("base64"));
  } catch { return; }
}

// A phone can send the moment the text arrives, before the take is measured. T3 drops a
// silent socket after 15 seconds, so hold a Send for less than half of that.
const PATIENCE = 7000;

function phoneChat(enabled, { patience = PATIENCE, connected: greet } = {}) {
  const waiting = new Map(), pending = [], sent = new Map(), connected = new Map();
  const recent = new Map();
  let sequence = 0;
  const stats = { mobileConnections: 0, attached: 0, previews: 0, historyPreviews: 0, takes: 0, late: 0 };
  function connect(id, client, proof, supportsParts) {
    stats.mobileConnections++;
    greet?.();
    connected.set(id, (connected.get(id) || 0) + 1);
    client.once("close", () => {
      if (connected.get(id) === 1) connected.delete(id);
      else connected.set(id, connected.get(id) - 1);
    });
    return view(id, proof, supportsParts);
  }
  function view(id, proof, supportsParts) {
    // Only a proof-bound device can recover its copied sheets across reconnects.
    const originals = (proof && recent.get(id)) || new Map();
    if (proof) {
      recent.delete(id);
      recent.set(id, originals);
      if (recent.size > 8) recent.delete(recent.keys().next().value);
    }
    return phonePreview(stats, supportsParts, originals);
  }
  function track(id, job) {
    if (!id) return;
    const order = sequence++;
    waiting.set(job, id);
    job.then(data => {
      if (!data || !enabled()) return;
      const row = { id, data, order, at: Date.now() };
      pending.push(row);
      if (pending.length > 128) pending.shift();
      setTimeout(() => {
        const index = pending.indexOf(row);
        if (index >= 0) pending.splice(index, 1);
      }, 600000).unref();
    }).catch(() => {}).finally(() => waiting.delete(job));
  }
  function keep(retry, value) {
    sent.set(retry, value);
    if (sent.size > 32) sent.delete(sent.keys().next().value);
    setTimeout(() => { if (sent.get(retry) === value) sent.delete(retry); }, 600000).unref();
  }
  // Send can arrive while a successful transcription is still being measured.
  async function until(work, deadline) {
    let timeout;
    try {
      await Promise.race([work, new Promise(resolve => {
        timeout = setTimeout(resolve, Math.max(0, deadline - Date.now()));
      })]);
    } finally { clearTimeout(timeout); }
  }
  async function settled(id, deadline) {
    const jobs = [...waiting].filter(([, owner]) => owner === id).map(([job]) => job);
    if (!jobs.length) return true;
    await until(Promise.allSettled(jobs), deadline);
    const late = jobs.some(job => waiting.has(job));
    if (late) stats.late++;
    return enabled() && !late;
  }
  function match(id, text, source) {
    const rows = pending.filter(row => row.id === id && Date.now() - row.at <= 600000);
    const hash = digest(text), exact = rows.filter(row => row.data.digest === hash);
    if (exact.length > 1) return [];
    const spans = exact.length ? [{ start: 0, end: text.length, row: exact[0], data: { ...exact[0].data, source } }] :
      locateTakes(text, rows, source);
    if (!spans.length) return [];
    // A long draft can contain earlier takes. A lone short match becomes
    // ambiguous much sooner, especially on a connection shared across threads.
    const newest = Math.max(...spans.map(s => s.row.at));
    if (spans.length === 1 && Date.now() - newest > (spans[0].data.length < 16 ? 15000 : 120000)) return [];
    return spans;
  }
  // Who said what matters more than a few seconds. Past the deadline the other cues still go.
  async function heard(spans, deadline) {
    const open = spans.map(s => s.data.who).filter(who => who?.ready && !("value" in who));
    if (!open.length) return;
    await until(Promise.all(open.map(who => who.ready)), deadline);
    if (open.some(who => !("value" in who))) stats.late++;
  }
  function consume(spans) {
    for (const { row } of spans) pending.splice(pending.indexOf(row), 1);
    stats.attached++;
    stats.takes += spans.length;
  }
  async function prepare(id, bytes, source = { device: "Mobile", microphone: "unknown" }) {
    if (!id || (!waiting.size && !pending.length && !sent.size) ||
        (!bytes.includes('"orchestration.dispatchCommand"') && !bytes.includes('"orchestration.launchThread"')))
      return;
    if (bytes.includes('"runtime-request.respond"')) return prepareAnswer(id, bytes, source);
    const parsed = voiceFrame(bytes.toString("utf8"));
    if (!parsed || !enabled()) return;
    const { text, key } = parsed;
    if (!text || text.length > 60000) return;
    const retry = JSON.stringify([id, key, digest(text)]);
    const previous = sent.get(retry);
    if (previous) return attachVoiceRecord(parsed, previous);
    const deadline = Date.now() + patience;
    if (!await settled(id, deadline)) return;
    const spans = match(id, text, source);
    if (!spans.length) return;
    await heard(spans, deadline);
    if (!enabled() || spans.some(({ row }) => !pending.includes(row))) return;
    const records = voiceRecords(text, spans);
    const frame = attachVoiceRecord(parsed, records);
    if (!frame) return;
    consume(spans);
    keep(retry, records);
    return frame;
  }
  // A dictated answer reaches the agent as text, so its record goes into the answer.
  async function prepareAnswer(id, bytes, source) {
    const parsed = voiceAnswerFrame(bytes.toString("utf8"));
    if (!parsed || !enabled()) return;
    const retry = JSON.stringify([id, parsed.key, digest(JSON.stringify(parsed.answers))]);
    const previous = sent.get(retry);
    if (previous) return attachVoiceAnswers(parsed, previous);
    const deadline = Date.now() + patience;
    if (!await settled(id, deadline)) return;
    const answers = {}, used = [];
    for (const [question, text] of Object.entries(parsed.answers)) {
      const spans = match(id, text, source);
      if (!spans.length || spans.some(s => used.includes(s.row))) continue;
      await heard(spans, deadline);
      if (!enabled() || spans.some(({ row }) => !pending.includes(row))) continue;
      used.push(...spans.map(s => s.row));
      answers[question] = { text, records: voiceRecords(text, spans, "answer") };
      consume(spans);
    }
    if (!Object.keys(answers).length) return;
    keep(retry, answers);
    return attachVoiceAnswers(parsed, answers);
  }
  return { track, prepare, stats, connect, active: id => connected.has(id),
    history: (id, proof, bytes) => view(id, proof, false).history(bytes) };
}

function pipe(from, to, transform) {
  let queue = Promise.resolve();
  let queued = 0;
  from.on("message", (data, binary) => {
    // Preserve RPC order across a pending match and apply backpressure on slow devices.
    if (++queued === 1) from.pause();
    queue = queue.then(async () => {
      if (to.readyState !== WebSocket.OPEN) return;
      let output;
      try { output = await transform?.(data, binary); } catch { /* preserve the original frame */ }
      for (const part of Array.isArray(output) ? output : [output ?? data]) {
        if (to.readyState !== WebSocket.OPEN) return;
        await new Promise((resolve, reject) =>
          to.send(part, { binary }, error => error ? reject(error) : resolve()));
      }
    }).catch(() => to.terminate()).finally(() => {
      if (--queued === 0 && from.readyState === WebSocket.OPEN) from.resume();
    });
  });
  from.once("close", (code, reason) => {
    if (to.readyState !== WebSocket.OPEN) return;
    if ([1005, 1006, 1015].includes(code)) to.close();
    else to.close(code, reason);
  });
  from.on("error", () => to.terminate());
}

function attachChat(server, upstream, headers, chat) {
  const incoming = new WebSocketServer({ noServer: true, clientTracking: false,
    handleProtocols: (_, req) => req.selectedProtocol || false });
  server.on("upgrade", (req, socket, head) => {
    socket.on("error", () => socket.destroy());
    let answered = false;
    const reject = (code, response) => {
      if (answered || !socket.writable) return response?.destroy();
      answered = true;
      const downstream = new ServerResponse(req);
      downstream.assignSocket(socket);
      downstream.on("error", () => socket.destroy());
      downstream.once("finish", () => socket.end());
      downstream.writeHead(code, { ...headers(response?.headers || {}), connection: "close" });
      if (!response) return downstream.end();
      response.on("error", () => socket.destroy());
      response.pipe(downstream);
    };
    if (req.method !== "GET" || req.url.split("?")[0] !== "/ws" || !req.headers["x-forwarded-for"])
      return reject(404);
    const h = headers(req.headers);
    for (const key of Object.keys(h)) if (key.startsWith("sec-websocket-")) delete h[key];
    let remote;
    try {
      const protocols = req.headers["sec-websocket-protocol"]?.split(",").map(s => s.trim()) || [];
      remote = new WebSocket("ws://127.0.0.1:" + upstream + req.url, protocols,
        { headers: h, handshakeTimeout: 10000, perMessageDeflate: false });
    } catch { return reject(400); }
    socket.once("close", () => remote.terminate());
    remote.on("error", () => reject(502));
    remote.once("unexpected-response", (_, res) => reject(res.statusCode, res));
    remote.once("open", () => {
      if (socket.destroyed) return remote.terminate();
      req.selectedProtocol = remote.protocol;
      incoming.handleUpgrade(req, socket, head, client => {
        answered = true;
        const query = new URL(req.url, "http://localhost").searchParams;
        const mobile = query.get("clientSurface") === "mobile";
        const proof = query.get("dpop") || h.dpop;
        const id = mobile && peer(h, proof);
        const source = id && mobileSource(query);
        if (source) chat.stats.lastMobileDevice = source.device;
        const view = id ? chat.connect(id, client, proof, query.has("frameParts")) : undefined;
        pipe(client, remote, view ? async data => {
          const original = view.restore(data);
          return await chat.prepare(id, original, source) ?? original;
        } : undefined);
        pipe(remote, client, view?.receive);
      });
    });
  });
}

module.exports = { peer, phoneChat, attachChat, mobileSource };
