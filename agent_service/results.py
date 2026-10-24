"""Shrink tool results before the model reads them.

The model reads new prompt text at ~90 tokens/s, so a 1,332-row result would cost minutes, and a
blind character cut would hand it partial JSON. Instead each result keeps its exact counts and
totals plus its most important rows, and says how many rows were left out; the map and overlap
list (which fetch the full data from the API themselves) show the rest.
"""
from __future__ import annotations

import json

TOP_ROWS = 5            # per geography in get_overlaps
TOP_ROWS_ALL = 2        # per geography when more than 3 geographies were requested
TOP_TABLE = 10          # crosswalk / apportion rows
TOP_IDS = 20            # not_found / zero_weight lists
MAX_LIST = 20           # any other list (fallback)
MAX_CHARS = 8000        # last resort, after compaction
SHARE_FIELDS = {"population_share", "housing_share", "land_share", "share_of_target_population",
                "afact", "afact_geocorr", "afact_reverse"}
NO_BOUNDARIES = {"CD120"}   # listed, but the map can't draw it
NOTE = ("Only the top rows are listed; counts and totals are exact. Don't list more rows in the "
        "answer: give the count and the top few, and show the full list on the map.")


def _round(row: dict) -> dict:
    return {k: (round(v, 4) if k in SHARE_FIELDS and isinstance(v, float) else v)
            for k, v in row.items() if v is not None or k == "geoid"}


def _ids(values):
    if isinstance(values, list) and len(values) > TOP_IDS:
        return {"count": len(values), "first": values[:TOP_IDS]}
    return values


def _overlaps(result: dict) -> tuple[dict, bool]:
    targets = result.get("targets", [])
    top = TOP_ROWS_ALL if len(targets) > 3 else TOP_ROWS
    cut = False
    for target in targets:
        rows = target.get("rows", [])
        if len(rows) > top:
            target["more"] = target.get("more", 0) + len(rows) - top
            rows = rows[:top]
        target["rows"] = [_round(r) for r in rows]
        cut |= target.get("more", 0) > 0
    # A tool result is where the model looks next, so the map step is spelled out here.
    shown = [t["geo_type"] for t in targets if t.get("count") and t["geo_type"] not in NO_BOUNDARIES]
    if shown:
        result["map"] = (f"Show them: call show_overlaps with target {' or '.join(shown[:3])}"
                         f" (select_area {result.get('geo_type')} {result.get('geoid')} first if it isn't selected).")
    return result, cut


def _crosswalk(result: dict) -> tuple[dict, bool]:
    rows = result.get("rows", [])
    total = len(rows) + result.get("more", 0)
    if len(rows) > TOP_TABLE:
        rows = sorted(rows, key=lambda r: -(r.get("afact") or 0))[:TOP_TABLE]
    result.update(rows=[_round(r) for r in rows], total_rows=total, more=total - len(rows),
                  not_found=_ids(result.get("not_found", [])))
    if total:
        result["map"] = ("Show the full result: call show_result with kind crosswalk and the same source, "
                         "target and ids.")
    return result, result["more"] > 0


def _apportion(result: dict) -> tuple[dict, bool]:
    rows = result.get("results", [])
    total = len(rows) + result.get("more", 0)
    if len(rows) > TOP_TABLE:
        rows = sorted(rows, key=lambda r: -(r.get("value") or 0))[:TOP_TABLE]
    result.update(results=rows, total_results=total, more=total - len(rows),
                  not_found=_ids(result.get("not_found", [])), zero_weight=_ids(result.get("zero_weight", [])))
    if total:
        result["map"] = ("Show the full result: call show_result with kind apportion and the same source, "
                         "target, values and method.")
    return result, result["more"] > 0


def _trim_lists(value, cut: list[bool]):
    """Fallback for any other result: keep the first MAX_LIST items of every list."""
    if isinstance(value, dict):
        return {k: _trim_lists(v, cut) for k, v in value.items()}
    if isinstance(value, list):
        if len(value) > MAX_LIST:
            cut[0] = True
            return [_trim_lists(v, cut) for v in value[:MAX_LIST]] + [f"... {len(value) - MAX_LIST} more"]
        return [_trim_lists(v, cut) for v in value]
    return value


SHAPERS = {"get_overlaps": _overlaps, "crosswalk": _crosswalk, "apportion": _apportion}


def compact(tool: str, text: str) -> str:
    """The text the model reads for a successful tool result (valid JSON whenever the input was)."""
    try:
        result = json.loads(text)
    except ValueError:
        return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + f"... ({len(text)} characters in total)"
    if tool in SHAPERS and isinstance(result, dict):
        result, cut = SHAPERS[tool](result)
    else:
        flag = [False]
        result, cut = _trim_lists(result, flag), flag[0]
    if cut and isinstance(result, dict):
        result["note"] = NOTE
    out = json.dumps(result, separators=(",", ":"))
    if len(out) > MAX_CHARS:                     # still too big: trim every list, keep it valid JSON
        flag = [False]
        result = _trim_lists(result, flag)
        if isinstance(result, dict):
            result["note"] = NOTE
        out = json.dumps(result, separators=(",", ":"))
    return out
