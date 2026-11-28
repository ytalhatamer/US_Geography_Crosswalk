"""Crosswalk queries. All user values are bound parameters; partition paths use enum tokens only."""
from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator

import re

import duckdb
import pyarrow as pa
import pyarrow.csv as pa_csv

from backend.database import Store
from backend.errors import ApiError
from pipeline.registry import GEOGRAPHIES, GEOGRAPHY_BY_TOKEN

EXPORT_BATCH_ROWS = 100_000
MAX_REPORTED_INVALID_IDS = 20


def _pair_path(store: Store, weight: str, source: str, target: str) -> str:
    if source == target:
        raise ApiError("SAME_GEOGRAPHY", f"Source and target are both {source}.")
    if (weight, source, target) not in store.available_pairs:
        raise ApiError("PAIR_NOT_AVAILABLE", f"No {weight} crosswalk for {source} -> {target}.")
    return store.partition_glob(weight, source, target)


def clean_ids(geo_type: str, ids) -> list[str]:
    """Strip and dedupe IDs; reject any that can't be a GEOID of `geo_type`.

    Only the shape can be checked: County and ZCTA codes are both 5 digits, so a ZCTA
    passed as a County is indistinguishable here (see resolve_geoid). State legislative
    district codes may contain letters (VT "50A-1"); they are matched case-insensitively.
    """
    geo = GEOGRAPHY_BY_TOKEN[geo_type]
    ids = (i.strip() for i in ids if i and i.strip())
    ids = list(dict.fromkeys(ids if geo.numeric else (i.upper() for i in ids)))
    pattern = re.compile(geo.geoid_pattern)
    bad = [i for i in ids if not pattern.fullmatch(i)]
    if bad:
        what = (f"1 ID is not a valid {geo_type} GEOID" if len(bad) == 1
                else f"{len(bad)} IDs are not valid {geo_type} GEOIDs")
        shape = (f"{geo.geoid_length} digits" if geo.numeric
                 else f"{geo.geoid_length} characters: 2-digit state + 3-character district")
        raise ApiError("INVALID_GEOID", f"{what} (expected {shape}).",
                       invalid_ids=bad[:MAX_REPORTED_INVALID_IDS])
    return ids


def resolve_geoid(cur: duckdb.DuckDBPyConnection, geoid: str) -> list[dict]:
    """Every geography type that has this exact GEOID (e.g. 01001 is a County and a ZCTA)."""
    rows = cur.execute(
        "SELECT geo_type, geoid, name, state_fips FROM geographies WHERE geoid = $geoid",
        {"geoid": geoid}).fetchall()
    order = {g.token: i for i, g in enumerate(GEOGRAPHIES)}
    return sorted(({"geo_type": t, "geoid": g, "name": n, "state_fips": s} for t, g, n, s in rows),
                  key=lambda r: order[r["geo_type"]])


def _is_state_nested(token: str) -> bool:
    return GEOGRAPHY_BY_TOKEN[token].components[0].column in ("state", "county")


def unassigned_label(token: str) -> str:
    """Name shown for the NULL GEOID, i.e. Geocorr's "[not in a ZCTA]" / "[not in any CBSA]" rows."""
    return f"[not in any {token}]"


def search_geographies(cur: duckdb.DuckDBPyConnection, geo_type: str, q: str | None,
                       state: str | None, limit: int, offset: int) -> tuple[int, list[dict]]:
    where = ["geo_type = $geo_type"]
    params: dict = {"geo_type": geo_type}
    if q:
        where.append("(starts_with(geoid, $q) OR name ILIKE '%' || $q || '%')")
        params["q"] = q
    if state:
        where.append("state_fips = $state")
        params["state"] = state
    clause = " AND ".join(where)
    total = cur.execute(f"SELECT count(*) FROM geographies WHERE {clause}", params).fetchone()[0]
    rows = cur.execute(
        f"SELECT geoid, name, state_fips FROM geographies WHERE {clause} "
        f"ORDER BY geoid LIMIT $limit OFFSET $offset",
        {**params, "limit": limit, "offset": offset},
    ).fetchall()
    return total, [{"geo_type": geo_type, "geoid": g, "name": n, "state_fips": s} for g, n, s in rows]


def lookup(cur: duckdb.DuckDBPyConnection, store: Store, weight: str, source: str, target: str,
           ids: list[str], include_unassigned: bool) -> tuple[list[dict], list[str]]:
    path = _pair_path(store, weight, source, target)
    ids = clean_ids(source, ids)
    unassigned = "WHERE c.target_geoid IS NOT NULL" if not include_unassigned else ""
    # An Arrow table joins ~30x faster than binding thousands of ids as a list parameter.
    cur.register("ids", pa.table({"geoid": pa.array(ids, pa.string())}))
    try:
        rows = cur.execute(f"""
            SELECT c.source_geoid, c.target_geoid,
                   CASE WHEN c.target_geoid IS NULL THEN $target_unassigned ELSE g.name END,
                   c.weight_value, c.afact, c.afact_geocorr, c.afact_reverse
            FROM read_parquet($path) c
            JOIN ids i ON i.geoid = c.source_geoid
            LEFT JOIN geographies g ON g.geo_type = $target AND g.geoid = c.target_geoid
            {unassigned}
            ORDER BY c.source_geoid, c.target_geoid NULLS LAST
        """, {"path": path, "target": target,
              "target_unassigned": unassigned_label(target)}).fetchall()
    finally:
        cur.unregister("ids")
    keys = ("source_geoid", "target_geoid", "target_name", "weight_value", "afact", "afact_geocorr",
            "afact_reverse")
    result = [dict(zip(keys, r)) for r in rows]
    found = {r["source_geoid"] for r in result}
    return result, [i for i in ids if i not in found]


def export_query(store: Store, weight: str, source: str, target: str,
                 state: str | None) -> tuple[str, dict]:
    """Whole-pair export. `state` keeps the pieces (source ∩ target) located in that state.

    For a cross-state source (ZCTA, CBSA) that means filtering on the target's GEOID, so a ZCTA
    straddling a border appears with only its in-state pieces; afact stays its share of the whole
    ZCTA. Pairs where neither side encodes a state (e.g. ZCTA -> CBSA) can't be filtered.
    """
    path = _pair_path(store, weight, source, target)
    params: dict = {"path": path, "source": source, "target": target,
                    "source_unassigned": unassigned_label(source),
                    "target_unassigned": unassigned_label(target)}
    where = ""
    if state:
        if _is_state_nested(source):
            where = "WHERE starts_with(c.source_geoid, $state)"
        elif _is_state_nested(target):
            where = "WHERE starts_with(c.target_geoid, $state)"
        else:
            raise ApiError("STATE_FILTER_UNSUPPORTED",
                           f"State filter not supported for {source} -> {target}.")
        params["state"] = state
    sql = f"""
        SELECT c.source_geoid,
               CASE WHEN c.source_geoid IS NULL THEN $source_unassigned ELSE s.name END AS source_name,
               c.target_geoid,
               CASE WHEN c.target_geoid IS NULL THEN $target_unassigned ELSE t.name END AS target_name,
               c.weight_value, c.afact, c.afact_geocorr, c.afact_reverse
        FROM read_parquet($path) c
        LEFT JOIN geographies s ON s.geo_type = $source AND s.geoid = c.source_geoid
        LEFT JOIN geographies t ON t.geo_type = $target AND t.geoid = c.target_geoid
        {where}
        ORDER BY c.source_geoid, c.target_geoid NULLS LAST
    """
    return sql, params


def stream_csv(store: Store, sql: str, params: dict) -> Iterator[bytes]:
    """Stream query results as CSV. Opens its own cursor: it outlives the request dependencies."""
    cur = store.cursor()
    try:
        reader = cur.execute(sql, params).to_arrow_reader(EXPORT_BATCH_ROWS)
        # Header comes from the schema so an empty result is still a valid CSV.
        buf = pa.BufferOutputStream()
        pa_csv.write_csv(reader.schema.empty_table(), buf)
        yield buf.getvalue().to_pybytes()
        for batch in reader:
            buf = pa.BufferOutputStream()
            pa_csv.write_csv(pa.Table.from_batches([batch]), buf,
                             pa_csv.WriteOptions(include_header=False))
            yield buf.getvalue().to_pybytes()
    finally:
        cur.close()


def write_parquet(cur: duckdb.DuckDBPyConnection, sql: str, params: dict) -> str:
    fd, path = tempfile.mkstemp(suffix=".parquet")
    os.close(fd)
    cur.execute(f"COPY ({sql}) TO '{path}' (FORMAT parquet, COMPRESSION zstd)", params)
    return path


def apportion(cur: duckdb.DuckDBPyConnection, store: Store, weight: str, source: str, target: str,
              values: dict[str, float], method: str) -> tuple[list[dict], float, list[str], list[str]]:
    """Move values from source areas to target areas.

    sum  (counts):        target = Σ value_s × afact(s→t)
    mean (rates/medians): target = Σ value_s × w(s∩t) / Σ w(s∩t), w = intersection weight
    """
    path = _pair_path(store, weight, source, target)
    clean_ids(source, values)
    cur.register("vals", pa.table({
        "geoid": pa.array([k.strip() for k in values], pa.string()),
        "value": pa.array(list(values.values()), pa.float64()),
    }))
    try:
        # Temp tables are local to this cursor's connection, so concurrent requests don't collide.
        cur.execute(
            "CREATE TEMP TABLE pieces AS SELECT c.*, v.value FROM read_parquet($path) c "
            "JOIN vals v ON v.geoid = c.source_geoid", {"path": path})
        agg = ("sum(value * coalesce(afact, 0))" if method == "sum"
               else "sum(value * weight_value) / nullif(sum(weight_value), 0)")
        rows = cur.execute(f"""
            SELECT p.target_geoid, g.name, {agg}, count(DISTINCT p.source_geoid)
            FROM pieces p
            LEFT JOIN geographies g ON g.geo_type = $target AND g.geoid = p.target_geoid
            WHERE p.target_geoid IS NOT NULL
            GROUP BY p.target_geoid, g.name ORDER BY p.target_geoid
        """, {"target": target}).fetchall()
        unassigned = cur.execute(
            "SELECT coalesce(sum(value * coalesce(afact, 0)), 0) FROM pieces WHERE target_geoid IS NULL"
        ).fetchone()[0] if method == "sum" else 0.0
        # Sources with zero total weight have no afact, so their value cannot be distributed.
        zero_weight = [r[0] for r in cur.execute(
            "SELECT source_geoid FROM pieces GROUP BY source_geoid HAVING count(afact) = 0 "
            "ORDER BY source_geoid"
        ).fetchall()] if method == "sum" else []
        not_found = [r[0] for r in cur.execute(
            "SELECT geoid FROM vals WHERE geoid NOT IN (SELECT source_geoid FROM pieces) ORDER BY geoid"
        ).fetchall()]
    finally:
        cur.execute("DROP TABLE IF EXISTS pieces")
        cur.unregister("vals")
    results = [{"target_geoid": t, "target_name": n, "value": v, "source_count": c}
               for t, n, v, c in rows]
    return results, unassigned, not_found, zero_weight
