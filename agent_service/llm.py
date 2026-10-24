"""Streaming client for mlx_lm.server (OpenAI-compatible /v1/chat/completions).

Recorded replies (tests/fixtures/qwen_streams.jsonl) come in three shapes:
  A. a tool call streamed as text, split mid-word: '<function' | '=find' | '_ge' | ...
  B. a structured `tool_calls` delta, no text
  C. prose first ("To answer this, ..."), then structured `tool_calls`
Text is passed on as it arrives, except that anything which could still turn into tool-call
markup is held back by MarkupGuard, so no fragment of '<function=...' ever reaches the user.
The complete assistant message (all raw text + tool calls) comes at the end, for
toolcalls.extract_tool_calls.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx

DEFAULT_URL = os.environ.get("CHAT_LLM_URL", "http://127.0.0.1:8080")
DEFAULT_MODEL = os.environ.get("CHAT_LLM_MODEL", "mlx-community/Qwen3.6-27B-4bit")
MARKERS = ("<function=", "<tool_call>", "<tool_code>")
HINT = re.compile(r"<function=([\w.-]+)>|<tool_code>\s*([\w.-]+)\(")
# Qwen3.6 mixes linear-attention layers, so mlx_lm.server can't trim its cache: it only reuses a
# stored prompt that is an exact prefix of the next one. Each reply is generated after an empty
# "<think>\n\n</think>" (thinking is off), but by default the chat template drops that block from
# replies before the latest user message, so turn 2 stopped matching turn 1 after the system
# prompt. preserve_thinking keeps the block, and turn 2 starts with exactly what turn 1 cached
# (tests/test_cache_prefix.py).
TEMPLATE_ARGS = {"preserve_thinking": True}


class LLMUnavailable(Exception):
    code = "LLM_UNAVAILABLE"

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolHint:
    """The model has started a tool call and its name is known (before the call is complete)."""
    name: str


@dataclass(frozen=True)
class Done:
    message: dict                      # {"role": "assistant", "content": raw text, "tool_calls"?: [...]}
    finish_reason: str | None
    usage: dict = field(default_factory=dict)


class MarkupGuard:
    """Pass text through, but hold back anything that could still become a tool-call marker.

    Once a marker is seen, everything after it is captured (not shown): the rest of the reply is
    the call. Look-alikes such as "<0.1%" are released as soon as they can't be a marker.
    """

    def __init__(self):
        self.pending = ""
        self.captured = False

    def feed(self, text: str) -> str:
        if self.captured:
            return ""
        buf = self.pending + text
        hits = [buf.find(m) for m in MARKERS if m in buf]
        if hits:
            self.captured, self.pending = True, ""
            return buf[:min(hits)]
        hold = max((k for m in MARKERS for k in range(1, len(m)) if buf.endswith(m[:k])), default=0)
        self.pending = buf[len(buf) - hold:] if hold else ""
        return buf[:len(buf) - hold]

    def finish(self) -> str:
        out, self.pending = ("" if self.captured else self.pending), ""
        return out


def _merge_tool_calls(slots: list[dict], deltas: list[dict]) -> None:
    """Complete entries (what mlx_lm.server sends) are appended; OpenAI-style fragments that carry
    an `index` are merged into their slot, concatenating the argument text."""
    for d in deltas:
        if "index" not in d:
            slots.append({"id": d.get("id"), "type": d.get("type", "function"),
                          "function": {"name": d.get("function", {}).get("name"),
                                       "arguments": d.get("function", {}).get("arguments") or ""}})
            continue
        while len(slots) <= d["index"]:
            slots.append({"id": None, "type": "function", "function": {"name": None, "arguments": ""}})
        slot = slots[d["index"]]
        slot["id"] = d.get("id") or slot["id"]
        fn = d.get("function", {})
        slot["function"]["name"] = fn.get("name") or slot["function"]["name"]
        slot["function"]["arguments"] += fn.get("arguments") or ""


class LLMClient:
    def __init__(self, base_url: str = DEFAULT_URL, model: str = DEFAULT_MODEL, *, timeout: float = 600,
                 transport: httpx.AsyncBaseTransport | None = None, template_args: dict | None = None):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.template_args = TEMPLATE_ARGS if template_args is None else template_args
        self.http = httpx.AsyncClient(timeout=timeout, transport=transport)

    async def aclose(self) -> None:
        await self.http.aclose()

    async def ping(self) -> bool:
        """Is the model server answering? (for /health; doesn't touch the prompt cache)"""
        try:
            return (await self.http.get(f"{self.base_url}/v1/models", timeout=2)).is_success
        except httpx.HTTPError:
            return False

    async def stream(self, messages: list[dict], tools: list[dict], *, max_tokens: int = 1024,
                     temperature: float | None = None) -> AsyncIterator[TextDelta | Done]:
        body = {"model": self.model, "messages": messages, "stream": True, "max_tokens": max_tokens,
                "stream_options": {"include_usage": True}}
        if tools:
            body["tools"] = tools
        if self.template_args:
            body["chat_template_kwargs"] = self.template_args
        if temperature is not None:
            body["temperature"] = temperature
        guard, raw, slots = MarkupGuard(), [], []
        finish, usage, hinted = None, {}, False
        try:
            async with self.http.stream("POST", f"{self.base_url}/v1/chat/completions", json=body) as resp:
                if resp.status_code >= 400:
                    text = (await resp.aread()).decode(errors="replace")[:200]
                    raise LLMUnavailable(f"Model server returned {resp.status_code}: {text}")
                async for line in resp.aiter_lines():
                    if not line.startswith("data: ") or line == "data: [DONE]":
                        continue
                    chunk = json.loads(line[6:])
                    usage = chunk.get("usage") or usage
                    for choice in chunk.get("choices", []):
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            raw.append(delta["content"])
                            shown = guard.feed(delta["content"])
                            if shown:
                                yield TextDelta(shown)
                            if guard.captured and not hinted:
                                m = HINT.search("".join(raw))
                                if m:
                                    hinted = True
                                    yield ToolHint(m[1] or m[2])
                        if delta.get("tool_calls"):
                            _merge_tool_calls(slots, delta["tool_calls"])
                        finish = choice.get("finish_reason") or finish
        except httpx.TransportError as exc:
            raise LLMUnavailable(f"Cannot reach the model server at {self.base_url} ({exc.__class__.__name__}).") from exc
        tail = guard.finish()
        if tail:
            yield TextDelta(tail)
        message = {"role": "assistant", "content": "".join(raw)}
        if slots:
            message["tool_calls"] = slots
        yield Done(message, finish, usage)
