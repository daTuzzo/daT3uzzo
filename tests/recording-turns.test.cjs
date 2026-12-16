"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const recordingTurns = require("../web/lib/recording-turns.js");

const rate = 16000, empty = new Float32Array();
function audio(...intervals) {
  const pcm = new Float32Array(intervals.reduce((n, [ms]) => n + ms * 16, 0));
  let at = 0;
  for (const [ms, level = 0] of intervals) {
    for (let i = 0; i < ms * 16; i++) pcm[at++] = level * Math.sin(2 * Math.PI * 200 * i / rate);
  }
  return pcm;
}
const times = turns => turns.map(({ start, end }) => [start, end]);
const speech = turns => turns.map(({ speechStart, speechEnd }) => [speechStart, speechEnd]);

test("short replies survive, brief hesitation stays together and a 600 ms pause separates turns", () => {
  const split = recordingTurns();
  const a = split(audio([800], [140, .05], [600]), false);
  assert.deepEqual(times(a), [[.68, 1.06]]);
  assert.deepEqual(speech(a), [[.8, .94]]);
  const b = split(audio([180, .1], [560], [100, .02]), false);
  assert.deepEqual(b, []);
  assert.deepEqual(times(split(empty, true)), [[1.42, 2.38]]);
  assert.deepEqual(split(empty, true), []);
});

test("independent clocks order alternating and overlapping speech from the start of capture", () => {
  const mic = recordingTurns(), playback = recordingTurns();
  const local = mic(audio([500, .12], [1200], [300, .1]), true);
  const remote = playback(audio([700], [1200, .03]), true);
  assert.deepEqual(times([...local, ...remote].sort((a, b) => a.start - b.start)),
    [[0, .62], [.58, 1.9], [1.58, 2]]);
  assert.deepEqual(speech([...local, ...remote].sort((a, b) => a.speechStart - b.speechStart)),
    [[0, .5], [.7, 1.9], [1.7, 2]]);
});

test("worklet boundaries and a final partial frame preserve exact samples and absolute time", () => {
  const source = audio([320], [427, .1], [932], [507, .05], [3]);
  const expected = recordingTurns()(source, true);
  const split = recordingTurns(), turns = [];
  for (let i = 0; i < source.length; i += 127) {
    const packet = source.slice(i, i + 127);
    turns.push(...split(packet, false));
    packet.fill(0); // Capture may reuse a worklet buffer immediately.
  }
  turns.push(...split(empty, true));
  assert.deepEqual(turns, expected);
  assert.equal(turns.length, 2);
  assert.equal(turns[1].end, source.length / rate);
  for (const { start, end, pcm } of turns)
    assert.deepEqual(pcm, source.slice(Math.round(start * rate), Math.round(end * rate)));
});

test("silence, a faint noise floor and isolated clicks make no requests or clock drift", () => {
  const split = recordingTurns();
  assert.deepEqual(split(new Float32Array(270 * rate), false), []);
  assert.deepEqual(split(audio([2000, .001], [20, .8], [980]), false), []);
  assert.deepEqual(times(split(audio([100, .01]), true)), [[272.88, 273.1]]);
});

test("sustained audio has bounded, contiguous chunks without a tiny trailing request", () => {
  const source = audio([50010, .2]);
  const turns = recordingTurns()(source, true);
  assert.equal(turns.length, 3);
  assert.deepEqual(speech(turns), times(turns));
  let cursor = 0;
  for (const { start, end, pcm } of turns) {
    assert.equal(start, cursor / rate);
    assert.ok(end - start <= 25 && end - start >= 1);
    assert.deepEqual(pcm, source.slice(cursor, cursor + pcm.length));
    cursor += pcm.length;
    assert.equal(end, cursor / rate);
  }
  assert.equal(cursor, source.length);
});

test("long speech uses a shorter natural break before forcing a cut", () => {
  const turns = recordingTurns()(audio([21000, .1], [360], [4200, .1]), true);
  assert.deepEqual(times(turns), [[0, 21.12], [21.24, 25.56]]);
});

test("a forced cut inside a breath and a partial final frame keep activity within the PCM", () => {
  const turns = recordingTurns()(audio([23900, .1], [200], [907, .1]), true);
  assert.deepEqual(times(turns), [[0, 24], [24, 25.007]]);
  assert.deepEqual(speech(turns), [[0, 23.9], [24.1, 25.007]]);
});
