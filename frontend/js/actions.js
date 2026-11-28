// Map actions from the assistant (ARCHITECTURE.md section 9.3), checked before anything runs.
// Pure: validation and labels only; main.js maps valid actions onto the app's own functions.
import { GEO, WEIGHTS } from "./config.js";

export const MAX_IDS = 500;
const MODES = ["afact", "reverse"];
const label = (token) => GEO[token]?.label ?? token;
const areas = (token, n) => `${n} ${label(token)} area${n === 1 ? "" : "s"}`;

/** Every action needs a known geography; these also need map boundaries. */
const GEO_ARGS = {
  select_area: ["geo_type"], set_layer: ["geo_type"], show_overlaps: ["target"], focus_list: ["target"],
  highlight: ["geo_type"], fit_map: ["geo_type"], set_view: [], clear_selection: [], show_result: [],
};
const NEEDS_BOUNDARIES = new Set(["select_area", "set_layer", "show_overlaps", "highlight", "fit_map"]);

function geoidProblem(token, geoid) {
  const { digits, pattern } = GEO[token];
  return typeof geoid === "string" && new RegExp(`^(?:${pattern ?? `\\d{${digits}}`})$`).test(geoid)
    ? null : `${JSON.stringify(geoid)} is not a ${digits}-${pattern ? "character" : "digit"} ${label(token)} GEOID`;
}

/** show_result: a crosswalk (ids) or apportion (values) query the browser will run. */
function resultProblem({ kind, source, target, ids, values, method }) {
  if (kind !== "crosswalk" && kind !== "apportion") return "kind must be crosswalk or apportion";
  for (const token of [source, target]) if (!GEO[token]) return `unknown geography ${JSON.stringify(token)}`;
  if (source === target) return "source and target must differ";
  let keys;
  if (kind === "crosswalk") {
    if (!Array.isArray(ids) || !ids.length || ids.length > MAX_IDS) return `crosswalk needs 1 to ${MAX_IDS} ids`;
    keys = ids;
  } else {
    if (!values || typeof values !== "object" || Array.isArray(values)) return "apportion needs values";
    keys = Object.keys(values);
    if (!keys.length || keys.length > MAX_IDS) return `apportion needs 1 to ${MAX_IDS} values`;
    if (Object.values(values).some((v) => typeof v !== "number" || !Number.isFinite(v))) return "every value must be a number";
  }
  for (const id of keys) {
    const problem = geoidProblem(source, id);
    if (problem) return problem;
  }
  if (method !== undefined && method !== "sum" && method !== "mean") return "method must be sum or mean";
  return null;
}

/** {ok: true} or {ok: false, reason}. */
export function validateAction({ tool, args } = {}) {
  if (!(tool in GEO_ARGS)) return { ok: false, reason: `unknown map action ${JSON.stringify(tool)}` };
  args ??= {};
  if (tool === "show_result") {
    const problem = resultProblem(args);
    if (problem) return { ok: false, reason: problem };
  }
  for (const key of GEO_ARGS[tool]) {
    const token = args[key];
    if (!GEO[token]) return { ok: false, reason: `unknown geography ${JSON.stringify(token)}` };
    if (NEEDS_BOUNDARIES.has(tool) && !GEO[token].drawable) {
      return { ok: false, reason: `${label(token)} has no map boundaries yet` };
    }
  }
  if (tool === "select_area") {
    const problem = geoidProblem(args.geo_type, args.geoid);
    if (problem) return { ok: false, reason: problem };
  }
  if (tool === "highlight" || tool === "fit_map") {
    const ids = args.geoids;
    if (!Array.isArray(ids) || !ids.length) return { ok: false, reason: "no GEOIDs given" };
    if (ids.length > MAX_IDS) return { ok: false, reason: `more than ${MAX_IDS} areas` };
    for (const id of ids) {
      const problem = geoidProblem(args.geo_type, id);
      if (problem) return { ok: false, reason: problem };
    }
  }
  if (args.weight !== undefined && !WEIGHTS.some((w) => w.token === args.weight)) {
    return { ok: false, reason: `unknown weight ${JSON.stringify(args.weight)}` };
  }
  if (args.mode !== undefined && !MODES.includes(args.mode)) {
    return { ok: false, reason: `unknown mode ${JSON.stringify(args.mode)}` };
  }
  if (args.expand !== undefined && typeof args.expand !== "boolean") return { ok: false, reason: "expand must be true or false" };
  if (tool === "set_view" && args.weight === undefined && args.mode === undefined) {
    return { ok: false, reason: "nothing to change" };
  }
  return { ok: true };
}

const IMPERATIVE = { Selected: "Select", Switched: "Switch", Showed: "Show", Opened: "Open", Expanded: "Expand",
  Changed: "Change", Highlighted: "Highlight", Zoomed: "Zoom", Cleared: "Clear" };

/**
 * "Showed the overlapping Census tract areas on the map", for the list of map actions under an
 * answer; with {suggestion: true} it reads as a button: "Show the overlapping …".
 */
export function describeAction(action = {}, { suggestion = false } = {}) {
  const text = pastTense(action);
  if (!suggestion) return text;
  const [verb, ...rest] = text.split(" ");
  return [IMPERATIVE[verb] ?? verb, ...rest].join(" ");
}

function pastTense({ tool, args = {} }) {
  switch (tool) {
    case "select_area": return `Selected ${label(args.geo_type)} ${args.geoid}`;
    case "set_layer": return `Switched the map layer to ${label(args.geo_type)}`;
    case "show_overlaps": return `Showed the overlapping ${label(args.target)} areas on the map`;
    case "focus_list": return `${args.expand ? "Expanded" : "Opened"} the ${label(args.target)} list`;
    case "set_view": return `Changed the view (${[args.weight, args.mode === "reverse" ? "share of the other area"
      : args.mode === "afact" ? "share of the selected area" : null].filter(Boolean).join(", ")})`;
    case "highlight": return `Highlighted ${areas(args.geo_type, args.geoids?.length ?? 0)}`;
    case "fit_map": return `Zoomed to ${areas(args.geo_type, args.geoids?.length ?? 0)}`;
    case "clear_selection": return "Cleared the selection";
    case "show_result": return `Showed the result: ${args.kind === "apportion" ? Object.keys(args.values ?? {}).length
      : args.ids?.length ?? 0} ${label(args.source)} → ${label(args.target)}`;
    default: return `Map action ${tool}`;
  }
}
