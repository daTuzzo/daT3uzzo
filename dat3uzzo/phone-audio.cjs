"use strict";
const { setImmediate: yieldTurn } = require("node:timers/promises");
const { hash } = require("node:crypto");
const { crc32 } = require("node:zlib");
const analysis = require("../web/lib/prosody.js")(require("../web/lib/yin.js"));

// T3's encodeSpeechPcmRequest puts a little-endian length and UTF-8 options ahead of the PCM.
// The high bit selects 16-bit samples. Older phones send 32-bit floats instead.
const MAX_OPTIONS = 300000;
const MAX_SAMPLES = 900 * 16000;
const MAX_BODY = 4 + MAX_OPTIONS + MAX_SAMPLES * 4;

function layout(body) {
  if (body.length < 5) return null;
  const header = body.readUInt32LE(0);
  const start = 4 + (header & 0x7fffffff);
  const width = header >>> 31 ? 2 : 4;
  const count = (body.length - start) / width;
  if (start > MAX_OPTIONS + 4 || !Number.isInteger(count) || count < 1 || count > MAX_SAMPLES) return null;
  return { start, width, count };
}

// 16-bit samples in pieces that fit one line of the private pipe to the helper.
function* pcmPieces(body, samples = 240000) {
  const shape = layout(body);
  if (!shape) return;
  const { start, width, count } = shape;
  for (let i = 0; i < count; i += samples) {
    const length = Math.min(samples, count - i);
    if (width === 2) { yield body.subarray(start + i * 2, start + (i + length) * 2); continue; }
    const pcm = Buffer.alloc(length * 2);
    for (let j = 0; j < length; j++) {
      const value = Math.round((body.readFloatLE(start + (i + j) * 4) || 0) * 32768);
      pcm.writeInt16LE(Math.max(-32768, Math.min(32767, value)), j * 2);
    }
    yield pcm;
  }
}

async function analyze(body, text, rows, cancelled = () => false, receivedAt = Date.now(), verify) {
  if (typeof text !== "string" || !text.trim() || text.length > 60000 ||
      /^\s*[!/]/.test(text) || text.includes("[Voice cues")) return null;
  const shape = layout(body);
  if (!shape) return null;
  const { start, width, count } = shape;
  let options;
  try {
    options = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(body.subarray(4, start)));
  } catch { return null; }
  if (!options || typeof options.speechLanguage !== "string" || options.speechTranslateToEnglish !== false) return null;
  const stream = analysis.recording();
  const frame = new Float32Array(16000);
  try {
    for (let i = 0; i < count; i += frame.length) {
      if (cancelled()) return null;
      const length = Math.min(frame.length, count - i);
      for (let j = 0; j < length; j++) {
        const offset = start + (i + j) * width;
        const value = width === 2 ? body.readInt16LE(offset) / 32768 : body.readFloatLE(offset);
        if (!Number.isFinite(value) || Math.abs(value) > 1) return null;
        frame[j] = value;
      }
      stream.push(frame.subarray(0, length));
      await yieldTurn();
    }
    if (cancelled()) return null;
    const result = stream.finish(analysis.countWords(text), receivedAt, true);
    if (!result) return null;
    const { note, usable, measurements, limited } = analysis.describe(result, rows);
    if (verify && !limited && measurements.medianHz && result.accents?.length) {
      // Copy only the short windows around peaks. The first frame covers two hops.
      const windows = result.accents.map(({ i }) => {
        const center = (i + 1) * 320;
        const lo = Math.max(0, center - 24000), hi = Math.min(count, center + 24000);
        const pcm = Buffer.alloc((hi - lo) * 2);
        if (width === 2) body.copy(pcm, 0, start + lo * 2, start + hi * 2);
        else for (let j = lo; j < hi; j++) {
          const value = Math.round(body.readFloatLE(start + j * 4) * 32768);
          pcm.writeInt16LE(Math.max(-32768, Math.min(32767, value)), (j - lo) * 2);
        }
        return { i, pcm: pcm.toString("base64") };
      });
      verify(windows, result);
    }
    return { note, estimates: measurements, sample: usable ? { point: result.point, detail: result.detail } : null };
  } finally {
    stream.clear();
  }
}

// Each paired session gets an independent, memory-only baseline.
function phoneProfile(align) {
  const rows = [];
  return async function observe(audio, original, cancelled = () => false, receivedAt, voices) {
    try {
      const payload = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(original));
      let verification;
      const result = await analyze(audio, payload?.text, rows, cancelled, receivedAt,
        align && ((windows, clip) => { verification = { windows, clip }; }));
      if (!result || cancelled()) return null;
      const prior = verification && rows.slice();
      if (result.sample) {
        rows.push(result.sample);
        if (rows.length > 96) rows.shift();
      }
      if (!result.note) return null;
      const text = payload.text.trim().replace(/\r\n?/g, "\n");
      const who = voices && {};
      if (who) who.ready = voices(text).then(value => {
        who.value = value;
        // Another person's take, or a shared one, must not move the usual speaker's baseline.
        const other = value && (value.voices.length > 1 || (value.voices[0].voice !== "?" && !value.voices[0].usual));
        const index = other ? rows.indexOf(result.sample) : -1;
        if (index >= 0) rows.splice(index, 1);
      }).catch(() => {});
      // CRC only indexes possible starts. A full SHA-256 match is required.
      const data = { digest: hash("sha256", text), anchor: crc32(text.slice(0, 12)),
        length: text.length, note: result.note, estimates: result.estimates, ...(who && { who }) };
      // Send takes a snapshot of this note. A late reply cannot mutate a sent record.
      if (verification) enrich(data, align, text, verification, prior).catch(() => {});
      return data;
    } catch { return null; }
  };
}

async function enrich(data, align, text, { windows, clip }, prior) {
  const aligned = await align(text, windows);
  if (aligned?.length)
    data.note = analysis.describe(clip, prior, { aligned, raw: text, cleaned: text }).note;
}

module.exports = { analyze, MAX_BODY, phoneProfile, pcmPieces };
