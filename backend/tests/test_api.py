import pytest

T1, T2, T3 = "01001020100", "01001020200", "01003010100"


def test_root_serves_frontend(client):
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]


def test_catalog(client):
    body = client.get("/api/v1/geographies").json()
    assert body["available_pairs"] == 3
    assert {g["token"] for g in body["geographies"]} >= {"CensusTract", "ZCTA", "CD120"}
    assert [w["token"] for w in body["weights"]] == ["Population", "LandArea", "HousingUnits"]


def test_search_geographies(client):
    body = client.get("/api/v1/geographies/ZCTA", params={"q": "Pratt"}).json()
    assert body["total"] == 1 and body["items"][0] == {
        "geo_type": "ZCTA", "geoid": "36067", "name": "Prattville, AL", "state_fips": None}
    tracts = client.get("/api/v1/geographies/CensusTract", params={"state": "01"}).json()
    assert tracts["total"] == 3
    assert tracts["items"][0]["name"] == "Tract 0201.00, Autauga AL"


def test_lookup(client):
    body = client.get("/api/v1/crosswalk/CensusTract/ZCTA",
                      params={"ids": f"{T1},99999999999"}).json()
    assert body["not_found"] == ["99999999999"]
    rows = {r["target_geoid"]: r for r in body["rows"]}
    assert rows["36067"]["afact"] == 0.6 and rows["36003"]["afact"] == 0.4
    assert rows["36067"]["target_name"] == "Prattville, AL"
    # 600 of ZCTA 36067's 1100 people come from T1
    assert rows["36067"]["afact_reverse"] == pytest.approx(600 / 1100)


def test_zero_weight_source_and_unassigned(client):
    body = client.get("/api/v1/crosswalk/CensusTract/ZCTA", params={"ids": T3}).json()
    assert body["rows"] == [{"source_geoid": T3, "target_geoid": None, "target_name": "[not in any ZCTA]",
                             "weight_value": 0.0, "afact": None, "afact_geocorr": None,
                             "afact_reverse": None}]
    hidden = client.get("/api/v1/crosswalk/CensusTract/ZCTA",
                        params={"ids": T3, "include_unassigned": False}).json()
    assert hidden["rows"] == [] and hidden["not_found"] == [T3]


def test_bulk_lookup(client):
    r = client.post("/api/v1/crosswalk/County/CensusTract", json={"ids": ["01001"]})
    assert [row["target_geoid"] for row in r.json()["rows"]] == [T1, T2]


def test_apportion_sum(client):
    r = client.post("/api/v1/apportion", json={
        "source": "CensusTract", "target": "ZCTA", "values": {T1: 100, T2: 50, "01999999999": 1}})
    body = r.json()
    values = {x["target_geoid"]: x["value"] for x in body["results"]}
    assert values == {"36003": pytest.approx(40), "36067": pytest.approx(110)}
    assert body["not_found"] == ["01999999999"] and body["unassigned_value"] == 0


def test_apportion_reports_zero_weight_sources(client):
    body = client.post("/api/v1/apportion", json={
        "source": "CensusTract", "target": "ZCTA", "values": {T1: 100, T3: 7}}).json()
    assert body["zero_weight"] == [T3]
    assert sum(x["value"] for x in body["results"]) == pytest.approx(100)


def test_apportion_mean_weights_by_intersection(client):
    r = client.post("/api/v1/apportion", json={
        "source": "CensusTract", "target": "ZCTA", "method": "mean", "values": {T1: 10, T2: 20}})
    values = {x["target_geoid"]: x["value"] for x in r.json()["results"]}
    assert values["36067"] == pytest.approx((10 * 600 + 20 * 500) / 1100)
    assert values["36003"] == pytest.approx(10)


@pytest.mark.parametrize("url, status", [
    ("/api/v1/crosswalk/Nation/ZCTA?ids=1", 422),          # unknown geography
    ("/api/v1/crosswalk/CensusTract/ZCTA?ids=1&weight=Income", 422),
    ("/api/v1/crosswalk/ZCTA/ZCTA?ids=1", 400),            # same geography
    ("/api/v1/crosswalk/ZCTA/CBSA?ids=1", 404),            # pair not downloaded
    ("/api/v1/geographies/County?state=1", 422),           # bad FIPS
])
def test_errors(client, url, status):
    assert client.get(url).status_code == status


def test_etag_revalidation(client):
    first = client.get("/api/v1/geographies")
    assert first.headers["Cache-Control"].startswith("public")
    again = client.get("/api/v1/geographies", headers={"If-None-Match": first.headers["ETag"]})
    assert again.status_code == 304


def test_catalog_reports_which_geographies_have_map_tiles(client, tmp_path, monkeypatch):
    (tmp_path / "County.pmtiles").write_bytes(b"x")
    monkeypatch.setenv("CROSSWALK_TILES_DIR", str(tmp_path))
    geos = {g["token"]: g["has_boundaries"] for g in client.get("/api/v1/geographies").json()["geographies"]}
    assert geos["County"] is True and geos["SLDU"] is False and len(geos) == 14


def test_catalog_has_no_boundaries_without_a_tiles_dir(client, tmp_path, monkeypatch):
    monkeypatch.setenv("CROSSWALK_TILES_DIR", str(tmp_path / "missing"))
    geos = client.get("/api/v1/geographies").json()["geographies"]
    assert not any(g["has_boundaries"] for g in geos)
