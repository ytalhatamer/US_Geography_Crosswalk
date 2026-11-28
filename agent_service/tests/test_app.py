"""Chat service: SSE stream, warm-up and /health, one turn at a time, history, errors, CORS.

The model is the scripted fake (fake_llm.py). The tools are the real MCP server, in-process,
talking to a stand-in for the REST API (.venv-llm has no pyarrow, so the backend can't run
here); one test launches the real stdio server from .venv, as production does.
"""
import json
import os
from contextlib import asynccontextmanager

import httpx
import pytest

from agent_service.app import create_app
from agent_service.events import sse, stream
from agent_service.llm import LLMClient
from agent_service.loop import MCP_PYTHON, Agent, Event, MCPTools, ToolsUnavailable
from agent_service.prompts import DATA_TOOLS
from agent_service.tests.fake_llm import STREAMS, replay_transport, text_reply

pytestmark = pytest.mark.anyio
GEOID_60614 = {"geoid": "60614", "matches": [{"geo_type": "ZCTA", "geoid": "60614", "name": "Chicago, IL",
                                              "state_fips": None}]}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def fake_api(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/v1/geoids/60614":
        return httpx.Response(200, json=GEOID_60614)
    return httpx.Response(404, json={"code": "NOT_FOUND", "detail": f"No endpoint at {request.url.path}."})


def agent_factory(*replies, requests=None):
    """Real MCP server (in-process) + fake model replaying `replies` (the first one is the warm-up)."""
    @asynccontextmanager
    async def factory():
        from mcp_server.server import build_server
        from mcp_server.toolkit import Toolkit
        kit = Toolkit(httpx.AsyncClient(transport=httpx.MockTransport(fake_api), base_url="http://api"))
        llm = LLMClient("http://fake", transport=replay_transport(*replies, requests=requests))
        try:
            async with MCPTools(build_server(kit)) as tools:
                yield Agent(llm, tools)
        finally:
            await llm.aclose()
            await kit.aclose()
    return factory


@asynccontextmanager
async def served(factory, *, warm_up=True):
    app = create_app(factory, warm_up=warm_up)
    async with app.router.lifespan_context(app):
        if app.state.chat.warm_task is not None:
            await app.state.chat.warm_task
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://chat") as client:
            yield app, client


def parse(body: str) -> list[tuple[str, dict]]:
    out = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


async def ask(client, message, map_context=None):
    resp = await client.post("/chat", json={"message": message, "map_context": map_context})
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
    return [(t, d) for t, d in parse(resp.text) if not (t == "tool" and d.get("status") == "preparing")]


WHICH_COUNTIES = next(s["chunks"] for s in STREAMS if s["question"].startswith("Which counties"))


# ---- the stream ---------------------------------------------------------------------------------

async def test_story_1_streams_tool_steps_text_and_done():
    seen = []
    factory = agent_factory(text_reply("H"), WHICH_COUNTIES, text_reply("ZIP 60614 is in Chicago, IL."),
                            requests=seen)
    async with served(factory) as (app, client):
        events = await ask(client, "Which counties does ZIP 60614 overlap?")
    assert [t for t, _ in events] == ["tool", "tool", "text", "done"]
    assert events[0][1] == {"name": "find_geography", "args": {"query": "60614", "geo_type": "ZCTA"},
                            "status": "start", "step": 1}
    assert events[1][1]["status"] == "done" and isinstance(events[1][1]["ms"], int)
    assert events[3][1]["steps"] == 1
    # the real MCP tool ran against the API and its result reached the model
    tool_result = seen[2]["messages"][-1]
    assert tool_result["role"] == "tool" and "Chicago, IL" in tool_result["content"]


async def test_history_is_kept_across_requests_and_reset_clears_it():
    seen = []
    factory = agent_factory(text_reply("H"), text_reply("Hello!"), text_reply("Sure."), text_reply("Hi again."),
                            requests=seen)
    async with served(factory) as (app, client):
        await ask(client, "Hello!")
        await ask(client, "Thanks")
        assert len(seen[2]["messages"]) == 4                  # system, user, assistant, user
        assert (await client.post("/chat/reset")).json() == {"status": "cleared"}
        await ask(client, "Hello again")
        assert len(seen[3]["messages"]) == 2


async def test_model_error_ends_with_done():
    async with served(agent_factory(text_reply("H"))) as (app, client):     # no reply left -> HTTP 500
        events = await ask(client, "Hello!")
    assert [t for t, _ in events] == ["error", "done"]
    assert events[0][1]["code"] == "LLM_UNAVAILABLE" and events[1][1] == {"error": "LLM_UNAVAILABLE"}


async def test_unexpected_failure_becomes_internal_error_then_done():
    async def broken():
        yield Event("text", {"delta": "Hi", "step": 1})
        raise RuntimeError("boom")
    body = "".join([chunk async for chunk in stream(broken())])
    assert [t for t, _ in parse(body)] == ["text", "error", "done"]
    assert parse(body)[-1][1] == {"error": "INTERNAL"}


def test_sse_format():
    assert sse("text", {"delta": "a\nb"}) == 'event: text\ndata: {"delta":"a\\nb"}\n\n'


# ---- one at a time ------------------------------------------------------------------------------

async def test_second_request_while_busy_gets_busy():
    async with served(agent_factory(text_reply("H"))) as (app, client):
        async with app.state.chat.lock:                       # a turn is running
            events = await ask(client, "Hello!")
            assert (await client.post("/chat/reset")).status_code == 409
    assert events == [("error", {"code": "BUSY", "detail": "Another question is still being answered."}),
                      ("done", {"error": "BUSY"})]


async def test_request_during_warm_up_gets_warming_up():
    async with served(agent_factory(), warm_up=False) as (app, client):
        state = app.state.chat
        async with state.lock:
            state.warm["running"] = True
            events = await ask(client, "Hello!")
    assert events[0][1]["code"] == "WARMING_UP"


# ---- health -------------------------------------------------------------------------------------

async def test_health_is_ready_after_warm_up():
    seen = []
    async with served(agent_factory(text_reply("H"), requests=seen)) as (app, client):
        health = (await client.get("/health")).json()
    assert health["status"] == "ready" and health["model"]["reachable"] is True
    assert health["tools"] == {"ok": True, "names": list(DATA_TOOLS), "error": None}
    assert health["warm_up"]["done"] is True and health["busy"] is False
    assert seen[0]["max_tokens"] == 1                         # the warm-up request


async def test_health_without_warm_up_is_degraded():
    async with served(agent_factory(), warm_up=False) as (app, client):
        assert (await client.get("/health")).json()["status"] == "degraded"


async def test_tools_failing_at_startup_is_reported():
    @asynccontextmanager
    async def no_tools():
        raise ToolsUnavailable("The MCP server has no get_overlaps tool.")
        yield
    async with served(no_tools) as (app, client):
        health = (await client.get("/health")).json()
        events = await ask(client, "Hello!")
    assert health["status"] == "degraded" and "get_overlaps" in health["tools"]["error"]
    assert [(t, d.get("code")) for t, d in events] == [("error", "TOOLS_UNAVAILABLE"), ("done", None)]


# ---- input and CORS -----------------------------------------------------------------------------

@pytest.mark.parametrize("body", [{"message": ""}, {"message": "   "}, {"message": "x" * 2001}, {},
                                  {"message": "hi", "map_context": {"pad": "x" * 2100}}])
async def test_invalid_requests_are_problem_json(body):
    async with served(agent_factory(), warm_up=False) as (app, client):
        resp = await client.post("/chat", json=body)
    assert resp.status_code == 422 and resp.headers["content-type"] == "application/problem+json"
    assert resp.json()["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize(("origin", "allowed"), [("http://127.0.0.1:8000", True), ("http://localhost:8000", True),
                                                 ("http://evil.example", False)])
async def test_cors_allows_only_the_map_app(origin, allowed):
    async with served(agent_factory(), warm_up=False) as (app, client):
        resp = await client.options("/chat", headers={"Origin": origin, "Access-Control-Request-Method": "POST"})
    assert (resp.headers.get("access-control-allow-origin") == origin) is allowed


# ---- the real stdio launch ----------------------------------------------------------------------

@pytest.mark.skipif(not os.path.exists(MCP_PYTHON), reason="main .venv not present")
async def test_mcp_server_launches_from_main_venv_over_stdio():
    async with MCPTools() as tools:                          # listing needs no API
        assert [t["function"]["name"] for t in tools.tools] == list(DATA_TOOLS)


async def test_map_control_flag_reaches_the_model():
    seen = []
    factory = agent_factory(text_reply("H"), text_reply('<function=set_layer><parameter=geo_type>County</parameter></function>'),
                            text_reply("You can click it."), requests=seen)
    async with served(factory) as (app, client):
        resp = await client.post("/chat", json={"message": "Switch to counties", "map_control": False})
    assert [t for t, _ in parse(resp.text)] == ["action", "text", "done"]
    assert '"status":"suggested"' in seen[2]["messages"][-1]["content"]


async def test_the_lock_is_released_as_soon_as_the_answer_ends():
    """A question asked right after an answer must not be told BUSY."""
    factory = agent_factory(text_reply("H"), text_reply("First."), text_reply("Second."))
    async with served(factory) as (app, client):
        await ask(client, "One")
        assert not app.state.chat.lock.locked()               # no waiting for garbage collection
        events = await ask(client, "Two")
    assert events[-1][0] == "done" and events[0] == ("text", {"delta": "Second.", "step": 1})
