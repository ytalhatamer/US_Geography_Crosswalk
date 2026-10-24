"""Run the chat evals against the live services and score them against the spec's targets.

    scripts/start_all.sh                                   # API, model server, chat service
    caffeinate -i .venv-llm/bin/python -m evals.run        # all cases (~15 min; caffeinate keeps the Mac
                                                           # awake, or idle sleep pauses the run)
    .venv-llm/bin/python -m evals.run --only docs- oos-    # cases whose id starts with these

Expected numbers are resolved live from the API (never hard-coded). Each case starts a new
conversation. Writes evals/reports/<UTC time>.md and .json and prints the summary.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import yaml

from evals.scoring import parse_events, score, summarize

HERE = Path(__file__).resolve().parent
API = os.environ.get("CROSSWALK_API_URL", "http://127.0.0.1:8000").rstrip("/") + "/api/v1"
CHAT = os.environ.get("CHAT_URL", "http://127.0.0.1:8001").rstrip("/")
TARGETS = {"numbers": 0.95, "ambiguity": 1.0, "citations": 0.90, "actions": 0.95,
           "out_of_scope": 1.0, "not_refused": 1.0, "method": None, "text": None}
FIRST_EVENT_S, FIRST_EVENT_SHARE, TYPICAL_TOTAL_S = 3.0, 0.90, 25.0


# ---- ground truth from the API ----------------------------------------------------------------

def resolve_number(api: httpx.Client, spec: dict) -> dict:
    if "share" in spec:
        s = spec["share"]
        rows = api.get(f"/crosswalk/{s['source']}/{s['target']}",
                       params={"ids": s["id"], "weight": s.get("weight", "Population")}).raise_for_status().json()["rows"]
        rows = [r for r in rows if r["target_geoid"]]
        row = (max(rows, key=lambda r: r["afact"] or 0) if s["target_id"] == "top"
               else next(r for r in rows if r["target_geoid"] == s["target_id"]))
        return {"kind": "share", "value": row[s.get("field", "afact")]}
    if "total" in spec:
        s = spec["total"]
        rows = api.get(f"/crosswalk/{s['source']}/County",
                       params={"ids": s["id"], "weight": s["weight"]}).raise_for_status().json()["rows"]
        return {"kind": "value", "value": sum(r["weight_value"] for r in rows)}
    s = spec["apportion"]
    body = {k: s[k] for k in ("source", "target", "values", "method")} | {"weight": s.get("weight", "Population")}
    results = api.post("/apportion", json=body).raise_for_status().json()["results"]
    return {"kind": "value", "value": next(r["value"] for r in results if r["target_geoid"] == s["target_id"])}


def resolve_ambiguous(api: httpx.Client, code: str) -> list[str]:
    """The distinctive first word of each meaning, e.g. 01001 -> ["Agawam", "Autauga"]."""
    matches = api.get(f"/geoids/{code}").raise_for_status().json()["matches"]
    return [re.split(r"[ ,]", m["name"])[0] for m in matches]


# ---- one case against the chat service ----------------------------------------------------------

def ask(chat: httpx.Client, case: dict) -> tuple[list[tuple[str, dict]], float | None, float]:
    chat.post("/chat/reset").raise_for_status()
    body = {"message": case["question"], "map_context": case.get("map_context"),
            "map_control": case.get("map_control", True)}
    started, first, raw = time.perf_counter(), None, []
    with chat.stream("POST", "/chat", json=body) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if first is None and line.startswith("event: ") and line[7:] in ("text", "tool", "plan", "action"):
                first = time.perf_counter() - started
            raw.append(line)
    return parse_events("\n".join(raw)), first, time.perf_counter() - started


def run_case(api: httpx.Client, chat: httpx.Client, case: dict) -> dict:
    expect = dict(case.get("expect") or {})
    if "ambiguous_code" in expect:
        expect["ambiguous"] = resolve_ambiguous(api, expect.pop("ambiguous_code"))
    truths = {i: resolve_number(api, spec) for i, spec in enumerate(expect.get("numbers", []))}
    events, first, total = ask(chat, case)
    result = summarize(events)
    checks = score(expect, result, truths)
    return {"id": case["id"], "category": case["category"], "question": case["question"], "checks": checks,
            "passed": all(checks.values()), "first_event_s": first, "total_s": total,
            "truths": {str(i): t for i, t in truths.items()}, "expect_resolved": expect,
            "text": result["text"], "tools": [(t["name"], t.get("args")) for t in result["tools"]],
            "actions": [(a["tool"], a.get("args")) for a in result["actions"]],
            "citations": result["citations"], "error": result["error"]}


# ---- report -----------------------------------------------------------------------------------

def pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def summary(results: list[dict]) -> dict:
    rates = {}
    for criterion, target in TARGETS.items():
        scored = [r["checks"][criterion] for r in results if criterion in r["checks"]]
        if scored:
            rate = sum(scored) / len(scored)
            rates[criterion] = {"passed": sum(scored), "total": len(scored), "rate": rate, "target": target,
                                "met": None if target is None else rate >= target - 1e-9}
    firsts = [r["first_event_s"] for r in results if r["category"] == "data" and r["first_event_s"] is not None]
    totals = [r["total_s"] for r in results]
    fast = sum(f <= FIRST_EVENT_S for f in firsts) / len(firsts) if firsts else 0.0
    speed = {"first_event_median": statistics.median(firsts) if firsts else None,
             "first_event_p90": pct(firsts, 0.9) if firsts else None, "first_event_within_3s": fast,
             "first_event_met": fast >= FIRST_EVENT_SHARE,
             "total_median": statistics.median(totals), "total_p90": pct(totals, 0.9), "total_max": max(totals),
             "total_met": statistics.median(totals) <= TYPICAL_TOTAL_S}
    return {"rates": rates, "speed": speed, "cases": len(results), "passed": sum(r["passed"] for r in results)}


def markdown(results: list[dict], s: dict, started: str, seconds: float, model: str) -> str:
    lines = [f"# Chat eval report, {started}", "",
             f"Model `{model}` · {s['cases']} cases, {s['passed']} fully passed · run took {seconds / 60:.1f} min", "",
             "## Scores vs targets", "", "| Criterion | Passed | Rate | Target | Met |", "|---|---|---|---|---|"]
    for name, r in s["rates"].items():
        target = "—" if r["target"] is None else f"{r['target']:.0%}"
        met = "—" if r["met"] is None else ("yes" if r["met"] else "**no**")
        lines.append(f"| {name} | {r['passed']}/{r['total']} | {r['rate']:.0%} | {target} | {met} |")
    sp = s["speed"]
    lines += ["", "## Speed (after warm-up)", "",
              f"- First visible event, data questions: median {sp['first_event_median']:.1f} s, p90 {sp['first_event_p90']:.1f} s; "
              f"{sp['first_event_within_3s']:.0%} within 3 s (target ≥ 90%): **{'met' if sp['first_event_met'] else 'not met'}**",
              f"- Full answer, all cases: median {sp['total_median']:.1f} s (target ≤ 25 s: "
              f"**{'met' if sp['total_met'] else 'not met'}**), p90 {sp['total_p90']:.1f} s, max {sp['total_max']:.1f} s",
              "", "Not measured automatically: \"no number that didn't come from a tool result\" (the event stream "
              "doesn't carry tool results); spot-check the answers below.", "", "## Failures", ""]
    failures = [r for r in results if not r["passed"]]
    for r in failures:
        failed = ", ".join(k for k, v in r["checks"].items() if not v)
        lines += [f"- **{r['id']}** ({failed}): {r['question']}",
                  f"  - answer: {r['text'][:300].replace(chr(10), ' ')!s}",
                  f"  - tools: {r['tools']} · actions: {r['actions']} · citations: {r['citations'][:3]}"
                  + (f" · truths: {r['truths']}" if r["truths"] else "")]
    if not failures:
        lines.append("None.")
    lines += ["", "## All cases", "", "| Case | Category | Checks | First event | Total |", "|---|---|---|---|---|"]
    for r in results:
        checks = " ".join(f"{k}{'✓' if v else '✗'}" for k, v in r["checks"].items())
        first = "—" if r["first_event_s"] is None else f"{r['first_event_s']:.1f} s"
        lines.append(f"| {r['id']} | {r['category']} | {checks} | {first} | {r['total_s']:.1f} s |")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", nargs="*", default=[], help="run cases whose id starts with one of these")
    args = parser.parse_args()
    cases = [c for c in yaml.safe_load((HERE / "cases.yaml").read_text())
             if not args.only or any(c["id"].startswith(p) for p in args.only)]
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%MZ")
    began = time.perf_counter()
    with httpx.Client(base_url=API, timeout=60) as api, httpx.Client(base_url=CHAT, timeout=600) as chat:
        health = chat.get("/health").json()
        if health["status"] != "ready":
            raise SystemExit(f"chat service is {health['status']}; start it with scripts/start_all.sh")
        results = []
        for i, case in enumerate(cases, 1):
            r = run_case(api, chat, case)
            results.append(r)
            mark = "pass" if r["passed"] else "FAIL " + ",".join(k for k, v in r["checks"].items() if not v)
            print(f"[{i:2d}/{len(cases)}] {r['id']:24s} {r['total_s']:5.1f} s  {mark}", flush=True)
    s = summary(results)
    report = markdown(results, s, stamp, time.perf_counter() - began, health["model"]["name"])
    out = HERE / "reports"
    out.mkdir(exist_ok=True)
    (out / f"{stamp}.md").write_text(report)
    (out / f"{stamp}.json").write_text(json.dumps({"summary": s, "results": results}, indent=1, default=str))
    print("\n" + report.split("## Failures")[0])
    print(f"Report: {(out / f'{stamp}.md').relative_to(HERE.parent)}")


if __name__ == "__main__":
    main()
