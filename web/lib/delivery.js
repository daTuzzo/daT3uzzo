// The server expands a referenced context record for both turn starts and mid-turn messages.
// Keep the composer's text intact until the client serializes a user send.
function voiceDelivery() {
  "use strict";
  const pending = new Map(), sent = new Map();
  const normalize = text => text.trim().replace(/\r\n?/g, "\n");
  function remember(owner, text, note, estimates) {
    if (!text.trim() || !note || text.length > 60000) return;
    const thread = owner.includes(":") ? owner.slice(owner.indexOf(":") + 1) : null;
    const row = { thread, text: normalize(text), note, estimates };
    pending.set(owner, row);
    if (pending.size > 8) pending.delete(pending.keys().next().value);
    setTimeout(() => {
      if (pending.get(owner) === row) pending.delete(owner);
    }, thread ? 600000 : 120000);
  }
  function prepare(frame) {
    if ((!pending.size && !sent.size) || typeof frame !== "string" ||
        (!frame.includes('"orchestration.dispatchCommand"') && !frame.includes('"orchestration.launchThread"')))
      return;
    const request = JSON.parse(frame);
    const command = request?.payload;
    if (request?._tag !== "Request" || !command?.threadId || !command.commandId ||
        command.guestMessageId || command.scheduledTaskId || command.senderThreadId ||
        (command.createdBy && command.createdBy !== "user")) return;
    const launch = request.tag === "orchestration.launchThread";
    if (!launch && (request.tag !== "orchestration.dispatchCommand" || command.type !== "message.dispatch")) return;
    const msg = launch ? command.initialMessage : command;
    if (!msg?.messageId || typeof msg.text !== "string" || /^\s*[!/]/.test(msg.text) ||
        msg.text.includes("t3-context://v1/voice-cues/") || msg.text.includes("[Voice cues") ||
        (msg.context && (msg.context.version !== 1 || !Array.isArray(msg.context.records) ||
          msg.context.records.length >= 200 || msg.context.guest))) return;
    const key = JSON.stringify([command.threadId, msg.messageId, command.commandId]);
    // The recorder adds a native file chip after the transcript commits. Match the spoken
    // text without that chip but keep the attachment and the complete message on the wire.
    let spoken = msg.text;
    for (const file of msg.context?.records || []) {
      if (file?.kind === "file" && /^Screen-(display|window)-mic(-system)?-[a-f0-9]{16}\.mp4$/.test(file.name))
        spoken = spoken.replace("[" + file.name + "](t3-context://v1/file/" + file.contextId + ")", "");
    }
    const text = normalize(spoken);
    let record = sent.get(key);
    if (!record) {
      const candidates = [...pending].filter(([, row]) => {
        if (!row.thread) return launch && text === row.text;
        if (row.thread !== command.threadId) return false;
        if (text === row.text) return true;
        // Pasted material can follow a dictated paragraph. Ignore partial words and rewrites.
        return row.text.length >= 32 && (text.startsWith(row.text + "\n") || text.endsWith("\n" + row.text));
      });
      if (candidates.length !== 1) return;
      const [owner, row] = candidates[0];
      const id = "vc_" + Array.from(crypto.getRandomValues(new Uint8Array(12)),
        b => b.toString(16).padStart(2, "0")).join("");
      const now = new Date();
      const sentLocal = [now.getHours(), now.getMinutes()].map(n => String(n).padStart(2, "0")).join(":");
      record = { version: 1, kind: "voice-cues", contextId: id, label: "Voice",
        payload: { sentLocal, measurements: row.note, estimates: row.estimates,
          scope: normalize(msg.text) === row.text ? "dictation" : "dictated portion only",
          meaning: "Local send time gives no evidence of when the speaker woke. St = semitones. Follow the words. Disregard uncertain audio. No mood, intent or permission follows from a cue." } };
      pending.delete(owner);
      sent.set(key, record);
      if (sent.size > 32) sent.delete(sent.keys().next().value);
      setTimeout(() => sent.delete(key), 600000);
    }
    msg.context = { ...msg.context, version: 1, records: [...(msg.context?.records || []), record] };
    msg.text += " [Voice](t3-context://v1/voice-cues/" + record.contextId + ")";
    return JSON.stringify(request);
  }
  const proto = window.WebSocket?.prototype;
  if (!proto?.send) return;
  const original = proto.send;
  proto.send = function(data) {
    let next;
    try {
      if (this.url && new URL(this.url).pathname === "/ws") next = prepare(data);
    } catch { /* delivery is optional, the original message must still go out */ }
    return original.call(this, next ?? data);
  };
  return remember;
}

if (typeof window === "undefined" && typeof module === "object") module.exports = voiceDelivery;
