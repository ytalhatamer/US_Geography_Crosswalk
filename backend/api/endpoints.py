"""/api/v1 routes. Handlers are sync `def`: FastAPI runs them in its threadpool and DuckDB releases the GIL.

Docstrings and examples here are rendered in the API reference (/reference).
"""
from __future__ import annotations

import os
from pathlib import Path as PathlibPath
from typing import Annotated, Literal

import duckdb
from fastapi import APIRouter, BackgroundTasks, Body, Depends, Path, Query
from fastapi.responses import FileResponse, StreamingResponse

from backend.database import Store, get_cursor, get_store
from backend.errors import ApiError, error_responses
from backend.schemas import (
    ApportionRequest,
    ApportionResponse,
    Catalog,
    CrosswalkResponse,
    GeographyPage,
    GeoidMatches,
    GeoType,
    LookupRequest,
    WeightType,
)
from backend.services import crosswalk_service as svc
from pipeline.registry import GEOGRAPHIES, WEIGHTS

DEFAULT_TILES_DIR = PathlibPath(__file__).resolve().parents[2] / "frontend" / "tiles"

router = APIRouter()

Cursor = Annotated[duckdb.DuckDBPyConnection, Depends(get_cursor)]
StoreDep = Annotated[Store, Depends(get_store)]


def example(value: str, summary: str | None = None) -> dict:
    """Parameter example. openapi_examples (not examples=) is what reference UIs use to
    pre-fill requests and generated snippets."""
    return {"example": {"summary": summary or value, "value": value}}


Source = Annotated[GeoType, Path(description="Source geography",
                                 openapi_examples=example("CensusTract"))]
Target = Annotated[GeoType, Path(description="Target geography", openapi_examples=example("ZCTA"))]
Weight = Annotated[WeightType, Query(description="What the shares are based on")]
StateFips = Annotated[str | None, Query(pattern=r"^\d{2}$",
                                        description="2-digit state FIPS, e.g. 01 = Alabama",
                                        openapi_examples=example("01", "Alabama"))]
MAX_GET_IDS = 1000


def tiles_dir() -> PathlibPath:
    """Where the map's boundary tiles live (built by frontend/tools/build_tiles.py)."""
    return PathlibPath(os.environ.get("CROSSWALK_TILES_DIR", DEFAULT_TILES_DIR))


@router.get("/geographies", response_model=Catalog, tags=["Catalog"],
            summary="List geographies and weights",
            responses=error_responses())
def catalog(store: StoreDep):
    """The 14 geography types and 3 weights, with how many crosswalks are loaded.

    Use the `token` values (e.g. `CensusTract`, `ZCTA`) in every other endpoint.
    """
    tiles = tiles_dir()
    return {
        "geographies": [{"token": g.token, "label": g.label, "geocorr_code": g.code,
                         "geoid_length": g.geoid_length,
                         "has_boundaries": (tiles / f"{g.token}.pmtiles").is_file()} for g in GEOGRAPHIES],
        "weights": [{"token": w.token, "label": w.label, "geocorr_code": w.code} for w in WEIGHTS],
        "available_pairs": len(store.available_pairs),
        "build_id": store.build_id,
    }


@router.get("/geographies/{geo_type}", response_model=GeographyPage, tags=["Catalog"],
            summary="Search one geography type",
            responses=error_responses())
def search_geographies(
    geo_type: Annotated[GeoType, Path(openapi_examples=example("ZCTA"))],
    cur: Cursor,
    q: Annotated[str | None, Query(max_length=100, description="GEOID prefix or part of the name",
                                   openapi_examples=example("Prattville"))] = None,
    state: StateFips = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Find GEOIDs by prefix or name within **one** geography type.

    Searching `County` for `01001` finds Autauga County, AL; searching `ZCTA` for `01001`
    finds Agawam, MA. Results never mix types.
    """
    total, items = svc.search_geographies(cur, geo_type.value, q, state, limit, offset)
    return {"geo_type": geo_type.value, "total": total, "items": items}


@router.get("/geoids/{geoid}", response_model=GeoidMatches, tags=["Catalog"],
            summary="Which geographies use this GEOID?",
            responses=error_responses())
def resolve_geoid(
    geoid: Annotated[str, Path(pattern=r"^[0-9A-Za-z-]{1,12}$", description="Any GEOID",
                               openapi_examples=example("01001", "County 01001 and ZCTA 01001"))],
    cur: Cursor,
):
    """Show every geography type that has this exact code.

    Codes are only unique **within** a type. County FIPS and ZCTA codes are both 5 digits and
    1,506 codes are both: `01001` is Autauga County, AL **and** ZCTA 01001 (Agawam, MA).
    State legislative districts are 5 characters too (`01001` is also Alabama Senate district 1).
    Use this to check what an ID means before choosing the `source` of a crosswalk.
    """
    return {"geoid": geoid, "matches": svc.resolve_geoid(cur, geoid.upper())}


@router.get("/crosswalk/{source}/{target}", response_model=CrosswalkResponse, tags=["Crosswalks"],
            summary="Look up crosswalk rows",
            responses=error_responses("EMPTY_IDS", "TOO_MANY_IDS", "SAME_GEOGRAPHY",
                                      "PAIR_NOT_AVAILABLE", "INVALID_GEOID"))
def crosswalk(
    source: Source,
    target: Target,
    cur: Cursor,
    store: StoreDep,
    ids: Annotated[str, Query(description=f"Comma-separated source GEOIDs, up to {MAX_GET_IDS}",
                              openapi_examples=example("01001020100,01001020200",
                                                       "Two Alabama tracts"))],
    weight: Weight = WeightType.Population,
    include_unassigned: Annotated[bool, Query(description='Include "[not in any …]" rows')] = True,
):
    """How each source area splits across target areas.

    Each row is one piece (source ∩ target) with its weight and shares. `afact` is the share of
    the source in that target and sums to 1 per source. IDs must have the source geography's digit
    count (e.g. 11 for `CensusTract`), otherwise the request fails with `INVALID_GEOID`.
    """
    id_list = [i for i in ids.split(",") if i.strip()]
    if not id_list:
        raise ApiError("EMPTY_IDS", "Pass at least one source GEOID in `ids`.")
    if len(id_list) > MAX_GET_IDS:
        raise ApiError("TOO_MANY_IDS", f"{len(id_list)} IDs given; GET accepts at most {MAX_GET_IDS}. "
                                       f"Use POST /api/v1/crosswalk/{source.value}/{target.value}.")
    rows, not_found = svc.lookup(cur, store, weight.value, source.value, target.value,
                                 id_list, include_unassigned)
    return {"source": source.value, "target": target.value, "weight": weight.value,
            "rows": rows, "not_found": not_found}


@router.post("/crosswalk/{source}/{target}", response_model=CrosswalkResponse, tags=["Crosswalks"],
             summary="Look up many IDs",
             responses=error_responses("SAME_GEOGRAPHY", "PAIR_NOT_AVAILABLE", "INVALID_GEOID"))
def crosswalk_bulk(
    source: Source,
    target: Target,
    body: Annotated[LookupRequest, Body(openapi_examples={
        "two_tracts": {"summary": "Two census tracts",
                       "value": {"ids": ["01001020100", "01001020200"], "weight": "Population"}},
        "by_land_area": {"summary": "Weighted by land area, unassigned rows hidden",
                         "value": {"ids": ["01001020100", "01003010100"], "weight": "LandArea",
                                   "include_unassigned": False}},
    })],
    cur: Cursor,
    store: StoreDep,
):
    """Same as the GET lookup, for long ID lists in the body (up to 50,000)."""
    rows, not_found = svc.lookup(cur, store, body.weight.value, source.value, target.value,
                                 body.ids, body.include_unassigned)
    return {"source": source.value, "target": target.value, "weight": body.weight.value,
            "rows": rows, "not_found": not_found}


@router.get("/crosswalk/{source}/{target}/export", tags=["Export"],
            summary="Download a whole crosswalk",
            response_class=StreamingResponse,
            responses={
                200: {"description": "The crosswalk file",
                      "content": {
                          "text/csv": {"example":
                              '"source_geoid","source_name","target_geoid","target_name",'
                              '"weight_value","afact","afact_geocorr","afact_reverse"\n'
                              '"01001020100","Tract 0201.00, Autauga AL","01001","Autauga AL",'
                              '1775,1,1,0.0301845\n'},
                          "application/vnd.apache.parquet": {}}},
                **error_responses("SAME_GEOGRAPHY", "PAIR_NOT_AVAILABLE", "STATE_FILTER_UNSUPPORTED"),
            })
def export(
    source: Source,
    target: Target,
    cur: Cursor,
    store: StoreDep,
    background: BackgroundTasks,
    weight: Weight = WeightType.Population,
    format: Annotated[Literal["csv", "parquet"], Query(description="CSV is streamed")] = "csv",
    state: StateFips = None,
):
    """The full crosswalk, or one state's slice, as CSV or Parquet.

    `state` keeps the pieces located in that state. For a ZCTA or CBSA source it filters on the
    target, so a ZCTA crossing a state line shows only its in-state pieces (its `afact` is still
    its share of the whole ZCTA). Pairs where neither side has a state (e.g. ZCTA → CBSA) return
    `STATE_FILTER_UNSUPPORTED`. GEOIDs are quoted in CSV so leading zeros survive; areas outside
    every source/target have an empty GEOID and a `[not in any …]` name.
    """
    sql, params = svc.export_query(store, weight.value, source.value, target.value, state)
    name = f"{source.value}_{target.value}_{weight.value}" + (f"_{state}" if state else "")
    if format == "parquet":
        path = svc.write_parquet(cur, sql, params)
        background.add_task(os.unlink, path)
        return FileResponse(path, media_type="application/vnd.apache.parquet",
                            filename=f"{name}.parquet", background=background)
    return StreamingResponse(svc.stream_csv(store, sql, params), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


@router.post("/apportion", response_model=ApportionResponse, tags=["Apportion"],
             summary="Move values between geographies",
             responses=error_responses("SAME_GEOGRAPHY", "PAIR_NOT_AVAILABLE", "INVALID_GEOID"))
def apportion(
    body: Annotated[ApportionRequest, Body(openapi_examples={
        "counts": {"summary": "Counts: tract totals → ZCTAs (sum)",
                   "value": {"source": "CensusTract", "target": "ZCTA", "method": "sum",
                             "values": {"01001020100": 100, "01001020200": 50}}},
        "rates": {"summary": "Rates: county unemployment % → CD119 (mean)",
                  "value": {"source": "County", "target": "CD119", "method": "mean",
                            "values": {"01001": 2.7, "01003": 2.9}}},
        "housing": {"summary": "Housing-weighted: ZCTA counts → counties",
                    "value": {"source": "ZCTA", "target": "County", "weight": "HousingUnits",
                              "values": {"36067": 1200, "36003": 300}}},
    })],
    cur: Cursor,
    store: StoreDep,
):
    """Roll values up or down from source areas to target areas in one call.

    * `sum`: for counts. Each target gets Σ value × afact. Value falling outside every target
      is returned as `unassigned_value`, and sources with zero weight are listed in
      `zero_weight`, so nothing disappears silently.
    * `mean`: for rates, medians and averages. Each target gets the average of the
      sources overlapping it, weighted by the intersection's population, housing units or land.
    """
    results, unassigned, not_found, zero_weight = svc.apportion(
        cur, store, body.weight.value, body.source.value, body.target.value, body.values, body.method)
    return {"source": body.source.value, "target": body.target.value, "weight": body.weight.value,
            "method": body.method, "results": results, "unassigned_value": unassigned,
            "not_found": not_found, "zero_weight": zero_weight}
