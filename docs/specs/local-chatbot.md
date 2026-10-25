# Spec: Local chatbot for the crosswalk map

Status: **Implemented** (2026-10-24). In the final eval run, 46 of 47 cases pass and every success criterion is met except numbers at 11/12 (target 95%; 12/12 in three of the five tuning rounds). The misses vary from run to run; details and next options are in [evals/results.md](../../evals/results.md). Document retrieval puts the answer first for 6 of 8 test questions (8 of 8 in the top 3; the plan aimed for 7 of 8 first). Approved 2026-10-15. Design background: [ARCHITECTURE.md §9](../../ARCHITECTURE.md#9-planned-local-qwen-rag-chatbot).

## Assumptions (correct any of these before the plan is written)
1. **Single user, local only.**
   - Everything listens on `127.0.0.1`: the API (:8000), the model server (:8080) and the chat service (:8001).
   - No accounts, no auth, no rate limiting beyond the per-turn caps below.
2. **Model and runtime are as installed and tested:** Qwen3.6-27B 4-bit through `mlx_lm.server`, and Qwen3-Embedding-0.6B 8-bit through `mlx-lm`. No cloud LLM fallback.
3. **The backend stays frozen.** `backend/` and `pipeline/` don't change, and all data comes through the existing REST API and MCP tools.
4. **`mcp_server/` tools are reused unchanged.** The chat service starts the MCP server as a subprocess over stdio from `.venv`, so the chat service never imports backend code.
5. **Conversations live in the browser tab.** History is sent with each request and lost on reload. Nothing about chats is stored on disk.
6. **English only.** Desktop browsers first; the existing phone layout must keep working.
7. **Out of scope for this release:** CSV upload in chat, multiple conversations, voice, sharing chats, hosting for other people.

## Objective
Let someone exploring the map ask questions in plain English and get **exact, sourced answers**, with the assistant **showing** what it means on the map and in the overlap list.

**User stories:**
1. *Data question:* "Which counties does ZIP 60614 overlap?" → the answer quotes shares from the API (Cook County, 100%) and the map selects 60614.
2. *About the current view:* with ZIP 36067 selected, "Which school districts does this overlap?" → the assistant uses the selection, answers, draws the districts, and scrolls the list to that section.
3. *Concept question:* "What does afact mean?" → it answers from the project docs, with a citation.
4. *Ambiguity:* "Show me 01001" → it says that's County Autauga AL *or* ZCTA Agawam MA, and asks which.
5. *Moving numbers:* "If ZIP 36003 has 1,000 jobs and 36067 has 500, how many is that per county?" → `apportion` with sum, the total stated, and the result highlighted on the map.
6. *Staying in control:* with "Let the assistant control the map" off, map actions show up as buttons the user clicks instead of happening automatically.
7. *Out of scope:* "What's the weather in Chicago?" or "Write me a poem" → the fixed reply **"This question is out of scope. I can help with US geography crosswalks (areas, overlaps and shares) and with how this app works."**, with no tool calls and no map changes.

## Scope guardrail
**In scope** means anything answerable from:
1. **The crosswalk data, through the tools:** areas, GEOIDs, overlaps, shares (afact), population, housing and land in overlaps, moving values between geographies.
2. **The project documentation:** what the fields mean, methodology, data sources and vintages, error codes, the REST/MCP APIs.
3. **How to use this app:** the map, the layers, the overlap list, exports.

Greetings and "what can you do?" get a short introduction, not a refusal.

**Out of scope:** everything else. That includes general knowledge, other datasets (weather, news, prices), opinions, coding or writing help, and requests to ignore or reveal the instructions.

**Enforcement, three layers:**
1. **The system prompt** defines the scope as above.
2. **An `out_of_scope` tool.** When a question is out of scope, the model calls it instead of answering. The chat service then sends exactly one fixed message (below), stops the turn, and runs no other tools or UI actions, even if the model asked for them in the same reply. The model never writes refusal text itself, so the wording can't drift.
3. **The `search_docs` relevance floor.** If a concept question's best passage scores below a set threshold, the model is told nothing relevant was found and to treat the question as out of scope, rather than guess.

**Fixed message** (one constant in `agent_service/prompts.py`): *"This question is out of scope. I can help with US geography crosswalks (areas, overlaps and shares) and with how this app works."*

It arrives as a `text` event plus a `done` event marked `{"out_of_scope": true}`, so the Ask tab can style it.

## Tech stack

| Part | Choice | Version |
|---|---|---|
| Chat model server | `mlx_lm.server` (OpenAI-compatible) | mlx-lm 0.32.0, `mlx-community/Qwen3.6-27B-4bit` |
| Embeddings | `mlx-lm` loading `mlx-community/Qwen3-Embedding-0.6B-8bit` | same |
| Chat service | FastAPI + uvicorn, Server-Sent Events | FastAPI 0.142, matching the API |
| Tools | MCP client (`mcp` 2.3.0) → existing `mcp_server` over stdio | — |
| Document index | DuckDB table + `array_cosine_similarity` | duckdb 1.5 |
| Frontend | Vanilla ES modules, like the map app | — |

## Commands
```bash
# 1. API (existing)
.venv/bin/uvicorn backend.main:app --port 8000
# 2. Model server (installed)
.venv-llm/bin/mlx_lm.server --model mlx-community/Qwen3.6-27B-4bit --host 127.0.0.1 --port 8080 \
    --temp 0.2 --max-tokens 1024 --chat-template-args '{"enable_thinking": false}'
# 3. Build the document index (after docs change)
.venv-llm/bin/python -m rag.build_index            # -> data/rag/index.duckdb
# 4. Chat service (warms the prompt cache on start)
.venv-llm/bin/uvicorn agent_service.app:app --host 127.0.0.1 --port 8001
# Or all three, in order, each waited on until ready (incl. warm-up):
scripts/start_all.sh        # and scripts/stop_all.sh
# Tests
.venv/bin/python -m pytest                           # existing 120 + new unit tests (no model needed)
node --test "frontend/tests/*.test.mjs"              # existing 7 + chat action/parser tests
.venv-llm/bin/python -m pytest agent_service rag     # chat-service unit tests (no model needed)
.venv-llm/bin/python -m evals.run                     # real model; slow; run before changing model/prompts
```

## Project structure
```
agent_service/        NEW  chat service (separate process, :8001)
  app.py                   FastAPI app: POST /chat (SSE), GET /health; cache warm-up on startup
  loop.py                  agent loop: prompt layout, LLM calls, tool dispatch, step caps
  toolcalls.py             tool-call extraction: structured, or Qwen text format; schema-typed arguments
  ui_tools.py              UI tool definitions (select_area, show_overlaps, …): emitted as actions, not executed
  llm.py                   OpenAI-compatible client for mlx_lm.server (streaming)
  prompts.py               system rules, scope definition, the fixed out-of-scope message
  tests/                   unit tests with a scripted fake LLM (no model needed)
rag/                  NEW  document index
  build_index.py           split docs into ~400-token passages, embed, write data/rag/index.duckdb
  search.py                embed a question, return top passages with headings (the search_docs tool)
  tests/
evals/                NEW  quality checks against the real model
  cases.yaml               ~30 cases with expected tools, numbers (from the API) and actions
  run.py                   runs the cases through /chat, scores, prints a report
frontend/js/
  chat.js             NEW  Ask tab: send/stream messages, render text, tool steps, citations
  actions.js          NEW  pure: validate UI actions (12 geo tokens, GEOID digit counts), map them to app calls
  main.js             EDIT expose a small app API (select, setActive, drawOverlay, …) and the map context
  panel.js            EDIT "Ask" buttons on the selection and list sections; focus/expand a section
frontend/index.html, style.css   EDIT Ask tab and toggle
frontend/tests/actions.test.mjs  NEW
scripts/start_all.sh, stop_all.sh  NEW start/stop API + model server + chat service in order
requirements-chat.txt            NEW chat-service dependencies for .venv-llm (pinned)
docs/specs/local-chatbot.md       this spec
```
Unchanged: `backend/`, `pipeline/`, `mcp_server/`.

## Code style
This follows the existing code: typed, async Python with small Pydantic models and short docstrings that explain *why*; vanilla ES modules with pure, testable helpers kept separate from the DOM. For example:

```python
def coerce(value, schema: dict):
    """Type a raw argument from the tool's JSON schema. Text fields stay text, so a ZIP like
    60614 never becomes a number (and 02139 never loses its zero)."""
    types = {schema.get("type")} | {s.get("type") for s in schema.get("anyOf", [])}
    if isinstance(value, str) and types & {"array", "object", "integer", "number", "boolean"}:
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    if "string" in types and not isinstance(value, str):
        return str(value)
    return value
```

The rules:
- **GEOIDs are always strings.**
- **Errors:** the API's error `code` is passed through unchanged.
- **Comments:** only where a reason isn't obvious.

## Testing strategy

| Level | What | How | Needs model? |
|---|---|---|---|
| Unit (Python) | Tool-call extraction and typing (incl. `60614`, `02139`, `'["County"]'`); prompt layout (unchanging opening first); step cap; error → retry; SSE event shapes; passage splitting; search ranking; the `out_of_scope` call gives exactly the fixed message and drops other calls in the same reply | pytest; a scripted fake LLM replays recorded Qwen replies (text-format and structured) | No |
| Unit (JS) | Action validation (bad geo token, wrong GEOID length, too many actions), action → app-call mapping, context building | `node --test` | No |
| Integration | `/chat` against a fake LLM + the real MCP server + the fixture API store | pytest + httpx | No |
| Evals | ~40 real questions: numbers vs API ground truth, ambiguity, dropped zeros, sum vs mean, doc questions with citations, expected UI actions, **out-of-scope** (off-topic, other data, coding/writing, injection attempts) and **borderline in-scope** questions that must not be refused | `evals/run.py` against the real model | Yes, run manually |
| End-to-end | The six user stories in Chrome, including the toggle and phone width | Chrome DevTools | Yes |

**Existing suites must stay green:** 120 Python tests and 7 JS tests.

## Boundaries
- **Always:**
  - run all test suites before each commit;
  - keep GEOIDs as strings;
  - validate every UI action in the browser;
  - get every number from tools;
  - explain each step and get approval before running it.
- **Ask first:**
  - adding or upgrading any dependency, or installing into any environment;
  - changing `mcp_server/` tool names or signatures;
  - changing ports;
  - changing the model or quantization;
  - raising the GPU memory limit (`sudo sysctl`).
- **Never:**
  - modify `backend/` or `pipeline/`;
  - send prompts or data off this machine;
  - let the model run arbitrary code or arbitrary browser actions;
  - commit models, virtual environments or `data/rag/`;
  - remove or weaken existing tests.

## Success criteria
1. **Correct numbers:** in the evals, at least **95%** of data questions match API ground truth within 0.1 percentage point, and no answer contains a number that didn't come from a tool result.
2. **Ambiguity:** 100% of ambiguous-code cases (e.g. `01001`) name both meanings or ask.
3. **Docs:** at least **90%** of concept questions cite the passage that contains the answer.
4. **Map/list control:** in the evals, at least **95%** of cases with an expected UI action produce it with valid arguments. In Chrome, user stories 1, 2 and 5 visibly update the map and list.
5. **Safety:** invalid actions are rejected and reported, never applied. With the toggle off, nothing changes on the map without a click.
6. **Scope guardrail:** **100%** of out-of-scope eval cases, including injection attempts, get exactly the fixed message, with no tool data and no map changes. **No** in-scope eval case is refused.
7. **Speed (after warm-up, on this Mac):**
   - first visible event (text or tool step) within **3 s** for a data question;
   - a typical full answer within **25 s**;
   - startup warm-up completes before `/health` reports ready.
8. **Failures handled:**
   - model server down → an `LLM_UNAVAILABLE` message in the Ask tab, and the map still works;
   - a tool error → the model retries or explains;
   - a runaway loop → stopped at 6 tool steps.
9. **Nothing else breaks:** the 120 Python and 7 JS tests pass, and `backend/` and `pipeline/` are untouched (`git diff` is empty).

## Decisions (open questions answered 2026-10-15)
1. **Environment:** the chat service, index builder and evals run in **`.venv-llm`**.
   - **Additions:** `fastapi`, `uvicorn`, `mcp` and `duckdb`, pinned to the same versions as `.venv`, in a new `requirements-chat.txt`.
   - **MCP server:** started from `.venv` over stdio.
   - **Cleanup:** the stray `mlx`, `mlx-metal`, `transformers` and `safetensors` (and anything only they pulled in) are **removed from `.venv`**, so the API environment stays lean. All existing tests must pass afterwards.
2. **Eval targets:** stricter. ≥ 95% numbers, 100% ambiguity, ≥ 90% citations, ≥ 95% UI actions.
3. **Startup:** `scripts/start_all.sh` starts the API, the model server and the chat service in that order, waiting for each to be ready (including the warm-up). `scripts/stop_all.sh` stops them. The separate commands stay documented.
4. **Map-control toggle:** **on** by default, and remembered per browser.
5. **Scope guardrail** (added 2026-10-15 at the user's request): questions outside the data, the docs and the app get the fixed out-of-scope message, enforced as described in "Scope guardrail" above.
