"use strict";

// Keep the summary out of the model payload. A long recording contributes
// proportionally more time than a short one. Gaps between takes contribute none.
function voiceDisplay(p) {
  const parts = p.segments ?? [p];
  if (!Array.isArray(parts) || !parts.length || parts.length > 128) return;
  const lines = [];
  if (parts.length > 1) {
    let words = 0, ms = 0;
    const complete = parts.every(part => {
      const e = part?.estimates;
      if (e?.quality !== "estimated" || !(e.paceWpm > 0) ||
          !Number.isSafeInteger(e.wordCount) || e.wordCount <= 0 ||
          !Number.isSafeInteger(e.spokenMilliseconds) || e.spokenMilliseconds <= 0) return false;
      words += e.wordCount;
      ms += e.spokenMilliseconds;
      return true;
    });
    lines.push(parts.length + " takes" + (complete ? " · " + Math.round(words * 60000 / ms) + " wpm combined" : ""), "");
  }
  for (const [i, part] of parts.entries()) {
    const section = takeLines(part, p.scope);
    if (!section) return;
    if (i) lines.push("");
    if (parts.length > 1 || part.take > 1)
      lines.push("Take " + (Number.isSafeInteger(part.take) ? part.take : i + 1));
    lines.push(...section);
  }
  return lines;
}

function takeLines(p, scope) {
  const e = p?.estimates;
  if (typeof p?.measurements !== "string" || !p.measurements.startsWith("[Voice cues · ") ||
      !["estimated", "uncertain"].includes(e?.quality)) return;
  const uncertain = e.quality === "uncertain";
  const lines = [];
  const source = p.source;
  if (["Desktop", "Browser", "Mobile", "iPhone", "iPad", "iOS device",
       "Android phone", "Android tablet", "Android device"].includes(source?.device)) {
    const mic = /^Mic [A-F0-9]{6}$/.test(source.microphone) ? source.microphone : "mic unknown";
    lines.push(source.device + " · " + mic);
  }
  lines.push(uncertain ? "Uncertain recording" : "Voice estimates");
  for (const flag of new Set(Array.isArray(e.flags) ? e.flags : [])) {
    if (["low bandwidth", "abrupt change", "sustained drift", "below recent bandwidth", "too short"].includes(flag))
      lines.push(flag[0].toUpperCase() + flag.slice(1));
  }
  if (uncertain) lines.push("Values may be unreliable.");
  if (scope === "dictated portion only") {
    const range = p.range;
    if (Number.isSafeInteger(range?.lineStart) && Number.isSafeInteger(range.lineEnd))
      lines.push(range.lineStart === range.lineEnd ? "In line " + range.lineStart :
        "In lines " + range.lineStart + "–" + range.lineEnd);
    else lines.push("Dictated portion only");
    if (Number.isSafeInteger(range?.start) && range.start >= 0 &&
        Number.isSafeInteger(range.end) && range.end > range.start && range.end <= 60000)
      lines.push("Characters " + (range.start + 1) + "–" + range.end);
  }
  function line(label, value) {
    lines.push(label.padEnd(Math.min(16, 31 - value.length)) + value);
  }
  const plain = value => typeof value === "string" &&
    /^(?:[\p{L}\p{N}_ '’.-]{1,40}|unclear: [\p{L}\p{N}_ '’.-]{1,32} or [\p{L}\p{N}_ '’.-]{1,32})$/u.test(value);
  const cap = value => value[0].toUpperCase() + value.slice(1);
  const who = (Array.isArray(p.speakers?.who) ? p.speakers.who : []).slice(0, 8)
    .filter(w => plain(w?.speaker) && Number.isInteger(w.percent));
  if (who.length) {
    lines.push("", who.length === 1 ? "Speaker" : who.length + " speakers");
    for (const w of who) {
      if (w.speaker.startsWith("unclear")) lines.push(cap(w.speaker) + (who.length > 1 ? " " + w.percent + "%" : ""));
      else line(cap(w.speaker), who.length > 1 ? w.percent + "%" : w.usual ? "usual voice" : "other voice");
    }
    if (plain(p.speakers.maybe)) lines.push("Possibly also " + p.speakers.maybe);
    const turns = (Array.isArray(p.speakers.turns) ? p.speakers.turns : []).slice(0, 40)
      .filter(t => plain(t?.speaker) && typeof t.starts === "string");
    if (turns.length > 1) {
      lines.push("", "Who said what");
      for (const t of turns) lines.push(cap(t.speaker) + (t.rough ? " ~ " : ": ") +
        "“" + t.starts.replace(/[\r\n]+/g, " ").slice(0, 160) + "…”");
    }
  }
  function field(label, value, unit = "", signed = false) {
    if (Number.isFinite(value) && Math.abs(value) < 100000 && (signed || value >= 0))
      line(label, (signed && value > 0 ? "+" : "") + value + unit);
  }
  lines.push("");
  if (/^(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(e.recordedLocal)) line("Recorded", "~" + e.recordedLocal);
  field("Spoken words", e.wordCount);
  field("Pace", e.paceWpm, " wpm");
  if (e.paceWpm == null && Number.isSafeInteger(e.wordCount)) line("Pace", "unavailable");
  field("Spoken span", e.durationSeconds, " s");
  field("Median pitch", e.medianHz, " Hz");
  field("Pitch span", e.pitchSpanSt, " st");
  field("Pitch drift", e.pitchDriftSt, " st", true);
  field("Finish", e.finishSt, " st", true);
  field("Pauses", e.pauses);
  field("Quiet", e.quietPercent, "%");
  if (!uncertain) {
    const rank = p.measurements.match(/pitch rank (100|\d{1,2})%, pace rank (100|\d{1,2})% vs (\d{2}) prior/);
    if (rank && Number(rank[3]) === e.recent?.count) {
      line("Pitch rank", rank[1] + "%");
      line("Pace rank", rank[2] + "%");
    }
    if (p.measurements.includes("pitch tracking uncertain")) lines.push("Pitch tracking uncertain");
    const strength = p.measurements.match(/possibly (stronger|softer) delivery/);
    if (strength && rank) lines.push("Possibly " + strength[1] + " delivery");
    for (const cue of p.measurements.slice(1, -1).split(" · ")) {
      if (/^(?:(?:faster|slower|higher pitch|lower pitch|more pitch variation|less pitch variation) than usual|(?:rising|falling) finish|rhythm (?:quickens|slows) near \d{1,4}\.\ds)$/.test(cue))
        lines.push(cue[0].toUpperCase() + cue.slice(1));
    }
    // The analyzer includes timestamps only in the note. Extract those, never arbitrary prose.
    const pause = p.measurements.match(/(?:pause|longest) (\d{1,4}\.\ds at \d{1,4}\.\ds)/);
    if (pause) line("Longest", pause[1]);
    const gap = p.measurements.match(/(under 1 min|\d{1,2} min|~\d{1,2}(?:\.\d)? h|over a day) since prior usable clip/);
    if (gap) line("Since last clip", gap[1]);
    const peaks = p.measurements.matchAll(/possible emphasis on “([a-z'’]{2,28})”(?: in “([a-z'’ ]{3,64})”| at (\d{1,4}\.\ds)) \((\+\d{1,3} dB)\)/g);
    let count = 0;
    for (const [, word, phrase, time, gain] of peaks) {
      if (++count > 3) break;
      if (count === 1) lines.push("", "Possible emphasis");
      const label = "“" + word + "”";
      if (label.length + gain.length < 31) line(label, gain);
      else lines.push(label, gain);
      if (time) lines.push(time);
      if (phrase) {
        let part = "";
        for (const token of phrase.split(" ")) {
          if (part.length + token.length >= 31) { lines.push(part); part = ""; }
          part += (part ? " " : "") + token;
        }
        lines.push(part);
      }
    }
  }
  const recent = e.recent;
  if (!uncertain && Number.isInteger(recent?.count) && recent.count > 0 && recent.count <= 32) {
    lines.push("", "Recent median · " + recent.count + " clips");
    field("Pace", recent.paceWpm, " wpm");
    field("Median pitch", recent.medianHz, " Hz");
    field("Pitch span", recent.pitchSpanSt, " st");
    field("Quiet", recent.quietPercent, "%");
    field("Level range", recent.levelRangeDb, " dB");
    field("Brightness", recent.brightnessDb, " dB", true);
  }
  if (!uncertain) {
    const comparisons = p.measurements.matchAll(/(-?\d{1,2}(?:\.\d)?) st vs similar (time|gaps) (\d{1,2}) days/g);
    let first = true;
    for (const [, delta, group, days] of comparisons) {
      if (first) lines.push("", "Pitch vs earlier days");
      first = false;
      line("Similar " + group, (Number(delta) > 0 ? "+" : "") + delta + " st (" + days + "d)");
    }
  }
  const start = lines.length;
  field("Level range", e.levelRangeDb, " dB");
  field("Brightness", e.brightnessDb, " dB", true);
  field("Rhythm", e.rhythmPeaksPerActiveSecond, " peaks/s");
  field("Periodicity", e.periodicityPercent, "%");
  field("Jitter", e.jitterPercent, "%");
  field("Shimmer", e.shimmerPercent, "%");
  field("Harmonic bal.", e.harmonicBalanceDb, " dB", true);
  if (lines.length > start) lines.splice(start, 0, "", "Acoustic detail");
  if (lines.at(-1) === "") {
    if (!who.length) return;
    lines.pop();
  }
  if (lines.some(line => line.endsWith(" st"))) lines.push("", "st = semitones");
  return lines;
}

if (typeof window === "undefined" && typeof module === "object") module.exports = voiceDisplay;
