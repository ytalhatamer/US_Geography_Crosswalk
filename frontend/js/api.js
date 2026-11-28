// Thin client for the crosswalk API (/api/v1). Errors are RFC 9457 problem details.
import { API, GEOGRAPHIES, WEIGHTS } from "./config.js";

export class ApiError extends Error {
  constructor(status, code, detail) {
    super(detail);
    this.status = status;
    this.code = code;
  }
}

const cache = new Map(); // url -> Promise<json>; data is immutable per build

export function getJSON(url) {
  if (!cache.has(url)) {
    const request = fetch(url).then(async (res) => {
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new ApiError(res.status, body.code ?? "HTTP_ERROR", body.detail ?? res.statusText);
      return body;
    });
    request.catch(() => cache.delete(url)); // retry failures next time
    cache.set(url, request);
  }
  return cache.get(url);
}

/** POST JSON (not cached: used for one-off queries such as the assistant's show_result). */
export async function postJSON(url, body) {
  const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const json = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, json.code ?? "HTTP_ERROR", json.detail ?? res.statusText);
  return json;
}

const qs = (params) => new URLSearchParams(params).toString();

export const catalog = () => getJSON(`${API}/geographies`);

export const searchGeographies = (geoType, q, limit = 8) =>
  getJSON(`${API}/geographies/${geoType}?${qs({ q, limit })}`);

export const resolveGeoid = (geoid) => getJSON(`${API}/geoids/${encodeURIComponent(geoid)}`);

export const lookup = (source, target, id, weight) =>
  getJSON(`${API}/crosswalk/${source}/${target}?${qs({ ids: id, weight })}`);

/**
 * Everything the panel needs for one clicked area: for every other geography, the lookup rows
 * for each weight. Each target settles independently so one failure doesn't block the rest.
 * @returns {Promise<Array<{target: string, byWeight?: Record<string, object[]>, error?: ApiError}>>}
 */
export function overlapsFor(source, id, onTarget = () => {}) {
  const targets = GEOGRAPHIES.filter((g) => g.token !== source).map((g) => g.token);
  return Promise.all(targets.map(async (target) => {
    let result;
    try {
      const responses = await Promise.all(WEIGHTS.map((w) => lookup(source, target, id, w.token)));
      result = { target, byWeight: Object.fromEntries(WEIGHTS.map((w, i) => [w.token, responses[i].rows])) };
    } catch (error) {
      result = { target, error };
    }
    onTarget(result);
    return result;
  }));
}

/** Warn (console only) if the API and config.js disagree on geographies or weights. */
export async function checkCatalog() {
  const api = await catalog();
  const missing = GEOGRAPHIES.map((g) => g.token).filter((t) => !api.geographies.some((g) => g.token === t));
  const weights = WEIGHTS.map((w) => w.token).filter((t) => !api.weights.some((w) => w.token === t));
  if (missing.length || weights.length) console.warn("config.js out of sync with API", { missing, weights });
  return api;
}
