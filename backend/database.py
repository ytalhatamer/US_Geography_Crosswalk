"""Read-only DuckDB access to the Parquet crosswalk store built by pipeline.build_store."""
from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import duckdb
from fastapi import Request

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


class StoreNotBuilt(RuntimeError):
    pass


class Store:
    """One process-wide DuckDB connection; each request gets its own cursor (thread-safe)."""

    def __init__(self, data_dir: Path | str | None = None):
        self.data_dir = Path(data_dir or os.environ.get("CROSSWALK_DATA_DIR", DEFAULT_DATA_DIR))
        geographies = self.data_dir / "geographies.parquet"
        if not geographies.exists():
            raise StoreNotBuilt(f"{geographies} not found; run `python -m pipeline.build_store`")

        self.con = duckdb.connect(config={
            "threads": int(os.environ.get("DUCKDB_THREADS", os.cpu_count() or 4)),
            "memory_limit": os.environ.get("DUCKDB_MEMORY_LIMIT", "2GB"),
        })
        # Small dimension table lives in memory for fast search.
        self.con.execute("CREATE TABLE geographies AS SELECT * FROM read_parquet(?)", [str(geographies)])
        # Data is immutable per build, so the build time doubles as an ETag.
        self.build_id = str(int(geographies.stat().st_mtime))
        self.available_pairs = self._scan_pairs()

    def _scan_pairs(self) -> set[tuple[str, str, str]]:
        root = self.data_dir / "crosswalk"
        found = set()
        for part in root.glob("weight=*/source_geo=*/target_geo=*"):
            target = part.name.split("=", 1)[1]
            source = part.parent.name.split("=", 1)[1]
            weight = part.parent.parent.name.split("=", 1)[1]
            found.add((weight, source, target))
        return found

    def partition_glob(self, weight: str, source: str, target: str) -> str:
        """Path to one pair's Parquet files. Callers pass registry-validated tokens only."""
        return str(self.data_dir / "crosswalk" / f"weight={weight}" / f"source_geo={source}"
                   / f"target_geo={target}" / "*.parquet")

    def cursor(self) -> duckdb.DuckDBPyConnection:
        return self.con.cursor()

    def close(self) -> None:
        self.con.close()


def get_store(request: Request) -> Store:
    return request.app.state.store


def get_cursor(request: Request) -> Iterator[duckdb.DuckDBPyConnection]:
    cur = get_store(request).cursor()
    try:
        yield cur
    finally:
        cur.close()
