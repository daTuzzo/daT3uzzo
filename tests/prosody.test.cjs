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
  assert.match(note, /150 wpm.*possible emphasis/);
  assert.equal(voice.describe(clip(125, noon, { gain: 0.1 })).note, note);
  assert.doesNotMatch(note, /recent|clock|gap|self-tagged/i);
  assert.equal(sample.detail.start, noon - 7000);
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
