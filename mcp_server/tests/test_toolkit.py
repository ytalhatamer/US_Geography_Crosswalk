import csv

import pytest

from mcp_server.toolkit import ApiCallError

pytestmark = pytest.mark.anyio


async def test_list_geographies(kit):
    cat = await kit.list_geographies()
    geos = {g.geo_type: g for g in cat.geographies}
    assert len(geos) == 12 and cat.weights == ["Population", "LandArea", "HousingUnits"]
    assert geos["ZCTA"].geoid_digits == 5 and not geos["ZCTA"].state_prefixed
    assert geos["County"].state_prefixed and cat.loaded_pairs == 3
    assert "ZCTA" in cat.guidance and "sum" in cat.guidance


async def test_find_ambiguous_code(kit):
    res = await kit.find_geography("01001")
    assert res.ambiguous
    assert {(c.geo_type, c.name) for c in res.candidates} == {("County", "Autauga AL"), ("ZCTA", "Agawam, MA")}
    only_zcta = await kit.find_geography("01001", geo_type="ZCTA")
    assert [c.name for c in only_zcta.candidates] == ["Agawam, MA"] and not only_zcta.ambiguous


async def test_find_restores_leading_zero(kit):
    res = await kit.find_geography("1001")
    assert res.ambiguous and "leading zero restored" in res.note
    assert {c.geoid for c in res.candidates} == {"01001"}


async def test_find_by_name_and_unknown(kit):
    res = await kit.find_geography("Pratt")
    assert [(c.geo_type, c.geoid) for c in res.candidates] == [("ZCTA", "36067")]
    assert (await kit.find_geography("99998")).candidates == []
    assert (await kit.find_geography("Nowhere")).note.startswith("No area name")


async def test_get_overlaps_uses_the_requested_type(kit):
    ov = await kit.get_overlaps("ZCTA", "01001")
    assert ov.name == "Agawam, MA"
    assert [(c.geo_type, c.name) for c in ov.same_code_in] == [("County", "Autauga AL")]
    county = next(t for t in ov.targets if t.geo_type == "County")
    assert county.count == 1 and county.rows[0].geoid == "25013" and county.rows[0].name == "Hampden MA"
    assert county.rows[0].population_share == 1 and county.rows[0].land_share is None  # LandArea not in fixture
    # Pairs missing from the fixture report the API's error code instead of failing the call.
    tract = next(t for t in ov.targets if t.geo_type == "CensusTract")
    assert tract.error.startswith("PAIR_NOT_AVAILABLE")


async def test_get_overlaps_split_zcta(kit):
    ov = await kit.get_overlaps("ZCTA", "36003", targets=["County"])
    rows = ov.targets[0].rows
    assert [(r.geoid, r.population_share) for r in rows] == [("01001", 0.8), ("13001", 0.2)]
    assert rows[0].share_of_target_population == pytest.approx(400 / 1500)


async def test_errors_keep_the_api_code(kit):
    with pytest.raises(ApiCallError) as exc:
        await kit.crosswalk("County", "CensusTract", ["01001020100"])
    assert exc.value.code == "INVALID_GEOID" and exc.value.invalid_ids == ["01001020100"]
    assert str(exc.value).startswith("INVALID_GEOID:")
    with pytest.raises(ApiCallError, match="VALIDATION_ERROR"):
        await kit.crosswalk("Nation", "County", ["1"])


@pytest.mark.parametrize("method", ["sum", "mean"])
async def test_apportion_matches_the_rest_endpoint(kit, method):
    values = {"01001": 100.0, "36067": 200.0, "36003": 50.0}
    ours = await kit.apportion("ZCTA", "County", values, method)
    rest = (await kit.client.post("/api/v1/apportion", json={
        "source": "ZCTA", "target": "County", "values": values, "method": method})).json()
    assert {r.target_geoid: r.value for r in ours.results} == pytest.approx(
        {r["target_geoid"]: r["value"] for r in rest["results"]})
    if method == "sum":
        assert ours.total_in == ours.total_out == pytest.approx(350)


def write_csv(path, rows):
    with path.open("w", newline="") as fh:
        csv.writer(fh).writerows(rows)


ZIP_CSV = [["zip", "population", "median_income", "label"],
           ["1001", "100", "70000", "a"],      # dropped leading zero: ZCTA 01001
           ["36067", "200", "50000", "b"],
           ["36003", "50", "40000", "c"]]


async def test_inspect_csv(kit, tmp_path):
    write_csv(tmp_path / "zips.csv", ZIP_CSV)
    info = await kit.inspect_csv("zips.csv")
    assert info.rows == 3
    [idcol] = info.id_columns
    assert idcol.column == "zip" and not idcol.ambiguous
    best = idcol.matches[0]
    assert (best.geo_type, best.match_rate, best.needs_zero_padding) == ("ZCTA", 1.0, 1)
    county = next(m for m in idcol.matches if m.geo_type == "County")
    assert county.match_rate == pytest.approx(1 / 3, abs=1e-3)       # only 01001 is also a county
    methods = {c.name: c.suggested_method for c in info.columns}
    assert methods == {"zip": None, "population": "sum", "median_income": "mean", "label": None}


async def test_apportion_csv(kit, tmp_path):
    write_csv(tmp_path / "zips.csv", ZIP_CSV)
    s = await kit.apportion_csv("zips.csv", "zip", "ZCTA", "County",
                                {"population": "sum", "median_income": "mean"})
    assert s.rows_in == 3 and s.rows_out == 3 and s.ids_not_found == []
    pop = next(c for c in s.columns if c.column == "population")
    assert pop.total_in == pop.total_out == 350 and pop.conserved
    with open(s.output_path, newline="") as fh:
        out = {r["County_geoid"]: r for r in csv.DictReader(fh)}
    assert float(out["01001"]["population"]) == pytest.approx(240)       # 200·1 + 50·0.8
    assert float(out["13001"]["population"]) == pytest.approx(10)
    assert float(out["25013"]["population"]) == pytest.approx(100)       # ZCTA 01001 -> Hampden MA
    assert float(out["01001"]["median_income"]) == pytest.approx((50000 * 1100 + 40000 * 400) / 1500)
    assert out["01001"]["name"] == "Autauga AL" and out["01001"]["source_count"] == "2"


async def test_apportion_csv_guards(kit, tmp_path):
    write_csv(tmp_path / "dupes.csv", [["zip", "pop"], ["36067", "1"], ["36067", "2"]])
    with pytest.raises(ApiCallError, match="DUPLICATE_IDS"):
        await kit.apportion_csv("dupes.csv", "zip", "ZCTA", "County", {"pop": "sum"})
    with pytest.raises(ApiCallError, match="UNKNOWN_COLUMN"):
        await kit.apportion_csv("dupes.csv", "zip", "ZCTA", "County", {"nope": "sum"})
    with pytest.raises(ApiCallError, match="PATH_NOT_ALLOWED"):
        await kit.inspect_csv("../outside.csv")
    with pytest.raises(ApiCallError, match="FILE_NOT_FOUND"):
        await kit.inspect_csv("missing.csv")
