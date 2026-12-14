"use strict";
const { isDeepStrictEqual } = require("node:util");
const { isUtf8 } = require("node:buffer");

const voiceDisplay = require("../web/lib/voice-display.js");

const PREFIX = "dat3uzzo-voice-";
const MAX_BYTES = 8 * 1024 * 1024;
const PART_BYTES = 48 * 1024;

// The stock mobile sheet can display selectable terminal text. Only the copy
// returned to that client gets this shape. The link still points to Voice.
function previewRecord(record) {
  const p = record?.payload;
  if (record?.version !== 1 || record.kind !== "voice-cues" || record.label !== "Voice" ||
      typeof record.contextId !== "string" || !/^[a-z0-9_-]{1,128}$/i.test(record.contextId) ||
      !["dictation", "dictated portion only"].includes(p?.scope) ||
      JSON.stringify(record).length > 65000) return;
  const lines = voiceDisplay(p);
  if (!lines) return;
  const time = /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(p.sentLocal) ? " · " + p.sentLocal : "";
  const text = lines.join("\n");
  if (text.length > 64000) return;
  return { version: 1, contextId: record.contextId, kind: "terminal", label: "Voice",
    terminalId: PREFIX + record.contextId, terminalLabel: "Voice" + time,
    lineStart: 1, lineEnd: lines.length, text };
}

// T3's socketFrameParts uses a record separator on each non-final UTF-8 part.
function split(bytes) {
  const parts = [];
  while (bytes.length > PART_BYTES) {
    let end = PART_BYTES - 1;
    while ((bytes[end] & 0xc0) === 0x80) end--;
    parts.push(Buffer.concat([Buffer.from([30]), bytes.subarray(0, end)]));
    bytes = bytes.subarray(end);
  }
  return [...parts, bytes];
}

function phonePreview(stats, supportsParts = false, originals = new Map()) {
  let pending = [], size = 0, bypass = false;
  function receive(bytes, binary) {
    const more = !binary && supportsParts && bytes[0] === 30;
    if (!binary && bypass) {
      bypass = more;
      return [bytes];
    }
    let frames = [bytes];
    if (!binary && (more || pending.length)) {
      pending.push(bytes);
      size += bytes.length;
      const tooLarge = size > MAX_BYTES || pending.length >= 256;
      if (more && !tooLarge) return [];
      frames = pending;
      pending = [];
      size = 0;
      bypass = more;
      if (tooLarge) return frames;
      bytes = Buffer.concat(frames.map((part, i) => i === frames.length - 1 ? part : part.subarray(1)));
    }
    const output = format(bytes, false);
    if (!output) return frames;
    return supportsParts && !binary ? split(output) : [output];
  }
  function format(bytes, history) {
    if (bytes.length > MAX_BYTES || !bytes.includes('"voice-cues"') || !isUtf8(bytes)) return;
    try {
      const rpc = JSON.parse(bytes);
      const root = history ? rpc : rpc?._tag === "Chunk" ? rpc.values : rpc?._tag === "Exit" && rpc.exit?._tag === "Success"
        ? rpc.exit.value : null;
      let changed = 0;
      function visit(value) {
        if (!value || typeof value !== "object") return;
        if (Array.isArray(value)) return value.forEach(visit);
        const { context, text } = value;
        if ((value.role === "user" || value.type === "user_message") &&
            context?.version === 1 && Array.isArray(context.records)) {
          for (const [i, record] of context.records.entries()) {
            if (record?.kind !== "voice-cues" || !(value.textOmitted === true ||
                (typeof text === "string" && text.includes("t3-context://v1/voice-cues/" + record.contextId + ")")))) continue;
            const sheet = previewRecord(record);
            if (!sheet) continue;
            originals.delete(sheet.terminalId);
            originals.set(sheet.terminalId, { record, sheet });
            if (originals.size > 200) originals.delete(originals.keys().next().value);
            context.records[i] = sheet;
            changed++;
          }
          return;
        }
        for (const [key, child] of Object.entries(value)) if (key !== "context") visit(child);
      }
      visit(root);
      if (!changed) return;
      const output = Buffer.from(JSON.stringify(rpc));
      stats.previews = (stats.previews || 0) + changed;
      if (history) stats.historyPreviews = (stats.historyPreviews || 0) + changed;
      return output;
    } catch { return; }
  }
  function restore(bytes) {
    if (!originals.size || bytes.length > MAX_BYTES || !bytes.includes(PREFIX)) return bytes;
    try {
      const rpc = JSON.parse(bytes);
      if (rpc?._tag !== "Request") return bytes;
      const msg = rpc.tag === "orchestration.launchThread" ? rpc.payload?.initialMessage :
        rpc.tag === "orchestration.dispatchCommand" &&
        ["message.dispatch", "queued-run.edit", "thread.create"].includes(rpc.payload?.type) ?
          rpc.payload.initialMessage ?? rpc.payload : null;
      if (msg?.context?.version !== 1 || !Array.isArray(msg.context.records) || typeof msg.text !== "string") return bytes;
      let changed = false;
      for (const [i, item] of msg.context.records.entries()) {
        const saved = originals.get(item?.terminalId);
        // Pasting gives the context a new id. The terminal id and all other fields survive.
        if (!saved || typeof item.contextId !== "string" ||
            !msg.text.includes("t3-context://v1/voice-cues/" + item.contextId + ")") ||
            !isDeepStrictEqual(item, { ...saved.sheet, contextId: item.contextId })) continue;
        msg.context.records[i] = { ...saved.record, contextId: item.contextId };
        changed = true;
      }
      return changed ? Buffer.from(JSON.stringify(rpc)) : bytes;
    } catch { return bytes; }
  }
  return { receive, restore, history: bytes => format(bytes, true) };
}

module.exports = { phonePreview, previewRecord, MAX_BYTES };
