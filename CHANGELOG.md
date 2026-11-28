# Changelog

## Unreleased

**Data and API**
- State legislative districts, 2026: `SLDU` (upper) and `SLDL` (lower), Geocorr `sldu26`/`sldl26`. 14 geographies,
  546 crosswalks (150 new files). Their codes can contain letters (VT `50A-1`), so GEOID checks use a per-geography
  pattern from the registry and SLD codes are matched case-insensitively.
- Census "no district" codes are unassigned: `ZZZ` for SLDs and `ZZ` for CD119/CD120 (water-only areas in CT, IL,
  NH, all zero weight). The six `CT/IL/NH-ZZ` pseudo-districts are gone.
- `GET /api/v1/geographies` reports `has_boundaries` per geography (a map tile file exists).
- The Geocorr downloader verifies TLS with the OS trust store (`truststore`): Geocorr's certificate chain changed
  on 2026-10-29 to a root certifi does not include.

**Map**
- CD120, SLDU and SLDL are drawn, from TIGER/Line 2026 per-state files (not clipped to the shoreline). Drawable
  layers follow the API's `has_boundaries`.

## v1.0.0 (2026-10-24)

First complete version.

**Data and API**
- `pipeline/`: downloads Geocorr 2022 crosswalks for 12 US geographies (12 × 11 pairs × 3 weights) and builds a
  DuckDB/Parquet store with exact afact (recomputed from weights).
- `backend/`: FastAPI REST API (`/api/v1`): lookups for one or many IDs, apportion (sum/mean), exports
  (CSV/Parquet), GEOID search and validation, RFC 9457 errors with stable codes, interactive docs at `/reference`.

**Map app** (`frontend/`)
- MapLibre map with vector tiles for 11 geographies; click an area to see everything it overlaps, with
  population, housing and land shares; overlay any geography; deep links; CSV download per list section.

**MCP server** (`mcp_server/`)
- Tools for AI agents: find_geography, get_overlaps, crosswalk, apportion, list_geographies, and CSV
  inspect/apportion (stdio only).

**Local chat assistant** (`agent_service/`, `rag/`, `evals/`, `scripts/`)
- An Ask tab in the map, answered by Qwen3.6-27B (4-bit, MLX) running locally; nothing leaves the machine.
- Numbers come from the MCP tools; concepts come from the project docs (hybrid search over 224
  passages, with citations); one fixed message for out-of-scope questions.
- The assistant can drive the map and the overlap list (map actions checked in the service and the browser, a
  map-control toggle) and shows results for many areas as a table with CSV.
- `scripts/start_all.sh` / `stop_all.sh`; tool calls stream as text so a first step shows in ~1 s.
- Evals: 47 cases against live API ground truth; final run 46/47 (see `evals/results.md`).

**Known limitations**
- Eval misses vary from run to run (the model sometimes reads a typed ZIP as an ambiguous bare code); see the
  follow-ups in `docs/reviews/v1-code-review.md`.
- 120th Congress districts are listed but not drawn (no published boundaries yet).
- The chat serves one user at a time (single local model).
