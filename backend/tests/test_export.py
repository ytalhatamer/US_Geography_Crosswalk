"""Export endpoint: /api/v1/crosswalk/{source}/{target}/export."""
import csv
import glob
import io
import os
import tempfile

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend.errors import ApiError
from backend.services import crosswalk_service

COLUMNS = ["source_geoid", "source_name", "target_geoid", "target_name",
           "weight_value", "afact", "afact_geocorr", "afact_reverse"]
URL = "/api/v1/crosswalk/{}/{}/export"


def export_csv(client, source, target, **params):
    r = client.get(URL.format(source, target), params=params)
    assert r.status_code == 200, r.text
    return r, list(csv.DictReader(io.StringIO(r.text)))


def export_parquet(client, source, target, **params):
    r = client.get(URL.format(source, target), params={**params, "format": "parquet"})
    assert r.status_code == 200, r.text
    return r, pq.read_table(io.BytesIO(r.content))


def test_csv_full_contents(client):
    r, rows = export_csv(client, "CensusTract", "ZCTA")
    assert r.headers["content-type"].startswith("text/csv")
    assert r.headers["content-disposition"] == 'attachment; filename="CensusTract_ZCTA_Population.csv"'
    assert list(rows[0]) == COLUMNS
    assert [(x["source_geoid"], x["target_geoid"], x["afact"]) for x in rows] == [
        ("01001020100", "36003", "0.4"),
        ("01001020100", "36067", "0.6"),
        ("01001020200", "36067", "1"),
        ("01003010100", "", ""),          # zero-weight source: no target, no afact
    ]
    assert rows[0]["source_name"] == "Tract 0201.00, Autauga AL"
    assert rows[0]["target_name"] == "Autaugaville, AL"
    assert float(rows[1]["afact_reverse"]) == pytest.approx(600 / 1100)


def test_csv_keeps_leading_zeros(client):
    raw = client.get(URL.format("County", "CensusTract")).text
    # GEOIDs are quoted strings, so spreadsheet/CSV readers don't turn 01001 into 1001.
    assert '"01001","Autauga AL","01001020100"' in raw


def test_unassigned_rows_are_labelled(client):
    _, rows = export_csv(client, "CensusTract", "ZCTA")
    assert rows[-1]["target_name"] == "[not in any ZCTA]"
    _, rows = export_csv(client, "ZCTA", "County")
    bucket = [x for x in rows if x["source_geoid"] == ""]
    assert bucket == [{"source_geoid": "", "source_name": "[not in any ZCTA]",
                       "target_geoid": "01003", "target_name": "Baldwin AL", "weight_value": "20",
                       "afact": "1", "afact_geocorr": "1", "afact_reverse": "1"}]


def test_parquet_matches_csv(client):
    _, rows = export_csv(client, "ZCTA", "County")
    r, table = export_parquet(client, "ZCTA", "County")
    assert r.headers["content-disposition"] == 'attachment; filename="ZCTA_County_Population.parquet"'
    assert table.column_names == COLUMNS
    assert table.schema.field("source_geoid").type == pa.string()
    assert table.num_rows == len(rows) == 5
    assert table.column("target_geoid").to_pylist() == [x["target_geoid"] or None for x in rows]


def test_state_filter_on_state_nested_source(client):
    r, rows = export_csv(client, "CensusTract", "ZCTA", state="01")
    assert r.headers["content-disposition"].endswith('_01.csv"')
    assert {x["source_geoid"][:2] for x in rows} == {"01"} and len(rows) == 4


def test_state_filter_on_cross_state_source_uses_target(client):
    """ZCTA 36003 straddles AL/GA: a GA export shows only its GA piece, with its whole-ZCTA afact."""
    _, ga = export_csv(client, "ZCTA", "County", state="13")
    assert [(x["source_geoid"], x["target_geoid"], x["afact"]) for x in ga] == [
        ("36003", "13001", "0.2")]
    _, al = export_csv(client, "ZCTA", "County", state="01")
    assert {x["target_geoid"][:2] for x in al} == {"01"} and len(al) == 3
    assert any(x["source_name"] == "[not in any ZCTA]" for x in al)


def test_empty_result_still_has_header(client):
    _, rows = export_csv(client, "CensusTract", "ZCTA", state="02")
    assert rows == []
    r = client.get(URL.format("CensusTract", "ZCTA"), params={"state": "02"})
    assert r.text.splitlines() == [",".join(f'"{c}"' for c in COLUMNS)]
    _, table = export_parquet(client, "CensusTract", "ZCTA", state="02")
    assert table.num_rows == 0 and table.column_names == COLUMNS


def test_csv_streams_in_batches_with_one_header(client, monkeypatch):
    monkeypatch.setattr(crosswalk_service, "EXPORT_BATCH_ROWS", 1)
    r = client.get(URL.format("CensusTract", "ZCTA"))
    lines = r.text.splitlines()
    assert len(lines) == 5 and sum(line.startswith('"source_geoid"') for line in lines) == 1


def test_parquet_temp_files_are_removed(client):
    pattern = os.path.join(tempfile.gettempdir(), "*.parquet")
    before = set(glob.glob(pattern))
    for _ in range(3):
        export_parquet(client, "County", "CensusTract")
    assert set(glob.glob(pattern)) - before == set()


def test_export_is_gzipped_when_accepted(client):
    r = client.get(URL.format("CensusTract", "ZCTA"), headers={"Accept-Encoding": "gzip"})
    assert r.headers["content-encoding"] == "gzip"


@pytest.mark.parametrize("source, target, params, status", [
    ("ZCTA", "CBSA", {}, 404),                         # pair not loaded
    ("CensusTract", "ZCTA", {"weight": "LandArea"}, 404),
    ("CensusTract", "ZCTA", {"format": "xlsx"}, 422),
    ("CensusTract", "ZCTA", {"state": "1"}, 422),
    ("CensusTract", "ZCTA", {"state": "AL"}, 422),
    ("ZCTA", "ZCTA", {}, 400),
])
def test_export_errors(client, source, target, params, status):
    assert client.get(URL.format(source, target), params=params).status_code == status


def test_state_filter_rejected_when_no_side_has_a_state(store_dir):
    from backend.database import Store
    store = Store(store_dir)
    store.available_pairs.add(("Population", "ZCTA", "CBSA"))
    with pytest.raises(ApiError) as exc:
        crosswalk_service.export_query(store, "Population", "ZCTA", "CBSA", "01")
    assert exc.value.spec.code == "STATE_FILTER_UNSUPPORTED"
    store.close()
