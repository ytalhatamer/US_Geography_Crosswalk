"""/api/v1 routes. Handlers are sync `def`: FastAPI runs them in its threadpool and DuckDB releases the GIL."""
from __future__ import annotations

import os
from typing import Annotated, Literal

import duckdb
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse

from backend.database import Store, get_cursor, get_store
from backend.schemas import (
    ApportionRequest,
    ApportionResponse,
    Catalog,
    CrosswalkResponse,
    GeographyPage,
    GeoType,
    LookupRequest,
    WeightType,
)
from backend.services import crosswalk_service as svc
from pipeline.registry import GEOGRAPHIES, WEIGHTS

router = APIRouter()

Cursor = Annotated[duckdb.DuckDBPyConnection, Depends(get_cursor)]
StoreDep = Annotated[Store, Depends(get_store)]
StateFips = Annotated[str | None, Query(pattern=r"^\d{2}$", description="2-digit state FIPS")]
MAX_GET_IDS = 1000


def _run(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except svc.PairNotAvailable as exc:
        raise HTTPException(404, str(exc)) from exc
    except svc.InvalidRequest as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/geographies", response_model=Catalog)
def catalog(store: StoreDep):
    """Geography types, weights and how many (weight, source, target) crosswalks are loaded."""
    return {
        "geographies": [{"token": g.token, "label": g.label, "geocorr_code": g.code,
                         "geoid_length": g.geoid_length} for g in GEOGRAPHIES],
        "weights": [{"token": w.token, "label": w.label, "geocorr_code": w.code} for w in WEIGHTS],
        "available_pairs": len(store.available_pairs),
        "build_id": store.build_id,
    }


@router.get("/geographies/{geo_type}", response_model=GeographyPage)
def search_geographies(
    geo_type: GeoType,
    cur: Cursor,
    q: Annotated[str | None, Query(max_length=100, description="GEOID prefix or name substring")] = None,
    state: StateFips = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    total, items = svc.search_geographies(cur, geo_type.value, q, state, limit, offset)
    return {"geo_type": geo_type.value, "total": total, "items": items}


@router.get("/crosswalk/{source}/{target}", response_model=CrosswalkResponse)
def crosswalk(
    source: GeoType,
    target: GeoType,
    cur: Cursor,
    store: StoreDep,
    ids: Annotated[str, Query(description="Comma-separated source GEOIDs (use POST for long lists)")],
    weight: WeightType = WeightType.Population,
    include_unassigned: bool = True,
):
    """Crosswalk rows for the given source GEOIDs."""
    id_list = ids.split(",")
    if len(id_list) > MAX_GET_IDS:
        raise HTTPException(400, f"more than {MAX_GET_IDS} ids; use POST /crosswalk/{{source}}/{{target}}")
    rows, not_found = _run(svc.lookup, cur, store, weight.value, source.value, target.value,
                           id_list, include_unassigned)
    return {"source": source.value, "target": target.value, "weight": weight.value,
            "rows": rows, "not_found": not_found}


@router.post("/crosswalk/{source}/{target}", response_model=CrosswalkResponse)
def crosswalk_bulk(source: GeoType, target: GeoType, body: LookupRequest, cur: Cursor, store: StoreDep):
    """Same as GET, for long id lists in the request body."""
    rows, not_found = _run(svc.lookup, cur, store, body.weight.value, source.value, target.value,
                           body.ids, body.include_unassigned)
    return {"source": source.value, "target": target.value, "weight": body.weight.value,
            "rows": rows, "not_found": not_found}


@router.get("/crosswalk/{source}/{target}/export")
def export(
    source: GeoType,
    target: GeoType,
    cur: Cursor,
    store: StoreDep,
    background: BackgroundTasks,
    weight: WeightType = WeightType.Population,
    format: Literal["csv", "parquet"] = "csv",
    state: StateFips = None,
):
    """Download a whole crosswalk (optionally one state's slice) as CSV (streamed) or Parquet."""
    sql, params = _run(svc.export_query, store, weight.value, source.value, target.value, state)
    name = f"{source.value}_{target.value}_{weight.value}" + (f"_{state}" if state else "")
    if format == "parquet":
        path = svc.write_parquet(cur, sql, params)
        background.add_task(os.unlink, path)
        return FileResponse(path, media_type="application/vnd.apache.parquet",
                            filename=f"{name}.parquet", background=background)
    return StreamingResponse(svc.stream_csv(store, sql, params), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


@router.post("/apportion", response_model=ApportionResponse)
def apportion(body: ApportionRequest, cur: Cursor, store: StoreDep):
    """Roll values up or down from source areas to target areas in one call."""
    results, unassigned, not_found, zero_weight = _run(
        svc.apportion, cur, store, body.weight.value, body.source.value, body.target.value,
        body.values, body.method)
    return {"source": body.source.value, "target": body.target.value, "weight": body.weight.value,
            "method": body.method, "results": results, "unassigned_value": unassigned,
            "not_found": not_found, "zero_weight": zero_weight}
