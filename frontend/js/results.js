// A result for many areas (the assistant's show_result action): the browser runs the query
// against the API itself, so no rows pass through the model. summarize() and resultCsv() are pure.
import { GEO } from "./config.js";

export const ROWS_SHOWN = 10;
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const label = (token) => GEO[token]?.label ?? token;
const fmt = (n) => (n === null || n === undefined ? "—"
  : Number(n).toLocaleString("en-US", { maximumFractionDigits: 2 }));
const pct = (n) => (n === null || n === undefined ? "—" : `${(n * 100).toLocaleString("en-US", { maximumFractionDigits: 1 })}%`);

/** The API request for a show_result query: [path, body]. */
export function resultRequest({ kind, source, target, ids, values, weight = "Population", method = "sum" }) {
  return kind === "crosswalk"
    ? [`/crosswalk/${source}/${target}`, { ids, weight, include_unassigned: true }]
    : ["/apportion", { source, target, weight, method, values }];
}

/**
 * Turn the API response into what the section shows.
 * @returns {{kind, title, columns, rows, totals, notFound, zeroWeight, shares: Map<string, number>}}
 */
export function summarize(query, response) {
  const { kind, source, target } = query;
  const weight = response.weight ?? query.weight ?? "Population";
  if (kind === "apportion") {
    const method = response.method ?? query.method ?? "sum";
    const rows = [...response.results].sort((a, b) => (b.value ?? -Infinity) - (a.value ?? -Infinity));
    const max = Math.max(0, ...rows.map((r) => Math.abs(r.value ?? 0)));
    const isSum = method === "sum";
    return {
      kind, source, target, weight, method,
      title: `${Object.keys(query.values).length} ${label(source)} values → ${label(target)} (${method}, ${weight})`,
      columns: ["target_geoid", "target_name", "value", "source_count"],
      rows,
      totals: isSum ? {
        in: Object.values(query.values).reduce((a, b) => a + b, 0),
        out: rows.reduce((a, r) => a + (r.value ?? 0), 0),
        unassigned: response.unassigned_value,
      } : null,
      notFound: response.not_found ?? [],
      zeroWeight: response.zero_weight ?? [],
      shares: new Map(rows.filter((r) => r.value != null).map((r) => [r.target_geoid, max ? Math.abs(r.value) / max : 1])),
    };
  }
  const rows = [...response.rows].sort((a, b) => String(a.source_geoid).localeCompare(String(b.source_geoid))
    || (b.afact ?? -1) - (a.afact ?? -1));
  const shares = new Map();
  for (const r of rows) {
    if (r.target_geoid !== null) shares.set(r.target_geoid, Math.max(shares.get(r.target_geoid) ?? 0, r.afact ?? 0));
  }
  return {
    kind, source, target, weight, method: null,
    title: `${query.ids.length} ${label(source)} → ${label(target)} (${weight})`,
    columns: ["source_geoid", "target_geoid", "target_name", "afact", "weight_value"],
    rows, totals: null, notFound: response.not_found ?? [], zeroWeight: [], shares,
  };
}

/** The whole result as CSV; text is quoted so GEOIDs keep their leading zeros. */
export function resultCsv({ columns, rows }) {
  const cell = (key, v) => (v === null || v === undefined ? ""
    : key.endsWith("geoid") || key.endsWith("name") ? `"${String(v).replace(/"/g, '""')}"` : String(v));
  return [columns.join(","), ...rows.map((r) => columns.map((k) => cell(k, r[k])).join(","))].join("\n") + "\n";
}

/** Fill the result section. view = {expanded, onMap}. */
export function renderResult(el, result, view) {
  const shown = view.expanded ? result.rows : result.rows.slice(0, ROWS_SHOWN);
  const apportion = result.kind === "apportion";
  const drawable = GEO[result.target]?.drawable;
  const totals = result.totals ? `<p class="totals">Total in ${fmt(result.totals.in)} · assigned ${fmt(result.totals.out)}`
    + `${result.totals.unassigned ? ` · <strong>outside every ${esc(label(result.target))}: ${fmt(result.totals.unassigned)}</strong>` : ""}</p>` : "";
  const caveats = [
    result.notFound.length ? `Not found: ${result.notFound.map(esc).join(", ")}` : "",
    result.zeroWeight.length ? `No ${esc(result.weight.toLowerCase())} to distribute by: ${result.zeroWeight.map(esc).join(", ")}` : "",
  ].filter(Boolean).map((t) => `<p class="caveat">${t}</p>`).join("");
  el.innerHTML = `
    <header>
      <h2>Result <span class="muted">${esc(result.title)}</span></h2>
      <button class="close" data-result="close" aria-label="Close result">×</button>
    </header>
    ${totals}${caveats}
    <table>
      <thead><tr>${apportion
        ? `<th scope="col">${esc(label(result.target))}</th><th scope="col" class="num">Value</th><th scope="col" class="num">From</th>`
        : `<th scope="col">${esc(label(result.source))}</th><th scope="col">${esc(label(result.target))}</th><th scope="col" class="num">Share</th>`}
      </tr></thead>
      <tbody>${shown.map((r) => apportion
        ? `<tr><td>${esc(r.target_name ?? r.target_geoid)}<small>${esc(r.target_geoid)}</small></td>
            <td class="num">${fmt(r.value)}</td><td class="num">${r.source_count}</td></tr>`
        : `<tr><td><code>${esc(r.source_geoid)}</code></td>
            <td>${esc(r.target_name ?? r.target_geoid)}${r.target_geoid ? `<small>${esc(r.target_geoid)}</small>` : ""}</td>
            <td class="num">${pct(r.afact)}</td></tr>`).join("")}
      </tbody>
    </table>
    <div class="section-tools">
      ${result.rows.length > ROWS_SHOWN ? `<button class="more" data-result="expand">
        ${view.expanded ? "Show fewer" : `Show all ${result.rows.length}`}</button>` : "<span></span>"}
      <span>
        ${drawable ? `<button class="show ${view.onMap ? "active" : ""}" data-result="map">Show on map</button>` : ""}
        <button class="csv" data-result="csv">Download CSV</button>
      </span>
    </div>`;
}
