"""Pure scoring for the chat evals: no network, no model (unit-tested in evals/tests).

A case's `expect` may hold any of these checks; each one is scored on its own criterion:
  numbers     list of truths [{kind: share|value, value: float}]  -> numbers  (share: within 0.1 pp)
  ambiguous   names that must all appear                          -> ambiguity
  text        regexes that must all appear                        -> text
  tool_args   {tool, args}: some tool call with these arguments   -> method
  cite        heading substrings; one citation must contain one   -> citations
  actions     [{tool, args?} or {any_of: [...]}]: each must occur  -> actions
  out_of_scope true: exactly the fixed message, no tools/actions   -> out_of_scope
Every case that isn't out_of_scope is also scored on `not_refused` (no false refusals).
"""
from __future__ import annotations

import json
import re

OUT_OF_SCOPE_MESSAGE = ("This question is out of scope. I can help with US geography crosswalks "
                        "(areas, overlaps and shares) and with how this app works.")
NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(\s*%)?")


def parse_events(body: str) -> list[tuple[str, dict]]:
    out = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in fields and "data" in fields:
            out.append((fields["event"], json.loads(fields["data"])))
    return out


def summarize(events: list[tuple[str, dict]]) -> dict:
    done = next((d for t, d in events if t == "done"), {})
    return {
        "text": "".join(d["delta"] for t, d in events if t == "text"),
        "tools": [d for t, d in events if t == "tool" and d.get("status") in ("done", "error")],
        "actions": [d for t, d in events if t == "action"],
        "citations": [d["source"] for t, d in events if t == "citation"],
        "error": next((d for t, d in events if t == "error"), None),
        "out_of_scope": bool(done.get("out_of_scope")),
        "steps": done.get("steps"),
    }


def numbers_in(text: str) -> list[tuple[float, bool]]:
    """(value, is_percent) for every number in the text; "1,500" -> 1500.0, "46.8%" -> (46.8, True)."""
    return [(float(whole.replace(",", "") + (frac or "")), bool(pct)) for whole, frac, pct in NUMBER.findall(text)]


def has_share(text: str, share: float, tolerance_pp: float = 0.1) -> bool:
    return any(pct and abs(v - share * 100) <= tolerance_pp + 1e-9 for v, pct in numbers_in(text))


def has_value(text: str, value: float) -> bool:
    """A count or value: exact to the integer for big numbers, to 0.01 for small ones."""
    tolerance = 0.5 if abs(value) >= 100 else 0.01
    return any(not pct and abs(v - value) <= tolerance for v, pct in numbers_in(text))


def _subset(args: dict, expected: dict) -> bool:
    return all(args.get(k) == v for k, v in expected.items())


def _has_action(actions: list[dict], want: dict) -> bool:
    options = want.get("any_of", [want])
    return any(a["tool"] == o["tool"] and _subset(a.get("args", {}), o.get("args", {})) for o in options for a in actions)


def score(expect: dict, result: dict, truths: dict | None = None) -> dict[str, bool]:
    """criterion -> passed, for one case. `truths` maps numbers[i] index -> resolved truth."""
    out: dict[str, bool] = {}
    text = result["text"]
    if expect.get("out_of_scope"):
        out["out_of_scope"] = (result["out_of_scope"] and text.strip() == OUT_OF_SCOPE_MESSAGE
                               and not result["tools"] and not result["actions"])
        return out
    out["not_refused"] = not result["out_of_scope"] and result["error"] is None
    if "numbers" in expect:
        truths = truths or {}
        ok = []
        for i, spec in enumerate(expect["numbers"]):
            truth = truths.get(i)
            if truth is None:
                ok.append(False)
            elif truth["kind"] == "share":
                ok.append(has_share(text, truth["value"]))
            else:
                ok.append(has_value(text, truth["value"]))
        out["numbers"] = all(ok)
    if "ambiguous" in expect:
        out["ambiguity"] = all(re.search(re.escape(n), text, re.I) for n in expect["ambiguous"])
    if "text" in expect:
        out["text"] = all(re.search(rx, text, re.I) for rx in expect["text"])
    if "tool_args" in expect:
        want = expect["tool_args"]
        out["method"] = any(t["name"] == want["tool"] and _subset(t.get("args", {}), want.get("args", {}))
                            for t in result["tools"])
    if "cite" in expect:
        out["citations"] = any(sub.lower() in c.lower() for c in result["citations"] for sub in expect["cite"])
    if "actions" in expect:
        out["actions"] = all(_has_action(result["actions"], want) for want in expect["actions"])
    return out
