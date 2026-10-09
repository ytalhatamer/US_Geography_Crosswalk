# Architecture

US Geography Crosswalk turns Geocorr 2022's per-pair downloads into a single fast store of weighted crosswalks between 12 US geographies. It serves them through:
- a REST API;
- an interactive map;
- an MCP server for AI agents.

A local LLM chatbot is **planned** (dashed in the diagrams).

| Part | Where | Status |
|---|---|---|
| Data pipeline (download + build) | `pipeline/` | Built, **frozen** |
| REST API + docs pages | `backend/` | Built, **frozen** |
| Map app + tile builder | `frontend/` | Built |
| MCP server + agent toolkit | `mcp_server/` | Built |
| Local Qwen RAG chatbot | `agent_service/`, `rag/`, `frontend/js/chat.js` | Planned |

## 1. System overview

```mermaid
flowchart LR
  subgraph offline["Offline builds (run once / on new data)"]
    geocorr[("Geocorr 2022<br/>mcdc.missouri.edu")] --> dl["pipeline/download.py"]
    dl --> csvs[("crosswalks/*.csv<br/>396 files")]
    csvs --> bs["pipeline/build_store.py"]
    census[("Census boundary files")] --> bt["frontend/tools/build_tiles.py"]
  end

  subgraph storage["Local storage"]
    store[("data/<br/>Parquet store")]
    tiles[("frontend/tiles/<br/>PMTiles + bbox")]
  end
  bs --> store
  bt --> tiles

  subgraph app["FastAPI app :8000 (backend/main.py)"]
    rest["REST /api/v1"]
    static["/static (app + tiles)"]
    docs["/reference /docs /errors"]
  end
  store --> rest
  tiles --> static

  browser["Browser: map app"] --> rest
  browser --> static
  browser --> docs

  mcp["MCP server<br/>mcp_server/"] --> rest
  clients["Claude Code / Desktop<br/>other MCP clients"] --> mcp

  subgraph planned["Planned: local chatbot"]
    chat["agent_service :8001"]
    llm["mlx_lm.server :8080<br/>Qwen3.6-27B 4-bit"]
    rag[("RAG index<br/>data/rag/")]
  end
  browser -.-> chat
  chat -.-> llm
  chat -.-> rag
  chat -.-> mcp

  classDef plannedNode stroke-dasharray: 5 5,fill:#f6f6f6,color:#555
  class chat,llm,rag plannedNode
```

**The rules the design follows:**
- **The REST API is the single source of truth.** The map, the MCP server and the planned chatbot all go through it. None of them reads the Parquet store directly.
- **The backend is frozen.** New features live in separate processes or in the frontend.
- **Numbers come from the API; knowledge comes from documents.** An agent never guesses a share.

## 2. Repository layout

```mermaid
flowchart TB
  root["US_Geography_Crosswalk/"]
  root --> pipeline["pipeline/<br/>registry.py · download.py · build_store.py · tests/"]
  root --> backend["backend/<br/>main.py · database.py · schemas.py · errors.py · docs.py"]
  backend --> api["api/endpoints.py"]
  backend --> svc["services/crosswalk_service.py"]
  backend --> btests["tests/ (API, export, errors, docs, county-vs-ZCTA, real data)"]
  root --> frontend["frontend/<br/>index.html · style.css"]
  frontend --> fjs["js/ config · api · map · panel · crosswalk · main"]
  frontend --> ftools["tools/build_tiles.py"]
  frontend --> ftests["tests/crosswalk.test.mjs"]
  root --> mcpdir["mcp_server/<br/>toolkit.py · detect.py · server.py · tests/"]
  root --> docsdir["docs/MCP_EXAMPLES.md · examples/mcp_demo.py"]
  root --> gen["Generated, gitignored:<br/>crosswalks/*.csv · data/ · frontend/tiles/ · frontend/tools/.cache/"]
  root --> cfg[".mcp.json · pytest.ini · requirements-agents.txt"]

  classDef generated fill:#fff8c5,stroke:#b8a000
  class gen generated
```

`pipeline/registry.py` defines the geographies, their GEOID formats and the weights. The downloader, the store builder, the API's enums, the MCP tools' enums and the tile match check all import it, so these definitions exist in exactly one place.

## 3. Data pipeline

```mermaid
flowchart LR
  A[("Geocorr 2022 form<br/>GET /cgi-bin/broker")] -->|"12 x 11 pairs x 3 weights<br/>= 396 requests, 4-6 workers"| B["download.py"]
  B -->|"retry + circuit breaker<br/>cp1252 to UTF-8"| C[("crosswalks/SRC_TGT_WEIGHT.csv<br/>+ _manifest.jsonl")]
  C --> D["build_store.py"]
  D -->|"build GEOIDs<br/>exact afact = w / sum w<br/>afact_reverse"| E{"validation"}
  E -->|"GEOID lengths, afact vs Geocorr,<br/>sums = 1, row counts = manifest"| F[("data/crosswalk/<br/>weight=W/source_geo=S/target_geo=T/*.parquet")]
  D --> G[("data/geographies.parquet<br/>geo_type, geoid, name, state_fips")]
  E -.->|"any check fails"| X["build stops,<br/>nothing written"]
```

- **Scale:** 29.5M rows; 2.1 GB of CSV becomes 422 MB of Parquet.
- **Exact afact:** Geocorr rounds afact to 4 decimals, which loses up to ~10% on large areas (LA County → block groups summed to 0.904). The build recomputes it exactly and keeps Geocorr's value as `afact_geocorr`.

## 4. Map tile pipeline

```mermaid
flowchart LR
  A[("Census cartographic boundaries<br/>2020 ZCTA, place, school districts, PUMA<br/>2022 county, tract, block group<br/>2023 CBSA, 2025 CD119")] --> B["build_tiles.py"]
  B -->|"reproject to WGS84<br/>drop island areas<br/>geoid + name only"| C["tippecanoe"]
  C --> D[("frontend/tiles/Token.pmtiles<br/>layer: areas")]
  B --> E[("frontend/tiles/bbox/Token.json<br/>geoid to bounds")]
  B --> F{"GEOID match vs API<br/>at least 99% both ways"}
  F -->|"below 99%"| G["build fails"]
```

- **Connecticut uses the 2022 files** because Geocorr codes it by its 2022 planning regions.
- **CD120 has no published boundaries**, so it's listed in the app but not drawn.

## 5. Data schema

```mermaid
erDiagram
  GEOGRAPHIES ||--o{ CROSSWALK : "source (geo_type, geoid)"
  GEOGRAPHIES ||--o{ CROSSWALK : "target (geo_type, geoid)"
  GEOGRAPHIES ||--o| TILE_FEATURE : "same geoid in Token.pmtiles"

  GEOGRAPHIES {
    string geo_type PK "ZCTA, County, CensusTract, ..."
    string geoid PK "digits; unique only within geo_type"
    string name
    string state_fips "null for ZCTA and CBSA"
  }
  CROSSWALK {
    string weight "partition: Population, HousingUnits, LandArea"
    string source_geo "partition"
    string target_geo "partition"
    string source_geoid "null = not in any source area"
    string target_geoid "null = not in any target area"
    double weight_value "people, housing units or sq mi in the overlap"
    double afact "share of the source in the target (exact)"
    double afact_geocorr "Geocorr's 4-decimal value"
    double afact_reverse "share of the target from the source"
  }
  TILE_FEATURE {
    string geoid "feature id (promoteId)"
    string name "hover label"
  }
```

**Codes are only unique within a geography type.** For example, `01001` is County Autauga AL *and* ZCTA Agawam MA, and 1,506 codes are both. Every join therefore uses `(geo_type, geoid)`, never `geoid` alone. Tests in `backend/tests/test_geoid_namespaces.py` lock this in.

## 6. API request lifecycle

```mermaid
sequenceDiagram
  autonumber
  participant C as Client
  participant M as Middleware
  participant E as endpoints.py
  participant S as crosswalk_service.py
  participant D as DuckDB (Parquet)

  C->>M: GET /api/v1/crosswalk/ZCTA/County?ids=36067
  M->>M: If-None-Match equals build ETag?
  alt cached copy is current
    M-->>C: 304 Not Modified
  else
    M->>E: request
    E->>E: validate enums, ids, limits
    E->>S: lookup(...)
    S->>S: clean_ids: digit count for the source type
    S->>D: read_parquet(pair partition) JOIN ids JOIN geographies
    D-->>S: rows
    S-->>E: rows, not_found
    E-->>M: 200 JSON
    M-->>C: gzip + ETag + Cache-Control
  end
  Note over E,S: Errors anywhere become RFC 9457 problem+json<br/>with a stable code (INVALID_GEOID, PAIR_NOT_AVAILABLE, ...)
```

- **Speed:** a single-ID lookup takes about 7 ms (p95) and a 5,000-ID lookup about 69 ms.
- **Why it's fast:** each pair is its own Parquet partition, so a query only reads that one file.

## 7. Map interaction (frontend and backend)

```mermaid
sequenceDiagram
  autonumber
  actor U as User
  participant B as Map app (frontend/js)
  participant API as REST /api/v1
  participant T as /static/tiles

  B->>T: Range requests to ZCTA.pmtiles (206)
  T-->>B: vector tiles: geoid + name
  U->>B: click a ZIP area
  B->>API: GET /geoids/36067
  API-->>B: also County 36067 (Onondaga NY), shown as a note
  par 11 target geographies x 3 weights = 33 lookups
    B->>API: GET /crosswalk/ZCTA/{target}?ids=36067&weight=...
    API-->>B: rows (afact, afact_reverse)
  end
  B->>B: crosswalk.js merges weights into Pop / Housing / Land %
  B-->>U: overlap panel (about 0.7 s)
  U->>B: Show on map (Census tract)
  B->>T: bbox/CensusTract.json, CensusTract.pmtiles
  B-->>U: overlay filtered to the overlapping GEOIDs, shaded by share
```

The URL hash keeps the app's state (`#geo=ZCTA&id=36067&show=CensusTract`), so any view can be shared as a link.

## 8. Agents via MCP

```mermaid
sequenceDiagram
  autonumber
  actor U as User
  participant A as Agent (Claude Code etc.)
  participant M as mcp_server/server.py
  participant K as toolkit.py
  participant API as REST /api/v1

  U->>A: Roll up zip_data.csv to counties
  A->>M: inspect_csv(zip_data.csv)
  M->>K: inspect_csv
  K->>API: GET /geoids/{code} for a sample of codes
  K-->>A: ID column zip is ZCTA (100%), 536 need a zero, sum/mean suggestions
  A->>U: Confirm ZCTA, population sum, income mean?
  U->>A: Yes
  A->>M: apportion_csv(..., columns)
  K->>API: POST /crosswalk/ZCTA/County (chunks of 50k)
  K->>K: same formulas as /apportion, conservation check
  K-->>A: 1,185 to 82 counties, conserved, output file
  A-->>U: result + caveats
```

- **Interfaces:** the MCP server is an extra layer on top of REST, not a replacement. Programs use REST; agents use MCP.
- **Safety:** the file tools exist only over stdio and only inside `CROSSWALK_FILES_DIR`. See `docs/MCP_EXAMPLES.md`.

## 9. Planned: local Qwen RAG chatbot

**Principle: retrieval for knowledge, tools for numbers.**
- **Documents:** RAG retrieves documentation, such as what afact means, GEOID formats, county vs ZCTA, CD120, methodology and error codes.
- **Numbers:** every figure comes from the MCP tools, which return exact API results. Vector search over 29.5M crosswalk rows would only give approximate figures.

```mermaid
flowchart LR
  ui["Map app<br/>Ask tab (chat.js)"] -.->|"SSE /chat<br/>+ map context"| svc["agent_service :8001"]
  svc -.->|"OpenAI-compatible<br/>/v1/chat/completions"| llm["mlx_lm.server :8080<br/>Qwen3.6-27B 4-bit"]
  svc -.->|"top-4 chunks"| idx[("data/rag/index.duckdb<br/>chunks + vectors")]
  emb["Qwen3-Embedding-0.6B<br/>(MLX)"] -.-> idx
  corpus[("README, ARCHITECTURE,<br/>API guide, error codes,<br/>MCP examples, Geocorr help")] -.->|"rag/build_index.py"| idx
  svc -.->|"MCP client: data tools"| mcp["mcp_server"]
  mcp --> api["REST /api/v1"]
  svc -.->|"UI actions: select_area,<br/>show_overlaps, highlight"| ui

  classDef plannedNode stroke-dasharray: 5 5,fill:#f6f6f6,color:#555
  class ui,svc,llm,idx,emb,corpus plannedNode
```

```mermaid
sequenceDiagram
  autonumber
  actor U as User
  participant UI as Ask tab
  participant S as agent_service
  participant R as RAG index
  participant L as Qwen3.6-27B (MLX)
  participant M as MCP tools

  U->>UI: How much of ZIP 36067 is in each school district?
  UI->>S: message + context {layer: ZCTA, selected: 36067}
  S->>R: embed question, cosine top-4
  R-->>S: doc chunks (afact meaning, school district types)
  S->>L: system + context + chunks + tool schemas
  L-->>S: tool call get_overlaps(ZCTA, 36067, school districts)
  S->>M: call_tool
  M-->>S: exact shares
  S->>L: tool result
  L-->>S: answer with citations + show_overlaps(UnifiedSchoolDistrict)
  S-->>UI: streamed text + map action
  UI-->>U: answer, and the map draws the districts
```

| Decision | Choice | Why |
|---|---|---|
| Model | Qwen3.6-27B, 4-bit MLX (`mlx-community/Qwen3.6-27B-4bit`, ~16 GB) | Fits a 32 GB M2 Max with room for the KV cache; supports tool calling; Apache-2.0 |
| Serving | `mlx_lm.server` (OpenAI-compatible) | Fastest on Apple Silicon; the chat service stays model-agnostic |
| Settings | Thinking off, temperature 0.2, ≤ 6 tool steps, ~16K context | Quick first tokens and predictable tool use |
| Embeddings | Qwen3-Embedding-0.6B (MLX) | Small and local, same model family |
| Vector store | DuckDB table + `array_cosine_similarity` | The corpus is small, and DuckDB is already in the stack |
| Tools | The existing MCP server, through an MCP client | The same tools serve Claude and Qwen; numbers stay exact |
| Evals | ~30 cases with ground truth from the API | Measures accuracy, ambiguity handling, citations and latency |

**Before the build:**

```bash
pip install mlx-lm
mlx_lm.server --model mlx-community/Qwen3.6-27B-4bit
```

The first run downloads about 16 GB. If Metal runs out of memory, run `sudo sysctl iogpu.wired_limit_mb=26000`.

## 10. Key decisions

| Decision | Reason |
|---|---|
| DuckDB over Hive-partitioned Parquet | Lookups read one partition; no database server; 422 MB on disk |
| Recompute afact exactly | Geocorr's 4-decimal rounding lost up to ~10% on large sources; Geocorr's value is still kept |
| Join on `(geo_type, geoid)` everywhere | County and ZCTA codes collide (1,506 shared codes) |
| RFC 9457 errors with stable codes | Programs and agents branch on `code` and can correct themselves |
| PMTiles served by the existing `/static` | HTTP Range works, so tiles needed no backend change |
| CD120 listed but not drawn | Census hasn't published 120th Congress boundaries |
| School districts 2020 vintage | Geocorr's 2025 school district requests fail server-side |
| Backend frozen; new work in separate processes | A stable API for the frontend and agents to build on |
| MCP as a layer over REST | Agents get task-shaped tools; REST stays the interface for programs |
