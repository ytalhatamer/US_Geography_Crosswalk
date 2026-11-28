"""Map tools: sent to the browser as `action` events, never run on the server, at most 5 a turn."""
import pytest

from agent_service.llm import LLMClient
from agent_service.loop import Agent
from agent_service.tests.fake_llm import replay_transport, text_reply
from agent_service.tests.test_loop import FakeTools, call_reply
from agent_service.ui_tools import GEOID_LENGTHS, MAX_ACTIONS, SENT, UI_TOOL_NAMES, UI_TOOLS, check_action

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def run(*replies, tools=None, requests=None):
    tools = tools or FakeTools()
    llm = LLMClient("http://fake", transport=replay_transport(*replies, requests=requests))
    events = [(e.type, e.data) async for e in Agent(llm, tools).run_turn([], "q") if not (e.type == "tool" and e.data.get("status") == "preparing")]
    await llm.aclose()
    return events, tools


def test_tokens_and_geoid_lengths_match_the_registry():
    from pipeline.registry import GEOGRAPHIES
    assert GEOID_LENGTHS == {g.token: g.geoid_length for g in GEOGRAPHIES}
    from agent_service.ui_tools import LETTER_CODES
    assert LETTER_CODES == {g.token: g.geoid_pattern for g in GEOGRAPHIES if not g.numeric}


def test_the_tools_of_the_design():
    assert [t["function"]["name"] for t in UI_TOOLS] == [
        "select_area", "set_layer", "show_overlaps", "focus_list", "set_view", "highlight", "fit_map",
        "clear_selection", "show_result"]
    assert all(t["function"]["description"].startswith("Map:") for t in UI_TOOLS)


async def test_show_overlaps_becomes_an_action_and_the_model_gets_sent():
    seen = []
    events, tools = await run(call_reply("show_overlaps", target="UnifiedSchoolDistrict"),
                              text_reply("Shown on the map."), requests=seen)
    assert events[0] == ("action", {"tool": "show_overlaps", "args": {"target": "UnifiedSchoolDistrict"}, "step": 1})
    assert [t for t, _ in events] == ["action", "text", "done"]
    assert tools.calls == []                                    # never reaches the MCP server
    assert seen[1]["messages"][-1]["content"] == SENT


async def test_arguments_are_typed_from_the_schema():
    events, _ = await run(text_reply('<function=focus_list><parameter=target>County</parameter>'
                                     '<parameter=expand>true</parameter></function>'
                                     '<function=fit_map><parameter=geo_type>County</parameter>'
                                     '<parameter=geoids>["01001", "01003"]</parameter></function>'),
                          text_reply("Done."))
    actions = [d for t, d in events if t == "action"]
    assert actions[0]["args"] == {"target": "County", "expand": True}
    assert actions[1]["args"] == {"geo_type": "County", "geoids": ["01001", "01003"]}


async def test_a_sixth_action_is_dropped_and_reported():
    many = "".join(f"<function=highlight><parameter=geo_type>County</parameter>"
                   f"<parameter=geoids>[\"0100{i}\"]</parameter></function>" for i in range(6))
    seen = []
    events, _ = await run(text_reply(many), text_reply("Done."), requests=seen)
    assert sum(t == "action" for t, _ in events) == MAX_ACTIONS
    refused = [m["content"] for m in seen[1]["messages"] if m["role"] == "tool" and m["content"] != SENT]
    assert len(refused) == 1 and refused[0].startswith("TOO_MANY_ACTIONS")


async def test_the_cap_counts_across_steps():
    replies = [call_reply("set_layer", geo_type="County") for _ in range(MAX_ACTIONS + 1)] + [text_reply("ok")]
    events, _ = await run(*replies)
    assert sum(t == "action" for t, _ in events) == MAX_ACTIONS


async def test_data_and_map_tools_in_one_step():
    events, tools = await run(text_reply('<function=get_overlaps><parameter=geo_type>ZCTA</parameter>'
                                         '<parameter=geoid>36067</parameter></function>'
                                         '<function=select_area><parameter=geo_type>ZCTA</parameter>'
                                         '<parameter=geoid>36067</parameter></function>'),
                              text_reply("Done."))
    assert tools.calls == [("get_overlaps", {"geo_type": "ZCTA", "geoid": "36067"})]
    assert [t for t, _ in events] == ["tool", "tool", "action", "text", "done"]


async def test_map_tools_follow_the_data_tools_in_every_request():
    seen = []
    await run(text_reply("Hi."), requests=seen)
    names = [t["function"]["name"] for t in seen[0]["tools"]]
    assert set(names[-len(UI_TOOLS):]) == UI_TOOL_NAMES and len(names) == 5 + 1 + len(UI_TOOLS)   # + out_of_scope


@pytest.mark.parametrize(("name", "args", "problem"), [
    ("select_area", {"geo_type": "ZCTA", "geoid": "02139"}, None),
    ("focus_list", {"target": "CD120", "expand": True}, None),
    ("set_view", {"mode": "reverse"}, None),
    ("clear_selection", {}, None),
    ("show_overlaps", {"target": "CD120"}, None),
    ("highlight", {"geo_type": "CD120", "geoids": ["0106"]}, None),
    ("focus_list", {"target": "SLDL", "expand": True}, None),
    ("highlight", {"geo_type": "SLDU", "geoids": ["50ADD"]}, None),
    ("show_result", {"kind": "crosswalk", "source": "SLDL", "target": "County", "ids": ["50A-1"]}, None),
    ("show_result", {"kind": "crosswalk", "source": "SLDL", "target": "County", "ids": ["50A_1"]},
     "5-character SLDL GEOID"),
    ("set_layer", {"geo_type": "Zip"}, "unknown geography"),
    ("select_area", {"geo_type": "ZCTA", "geoid": "2139"}, "5-digit"),
    ("fit_map", {"geo_type": "County", "geoids": []}, "1 to 500"),
    ("highlight", {"geo_type": "County", "geoids": ["01001", "1003"]}, "5-digit"),
    ("show_overlaps", {"target": "County", "weight": "Jobs"}, "unknown weight"),
    ("set_view", {}, "needs a weight or a mode"),
])
def test_check_action_matches_the_browser_rules(name, args, problem):
    result = check_action(name, args)
    assert (result is None) if problem is None else (problem in result)


def test_layers_without_boundaries_can_be_listed_but_not_drawn(monkeypatch):
    monkeypatch.setattr("agent_service.ui_tools.NO_BOUNDARIES", {"CD120"})
    assert "no map boundaries" in check_action("show_overlaps", {"target": "CD120"})
    assert check_action("focus_list", {"target": "CD120"}) is None


async def test_an_impossible_action_is_not_sent_and_the_model_is_told(monkeypatch):
    monkeypatch.setattr("agent_service.ui_tools.NO_BOUNDARIES", {"CD120"})
    seen = []
    events, _ = await run(call_reply("show_overlaps", target="CD120"), text_reply("It can't be drawn yet."),
                          requests=seen)
    assert [t for t, _ in events] == ["text", "done"]
    reply = seen[1]["messages"][-1]["content"]
    assert reply.startswith("INVALID_ACTION:") and "no map boundaries" in reply


async def test_with_map_control_off_the_model_hears_suggested():
    seen = []
    tools = FakeTools()
    llm = LLMClient("http://fake", transport=replay_transport(call_reply("show_overlaps", target="County"),
                                                              text_reply("Click to show it."), requests=seen))
    events = [(e.type, e.data) async for e in Agent(llm, tools).run_turn([], "q", map_control=False)]
    await llm.aclose()
    assert events[0][0] == "action"                       # still sent, as a suggestion button
    assert '"status":"suggested"' in seen[1]["messages"][-1]["content"]


APPORTION = {"kind": "apportion", "source": "ZCTA", "target": "County", "values": {"36003": 1000, "36067": 500},
             "method": "sum"}


@pytest.mark.parametrize(("args", "problem"), [
    (APPORTION, None),
    ({"kind": "crosswalk", "source": "ZCTA", "target": "County", "ids": ["36003", "36067"]}, None),
    ({**APPORTION, "kind": "table"}, "kind must be"),
    ({**APPORTION, "target": "ZCTA"}, "must differ"),
    ({**APPORTION, "target": "Zip"}, "unknown geography"),
    ({"kind": "crosswalk", "source": "ZCTA", "target": "County"}, "needs ids"),
    ({**APPORTION, "values": {}}, "needs values"),
    ({**APPORTION, "values": {"36003": "lots"}}, "must be a number"),
    ({**APPORTION, "values": {"3603": 5}}, "5-digit"),
    ({**APPORTION, "method": "median"}, "sum or mean"),
    ({"kind": "crosswalk", "source": "ZCTA", "target": "County", "ids": ["36003"] * 501}, "1 to 500"),
])
def test_show_result_rules(args, problem):
    result = check_action("show_result", args)
    assert (result is None) if problem is None else (problem in result)


async def test_show_result_carries_the_query_typed():
    events, tools = await run(text_reply(
        '<function=show_result><parameter=kind>apportion</parameter><parameter=source>ZCTA</parameter>'
        '<parameter=target>County</parameter><parameter=values>{"36003": 1000, "36067": 500}</parameter>'
        '<parameter=method>sum</parameter></function>'), text_reply("Done."))
    assert events[0] == ("action", {"tool": "show_result", "args": APPORTION, "step": 1})
    assert tools.calls == []



async def collect(*replies, map_control=True, requests=None):
    llm = LLMClient("http://fake", transport=replay_transport(*replies, requests=requests))
    events = [(e.type, e.data) async for e in Agent(llm, FakeTools()).run_turn([], "q", map_control=map_control)]
    await llm.aclose()
    return events


async def test_crosswalk_and_apportion_results_are_shown_automatically():
    seen = []
    events = await collect(call_reply("apportion", source="ZCTA", target="County", values='{"36003": 1000}', method="sum"),
                           text_reply("1,000 in Autauga."), requests=seen)
    actions = [d for t, d in events if t == "action"]
    assert actions == [{"tool": "show_result", "step": 1, "args": {"kind": "apportion", "source": "ZCTA", "target": "County",
                                                                  "values": {"36003": 1000}, "method": "sum"}}]
    assert "already shown to the user" in seen[1]["messages"][-1]["content"]


async def test_a_second_show_result_from_the_model_is_not_duplicated():
    events = await collect(call_reply("crosswalk", source="ZCTA", target="County", ids='["36003"]'),
                           text_reply('<function=show_result><parameter=kind>crosswalk</parameter><parameter=source>ZCTA'
                                      '</parameter><parameter=target>County</parameter><parameter=ids>["36003"]</parameter></function>'),
                           text_reply("Done."))
    assert sum(t == "action" for t, _ in events) == 1


async def test_with_map_control_off_the_auto_result_is_a_suggestion():
    seen = []
    await collect(call_reply("crosswalk", source="ZCTA", target="County", ids='["36003"]'), text_reply("Done."),
                  map_control=False, requests=seen)
    assert "button" in seen[1]["messages"][-1]["content"]


async def test_preparing_step_comes_first_for_data_tools_only():
    events = await collect(call_reply("find_geography", query="60614"), text_reply("ok"))
    assert events[0] == ("tool", {"name": "find_geography", "args": {}, "status": "preparing", "step": 1})
    events = await collect(call_reply("set_layer", geo_type="County"), text_reply("ok"))
    assert not any(d.get("status") == "preparing" for t, d in events if t == "tool")



async def test_a_later_result_is_shown_too():
    events = await collect(call_reply("crosswalk", source="ZCTA", target="County", ids='["36003"]'),
                           call_reply("apportion", source="ZCTA", target="County", values='{"36003": 5}', method="mean"),
                           text_reply("Done."))
    kinds = [d["args"]["kind"] for t, d in events if t == "action"]
    assert kinds == ["crosswalk", "apportion"]                 # the browser keeps the last one
