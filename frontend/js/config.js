// Geographies and weights shown by the map. Tokens match the API (checked at start-up against
// GET /api/v1/geographies); tiles come from frontend/tools/build_tiles.py.

export const API = "/api/v1";
export const TILES = "/static/tiles";
export const BASEMAP = "https://tiles.openfreemap.org/styles/positron";
export const HOME_BOUNDS = [[-125, 24.3], [-66.9, 49.5]]; // lower 48

/** order = display order; minZoom = below this the layer has no tiles; drawable = has boundaries. */
export const GEOGRAPHIES = [
  { token: "ZCTA", label: "ZIP Code (ZCTA)", short: "ZIP", color: "#2563eb", minZoom: 3 },
  { token: "County", label: "County", short: "County", color: "#7c3aed", minZoom: 3 },
  { token: "CensusTract", label: "Census tract", short: "Tract", color: "#0891b2", minZoom: 6 },
  { token: "CensusBlockGroup", label: "Census block group", short: "Block group", color: "#0d9488", minZoom: 8 },
  { token: "Place", label: "Place (city, town, CDP)", short: "Place", color: "#ea580c", minZoom: 3 },
  { token: "UnifiedSchoolDistrict", label: "Unified school district", short: "Unified SD", color: "#16a34a", minZoom: 3 },
  { token: "ElementarySchoolDistrict", label: "Elementary school district", short: "Elementary SD", color: "#65a30d", minZoom: 3 },
  { token: "SecondarySchoolDistrict", label: "Secondary school district", short: "Secondary SD", color: "#4d7c0f", minZoom: 3 },
  { token: "PUMA", label: "PUMA", short: "PUMA", color: "#db2777", minZoom: 3 },
  { token: "CBSA", label: "Metro / micro area (CBSA)", short: "CBSA", color: "#b45309", minZoom: 3 },
  { token: "CD119", label: "Congressional district (119th)", short: "CD 119", color: "#dc2626", minZoom: 3 },
  { token: "CD120", label: "Congressional district (120th)", short: "CD 120", color: "#991b1b", minZoom: 3,
    drawable: false, note: "Census has not published 120th Congress boundaries yet; listed only." },
].map((g) => ({ drawable: true, ...g }));

export const GEO = Object.fromEntries(GEOGRAPHIES.map((g) => [g.token, g]));

export const WEIGHTS = [
  { token: "Population", label: "Population", short: "Pop." },
  { token: "HousingUnits", label: "Housing units", short: "Housing" },
  { token: "LandArea", label: "Land area", short: "Land" },
];
