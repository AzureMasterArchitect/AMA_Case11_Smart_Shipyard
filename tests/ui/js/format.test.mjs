// Unit tests of the SPA's display formatting (node:test; run by tests/ui/test_spa_js.py).
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  DASH,
  STAGES,
  STAGE_ORDER,
  addDays,
  dayCount,
  dayToIso,
  duration,
  exposure,
  isoToDay,
  percent,
  shortHash,
  signedDays,
  stageIndex,
  truncate,
  usd,
} from "../../../src/ui/static/js/format.js";

test("money is USD with thousands separators", () => {
  assert.equal(usd(336000), "USD 336,000");
  assert.equal(usd(1250000), "USD 1,250,000");
  assert.equal(usd(0), "USD 0");
  assert.equal(usd(null), DASH);
  assert.equal(usd(Number.NaN), DASH);
});

test("exposure is a range in millions", () => {
  assert.equal(exposure(7_700_000, 15_400_000), "USD 7.7M–15.4M");
  assert.equal(exposure(3_500_000, 7_000_000), "USD 3.5M–7.0M");
  assert.equal(exposure(0, 0), "USD 0");
  assert.equal(exposure(undefined, 1), DASH);
});

test("day counts, signed deltas and percentages", () => {
  assert.equal(dayCount(1), "1 day");
  assert.equal(dayCount(11), "11 days");
  assert.equal(dayCount(0), "0 days");
  assert.equal(signedDays(7), "+7 d");
  assert.equal(signedDays(-3), "\u22123 d");
  assert.equal(signedDays(0), "0 d");
  assert.equal(percent(0.8333), "83.3%");
  assert.equal(percent(1), "100.0%");
});

test("plan days map to UTC dates (hull H-2601 starts on 2026-11-02, delivery on day 62)", () => {
  assert.equal(dayToIso("2026-11-02", 0), "2026-11-02");
  assert.equal(dayToIso("2026-11-02", 62), "2027-01-03");
  assert.equal(isoToDay("2026-11-02", "2027-01-03"), 62);
  assert.equal(isoToDay("2026-11-02", "2026-11-28T00:00:00Z"), 26);
  assert.equal(addDays("2027-01-03", 3), "2027-01-06");
  assert.equal(addDays("2026-03-28", 2), "2026-03-30"); // no daylight-saving drift
});

test("durations, hashes and truncation", () => {
  assert.equal(duration(8400), "8.4 s");
  assert.equal(duration(125000), "2 min 05 s");
  assert.equal(duration(-1), DASH);
  assert.equal(shortHash("a".repeat(64)), `${"a".repeat(12)}…`);
  assert.equal(shortHash(""), DASH);
  assert.equal(truncate("abcdef", 4), "abc…");
  assert.equal(truncate(null, 4), "");
});

test("the timeline strip has the four demo stages in event order", () => {
  assert.deepEqual(
    STAGES.map((stage) => stage.id),
    STAGE_ORDER.slice(0, 4),
  );
  assert.deepEqual(
    STAGES.map((stage) => stage.title),
    ["Change lands", "Agents replan", "Ranked recovery", "Planner commits"],
  );
  assert.equal(stageIndex("ranked_recovery"), 2);
  assert.equal(stageIndex("done"), 4);
  assert.equal(stageIndex("unknown"), -1);
});
