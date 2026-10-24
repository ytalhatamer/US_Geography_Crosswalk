# Eval results and tuning log

Each round: what changed, then the scores from `caffeinate -i .venv-llm/bin/python -m evals.run`
(47 cases, real model, expected numbers resolved live from the API). Full reports are in
`evals/reports/`. Targets come from the spec (docs/specs/local-chatbot.md, "Success criteria").

| Criterion | Target |
|---|---|
| numbers (within 0.1 percentage point of the API) | ≥ 95% |
| ambiguity (both meanings named) | 100% |
| citations (a passage with the answer cited) | ≥ 90% |
| actions (expected map action, valid arguments) | ≥ 95% |
| out_of_scope (exactly the fixed message, nothing run) | 100% |
| not_refused (in-scope cases answered) | 100% |
| first event within 3 s, data questions | ≥ 90% of cases |
| typical full answer | median ≤ 25 s |

## Baseline (2026-10-24, report 2026-10-24T2131Z)

An earlier attempt ran while the Mac drifted into maintenance sleep, which paused it for most of an hour;
evals now run under `caffeinate -i`.

| numbers | ambiguity | citations | actions | out_of_scope | not_refused | first event ≤ 3 s | median answer |
|---|---|---|---|---|---|---|---|
| 11/12 (92%) | 4/4 | 8/8 | 5/7 (71%) | 7/7 | 37/40 (92%) | 8% (median 3.2 s, p90 6.3 s) | 12.1 s |

Failures and causes:
- **data-cook-reverse** (share of Cook County in ZIP 60614): the model crosswalked the county into 1,300+ ZIPs, didn't see 60614 among the top rows and ran into the 6-step limit.
- **data-jobs-apportion, ui-multi-zip**: after apportion/crosswalk the model asked "would you like me to show this on the map?" instead of calling show_result.
- **in-hello, in-excel-zeros**: refused ("Hello!", Excel dropping leading zeros).
- **Speed**: the first tool step appeared only once the model had written the whole call.

## Round 1

Changes:
1. Prompt: for the share of a big area inside a smaller one, call get_overlaps on the smaller area and read share_of_target_population.
2. Service: after a successful crosswalk/apportion, the service sends show_result itself (same query; checked; respects the map-control toggle) and tells the model the result is already shown. A duplicate show_result from the model is ignored.
3. Prompt and out_of_scope description: greetings, thanks and "what can you do?" get an introduction; questions about these codes in Excel/CSV are in scope.
4. Service: a "preparing" tool step is sent as soon as the tool name appears in the stream.

Scores (report 2026-10-24T2153Z, 12.6 min):

| numbers | ambiguity | citations | actions | out_of_scope | not_refused | first event ≤ 3 s | median answer |
|---|---|---|---|---|---|---|---|
| **12/12** | **4/4** | **8/8** | **7/7** | **7/7** | **40/40** | 8% (median 3.2 s, p90 4.6 s) | **13.1 s** (p90 23.5 s) |

All 47 cases pass; every accuracy, scope and map target is met.

## Not met: first visible event within 3 s

Data questions show their first step after a median 3.2 s (p90 4.6 s, down from 6.3 s); most land at
3.0–3.1 s or 4.5 s. The Ask tab shows a typing indicator at once, but the spec counts text or a tool step.

Cause, measured on a raw model stream: `mlx_lm.server` sends nothing while the model writes a tool call.
The first chunk (at 3.3 s for "What share of ZIP 36022's population lives in Elmore County?") already
holds the complete call: ~1 s reading the new part of the prompt, then ~2 s writing a ~45-token call at
~20 tokens/s. So the early "preparing" step (round 1, change 4) can only fire when a reply streams its
call as text, which cuts the slow tail but not the median. mlx_lm.server 0.32 has no option to stream
tool-call text.

Per the plan, tuning stopped here rather than lowering the bar. Options:
1. **Speculative decoding** (`mlx_lm.server --draft-model`, a small Qwen draft model): faster writing,
   likely ~2–2.5 s first events. Needs a model download and a re-measure (ask first).
2. **Stream the call text** by wrapping `mlx_lm.server`'s generation (a small local server change), so
   the "preparing" step fires a few tokens into the call (~1.5 s). More code to maintain.
3. **Count the typing indicator** as the first visible event: changes the spec's definition, so only
   with your agreement.
