// App wiring: state, controls, map <-> panel, URL hash (#geo=ZCTA&id=36067&show=County&w=Population).
import { checkCatalog, overlapsFor, resolveGeoid, searchGeographies } from "./api.js";
import { GEO, GEOGRAPHIES, WEIGHTS } from "./config.js";
import { mergeWeights } from "./crosswalk.js";
import { CrosswalkMap } from "./map.js";
import { overlayShares, renderEmpty, renderSelection, renderTarget } from "./panel.js";

const $ = (sel) => document.querySelector(sel);
const panel = $("#panel");
const layerSelect = $("#layer");
const zoomHint = $("#zoom-hint");
const search = $("#search");
const searchResults = $("#search-results");

const state = {
  active: "ZCTA",
  selected: null,           // {token, geoid, name}
  results: new Map(),       // target -> {rows} | {error}
  seq: 0,                   // ignores responses for an older selection
  fitOverlay: false,        // fit the view when a deep-linked overlay first arrives
  view: { mode: "afact", weight: "Population", overlay: null, expanded: new Set() },
};

const map = new CrosswalkMap($("#map"), {
  onSelect: (token, geoid, name) => select(token, geoid, name),
  onView: updateZoomHint,
});

const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

// ---- layer switcher -------------------------------------------------------------------------
layerSelect.innerHTML = GEOGRAPHIES.filter((g) => g.drawable)
  .map((g) => `<option value="${g.token}">${g.label}</option>`).join("");
layerSelect.addEventListener("change", () => setActive(layerSelect.value));

async function setActive(token) {
  state.active = token;
  layerSelect.value = token;
  search.placeholder = `Search ${GEO[token].label} by name or GEOID`;
  await map.setActive(token);
  if (!state.selected) renderEmpty(panel, GEO[token].label);
  updateZoomHint();
  writeHash();
}

function updateZoomHint() {
  const geo = GEO[state.active];
  const show = map.map.getZoom() < geo.minZoom - 0.01;
  zoomHint.hidden = !show;
  if (show) zoomHint.querySelector("span").textContent = `Zoom in to see ${geo.label.toLowerCase()}s`;
}
zoomHint.querySelector("button").addEventListener("click", () => {
  map.map.easeTo({ zoom: GEO[state.active].minZoom + 0.5 });
});

// ---- selection -------------------------------------------------------------------------------
async function select(token, geoid, name, { fly = false } = {}) {
  const seq = ++state.seq;
  if (token !== state.active && GEO[token].drawable) await setActive(token);
  state.selected = { token, geoid, name: name ?? geoid };
  state.results.clear();
  state.view.expanded.clear();
  map.select(token, geoid);
  if (fly) map.fitTo(token, [geoid]);

  const [resolved, named] = await Promise.all([
    resolveGeoid(geoid).catch(() => ({ matches: [] })),
    name ? null : searchGeographies(token, geoid, 1).catch(() => null),
  ]);
  if (seq !== state.seq) return;
  const own = resolved.matches.find((m) => m.geo_type === token);
  state.selected.name = name ?? named?.items?.[0]?.name ?? own?.name ?? geoid;
  const alsoIn = resolved.matches.filter((m) => m.geo_type !== token);
  renderSelection(panel, { ...state.selected, alsoIn }, state.view);
  writeHash();

  await overlapsFor(token, geoid, ({ target, byWeight, error }) => {
    if (seq !== state.seq) return;
    const result = error ? { error } : { rows: mergeWeights(byWeight) };
    state.results.set(target, result);
    renderTarget(panel, token, target, result, state.view);
    if (state.view.overlay === target) {
      drawOverlay(target, { fit: state.fitOverlay });
      state.fitOverlay = false;
    }
  });
}

function clearSelection() {
  state.seq++;
  state.selected = null;
  state.results.clear();
  state.view.overlay = null;
  map.select(null, null);
  map.clearOverlay();
  renderEmpty(panel, GEO[state.active].label);
  writeHash();
}

function rerenderTargets() {
  for (const [target, result] of state.results) {
    renderTarget(panel, state.selected.token, target, result, state.view);
  }
}

async function drawOverlay(target, { fit = true } = {}) {
  const result = state.results.get(target);
  if (!result?.rows) return;
  const shares = overlayShares(result.rows, state.view.weight, state.view.mode);
  await map.showOverlay(target, shares);
  if (fit) map.fitTo(target, [...shares.keys()]);
}

// ---- panel events (delegated) ----------------------------------------------------------------
panel.addEventListener("click", (e) => {
  const button = e.target.closest("[data-action]");
  if (!button) return;
  const { action, target, geoid, name } = button.dataset;
  if (action === "clear") clearSelection();
  if (action === "select") select(target, geoid, name, { fly: true });
  if (action === "expand") {
    if (state.view.expanded.has(target)) state.view.expanded.delete(target);
    else state.view.expanded.add(target);
    renderTarget(panel, state.selected.token, target, state.results.get(target), state.view);
  }
  if (action === "show") {
    state.view.overlay = state.view.overlay === target ? null : target;
    if (state.view.overlay) drawOverlay(target);
    else map.clearOverlay();
    rerenderTargets();
    writeHash();
  }
});

panel.addEventListener("change", (e) => {
  if (e.target.name === "mode") state.view.mode = e.target.value;
  if (e.target.name === "weight") state.view.weight = e.target.value;
  rerenderTargets();
  if (state.view.overlay) drawOverlay(state.view.overlay, { fit: false });
  writeHash();
});

// ---- search ----------------------------------------------------------------------------------
let searchTimer;
search.addEventListener("input", () => {
  clearTimeout(searchTimer);
  const q = search.value.trim();
  if (q.length < 2) {
    searchResults.hidden = true;
    return;
  }
  searchTimer = setTimeout(async () => {
    const token = state.active;
    try {
      const page = await searchGeographies(token, q);
      if (search.value.trim() !== q) return;
      searchResults.innerHTML = page.items.length
        ? page.items.map((item) => `<li><button data-geoid="${escapeHtml(item.geoid)}"
            data-name="${escapeHtml(item.name ?? item.geoid)}">${escapeHtml(item.name ?? item.geoid)}
            <small>${escapeHtml(item.geoid)}</small></button></li>`).join("")
        : `<li class="muted">No ${GEO[token].label} matches “${escapeHtml(q)}”</li>`;
    } catch (err) {
      searchResults.innerHTML = `<li class="error">${escapeHtml(err.message)}</li>`;
    }
    searchResults.hidden = false;
  }, 200);
});
searchResults.addEventListener("click", (e) => {
  const button = e.target.closest("button[data-geoid]");
  if (!button) return;
  searchResults.hidden = true;
  search.value = "";
  select(state.active, button.dataset.geoid, button.dataset.name, { fly: true });
});
search.addEventListener("keydown", (e) => {
  if (e.key === "Escape") searchResults.hidden = true;
  if (e.key === "Enter") searchResults.querySelector("button")?.click();
});

// ---- URL hash ----------------------------------------------------------------------------------
function writeHash() {
  const params = new URLSearchParams({ geo: state.active });
  if (state.selected) params.set("id", state.selected.geoid);
  if (state.view.overlay) params.set("show", state.view.overlay);
  if (state.view.weight !== "Population") params.set("w", state.view.weight);
  if (state.view.mode !== "afact") params.set("mode", state.view.mode);
  history.replaceState(null, "", `#${params}`);
}

async function start() {
  const params = new URLSearchParams(location.hash.slice(1));
  const geo = GEO[params.get("geo")]?.drawable ? params.get("geo") : "ZCTA";
  if (WEIGHTS.some((w) => w.token === params.get("w"))) state.view.weight = params.get("w");
  if (params.get("mode") === "reverse") state.view.mode = "reverse";
  if (GEO[params.get("show")]?.drawable) {
    state.view.overlay = params.get("show");
    state.fitOverlay = true;
  }
  checkCatalog().catch((err) => console.warn("API catalog unavailable:", err.message));
  await setActive(geo);
  if (params.get("id")) await select(geo, params.get("id"), null, { fly: !state.view.overlay });
}

start();
