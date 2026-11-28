"""Agent toolkit over the crosswalk REST API (/api/v1).

Plain async functions with structured results, shared by the MCP server (mcp_server/server.py)
and, later, the map chat service. Everything goes through the REST API, so the frozen backend
stays the single source of truth.
"""
from __future__ import annotations

import asyncio
import csv
import os
from collections import Counter, defaultdict
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from mcp_server import detect
from pipeline.registry import GEOGRAPHIES, GEOGRAPHY_BY_TOKEN, WEIGHTS

API_URL = os.environ.get("CROSSWALK_API_URL", "http://localhost:8000")
MAX_FILE_BYTES = 200 * 1024 * 1024
LOOKUP_CHUNK = 50_000        # POST /crosswalk limit
ID_SAMPLE = 60               # codes checked against the API per candidate geography
CONCURRENCY = 12
GEOID_LENGTHS = {g.geoid_length for g in GEOGRAPHIES}

Method = Literal["sum", "mean"]


class ApiCallError(Exception):
    """An API (or file) error with a stable code, so agents can react to it."""

    def __init__(self, status: int, code: str, detail: str, invalid_ids: list[str] | None = None):
        self.status, self.code, self.detail, self.invalid_ids = status, code, detail, invalid_ids or []
        super().__init__(str(self))

    def __str__(self) -> str:
        extra = f" invalid_ids={self.invalid_ids}" if self.invalid_ids else ""
        return f"{self.code}: {self.detail}{extra}"


# ---- result models (become MCP structured output) -------------------------------------------

class GeographyInfo(BaseModel):
    geo_type: str
    label: str
    geoid_digits: int
    example: str
    state_prefixed: bool = Field(description="False for ZCTA and CBSA, which can cross state lines")


class Catalog(BaseModel):
    geographies: list[GeographyInfo]
    weights: list[str]
    loaded_pairs: int
    guidance: str


class Candidate(BaseModel):
    geo_type: str
    geoid: str
    name: str | None
    state_fips: str | None = None


class FindResult(BaseModel):
    query: str
    candidates: list[Candidate]
    ambiguous: bool = Field(description="True when the code means different areas in different "
                                        "geography types; ask the user which one")
    note: str | None = None


class OverlapRow(BaseModel):
    geoid: str | None = Field(description="None for the part outside every target area")
    name: str
    population_share: float | None = Field(description="Share of the source's population in this area")
    housing_share: float | None
    land_share: float | None
    share_of_target_population: float | None = Field(description="Share of this area's population "
                                                                 "that lies in the source")


class TargetOverlaps(BaseModel):
    geo_type: str
    count: int = Field(description="Overlapping areas (excluding the unassigned remainder)")
    rows: list[OverlapRow]
    more: int = Field(0, description="Rows not shown")
    error: str | None = None


class Overlaps(BaseModel):
    geo_type: str
    geoid: str
    name: str | None
    same_code_in: list[Candidate] = Field(description="Other geography types using the same code")
    targets: list[TargetOverlaps]


class CrosswalkRow(BaseModel):
    source_geoid: str
    target_geoid: str | None
    target_name: str | None
    weight_value: float
    afact: float | None
    afact_reverse: float | None


class CrosswalkResult(BaseModel):
    source: str
    target: str
    weight: str
    rows: list[CrosswalkRow]
    more: int = 0
    not_found: list[str]


class ApportionedValue(BaseModel):
    target_geoid: str
    target_name: str | None
    value: float | None
    source_count: int


class ApportionResult(BaseModel):
    source: str
    target: str
    weight: str
    method: str
    results: list[ApportionedValue]
    more: int = 0
    total_in: float | None = Field(None, description="sum method: total of the input values")
    total_out: float | None = Field(None, description="sum method: total assigned to targets")
    unassigned_value: float
    not_found: list[str]
    zero_weight: list[str]


class ColumnInfo(BaseModel):
    name: str
    sample: list[str]
    numeric: bool
    suggested_method: Method | None = None
    reason: str | None = None


class GeographyMatch(BaseModel):
    geo_type: str
    match_rate: float = Field(description="Share of sampled codes that exist in this geography")
    needs_zero_padding: int = Field(description="Codes missing a leading zero (restored automatically)")
    name_hint: bool


class IdColumn(BaseModel):
    column: str
    matches: list[GeographyMatch]
    ambiguous: bool = Field(description="Several geographies fit well (e.g. County and ZCTA): ask the user")


class CsvInspection(BaseModel):
    path: str
    rows: int
    columns: list[ColumnInfo]
    id_columns: list[IdColumn]


class ColumnSummary(BaseModel):
    column: str
    method: Method
    values_used: int
    missing: int
    total_in: float | None = None
    total_out: float | None = None
    unassigned: float | None = None
    lost: float | None = Field(None, description="sum: value of sources not found or with zero weight")
    conserved: bool | None = Field(None, description="sum: total_out + unassigned + lost == total_in")


class RollupSummary(BaseModel):
    input_path: str
    output_path: str
    source: str
    target: str
    weight: str
    rows_in: int
    rows_out: int
    ids_not_found: list[str]
    zero_weight_ids: list[str]
    columns: list[ColumnSummary]


# ---- toolkit --------------------------------------------------------------------------------

def _geo(token: str):
    if token not in GEOGRAPHY_BY_TOKEN:
        raise ApiCallError(422, "VALIDATION_ERROR", f"Unknown geography {token!r}; use one of "
                           f"{', '.join(GEOGRAPHY_BY_TOKEN)}.")
    return GEOGRAPHY_BY_TOKEN[token]


class Toolkit:
    def __init__(self, client: httpx.AsyncClient | None = None, files_dir: str | Path | None = None):
        self.client = client or httpx.AsyncClient(base_url=API_URL, timeout=60)
        self.files_dir = Path(files_dir or os.environ.get("CROSSWALK_FILES_DIR", Path.cwd())).resolve()
        self._sem = asyncio.Semaphore(CONCURRENCY)

    async def aclose(self) -> None:
        await self.client.aclose()

    async def _call(self, method: str, url: str, **kwargs) -> dict:
        async with self._sem:
            resp = await self.client.request(method, f"/api/v1{url}", **kwargs)
        if resp.is_success:
            return resp.json()
        try:
            body = resp.json()
        except ValueError:
            body = {}
        raise ApiCallError(resp.status_code, body.get("code", "HTTP_ERROR"),
                           body.get("detail", resp.text[:200]), body.get("invalid_ids"))

    # -- catalog and lookup --

    async def list_geographies(self) -> Catalog:
        from backend.docs import GEOID_EXAMPLES  # read-only reuse of the documented examples
        api = await self._call("GET", "/geographies")
        geos = [GeographyInfo(geo_type=g.token, label=g.label, geoid_digits=g.geoid_length,
                              example=GEOID_EXAMPLES[g.token][0],
                              state_prefixed=g.components[0].column in ("state", "county"))
                for g in GEOGRAPHIES]
        return Catalog(
            geographies=geos, weights=[w["token"] for w in api["weights"]],
            loaded_pairs=api["available_pairs"],
            guidance=("GEOIDs are digit strings (state legislative districts SLDU/SLDL may also contain "
                      "letters, e.g. VT 50A-1); keep leading zeros. County and ZCTA codes are both "
                      "5 digits and 1,506 codes are both, and CBSA and SLDU/SLDL codes are 5 characters "
                      "too, so always confirm the type. Use method 'sum' "
                      "for counts and 'mean' for rates, medians and averages."))

    async def find_geography(self, query: str, geo_type: str | None = None, limit: int = 5) -> FindResult:
        q = query.strip()
        types = [_geo(geo_type).token] if geo_type else [g.token for g in GEOGRAPHIES]
        if detect.looks_like_geoid(q):
            q, note = q.upper(), None
            matches = (await self._call("GET", f"/geoids/{q}"))["matches"]
            if not matches and detect.DIGITS.fullmatch(q) and len(q) + 1 in GEOID_LENGTHS:  # dropped leading zero, e.g. ZIP 1001
                matches = (await self._call("GET", f"/geoids/{q.zfill(len(q) + 1)}"))["matches"]
                if matches:
                    note = f"No area has code {q}; matched {q.zfill(len(q) + 1)} (leading zero restored)."
            found = [Candidate(**m) for m in matches if m["geo_type"] in types]
            return FindResult(query=q, candidates=found, ambiguous=len({c.geo_type for c in found}) > 1,
                              note=note or (None if found else f"No area has code {q}."))
        pages = await asyncio.gather(*(self._call("GET", f"/geographies/{t}", params={"q": q, "limit": limit})
                                       for t in types))
        found = [Candidate(**item) for page in pages for item in page["items"]]
        return FindResult(query=q, candidates=found, ambiguous=False,
                          note=None if found else f"No area name contains {q!r}.")

    async def get_overlaps(self, geo_type: str, geoid: str, targets: list[str] | None = None,
                           top: int = 10) -> Overlaps:
        source = _geo(geo_type).token
        geoid = geoid.strip()
        resolved = (await self._call("GET", f"/geoids/{geoid}"))["matches"]
        own = next((m for m in resolved if m["geo_type"] == source), None)
        wanted = [_geo(t).token for t in targets] if targets else [g.token for g in GEOGRAPHIES]
        wanted = [t for t in wanted if t != source]

        async def one(target: str) -> TargetOverlaps:
            # Each weight separately: a store missing one weight still answers with the others.
            per_weight = await asyncio.gather(*(
                self._call("GET", f"/crosswalk/{source}/{target}", params={"ids": geoid, "weight": w.token})
                for w in WEIGHTS), return_exceptions=True)
            failures = [r for r in per_weight if isinstance(r, BaseException)]
            if len(failures) == len(per_weight):
                if not all(isinstance(f, ApiCallError) for f in failures):
                    raise failures[0]
                return TargetOverlaps(geo_type=target, count=0, rows=[], error=str(failures[0]))
            merged: dict = {}
            for w, resp in zip(WEIGHTS, per_weight):
                if isinstance(resp, BaseException):
                    continue
                for r in resp["rows"]:
                    row = merged.setdefault(r["target_geoid"], {"name": r["target_name"], "shares": {}})
                    row["shares"][w.token] = (r["afact"], r["afact_reverse"])
            none = (None, None)
            rows = [OverlapRow(
                geoid=g, name=v["name"] or str(g),
                population_share=v["shares"].get("Population", none)[0],
                housing_share=v["shares"].get("HousingUnits", none)[0],
                land_share=v["shares"].get("LandArea", none)[0],
                share_of_target_population=v["shares"].get("Population", none)[1],
            ) for g, v in merged.items()]
            rows.sort(key=lambda r: (r.geoid is None, -(r.population_share or 0), -(r.land_share or 0)))
            count = sum(r.geoid is not None for r in rows)
            return TargetOverlaps(geo_type=target, count=count, rows=rows[:top], more=max(0, len(rows) - top))

        results = await asyncio.gather(*(one(t) for t in wanted))
        return Overlaps(geo_type=source, geoid=geoid, name=own["name"] if own else None,
                        same_code_in=[Candidate(**m) for m in resolved if m["geo_type"] != source],
                        targets=list(results))

    async def _lookup_all(self, source: str, target: str, ids: list[str], weight: str,
                          include_unassigned: bool = True) -> tuple[list[dict], list[str]]:
        rows, not_found = [], []
        for start in range(0, len(ids), LOOKUP_CHUNK):
            body = await self._call("POST", f"/crosswalk/{source}/{target}", json={
                "ids": ids[start:start + LOOKUP_CHUNK], "weight": weight,
                "include_unassigned": include_unassigned})
            rows += body["rows"]
            not_found += body["not_found"]
        return rows, not_found

    async def crosswalk(self, source: str, target: str, ids: list[str], weight: str = "Population",
                        limit: int = 200) -> CrosswalkResult:
        rows, not_found = await self._lookup_all(_geo(source).token, _geo(target).token,
                                                 [i.strip() for i in ids], weight)
        return CrosswalkResult(source=source, target=target, weight=weight,
                               rows=[CrosswalkRow(**{k: r[k] for k in CrosswalkRow.model_fields})
                                     for r in rows[:limit]],
                               more=max(0, len(rows) - limit), not_found=not_found)

    async def apportion(self, source: str, target: str, values: dict[str, float], method: Method = "sum",
                        weight: str = "Population", limit: int = 500) -> ApportionResult:
        clean = {k.strip(): v for k, v in values.items()}
        rows, not_found = await self._lookup_all(_geo(source).token, _geo(target).token, list(clean), weight)
        out, unassigned, zero = _apportion_rows(rows, clean, method)
        results = [ApportionedValue(target_geoid=t, target_name=v["name"], value=v["value"],
                                    source_count=len(v["sources"])) for t, v in sorted(out.items())]
        is_sum = method == "sum"
        return ApportionResult(source=source, target=target, weight=weight, method=method,
                               results=results[:limit], more=max(0, len(results) - limit),
                               total_in=sum(clean.values()) if is_sum else None,
                               total_out=sum(r.value or 0 for r in results) if is_sum else None,
                               unassigned_value=unassigned, not_found=not_found, zero_weight=zero)

    # -- files (rollup assistant) --

    def _path(self, path: str, must_exist: bool = True) -> Path:
        p = Path(path).expanduser()
        p = (p if p.is_absolute() else self.files_dir / p).resolve()
        if not p.is_relative_to(self.files_dir):
            raise ApiCallError(403, "PATH_NOT_ALLOWED", f"{p} is outside the allowed folder {self.files_dir}.")
        if must_exist and not p.is_file():
            raise ApiCallError(404, "FILE_NOT_FOUND", f"No file at {p}.")
        if must_exist and p.stat().st_size > MAX_FILE_BYTES:
            raise ApiCallError(413, "FILE_TOO_LARGE", f"{p} is over {MAX_FILE_BYTES // 2**20} MB.")
        return p

    @staticmethod
    def _read_csv(p: Path) -> tuple[list[str], list[dict[str, str]]]:
        with p.open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            rows = list(reader)
        return list(reader.fieldnames or []), rows

    async def _existing(self, geo_type: str, codes: list[str]) -> int:
        async def exists(code: str) -> bool:
            return any(m["geo_type"] == geo_type
                       for m in (await self._call("GET", f"/geoids/{code}"))["matches"])
        return sum(await asyncio.gather(*(exists(c) for c in codes)))

    async def inspect_csv(self, path: str, sample_rows: int = 5) -> CsvInspection:
        p = self._path(path)
        columns, rows = self._read_csv(p)
        info, id_columns = [], []
        for col in columns:
            values = [r.get(col) or "" for r in rows]
            suggestion = detect.suggest_method(col, values)
            if detect.is_id_column(col, values):
                sample = sorted({v.strip() for v in values if v.strip()})[:ID_SAMPLE]
                matches = []
                for cand in detect.id_candidates(col, values):
                    found = await self._existing(cand.geo_type, [detect.pad(v, cand.digits) for v in sample])
                    if found:
                        matches.append(GeographyMatch(geo_type=cand.geo_type,
                                                      match_rate=round(found / len(sample), 3),
                                                      needs_zero_padding=cand.padded, name_hint=cand.name_hint))
                matches.sort(key=lambda m: (-m.match_rate, not m.name_hint))
                # Unnamed codes only count as IDs if most of them exist in some geography.
                if detect.has_id_name(col) or (matches and matches[0].match_rate >= 0.5):
                    good = [m for m in matches if m.match_rate >= 0.8]
                    id_columns.append(IdColumn(column=col, matches=matches, ambiguous=len(good) > 1))
                    suggestion = None  # an ID column is not a value to apportion
            info.append(ColumnInfo(name=col, sample=values[:sample_rows], numeric=suggestion is not None,
                                   suggested_method=suggestion.method if suggestion else None,
                                   reason=suggestion.reason if suggestion else None))
        return CsvInspection(path=str(p), rows=len(rows), columns=info, id_columns=id_columns)

    async def apportion_csv(self, path: str, id_column: str, source: str, target: str,
                            columns: dict[str, Method], weight: str = "Population",
                            output_path: str | None = None) -> RollupSummary:
        p = self._path(path)
        src, tgt = _geo(source), _geo(target)
        header, rows = self._read_csv(p)
        unknown = [c for c in [id_column, *columns] if c not in header]
        if unknown:
            raise ApiCallError(422, "UNKNOWN_COLUMN", f"Columns not in {p.name}: {unknown}.")
        ids = [detect.pad(r[id_column] or "", src.geoid_length) for r in rows]
        dupes = sorted(i for i, n in Counter(ids).items() if n > 1)
        if dupes:
            raise ApiCallError(422, "DUPLICATE_IDS", f"{len(dupes)} IDs appear more than once (e.g. "
                               f"{dupes[:5]}); aggregate them first or say how to combine them.")
        lookup, not_found = await self._lookup_all(src.token, tgt.token, ids, weight)
        not_found_set = set(not_found)

        names: dict[str, str | None] = {}
        table: dict[str, dict[str, float | None]] = defaultdict(dict)
        sources: dict[str, set] = defaultdict(set)
        summaries, zero_all = [], set()
        for col, method in columns.items():
            values = {i: detect.parse_number(r[col]) for i, r in zip(ids, rows)}
            used = {i: v for i, v in values.items() if v is not None}
            out, unassigned, zero = _apportion_rows(lookup, used, method)
            zero_all |= set(zero)
            for t, v in out.items():
                names[t] = v["name"]
                table[t][col] = v["value"]
                sources[t] |= v["sources"]
            s = ColumnSummary(column=col, method=method, values_used=len(used), missing=len(values) - len(used))
            if method == "sum":
                zero_set = set(zero)
                s.total_in = sum(used.values())
                s.total_out = sum(v["value"] or 0 for v in out.values())
                s.unassigned = unassigned
                s.lost = sum(v for i, v in used.items() if i in zero_set or i in not_found_set)
                s.conserved = abs(s.total_out + unassigned + s.lost - s.total_in) <= 1e-6 * max(1, abs(s.total_in))
            summaries.append(s)

        out_path = self._path(output_path or str(p.with_name(f"{p.stem}_{tgt.token}.csv")), must_exist=False)
        with out_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow([f"{tgt.token}_geoid", "name", *columns, "source_count"])
            for t in sorted(table):
                writer.writerow([t, names[t] or "", *(_fmt(table[t].get(c)) for c in columns), len(sources[t])])
        return RollupSummary(input_path=str(p), output_path=str(out_path), source=src.token, target=tgt.token,
                             weight=weight, rows_in=len(rows), rows_out=len(table),
                             ids_not_found=not_found[:20], zero_weight_ids=sorted(zero_all)[:20],
                             columns=summaries)


def _apportion_rows(rows: list[dict], values: dict[str, float], method: str):
    """Same formulas as the API's /apportion:
    sum  -> Σ value × afact;   mean -> Σ value × w / Σ w  (w = intersection weight).
    Returns ({target: {name, value, sources}}, unassigned_value, zero_weight_source_ids).
    """
    acc: dict[str, dict] = {}
    unassigned = 0.0
    has_afact: dict[str, bool] = defaultdict(bool)
    for r in rows:
        sid = r["source_geoid"]
        if sid not in values:
            continue
        v = values[sid]
        has_afact[sid] |= r["afact"] is not None
        if r["target_geoid"] is None:
            if method == "sum":
                unassigned += v * (r["afact"] or 0)
            continue
        a = acc.setdefault(r["target_geoid"], {"name": r["target_name"], "num": 0.0, "den": 0.0,
                                               "sources": set()})
        a["sources"].add(sid)
        if method == "sum":
            a["num"] += v * (r["afact"] or 0)
        else:
            a["num"] += v * r["weight_value"]
            a["den"] += r["weight_value"]
    out = {t: {"name": a["name"], "sources": a["sources"],
               "value": a["num"] if method == "sum" else (a["num"] / a["den"] if a["den"] else None)}
           for t, a in acc.items()}
    zero = sorted(s for s, ok in has_afact.items() if not ok) if method == "sum" else []
    return out, unassigned, zero


def _fmt(value: float | None) -> str:
    return "" if value is None else f"{value:.10g}"
