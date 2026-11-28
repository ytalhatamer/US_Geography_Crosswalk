"""County FIPS and ZCTA codes are both 5 digits and overlap (1,506 real codes, e.g. 01001 is
Autauga County, AL and ZCTA 01001 in Agawam, MA). These tests make sure the API never mixes them.

Fixture: County 01001 = Autauga AL (tracts 01001020100/01001020200);
         ZCTA 01001 = Agawam, MA -> County 25013 Hampden MA.
"""
import csv
import io

import duckdb
import pytest

SHARED = "01001"


def test_store_keeps_both_meanings(store_dir):
    rows = duckdb.sql(
        f"SELECT geo_type, name, state_fips FROM read_parquet('{store_dir}/geographies.parquet') "
        f"WHERE geoid = '{SHARED}' ORDER BY geo_type").fetchall()
    assert rows == [("County", "Autauga AL", "01"), ("ZCTA", "Agawam, MA", None)]


def test_search_is_scoped_to_the_geography_type(client):
    county = client.get("/api/v1/geographies/County", params={"q": SHARED}).json()
    zcta = client.get("/api/v1/geographies/ZCTA", params={"q": SHARED}).json()
    assert [(i["geo_type"], i["name"]) for i in county["items"]] == [("County", "Autauga AL")]
    assert [(i["geo_type"], i["name"]) for i in zcta["items"]] == [("ZCTA", "Agawam, MA")]


def test_resolve_lists_every_meaning(client):
    body = client.get(f"/api/v1/geoids/{SHARED}").json()
    assert body == {"geoid": SHARED, "matches": [
        {"geo_type": "ZCTA", "geoid": SHARED, "name": "Agawam, MA", "state_fips": None},
        {"geo_type": "County", "geoid": SHARED, "name": "Autauga AL", "state_fips": "01"},
    ]}


def test_resolve_unique_and_unknown_codes(client):
    assert [m["geo_type"] for m in client.get("/api/v1/geoids/36067").json()["matches"]] == ["ZCTA"]
    assert client.get("/api/v1/geoids/25013").json()["matches"][0]["name"] == "Hampden MA"
    assert client.get("/api/v1/geoids/99998").json()["matches"] == []


def test_zcta_source_means_the_zcta(client):
    """ZCTA 01001 -> County must go to Hampden MA, not to Autauga County's tracts."""
    body = client.get("/api/v1/crosswalk/ZCTA/County", params={"ids": SHARED}).json()
    assert [(r["source_geoid"], r["target_geoid"], r["target_name"]) for r in body["rows"]] == [
        (SHARED, "25013", "Hampden MA")]


def test_county_source_means_the_county(client):
    body = client.get("/api/v1/crosswalk/County/CensusTract", params={"ids": SHARED}).json()
    assert [r["target_geoid"] for r in body["rows"]] == ["01001020100", "01001020200"]
    assert all(r["target_geoid"].startswith(SHARED) for r in body["rows"])


def test_county_target_names_come_from_counties(client):
    """ZCTA 36067 -> County 01001 must be named Autauga AL, never Agawam, MA."""
    body = client.get("/api/v1/crosswalk/ZCTA/County", params={"ids": "36067"}).json()
    assert [(r["target_geoid"], r["target_name"]) for r in body["rows"]] == [(SHARED, "Autauga AL")]


def test_export_names_each_side_from_its_own_type(client):
    rows = list(csv.DictReader(io.StringIO(
        client.get("/api/v1/crosswalk/ZCTA/County/export").text)))
    by_source = {r["source_geoid"]: r for r in rows if r["source_geoid"] == SHARED}
    assert by_source[SHARED]["source_name"] == "Agawam, MA"
    assert by_source[SHARED]["target_name"] == "Hampden MA"
    autauga = [r for r in rows if r["target_geoid"] == SHARED]
    assert autauga and {r["target_name"] for r in autauga} == {"Autauga AL"}
    assert SHARED not in {r["source_geoid"] for r in autauga}


def test_state_filter_ignores_zcta_prefix(client):
    """ZCTA 01001's leading '01' is not Alabama: an AL export must exclude it, an MA one include it."""
    def sources(state):
        text = client.get("/api/v1/crosswalk/ZCTA/County/export", params={"state": state}).text
        return {r["source_geoid"] for r in csv.DictReader(io.StringIO(text))}
    assert SHARED not in sources("01")
    assert SHARED in sources("25")


def test_apportion_uses_the_source_type(client):
    as_zcta = client.post("/api/v1/apportion", json={
        "source": "ZCTA", "target": "County", "values": {SHARED: 10}}).json()
    assert [(r["target_geoid"], r["value"]) for r in as_zcta["results"]] == [("25013", 10)]
    as_county = client.post("/api/v1/apportion", json={
        "source": "County", "target": "CensusTract", "values": {SHARED: 10}}).json()
    assert {r["target_geoid"] for r in as_county["results"]} == {"01001020100", "01001020200"}


@pytest.mark.parametrize("source, target, bad_id", [
    ("County", "CensusTract", "01001020100"),   # a tract GEOID sent as a county
    ("ZCTA", "County", "1001"),                 # leading zero dropped (e.g. by a spreadsheet)
    ("CensusTract", "ZCTA", "01001"),           # a county/ZCTA code sent as a tract
    ("ZCTA", "County", "0100A"),
])
def test_wrong_length_ids_are_rejected(client, source, target, bad_id):
    r = client.get(f"/api/v1/crosswalk/{source}/{target}", params={"ids": bad_id})
    assert r.status_code == 422
    assert r.json()["code"] == "INVALID_GEOID" and r.json()["invalid_ids"] == [bad_id]


@pytest.mark.parametrize("ids, expected", [(["50a-1", "50A-1", "01105"], ["50A-1", "01105"]),
                                           (["50ADD"], ["50ADD"])])
def test_state_legislative_district_ids_may_contain_letters(ids, expected):
    from backend.services.crosswalk_service import clean_ids
    assert clean_ids("SLDL", ids) == expected


@pytest.mark.parametrize("bad", ["50A_1", "5A-1", "50A-12", "0101"])
def test_state_legislative_district_rejects_malformed_ids(bad):
    from backend.errors import ApiError
    from backend.services.crosswalk_service import clean_ids
    with pytest.raises(ApiError, match="3-character district"):
        clean_ids("SLDU", [bad])


def test_numeric_geographies_still_reject_letters(client):
    r = client.get("/api/v1/crosswalk/ZCTA/County", params={"ids": "01A01"})
    assert r.status_code == 422 and r.json()["code"] == "INVALID_GEOID"


def test_geoid_lookup_accepts_letter_codes(client):
    r = client.get("/api/v1/geoids/50a-1")
    assert r.status_code == 200 and r.json()["matches"] == []
