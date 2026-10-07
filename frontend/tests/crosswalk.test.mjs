// Run: node --test frontend/tests
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  UNASSIGNED, formatShare, mergeWeights, overlapping, shareOf, sortRows, zeroWeight,
} from "../js/crosswalk.js";

// ZCTA 36067 -> County, shaped like real /api/v1/crosswalk responses.
const row = (target, name, value, afact, reverse) => ({
  source_geoid: "36067", target_geoid: target, target_name: name,
  weight_value: value, afact, afact_geocorr: afact, afact_reverse: reverse,
});
const BY_WEIGHT = {
  Population: [row("01001", "Autauga AL", 30000, 0.9, 0.5), row("01051", "Elmore AL", 3333, 0.1, 0.04)],
  HousingUnits: [row("01001", "Autauga AL", 12000, 0.88, 0.5), row("01051", "Elmore AL", 1636, 0.12, 0.04)],
  LandArea: [row("01001", "Autauga AL", 200, 0.7, 0.3), row("01051", "Elmore AL", 85.7, 0.3, 0.1),
             row(null, "[not in any County]", 0, 0, null)],
};

test("merges the three weights into one row per target", () => {
  const rows = mergeWeights(BY_WEIGHT);
  assert.equal(rows.length, 3);
  const autauga = rows.find((r) => r.targetGeoid === "01001");
  assert.deepEqual(Object.keys(autauga.shares).sort(), ["HousingUnits", "LandArea", "Population"]);
  assert.equal(autauga.shares.LandArea.afact, 0.7);
  assert.equal(autauga.shares.Population.reverse, 0.5);
});

test("a target missing from one weight has no share there", () => {
  const rows = mergeWeights({ Population: [row("01001", "Autauga AL", 5, 1, 1)], LandArea: [] });
  assert.equal(shareOf(rows[0], "LandArea"), null);
  assert.equal(formatShare(shareOf(rows[0], "LandArea")), "—");
});

test("unassigned rows are flagged and keep the API's label", () => {
  const unassigned = mergeWeights(BY_WEIGHT).find((r) => r.unassigned);
  assert.equal(unassigned.targetGeoid, null);
  assert.equal(unassigned.name, "[not in any County]");
  assert.ok(!overlapping(mergeWeights(BY_WEIGHT)).includes(unassigned));
  assert.equal(UNASSIGNED, "__unassigned__");
});

test("sorts by the chosen weight and mode, unassigned last", () => {
  const rows = mergeWeights(BY_WEIGHT);
  assert.deepEqual(sortRows(rows, "Population").map((r) => r.targetGeoid), ["01001", "01051", null]);
  assert.deepEqual(sortRows(rows, "LandArea", "reverse").map((r) => r.targetGeoid), ["01001", "01051", null]);
  const flipped = mergeWeights({ Population: [row("A", "a", 1, 0.2, 0.9), row("B", "b", 4, 0.8, 0.1)] });
  assert.deepEqual(sortRows(flipped, "Population", "afact").map((r) => r.targetGeoid), ["B", "A"]);
  assert.deepEqual(sortRows(flipped, "Population", "reverse").map((r) => r.targetGeoid), ["A", "B"]);
});

test("null shares sort after real ones", () => {
  const rows = mergeWeights({ Population: [row("A", "a", 0, null, null), row("B", "b", 2, 0.4, 1)] });
  assert.deepEqual(sortRows(rows).map((r) => r.targetGeoid), ["B", "A"]);
});

test("formats shares as percentages", () => {
  assert.equal(formatShare(0.0645), "6.5%");
  assert.equal(formatShare(1), "100%");
  assert.equal(formatShare(0.5), "50%");
  assert.equal(formatShare(0.33333), "33.3%");
  assert.equal(formatShare(0), "0%");
  assert.equal(formatShare(0.0001), "<0.1%");
  assert.equal(formatShare(0.99971), ">99.9%");
  assert.equal(formatShare(null), "—");
  assert.equal(formatShare(undefined), "—");
});

test("detects a zero-weight source", () => {
  const rows = mergeWeights({ Population: [row(null, "[not in any ZCTA]", 0, null, null)] });
  assert.equal(zeroWeight(rows, "Population"), true);
  assert.equal(zeroWeight(mergeWeights(BY_WEIGHT), "Population"), false);
});
