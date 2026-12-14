"use strict";
const assert = require("node:assert/strict");
const { test } = require("node:test");
const voice = require("../web/lib/prosody.js")(require("../web/lib/yin.js"));
const utterance = require("./utterance.cjs");
const noon = new Date(2026, 4, 18, 12).getTime();
const day = 86400000;
const minute = 60000;

function clip(pitch = 125, end = noon, options = {}) {
  const stream = voice.recording();
  stream.push(utterance({ pitch, ...options }));
  return stream.finish(15, end);
}

test("pitch level, spread and quiet share survive without labels", () => {
  const sample = clip();
  const { note } = voice.describe(sample);
  assert.match(note, /median pitch 12\d Hz/);
  assert.match(note, /pitch span/);
  assert.match(note, /13% quiet/);
  assert.match(note, /150 wpm/);
  assert.doesNotMatch(note, /emphasis/);
  assert.equal(voice.describe(clip(125, noon, { gain: 0.1 })).note, note);
  assert.doesNotMatch(note, /recent|clock|gap|self-tagged/i);
  assert.equal(sample.detail.start, noon - 7000);
});

test("word timing survives contractions, pauses, repeated words and harmless cleanup", () => {
  const sample = clip();
  const t = (sample.accents[0].i + 1) * 0.02;
  const timings = ["it", "just", "doesn't", "work", "yet"].map((word, i) =>
    ({ word, start: t + (i - 2) * 0.3 - 0.15, end: t + (i - 2) * 0.3 + 0.15, conf: 0.97 }));
  const raw = "Well, it just doesn't work yet. That doesn't surprise me.";
  const cleaned = "It just doesn’t work yet. That doesn’t surprise me.";
  const note = changes => voice.describe(sample, [], { raw, cleaned, timings, ...changes }).note;
  assert.match(note({}), /possible emphasis on “doesn't” in “it just doesn't work yet” \(\+\d+ dB\)/);
  assert.doesNotMatch(note({}), /emphasis at|emphasis.*\ds \(/);
  const moved = timings.map(w => ({ ...w, start: w.start + 8, end: w.end + 8 }));
  assert.doesNotMatch(note({ timings: moved }), /emphasis/);
  assert.doesNotMatch(note({ cleaned: "That doesn't surprise me." }), /emphasis/);
  assert.doesNotMatch(note({ raw: raw + raw, cleaned: cleaned + cleaned }), /emphasis/);
  assert.doesNotMatch(note({ cleaned: "It just works." }), /emphasis/);
  assert.doesNotMatch(note({ aligned: [] }), /emphasis/);
  assert.doesNotMatch(note({ timings: timings.map(w => ({ ...w, conf: 0.2 })) }), /emphasis/);
  assert.doesNotMatch(note({ timings: timings.map(w => ({ ...w, start: w.start + 0.14 })) }), /emphasis/);
  for (const bad of [null, { ...timings[2], word: null }, { ...timings[2], conf: 2 }]) {
    const result = note({ timings: timings.with(2, bad) });
    assert.match(result, /150 wpm/);
    assert.doesNotMatch(result, /emphasis/);
  }
  assert.doesNotMatch(note({ aligned: {} }), /emphasis/);
});

test("report even small deltas, reserve unusual for large changes", () => {
  const row = clip(125, noon - minute);
  const prior = Array(6).fill(row);
  const { note } = voice.describe(clip(120), prior);
  assert.match(note, /-0\.\d st vs recent 6/);
  assert.equal(voice.describe(clip(120), prior).measurements.recent.count, 6);
  assert.doesNotMatch(note, /than usual|similar time/);
  assert.match(voice.describe(clip(95), prior).note, /lower pitch than usual/);
  assert.doesNotMatch(voice.describe(clip(), Array(6).fill(clip(95, noon + day))).note, /recent|gap/);
  const legacy = { point: row.point, label: null };
  assert.match(voice.describe(clip(95), Array(6).fill(legacy)).note, /lower pitch than usual/);
});

test("same local time wraps midnight and needs independent days", () => {
  const end = noon - 12 * 60 * minute + 10 * minute;
  const early = clip(110, end);
  const late = offset => clip(110, end - offset * day - 20 * minute);
  const few = [late(2), late(1), late(0)];
  assert.doesNotMatch(voice.describe(early, few).note, /similar time/);
  const repeated = Array(9).fill(late(0));
  assert.doesNotMatch(voice.describe(early, repeated).note, /similar time/);
  const rows = few.concat([late(3), late(4), late(5)], Array(12).fill(clip(160, noon - day)));
  const { note } = voice.describe(early, rows);
  assert.match(note, /similar time 6 days/);
  assert.doesNotMatch(note, /sleep|tired|awake|excited|angry|2026|00:10/i);
  assert.doesNotMatch(voice.describe(early, rows.map(r => ({ ...r, detail: { ...r.detail, offset: 999 } }))).note, /similar time/);
});

test("gap excludes the current recording and separates short and long intervals", () => {
  const rows = [];
  for (let d = 7; d > 0; d--) {
    rows.push(clip(140, noon - d * day - 45 * minute), clip(110, noon - d * day));
  }
  rows.push(clip(140, noon - 30 * minute - 7000));
  const note = voice.describe(clip(110), rows).note;
  assert.match(note, /30 min since prior usable clip/);
  assert.match(note, /similar gaps/);
  assert.doesNotMatch(voice.describe(clip(110), [clip(140, noon - 30 * minute)]).note, /30 min since/);
  assert.doesNotMatch(voice.describe(clip(110), [clip(140, noon - 40 * day)]).note, /since prior/);
});

test("degraded audio cannot contaminate personal comparisons", () => {
  for (const options of [{ muffled: true }, { shift: true }]) {
    const result = voice.describe(clip(125, noon, options), Array(8).fill(clip(170, noon - day)));
    assert.equal(result.usable, false);
    assert.equal(result.measurements.quality, "uncertain");
    assert.ok(result.measurements.flags.length);
    assert.equal(result.measurements.recent, undefined);
    assert.match(result.note, /recording quality uncertain/);
    assert.doesNotMatch(result.note, /recent|pitch|possible emphasis|similar/);
  }
  const stream = voice.recording();
  stream.push(new Float32Array(16000));
  assert.equal(stream.finish(1), null);
});

test("suspect pitch tracking cannot imply emphasis, direction or a personal change", () => {
  const sample = clip();
  sample.span = sample.point[1] = 22;
  sample.detail.driftPitch = 4;
  const prior = Array(12).fill(clip(99, noon - day));
  const { note, measurements, usable } = voice.describe(sample, prior);
  assert.equal(usable, false);
  assert.match(note, /pitch tracking uncertain/);
  assert.doesNotMatch(note, /median pitch|pitch span|emphasis|finish|quarter|intensity/);
  for (const key of ["medianHz", "pitchSpanSt", "pitchDriftSt", "finishSt"])
    assert.equal(measurements[key], null);
  assert.match(note, /wpm.*pause/);
});

test("delivery strength requires personal history and corroboration, even for large pitch changes", () => {
  const base = clip(110, noon - day);
  const prior = Array(12).fill(base);
  const raised = structuredClone(base);
  raised.point[0] += 7;
  raised.hz *= 2 ** (7/12);
  raised.detail.start += day;
  raised.detail.end += day;
  const cue = sample => voice.describe(sample, prior).note;
  assert.match(cue(raised), /possibly stronger delivery/);
  assert.match(cue(raised), /pitch rank 100%.*12 prior/);
  assert.doesNotMatch(voice.describe(raised, prior.slice(1)).note, /delivery|rank/);
  const softer = structuredClone(raised);
  softer.point[0] -= 14;
  softer.hz /= 2 ** (14/12);
  assert.match(cue(softer), /possibly softer delivery/);
  assert.doesNotMatch(cue(clip(130)), /delivery/);
  assert.doesNotMatch(cue(clip(220)), /delivery/);
  const mismatch = structuredClone(raised);
  mismatch.detail.periodicity -= 20;
  assert.doesNotMatch(cue(mismatch), /delivery/);
  const missing = structuredClone(raised);
  missing.detail.balance = null;
  assert.doesNotMatch(cue(missing), /delivery/);
  const wide = prior.map((row,i) => ({...row, point:[row.point[0] + i - 6, ...row.point.slice(1)]}));
  assert.doesNotMatch(voice.describe(raised, wide).note, /delivery/);
  const rejected = voice.describe({...raised, limited:true}, prior);
  assert.doesNotMatch(rejected.note, /rank|delivery/);
});
