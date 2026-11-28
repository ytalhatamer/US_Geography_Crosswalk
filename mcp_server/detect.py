"""Pure helpers for the rollup assistant: spot GEOID columns and suggest sum vs mean.

No network or file access here; the toolkit feeds these functions and checks candidates
against the API.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from pipeline.registry import GEOGRAPHIES

DIGITS = re.compile(r"\d+")
CODE = re.compile(r"[0-9A-Za-z-]+")  # digits, plus letters/hyphens in state legislative district codes

# Column-name hints, matched against the words of a lowercase column name.
ID_HINTS = {
    "ZCTA": {"zip", "zcta", "zipcode", "zcta5", "postal"},
    "County": {"county", "cnty", "countyfips"},
    "CensusTract": {"tract", "tractce"},
    "CensusBlockGroup": {"bg", "blockgroup", "blkgrp"},
    "Place": {"place", "city"},
    "UnifiedSchoolDistrict": {"district", "lea", "unsd", "sd"},
    "ElementarySchoolDistrict": {"district", "lea", "elsd", "sd"},
    "SecondarySchoolDistrict": {"district", "lea", "scsd", "sd"},
    "PUMA": {"puma"},
    "CBSA": {"cbsa", "msa", "metro"},
    "CD119": {"cd", "congress", "congressional"},
    "CD120": {"cd", "congress", "congressional"},
    "SLDU": {"sldu", "senate", "upper", "legislative", "sld"},
    "SLDL": {"sldl", "house", "assembly", "lower", "legislative", "sld"},
}
GENERIC_ID_HINTS = {"geoid", "geo", "id", "code", "fips"}
# Checked before SUM_HINTS: "median_household_income" is an average, "total_income" a sum.
MEAN_HINTS = {"rate", "pct", "percent", "percentage", "share", "median", "mean", "avg", "average",
              "per", "ratio", "index", "density", "prop", "proportion"}
SUM_HINTS = {"count", "total", "pop", "population", "households", "units", "num", "number",
             "sum", "people", "persons", "jobs", "employment", "cases", "dollars", "amount"}
MISSING = {"", "na", "n/a", "null", "none", "-", "."}
# Measures whose values can look like codes (a median income of 36067 is also a ZIP).
MEASURE_WORDS = MEAN_HINTS | SUM_HINTS | {"income", "value", "price", "cost", "salary", "wage", "age",
                                         "year", "rent", "spending", "revenue"}


def words(name: str) -> set[str]:
    """'Median_HH_Income2022' -> {'median', 'hh', 'income'}."""
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    return {w for w in re.split(r"[^a-z]+", spaced.lower()) if w}


@dataclass(frozen=True)
class IdCandidate:
    geo_type: str
    digits: int
    padded: int        # values that need a leading zero restored
    name_hint: bool    # the column name mentions this geography


def fits(geo, value: str) -> bool:
    """value has the shape of a `geo` GEOID, allowing one dropped leading zero."""
    n = geo.geoid_length
    return len(value) in (n, n - 1) and re.fullmatch(geo.geoid_pattern, pad(value, n)) is not None


def looks_like_geoid(query: str) -> bool:
    """A digit string, or a full code of a geography that allows letters (e.g. VT SLDL 50A-1)."""
    q = query.strip()
    return bool(DIGITS.fullmatch(q)) or any(
        not g.numeric and re.fullmatch(g.geoid_pattern, q.upper()) for g in GEOGRAPHIES)


def id_candidates(column: str, values: list[str]) -> list[IdCandidate]:
    """Geography types whose GEOID shape fits these values (allowing one dropped leading zero).

    Several types can fit: County, ZCTA, CBSA and state legislative districts are all 5
    characters, so all come back and the caller must check the codes against the API (and
    usually ask the user).
    """
    vals = [v.strip() for v in values if v and v.strip()]
    if not vals or not all(CODE.fullmatch(v) for v in vals):
        return []
    name_words = words(column)
    out = []
    for geo in GEOGRAPHIES:
        n = geo.geoid_length
        if all(fits(geo, v) for v in vals):
            out.append(IdCandidate(geo.token, n, sum(len(v) == n - 1 for v in vals),
                                   bool(name_words & ID_HINTS.get(geo.token, set()))))
    return sorted(out, key=lambda c: (not c.name_hint, c.padded > 0, c.geo_type))


def has_id_name(column: str) -> bool:
    return bool(words(column) & (GENERIC_ID_HINTS | set().union(*ID_HINTS.values())))


def is_id_column(column: str, values: list[str]) -> bool:
    """Could hold GEOIDs: digit codes of a GEOID length, not named like a measure, and either
    named like an ID or all distinct. The caller still confirms against the API."""
    if not id_candidates(column, values):
        return False
    name = words(column)
    if name & MEASURE_WORDS and not has_id_name(column):
        return False
    filled = [v.strip() for v in values if v and v.strip()]
    return has_id_name(column) or len(set(filled)) == len(filled)


def pad(geoid: str, digits: int) -> str:
    return geoid.strip().upper().zfill(digits)


def parse_number(value: str | None) -> float | None:
    v = (value or "").strip().replace(",", "").replace("$", "")
    if v.lower() in MISSING:
        return None
    try:
        return float(v.rstrip("%"))
    except ValueError:
        return None


@dataclass(frozen=True)
class MethodSuggestion:
    method: str   # "sum" | "mean"
    reason: str


def suggest_method(column: str, values: list[str]) -> MethodSuggestion | None:
    """Counts are summed, rates/medians/averages are averaged. None for non-numeric columns."""
    filled = [v for v in values if v and v.strip().lower() not in MISSING]
    nums = [parse_number(v) for v in filled]
    if not filled or any(n is None for n in nums):
        return None
    w = words(column)
    if w & MEAN_HINTS:
        return MethodSuggestion("mean", f"name suggests a rate or average ({', '.join(sorted(w & MEAN_HINTS))})")
    if any(v.strip().endswith("%") for v in filled):
        return MethodSuggestion("mean", "values are percentages")
    if w & SUM_HINTS:
        return MethodSuggestion("sum", f"name suggests a count ({', '.join(sorted(w & SUM_HINTS))})")
    if all(0 <= n <= 1 for n in nums) and any(0 < n < 1 for n in nums):
        return MethodSuggestion("mean", "all values are between 0 and 1, like proportions")
    if all(n >= 0 and float(n).is_integer() for n in nums):
        return MethodSuggestion("sum", "non-negative whole numbers, like counts")
    return MethodSuggestion("mean", "fractional values that don't look like counts; confirm with the user")
