import pytest

from pipeline.download import (
    GeocorrError,
    Job,
    build_params,
    chunk_states,
    extract_csv_link,
    is_state_nested,
    select_jobs,
    validate_csv,
)
from pipeline.registry import GEOGRAPHY_BY_TOKEN as G, STATES, WEIGHT_BY_TOKEN as W, pairs

BG_TRACT = Job(G["CensusBlockGroup"], G["CensusTract"], W["Population"])


def test_registry_counts():
    assert len(STATES) == 52 and len(set(STATES)) == 52
    assert len(pairs()) == 182
    assert len(select_jobs(None, None)) == 546


def test_params_untick_zero_blocks_and_select_all_states():
    params = build_params(BG_TRACT)
    keys = [k for k, _ in params]
    assert "nozerob" not in keys
    assert [v for k, v in params if k == "state"] == list(STATES)
    d = dict(params)
    assert (d["g1_"], d["g2_"], d["wtvar"], d["filefmt"]) == ("blockgroup", "tract", "pop20", "csv")
    # SAS fails without the empty fields
    assert d["latitude"] == "" and d["kiloms"] == "0"


def test_extract_csv_link():
    html = '<p>Delimited output file: \n<b><a href="/temp/geocorr2022_2627609376.csv " target="_blank">'
    assert extract_csv_link(html) == "https://mcdc.missouri.edu/temp/geocorr2022_2627609376.csv"


def test_extract_csv_link_reports_sas_error():
    html = "<pre>\nERROR: Variable SDUNI25 not found.\n</pre>"
    with pytest.raises(GeocorrError, match="SDUNI25"):
        extract_csv_link(html)


CSV_OK = (
    '"county","tract","blockgroup","CountyName","pop20","afact"\n'
    '"County code","Tract","Block group","County name","Total population","factor"\n'
    '"01001","0201.00","1","Autauga AL",575,1 \n'
)


def test_validate_csv():
    assert validate_csv(CSV_OK, BG_TRACT) == 1


def test_validate_csv_rejects_wrong_header():
    with pytest.raises(GeocorrError, match="missing"):
        validate_csv(CSV_OK, Job(G["County"], G["ZCTA"], W["Population"]))


def test_geoid_builders():
    row = {"county": "01001", "tract": "0201.00", "blockgroup": "1", "state": "30",
           "place": "00175", "zcta": " ", "cbsa23": "99999", "cd119": "01"}
    assert G["CensusBlockGroup"].build_geoid(row) == "010010201001"
    assert G["CensusTract"].build_geoid(row) == "01001020100"
    assert G["Place"].build_geoid(row) == "3000175"
    assert G["CD119"].build_geoid(row) == "3001"
    assert G["ZCTA"].build_geoid(row) is None    # "[not in a ZCTA]"
    assert G["CBSA"].build_geoid(row) is None    # "[not in any CBSA]"


def test_split_states_only_for_state_nested_sources():
    assert is_state_nested(G["CensusTract"]) and is_state_nested(G["Place"])
    assert not is_state_nested(G["ZCTA"]) and not is_state_nested(G["CBSA"])
    groups = chunk_states(4)
    assert sum(len(g) for g in groups) == 52 and len(groups) == 4


def test_decode_csv_handles_cp1252_mislabelled_as_utf8():
    from pipeline.download import decode_csv
    assert decode_csv(b'"A\xf1asco Municipio PR"') == '"Añasco Municipio PR"'
    assert decode_csv('"Añasco"'.encode()) == '"Añasco"'


def test_block_group_9_is_not_the_unassigned_sentinel():
    row = {"county": "01001", "tract": "0201.00", "blockgroup": "9"}
    assert G["CensusBlockGroup"].build_geoid(row) == "010010201009"


def test_client_verifies_with_the_os_trust_store(tmp_path):
    """Geocorr's chain ends at a root certifi lacks (2026-10); the OS store has it."""
    import truststore
    from pipeline.download import Downloader
    client = Downloader(out_dir=tmp_path)._client()
    ctx = client._transport._pool._ssl_context
    assert isinstance(ctx, truststore.SSLContext) and ctx.verify_mode.name == "CERT_REQUIRED"
