"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const recordingSources = require("../web/lib/recording-picker.js");

test("the results use the model picker's scrollbar and leave thumb styling to the host", () => {
  const script = require("node:fs").readFileSync(require.resolve("../web/lib/recording-picker.js"), "utf8");
  assert.ok(script.includes("rp-results scrollbar-gutter-stable [&::-webkit-scrollbar-track]:my-2"));
  assert.doesNotMatch(script, /scrollbar-(?:width|color)\s*:|::-webkit-scrollbar-thumb/);
});

test("system transcription enables playback and remembers both preferences while muted", () => {
  const { audio, toggle } = recordingSources.recordingAudio();
  const check = (system, systemText) => assert.deepEqual({ ...audio }, { mic: true, system, systemText });
  check(false, false);
  toggle("systemText");
  check(true, true);
  toggle("system");
  check(false, false);
  toggle("system");
  check(true, true);
  toggle("systemText");
  check(true, false);
  toggle("system");
  toggle("system");
  check(true, false);
});

test("a missing loopback input disables both playback options and leaves dictation usable", () => {
  const { audio, toggle } = recordingSources.recordingAudio(false);
  toggle("system");
  toggle("systemText");
  assert.deepEqual({ ...audio }, { mic: true, system: false, systemText: false });
  toggle("mic");
  assert.equal(audio.mic, false);
});

function fixture() {
  const sources = recordingSources();
  const labels = new Map([["main", "Main display"], ["display-2", "Left"], ["window-1-5", "Current thread"]]);
  for (let i = 2; i < 13; i++) labels.set("window-" + i + "-7", "Document");
  sources.refresh(labels, { "window-1-5": { app: "T3 Code (Nightly)" } });
  assert.equal(sources.current, "main");
  sources.setMode("apps");
  assert.equal(sources.current, "window-2-7");
  return { sources, labels };
}

test("a thumbnail trades places with the preview, including on reopen", () => {
  const { sources, labels } = fixture();
  const prior = [...sources.ids];
  sources.choose(prior[4], labels);
  [prior[0], prior[4]] = [prior[4], prior[0]];
  assert.deepEqual(sources.ids, prior);
  sources.refresh(new Map([...labels].reverse()), {});
  assert.deepEqual(sources.ids, prior);
  sources.setMode("monitors");
  sources.choose("display-2", labels);
  sources.setMode("apps");
  assert.deepEqual(sources.ids, prior);
  sources.setMode("monitors");
  assert.equal(sources.current, "display-2");
});

test("choosing from search displaces one recent entry without duplicates", () => {
  const { sources, labels } = fixture();
  const prior = [...sources.ids];
  sources.choose(prior[8], labels);
  assert.deepEqual(sources.ids.slice(0, 6), [prior[8], ...prior.slice(0, 5)]);
  assert.deepEqual(sources.ids.slice(6), prior.slice(5).filter(id => id !== prior[8]));
});

test("closing a selected window requires a new selection, even if a title matches", () => {
  const { sources, labels } = fixture();
  const closed = sources.current;
  labels.delete(closed);
  sources.refresh(labels, {});
  assert.equal(sources.current, closed);
  sources.choose("window-5-7", labels);
  assert.equal(sources.current, "window-5-7");
  assert.ok(!sources.ids.includes(closed));
});
