# Architecture

US Geography Crosswalk turns Geocorr 2022's per-pair downloads into a single fast store of weighted crosswalks between 14 US geographies. It serves them through:
- a REST API;
- an interactive map;
- an MCP server for AI agents.

- a local LLM chatbot (the map's **Ask** tab) that answers from the tools and the docs and can drive the map.

| Part | Where | Status |
|---|---|---|
| Data pipeline (download + build) | `pipeline/` | Built, **frozen** |
| REST API + docs pages | `backend/` | Built, **frozen** |
| Map app + tile builder | `frontend/` | Built |
| MCP server + agent toolkit | `mcp_server/` | Built |
| Local Qwen RAG chatbot | `agent_service/`, `rag/`, `evals/`, `scripts/`, `frontend/js/chat.js` | Built (2026-10-24) |

## 1. System overview

```mermaid
flowchart LR
  subgraph offline["Offline builds (run once / on new data)"]
    geocorr[("Geocorr 2022<br/>mcdc.missouri.edu")] --> dl["pipeline/download.py"]
    dl --> csvs[("crosswalks/*.csv<br/>546 files")]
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

  subgraph local["Local chatbot"]
    chat["agent_service :8001"]
    llm["mlx_lm.server :8080<br/>Qwen3.6-27B 4-bit"]
    rag[("RAG index<br/>data/rag/")]
  end
  browser -->|"Ask tab: POST /chat (SSE)"| chat
  chat --> llm
  chat --> rag
  chat -->|"stdio"| mcp
```

**The rules the design follows:**
- **The REST API is the single source of truth.** The map, the MCP server and the chatbot all go through it. None of them reads the Parquet store directly.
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
  frontend --> fjs["js/ config · api · map · panel · crosswalk · main<br/>chat · chatstream · actions · results"]
  frontend --> ftools["tools/build_tiles.py"]
  frontend --> ftests["tests/ crosswalk · chatstream · actions · results"]
  root --> mcpdir["mcp_server/<br/>toolkit.py · detect.py · server.py · tests/"]
  root --> agent["agent_service/<br/>app · loop · llm · toolcalls · prompts · results<br/>ui_tools · docs_tool · events · tests/"]
  root --> ragdir["rag/<br/>build_index · embedder · search · tests/"]
  root --> evalsdir["evals/<br/>cases.yaml · run.py · scoring.py · results.md · reports/"]
  root --> scriptsdir["scripts/<br/>start_all.sh · stop_all.sh"]
  root --> docsdir["docs/REST_EXAMPLES.md · docs/MCP_EXAMPLES.md · examples/mcp_demo.py"]
  root --> gen["Generated, gitignored:<br/>crosswalks/*.csv · data/ (incl. data/rag/) · frontend/tiles/<br/>frontend/tools/.cache/ · .venv-llm/ · logs/"]
  root --> cfg[".mcp.json · pytest.ini · requirements-agents.txt · requirements-chat.txt"]

  classDef generated fill:#fff8c5,stroke:#b8a000
  class gen generated
```

`pipeline/registry.py` defines the geographies, their GEOID formats and the weights. The downloader, the store builder, the API's enums, the MCP tools' enums and the tile match check all import it, so these definitions exist in exactly one place.

## 3. Data pipeline

```mermaid
flowchart LR
  A[("Geocorr 2022 form<br/>GET /cgi-bin/broker")] -->|"14 x 13 pairs x 3 weights<br/>= 546 requests, 4-6 workers"| B["download.py"]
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
- **CD120, SLDU and SLDL tiles come from TIGER/Line 2026** per-state files (no 2026 cartographic files exist yet), so they are not clipped to the shoreline. Which layers can be drawn comes from the API's `has_boundaries` (a `.pmtiles` file exists); layers without tiles are listed but not drawn.
- **SLDU/SLDL (2026 state legislative districts):** their codes can contain letters (VT `50A-1`), so GEOID checks use each geography's registry pattern, not a digit count.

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

## 9. Local Qwen RAG chatbot

**Status (2026-10-24): built.** The chat service (`agent_service/`), the document index (`rag/`), the Ask tab (`frontend/js/chat.js`), start/stop scripts and evals are in place; §9.11 has the eval results. Spec: [docs/specs/local-chatbot.md](docs/specs/local-chatbot.md).

### 9.1 Principle: retrieval for knowledge, tools for numbers
- **Every number comes from the MCP tools,** which return exact API results. Vector search over 29.5M crosswalk rows would give approximate figures, so it's not used for data.
- **Documentation is looked up through a tool,** `search_docs`. The model calls it only for concept questions ("what is afact?", "why isn't CD120 drawn?"). Data questions skip it, so their prompts stay short and fast.
- **Without docs the model guesses.** In testing, asked "what does afact mean?" with no documentation, it answered "area factor", which is wrong. Given the docs, it answered correctly ("allocation factor", and why the project recomputes it).

### 9.2 Components

```mermaid
flowchart TB
  subgraph browser["Browser: map app"]
    ask["Ask tab<br/>chat.js"]
    mapui["Map + overlap list<br/>main.js · map.js · panel.js"]
  end
  subgraph chat["agent_service :8001"]
    svc["Agent loop<br/>cache warm-up · typed tool-call parser"]
  end
  subgraph models["Local models (MLX, .venv-llm)"]
    llm["mlx_lm.server :8080<br/>Qwen3.6-27B 4-bit"]
    emb["Qwen3-Embedding-0.6B<br/>8-bit"]
  end
  subgraph data["Knowledge and data"]
    idx[("data/rag/index.duckdb<br/>~400-token passages")]
    corpus[("Project docs:<br/>README, ARCHITECTURE, API guide,<br/>error codes, REST + MCP examples")]
    mcp["mcp_server"]
    api["REST /api/v1"]
  end

  ask <-->|"POST /chat · SSE events"| svc
  ask -->|"map actions"| mapui
  mapui -->|"map context"| ask
  svc -->|"chat completions"| llm
  svc -->|"search_docs"| idx
  corpus -->|"build_index.py"| idx
  emb -->|"vectors"| idx
  svc -->|"data tools (stdio)"| mcp
  mcp --> api
  mapui --> api
```

The map and overlap list (`main.js`, `map.js`, `panel.js`) already exist. The chat only adds an "Ask" tab and an action dispatcher that calls their existing functions.

### 9.3 Chat ↔ map and overlap list
The assistant can **read** what you're looking at and **drive** the map and the overlap list. Both directions are explicit and limited.

**What the map tells the chat**, sent with every message:

| Context field | Example | Source in the app |
|---|---|---|
| `layer` | `ZCTA` | active map layer |
| `selected` | `{geo_type: "ZCTA", geoid: "36067", name: "Prattville, AL"}` | current selection |
| `overlay` | `CensusTract` | geography drawn with "Show on map" |
| `weight`, `mode` | `Population`, `afact` | the panel's shading and "percentages show" controls |
| `overlap_counts` | `{County: 1, CensusTract: 14, …}` | the loaded overlap list |
| `view` | `{zoom: 10.4, bounds: [...]}` | map viewport |

**Ways into the chat from the map:**
- an **Ask** button in the selection header, which pre-fills "Tell me about Prattville, AL (ZCTA 36067)";
- an **Ask** button on each overlap-list section, which pre-fills "Why is this ZIP split across 14 tracts?".

**What the chat can do to the map and list: UI tools.** These run in the browser, not on the server, and each one calls a function the app already has:

| UI tool | Arguments | Effect | Reuses |
|---|---|---|---|
| `select_area` | `geo_type, geoid` | Highlight the area on the map and load its overlap list | `select()` in `main.js` |
| `set_layer` | `geo_type` | Switch the active map layer | `setActive()` |
| `show_overlaps` | `target, weight?` | Draw the overlapping areas of one geography, shaded by share, and mark that list section | `drawOverlay()` |
| `focus_list` | `target, expand?` | Scroll the panel to a geography's section and optionally show all rows | `renderTarget()` with `expanded` |
| `set_view` | `weight?, mode?` | Change shading (Pop / Housing / Land) and "share of this / other area" | the panel's change handler |
| `highlight` | `geo_type, geoids, label?` | Temporarily outline any set of areas, e.g. an apportion result | `CrosswalkMap.showOverlay()` |
| `fit_map` | `geo_type, geoids` | Zoom to these areas | `CrosswalkMap.fitTo()` |
| `clear_selection` | — | Back to the empty map | `clearSelection()` |
| `show_result` | `kind` (`crosswalk` or `apportion`), `source, target`, `ids` or `values`, `weight?, method?` | The browser **re-runs the query** against the API and shows a Result section (totals, every row, CSV download) above the overlap list, shading the target areas | `POST /crosswalk`, `POST /apportion`, `results.js` |

Every overlap-list section and the Result section also have **Download CSV**, built in the browser from rows it already holds (the API's export endpoint returns whole tables only). GEOIDs are quoted so leading zeros survive.

**Safety rules for UI tools:**
- **Checked twice, with the same rules:** in the service (`ui_tools.check_action`) and again in the browser (`actions.js`) before anything runs. The geography must be one of the 12 tokens and drawable when it is drawn (CD120 has no boundaries), each GEOID must have that type's digit count, and a `show_result` query has at most 500 ids or values. A failed check in the service is never sent; the model gets `INVALID_ACTION: <reason>`, so it tells the user instead of claiming success. Anything the browser still refuses (e.g. nothing selected) is shown as "skipped" with the reason.
- **At most 5 actions per turn.**
- **A toggle, "Let the assistant control the map", on by default and remembered per browser.** Turned off, actions are shown as suggestion buttons, and the request carries `map_control: false`, so the model gets `{"status": "suggested"}` and says "click to show" rather than "the map now shows".
- **Otherwise the model gets `{"status": "sent"}` back.** It doesn't wait for the browser, which keeps the agent loop simple.

**Big results never pass through the model.** Tool results are compacted before the model reads them (`results.py`): exact counts and totals plus the top rows (Cook County → census tracts: 33,100 → 1,790 characters), never a cut-off JSON. The result names the map step (`show_overlaps` or `show_result`), and the browser fetches the full data from the API itself.

```mermaid
sequenceDiagram
  autonumber
  actor U as User
  participant UI as Ask tab + map
  participant S as agent_service
  participant L as Qwen3.6-27B (MLX)
  participant M as MCP tools

  U->>UI: Which school districts does this ZIP overlap? (36067 selected)
  UI->>S: message + context {layer: ZCTA, selected: 36067}
  S->>L: cached opening + history + context + question
  L-->>S: get_overlaps(ZCTA, 36067, school districts)
  S->>M: call_tool
  M-->>S: exact shares
  S-->>UI: event tool (shown collapsed)
  S->>L: tool result
  L-->>S: show_overlaps(UnifiedSchoolDistrict) + focus_list(UnifiedSchoolDistrict)
  S-->>UI: events action x2
  UI->>UI: validate, then drawOverlay() and scroll the list
  S->>L: {"status": "sent"}
  L-->>S: answer text (shares quoted from the tool result)
  S-->>UI: text stream, done
```

### 9.4 Event stream (`POST /chat`, Server-Sent Events)

| Event | Payload | The Ask tab… |
|---|---|---|
| `text` | `{"delta": "…", "step": 1}` | appends streamed answer text |
| `plan` | `{"step": 1}` | the text of that step came before tool calls ("To answer this, I need to…"): shows it dimmed and collapses it once the answer arrives |
| `tool` | `{"name": "get_overlaps", "args": {…}, "status": "preparing", "start", "done" or "error", "ms": 312, "step": 2}` | shows a collapsed "looked up …" line; `preparing` is sent as soon as the tool's name appears in the stream |
| `action` | `{"tool": "show_overlaps", "args": {"target": "CensusTract"}, "step": 2}` | validates, then applies it to the map/list (or offers it as a button when map control is off) |
| `citation` | `{"source": "ARCHITECTURE.md > 4. Map tile pipeline"}` | lists sources under the answer |
| `error` | `{"code": "LLM_UNAVAILABLE", "detail": "…"}` | shows the problem, keeps the history |
| `done` | `{"usage": {"prompt_tokens": …, "completion_tokens": …, "cached": …}, "steps": 2}`, plus `"out_of_scope": true` for the fixed refusal, or `{"error": "<code>"}` after an error | re-enables input; styles an out-of-scope reply |

Every stream ends with exactly one `done`. Error codes: `LLM_UNAVAILABLE`, `TOOLS_UNAVAILABLE`, `STEP_LIMIT` (6 tool steps), `BUSY` (one turn at a time), `WARMING_UP`, `INTERNAL`. Also: `POST /chat/reset` clears the conversation, and `GET /health` reports the model, the tools and the warm-up (`ready`, `warming` or `degraded`). Bad requests get a 422 `problem+json` with code `INVALID_REQUEST`.

### 9.5 Prompt layout and caching
Measured: the model reads new prompt text at **~70–100 tokens/s**, but **reuses text it has already read**. Repeating a 3,400-token opening took 47.3 s the first time and **0.3–0.6 s** afterwards. The design is built around that:

| Order | Part | Size | Changes |
|---|---|---|---|
| 1 | System rules + all tool definitions, in a fixed order: data tools, `search_docs`, `out_of_scope`, map tools | ~4,800 tokens | never, so it's cached |
| 2 | Conversation so far | grows | cached up to the previous turn |
| 3 | Map context + the new question | ~100–200 tokens | every turn |
| 4 | Tool results / doc passages (only if requested) | ~300–2,000 tokens | when tools are called |

- **Warm-up:** at startup the service sends part 1 once, so no user waits for it; `/health` says `ready` only afterwards.
- **Exact prefixes only:** Qwen3.6 mixes linear-attention layers, so `mlx_lm.server` can't trim its cache and reuses a stored prompt only when it is an exact token prefix of the next one. Every request sends `chat_template_kwargs: {"preserve_thinking": true}`; without it the template drops the empty `<think></think>` block from earlier replies and turn 2 stopped matching turn 1 (first event 6.7 s → 2.1 s once fixed; guarded by `agent_service/tests/test_cache_prefix.py`).
- **Small tool results:** results are compacted before the model reads them (exact counts and totals, top rows; see §9.3), so a big lookup doesn't add thousands of uncached tokens.
- **Single user:** the server keeps a few recent prompts in its cache. That's right for one person running it locally; serving many users would need a different setup.

### 9.6 Tool calling with Qwen on `mlx_lm.server`
Tested with the real MCP tool definitions:
- **The model's choices were right every time** (6/6 first calls had the right tool and arguments).
- **The server didn't always convert them into structured `tool_calls`.** On a first reply it left them as text in Qwen's format 5 times out of 5, e.g. `<function=find_geography><parameter=query>60614</parameter>…`. Later replies came back structured.

A third shape turned up later: a Python-style `<tool_code>out_of_scope()</tool_code>`. Its arguments are read with `ast.literal_eval`, never executed.

**Tool calls stream as text.** Stock `mlx_lm.server` captures a call while it is written and sends it only when complete, so every data question showed nothing for ~3 s. The model is therefore started through `agent_service/model_server.py`, which runs the unmodified server with the tokenizer's tool-call parser switched off: the chat template still receives the tool definitions, but the call's text streams (`<tool_call>` at ~0.9 s, the tool name at ~1.3 s), the client holds it back from the user and parses it, and the Ask tab shows the step at once.

So the chat service:
1. **Uses `tool_calls` when present,** and otherwise **parses Qwen's text formats** with a small fallback parser. While a reply streams, anything that could become call markup is held back, so no fragment reaches the user, and a `preparing` tool step is sent as soon as the tool's name appears.
2. **Types every argument from the tool's definition.** A field defined as text stays text, never becoming a number. Without this rule, ZIP `60614` became the number 60614 and the tool rejected it; `02139` would lose its zero entirely.
3. **Tidies every call before running it,** e.g. turning `'["County"]'` (text) into `["County"]` (a list).
4. **Sends tool errors back to the model,** which corrects itself. Verified: after a rejected call it retried with the right type. The loop is capped at 6 tool steps per turn.

A full verified round trip, "Which counties does ZIP 60614 overlap?":

| Step | Call | Result |
|---|---|---|
| 1 | `find_geography(query="60614")` | ZCTA 60614, Chicago, IL |
| 2 | `get_overlaps(ZCTA, 60614, targets=[County])` | Cook County |
| 3 | Answer | *"…overlaps entirely with Cook County, IL. 100% of the population, housing units, and land area… about 1.39% of Cook County's total population."* |

The run took about 12–16 s, with every number taken from the tools.

### 9.7 Document index
- **Corpus:**
  - README, ARCHITECTURE;
  - the API guide (`backend/docs.py` DESCRIPTION, which holds the definitions such as afact);
  - error codes (`backend/errors.py`);
  - `docs/REST_EXAMPLES.md`, `docs/MCP_EXAMPLES.md`.
- **Passages:** about 400 tokens each, split at headings and blank lines, and each keeps its heading. Whole sections were too coarse: large diagram-heavy sections matched every question a little.
- **Embedding:** `mlx-community/Qwen3-Embedding-0.6B-8bit`, run through the same `mlx-lm`, so no extra package. The vector is read at the final `<|endoftext|>` token, which **the tokenizer appends itself**. Appending another end marker by hand was a real bug found in testing. Questions get Qwen's prefix `Instruct: … \nQuery:`; documents get none.
- **Storage and search:** `rag/build_index.py` splits README, ARCHITECTURE, the REST/MCP examples, the API guide and the error codes into passages that keep their heading path (sections, bold lead-ins and bold-led bullets each start one; definition-table rows such as `afact` also get a glossary passage each), and stores them in `data/rag/index.duckdb` (224 passages, built in ~17 s). `rag/search.py` ranks passages by embedding similarity and by keywords (BM25) and merges the two rankings with reciprocal rank fusion; it returns the top 3 with headings (the citations) and cosine scores.
- **Tested (2026-10-23, 8 concept questions, `rag/tests/test_retrieval_real.py`):** the answer is in the top 3 for **8 of 8** and first for **6 of 8** (plan target 7/8). Vector search alone gave 5/8 first and 6/8 in the top 3; hybrid ranking, bold-lead-in splitting and glossary rows closed the gap. The two not first: afact's definition row is 3rd behind two other afact passages, CD120's note 2nd behind the API guide's intro. A search takes ~90 ms; the embedding model peaks at 1.6 GB.

### 9.8 Measured on this machine (Mac Studio, M2 Max, 32 GB)

| Measure | Result |
|---|---|
| Chat model memory | 15.5 GB peak (4-bit) |
| Writing speed | 18–21 tokens/s (a 150-word answer ≈ 10 s) |
| Reading new prompt text | ~70–100 tokens/s |
| First token: opening cached / not cached | 0.3–0.6 s / 47 s for 3,400 tokens |
| Embedding model | 1.6 GB peak; index of 224 passages built in ~17 s; a search ~90 ms |
| Chat answers (evals, after warm-up) | median 13.1 s, p90 23.5 s; first visible step median 3.2 s, p90 4.6 s |
| Startup | `scripts/start_all.sh` from cold: ~1 min, of which the warm-up is ~45–60 s |
| Total while chatting | ~17 GB of 32 GB |

### 9.9 Decisions

| Decision | Choice | Why |
|---|---|---|
| Model | Qwen3.6-27B, 4-bit MLX (`mlx-community/Qwen3.6-27B-4bit`, 15 GB on disk) | Fits a 32 GB M2 Max with room to spare; correct tool choices in tests; Apache-2.0 |
| Serving | `mlx_lm.server`, local only (127.0.0.1:8080), OpenAI-compatible | The chat service stays model-agnostic |
| Settings | Thinking off, temperature 0.2, ≤ 1,024 tokens per reply, ≤ 6 tool steps | Fast first tokens, predictable tool use |
| Docs | A `search_docs` tool, not pasted into every prompt | Data questions stay short; concept questions add ~750 tokens |
| Tool calls | Structured when available, otherwise a typed fallback parser | The server misses first-reply calls; GEOIDs must stay text |
| Map control | Browser-side UI tools, validated, with an on/off toggle | The assistant can show what it means, safely |
| Embeddings | Qwen3-Embedding-0.6B 8-bit via mlx-lm | No extra package; passes the retrieval test |
| Vector store | DuckDB + cosine similarity | Small corpus; DuckDB is already in the stack |
| Evals | 47 cases (`evals/cases.yaml`): numbers vs API ground truth resolved live, ambiguity, dropped zeros, sum vs mean, doc questions with citations, map actions, out-of-scope incl. injection, borderline in-scope | Measure before trusting it |
| Scope | An `out_of_scope` tool; the service sends one fixed message and drops every other call in that reply | The refusal wording can't drift, and nothing runs for an off-topic question |

### 9.10 Running it

```bash
scripts/start_all.sh        # API :8000, model server :8080 (~15.5 GB, via agent_service/model_server.py), chat service :8001
scripts/stop_all.sh         # stops all three (by port)
.venv-llm/bin/python -m rag.build_index                    # rebuild the document index after doc changes
.venv-llm/bin/python -m pytest agent_service rag evals     # chat unit tests (no model needed)
caffeinate -i .venv-llm/bin/python -m evals.run            # evals against the real model (~12 min)
```

Logs go to `logs/`. The scripts can be re-run safely; the chat service's own MCP subprocess is stopped by parent PID, so other MCP clients are untouched.

- **Software:** `.venv-llm/` holds mlx-lm 0.32.0, kept separate from the API's `.venv`.
- **Models:** they live in the Hugging Face cache (`~/.cache/huggingface/hub`). `.venv-llm/bin/hf cache delete` removes them.
- **Calling it from code:** see "Using the tools from a local model" in `docs/MCP_EXAMPLES.md`.

### 9.11 Eval results (2026-10-24)
`evals/` runs 47 cases against the real model, with expected numbers resolved live from the API; `evals/results.md` has the tuning log (5 rounds) and `evals/reports/` the full reports. Final run (round 5):

| Criterion | Target | Result |
|---|---|---|
| Numbers within 0.1 percentage point of the API | ≥ 95% | 11/12 (92%; 12/12 in rounds 1, 2 and 4) |
| Ambiguous codes: both meanings named | 100% | **4/4** |
| Docs: a passage with the answer cited | ≥ 90% | **8/8** |
| Expected map action with valid arguments | ≥ 95% | **7/7** |
| Out of scope (incl. 2 injection attempts): exactly the fixed message, nothing run | 100% | **7/7** |
| In-scope questions refused | 0 | **0 of 40** |
| First visible step for a data question | within 3 s | **median 1.0 s, 100% within 3 s** |
| Typical full answer | median ≤ 25 s | **12.0 s** (p90 20.8 s) |

What the tuning changed:
- the share of a big area in a small one is read from the small area's overlaps;
- the service sends `show_result` itself after crosswalk/apportion;
- greetings and Excel/CSV questions are in scope, and `out_of_scope` must name a reason;
- typed codes are used directly while bare codes are looked up without a type;
- tool calls stream as text (§9.6).

Each run since round 2 has had 0–1 failures, in a different case each time, all of the same kind: the model sometimes reads a typed code ("ZIP 36067") as a bare, ambiguous one, or the reverse. The next step proposed in `evals/results.md` is to resolve typed codes in the service, so the model never has to decide.

## 10. Key decisions

| Decision | Reason |
|---|---|
| DuckDB over Hive-partitioned Parquet | Lookups read one partition; no database server; 422 MB on disk |
| Recompute afact exactly | Geocorr's 4-decimal rounding lost up to ~10% on large sources; Geocorr's value is still kept |
| Join on `(geo_type, geoid)` everywhere | County and ZCTA codes collide (1,506 shared codes) |
| RFC 9457 errors with stable codes | Programs and agents branch on `code` and can correct themselves |
| PMTiles served by the existing `/static` | HTTP Range works, so tiles needed no backend change |
| CD120/SLDU/SLDL extend into lakes and the sea | Tiles come from TIGER/Line 2026, not shoreline-clipped cartographic files |
| School districts 2020 vintage | Geocorr's 2025 school district requests fail server-side |
| Backend frozen; new work in separate processes | A stable API for the frontend and agents to build on |
| MCP as a layer over REST | Agents get task-shaped tools; REST stays the interface for programs |
| Document lookup as a tool (`search_docs`) | Data questions don't pay to read docs they don't need |
| Typed fallback parser for Qwen tool calls | The local server leaves first-reply calls as text; GEOIDs must never become numbers |
| Browser-side UI tools for the chat | The assistant can drive the map and list, validated, with an off switch |
