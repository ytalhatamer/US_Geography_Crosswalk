# US_Geography_Crosswalk
Create an API to provide geographical crosswalks between US geographies

This project is to help people with their geospatial operations. When various neighborhood level variables are released they are released in census blockgroup, census tract, zip code, county, place, congressional district, school district level etc. But to be able to find proxy information in the variable in another geography we need to roll up or roll down utilizing a way of weighted averaging. This method requires us to find crosswalks between these geographies. 

https://mcdc.missouri.edu/applications/geocorr2022.html website provides these crosswalk files but they require downloading the crosswalk permutations from the website. 

1. Start with a automation script to downlaod the all permutation of the following geographies.
	1.1. Census Block group
	1.2. Census tract
	1.3. Zip Code Tabulation Area (ZIP/ZCTA)
	1.4. County
	1.5. Place / City/ town/ village / CDP
	1.6. Unified school district
	1.7. Elementary School district
	1.8. Secondary school district
	1.9. PUMA
	1.10. Core-based statistical area (CBSA)
	1.11. 119th Congress
	1.12. 120th Congress
	1.13. State legislative district - upper (2026)
	1.14. State legislative district - lower (2026)
2. Weighting variable can be one of the three
	2.1. Population (2020 census)
	2.2. Land area
	2.3. Housing Units
3. Make sure the following option is unticked. "Ignore census blocks with a value of 0 for the weighting variable"
4. Make sure to select all options from the first list that contains states titled: Select the state(s) (including DC and/or PR) to process:
5. Second the source and target geographies are permutations of geographies listed in number 1. 
6. Click run request 
7. when new page shows up download the created csv file that is located in the line: Delimited output file: geocorr2022_XXXXXX.csv
8. Download the file to crosswalks folder located here: /Users/ytamer/Documents/DataScience/US_Geography_Crosswalk
9. Make sure to rename the file name (SOURCE_GEOGRAPHY)_(TARGET_GEOGRAPHY)_(WEIGHTING_TYPE).csv

Make sure to check example screenshot I provided here: /Users/ytamer/Documents/DataScience/US_Geography_Crosswalk/Example screenshot for options.png  
Also make sure to validate your output with the Example File here: /Users/ytamer/Documents/DataScience/US_Geography_Crosswalk/crosswalks/CensusBlockGroup_CensusTract_Population_EXAMPLE.csv

Write the code and responsibly run it through the server and save the outputs to the crosswalks folder. 

Next steps:
- Preprocessing and combining by adding weighting type, input and output geoid/fips codes, weighting value
- Planning for most optimized database structure for this data
- Creating a plan for how to make the API as fast and optimized possible
---

## Implementation

**Status: v1.0.0** (2026-10-24): data pipeline, REST API, map app, MCP server and a local chat assistant.
See [CHANGELOG.md](CHANGELOG.md).

**Docs:**
- [ARCHITECTURE.md](ARCHITECTURE.md): system diagrams, data flow, schema, and the local chatbot.
- [docs/REST_EXAMPLES.md](docs/REST_EXAMPLES.md): every REST endpoint with curl, Python, pandas and JavaScript examples, caching and error codes.
- [docs/MCP_EXAMPLES.md](docs/MCP_EXAMPLES.md): using the MCP server from Claude Code, Claude Desktop, Python, or the local Qwen model.
- [docs/specs/local-chatbot.md](docs/specs/local-chatbot.md): the chat assistant's spec and success criteria; [evals/results.md](evals/results.md): its eval results.
- [docs/reviews/v1-code-review.md](docs/reviews/v1-code-review.md): the v1 code review and follow-ups.

### Setup
```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
```

### 1. Download crosswalks from Geocorr 2022
```bash
.venv/bin/python -m pipeline.download                 # all 546 files, 4 parallel workers
.venv/bin/python -m pipeline.download --workers 6     # max 6
.venv/bin/python -m pipeline.download --only CensusBlockGroup,CensusTract --weights Population
.venv/bin/python -m pipeline.download --dry-run       # list pending files
```
- 14 geographies × 13 targets × 3 weights = 546 files, saved as `crosswalks/{SOURCE}_{TARGET}_{WEIGHT}.csv`.
- All 52 states/DC/PR are selected and "Ignore census blocks with a value of 0" is unticked.
- The download can be resumed: files that already exist are skipped. Each request is recorded in `crosswalks/_manifest.jsonl` with its row count, sha256 and source URL.
- Retries use exponential backoff, and a circuit breaker pauses all workers when Geocorr keeps failing.
- Geocorr sends cp1252 text labelled as UTF-8. Files are re-encoded to UTF-8, which makes them byte-identical to the example file.

**Vintages.** Place/ZCTA/tract/block group/county are 2020; PUMA is 2022; CBSA is 2023; congressional districts are the 119th and 120th. School districts are **2020** (`sduni20`, `sdelem20`, `sdsec20`). Geocorr lists 2025 school districts, but those requests fail on their server (`ERROR: Variable SDUNI25 not found`, checked 2026-10-02). Once that's fixed, switching is a one-line change in `pipeline/registry.py`.

### 2. Build the store
```bash
.venv/bin/python -m pipeline.build_store                  # needs all 546 files
.venv/bin/python -m pipeline.build_store --allow-partial
```
This writes Hive-partitioned Parquet (zstd) to `data/crosswalk/weight=…/source_geo=…/target_geo=…/` and a `data/geographies.parquet` lookup table. Each row has:

| column | meaning |
|---|---|
| `source_geoid`, `target_geoid` | Full GEOIDs (e.g. tract `01001020100`, place `3000175`, CD `3001`). NULL means the area is in no source/target area, e.g. `[not in a ZCTA]` or `[not in any CBSA]`. |
| `weight_value` | Population / housing units / land sq. mi. in the source ∩ target intersection |
| `afact` | Share of the source's weight in the target, recomputed exactly as weight_value / Σ weight_value per source (see below). NULL when the source has zero total weight. |
| `afact_geocorr` | Geocorr's published afact (rounded to 4 decimals) |
| `afact_reverse` | Share of the target's weight that comes from the source (computed) |

**Why recompute afact?** Geocorr rounds afact to 4 decimals. When a large source splits into thousands of small pieces, the rounding adds up: LA County → block groups (land) sums to 0.904, and the NYC CBSA → block groups (population) sums to 1.096. The recomputed afact sums to exactly 1. Land area values are themselves rounded to 0.0001 sq mi, so for land sources smaller than 1 sq mi, and for unassigned sources, Geocorr's afact is kept.

The full build takes about 1 minute and peaks at about 9.5 GB of RAM. It turns 29.5M rows / 2.1 GB of CSV into 422 MB of Parquet.

The build fails if:
- any GEOID has the wrong length;
- any recomputed afact differs from Geocorr's by more than 0.0002;
- afact sums per source drift from 1 by more than 0.01;
- row counts differ from the download manifest.

### 3. Run the API
```bash
.venv/bin/uvicorn backend.main:app --workers 2
```

**Documentation** (all generated from the same OpenAPI spec, so they can't drift apart):
- **http://localhost:8000/reference**: the main API reference. It uses a two-panel layout in the style of Stripe and Twilio (rendered by [Scalar](https://scalar.com)), with a quickstart, a GEOID guide, real request/response examples, generated curl/Python/JS snippets and a "Test Request" button.
- **http://localhost:8000/errors**: every error code, with a direct anchor for each (e.g. `/errors#INVALID_GEOID`).
- **/docs** (Swagger UI), **/redoc** and **/openapi.json** for tooling.
Environment variables: `CROSSWALK_DATA_DIR` (default `./data`), `CROSSWALK_CORS_ORIGINS` (comma-separated), `DUCKDB_THREADS`, `DUCKDB_MEMORY_LIMIT` (default `2GB`).

| Endpoint | Purpose |
|---|---|
| `GET /api/v1/geographies` | Geography types, weights, loaded pair count |
| `GET /api/v1/geographies/{type}?q=&state=&limit=&offset=` | Search GEOIDs by prefix or name |
| `GET /api/v1/geoids/{geoid}` | Which geography types use this code (e.g. `01001` = County *and* ZCTA) |
| `GET /api/v1/crosswalk/{source}/{target}?ids=a,b&weight=Population` | Crosswalk rows for up to 1000 source GEOIDs |
| `POST /api/v1/crosswalk/{source}/{target}` `{"ids": [...], "weight": "..."}` | Same, up to 50,000 ids |
| `GET /api/v1/crosswalk/{source}/{target}/export?format=csv\|parquet&state=01` | Whole pair (or one state), streamed |

**County vs ZCTA codes.** Both are 5 digits, and 1,506 codes are both, e.g. `01001` is Autauga County, AL **and** ZCTA 01001 in Agawam, MA. The geography in the URL decides which one is meant, and the API never mixes them: names, joins and state filters are all scoped to the geography type. IDs with the wrong number of digits are rejected with `INVALID_GEOID`; `GET /api/v1/geoids/{geoid}` shows every meaning of a code.

**Errors** are [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem details (`application/problem+json`) with a stable `code` to branch on:
```json
{"type": "/errors#PAIR_NOT_AVAILABLE", "title": "Crosswalk not available", "status": 404,
 "code": "PAIR_NOT_AVAILABLE", "detail": "No LandArea crosswalk for ZCTA -> CBSA.",
 "instance": "/api/v1/crosswalk/ZCTA/CBSA"}
```
The codes are `VALIDATION_ERROR` (422), `INVALID_GEOID` (422), `EMPTY_IDS` (400), `TOO_MANY_IDS` (400), `SAME_GEOGRAPHY` (400), `STATE_FILTER_UNSUPPORTED` (400), `PAIR_NOT_AVAILABLE` (404), `NOT_FOUND` (404), `METHOD_NOT_ALLOWED` (405) and `INTERNAL_ERROR` (500). See `/errors` for when each one happens.

**Export notes**
- `state` keeps the pieces located in that state. For a ZCTA or CBSA source, the filter applies to the target's GEOID. A ZCTA crossing a state line then shows only its in-state pieces, and its afact is still its share of the whole ZCTA. Pairs where neither side has a state code (e.g. ZCTA → CBSA) return 400.
- An empty result still returns the CSV header (or an empty Parquet file with the full schema).
- Areas outside every source/target have an empty GEOID and are named `[not in any ZCTA]`, `[not in any CBSA]`, etc.
| `POST /api/v1/apportion` | Move values from source to target areas (below) |

```bash
curl -X POST localhost:8000/api/v1/apportion -H 'Content-Type: application/json' -d '{
  "source": "CensusTract", "target": "ZCTA", "weight": "Population", "method": "sum",
  "values": {"01001020100": 100, "01001020200": 50}}'
```
- `sum` is for counts: Σ value × afact. It also returns the `unassigned_value` that falls outside every target, and the `zero_weight` sources whose value can't be distributed.
- `mean` is for rates and medians: an average weighted by intersection weight.

**Performance:** measured on a laptop over HTTP against block group → ZCTA (350k rows):

| Request | p95 |
|---|---|
| 1-id lookup | 7 ms |
| 50-id lookup | 9 ms |
| 5,000-id lookup | 63 ms |
| 5,000-id apportion | 40 ms |
| full Parquet export | 0.2 s |

At 16 concurrent clients it sustained about 210 req/s. Lookups only read one pair's partition. GETs are cacheable, with an ETag tied to the store build.

### 4. Map app
An interactive map served by the API at **http://localhost:8000/**. It opens on ZIP codes (ZCTAs), and the **Map layer** menu switches to any other geography.
- **Click an area** to see every geography it overlaps. Each overlapping area shows its **Population %, Housing %** and **Land %** (afact), or the other area's share via the "Percentages show" toggle.
- **Show on map** draws a geography's overlapping areas, shaded by the chosen weight.
- **Search** finds areas by name or GEOID.
- **The URL** keeps the state, e.g. `/#geo=ZCTA&id=36067&show=County`.
- **County/ZCTA codes:** when a code is both, e.g. `01001`, the panel says so.

Boundaries are Census cartographic boundary files, built into vector tiles once (about 15 minutes, 588 MB):
```bash
brew install tippecanoe
.venv/bin/pip install -r frontend/tools/requirements.txt
.venv/bin/python frontend/tools/build_tiles.py      # or a few layers: ... build_tiles.py ZCTA County
```
- **Output:** `frontend/tiles/{Geography}.pmtiles` plus a bounding-box index. The build fails if any layer's GEOIDs match the API's less than 99% (all are 99.3–100%).
- **County, tract and block group use 2022 files**, because Geocorr codes Connecticut by its 2022 planning regions.
- **CD120, SLDU and SLDL follow the legal boundaries into water:** their tiles come from TIGER/Line 2026 (Census has no 2026 cartographic files yet), so unlike the other layers they are not clipped to the shoreline and extend into lakes and the sea.
- **Which layers can be drawn** comes from `has_boundaries` in `GET /api/v1/geographies`: true when `frontend/tiles/{token}.pmtiles` exists (folder: `CROSSWALK_TILES_DIR`). Layers without tiles are listed in the overlap list but not drawn.
- **No build step for the app itself:** it's plain ES modules (MapLibre GL 6, PMTiles), served from `frontend/` as static files.

### 5. MCP server (for AI agents)
`mcp_server/` makes the API usable by AI agents such as Claude Code, Claude Desktop or any other MCP client. It's a separate process that calls the REST API, so the backend is unchanged.
```bash
.venv/bin/pip install -r requirements-agents.txt
.venv/bin/uvicorn backend.main:app                 # the API must be running
.venv/bin/python -m mcp_server.server              # stdio (what Claude Code / Desktop launch)
.venv/bin/python -m mcp_server.server --http       # Streamable HTTP at http://127.0.0.1:8765/mcp
```
- **Claude Code** picks the server up automatically from the project's `.mcp.json`.
- **Claude Desktop:** add the same command under `mcpServers` in `claude_desktop_config.json`, using absolute paths for `command` and `cwd`.

| Tool | Use it to |
|---|---|
| `find_geography` | Turn a name or code into an area. Codes that exist in several geographies (e.g. `01001`, County *and* ZCTA) come back marked `ambiguous`; a missing leading zero is restored |
| `get_overlaps` | "What does ZIP 60614 overlap?": every other geography with population, housing and land shares |
| `crosswalk` / `apportion` | Raw rows for many IDs / move values (sum for counts, mean for rates and medians) |
| `inspect_csv` | Before a rollup: find the ID column and its geography (match rate, dropped zeros, ambiguity), and suggest sum/mean per column with a reason |
| `apportion_csv` | Roll a CSV to another geography and write a new CSV. Reports totals and a conservation check, plus unmatched and zero-weight IDs |

Also available:
- **Resources:** `crosswalk://guide` and `crosswalk://errors`.
- **Prompts:** `rollup_csv` (walks the agent through inspect → confirm with you → apportion) and `explain_area`.
- **Errors:** they reach the agent with the API's error codes (e.g. `INVALID_GEOID: … invalid_ids=['1001']`), so it can correct itself.

**File access:** the file tools only touch files under `CROSSWALK_FILES_DIR` (default: the folder the server starts in), and they are **disabled in HTTP mode**. HTTP mode has no authentication yet, so don't expose it publicly.

Examples for Claude Code, Claude Desktop, the MCP Inspector and Python (`examples/mcp_demo.py`) are in [docs/MCP_EXAMPLES.md](docs/MCP_EXAMPLES.md).

**Example result:** rolling 1,185 Massachusetts and Alabama ZIPs (536 with dropped leading zeros) up to counties gives 82 counties and conserves the 12,028,070 total population exactly.

### 6. Chat assistant (local)
An **Ask** tab in the map app answers questions with a local model (Qwen3.6-27B, 4-bit, on MLX): numbers come
from the crosswalk tools, explanations from the project docs, and it can drive the map and the overlap list.
Nothing leaves this machine. Needs Apple Silicon with about 20 GB free memory and `.venv-llm`
(see [docs/specs/local-chatbot.md](docs/specs/local-chatbot.md)).

```bash
scripts/start_all.sh     # API :8000, model server :8080, chat service :8001; waits until warmed up
scripts/stop_all.sh      # stops all three
```

What it does:
- answers data questions with exact numbers from the API, and asks when a code is ambiguous (County 01001 or ZCTA 01001);
- explains concepts from the project docs, with sources listed under the answer;
- shows results on the map and in the overlap list (a "Let the assistant control the map" toggle turns this into suggestions), with a Result table and CSV for answers about many areas;
- answers anything outside the data, docs and app with one fixed out-of-scope message.

Logs go to `logs/`. Evals: `caffeinate -i .venv-llm/bin/python -m evals.run` (47 cases, ~12 min; results in
[evals/results.md](evals/results.md)). Design: [ARCHITECTURE.md §9](ARCHITECTURE.md).

### Tests
```bash
node --test "frontend/tests/*.test.mjs"     # map app logic
.venv/bin/python -m pytest                  # API, pipeline and MCP server (120 tests)
.venv/bin/python -m pytest -m integration   # only the checks against the real data/ store
```
Unit and API tests run on a small fixture store built by the real pipeline. Integration tests run against `data/` and are skipped when it hasn't been built. They check, among other things, that every documented example works.
