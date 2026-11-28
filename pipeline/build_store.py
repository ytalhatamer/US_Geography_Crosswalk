"""Normalize downloaded Geocorr CSVs into a partitioned Parquet store queried by DuckDB.

Usage:
    python -m pipeline.build_store                       # crosswalks/ -> data/
    python -m pipeline.build_store --allow-partial       # build from whatever is downloaded
    python -m pipeline.build_store --src DIR --out DIR   # used by tests

Output (rebuilt from scratch each run):
    data/crosswalk/weight=W/source_geo=S/target_geo=T/*.parquet
        source_geoid, target_geoid (NULL = unassigned, e.g. "[not in a ZCTA]" / "[not in any CBSA]"),
        weight_value, afact, afact_geocorr, afact_reverse

afact is recomputed as weight_value / sum(weight_value) per source. Geocorr rounds afact to
4 decimals, so a source split into thousands of pieces (e.g. LA County -> block groups) loses
up to 12% of its total. The recomputation is used whenever the weight's own rounding error is no
larger than Geocorr's afact rounding (always for counts; land sources >= 1 sq mi); otherwise the
Geocorr value is kept. afact is NULL when the source has zero total weight.
    data/geographies.parquet
        geo_type, geoid, name, state_fips
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import shutil
from pathlib import Path

import duckdb

from pipeline.registry import (
    GEOGRAPHIES,
    UNASSIGNED_MIN_WIDTH,
    WEIGHTS,
    Geography,
    crosswalk_filename,
    pairs,
)

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "crosswalks"
OUT_DIR = ROOT / "data"
# Geocorr rounds afact to 4 decimals.
GEOCORR_AFACT_ROUNDING = 0.00005
# Recomputed afacts must agree with Geocorr's to within its rounding (plus weight rounding).
AFACT_ROW_TOLERANCE = 0.0002
# Sources that keep Geocorr's afact (tiny land areas) still have few pieces, so sums stay close.
AFACT_SUM_TOLERANCE = 0.01

log = logging.getLogger("build_store")


class BuildError(Exception):
    pass


def _q(column: str) -> str:
    return '"' + column.replace('"', '""') + '"'


def geoid_sql(geo: Geography) -> str:
    """SQL expression mirroring Geography.build_geoid (kept in sync by tests)."""
    parts = [f"lpad(replace(trim({_q(c.column)}), '.', ''), {c.width}, '0')" for c in geo.components]
    blank = " OR ".join(f"trim({_q(c.column)}) = ''" for c in geo.components)
    last = f"replace(trim({_q(geo.components[-1].column)}), '.', '')"
    if geo.components[-1].width >= UNASSIGNED_MIN_WIDTH:
        blank += f" OR regexp_full_match({last}, '9+')"
    if geo.unassigned_codes:
        blank += f" OR upper({last}) IN ({', '.join(repr(c) for c in geo.unassigned_codes)})"
    return f"CASE WHEN {blank} THEN NULL ELSE {' || '.join(parts)} END"


def name_sql(geo: Geography, header: set[str]) -> str:
    """Human-readable name; Geocorr has no name column for tracts, block groups, CDs and SLDs."""
    county = "CountyName" if "CountyName" in header else None
    if geo.name_column and geo.name_column in header:
        return f"nullif(trim({_q(geo.name_column)}), '')"
    if geo.code == "tract" and county:
        return "'Tract ' || trim(tract) || ', ' || trim(CountyName)"
    if geo.code == "blockgroup" and county:
        return "'Block Group ' || trim(blockgroup) || ', Tract ' || trim(tract) || ', ' || trim(CountyName)"
    if geo.code.startswith("cd") and "stab" in header:
        return f"trim(stab) || '-' || trim({_q(geo.code)})"
    if geo.code.startswith("sld") and "stab" in header:
        chamber = "Upper" if geo.code.startswith("sldu") else "Lower"
        return f"trim(stab) || ' {chamber} ' || trim({_q(geo.code)})"
    return "NULL"


def state_fips_sql(geo: Geography) -> str:
    first = geo.components[0].column
    if first in ("state", "county"):
        return f"substr(lpad(trim({_q(first)}), {geo.components[0].width}, '0'), 1, 2)"
    return "NULL"


def read_header(path: Path) -> list[str]:
    with path.open(newline="", encoding="utf-8") as fh:
        return next(csv.reader(fh))


def build(src_dir: Path = SRC_DIR, out_dir: Path = OUT_DIR, allow_partial: bool = False) -> dict:
    jobs = [(s, t, w, src_dir / crosswalk_filename(s, t, w)) for s, t in pairs() for w in WEIGHTS]
    present = [j for j in jobs if j[3].exists()]
    missing = len(jobs) - len(present)
    if missing and not allow_partial:
        raise BuildError(f"{missing} of {len(jobs)} crosswalk files missing (use --allow-partial)")
    if not present:
        raise BuildError(f"no crosswalk files found in {src_dir}")
    log.info("building from %d files (%d missing)", len(present), missing)

    con = duckdb.connect()
    con.execute("""
        CREATE TABLE crosswalk (
            weight VARCHAR, source_geo VARCHAR, target_geo VARCHAR,
            source_geoid VARCHAR, target_geoid VARCHAR,
            weight_value DOUBLE, afact_geocorr DOUBLE, resolution DOUBLE)
    """)
    con.execute("""
        CREATE TABLE geo_names (geo_type VARCHAR, geoid VARCHAR, name VARCHAR, state_fips VARCHAR)
    """)

    for source, target, weight, path in present:
        header = set(read_header(path))
        needed = {c.column for c in source.components + target.components} | {weight.code, "afact"}
        if needed - header:
            raise BuildError(f"{path.name}: missing columns {sorted(needed - header)}")
        rel = f"read_csv('{path}', header=true, all_varchar=true, quote='\"')"
        wcol = _q(weight.code)
        # The second line is Geocorr's label row; its weight column is text, so TRY_CAST drops it.
        rows = f"(SELECT * FROM {rel} WHERE TRY_CAST(trim({wcol}) AS DOUBLE) IS NOT NULL)"
        # afact is blank when the source has zero total weight (kept because nozerob is unticked).
        bad_afact = con.execute(f"""
            SELECT count(*) FROM {rows}
            WHERE trim(afact) <> '' AND TRY_CAST(trim(afact) AS DOUBLE) IS NULL
        """).fetchone()[0]
        if bad_afact:
            raise BuildError(f"{path.name}: {bad_afact} non-numeric afact values")
        con.execute(f"""
            INSERT INTO crosswalk
            SELECT '{weight.token}', '{source.token}', '{target.token}',
                   {geoid_sql(source)}, {geoid_sql(target)},
                   CAST(trim({wcol}) AS DOUBLE), CAST(nullif(trim(afact), '') AS DOUBLE),
                   {weight.resolution}
            FROM {rows}
        """)
        # Names only need one weight's file per pair.
        if weight is WEIGHTS[0]:
            for geo in (source, target):
                con.execute(f"""
                    INSERT INTO geo_names
                    SELECT DISTINCT '{geo.token}', {geoid_sql(geo)}, {name_sql(geo, header)},
                           {state_fips_sql(geo)}
                    FROM {rows}
                """)

    con.execute(f"""
        CREATE TABLE final AS
        WITH totals AS (
            SELECT *, sum(weight_value) OVER (
                PARTITION BY weight, source_geo, target_geo, source_geoid) AS source_total
            FROM crosswalk
        )
        SELECT weight, source_geo, target_geo, source_geoid, target_geoid, weight_value,
               CASE
                 -- NULL source = Geocorr's per-state "[not in any X]" buckets merged together,
                 -- so a recomputed share would be meaningless: keep Geocorr's value.
                 WHEN source_geoid IS NOT NULL AND source_total > 0
                      AND resolution / 2 <= {GEOCORR_AFACT_ROUNDING} * source_total
                   THEN weight_value / source_total
                 ELSE afact_geocorr
               END AS afact,
               afact_geocorr,
               -- share of the target's weight that comes from this source piece
               CASE WHEN target_geoid IS NULL THEN NULL ELSE
                 weight_value / nullif(sum(weight_value) OVER (
                   PARTITION BY weight, source_geo, target_geo, target_geoid), 0)
               END AS afact_reverse
        FROM totals
    """)
    con.execute("DROP TABLE crosswalk")
    stats = validate(con)
    check_manifest(con, src_dir)

    for child in (out_dir / "crosswalk", out_dir / "geographies.parquet"):
        if child.is_dir():
            shutil.rmtree(child)
        elif child.exists():
            child.unlink()
    out_dir.mkdir(parents=True, exist_ok=True)

    con.execute(f"""
        COPY (
            SELECT * FROM final
            ORDER BY weight, source_geo, target_geo, source_geoid, target_geoid
        ) TO '{out_dir / "crosswalk"}'
        (FORMAT parquet, PARTITION_BY (weight, source_geo, target_geo),
         COMPRESSION zstd, ROW_GROUP_SIZE 50000)
    """)
    con.execute(f"""
        COPY (
            SELECT geo_type, geoid, any_value(name ORDER BY name NULLS LAST) AS name,
                   any_value(state_fips) AS state_fips
            FROM geo_names WHERE geoid IS NOT NULL
            GROUP BY geo_type, geoid ORDER BY geo_type, geoid
        ) TO '{out_dir / "geographies.parquet"}' (FORMAT parquet, COMPRESSION zstd)
    """)
    stats["files"] = len(present)
    stats["missing_files"] = missing
    log.info("store written to %s: %s", out_dir, stats)
    return stats


def check_manifest(con: duckdb.DuckDBPyConnection, src_dir: Path) -> None:
    """Every loaded file must have exactly the row count the downloader recorded."""
    manifest = src_dir / "_manifest.jsonl"
    if not manifest.exists():
        log.warning("no manifest in %s; skipping row-count check", src_dir)
        return
    expected = {}
    for line in manifest.read_text().splitlines():
        rec = json.loads(line)
        if rec.get("status") == "ok":
            expected[rec["file"]] = rec["rows"]  # last ok record wins
    loaded = con.execute(
        "SELECT source_geo || '_' || target_geo || '_' || weight || '.csv', count(*) "
        "FROM final GROUP BY ALL"
    ).fetchall()
    wrong = [(f, n, expected[f]) for f, n in loaded if f in expected and n != expected[f]]
    if wrong:
        raise BuildError(f"row counts differ from manifest (file, loaded, expected): {wrong[:5]}")


def validate(con: duckdb.DuckDBPyConnection) -> dict:
    """Integrity checks on the final table; raise BuildError on any failure."""
    problems = []

    for geo in GEOGRAPHIES:
        bad = con.execute("""
            SELECT count(*) FROM final
            WHERE (source_geo = ? AND NOT regexp_full_match(source_geoid, ?))
               OR (target_geo = ? AND NOT regexp_full_match(target_geoid, ?))
        """, [geo.token, geo.geoid_pattern, geo.token, geo.geoid_pattern]).fetchone()[0]
        if bad:
            problems.append(f"{geo.token}: {bad} GEOIDs not matching {geo.geoid_pattern} "
                            f"({geo.geoid_length} characters)")

    missing_afact = con.execute(
        "SELECT count(*) FROM final WHERE afact IS NULL AND weight_value > 0"
    ).fetchone()[0]
    if missing_afact:
        problems.append(f"{missing_afact} rows with weight but no afact")

    disagree = con.execute("""
        SELECT weight, source_geo, target_geo, source_geoid, target_geoid, afact, afact_geocorr
        FROM final WHERE abs(afact - afact_geocorr) > ?
        ORDER BY abs(afact - afact_geocorr) DESC LIMIT 5
    """, [AFACT_ROW_TOLERANCE]).fetchall()
    if disagree:
        problems.append(f"afact differs from Geocorr by > {AFACT_ROW_TOLERANCE}: {disagree}")

    # Sources with zero total weight have NULL afact everywhere (nozerob unticked).
    drift = con.execute("""
        SELECT weight, source_geo, target_geo, source_geoid, sum(afact) AS s
        FROM final WHERE source_geoid IS NOT NULL GROUP BY ALL
        HAVING sum(weight_value) > 0 AND abs(sum(afact) - 1) > ?
        ORDER BY abs(sum(afact) - 1) DESC LIMIT 5
    """, [AFACT_SUM_TOLERANCE]).fetchall()
    if drift:
        problems.append(f"afact sums off by > {AFACT_SUM_TOLERANCE}: {drift}")

    if problems:
        raise BuildError("validation failed:\n  " + "\n  ".join(problems))

    rows, no_target, no_source = con.execute("""
        SELECT count(*), count(*) FILTER (WHERE target_geoid IS NULL),
               count(*) FILTER (WHERE source_geoid IS NULL)
        FROM final
    """).fetchone()
    max_drift = con.execute("""
        SELECT coalesce(max(abs(s - 1)), 0) FROM (
            SELECT sum(afact) s FROM final WHERE source_geoid IS NOT NULL
            GROUP BY weight, source_geo, target_geo, source_geoid
            HAVING sum(weight_value) > 0)
    """).fetchone()[0]
    return {"rows": rows, "unassigned_target_rows": no_target, "unassigned_source_rows": no_source,
            "max_afact_sum_drift": round(max_drift, 5)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--src", type=Path, default=SRC_DIR)
    parser.add_argument("--out", type=Path, default=OUT_DIR)
    parser.add_argument("--allow-partial", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        build(args.src, args.out, args.allow_partial)
    except BuildError as exc:
        log.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
