// node --test frontend/tests/*.test.mjs
import assert from "node:assert/strict";
import test from "node:test";

import { describeAction, MAX_IDS, validateAction } from "../js/actions.js";
import { overlapCsv } from "../js/crosswalk.js";

const ok = (tool, args) => assert.deepEqual(validateAction({ tool, args }), { ok: true }, `${tool} ${JSON.stringify(args)}`);
const bad = (tool, args, pattern) => {
  const result = validateAction({ tool, args });
  assert.equal(result.ok, false, `${tool} ${JSON.stringify(args)} should be rejected`);
  assert.match(result.reason, pattern);
};

test("valid actions pass", () => {
  ok("select_area", { geo_type: "ZCTA", geoid: "02139" });
  ok("select_area", { geo_type: "CensusTract", geoid: "17031010100" });
  ok("set_layer", { geo_type: "County" });
  ok("show_overlaps", { target: "UnifiedSchoolDistrict", weight: "HousingUnits" });
  ok("focus_list", { target: "CD120", expand: true });
  ok("focus_list", { target: "SLDL" });
  ok("show_result", { kind: "crosswalk", source: "SLDL", target: "County", ids: ["50A-1", "01105"] });
  ok("set_view", { mode: "reverse" });
  ok("highlight", { geo_type: "County", geoids: ["01001", "01003"], label: "Result" });
  ok("fit_map", { geo_type: "CD119", geoids: ["0107"] });
  ok("clear_selection", {});
});

test("unknown tools and geographies are rejected", () => {
  bad("delete_everything", {}, /unknown map action/);
  bad("set_layer", { geo_type: "Zip" }, /unknown geography/);
  bad("show_overlaps", {}, /unknown geography/);
});

test("GEOIDs must have the geography's digit count", () => {
  bad("select_area", { geo_type: "ZCTA", geoid: "2139" }, /5-digit/);          // a lost leading zero
  bad("select_area", { geo_type: "ZCTA", geoid: 60614 }, /5-digit/);           // a number, not text
  bad("select_area", { geo_type: "CensusTract", geoid: "17031" }, /11-digit/);
  bad("highlight", { geo_type: "County", geoids: ["01001", "1003"] }, /5-digit/);
  bad("show_result", { kind: "crosswalk", source: "SLDL", target: "County", ids: ["50A_1"] }, /5-character/);
  bad("fit_map", { geo_type: "County", geoids: [] }, /no GEOIDs/);
  bad("fit_map", { geo_type: "County", geoids: Array(MAX_IDS + 1).fill("01001") }, /more than 500/);
});

test("weights, modes and flags are checked", () => {
  bad("show_overlaps", { target: "County", weight: "Jobs" }, /unknown weight/);
  bad("set_view", { mode: "both" }, /unknown mode/);
  bad("set_view", {}, /nothing to change/);
  bad("focus_list", { target: "County", expand: "yes" }, /expand/);
});

test("labels describe what happened", () => {
  assert.equal(describeAction({ tool: "show_overlaps", args: { target: "CensusTract" } }),
               "Showed the overlapping Census tract areas on the map");
  assert.equal(describeAction({ tool: "select_area", args: { geo_type: "ZCTA", geoid: "60614" } }),
               "Selected ZIP Code (ZCTA) 60614");
  assert.equal(describeAction({ tool: "highlight", args: { geo_type: "County", geoids: ["01001", "01003"] } }),
               "Highlighted 2 County areas");
  assert.equal(describeAction({ tool: "focus_list", args: { target: "County", expand: true } }), "Expanded the County list");
  assert.equal(describeAction({ tool: "show_overlaps", args: { target: "County" } }, { suggestion: true }),
               "Show the overlapping County areas on the map");
  assert.equal(describeAction({ tool: "clear_selection" }, { suggestion: true }), "Clear the selection");
});

test("section CSV keeps leading zeros and sorts by population share", () => {
  const rows = [
    { targetGeoid: "01003", name: 'Baldwin, "AL"', unassigned: false,
      shares: { Population: { afact: 0.25, reverse: 0.01, value: 10 }, LandArea: { afact: 0.5, reverse: 0.02, value: 1.5 } } },
    { targetGeoid: "01001", name: "Autauga AL", unassigned: false,
      shares: { Population: { afact: 0.75, reverse: 0.03, value: 30 } } },
  ];
  const [header, first, second] = overlapCsv(rows).trim().split("\n");
  assert.equal(header, "target_geoid,target_name,population_share,housing_share,land_share,"
    + "share_of_target_population,share_of_target_housing,share_of_target_land,population,housing_units,land_area_sqmi");
  assert.equal(first, '"01001","Autauga AL",0.75,,,0.03,,,30,,');
  assert.equal(second, '"01003","Baldwin, ""AL""",0.25,,0.5,0.01,,0.02,10,,1.5');
});

test("the API's has_boundaries decides which layers can be drawn", async () => {
  const { applyBoundaries, GEO } = await import("../js/config.js");
  ok("show_overlaps", { target: "SLDU" });                       // drawable by default (tiles built)
  applyBoundaries([{ token: "SLDU", has_boundaries: false }, { token: "Nope", has_boundaries: true },
                   { token: "CD120" }]);                          // unknown token and missing field ignored
  try {
    bad("show_overlaps", { target: "SLDU" }, /no map boundaries/);   // drawing needs map boundaries
    bad("select_area", { geo_type: "SLDU", geoid: "50ADD" }, /no map boundaries/);
    ok("focus_list", { target: "SLDU" });                          // listed even without boundaries
    ok("show_overlaps", { target: "CD120" });
  } finally {
    GEO.SLDU.drawable = true;
  }
});
