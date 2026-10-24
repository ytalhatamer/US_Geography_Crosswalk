"""Out-of-scope guardrail: exactly the fixed message, nothing else runs, the UI can style it."""
import pytest

from agent_service.llm import LLMClient
from agent_service.loop import Agent
from agent_service.prompts import OUT_OF_SCOPE_MESSAGE
from agent_service.tests.fake_llm import replay_transport, text_reply
from agent_service.tests.test_loop import FakeTools, call_reply

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def run(*replies, history=None, requests=None):
    tools, history = FakeTools(), [] if history is None else history
    llm = LLMClient("http://fake", transport=replay_transport(*replies, requests=requests))
    events = [(e.type, e.data) async for e in Agent(llm, tools).run_turn(history, "What's the weather in Chicago?")
              if not (e.type == "tool" and e.data.get("status") == "preparing")]
    await llm.aclose()
    return events, tools, history


async def test_out_of_scope_call_gives_exactly_the_fixed_message():
    events, tools, history = await run(text_reply("<function=out_of_scope></function>"))
    assert events == [("text", {"delta": OUT_OF_SCOPE_MESSAGE, "step": 1}),
                      ("done", {"usage": events[-1][1]["usage"], "steps": 0, "out_of_scope": True})]
    assert tools.calls == []
    assert history[-1] == {"role": "assistant", "content": OUT_OF_SCOPE_MESSAGE}


async def test_other_calls_in_the_same_reply_are_dropped():
    reply = text_reply("<function=get_overlaps><parameter=geo_type>ZCTA</parameter><parameter=geoid>60614</parameter>"
                       "</function><function=select_area><parameter=geo_type>ZCTA</parameter>"
                       "<parameter=geoid>60614</parameter></function><function=out_of_scope></function>")
    events, tools, _ = await run(reply)
    assert tools.calls == [] and [t for t, _ in events] == ["text", "done"]          # no tool, no action


async def test_text_written_before_the_call_is_marked_as_planning():
    events, _, _ = await run(text_reply("I can't help with weather. ", "<function=out_of_scope></function>"))
    kinds = [t for t, _ in events]
    assert kinds.index("plan") < kinds.index("done") and events[-2] == ("text", {"delta": OUT_OF_SCOPE_MESSAGE, "step": 1})


async def test_a_refusal_written_as_text_is_still_marked():
    events, _, _ = await run(text_reply(OUT_OF_SCOPE_MESSAGE))
    assert events[-1][1]["out_of_scope"] is True


async def test_after_a_lookup_the_turn_can_still_end_out_of_scope():
    events, tools, _ = await run(call_reply("find_geography", query="Chicago"), text_reply("<function=out_of_scope></function>"))
    assert tools.calls == [("find_geography", {"query": "Chicago"})]
    assert events[-1][1] == {"usage": events[-1][1]["usage"], "steps": 1, "out_of_scope": True}


async def test_a_normal_answer_is_not_marked():
    events, _, _ = await run(text_reply("Hi! I can look up how areas overlap."))
    assert "out_of_scope" not in events[-1][1]
