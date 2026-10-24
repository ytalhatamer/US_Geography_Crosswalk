"""search_docs: passages with headings to the model, citation events to the UI, a relevance floor."""
import json

import pytest

from agent_service.docs_tool import FLOOR, NOTHING, DocsTool
from agent_service.llm import LLMClient
from agent_service.loop import Agent
from agent_service.tests.fake_llm import replay_transport, text_reply
from agent_service.tests.test_loop import FakeTools, call_reply
from rag.search import Hit

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class FakeSearch:
    def __init__(self, *scores):
        self.scores, self.queries = scores, []

    def search(self, query, k=3):
        self.queries.append((query, k))
        return [Hit("API guide", f"API guide > Key fields > {i}", f"API guide > Key fields > {i}\n\nafact is the share.", s)
                for i, s in enumerate(self.scores)]


async def run(docs, *replies, requests=None):
    llm = LLMClient("http://fake", transport=replay_transport(*replies, requests=requests))
    events = [(e.type, e.data) async for e in Agent(llm, FakeTools(), docs=docs).run_turn([], "What does afact mean?")
              if not (e.type == "tool" and e.data.get("status") == "preparing")]
    await llm.aclose()
    return events


async def test_passages_reach_the_model_and_citations_reach_the_ui():
    seen, search = [], FakeSearch(0.8, 0.7, 0.4)
    events = await run(DocsTool(search), call_reply("search_docs", query="afact meaning"),
                       text_reply("afact is the share of the source in the target."), requests=seen)
    assert search.queries == [("afact meaning", 3)]
    assert [t for t, _ in events] == ["tool", "tool", "citation", "citation", "text", "done"]
    assert [d["source"] for t, d in events if t == "citation"] == ["API guide > Key fields > 0", "API guide > Key fields > 1"]
    sent = json.loads(seen[1]["messages"][-1]["content"])
    assert [p["source"] for p in sent["passages"]] == ["API guide > Key fields > 0", "API guide > Key fields > 1"]
    assert sent["passages"][0]["text"] == "afact is the share."                 # heading not repeated in text


async def test_below_the_floor_the_model_hears_nothing_relevant():
    seen = []
    events = await run(DocsTool(FakeSearch(FLOOR - 0.01)), call_reply("search_docs", query="weather"),
                       text_reply("<function=out_of_scope></function>"), requests=seen)
    assert seen[1]["messages"][-1]["content"] == NOTHING
    assert not any(t == "citation" for t, _ in events) and events[-1][1]["out_of_scope"] is True


async def test_search_failure_is_reported_not_raised():
    class Broken:
        def search(self, query, k=3):
            raise RuntimeError("index gone")
    seen = []
    events = await run(DocsTool(Broken()), call_reply("search_docs", query="afact"), text_reply("Sorry."), requests=seen)
    assert seen[1]["messages"][-1]["content"].startswith("DOCS_UNAVAILABLE")
    assert ("tool", events[1][1]) == events[1] and events[1][1]["status"] == "error"


async def test_without_an_index_search_docs_is_not_offered():
    seen = []
    await run(None, text_reply("Hi."), requests=seen)
    assert "search_docs" not in [t["function"]["name"] for t in seen[0]["tools"]]
    seen = []
    await run(DocsTool(FakeSearch(0.9)), text_reply("Hi."), requests=seen)
    names = [t["function"]["name"] for t in seen[0]["tools"]]
    assert names.index("search_docs") == 5 and names[6] == "out_of_scope"     # fixed order, after the data tools
