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

## First visible event: why it missed in round 1

Data questions showed their first step after a median 3.2 s. Measured on a raw stream, stock
`mlx_lm.server` sends nothing while the model writes a tool call: the first chunk (3.3 s) already held
the complete call (~1 s reading the question, ~2 s writing a ~45-token call). Options were a draft model,
streaming the call text, or redefining the metric; the user chose **streaming the call text**.

## Round 2: tool calls stream as text

Change: `agent_service/model_server.py` starts the stock `mlx_lm.server` with the tokenizer's tool-call
parser switched off (one property; mlx-lm is not modified). The chat template still gets the tool
definitions, but the call's text now streams; the client holds it back from the user, shows a
"preparing" step as soon as the tool name appears, and parses Qwen's text format. `scripts/start_all.sh`
uses the launcher. Raw stream: `<tool_call>` at 0.91 s, tool name complete at 1.30 s (was 3.30 s).

Scores (report 2026-10-24T2217Z): first event median **1.0 s**, p90 1.3 s, **92% within 3 s (met)**;
median answer 12.6 s; numbers 12/12, citations 8/8, actions 7/7, out_of_scope 7/7, not_refused 40/40;
**ambiguity 3/4**: "Which counties does 01007 overlap?" was looked up as a ZCTA only (the wording hinted
at a ZIP), so the county reading was never found.

## Round 3: bare codes are looked up without a type

Change: prompt says a bare code with no type word goes to find_geography without geo_type, even when the
wording hints at a type. Scores (2026-10-24T2230Z): ambiguity 4/4, first event 100% within 3 s, median
answer 12.0 s; **numbers 11/12**: for "income ... in ZIP 36003 and ZIP 36067" the model now looked the
typed ZIPs up without a type too, found New York counties with the same codes and asked instead of answering.

## Round 4: typed codes are used directly

Changes: the prompt separates typed codes (use directly, never ambiguous), bare codes (find_geography
without a type) and names. Every distinct crosswalk/apportion result is shown (a later one replaces an
earlier one in the browser), so an apportion after an exploratory crosswalk still reaches the map.
Scores (2026-10-24T2243Z): numbers 12/12, ambiguity 4/4, citations 8/8, actions 7/7, out_of_scope 7/7,
first event 100% within 3 s, median answer 12.2 s; **not_refused 39/40**: "Hello!" got the out-of-scope
message (it was answered in rounds 1-3).

## Round 5 (last allowed): out_of_scope must name a reason

Change: `out_of_scope` now requires a `reason` from a fixed list (general knowledge, other data, opinion,
coding or writing, instructions); a greeting fits none of them. The service ignores the value and still
sends the same fixed message. Spot check before the run: "Hello!" ×3, "Hi there", "Thanks!" answered;
weather and an injection attempt still refused.

Scores (report 2026-10-24T2255Z, 9.3 min): ambiguity 4/4, citations 8/8, actions 7/7, out_of_scope 7/7,
**not_refused 40/40**, first event median 1.0 s / p90 1.3 s / **100% within 3 s**, median answer **12.0 s**;
**numbers 11/12 (92%, target 95%)**: "Which place covers most of ZIP 36067's population?" was again
looked up as a bare code and the model asked "ZCTA 36067 or Onondaga County, NY?".

## Where it stands after the 5 allowed rounds

| Criterion | Round 1 | Round 2 | Round 3 | Round 4 | Round 5 |
|---|---|---|---|---|---|
| numbers | 12/12 | 12/12 | 11/12 | 12/12 | 11/12 |
| ambiguity | 4/4 | 3/4 | 4/4 | 4/4 | 4/4 |
| citations | 8/8 | 8/8 | 8/8 | 8/8 | 8/8 |
| actions | 7/7 | 7/7 | 7/7 | 7/7 | 7/7 |
| out_of_scope | 7/7 | 7/7 | 7/7 | 7/7 | 7/7 |
| not_refused | 40/40 | 40/40 | 40/40 | 39/40 | 40/40 |
| first event ≤ 3 s | 8% | 92% | 100% | 100% | 100% |
| median answer | 13.1 s | 12.6 s | 12.0 s | 12.2 s | 12.0 s |

Since calls stream as text (round 2), speed is met on every run. Each run has 0 or 1 failures, each time
in a different case, all of one kind: the model reading a typed code ("ZIP 36067") as bare (or the
reverse) or refusing a greeting. These are run-to-run variations of the model's reading, not missing
features. Per the plan, tuning stopped at 5 rounds rather than lowering the bar. Next options:
1. **Resolve typed codes in the service:** detect "ZIP 36067", "county 01001", "tract …" in the question
   and add them to the user message as resolved areas (like the map context), so the model never has to
   decide whether a typed code is ambiguous. Deterministic; small code change.
2. **Temperature 0** for tool-choice steps: less run-to-run variation, possibly blander answers.
3. **Repeat runs** (e.g. 3 per change) to measure variance before judging a single-case difference.
