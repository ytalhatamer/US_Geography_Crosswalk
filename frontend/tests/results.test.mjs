// node --test frontend/tests/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import { validateAction } from "../js/actions.js";
import { resultCsv, resultRequest, summarize } from "../js/results.js";

const APPORTION = { kind: "apportion", source: "ZCTA", target: "County", values: { "36003": 1000, "36067": 500 }, method: "sum" };

test("show_result queries are validated like other actions", () => {
  assert.deepEqual(validateAction({ tool: "show_result", args: APPORTION }), { ok: true });
  assert.deepEqual(validateAction({ tool: "show_result",
    args: { kind: "crosswalk", source: "ZCTA", target: "County", ids: ["36003"] } }), { ok: true });
  const reason = (args) => validateAction({ tool: "show_result", args }).reason;
  assert.match(reason({ ...APPORTION, target: "ZCTA" }), /must differ/);
  assert.match(reason({ ...APPORTION, values: { "3603": 5 } }), /5-digit/);
  assert.match(reason({ ...APPORTION, values: { "36003": "lots" } }), /number/);
  assert.match(reason({ kind: "crosswalk", source: "ZCTA", target: "County" }), /1 to 500 ids/);
  assert.match(reason({ ...APPORTION, method: "median" }), /sum or mean/);
  assert.match(reason({ ...APPORTION, kind: "table" }), /kind/);
});

test("requests go to the API endpoints the panel's data comes from", () => {
  assert.deepEqual(resultRequest(APPORTION), ["/apportion",
    { source: "ZCTA", target: "County", weight: "Population", method: "sum", values: APPORTION.values }]);
  assert.deepEqual(resultRequest({ kind: "crosswalk", source: "ZCTA", target: "County", ids: ["36003"] }),
    ["/crosswalk/ZCTA/County", { ids: ["36003"], weight: "Population", include_unassigned: true }]);
});

test("apportion: totals, largest first, shading relative to the largest value", () => {
  const response = { source: "ZCTA", target: "County", weight: "Population", method: "sum", unassigned_value: 0,
    not_found: [], zero_weight: [], results: [
      { target_geoid: "01021", target_name: "Chilton AL", value: 300, source_count: 1 },
      { target_geoid: "01001", target_name: "Autauga AL", value: 1200, source_count: 2 }] };
  const r = summarize(APPORTION, response);
  assert.deepEqual(r.rows.map((x) => x.target_geoid), ["01001", "01021"]);
  assert.deepEqual(r.totals, { in: 1500, out: 1500, unassigned: 0 });
  assert.deepEqual([...r.shares], [["01001", 1], ["01021", 0.25]]);
  assert.match(r.title, /2 ZIP Code \(ZCTA\) values → County \(sum, Population\)/);
  assert.equal(resultCsv(r), 'target_geoid,target_name,value,source_count\n"01001","Autauga AL",1200,2\n"01021","Chilton AL",300,1\n');
});

test("apportion with mean has no totals", () => {
  const r = summarize({ ...APPORTION, method: "mean" }, { method: "mean", unassigned_value: 0, results: [] });
  assert.equal(r.totals, null);
});

test("crosswalk: grouped by source, unassigned pieces listed but not shaded", () => {
  const query = { kind: "crosswalk", source: "ZCTA", target: "County", ids: ["36003", "02139"] };
  const response = { weight: "Population", not_found: ["99999"], rows: [
    { source_geoid: "36003", target_geoid: "01001", target_name: "Autauga AL", afact: 0.9, weight_value: 900 },
    { source_geoid: "02139", target_geoid: "25017", target_name: "Middlesex MA", afact: 1, weight_value: 50 },
    { source_geoid: "36003", target_geoid: null, target_name: "[not in any County]", afact: 0.1, weight_value: 100 }] };
  const r = summarize(query, response);
  assert.deepEqual(r.rows.map((x) => [x.source_geoid, x.target_geoid]),
                   [["02139", "25017"], ["36003", "01001"], ["36003", null]]);
  assert.deepEqual([...r.shares.keys()].sort(), ["01001", "25017"]);
  assert.deepEqual(r.notFound, ["99999"]);
  assert.equal(resultCsv(r).split("\n")[3], '"36003",,"[not in any County]",0.1,100');
});
