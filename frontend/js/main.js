// App wiring: state, controls, map <-> panel, URL hash (#geo=ZCTA&id=36067&show=County&w=Population).
import { checkCatalog, overlapsFor, postJSON, resolveGeoid, searchGeographies } from "./api.js";
import { validateAction } from "./actions.js";
import { initChat } from "./chat.js";
import { API, applyBoundaries, GEO, GEOGRAPHIES, WEIGHTS } from "./config.js";
import { mergeWeights, overlapCsv, overlapping } from "./crosswalk.js";
import { CrosswalkMap } from "./map.js";
import { overlayShares, renderEmpty, renderSelection, renderTarget } from "./panel.js";
import { renderResult, resultCsv, resultRequest, summarize } from "./results.js";

const $ = (sel) => document.querySelector(sel);
const panel = $("#panel");
const resultEl = $("#result");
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
function renderLayerSelect() {
  layerSelect.innerHTML = GEOGRAPHIES.filter((g) => g.drawable)
    .map((g) => `<option value="${g.token}">${g.label}</option>`).join("");
}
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

/** Pre-fill the Ask tab with a question about the selection (or one geography of its list). */
function askAbout(target) {
  const { token, geoid, name } = state.selected;
  let question = `Tell me about ${name} (${GEO[token].label} ${geoid}).`;
  if (target) {
    const rows = state.results.get(target)?.rows;
    const count = rows ? overlapping(rows).length : null;
    const label = GEO[target].label;
    question = count > 1 ? `Why is ${name} split across ${count} ${label} areas?`
      : count === 1 ? `How does ${name} fit within its ${label}?`
      : `Which ${label} areas does ${name} overlap?`;
  }
  showTab("chat");
  chat.prefill(question);
}

function saveCsv(text, filename) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function downloadCsv(target) {
  const result = state.results.get(target);
  if (!result?.rows || !state.selected) return;
  saveCsv(overlapCsv(result.rows), `${state.selected.token}_${state.selected.geoid}_${target}.csv`);
}

// ---- result for many areas (the assistant's show_result) ------------------------------------
async function showResult(query) {
  const [path, body] = resultRequest(query);
  const response = await postJSON(`${API}${path}`, body);   // the browser runs the query itself
  state.result = summarize(query, response);
  state.resultView = { expanded: false, onMap: GEO[query.target].drawable && state.result.shares.size > 0 };
  resultEl.style.setProperty("--c", GEO[query.target].color);
  renderResult(resultEl, state.result, state.resultView);
  resultEl.hidden = panel.hidden;
  if (state.resultView.onMap) await drawResult({ fit: true });
}

async function drawResult({ fit }) {
  state.view.overlay = null;                                  // one overlay at a time
  if (state.selected) rerenderTargets();
  writeHash();
  await map.showOverlay(state.result.target, state.result.shares);
  if (fit) map.fitTo(state.result.target, [...state.result.shares.keys()]);
}

function closeResult() {
  state.result = null;
  resultEl.hidden = true;
  resultEl.innerHTML = "";
  map.clearOverlay();
  if (state.view.overlay) drawOverlay(state.view.overlay, { fit: false });
}

resultEl.addEventListener("click", (e) => {
  const button = e.target.closest("[data-result]");
  if (!button || !state.result) return;
  const what = button.dataset.result;
  if (what === "close") return closeResult();
  if (what === "csv") {
    const { source, target, kind } = state.result;
    return saveCsv(resultCsv(state.result), `${kind}_${source}_${target}.csv`);
  }
  if (what === "expand") state.resultView.expanded = !state.resultView.expanded;
  if (what === "map") {
    state.resultView.onMap = !state.resultView.onMap;
    if (state.resultView.onMap) drawResult({ fit: true });
    else map.clearOverlay();
  }
  renderResult(resultEl, state.result, state.resultView);
});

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
  if (action === "csv") downloadCsv(target);
  if (action === "ask-area" || action === "ask-target") askAbout(action === "ask-target" ? target : null);
  if (action === "show") {
    if (state.result && state.resultView.onMap) {
      state.resultView.onMap = false;                       // the panel's overlay replaces the result's
      renderResult(resultEl, state.result, state.resultView);
    }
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

// ---- side panel tabs and the Ask tab ---------------------------------------------------------
const tabs = { panel: $("#tab-panel"), chat: $("#tab-chat") };

function showTab(name) {
  for (const [key, tab] of Object.entries(tabs)) {
    const on = key === name;
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
    $(`#${key}`).hidden = !on;
  }
  resultEl.hidden = !(name === "panel" && state.result);
  try {
    localStorage.setItem("crosswalk.tab", name);
  } catch {
    // storage blocked: the tab just isn't remembered
  }
  if (name === "chat") {
    chat.checkHealth();
    chat.focus();
  } else {
    tabs.panel.classList.remove("updated");
    const focus = state.pendingFocus;
    state.pendingFocus = null;
    if (focus) requestAnimationFrame(() => focusSection(focus));
  }
}
for (const [key, tab] of Object.entries(tabs)) tab.addEventListener("click", () => showTab(key));
$(".tabs").addEventListener("keydown", (e) => {
  if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
  const next = tabs.panel.getAttribute("aria-selected") === "true" ? "chat" : "panel";
  showTab(next);
  tabs[next].focus();
});

/** What the user is looking at, sent with every question (kept small: it's part of the prompt). */
function mapContext() {
  const center = map.map.getCenter();
  const counts = {};
  for (const [target, result] of state.results) if (result.rows) counts[target] = overlapping(result.rows).length;
  return {
    layer: state.active,
    selected: state.selected
      ? { geo_type: state.selected.token, geoid: state.selected.geoid, name: state.selected.name } : null,
    overlay: state.view.overlay,
    weight: state.view.weight,
    mode: state.view.mode,
    overlap_counts: state.selected ? counts : undefined,
    view: { zoom: +map.map.getZoom().toFixed(1), center: [+center.lng.toFixed(3), +center.lat.toFixed(3)] },
  };
}

// ---- map actions from the assistant (checked by actions.js first) -----------------------------
function syncViewControls() {
  const weight = panel.querySelector('select[name="weight"]');
  if (weight) weight.value = state.view.weight;
  const mode = panel.querySelector(`input[name="mode"][value="${state.view.mode}"]`);
  if (mode) mode.checked = true;
}

function focusSection(target) {
  const section = panel.querySelector(`section[data-target="${target}"]`);
  if (!section) return;
  section.scrollIntoView({ block: "start", behavior: "smooth" });
  section.classList.add("flash");
  setTimeout(() => section.classList.remove("flash"), 1600);
}

/** The list changed while the Ask tab may be open: mark the Overlaps tab, scroll later if hidden. */
function panelChanged(focus) {
  if (focus) state.pendingFocus = focus;
  if (panel.hidden) {
    tabs.panel.classList.add("updated");
  } else if (state.pendingFocus) {
    focusSection(state.pendingFocus);
    state.pendingFocus = null;
  }
}

const ACTIONS = {
  async select_area({ geo_type, geoid }) {
    await select(geo_type, geoid, null, { fly: true });
    panelChanged();
  },
  async set_layer({ geo_type }) {
    await setActive(geo_type);
  },
  async show_overlaps({ target, weight }) {
    if (weight) state.view.weight = weight;
    syncViewControls();
    state.view.overlay = target;
    await drawOverlay(target);
    rerenderTargets();
    writeHash();
    panelChanged(target);
  },
  async focus_list({ target, expand }) {
    if (expand) {
      state.view.expanded.add(target);
      const result = state.results.get(target);
      if (result) renderTarget(panel, state.selected.token, target, result, state.view);
    }
    panelChanged(target);
  },
  async set_view({ weight, mode }) {
    if (weight) state.view.weight = weight;
    if (mode) state.view.mode = mode;
    syncViewControls();
    if (state.selected) rerenderTargets();
    if (state.view.overlay) await drawOverlay(state.view.overlay, { fit: false });
    writeHash();
    panelChanged();
  },
  async highlight({ geo_type, geoids }) {
    state.view.overlay = null;
    if (state.selected) rerenderTargets();
    await map.showOverlay(geo_type, new Map(geoids.map((id) => [id, 1])));
    writeHash();
  },
  async fit_map({ geo_type, geoids }) {
    await map.fitTo(geo_type, geoids);
  },
  async clear_selection() {
    clearSelection();
    panelChanged();
  },
  async show_result(args) {
    await showResult(args);
    panelChanged();
  },
};
const NEEDS_SELECTION = new Set(["show_overlaps", "focus_list"]);
let actionQueue = Promise.resolve();

/** Check, then run in arrival order (select_area finishes loading before show_overlaps draws). */
function runAction(action) {
  const run = async () => {
    const check = validateAction(action);
    if (!check.ok) return { status: "skipped", reason: check.reason };
    if (NEEDS_SELECTION.has(action.tool) && !state.selected) return { status: "skipped", reason: "no area is selected" };
    if (action.tool === "show_overlaps" && action.args.target === state.selected.token) {
      return { status: "skipped", reason: "that is the selected area's own geography" };
    }
    try {
      await ACTIONS[action.tool](action.args ?? {});
      return { status: "applied" };
    } catch (err) {
      return { status: "skipped", reason: err.message };
    }
  };
  const result = actionQueue.then(run);
  actionQueue = result.catch(() => {});
  return result;
}

const chat = initChat($("#chat"), { getContext: mapContext, onAction: runAction });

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
  try {
    applyBoundaries((await checkCatalog()).geographies);
  } catch (err) {
    console.warn("API catalog unavailable:", err.message);
  }
  renderLayerSelect();
  const params = new URLSearchParams(location.hash.slice(1));
  const geo = GEO[params.get("geo")]?.drawable ? params.get("geo") : "ZCTA";
  if (WEIGHTS.some((w) => w.token === params.get("w"))) state.view.weight = params.get("w");
  if (params.get("mode") === "reverse") state.view.mode = "reverse";
  if (GEO[params.get("show")]?.drawable) {
    state.view.overlay = params.get("show");
    state.fitOverlay = true;
  }
  let tab = "panel";
  try {
    tab = localStorage.getItem("crosswalk.tab") === "chat" ? "chat" : "panel";
  } catch {
    // storage blocked: start on the overlap list
  }
  if (tab === "chat") showTab("chat");
  await setActive(geo);
  if (params.get("id")) await select(geo, params.get("id"), null, { fly: !state.view.overlay });
}

start();
