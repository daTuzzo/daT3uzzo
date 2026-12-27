const { test } = require("node:test");
const assert = require("node:assert/strict");
const { period, validRange, preferences, usageState } = require("../web/usage-periods.js");

test("rolling periods include today in the local calendar across both clock changes", () => {
  const end = new Date("2026-03-29T22:30:00Z");
  const zone = "Europe/Sofia";
  const six = period(180, null, end, zone);
  assert.deepEqual(six, { days: 180, window: { sinceDay: "2025-10-02", untilDay: "2026-03-30",
    timeZone: zone, resolution: "day" } });
  assert.equal(period(365, null, end, zone).window.sinceDay, "2025-03-31");
  assert.equal(period(365, null, end, "America/New_York").window.sinceDay, "2025-03-30");
});

test("one calendar day stays daily, with no hourly bounds or extra fields", () => {
  const day = "2024-02-29";
  const chosen = period("custom", { sinceDay: day, untilDay: day, sinceTime: "ignore" });
  assert.notEqual(chosen.days, 1);
  assert.equal(chosen.window.resolution, "day");
  assert.equal(chosen.window.sinceDay, day);
  assert.equal(chosen.window.untilDay, day);
  assert.equal(chosen.window.sinceTime, undefined);
  for (const pair of [["2025-02-29", "2025-03-01"], ["2026-01-03", "2026-01-02"],
                      ["2025-08-03", "2099-01-01"], ["", day], ["nonsense", day]]) {
    assert.equal(validRange({ sinceDay: pair[0], untilDay: pair[1] }, "2026-12-01"), false);
  }
});

test("restore the former preference once and respect a later native selection", () => {
  const range = { sinceDay: "2024-01-01", untilDay: "2024-03-01" };
  const old = { windowDays: 180, customRangeActive: true, customRange: range };
  assert.deepEqual(preferences(null, old), { choice: "custom", range });
  assert.deepEqual(preferences(null, { windowDays: 365 }), { choice: 365, range: null });
  assert.deepEqual(preferences({ choice: null, range }, old), { choice: null, range });
  assert.deepEqual(preferences({ choice: "custom", range: {} }, old), { choice: null, range: null });
});

test("recognize only Usage with a real dispatch queue, using current state and no hook offsets", () => {
  const queue = value => ({ dispatch() {}, lastRenderedState: value });
  const selected = queue(period(365));
  const prefs = queue({ metric: "tokens", windowDays: 30 });
  const hook = { queue: selected, memoizedState: period(180) };
  const owner = { memoizedState: hook };
  const header = { __reactFiber$test: { return: owner } };
  assert.equal(usageState(header), null);
  hook.next = { next: { queue: prefs } };
  assert.equal(usageState(header).selection, selected.lastRenderedState);
  selected.dispatch = null;
  assert.equal(usageState(header), null);
});
