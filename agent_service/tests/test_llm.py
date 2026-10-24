"""Streaming client: live text, no leaked tool markup, complete tool calls, clear errors."""
import json

import httpx
import pytest

from agent_service.llm import LLMClient, LLMUnavailable, MarkupGuard, TextDelta, Done
from agent_service.tests.fake_llm import STREAMS, delta_chunk, replay_transport, text_reply
from agent_service.tests.test_toolcalls import SCHEMAS
from agent_service.toolcalls import extract_tool_calls

pytestmark = pytest.mark.anyio
MARKUP = ("<function", "<parameter", "</parameter", "</function", "<tool_call>", "</tool_call>")


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def run(chunks, messages=None):
    client = LLMClient("http://fake", transport=replay_transport(chunks))
    texts, done = [], None
    async for event in client.stream(messages or [{"role": "user", "content": "q"}], tools=[]):
        if isinstance(event, TextDelta):
            texts.append(event.text)
        elif isinstance(event, Done):
            done = event
    await client.aclose()
    return "".join(texts), done


# ---- the 10 real recordings -------------------------------------------------------------------

@pytest.mark.parametrize("rec", STREAMS, ids=[s["question"][:30] for s in STREAMS])
async def test_real_streams_never_leak_markup(rec):
    shown, done = await run(rec["chunks"])
    assert not any(m in shown for m in MARKUP), shown
    calls, errors = extract_tool_calls(done.message, SCHEMAS)
    assert errors == []
    if rec["kind"] == "tool":
        assert calls and all(c.name in SCHEMAS for c in calls)
    else:
        assert calls == [] and shown.strip() and shown == done.message["content"]


async def test_text_format_call_shows_nothing_and_extracts():
    rec = next(s for s in STREAMS if s["question"].startswith("Which counties"))
    shown, done = await run(rec["chunks"])
    assert shown == ""
    [call] = extract_tool_calls(done.message, SCHEMAS)[0]
    assert call.arguments == {"query": "60614", "geo_type": "ZCTA"}


async def test_prose_then_structured_calls_keeps_both():
    rec = next(s for s in STREAMS if "jobs" in s["question"])
    shown, done = await run(rec["chunks"])
    assert shown.startswith("To answer this")
    names = [c.name for c in extract_tool_calls(done.message, SCHEMAS)[0]]
    assert names == ["find_geography", "find_geography"] and done.finish_reason == "tool_calls"


# ---- the guard, at every split point ----------------------------------------------------------

@pytest.mark.parametrize("marker", ["<function=find_geography>", "<tool_call>\n<function=x>"])
@pytest.mark.parametrize("prefix", ["", "Let me check.\n"])
def test_guard_holds_markup_split_anywhere(marker, prefix):
    text = prefix + marker + "<parameter=q>1</parameter></function></tool_call>"
    for cut in range(1, len(text)):
        guard = MarkupGuard()
        shown = guard.feed(text[:cut]) + guard.feed(text[cut:]) + guard.finish()
        assert shown == prefix, (cut, shown)
        assert guard.captured


def test_guard_one_character_at_a_time():
    guard = MarkupGuard()
    text = "Hi <0.1% here.<function=a></function>"
    shown = "".join(guard.feed(ch) for ch in text) + guard.finish()
    assert shown == "Hi <0.1% here."


@pytest.mark.parametrize("text", ["share <0.1%", "a < b", "<b>bold</b>", "ends with <", "<funct"])
def test_guard_releases_lookalikes(text):
    guard = MarkupGuard()
    assert guard.feed(text) + guard.finish() == text and not guard.captured


# ---- structured calls streamed in pieces (OpenAI style) ---------------------------------------

async def test_fragmented_structured_call_is_reassembled():
    pieces = [
        delta_chunk(tool_calls=[{"index": 0, "id": "c1", "type": "function",
                                 "function": {"name": "find_geography", "arguments": ""}}]),
        delta_chunk(tool_calls=[{"index": 0, "function": {"arguments": "{\"query\": "}}]),
        delta_chunk(tool_calls=[{"index": 0, "function": {"arguments": "\"02139\"}"}}]),
        delta_chunk(finish="tool_calls"), "[DONE]"]
    shown, done = await run(pieces)
    [call] = extract_tool_calls(done.message, SCHEMAS)[0]
    assert shown == "" and (call.id, call.arguments) == ("c1", {"query": "02139"})


# ---- request, usage and errors ----------------------------------------------------------------

async def test_request_body_and_usage():
    seen = []
    usage_chunk = json.dumps({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 2,
                                                        "prompt_tokens_details": {"cached_tokens": 8}}})
    client = LLMClient("http://fake", model="m", transport=replay_transport(
        [delta_chunk("OK"), delta_chunk(finish="stop"), usage_chunk, "[DONE]"], requests=seen))
    events = [e async for e in client.stream([{"role": "user", "content": "q"}], tools=[{"x": 1}], max_tokens=50)]
    await client.aclose()
    body = seen[0]
    assert body["stream"] is True and body["model"] == "m" and body["tools"] == [{"x": 1}] and body["max_tokens"] == 50
    assert body["chat_template_kwargs"] == {"preserve_thinking": True}     # keeps turn 2 cacheable
    done = events[-1]
    assert done.usage["prompt_tokens_details"]["cached_tokens"] == 8 and done.message["content"] == "OK"


async def test_model_server_down_is_llm_unavailable():
    client = LLMClient("http://127.0.0.1:9")          # nothing listens on port 9
    with pytest.raises(LLMUnavailable) as exc:
        async for _ in client.stream([{"role": "user", "content": "q"}], tools=[]):
            pass
    await client.aclose()
    assert exc.value.code == "LLM_UNAVAILABLE"


async def test_server_error_is_llm_unavailable_with_detail():
    client = LLMClient("http://fake", transport=httpx.MockTransport(lambda r: httpx.Response(503, text="busy")))
    with pytest.raises(LLMUnavailable, match="503"):
        async for _ in client.stream([{"role": "user", "content": "q"}], tools=[]):
            pass
    await client.aclose()


async def test_plain_text_reply_builder():
    shown, done = await run(text_reply("Hello", " there"))
    assert shown == "Hello there" and done.finish_reason == "stop" and "tool_calls" not in done.message


def test_guard_holds_tool_code_markup():
    guard = MarkupGuard()
    text = "<tool_code>\nout_of_scope()\n</tool_code>"
    assert "".join(guard.feed(ch) for ch in text) + guard.finish() == "" and guard.captured
