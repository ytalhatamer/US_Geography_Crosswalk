// Side panel: the selected area and, per other geography, the areas it overlaps.
import { GEO, GEOGRAPHIES, WEIGHTS } from "./config.js";
import { formatShare, overlapping, shareOf, sortRows, zeroWeight } from "./crosswalk.js";

export const ROWS_SHOWN = 10;

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

export function renderEmpty(el, activeLabel) {
  el.innerHTML = `
    <div class="empty">
      <h2>Click a ${esc(activeLabel)}</h2>
      <p>See every other geography it overlaps, with the share of its population, housing
      units and land area in each.</p>
      <p class="muted">Or search above, or switch the map layer.</p>
    </div>`;
}

/** Header + one placeholder section per other geography. */
export function renderSelection(el, { token, geoid, name, alsoIn }, view) {
  const others = GEOGRAPHIES.filter((g) => g.token !== token);
  const also = alsoIn.length
    ? `<p class="also" role="note">The code ${esc(geoid)} is also ${alsoIn
      .map((m) => `${esc(GEO[m.geo_type]?.label ?? m.geo_type)} <strong>${esc(m.name)}</strong>`)
      .join(" and ")}. This panel is about the ${esc(GEO[token].label)}.</p>`
    : "";
  el.innerHTML = `
    <header class="selection">
      <p class="kind" style="--c:${GEO[token].color}">${esc(GEO[token].label)}</p>
      <h2>${esc(name)}</h2>
      <p class="geoid">GEOID <code>${esc(geoid)}</code></p>
      ${also}
      <button class="ask" data-action="ask-area">Ask about this</button>
      <button class="close" data-action="clear" aria-label="Clear selection">×</button>
    </header>
    <div class="view-controls">
      <fieldset class="mode">
        <legend>Percentages show</legend>
        <label><input type="radio" name="mode" value="afact" ${view.mode === "afact" ? "checked" : ""}>
          share of this ${esc(GEO[token].short)}</label>
        <label><input type="radio" name="mode" value="reverse" ${view.mode === "reverse" ? "checked" : ""}>
          share of the other area</label>
      </fieldset>
      <label class="shade">Map shading
        <select name="weight">${WEIGHTS.map((w) =>
          `<option value="${w.token}" ${w.token === view.weight ? "selected" : ""}>${esc(w.label)}</option>`).join("")}
        </select>
      </label>
    </div>
    <div class="targets">${others.map((g) => `
      <section class="target" data-target="${g.token}" style="--c:${g.color}" aria-busy="true">
        <header>
          <h3>${esc(g.label)} <span class="count"></span></h3>
          <button class="ask-target" data-action="ask-target" data-target="${g.token}"
            aria-label="Ask about ${esc(g.label)} overlaps">Ask</button>
          <button class="show" data-action="show" data-target="${g.token}"
            ${g.drawable ? "" : `disabled title="${esc(g.note)}"`}>Show on map</button>
        </header>
        <div class="body"><p class="loading">Loading…</p></div>
      </section>`).join("")}
    </div>`;
}

/** Fill one target's section. `result` is {rows} or {error}. */
export function renderTarget(el, token, target, result, view) {
  const section = el.querySelector(`section[data-target="${target}"]`);
  if (!section) return;
  section.removeAttribute("aria-busy");
  const body = section.querySelector(".body");
  const count = section.querySelector(".count");
  section.querySelector(".show").classList.toggle("active", view.overlay === target);

  if (result.error) {
    count.textContent = "";
    body.innerHTML = result.error.code === "PAIR_NOT_AVAILABLE"
      ? `<p class="muted">This crosswalk isn't loaded.</p>`
      : `<p class="error">Couldn't load: ${esc(result.error.message)}</p>`;
    return;
  }
  const { rows } = result;
  const real = overlapping(rows);
  count.textContent = `(${real.length})`;
  const sorted = sortRows(rows, view.weight, view.mode);
  const expanded = view.expanded.has(target);
  const shown = expanded ? sorted : sorted.slice(0, ROWS_SHOWN);
  const zero = WEIGHTS.filter((w) => zeroWeight(rows, w.token)).map((w) => w.label.toLowerCase());
  const drawable = GEO[target].drawable;

  body.innerHTML = `
    ${zero.length ? `<p class="muted">This ${esc(GEO[token].short)} has no ${esc(zero.join(" or "))}, so
      those shares are undefined (—).</p>` : ""}
    <table>
      <thead><tr><th scope="col">Area</th>${WEIGHTS.map((w) =>
        `<th scope="col" class="num ${w.token === view.weight ? "sorted" : ""}" title="${esc(w.label)}">${esc(w.short)}</th>`).join("")}
      </tr></thead>
      <tbody>${shown.map((row) => `
        <tr class="${row.unassigned ? "unassigned" : ""}">
          <td>${row.unassigned || !drawable
            ? `<span class="name">${esc(row.name)}</span>`
            : `<button class="link" data-action="select" data-target="${target}" data-geoid="${esc(row.targetGeoid)}"
                data-name="${esc(row.name)}">${esc(row.name)}</button>`}
            ${row.unassigned ? "" : `<small>${esc(row.targetGeoid)}</small>`}</td>
          ${WEIGHTS.map((w) => `<td class="num">${formatShare(shareOf(row, w.token, view.mode))}</td>`).join("")}
        </tr>`).join("")}
      </tbody>
    </table>
    <div class="section-tools">
      ${sorted.length > ROWS_SHOWN ? `<button class="more" data-action="expand" data-target="${target}">
        ${expanded ? "Show fewer" : `Show all ${sorted.length}`}</button>` : "<span></span>"}
      <button class="csv" data-action="csv" data-target="${target}">Download CSV</button>
    </div>`;
}

/** Shares used to shade the map overlay: target geoid -> share for `weight`. */
export function overlayShares(rows, weight, mode) {
  return new Map(overlapping(rows).map((row) => [row.targetGeoid, shareOf(row, weight, mode)]));
}
