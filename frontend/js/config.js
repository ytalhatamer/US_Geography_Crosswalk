// Geographies and weights shown by the map. Tokens match the API (checked at start-up against
// GET /api/v1/geographies); tiles come from frontend/tools/build_tiles.py.

export const API = "/api/v1";
export const TILES = "/static/tiles";
// The chat service (agent_service) runs beside the API on :8001, on the same host name so its
// CORS list (127.0.0.1:8000, localhost:8000) matches. Node tests have no `location`.
export const CHAT = globalThis.location ? `${location.protocol}//${location.hostname}:8001` : "http://127.0.0.1:8001";
export const BASEMAP = "https://tiles.openfreemap.org/styles/positron";
export const HOME_BOUNDS = [[-125, 24.3], [-66.9, 49.5]]; // lower 48

/** order = display order; digits = GEOID length; pattern = GEOID regex when codes may contain
 *  letters; minZoom = below this the layer has no tiles; drawable = has boundaries (default true,
 *  then set from the API's has_boundaries at start-up, see applyBoundaries). */
export const GEOGRAPHIES = [
  { token: "ZCTA", digits: 5, label: "ZIP Code (ZCTA)", short: "ZIP", color: "#2563eb", minZoom: 3 },
  { token: "County", digits: 5, label: "County", short: "County", color: "#7c3aed", minZoom: 3 },
  { token: "CensusTract", digits: 11, label: "Census tract", short: "Tract", color: "#0891b2", minZoom: 6 },
  { token: "CensusBlockGroup", digits: 12, label: "Census block group", short: "Block group", color: "#0d9488", minZoom: 8 },
  { token: "Place", digits: 7, label: "Place (city, town, CDP)", short: "Place", color: "#ea580c", minZoom: 3 },
  { token: "UnifiedSchoolDistrict", digits: 7, label: "Unified school district", short: "Unified SD", color: "#16a34a", minZoom: 3 },
  { token: "ElementarySchoolDistrict", digits: 7, label: "Elementary school district", short: "Elementary SD", color: "#65a30d", minZoom: 3 },
  { token: "SecondarySchoolDistrict", digits: 7, label: "Secondary school district", short: "Secondary SD", color: "#4d7c0f", minZoom: 3 },
  { token: "PUMA", digits: 7, label: "PUMA", short: "PUMA", color: "#db2777", minZoom: 3 },
  { token: "CBSA", digits: 5, label: "Metro / micro area (CBSA)", short: "CBSA", color: "#b45309", minZoom: 3 },
  { token: "CD119", digits: 4, label: "Congressional district (119th)", short: "CD 119", color: "#dc2626", minZoom: 3 },
  { token: "CD120", digits: 4, label: "Congressional district (120th)", short: "CD 120", color: "#991b1b", minZoom: 3 },
  { token: "SLDU", digits: 5, pattern: "\\d{2}[0-9A-Z-]{3}", label: "State legislative district – upper (2026)",
    short: "SLD upper", color: "#9333ea", minZoom: 3 },
  { token: "SLDL", digits: 5, pattern: "\\d{2}[0-9A-Z-]{3}", label: "State legislative district – lower (2026)",
    short: "SLD lower", color: "#c026d3", minZoom: 3 },
].map((g) => ({ drawable: true, note: "No map tiles for this geography yet; listed only.", ...g }));

export const GEO = Object.fromEntries(GEOGRAPHIES.map((g) => [g.token, g]));

/** Use the API's has_boundaries (GET /api/v1/geographies) for each known geography; an API
 *  without the field leaves the defaults above. */
export function applyBoundaries(apiGeographies) {
  for (const g of apiGeographies ?? []) {
    if (GEO[g.token] && typeof g.has_boundaries === "boolean") GEO[g.token].drawable = g.has_boundaries;
  }
}

export const WEIGHTS = [
  { token: "Population", label: "Population", short: "Pop." },
  { token: "HousingUnits", label: "Housing units", short: "Housing" },
  { token: "LandArea", label: "Land area", short: "Land" },
];
