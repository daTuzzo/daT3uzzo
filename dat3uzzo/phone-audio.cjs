"use strict";
const { setImmediate: yieldTurn } = require("node:timers/promises");
const analysis = require("../web/lib/prosody.js")(require("../web/lib/yin.js"));

// T3's encodeSpeechPcmRequest puts a little-endian length and UTF-8 options ahead of the PCM.
// The high bit selects 16-bit samples. Older phones send 32-bit floats instead.
const MAX_OPTIONS = 300000;
const MAX_SAMPLES = 900 * 16000;
const MAX_BODY = 4 + MAX_OPTIONS + MAX_SAMPLES * 4;

async function analyze(body, text, rows, cancelled = () => false, receivedAt = Date.now()) {
  if (typeof text !== "string" || !text.trim() || text.length > 60000 ||
      /^\s*[!/]/.test(text) || text.includes("[Voice cues") || body.length < 5) return null;
  const header = body.readUInt32LE(0);
  const start = 4 + (header & 0x7fffffff);
  const width = header >>> 31 ? 2 : 4;
  const count = (body.length - start) / width;
  if (start > MAX_OPTIONS + 4 || !Number.isInteger(count) || count < 1 || count > MAX_SAMPLES) return null;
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
    const result = stream.finish(analysis.countWords(text), receivedAt);
    if (!result) return null;
    const { note, usable } = analysis.describe(result, rows);
    return { note, sample: usable ? { point: result.point, detail: result.detail } : null };
  } finally {
    stream.clear();
  }
}

// Each paired session gets an independent, memory-only baseline.
function phoneProfile() {
  const rows = [];
  return async function observe(audio, original, cancelled = () => false, receivedAt) {
    try {
      const payload = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(original));
      const result = await analyze(audio, payload?.text, rows, cancelled, receivedAt);
      if (!result || cancelled()) return null;
      if (result.sample) {
        rows.push(result.sample);
        if (rows.length > 96) rows.shift();
      }
      if (!result.note) return null;
      const digest = require("node:crypto").createHash("sha256")
        .update(payload.text.trim().replace(/\r\n?/g, "\n")).digest("hex");
      return { digest, note: result.note };
    } catch { return null; }
  };
}

module.exports = { analyze, MAX_BODY, phoneProfile };
