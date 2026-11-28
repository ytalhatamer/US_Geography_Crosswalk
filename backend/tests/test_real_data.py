"""Checks against the real store in data/. Skipped when it hasn't been built.

Run only these with: pytest -m integration
"""
import csv
import io
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

from backend.database import Store
from backend.docs import GEOID_EXAMPLES
from backend.main import app

DATA = Path(__file__).resolve().parents[2] / "data"
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not (DATA / "geographies.parquet").exists(), reason="data/ not built"),
]


@pytest.fixture(scope="module")
def real_store():
    store = Store(DATA)
    yield store
    store.close()


@pytest.fixture
def api(real_store, monkeypatch):
    # No `with`: the lifespan would replace/close the store. Restored after each test.
    monkeypatch.setattr(app.state, "store", real_store, raising=False)
    return TestClient(app)


def geos(sql):
    return duckdb.sql(sql.replace("GEOS", f"read_parquet('{DATA}/geographies.parquet')")).fetchall()


def test_county_and_zcta_codes_overlap_but_stay_separate():
    shared = geos("SELECT count(*) FROM GEOS a JOIN GEOS b USING (geoid) "
                  "WHERE a.geo_type = 'County' AND b.geo_type = 'ZCTA'")[0][0]
    assert shared == 1506
    assert geos("SELECT count(*) FROM GEOS GROUP BY geo_type, geoid HAVING count(*) > 1") == []


def test_01001_means_autauga_or_agawam(api):
    matches = {m["geo_type"]: m["name"] for m in api.get("/api/v1/geoids/01001").json()["matches"]}
    assert matches == {"County": "Autauga AL", "ZCTA": "Agawam, MA",       # SLD codes are 5 characters too
                       "SLDU": "AL Upper 001", "SLDL": "AL Lower 001"}
    zcta = api.get("/api/v1/crosswalk/ZCTA/County", params={"ids": "01001"}).json()["rows"]
    assert [(r["target_geoid"], r["target_name"]) for r in zcta] == [("25013", "Hampden MA")]
    county = api.get("/api/v1/crosswalk/County/ZCTA", params={"ids": "01001"}).json()["rows"]
    assert county and all(r["target_geoid"].startswith("36") for r in county)  # AL ZCTAs


def test_alabama_zcta_export_has_no_new_england_zctas(api):
    """ZCTAs 01xxx/02xxx are in MA/RI/NH; their '01' prefix must not match Alabama."""
    text = api.get("/api/v1/crosswalk/ZCTA/County/export", params={"state": "01"}).text
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) > 500
    assert {r["target_geoid"][:2] for r in rows} == {"01"}
    assert not [r["source_geoid"] for r in rows if r["source_geoid"][:2] in ("01", "02")]


def test_documented_geoid_examples_exist(real_store):
    cur = real_store.cursor()
    for geo_type, (geoid, _) in GEOID_EXAMPLES.items():
        found = cur.execute("SELECT count(*) FROM geographies WHERE geo_type = ? AND geoid = ?",
                            [geo_type, geoid]).fetchone()[0]
        assert found == 1, (geo_type, geoid)


def test_large_source_afacts_sum_to_one(api):
    rows = api.post("/api/v1/crosswalk/County/CensusBlockGroup",
                    json={"ids": ["06037"], "weight": "LandArea"}).json()["rows"]
    assert len(rows) > 6000
    assert sum(r["afact"] for r in rows) == pytest.approx(1, abs=1e-9)
    assert sum(r["afact_geocorr"] for r in rows) < 0.95  # Geocorr's rounding loss


def test_alabama_population_is_conserved(api):
    tract_pop = dict(duckdb.sql(
        f"SELECT source_geoid, sum(weight_value) FROM read_parquet('{DATA}/crosswalk/"
        "weight=Population/source_geo=CensusTract/target_geo=County/*.parquet') "
        "WHERE starts_with(source_geoid, '01') GROUP BY 1").fetchall())
    body = api.post("/api/v1/apportion", json={
        "source": "CensusTract", "target": "ZCTA", "values": tract_pop}).json()
    total = sum(r["value"] for r in body["results"]) + body["unassigned_value"]
    assert total == pytest.approx(5_024_279)  # Alabama, 2020 census


def test_every_documented_example_works(api):
    """Body examples, and the path/query examples the reference pre-fills, all return 200."""
    spec = api.get("/openapi.json").json()
    tried = 0
    for path, methods in spec["paths"].items():
        for method, op in methods.items():
            params = {p["name"]: next(iter(p["examples"].values()))["value"]
                      for p in op.get("parameters", []) if "examples" in p}
            url = path
            for name in ("source", "target", "geo_type", "geoid"):
                url = url.replace("{%s}" % name, str(params.pop(name, "")))
            bodies = op.get("requestBody", {}).get("content", {}).get("application/json", {})
            if method == "post":
                for name, ex in bodies.get("examples", {}).items():
                    r = api.post(url, json=ex["value"])
                    assert r.status_code == 200, (url, name, r.text)
                    tried += 1
            else:
                r = api.get(url, params=params)
                assert r.status_code == 200, (url, params, r.text[:200])
                tried += 1
    assert tried == 10  # 5 GET operations + 5 POST body examples
