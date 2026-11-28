"""Build boundary map tiles for the crosswalk map from Census cartographic boundary files.

Usage (from the repo root):
    brew install tippecanoe
    .venv/bin/pip install -r frontend/tools/requirements.txt
    .venv/bin/python frontend/tools/build_tiles.py                 # all geographies
    .venv/bin/python frontend/tools/build_tiles.py ZCTA County     # some

Writes frontend/tiles/{Token}.pmtiles (one vector layer "areas" with `geoid` and `name`) and
frontend/tiles/bbox/{Token}.json (geoid -> [w, s, e, n]). Then checks every layer's GEOIDs
against the API's data/geographies.parquet and fails if fewer than 99% match either way.

CD120, SLDU and SLDL come from TIGER/Line 2026 per-state files (no 2026 cartographic files yet),
so unlike the other layers they are not clipped to the shoreline and extend into lakes and the sea.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import duckdb
import geopandas as gpd
import httpx
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
CACHE = Path(__file__).resolve().parent / ".cache"
OUT = ROOT / "frontend" / "tiles"
GEOGRAPHIES_PARQUET = ROOT / "data" / "geographies.parquet"
CENSUS = "https://www2.census.gov/geo/tiger"
MIN_MATCH = 0.99

STATES = {
    "01": "AL", "02": "AK", "04": "AZ", "05": "AR", "06": "CA", "08": "CO", "09": "CT", "10": "DE",
    "11": "DC", "12": "FL", "13": "GA", "15": "HI", "16": "ID", "17": "IL", "18": "IN", "19": "IA",
    "20": "KS", "21": "KY", "22": "LA", "23": "ME", "24": "MD", "25": "MA", "26": "MI", "27": "MN",
    "28": "MS", "29": "MO", "30": "MT", "31": "NE", "32": "NV", "33": "NH", "34": "NJ", "35": "NM",
    "36": "NY", "37": "NC", "38": "ND", "39": "OH", "40": "OK", "41": "OR", "42": "PA", "44": "RI",
    "45": "SC", "46": "SD", "47": "TN", "48": "TX", "49": "UT", "50": "VT", "51": "VA", "53": "WA",
    "54": "WV", "55": "WI", "56": "WY", "72": "PR",
}


CROSS_STATE = {"ZCTA", "CBSA"}  # GEOIDs without a state prefix


def fmt(template: str) -> Callable[[pd.DataFrame], pd.Series]:
    return lambda df: df.apply(lambda row: template.format(**row), axis=1)


def column(name: str) -> Callable[[pd.DataFrame], pd.Series]:
    return lambda df: df[name]


def cd_name(district: str) -> Callable[[pd.DataFrame], pd.Series]:
    """"AL-01", like the API's names for congressional districts."""
    return lambda df: df["STATEFP"].map(STATES) + "-" + df[district]


def tiger_name(df: pd.DataFrame) -> pd.Series:
    """"Addison Senatorial District, VT" (TIGER/Line files have no state abbreviation column)."""
    return df["NAMELSAD"] + ", " + df["STATEFP"].map(STATES)


def tiger(folder: str, suffix: str, skip: tuple[str, ...] = ()) -> tuple[str, ...]:
    """TIGER/Line 2026 per-state files, e.g. TIGER2026/SLDU/tl_2026_01_sldu.zip."""
    return tuple(f"TIGER2026/{folder}/tl_2026_{s}_{suffix}.zip" for s in STATES if s not in skip)


@dataclass(frozen=True)
class Layer:
    token: str                                   # API geography token
    files: tuple[str, ...]                       # paths under CENSUS
    geoid: str                                   # field holding the API-compatible GEOID
    name: Callable[[pd.DataFrame], pd.Series]    # display name (hover tooltip)
    min_zoom: int = 3
    max_zoom: int = 12


LAYERS = {layer.token: layer for layer in (
    Layer("ZCTA", ("GENZ2020/shp/cb_2020_us_zcta520_500k.zip",), "ZCTA5CE20", fmt("ZCTA {ZCTA5CE20}")),
    # 2022 files: Geocorr codes Connecticut by its 2022 planning regions (09110-09190), which
    # the 2020 files predate. The tract/block group shapes are otherwise the 2020 ones.
    Layer("County", ("GENZ2022/shp/cb_2022_us_county_500k.zip",), "GEOID", fmt("{NAMELSAD}, {STUSPS}")),
    Layer("CensusTract", ("GENZ2022/shp/cb_2022_us_tract_500k.zip",), "GEOID",
          fmt("{NAMELSAD}, {NAMELSADCO}, {STUSPS}"), min_zoom=6),
    Layer("CensusBlockGroup", ("GENZ2022/shp/cb_2022_us_bg_500k.zip",), "GEOID",
          fmt("{NAMELSAD}, Tract {TRACTCE}"), min_zoom=8),
    Layer("Place", ("GENZ2020/shp/cb_2020_us_place_500k.zip",), "GEOID", fmt("{NAMELSAD}, {STUSPS}")),
    Layer("UnifiedSchoolDistrict", ("GENZ2020/shp/cb_2020_us_unsd_500k.zip",), "GEOID", column("NAME")),
    Layer("ElementarySchoolDistrict", ("GENZ2020/shp/cb_2020_us_elsd_500k.zip",), "GEOID", column("NAME")),
    Layer("SecondarySchoolDistrict", ("GENZ2020/shp/cb_2020_us_scsd_500k.zip",), "GEOID", column("NAME")),
    Layer("PUMA", tuple(f"GENZ2020/shp/cb_2020_{s}_puma20_500k.zip" for s in STATES),
          "GEOID20", column("NAMELSAD20")),
    Layer("CBSA", ("GENZ2023/shp/cb_2023_us_cbsa_500k.zip",), "GEOID", column("NAMELSAD")),
    Layer("CD119", ("GENZ2025/shp/cb_2025_us_cd119_500k.zip",), "GEOID", cd_name("CD119FP")),
    Layer("CD120", tiger("CD", "cd120"), "GEOID", cd_name("CD120FP")),
    Layer("SLDU", tiger("SLDU", "sldu"), "GEOID", tiger_name),
    # Nebraska has a one-house legislature and DC none, so they have no lower-house file.
    Layer("SLDL", tiger("SLDL", "sldl", skip=("31", "11")), "GEOID", tiger_name),
)}


def download(path: str) -> Path:
    target = CACHE / Path(path).name
    if not target.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        print(f"  downloading {path}", flush=True)
        part = target.with_suffix(".part")
        # httpx bundles CA certificates; python.org builds of Python on macOS have none by default.
        with httpx.stream("GET", f"{CENSUS}/{path}", timeout=600, follow_redirects=True) as resp:
            resp.raise_for_status()
            with part.open("wb") as fh:
                for chunk in resp.iter_bytes(1 << 20):
                    fh.write(chunk)
        part.replace(target)
    return target


def read_layer(layer: Layer) -> gpd.GeoDataFrame:
    frames = [gpd.read_file(f"zip://{download(path)}") for path in layer.files]
    raw = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=frames[0].crs).to_crs(4326)
    gdf = gpd.GeoDataFrame({"geoid": raw[layer.geoid].astype(str),
                            "name": layer.name(raw).astype(str)},
                           geometry=raw.geometry, crs=4326)
    if layer.token not in CROSS_STATE:
        # Island areas (AS, GU, MP, VI) have shapes but no Geocorr data; districts coded all Z
        # ("09ZZ", "33ZZZ") are water with no district, unassigned in the API.
        gdf = gdf[gdf["geoid"].str[:2].isin(STATES) & ~gdf["geoid"].str[2:].str.fullmatch("Z+")]
    if gdf["geoid"].duplicated().any():
        # Multi-part areas split across rows: merge so each GEOID is one feature.
        gdf = gdf.dissolve(by="geoid", aggfunc="first", as_index=False)
    return gdf


def write_tiles(layer: Layer, gdf: gpd.GeoDataFrame) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    geojson = CACHE / f"{layer.token}.geojsonl"
    gdf.to_file(geojson, driver="GeoJSONSeq")
    target = OUT / f"{layer.token}.pmtiles"
    subprocess.run([
        "tippecanoe", "--force", "--quiet",
        "-o", str(target), "-l", "areas",
        "-Z", str(layer.min_zoom), "-z", str(layer.max_zoom),
        "--coalesce-densest-as-needed", "--detect-shared-borders",
        "--extend-zooms-if-still-dropping", "--simplify-only-low-zooms",
        str(geojson),
    ], check=True)
    geojson.unlink()
    return target


def write_bbox(layer: Layer, gdf: gpd.GeoDataFrame) -> None:
    bounds = gdf.geometry.bounds.round(4)
    index = {g: [b.minx, b.miny, b.maxx, b.maxy]
             for g, b in zip(gdf["geoid"], bounds.itertuples(index=False))}
    (OUT / "bbox").mkdir(parents=True, exist_ok=True)
    (OUT / "bbox" / f"{layer.token}.json").write_text(json.dumps(index, separators=(",", ":")))


def match_rates(token: str, geoids: set[str]) -> tuple[float, float]:
    """(share of tile GEOIDs known to the API, share of API GEOIDs present in the tiles)."""
    api = {r[0] for r in duckdb.execute(
        "SELECT geoid FROM read_parquet(?) WHERE geo_type = ?", [str(GEOGRAPHIES_PARQUET), token]
    ).fetchall()}
    both = len(geoids & api)
    return both / len(geoids), (both / len(api) if api else 0.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("layers", nargs="*", metavar="TOKEN", help=f"default: all of {', '.join(LAYERS)}")
    args = parser.parse_args(argv)
    unknown = set(args.layers) - set(LAYERS)
    if unknown:
        parser.error(f"unknown layers: {sorted(unknown)}")
    if not shutil.which("tippecanoe"):
        sys.exit("tippecanoe not found: brew install tippecanoe")
    if not GEOGRAPHIES_PARQUET.exists():
        sys.exit(f"{GEOGRAPHIES_PARQUET} missing: build the API store first")

    failed = []
    for token in args.layers or LAYERS:
        layer = LAYERS[token]
        print(f"{token}:", flush=True)
        gdf = read_layer(layer)
        tiles = write_tiles(layer, gdf)
        write_bbox(layer, gdf)
        tiles_in_api, api_in_tiles = match_rates(token, set(gdf["geoid"]))
        ok = min(tiles_in_api, api_in_tiles) >= MIN_MATCH
        print(f"  {len(gdf):,} areas, {tiles.stat().st_size / 1e6:.1f} MB; GEOIDs: "
              f"{tiles_in_api:.2%} of tiles in API, {api_in_tiles:.2%} of API in tiles "
              f"{'ok' if ok else 'MISMATCH'}", flush=True)
        if not ok:
            failed.append(token)
    if failed:
        print(f"GEOID match below {MIN_MATCH:.0%}: {failed}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
