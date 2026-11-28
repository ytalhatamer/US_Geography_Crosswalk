"""Map tools: what the model can do to the map and the overlap list (ARCHITECTURE.md section 9.3).

They never run on the server. A call becomes an `action` event; the browser validates it and
calls the app's own functions; the model only gets {"status": "sent"} back. At most
MAX_ACTIONS per turn.
"""
from __future__ import annotations

import re

# Same tokens, GEOID lengths and letter-code patterns as pipeline/registry.py (tests/test_ui_tools.py checks).
GEOID_LENGTHS = {"CensusBlockGroup": 12, "CensusTract": 11, "ZCTA": 5, "County": 5, "Place": 7,
                 "UnifiedSchoolDistrict": 7, "ElementarySchoolDistrict": 7, "SecondarySchoolDistrict": 7,
                 "PUMA": 7, "CBSA": 5, "CD119": 4, "CD120": 4, "SLDU": 5, "SLDL": 5}
LETTER_CODES = {"SLDU": r"\d{2}[0-9A-Z-]{3}", "SLDL": r"\d{2}[0-9A-Z-]{3}"}  # e.g. VT 50A-1
WEIGHTS = ("Population", "HousingUnits", "LandArea")
MAX_ACTIONS = 5
MAX_RESULT_IDS = 500     # per show_result query (the browser re-runs it against the API)
SENT = '{"status":"sent"}'
# With "Let the assistant control the map" off, actions become buttons the user may click.
SUGGESTED = ('{"status":"suggested","note":"Map control is off: the user sees a button to apply this. '
             'Say they can click it; don\'t say the map changed."}')

GEO = {"type": "string", "enum": list(GEOID_LENGTHS)}
GEOID = {"type": "string", "pattern": "^[0-9A-Z-]{4,12}$",
         "description": "Full GEOID with leading zeros (ZCTA/County/CBSA 5, Place/PUMA/school districts 7, "
                        "tract 11, block group 12, congressional district 4 digits; state legislative "
                        "district 5 characters, may contain letters, e.g. 50A-1)"}


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required,
                       "additionalProperties": False}}}


UI_TOOLS = [
    _tool("select_area", "Map: select an area, like clicking it. The map zooms to it and the overlap list "
          "loads every geography it overlaps. Use it when the answer is about one area.",
          {"geo_type": GEO, "geoid": GEOID}, ["geo_type", "geoid"]),
    _tool("set_layer", "Map: switch the map layer the user clicks on.", {"geo_type": GEO}, ["geo_type"]),
    _tool("show_overlaps", "Map: draw every area of one geography that overlaps the selected area, shaded "
          "by share, and mark that section of the overlap list. Use it for long lists instead of writing "
          "them out. Needs a selected area (select_area first if none is selected).",
          {"target": GEO, "weight": {"type": "string", "enum": list(WEIGHTS)}}, ["target"]),
    _tool("focus_list", "Map: scroll the overlap list to one geography's section; expand=true shows all rows.",
          {"target": GEO, "expand": {"type": "boolean"}}, ["target"]),
    _tool("set_view", "Map: change shading weight, or whether percentages show the share of the selected "
          "area (afact) or of the other area (reverse).",
          {"weight": {"type": "string", "enum": list(WEIGHTS)}, "mode": {"type": "string", "enum": ["afact", "reverse"]}},
          []),
    _tool("highlight", "Map: outline a set of areas of one geography, e.g. the targets of a result.",
          {"geo_type": GEO, "geoids": {"type": "array", "items": GEOID, "maxItems": 500},
           "label": {"type": "string"}}, ["geo_type", "geoids"]),
    _tool("fit_map", "Map: zoom to a set of areas.",
          {"geo_type": GEO, "geoids": {"type": "array", "items": GEOID, "maxItems": 500}}, ["geo_type", "geoids"]),
    _tool("clear_selection", "Map: clear the selection and the drawn overlaps.", {}, []),
    _tool("show_result", "Map: show a crosswalk or apportion result for many areas as a full table (with a CSV "
          "download) and shade the target areas on the map. Pass the same query you ran, never the result "
          "rows: kind crosswalk with ids, or kind apportion with values and method. The browser runs it.",
          {"kind": {"type": "string", "enum": ["crosswalk", "apportion"]}, "source": GEO, "target": GEO,
           "ids": {"type": "array", "items": GEOID, "maxItems": MAX_RESULT_IDS},
           "values": {"type": "object", "additionalProperties": {"type": "number"},
                      "description": "Source GEOID -> value (apportion)"},
           "weight": {"type": "string", "enum": list(WEIGHTS)},
           "method": {"type": "string", "enum": ["sum", "mean"]}},
          ["kind", "source", "target"]),
]
UI_TOOL_NAMES = frozenset(t["function"]["name"] for t in UI_TOOLS)

NO_BOUNDARIES: set[str] = set()                # listed in the overlap list, but not drawable (all have tiles)
GEO_ARGS = {"select_area": "geo_type", "set_layer": "geo_type", "show_overlaps": "target",
            "focus_list": "target", "highlight": "geo_type", "fit_map": "geo_type"}
DRAWS = {"select_area", "set_layer", "show_overlaps", "highlight", "fit_map"}


def _geoid_problem(token: str, geoid) -> str | None:
    pattern = LETTER_CODES.get(token, rf"\d{{{GEOID_LENGTHS[token]}}}")
    if isinstance(geoid, str) and re.fullmatch(pattern, geoid):
        return None
    shape = "5-character" if token in LETTER_CODES else f"{GEOID_LENGTHS[token]}-digit"
    return (f"{geoid!r} is not a {shape} {token} GEOID; "
            "use a GEOID from a tool result, with its leading zeros")


def _check_result(args: dict) -> str | None:
    kind, source, target = args.get("kind"), args.get("source"), args.get("target")
    if kind not in ("crosswalk", "apportion"):
        return "kind must be crosswalk or apportion"
    for token in (source, target):
        if token not in GEOID_LENGTHS:
            return f"unknown geography {token!r}; use one of {', '.join(GEOID_LENGTHS)}"
    if source == target:
        return "source and target must differ"
    if kind == "crosswalk":
        ids = args.get("ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_RESULT_IDS:
            return f"crosswalk needs ids: a list of 1 to {MAX_RESULT_IDS} source GEOIDs"
    else:
        values = args.get("values")
        if not isinstance(values, dict) or not 1 <= len(values) <= MAX_RESULT_IDS:
            return f"apportion needs values: 1 to {MAX_RESULT_IDS} source GEOIDs with a number each"
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values.values()):
            return "every value must be a number"
        ids = list(values)
    for geoid in ids:
        if problem := _geoid_problem(source, geoid):
            return problem
    if args.get("weight") not in (None, *WEIGHTS):
        return f"unknown weight {args['weight']!r}"
    if args.get("method") not in (None, "sum", "mean"):
        return "method must be sum or mean"
    return None


def check_action(name: str, args: dict) -> str | None:
    """Why the browser would refuse this action (the same rules as frontend/js/actions.js), or None.

    Checked here too so the model hears about it and doesn't tell the user it worked."""
    if name == "show_result":
        return _check_result(args)
    token = args.get(GEO_ARGS[name]) if name in GEO_ARGS else None
    if name in GEO_ARGS:
        if token not in GEOID_LENGTHS:
            return f"unknown geography {token!r}; use one of {', '.join(GEOID_LENGTHS)}"
        if name in DRAWS and token in NO_BOUNDARIES:
            return f"{token} has no map boundaries yet, so it can't be drawn; describe it in words instead"
    ids = [args.get("geoid")] if name == "select_area" else args.get("geoids") if name in ("highlight", "fit_map") else []
    if name in ("highlight", "fit_map") and (not isinstance(ids, list) or not 1 <= len(ids) <= 500):
        return "geoids must be a list of 1 to 500 GEOIDs"
    for geoid in ids:
        if problem := _geoid_problem(token, geoid):
            return problem
    if args.get("weight") not in (None, *WEIGHTS):
        return f"unknown weight {args['weight']!r}"
    if args.get("mode") not in (None, "afact", "reverse"):
        return f"unknown mode {args['mode']!r}"
    if name == "set_view" and args.get("weight") is None and args.get("mode") is None:
        return "set_view needs a weight or a mode"
    return None
