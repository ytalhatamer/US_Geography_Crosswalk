# Implementation plan: local chatbot for the crosswalk map

Spec: [docs/specs/local-chatbot.md](../docs/specs/local-chatbot.md) (v2 + scope guardrail) · Design: [ARCHITECTURE.md §9](../ARCHITECTURE.md#9-planned-local-qwen-rag-chatbot) · Status: **DRAFT, awaiting approval** (2026-10-15)

## Overview
We add a chat assistant to the map app. It answers in plain English, takes every number from the crosswalk tools, cites the project docs for concept questions, refuses out-of-scope questions with one fixed message, and can drive the map and the overlap list.

It runs entirely on this Mac: Qwen3.6-27B through `mlx_lm.server`, a new chat service on :8001, and the existing API and MCP server unchanged.

**How we work:** every task is explained and approved before it starts, verified when it ends, and committed only with your OK.

## Architecture decisions (from the spec and the setup tests)
1. **A separate chat service** (`agent_service/`, FastAPI, :8001, in `.venv-llm`). The frozen backend stays untouched.
2. **Data through the existing MCP server,** started from `.venv` over stdio. The chat service never imports backend code; numbers come only from tool results.
3. **The prompt is ordered unchanging part first** (system rules + all tool definitions), then history, then map context + question, so the server's cache makes most turns start in under a second. A warm-up at startup fills the cache.
4. **Tool calls are read from structured `tool_calls` or from Qwen's text format.** Arguments are typed from each tool's definition, so GEOIDs stay text. This pattern is already verified in `examples/local_llm_tools.py`.
5. **UI tools are browser-side actions.** The service streams them as `action` events and tells the model `{"status": "sent"}`. The browser validates them and calls existing app functions.
6. **Docs only through a `search_docs` tool,** with a relevance floor. Data questions don't pay to read docs.
7. **Out of scope goes through an `out_of_scope` tool.** The service sends one fixed message, ends the turn, and drops every other call.
8. **One request at a time.** It's a local, single-user setup and the model server handles one generation at a time, so the service queues requests behind a lock.

## Dependency graph
```
T1 chat env ─┬─ T3 toolcalls ─┐
             ├─ T4 LLM client ├─ T5 agent loop ── T6 /chat service ─┬─ T7 Ask tab (text) ─┬─ T9 browser actions ── T10 toggle + Ask buttons
             │   (spike: real  │                                     │                     │
             │    streaming)   │                                     └─ T8 UI tools (svc) ─┘
             │                 │
             └─ T11 doc index ─┴──────────────── T12 search_docs + citations
                                                 T13 out-of-scope guardrail   (needs T6, T7)
T2 clean .venv (independent; any time before the final checkpoint)
T14 start/stop scripts (needs T6)   T15 evals (needs T6, T8, T12, T13)   T16 tuning (T15)   T17 docs + end-to-end (all)
```

## Phases and checkpoints

### Phase 0: Environment
- T1 Chat environment in `.venv-llm`
- T2 Remove the stray ML packages from `.venv`

### Phase 1: Agent core, testable with curl, no UI (riskiest first)
- T3 Tool-call extraction and typing
- T4 Streaming LLM client (**spike against the real model**)
- T5 Agent loop
- T6 `/chat` service (Server-Sent Events, health, warm-up)

**Checkpoint A:** with curl and the real model, user story 1 (60614 → Cook) streams a correct answer, and story 4 (01001) names both meanings. All tests pass. First-event time measured. Review with you, then commit.

### Phase 2: Chat inside the map
- T6b Compact tool results (exact counts, top rows; the full list goes to the map)
- T7 Ask tab: streaming text, tool steps, errors
- T8 UI tools in the service (action events)
- T9 Browser action dispatcher: validation + app API
- T10 Map-control toggle, suggestion buttons, Ask buttons
- T10b `show_result`: results for many areas, run by the browser from the model's query

**Checkpoint B:** in Chrome, stories 1, 2, 5 and 6 work, and an invalid action is rejected. All tests pass. Review, then commit.

### Phase 3: Knowledge and scope
- T11 Document index (build + search)
- T12 `search_docs` tool, citations, relevance floor
- T13 Out-of-scope guardrail

**Checkpoint C:** stories 3, 4 and 7 work in Chrome. Injection attempts get the fixed message. All tests pass. Review, then commit.

### Phase 4: Operations and quality
- T14 `scripts/start_all.sh` / `stop_all.sh`
- T15 Evals (~40 cases, ground truth from the API)
- T16 Prompt tuning to the success criteria
- T17 Docs + full end-to-end run

**Checkpoint D (done):** every success criterion in the spec is met and recorded, the docs are updated, `backend/` and `pipeline/` have an empty diff, and there's a final commit.

## Risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| **Streaming + tool calls:** while streaming, the model may start writing a tool call as text before we know it's a call, so half a `<function=…>` could reach the user | High | T4 spike with the real model first. Hold back the start of each reply until it's clearly text or clearly a call. Record real replies as test fixtures |
| **First-event target (≤ 3 s)** depends on the cache staying warm; changing map context in the wrong place breaks it | Med | Fixed prompt order (decision 3); context goes after history; a unit test checks the opening is byte-identical across turns. Send a `tool` event the moment a call is detected |
| **Stricter eval targets** (95% / 90% / 95%) may need several rounds of prompt changes | Med | T16 is its own task with a round limit and a results log. If targets still miss, report honestly with options (prompt changes, fewer tools, a different model) rather than lowering the bar silently |
| **False refusals** from the scope guardrail (e.g. "how many people live in this ZIP?" refused) | Med | Borderline in-scope cases in the evals; the bar is zero false refusals; in-scope examples in the scope rule |
| **Memory:** model (15.5 GB) + embeddings (1.6 GB) + Chrome + API on 32 GB | Med | Measure at each checkpoint. The embedding model loads once in the chat service. Don't raise the GPU limit without asking |
| **Removing packages from `.venv` breaks something** | Low | T2 checks reverse dependencies first, removes only unused packages, and runs all 120 tests + the MCP demo after. Reinstall is one command |
| **MCP subprocess lifetime** inside FastAPI (restarts, orphans) | Low | Start it in the app's lifespan and close it on shutdown; `stop_all.sh` also checks for leftovers |
| **The model server stops** (as happened when its background task hit the time limit) | Low | `/health` reports it; the chat sends `LLM_UNAVAILABLE`; `start_all.sh` restarts it |

## Out of scope (from the spec)
CSV upload in chat, multiple conversations, stored chat history, voice, multi-user hosting, cloud models.

## Open questions
None blocking. The fixed out-of-scope wording is in the spec; change it there if you'd like different text.
