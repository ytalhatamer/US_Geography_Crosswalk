from mcp_server.detect import id_candidates, is_id_column, pad, parse_number, suggest_method, words


def test_words():
    assert words("Median_HH_Income2022") == {"median", "hh", "income"}
    assert words("totalPop") == {"total", "pop"}


def test_zip_with_dropped_zero_fits_zcta_and_county():
    cands = {c.geo_type: c for c in id_candidates("zip", ["1001", "36067", "02108"])}
    assert set(cands) == {"ZCTA", "County", "CBSA", "SLDU", "SLDL"}  # all 5 chars: the API decides
    assert cands["ZCTA"].padded == 1 and cands["ZCTA"].name_hint
    assert not cands["County"].name_hint
    assert id_candidates("zip", ["1001", "36067"])[0].geo_type == "ZCTA"  # name hint ranks first


def test_tract_and_block_group_lengths():
    # 11 digits: a tract, or a block group missing its leading zero; the API match rate decides.
    assert [c.geo_type for c in id_candidates("geoid", ["01001020100"])] == ["CensusTract", "CensusBlockGroup"]
    assert [c.geo_type for c in id_candidates("GEOID", ["1001020100"])] == ["CensusTract"]  # zero dropped
    assert [c.geo_type for c in id_candidates("bg", ["010010201001"])] == ["CensusBlockGroup"]


def test_non_codes_are_not_ids():
    assert id_candidates("name", ["Prattville", "36067"]) == []
    assert id_candidates("population", ["123", "45678"]) == []      # mixed lengths
    assert not is_id_column("population", ["1200", "1200", "980"])   # 4 digits but repeated, no hint
    assert is_id_column("zip", ["1001", "36067"])
    assert not is_id_column("median_income", ["70000", "36067"])  # a measure, even if it looks like ZIPs
    assert is_id_column("county_fips", ["01001", "36067"])


def test_pad_and_parse():
    assert pad(" 1001 ", 5) == "01001"
    assert parse_number("1,234") == 1234 and parse_number("$5") == 5 and parse_number("12.5%") == 12.5
    assert parse_number("NA") is None and parse_number("") is None and parse_number("abc") is None


def test_method_suggestions():
    cases = {
        ("population", ("120", "45")): "sum",
        ("median_household_income", ("61250", "48000")): "mean",
        ("total_income", ("100000", "2000")): "sum",
        ("unemployment_rate", ("4.2", "3.9")): "mean",
        ("poverty", ("12%", "8%")): "mean",
        ("share_insured", ("0.91", "0.88")): "mean",
        ("households", ("40", "12")): "sum",
        ("score", ("3", "7")): "sum",        # whole numbers, no hint: counts by default
        ("x", ("0.5", "0.25")): "mean",       # proportions
    }
    for (col, values), method in cases.items():
        assert suggest_method(col, list(values)).method == method, col
    assert suggest_method("name", ["Prattville", "Agawam"]) is None
    assert suggest_method("population", ["120", "NA", ""]).method == "sum"


def test_state_legislative_district_codes_with_letters():
    assert [c.geo_type for c in id_candidates("sldl", ["50A-1", "50a-2", "50ADD"])] == ["SLDL", "SLDU"]
    assert id_candidates("sldl", ["50A_1"]) == []
    assert pad("50a-1", 5) == "50A-1"


def test_looks_like_geoid():
    from mcp_server.detect import looks_like_geoid
    assert looks_like_geoid("01001") and looks_like_geoid("50a-1") and looks_like_geoid("1001")
    assert not looks_like_geoid("Agawam") and not looks_like_geoid("ADD")
