import duckdb
import pytest

from backend.tests.conftest import write_fixture_csvs
from pipeline.build_store import BuildError, build, geoid_sql
from pipeline.registry import GEOGRAPHIES


def test_geoid_sql_matches_python_builder():
    row = {"county": "01001", "tract": "0201.00", "blockgroup": "9", "state": "30", "zcta": " ",
           "place": "00175", "cbsa23": "99999", "puma22": "00100", "cd119": "01", "cd120": "01",
           "sduni20": "00099", "sdelem20": "00002", "sdsec20": "99999", "sldu26": "ADD", "sldl26": "A-1"}
    con = duckdb.connect()
    cols = ", ".join(f"'{v}' AS \"{k}\"" for k, v in row.items())
    for geo in GEOGRAPHIES:
        sql_value = con.execute(f"SELECT {geoid_sql(geo)} FROM (SELECT {cols})").fetchone()[0]
        assert sql_value == geo.build_geoid(row), geo.token


@pytest.mark.parametrize("code, expected", [("001", "50001"), ("A-1", "50A-1"), ("ZZZ", None),
                                            ("zzz", None), (" ", None)])
def test_state_legislative_district_geoids(code, expected):
    """VT codes have letters, ZZZ is "[not in any district]", NE has no lower house (blank)."""
    con = duckdb.connect()
    for token, column in (("SLDU", "sldu26"), ("SLDL", "sldl26")):
        geo = next(g for g in GEOGRAPHIES if g.token == token)
        row = {"state": "50", column: code}
        sql = f"SELECT {geoid_sql(geo)} FROM (SELECT '50' AS state, '{code}' AS \"{column}\")"
        assert geo.build_geoid(row) == con.execute(sql).fetchone()[0] == expected


def test_state_legislative_district_names_and_letters(tmp_path):
    src = tmp_path / "csv"
    src.mkdir()
    (src / "SLDL_County_Population.csv").write_text(
        '"state","sldl26","county","stab","CountyName","pop20","afact"\n'
        '"s","d","c","a","n","p","f"\n'
        '"50","A-1","50001","VT","Addison VT",3000,1\n'
        '"33","ZZZ","33015","NH","Rockingham NH",0,\n'
        '"31"," ","31055","NE","Douglas NE",500000,1\n')
    build(src, tmp_path / "data", allow_partial=True)
    rows = duckdb.sql(f"SELECT geo_type, geoid, name, state_fips FROM "
                      f"read_parquet('{tmp_path}/data/geographies.parquet') "
                      "WHERE geo_type = 'SLDL' ORDER BY geoid").fetchall()
    assert rows == [("SLDL", "50A-1", "VT Lower A-1", "50")]


def test_build_counts_and_nulls(tmp_path):
    write_fixture_csvs(tmp_path / "csv")
    stats = build(tmp_path / "csv", tmp_path / "data", allow_partial=True)
    assert stats["rows"] == 12 and stats["unassigned_target_rows"] == 1
    assert stats["unassigned_source_rows"] == 1
    assert stats["max_afact_sum_drift"] < 1e-12
    afacts = duckdb.sql(
        f"SELECT afact FROM read_parquet('{tmp_path}/data/crosswalk/**/*.parquet') "
        "WHERE source_geoid = '01003010100' OR source_geoid = '01003'").fetchall()
    assert afacts == [(None,), (None,)]


def test_build_requires_all_files_unless_partial(tmp_path):
    write_fixture_csvs(tmp_path / "csv")
    with pytest.raises(BuildError, match="missing"):
        build(tmp_path / "csv", tmp_path / "data")


def test_build_rejects_afact_inconsistent_with_weights(tmp_path):
    write_fixture_csvs(tmp_path / "csv")
    f = tmp_path / "csv" / "County_CensusTract_Population.csv"
    f.write_text(f.read_text().replace("0.3333", "0.5"))
    with pytest.raises(BuildError, match="differs from Geocorr"):
        build(tmp_path / "csv", tmp_path / "data", allow_partial=True)


def _afacts(data_dir, pair):
    return dict(duckdb.sql(
        f"SELECT target_geoid, afact FROM read_parquet('{data_dir}/crosswalk/{pair}/*.parquet')"
    ).fetchall())


def test_afact_recomputed_to_undo_geocorr_rounding(tmp_path):
    """3 equal pieces: Geocorr publishes 0.3333 each (sum 0.9999); the store has exact thirds."""
    src = tmp_path / "csv"
    src.mkdir()
    (src / "County_CensusTract_Population.csv").write_text(
        '"county","tract","CountyName","pop20","afact"\n"c","t","n","p","f"\n'
        + "".join(f'"01001","000{i}.00","Autauga AL",100,0.3333\n' for i in range(1, 4)))
    build(src, tmp_path / "data", allow_partial=True)
    afacts = _afacts(tmp_path / "data", "weight=Population/source_geo=County/target_geo=CensusTract")
    assert all(a == pytest.approx(1 / 3, abs=1e-12) for a in afacts.values())


def test_tiny_land_source_keeps_geocorr_afact(tmp_path):
    """Land is rounded to 0.0001 sq mi; for a 0.0003 sq mi source Geocorr's afact is more precise."""
    src = tmp_path / "csv"
    src.mkdir()
    (src / "County_CensusTract_LandArea.csv").write_text(
        '"county","tract","CountyName","LandSQMI","afact"\n"c","t","n","l","f"\n'
        '"01001","0001.00","Autauga AL",0.0002,0.6\n"01001","0002.00","Autauga AL",0.0001,0.4\n')
    build(src, tmp_path / "data", allow_partial=True)
    afacts = _afacts(tmp_path / "data", "weight=LandArea/source_geo=County/target_geo=CensusTract")
    assert afacts == {"01001000100": 0.6, "01001000200": 0.4}


def test_congressional_zz_means_no_district():
    """Census codes water-only areas (CT, IL, NH) as district ZZ; they are unassigned, not a district."""
    con = duckdb.connect()
    for token, column in (("CD119", "cd119"), ("CD120", "cd120")):
        geo = next(g for g in GEOGRAPHIES if g.token == token)
        for code, expected in (("ZZ", None), ("01", "0901")):
            sql = f"SELECT {geoid_sql(geo)} FROM (SELECT '09' AS state, '{code}' AS \"{column}\")"
            assert geo.build_geoid({"state": "09", column: code}) == con.execute(sql).fetchone()[0] == expected
