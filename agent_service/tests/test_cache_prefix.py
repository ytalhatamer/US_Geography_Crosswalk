"""Turn 2 must start with exactly the tokens turn 1 left in mlx_lm.server's cache.

Qwen3.6's cache can't be trimmed (linear-attention layers), so the server only reuses a stored
prompt that is an exact prefix of the next one. This renders the agent's real requests with the
real Qwen tokenizer and chat template, prepared the way mlx_lm.server prepares them. Skipped when
the model files aren't downloaded.
"""
import copy
import glob
import os

import pytest

from agent_service.llm import TEMPLATE_ARGS, LLMClient
from agent_service.loop import Agent
from agent_service.tests.fake_llm import STREAMS, replay_transport, text_reply
from agent_service.tests.test_loop import FakeTools

SNAPSHOTS = glob.glob(os.path.expanduser(
    "~/.cache/huggingface/hub/models--mlx-community--Qwen3.6-27B-4bit/snapshots/*/"))
pytestmark = pytest.mark.skipif(not SNAPSHOTS, reason="Qwen3.6-27B-4bit not downloaded")
SERVER_TEMPLATE_ARGS = {"enable_thinking": False}          # mlx_lm.server --chat-template-args
ANSWER = "ZIP 60614 (Chicago, IL) overlaps entirely with **Cook County, IL**."


@pytest.fixture(scope="module")
def tokenizer():
    from transformers import AutoTokenizer
    return AutoTokenizer.from_pretrained(SNAPSHOTS[0])


@pytest.fixture(scope="module")
def requests():
    """The agent's three requests: turn 1 (tool call, then answer) and turn 2."""
    import asyncio
    seen = []
    tool_reply = next(s["chunks"] for s in STREAMS if s["question"].startswith("Which counties"))

    async def go():
        llm = LLMClient("http://fake", transport=replay_transport(tool_reply, text_reply(ANSWER),
                                                                  text_reply("Yes."), requests=seen))
        agent, history = Agent(llm, FakeTools()), []
        for question in ("Which counties does ZIP 60614 overlap?", "Is that all?"):
            async for _ in agent.run_turn(history, question, {"selected": {"geoid": "60614"}}):
                pass
        await llm.aclose()
    asyncio.run(go())
    return seen


def render(tokenizer, request, template_args):
    from mlx_lm.server import process_message_content
    messages = copy.deepcopy(request["messages"])
    process_message_content(messages)
    return tokenizer.apply_chat_template(messages, tools=request["tools"], add_generation_prompt=True,
                                         tokenize=True, return_dict=False,
                                         **SERVER_TEMPLATE_ARGS, **template_args)


def cached_after_turn_1(tokenizer, requests, template_args):
    """What the server stores after turn 1: its last prompt plus the generated answer."""
    return render(tokenizer, requests[1], template_args) + tokenizer.encode(ANSWER, add_special_tokens=False)


def test_requests_carry_the_template_args(requests):
    assert all(r["chat_template_kwargs"] == TEMPLATE_ARGS for r in requests)


def test_turn_2_starts_with_what_turn_1_cached(tokenizer, requests):
    stored = cached_after_turn_1(tokenizer, requests, TEMPLATE_ARGS)
    turn_2 = render(tokenizer, requests[2], TEMPLATE_ARGS)
    assert turn_2[:len(stored)] == stored


def test_without_preserve_thinking_turn_2_diverges(tokenizer, requests):
    """Guards the reason for TEMPLATE_ARGS: if a template update makes this pass, it may be removable."""
    stored = cached_after_turn_1(tokenizer, requests, {})
    turn_2 = render(tokenizer, requests[2], {})
    assert turn_2[:len(stored)] != stored
