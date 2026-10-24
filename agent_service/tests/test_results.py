"""Compact tool results: exact counts and totals, top rows only, always valid JSON."""
import json

import pytest

from agent_service.llm import LLMClient
from agent_service.loop import Agent
from agent_service.results import MAX_CHARS, NOTE, compact
from agent_service.tests.fake_llm import replay_transport, text_reply
from agent_service.tests.test_loop import FakeTools, call_reply


@pytest.fixture
def anyio_backend():
    return "asyncio"


def overlap_rows(n):
    return [{"geoid": f"{i:05d}", "name": f"Area {i}", "population_share": 1 / (i + 3),
             "housing_share": None, "land_share": 0.123456789, "share_of_target_population": 0.5}
            for i in range(n)]


def overlaps(targets):
    return {"geo_type": "County", "geoid": "17031", "name": "Cook IL", "same_code_in": [],
            "targets": [{"geo_type": t, "count": n + more, "rows": overlap_rows(n), "more": more, "error": None}
                        for t, n, more in targets]}


def run(tool, result):
    return json.loads(compact(tool, json.dumps(result)))


def test_overlaps_keep_top_rows_and_exact_counts():
    out = run("get_overlaps", overlaps([("CensusTract", 10, 1322)]))
    [target] = out["targets"]
    assert target["count"] == 1332 and len(target["rows"]) == 5 and target["more"] == 1327
    row = target["rows"][0]
    assert row["land_share"] == 0.1235 and "housing_share" not in row   # rounded; nulls dropped
    assert out["note"] == NOTE


def test_overlaps_name_the_map_step():
    out = run("get_overlaps", overlaps([("UnifiedSchoolDistrict", 1, 0), ("ElementarySchoolDistrict", 0, 0),
                                        ("CD120", 1, 0)]))
    assert out["map"] == ("Show them: call show_overlaps with target UnifiedSchoolDistrict "
                          "(select_area County 17031 first if it isn't selected).")


def test_no_map_step_when_nothing_overlaps():
    assert "map" not in run("get_overlaps", overlaps([("ElementarySchoolDistrict", 0, 0)]))


def test_overlaps_for_every_geography_keep_two_rows_each():
    out = run("get_overlaps", overlaps([(t, 10, 0) for t in ("ZCTA", "CensusTract", "Place", "PUMA")]))
    assert all(len(t["rows"]) == 2 and t["more"] == 8 and t["count"] == 10 for t in out["targets"])


def test_small_overlaps_are_not_cut():
    out = run("get_overlaps", overlaps([("County", 1, 0)]))
    assert len(out["targets"][0]["rows"]) == 1 and out["targets"][0]["more"] == 0 and "note" not in out


def test_unassigned_remainder_row_keeps_its_null_geoid():
    result = overlaps([("Place", 1, 0)])
    result["targets"][0]["rows"][0]["geoid"] = None
    assert run("get_overlaps", result)["targets"][0]["rows"][0]["geoid"] is None


def test_crosswalk_keeps_the_largest_shares_and_the_true_total():
    rows = [{"source_geoid": "17031", "target_geoid": f"{i:011d}", "target_name": f"Tract {i}",
             "weight_value": 100.0, "afact": i / 1000} for i in range(200)]
    out = run("crosswalk", {"source": "County", "target": "CensusTract", "weight": "Population",
                            "rows": rows, "more": 1132, "not_found": [f"{i:05d}" for i in range(30)]})
    assert out["total_rows"] == 1332 and out["more"] == 1322 and len(out["rows"]) == 10
    assert out["rows"][0]["afact"] == 0.199                       # largest share first
    assert out["not_found"]["count"] == 30 and len(out["not_found"]["first"]) == 20
    assert out["note"] == NOTE and "call show_result with kind crosswalk" in out["map"]


def test_apportion_keeps_totals_and_caveats():
    results = [{"target_geoid": f"{i:05d}", "target_name": None, "value": float(i), "source_count": 1}
               for i in range(40)]
    out = run("apportion", {"source": "ZCTA", "target": "County", "weight": "Population", "method": "sum",
                            "results": results, "more": 0, "total_in": 1500.0, "total_out": 780.0,
                            "unassigned_value": 720.0, "not_found": [], "zero_weight": ["00001"] * 25})
    assert (out["total_in"], out["total_out"], out["unassigned_value"]) == (1500.0, 780.0, 720.0)
    assert out["total_results"] == 40 and out["more"] == 30 and out["results"][0]["value"] == 39.0
    assert out["zero_weight"]["count"] == 25
    assert "call show_result with kind apportion" in out["map"]


def test_small_results_pass_through():
    result = {"source": "ZCTA", "target": "County", "weight": "Population", "method": "sum",
              "results": [{"target_geoid": "01001", "target_name": "Autauga AL", "value": 990.0, "source_count": 2}],
              "more": 0, "total_in": 1500.0, "total_out": 1500.0, "unassigned_value": 0.0,
              "not_found": [], "zero_weight": []}
    out = run("apportion", result)
    assert out["results"] == result["results"] and "note" not in out


def test_other_tools_get_long_lists_trimmed():
    out = run("list_geographies", {"loaded_pairs": [f"p{i}" for i in range(50)], "weights": ["a"]})
    assert len(out["loaded_pairs"]) == 21 and out["loaded_pairs"][-1] == "... 30 more" and out["note"] == NOTE


def test_text_results_are_capped_not_parsed():
    assert compact("find_geography", "plain text") == "plain text"
    assert len(compact("x", "y" * (MAX_CHARS + 500))) < MAX_CHARS + 100


def test_large_unknown_result_stays_valid_json():
    big = {"items": [{"k": "v" * 300} for _ in range(40)]}
    out = json.loads(compact("x", json.dumps(big)))
    assert len(out["items"]) == 21 and out["note"] == NOTE


@pytest.mark.anyio
async def test_loop_sends_compact_results_and_errors_unchanged():
    rows = [{"source_geoid": "17031", "target_geoid": f"{i:011d}", "target_name": None,
             "weight_value": 1.0, "afact": 0.001} for i in range(200)]
    big = json.dumps({"source": "County", "target": "CensusTract", "weight": "Population",
                      "rows": rows, "more": 1132, "not_found": []})
    seen = []
    tools = FakeTools((True, big), (False, "PAIR_NOT_AVAILABLE: no such pair."))
    llm = LLMClient("http://fake", transport=replay_transport(
        call_reply("crosswalk", source="County", target="CensusTract", ids='["17031"]'),
        call_reply("crosswalk", source="County", target="CD120", ids='["17031"]'),
        text_reply("1,332 tracts."), requests=seen))
    async for _ in Agent(llm, tools).run_turn([], "Tracts in Cook?"):
        pass
    await llm.aclose()
    first, second = seen[1]["messages"][-1]["content"], seen[2]["messages"][-1]["content"]
    assert json.loads(first)["total_rows"] == 1332 and len(first) < 3000
    assert second == "PAIR_NOT_AVAILABLE: no such pair."
