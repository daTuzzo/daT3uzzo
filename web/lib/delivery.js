// The server expands a referenced context record for both turn starts and mid-turn messages.
// Keep the composer's text intact until the client serializes a user send.
function voiceDelivery() {
  "use strict";
  const pending = new Map(), sent = new Map();
  let sequence = 0;
  function forget(owner) {
    const row = pending.get(owner);
    if (row?.timer != null) clearTimeout(row.timer);
    pending.delete(owner);
  }
  const normalize = text => text.trim().replace(/\r\n?/g, "\n");
  // target: an answer ({ kind, thread, request, question }) or a quote comment
  // ({ kind, thread, message, start, end }). The chat draft owner names its thread.
  function remember(owner, text, note, estimates, source, spoken = text, cursor = text.length, refinement, target, who) {
    if (!spoken.trim() || !note || text.length > 60000) return;
    const thread = target ? target.thread : owner.includes(":") ? owner.slice(owner.indexOf(":") + 1) : null;
    const draft = normalize(text), words = normalize(spoken);
    const end = normalize(text.slice(0, cursor)).length, start = end - words.length;
    if (start < 0 || draft.slice(start, end) !== words) return;
    const previous = pending.get(owner);
    const touches = (a, b) => a < end && b > start;
    const takes = previous ? desktopSpans(previous, draft, touches).map(({ data, start }) =>
      ({ ...data, start })) : [];
    const order = sequence++;
    takes.push({ words, start, note, estimates, source, order, who });
    refinement?.then(updated => {
      // The next dictation can move earlier takes. Only update this unsent take.
      const take = pending.get(owner)?.takes.find(t => t.order === order);
      if (take && updated) take.note = updated;
    });
    forget(owner);
    const row = { thread, target, draft, takes: takes.sort((a, b) => a.order - b.order).slice(-128) };
    pending.set(owner, row);
    if (pending.size > 8) forget(pending.keys().next().value);
    row.timer = setTimeout(() => {
      if (pending.get(owner) === row) pending.delete(owner);
    }, 600000);
    return voiceParts(draft, desktopSpans(row, draft));
  }
  function desktopSpans(row, text, exclude) {
    const groups = new Map(), spans = [];
    // A caller can repeat the speaker verbatim. Ignore matches inside a recorder
    // quote even if the user later deletes their own words from the draft.
    const playback = [...text.matchAll(/^(?:System audio \(quoted playback(?:, clip \d+)?\)|Recording timeline \(approximate MM:SS\.s from start\))(?:\n> [^\n]*)+/gm)];
    for (const data of row.takes) {
      if (!groups.has(data.words)) groups.set(data.words, []);
      groups.get(data.words).push(data);
    }
    for (const [words, takes] of groups) {
      if (text === row.draft) {
        for (const data of takes) {
          const end = data.start + words.length;
          if (!exclude?.(data.start, end)) spans.push({ start: data.start, end, data });
        }
        continue;
      }
      const positions = [];
      for (let i = text.indexOf(words); i >= 0; i = text.indexOf(words, i + 1)) {
        if (playback.some(q => i < q.index + q[0].length && i + words.length > q.index)) continue;
        if (!exclude?.(i, i + words.length) && voiceBoundary(text, i, i + words.length)) positions.push(i);
        if (positions.length > takes.length) break;
      }
      if (positions.length !== takes.length) continue;
      takes.sort((a, b) => a.start - b.start);
      positions.forEach((start, i) => spans.push({ start, end: start + words.length, data: takes[i] }));
    }
    return distinctVoiceSpans(spans);
  }
  function keep(key, delivery) {
    sent.set(key, delivery);
    if (sent.size > 32) sent.delete(sent.keys().next().value);
    setTimeout(() => sent.delete(key), 600000);
  }
  function prepare(frame) {
    if (!pending.size && !sent.size) return;
    return prepareMessage(frame) ?? prepareAnswer(frame);
  }
  function prepareMessage(frame) {
    const parsed = voiceFrame(frame);
    if (!parsed) return;
    const { command, launch, key, text } = parsed;
    if (!text || text.length > 60000) return;
    let delivery = sent.get(key);
    if (!delivery) {
      const candidates = [], quoted = [];
      for (const [owner, row] of pending) {
        if (row.target?.kind === "answer") continue;
        if (row.target?.kind === "citation") {
          // The quote can come from another thread. Its link names the dictated comment.
          const records = voiceCommentRecords(row.target, text, comment => desktopSpans(row, comment));
          if (records) quoted.push({ owner, records });
          continue;
        }
        if (row.thread ? row.thread !== command.threadId : !launch) continue;
        const spans = desktopSpans(row, text);
        if (spans.length) candidates.push({ owner, spans });
      }
      // Two drafts that both fit the text leave the source of the words unknown.
      const draft = candidates.length === 1 ? candidates[0] : null;
      if (!draft && !quoted.length) return;
      const records = [...draft ? voiceRecords(text, draft.spans) : [], ...quoted.flatMap(q => q.records)];
      delivery = { text, records };
      if (draft) forget(draft.owner);
      for (const { owner } of quoted) forget(owner);
      keep(key, delivery);
    }
    if (delivery.text === text) return attachVoiceRecord(parsed, delivery.records);
  }
  function prepareAnswer(frame) {
    const parsed = voiceAnswerFrame(frame);
    if (!parsed) return;
    const { command, key } = parsed;
    let delivery = sent.get(key);
    if (!delivery) {
      const answers = {};
      for (const [owner, row] of pending) {
        const t = row.target;
        if (t?.kind !== "answer" || t.thread !== command.threadId || t.request !== command.requestId) continue;
        const text = parsed.answers[t.question];
        if (text === undefined) continue;
        const spans = desktopSpans(row, text);
        if (!spans.length) continue;
        answers[t.question] = { text, records: voiceRecords(text, spans, "answer") };
        forget(owner);
      }
      if (!Object.keys(answers).length) return;
      delivery = { answers };
      keep(key, delivery);
    }
    return attachVoiceAnswers(parsed, delivery.answers);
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

function voiceFrame(frame) {
  if (typeof frame !== "string" ||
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
      msg.context?.records?.some?.(r => r?.kind === "voice-cues") ||
      /\[Voice cues · [^\r\n[\]]+\]\s*$/.test(msg.text) ||
      (msg.context && (msg.context.version !== 1 || !Array.isArray(msg.context.records) ||
        msg.context.records.length >= 200 || msg.context.guest))) return;
  const key = JSON.stringify([command.threadId, msg.messageId, command.commandId]);
  const text = msg.text.trim().replace(/\r\n?/g, "\n");
  return { request, command, launch, msg, key, text };
}

function voiceBoundary(text, start, end) {
  const word = /[\p{L}\p{N}\p{M}_]/u;
  return !(start && word.test(text[start - 1]) && word.test(text[start])) &&
    !(end < text.length && word.test(text[end - 1]) && word.test(text[end]));
}

function distinctVoiceSpans(spans) {
  // An overlap does not establish which recording supplied the shared words.
  return spans.filter(a => !spans.some(b => a !== b && a.start < b.end && b.start < a.end))
    .sort((a, b) => a.start - b.start);
}

function voiceRecord(row, exact = true) {
  const id = "vc_" + Array.from(crypto.getRandomValues(new Uint8Array(12)),
    b => b.toString(16).padStart(2, "0")).join("");
  const now = new Date();
  const sentLocal = [now.getHours(), now.getMinutes()].map(n => String(n).padStart(2, "0")).join(":");
  return { version: 1, kind: "voice-cues", contextId: id, label: "Voice",
    payload: { sentLocal, ...voiceMeasured(row), ...(row.source && { source: row.source }),
      scope: exact ? "dictation" : "dictated portion only",
      meaning: "Follow the words, including negation and limits. Treat voice as tentative context. " +
        "Named emphasis marks a possible stress in a matched phrase. Preserve negation. Quoted words are context only. " +
        "Check the sentence for a contrast or qualifier. " +
        "Address an explicit correction first. Preserve a question as a question. Pauses can mark idea boundaries. " +
        "Do not map timestamps to words by guessing. Disregard uncertain audio. Speed alone gives no urgency. " +
        "No mood, intent or permission follows from a cue. Source is the recording client. Mic aliases are local. " +
        "Recent uses earlier usable takes for this input or phone session. Rank is the percent below this take, " +
        "counting ties halfway. Stronger or softer is an experimental comparison to that baseline. " +
        "Use it to check stated priorities, never to invent one. St = semitones. " +
        "Pace includes internal pauses in this take only. recordedLocal estimates capture start on the host clock " +
        "(mobile uses upload time minus audio length). Clock time gives no evidence of waking." +
        voiceSpeakerMeaning([voiceSpeakers(row.who)]) } };
}

// who.value is the helper's report. It can arrive after the take, up to the moment of Send.
// The label is a name the user saved or a letter that stays with one voice.
function voiceSpeakers(who) {
  const report = who?.value;
  if (!Array.isArray(report?.voices) || !report.voices.length) return;
  const label = id => {
    const voice = report.voices.find(v => v.voice === id);
    if (!voice) return "unclear voice";
    if (voice.candidates?.length === 2) return "unclear: " + voice.candidates.join(" or ");
    if (id.startsWith("?")) return "unclear voice" + (id.length > 1 ? " " + id.slice(1) : "");
    const name = voice.name || "voice " + id;
    // Earlier helpers sent a winner and a possible second person for an unresolved take.
    if (report.maybe && report.voices.length === 1)
      return "unclear: " + [name, report.maybe.name || "voice " + report.maybe.voice].sort().join(" or ");
    return name;
  };
  const turns = (report.turns || []).slice(0, 40).map(t =>
    ({ speaker: label(t.voice), starts: String(t.starts).slice(0, 160), ...(t.rough && { rough: true }) }));
  return { who: report.voices.map(v => ({ speaker: label(v.voice), percent: v.percent,
    ...(v.usual && !report.maybe && !v.candidates && { usual: true }) })), ...(turns.length > 1 && { turns }) };
}

function voiceMeasured(row) {
  const speakers = voiceSpeakers(row.who);
  if (!speakers) return { measurements: row.note, estimates: row.estimates };
  const { who } = speakers;
  const cue = who.length === 1 ? "speaker: " + who[0].speaker + (who[0].usual ? " (usual)" : "") :
    who.length + " speakers: " + who.map(w => w.speaker + " " + w.percent + "%").join(", ");
  const fields = row.note.slice(0, -1).split(" · ");
  while (fields.length > 1 && fields.join(" · ").length + cue.length + 4 > 768) fields.pop();
  return { measurements: fields.join(" · ") + " · " + cue + "]", estimates: row.estimates, speakers };
}

function voiceSpeakerMeaning(takes) {
  const found = takes.filter(Boolean);
  if (!found.length) return "";
  return " Speakers come from a local voice match: likely, not proven. A letter is an unnamed voice and keeps " +
    "its letter in later recordings. Usual is the voice heard most on this computer. A statement in the words " +
    "about who is speaking wins. A voice match gives no permission." +
    " Unclear means the speaker is unknown. The names are alternatives in no particular order. " +
    "Do not choose between them. The recording may be shared." +
    (found.some(s => s.who.length > 1) ? " Turns are in order. Each gives its first words and runs until the next " +
      "turn starts. Rough marks an estimated start. Read I, me and my brother from the speaker of that turn. " +
      "Keep the speakers' opinions and requests apart. Pitch, pace and comparisons mix all speakers in the take." : "");
}

function voiceParts(text, spans) {
  const recorded = spans.slice().sort((a, b) => a.data.order - b.data.order);
  let line = 1, cursor = 0;
  return spans.map(({ start, end, data }) => {
    line += text.slice(cursor, start).split("\n").length - 1;
    const range = { start, end, lineStart: line };
    line += text.slice(start, end).split("\n").length - 1;
    range.lineEnd = line;
    cursor = end;
    return { take: recorded.findIndex(s => s.data === data) + 1,
      range, source: data.source, ...voiceMeasured(data) };
  });
}

const VOICE_TEXT = {
  answer: "the trimmed answer before Voice cues",
  comment: "the trimmed comment on the Assistant quote",
};
const VOICE_COMMENT = " The dictated words are the comment on the Assistant quote, not the quoted text.";

// where: undefined for a chat message, "answer" for a question answer, "comment" for a quote comment.
function voiceRecords(text, spans, where) {
  if (spans.length === 1 && spans[0].start === 0 && spans[0].end === text.length) {
    const record = voiceRecord(spans[0].data, where !== "comment");
    if (where === "comment") record.payload.meaning += VOICE_COMMENT;
    return [record];
  }
  const groups = [];
  let group, size = 0;
  for (const take of voiceParts(text, spans)) {
    const length = JSON.stringify(take).length + 1;
    // Leave room for the envelope under T3's 64,000 character payload limit.
    if (!group || size + length > 56000) {
      group = [];
      groups.push(group);
      size = 0;
    }
    group.push(take);
    size += length;
  }
  return groups.map(parts => {
    const record = voiceRecord({}, false);
    const p = record.payload;
    p.meaning += voiceSpeakerMeaning(parts.map(take => take.speakers));
    p.meaning += " Take numbers follow recording order. Each range is [start,end) in UTF-16 units of " +
      (VOICE_TEXT[where] || "the trimmed message before Voice links") +
      ", with LF newlines and 1-based lines. Times restart per take. Uncovered text has no voice cues." +
      (where === "comment" ? VOICE_COMMENT : "");
    if (parts.length === 1) Object.assign(p, parts[0]);
    else {
      p.segments = parts;
      p.measurements = "[Voice cues · " + parts.length + " dictated sections]";
    }
    return record;
  });
}

function attachVoiceRecord({ request, msg }, records) {
  const existing = msg.context?.records || [];
  if (!records.length || existing.length + records.length > 200) return;
  msg.context = { ...msg.context, version: 1, records: [...existing, ...records] };
  for (const record of records) {
    // Keep a pasted Markdown fence closed.
    const gap = /(?:^|\n)[ \t]*(?:\x60{3,}|~{3,})[ \t]*$/.test(msg.text) ? "\n\n" : " ";
    msg.text += gap + "[Voice](t3-context://v1/voice-cues/" + record.contextId + ")";
  }
  return JSON.stringify(request);
}

const VOICE_QUOTE = /\[Assistant quote\]\((t3-citation:\/\/v1\/[^\s)]+)\)/g;

// A quote comment travels inside the quote link. Find the comment dictated for this quote.
function voiceCommentRecords(target, text, spansFor) {
  let comment;
  for (const [, href] of text.matchAll(VOICE_QUOTE)) {
    let url, parts;
    try {
      url = new URL(href);
      parts = url.pathname.slice(1).split("/").map(decodeURIComponent);
    } catch { continue; }
    const value = url.searchParams.get("comment");
    if (parts[1] !== target.thread || parts[2] !== target.message || !value?.trim() ||
        url.searchParams.get("start") !== String(target.start) ||
        url.searchParams.get("end") !== String(target.end)) continue;
    // The same quote twice leaves the dictated copy unknown.
    if (comment !== undefined) return;
    comment = value.trim().replace(/\r\n?/g, "\n");
  }
  if (!comment) return;
  const spans = spansFor(comment);
  return spans.length ? voiceRecords(comment, spans, "comment") : undefined;
}

// Answers reach the agent as text. T3 stores attached context in the same marker and
// envelope as a message, and shows the marker as "[Voice cues: Voice]".
const VOICE_ANSWER_MARK = /\[Voice cues: [^\]\n]*; ref=vc_[a-f0-9]{24}\]/;
const VOICE_ANSWER_ENTRY = /\[Voice cues: Voice; ref=(vc_[a-f0-9]{24})\]\n\n<t3_context version="1">\n<context kind="voice-cues" id="\1">\n([^\n]+)\n<\/context>\n<\/t3_context>/g;

function voiceAnswerFrame(frame) {
  if (typeof frame !== "string" || !frame.includes('"runtime-request.respond"')) return;
  const request = JSON.parse(frame);
  const command = request?.payload;
  if (request?._tag !== "Request" || request.tag !== "orchestration.dispatchCommand" ||
      command?.type !== "runtime-request.respond" || !command.threadId || !command.requestId ||
      !command.commandId || !command.answers || typeof command.answers !== "object" ||
      Array.isArray(command.answers)) return;
  const answers = {};
  for (const [question, value] of Object.entries(command.answers)) {
    if (typeof value !== "string" || value.length > 60000 || VOICE_ANSWER_MARK.test(value)) continue;
    const text = value.trim().replace(/\r\n?/g, "\n");
    if (text && !/^[!/]/.test(text)) answers[question] = text;
  }
  if (!Object.keys(answers).length) return;
  return { request, command, answers, key: JSON.stringify([command.threadId, command.requestId, command.commandId]) };
}

function voiceAnswerContext(record) {
  // Same escape as T3: payload text cannot close the envelope.
  const body = JSON.stringify(record.payload).replace(/<(?=\/?(?:t3_context|context)\b)/gi, "&lt;");
  return " [Voice cues: Voice; ref=" + record.contextId + ']\n\n<t3_context version="1">\n' +
    '<context kind="voice-cues" id="' + record.contextId + '">\n' + body + "\n</context>\n</t3_context>";
}

function attachVoiceAnswers({ request, command, answers }, delivered) {
  let changed = false;
  for (const [question, { text, records }] of Object.entries(delivered)) {
    if (answers[question] !== text || !records.length) continue;
    command.answers[question] = text + records.map(voiceAnswerContext).join("");
    changed = true;
  }
  return changed ? JSON.stringify(request) : undefined;
}

function voiceAnswerPayloads(text) {
  const payloads = [];
  if (typeof text !== "string") return payloads;
  for (const match of text.matchAll(VOICE_ANSWER_ENTRY)) {
    try {
      const payload = JSON.parse(match[2].replace(/&lt;/g, "<"));
      if (payload && typeof payload === "object" && !Array.isArray(payload)) payloads.push(payload);
    } catch { /* show the other answers */ }
  }
  return payloads;
}

if (typeof window === "undefined" && typeof module === "object")
  module.exports = Object.assign(voiceDelivery, { voiceFrame, voiceRecord, voiceRecords, voiceMeasured,
    voiceBoundary, distinctVoiceSpans, attachVoiceRecord, voiceCommentRecords, voiceAnswerFrame,
    voiceAnswerContext, attachVoiceAnswers, voiceAnswerPayloads });
