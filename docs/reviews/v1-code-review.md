# Code review: local chatbot, v1

**Scope:** the chatbot build on `feature/geocorr-crosswalk-api`, commits `4473018`..`86cf334` against
`b0a661d`. That covers `agent_service/`, `rag/`, `evals/`, `scripts/`, and in `frontend/` the new
`chat.js`, `chatstream.js`, `actions.js` and `results.js` plus the related changes to `main.js`,
`panel.js`, `api.js`, `config.js`, `index.html` and `style.css`. `backend/` and `pipeline/` are frozen
and unchanged (empty diff).

**Date:** 2026-10-24. **Method:** five-axis review (correctness, readability, architecture,
security, performance), reading the code and tests and checking specific risks by running them.

**Verdict: approve for v1.** One hardening fix and one small cleanup were applied during the review
(below). Everything else is optional follow-up.

## Verification

| Check | Result |
|---|---|
| API, pipeline and MCP tests (`.venv/bin/python -m pytest`) | 120 passed |
| Chat service, doc index and evals (`.venv-llm/bin/python -m pytest agent_service rag evals`) | 180 passed |
| Frontend (`node --test frontend/tests/*.test.mjs`) | 30 passed |
| Evals against the real model (`evals/results.md`, round 5) | 46/47 cases; every target met except numbers 11/12 (target 95%) |
| ARCHITECTURE.md diagrams (mermaid-cli) | 10/10 render |
| Manual checks | Chrome: stories 1–7, map control on and off, model server stopped |

## Fixed during this review

1. **Hardening: the one-turn-at-a-time lock was released only by garbage collection**
   (`agent_service/events.py`). `stream()` returned on `done` without closing the inner turn
   generator, which holds `state.lock`, so the lock stayed held until Python finalized that
   generator. A question sent right after an answer, or after a client disconnect, could get `BUSY`
   for no reason. **Not reproduced:** in the test harness finalization happened promptly, and the
   new regression test `test_the_lock_is_released_as_soon_as_the_answer_ends` passes both before
   and after. Fix: `finally: await events.aclose()`, so the lock is released at a defined point.
2. **Nit: duplicated constant.** `results.py` redefined `NO_BOUNDARIES = {"CD120"}`; it now imports
   it from `ui_tools.py`.

## Findings by axis

### Correctness
- **Good.** The fragile parts are covered by tests built from recorded model output:
  - three tool-call shapes, including `<tool_code>`;
  - GEOID typing (`60614`, `02139`);
  - markup held back at every possible split point;
  - the exact-prefix cache rule, checked against the real Qwen template;
  - the out-of-scope message being exact;
  - the step and action caps.

  Errors arrive as events, never exceptions, and every stream ends with exactly one `done`.
- **FYI: model variation.** Eval misses vary from run to run, all of one kind: typed vs bare GEOIDs.
  A deterministic remedy is proposed in `evals/results.md`: resolve typed codes such as "ZIP 36067"
  in the service and pass them to the model as already resolved.
- **FYI: text after a call is suppressed.** Once `MarkupGuard` sees a tool-call marker it hides the
  rest of that reply, so prose written *after* a call is never shown. Qwen hasn't produced that in
  testing; the next step's answer carries the text.
- **Optional: "not from a tool" is unchecked.** The spec's "no number that didn't come from a tool
  result" isn't checked automatically, because the event stream doesn't carry tool results. A
  debug-only event, or eval-side logging of tool results, would make it measurable.

### Readability and simplicity
- **Consider: split up `Agent.run_turn`** (`agent_service/loop.py`, ~150 lines). It holds four
  kinds of call handling in one loop: map actions, `search_docs`, data tools, plus the automatic
  `show_result` and the out-of-scope exit. A small dispatcher (`_run_call(call) -> events + tool
  message`, one handler per kind) would make each policy read on its own, without changing
  behaviour.
- **Nit: unused callback.** `initChat`'s `onEvent` option (`frontend/js/chat.js`) has no caller since
  map actions moved to `onAction`. It's a candidate to remove (not removed; dead-code removal is
  confirmed first).
- **Good.** Pure logic is split from I/O, and those pure modules are unit-tested:
  - frontend: `chatstream.js`, `actions.js`, `results.js`, `crosswalk.js`;
  - Python: `toolcalls.py`, `results.py`, `evals/scoring.py`.

  Comments explain *why*, for example the cache-prefix rule, the floor value and the launcher.

### Architecture
- **Good.**
  - The REST API stays the single source of truth: the chat reaches data only through the MCP
    server, and the browser re-runs `show_result` queries itself, so no rows pass through the model.
  - Boundaries are clear: the backend and pipeline are untouched, the MCP server is unchanged, and
    the chat lives in its own process and virtual environment.
- **Consider: one copy of the action rules.** They're implemented twice, in `ui_tools.check_action`
  (Python) and `actions.js` (browser), intentionally so the model hears about invalid actions. The
  two have separate test tables; a shared JSON fixture of cases, run by both suites, would stop
  them drifting apart.
- **FYI: the launcher patches a property.** `agent_service/model_server.py` overrides
  `TokenizerWrapper.has_tool_calling` for the whole process. It's isolated to the model-server
  process and covered by a test, but an mlx-lm upgrade could rename the property. Re-run
  `test_model_server.py` and the raw-stream check after upgrading.

### Security
- **Local only.** All three services listen on 127.0.0.1; the chat service's CORS allows only the
  map app's origins; nothing leaves the machine (model and embeddings run offline with
  `HF_HUB_OFFLINE=1`).
- **Untrusted input is bounded:**
  - the message is limited to 2,000 characters and the map context to 2,000 characters of JSON;
  - the model can only call the 5 data tools, `search_docs`, `out_of_scope` and the map tools; the
    MCP file tools (`inspect_csv`, `apportion_csv`) are never offered;
  - map actions are checked twice and capped at 5 per answer;
  - `<tool_code>` arguments go through `ast.literal_eval`, never `eval`.
- **No XSS.** Model text is escaped before markdown formatting (`renderMarkdown`, tested with an
  `<img onerror>` payload), and every `innerHTML` in the new code takes escaped values.
- **No secrets** in tracked files (scanned).
- **Optional: personal paths.** Absolute local paths that include the username appear in `README.md`
  (the original task notes) and `docs/MCP_EXAMPLES.md` (an example MCP config). Replace them with
  placeholders if the repository is public.

### Performance
- **Good.**
  - The prompt cache is kept: the opening and history stay byte-identical, with
    `preserve_thinking`.
  - Tool results are compacted, so the model never reads more than ~8,000 characters per result.
  - Doc search embeds in a worker thread with a DuckDB cursor per search.
  - Measured: first visible step median 1.0 s, median answer 12.0 s.
- **FYI: one turn at a time.** The service handles one turn at a time, which is right for one local
  user (spec). Serving several users would need a different model-server setup.
- **Nit: repeated join.** `LLMClient.stream` re-joins the raw text on every chunk until it finds the
  tool name. That's at most a few dozen short joins per reply, so it doesn't matter in practice.

## Follow-ups (not blocking v1)

| # | Item | Type |
|---|---|---|
| 1 | Resolve typed codes ("ZIP 36067") in the service to remove the remaining eval misses | Correctness |
| 2 | Split `Agent.run_turn` into per-kind handlers | Readability |
| 3 | Share one table of action-check cases between Python and JS | Architecture |
| 4 | Remove `onEvent` from `initChat` | Dead code |
| 5 | Placeholders for personal paths in README/MCP docs | Hygiene |
| 6 | A fresh phone-width end-to-end pass of all 7 stories (T17) | Verification |
