// Pure crosswalk helpers: no DOM, no network (tested with `node --test frontend/tests`).

export const WEIGHT_ORDER = ["Population", "HousingUnits", "LandArea"];

/** Key for the API's NULL target ("[not in any X]" rows). */
export const UNASSIGNED = "__unassigned__";

/**
 * Merge one lookup per weight into one row per target area.
 * @param {Record<string, Array<object>>} byWeight weight token -> API `rows` for one source id
 * @returns {Array<{targetGeoid: string|null, name: string, unassigned: boolean,
 *                  shares: Record<string, {afact: number|null, reverse: number|null, value: number}>}>}
 */
export function mergeWeights(byWeight) {
  const merged = new Map();
  for (const [weight, rows] of Object.entries(byWeight)) {
    for (const row of rows ?? []) {
      const key = row.target_geoid ?? UNASSIGNED;
      if (!merged.has(key)) {
        merged.set(key, {
          targetGeoid: row.target_geoid,
          name: row.target_name ?? row.target_geoid,
          unassigned: row.target_geoid === null,
          shares: {},
        });
      }
      merged.get(key).shares[weight] = {
        afact: row.afact,
        reverse: row.afact_reverse,
        value: row.weight_value,
      };
    }
  }
  return [...merged.values()];
}

/** The share shown for a row: of the clicked area (`afact`) or of the other area (`reverse`). */
export function shareOf(row, weight, mode = "afact") {
  const share = row.shares[weight];
  return share ? share[mode] ?? null : null;
}

/** Largest share first; NULL shares, then unassigned rows, last; ties by GEOID. */
export function sortRows(rows, weight = "Population", mode = "afact") {
  const rank = (row) => (row.unassigned ? 2 : shareOf(row, weight, mode) === null ? 1 : 0);
  return [...rows].sort((a, b) =>
    rank(a) - rank(b)
    || (shareOf(b, weight, mode) ?? 0) - (shareOf(a, weight, mode) ?? 0)
    || String(a.targetGeoid).localeCompare(String(b.targetGeoid)));
}

/** 0.0645 -> "6.5%", 1 -> "100%", tiny but non-zero -> "<0.1%", null -> "—". */
export function formatShare(share) {
  if (share === null || share === undefined || Number.isNaN(share)) return "—";
  if (share === 0) return "0%";
  if (share < 0.0005) return "<0.1%";
  if (share > 0.9995 && share < 1) return ">99.9%";
  const tenths = Math.round(share * 1000) / 10;
  return `${Number.isInteger(tenths) ? tenths : tenths.toFixed(1)}%`;
}

/** Areas that really overlap (some weight or share under any weight), excluding unassigned pieces. */
export function overlapping(rows) {
  return rows.filter((row) => !row.unassigned
    && WEIGHT_ORDER.some((w) => (row.shares[w]?.afact ?? 0) > 0 || (row.shares[w]?.value ?? 0) > 0));
}

const CSV_SHARES = [["population", "Population"], ["housing", "HousingUnits"], ["land", "LandArea"]];

/** One overlap-list section as CSV. Text is quoted so GEOIDs keep their leading zeros. */
export function overlapCsv(rows) {
  const text = (s) => (s === null || s === undefined ? "" : `"${String(s).replace(/"/g, '""')}"`);
  const num = (n) => (n === null || n === undefined ? "" : String(n));
  const header = ["target_geoid", "target_name",
    ...CSV_SHARES.map(([k]) => `${k}_share`), ...CSV_SHARES.map(([k]) => `share_of_target_${k}`),
    "population", "housing_units", "land_area_sqmi"];
  const lines = sortRows(rows).map((row) => [
    text(row.targetGeoid), text(row.name),
    ...CSV_SHARES.map(([, w]) => num(row.shares[w]?.afact)),
    ...CSV_SHARES.map(([, w]) => num(row.shares[w]?.reverse)),
    ...CSV_SHARES.map(([, w]) => num(row.shares[w]?.value)),
  ].join(","));
  return [header.join(","), ...lines].join("\n") + "\n";
}

/** True when the clicked area has no weight at all for `weight` (afact NULL everywhere). */
export function zeroWeight(rows, weight) {
  return rows.length > 0 && rows.every((row) => !row.shares[weight] || row.shares[weight].afact === null);
}
