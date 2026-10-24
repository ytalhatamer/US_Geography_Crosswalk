"""Agent loop: tool round trips, errors sent back, the step cap, and a cache-friendly prompt."""
import json

import pytest

from agent_service.llm import LLMClient
from agent_service.loop import Agent, MCPTools, ToolsUnavailable, trim_history
from agent_service.prompts import DATA_TOOLS, OUT_OF_SCOPE_MESSAGE, SYSTEM_PROMPT
from agent_service.tests.fake_llm import STREAMS, replay_transport, text_reply
from agent_service.tests.test_toolcalls import SCHEMAS
from agent_service.ui_tools import UI_TOOL_NAMES

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


def recorded(question_start):
    return next(s["chunks"] for s in STREAMS if s["question"].startswith(question_start))


def call_reply(name, **params):
    """A tool call in Qwen's text format, the way the first reply usually comes back."""
    body = "".join(f"<parameter={k}>{v}</parameter>" for k, v in params.items())
    return text_reply(f"<function={name}>{body}</function></tool_call>")


class FakeTools:
    def __init__(self, *results):
        self.tools = [{"type": "function", "function": {"name": n, "description": n, "parameters": SCHEMAS[n]}}
                      for n in DATA_TOOLS]
        self.results, self.calls = list(results), []

    async def call(self, name, args):
        self.calls.append((name, args))
        result = self.results.pop(0) if self.results else (True, '{"ok":true}')
        if isinstance(result, Exception):
            raise result
        return result


def make_agent(*replies, tools=None, requests=None):
    llm = LLMClient("http://fake", transport=replay_transport(*replies, requests=requests))
    return Agent(llm, tools or FakeTools()), llm


async def run(agent, history, question, map_context=None):
    return [(e.type, e.data) async for e in agent.run_turn(history, question, map_context) if not (e.type == "tool" and e.data.get("status") == "preparing")]


def kinds(events):
    return [t if t != "tool" else f"tool:{d['status']}" for t, d in events]


# ---- one tool round trip ----------------------------------------------------------------------

async def test_one_tool_call_then_answer():
    seen, history = [], []
    tools = FakeTools((True, '{"matches":[{"geo_type":"ZCTA","geoid":"60614","name":"Chicago, IL"}]}'))
    agent, llm = make_agent(recorded("Which counties"), text_reply("ZIP 60614 is in Cook County."),
                            tools=tools, requests=seen)
    events = await run(agent, history, "Which counties does ZIP 60614 overlap?")
    await llm.aclose()

    assert kinds(events) == ["tool:start", "tool:done", "text", "done"]
    assert tools.calls == [("find_geography", {"query": "60614", "geo_type": "ZCTA"})]
    assert events[2][1]["delta"] == "ZIP 60614 is in Cook County."
    assert events[-1][1]["steps"] == 1
    # the second request carries the call and its result, linked by id
    assistant, tool = seen[1]["messages"][-2:]
    assert assistant["tool_calls"][0]["function"]["name"] == "find_geography"
    assert tool["role"] == "tool" and tool["tool_call_id"] == assistant["tool_calls"][0]["id"]
    assert "Chicago" in tool["content"]
    assert [m["role"] for m in history] == ["user", "assistant", "tool", "assistant"]


async def test_prose_before_tool_calls_is_marked_as_plan():
    agent, llm = make_agent(recorded("If ZIP 36003"), text_reply("About 1,500 jobs in Autauga County."))
    events = await run(agent, [], "If ZIP 36003 has 1000 jobs and 36067 has 500, how many is that per county?")
    await llm.aclose()
    k = kinds(events)
    plan = k.index("plan")
    assert set(k[:plan]) == {"text"}          # streamed token by token
    assert "".join(d["delta"] for _, d in events[:plan]).startswith("To answer this")
    assert events[plan][1] == {"step": 1}
    assert k[plan + 1:] == ["tool:start", "tool:done", "tool:start", "tool:done", "text", "done"]


async def test_direct_answer_has_no_plan_and_no_tools():
    agent, llm = make_agent(text_reply("Hi! I can look up how areas overlap."))
    events = await run(agent, [], "Hello!")
    await llm.aclose()
    assert kinds(events) == ["text", "done"] and events[-1][1]["steps"] == 0


# ---- errors go back to the model ---------------------------------------------------------------

async def test_tool_error_is_sent_back_and_the_model_retries():
    seen = []
    tools = FakeTools((False, "INVALID_GEOID: 6061 is not a 5-digit ZCTA."), (True, '{"targets":[]}'))
    agent, llm = make_agent(call_reply("get_overlaps", geo_type="ZCTA", geoid="6061"),
                            call_reply("get_overlaps", geo_type="ZCTA", geoid="60614"),
                            text_reply("Cook County."), tools=tools, requests=seen)
    events = await run(agent, [], "Overlaps of 60614?")
    await llm.aclose()
    assert kinds(events) == ["tool:start", "tool:error", "tool:start", "tool:done", "text", "done"]
    assert seen[1]["messages"][-1]["content"].startswith("INVALID_GEOID")
    assert tools.calls[1] == ("get_overlaps", {"geo_type": "ZCTA", "geoid": "60614"})


async def test_unknown_tool_is_reported_to_the_model_not_run():
    seen, tools = [], FakeTools()
    agent, llm = make_agent(call_reply("delete_everything", x="1"), text_reply("Sorry."),
                            tools=tools, requests=seen)
    events = await run(agent, [], "q")
    await llm.aclose()
    assert tools.calls == [] and kinds(events) == ["text", "done"]
    assert seen[1]["messages"][-1]["content"].startswith("UNKNOWN_TOOL")


async def test_extra_calls_in_one_step_are_refused():
    many = "".join(f"<function=find_geography><parameter=query>{i}</parameter></function>" for i in range(8))
    seen, tools = [], FakeTools()
    agent, llm = make_agent(text_reply(many), text_reply("Done."), tools=tools, requests=seen)
    await run(agent, [], "q")
    await llm.aclose()
    assert len(tools.calls) == 6
    refused = [m for m in seen[1]["messages"] if (m.get("content") or "").startswith("TOO_MANY_CALLS")]
    assert len(refused) == 2


# ---- caps and failures leave the history alone ------------------------------------------------

async def test_runaway_loop_stops_at_six_tool_steps():
    tools, history = FakeTools(), [{"role": "user", "content": "old"}, {"role": "assistant", "content": "ok"}]
    replies = [call_reply("find_geography", query=str(i)) for i in range(7)]
    agent, llm = make_agent(*replies, tools=tools)
    events = await run(agent, history, "loop forever")
    await llm.aclose()
    assert len(tools.calls) == 6
    assert events[-1] == ("error", {"code": "STEP_LIMIT", "detail": "Stopped after 6 tool steps without an answer."})
    assert len(history) == 2


async def test_model_server_down_is_an_error_event():
    agent = Agent(LLMClient("http://127.0.0.1:9"), FakeTools())       # nothing listens on port 9
    history = []
    events = await run(agent, history, "q")
    await agent.llm.aclose()
    assert [t for t, _ in events] == ["error"] and events[0][1]["code"] == "LLM_UNAVAILABLE"
    assert history == []


async def test_tools_down_is_an_error_event():
    tools = FakeTools(ToolsUnavailable("The crosswalk tools stopped responding (BrokenPipeError)."))
    agent, llm = make_agent(call_reply("find_geography", query="60614"), tools=tools)
    events = await run(agent, [], "q")
    await llm.aclose()
    assert events[-1][0] == "error" and events[-1][1]["code"] == "TOOLS_UNAVAILABLE"


# ---- prompt layout (cache) --------------------------------------------------------------------

async def test_opening_is_byte_identical_and_history_is_a_prefix():
    seen, history = [], []
    agent, llm = make_agent(recorded("Which counties"), text_reply("Cook County."), text_reply("Yes."),
                            requests=seen)
    await run(agent, history, "Which counties does ZIP 60614 overlap?", {"selected": {"geoid": "60614"}})
    await run(agent, history, "Is that all?", {"selected": {"geoid": "60614"}, "layer": "County"})
    await llm.aclose()

    openings = {json.dumps([r["messages"][0], r["tools"]]) for r in seen}
    assert len(openings) == 1 and seen[0]["messages"][0] == {"role": "system", "content": SYSTEM_PROMPT}
    # turn 2 starts with everything turn 1's last request sent, plus the answer: a cached prefix
    sent = seen[1]["messages"]
    assert seen[2]["messages"][:len(sent)] == sent
    assert seen[2]["messages"][len(sent)] == {"role": "assistant", "content": "Cook County."}


async def test_map_context_leads_the_new_question_in_stable_order():
    seen = []
    agent, llm = make_agent(text_reply("It is ZCTA 60614."), requests=seen)
    await run(agent, [], "What is this area?", {"zoom": 9, "selected": {"geoid": "60614", "geo_type": "ZCTA"}})
    await llm.aclose()
    assert seen[0]["messages"][-1]["content"] == (
        'Map context: {"selected":{"geo_type":"ZCTA","geoid":"60614"},"zoom":9}\n\nWhat is this area?')


async def test_settings_sent_to_the_model():
    seen = []
    agent, llm = make_agent(text_reply("OK"), requests=seen)
    await run(agent, [], "Say OK.")
    await llm.aclose()
    assert seen[0]["temperature"] == 0.2 and seen[0]["max_tokens"] == 1024
    names = [t["function"]["name"] for t in seen[0]["tools"]]
    assert names[:len(DATA_TOOLS)] == list(DATA_TOOLS) and names[len(DATA_TOOLS)] == "out_of_scope"
    assert set(names[len(DATA_TOOLS) + 1:]) == UI_TOOL_NAMES                  # no index here: no search_docs


async def test_warm_up_sends_only_the_opening():
    seen = []
    agent, llm = make_agent(text_reply("H"), requests=seen)
    await agent.warm_up()
    await llm.aclose()
    assert seen[0]["max_tokens"] == 1 and seen[0]["messages"][0]["content"] == SYSTEM_PROMPT
    assert len(seen[0]["messages"]) == 2


def test_trim_history_drops_whole_old_turns():
    def turn(i):
        return [{"role": "user", "content": f"q{i}" + "x" * 400},
                {"role": "assistant", "content": "", "tool_calls": []},
                {"role": "tool", "tool_call_id": "t", "content": "r"},
                {"role": "assistant", "content": f"a{i}"}]
    history = turn(1) + turn(2) + turn(3)
    trim_history(history, budget=1200)
    assert history[0]["content"].startswith("q2") and len(history) == 8


def test_prompt_states_scope_and_the_numbers_rule():
    assert "call the out_of_scope tool and nothing else" in SYSTEM_PROMPT
    assert OUT_OF_SCOPE_MESSAGE not in SYSTEM_PROMPT          # the model never writes the refusal itself
    assert "Every number you state comes from a tool result" in SYSTEM_PROMPT


# ---- the real MCP server (in-process; listing needs no API) -----------------------------------

async def test_mcp_tools_offers_only_the_data_tools():
    from mcp_server.server import build_server
    async with MCPTools(build_server()) as tools:
        names = [t["function"]["name"] for t in tools.tools]
        ok, text = await tools.call("inspect_csv", {"path": "x.csv"})
    assert names == list(DATA_TOOLS)          # inspect_csv / apportion_csv are never offered
    assert not ok and text.startswith("UNKNOWN_TOOL")
    assert tools.tools[1]["function"]["parameters"] == SCHEMAS["find_geography"]
