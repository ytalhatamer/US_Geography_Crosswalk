"""One chat turn: model -> tools -> model, until the model answers (ARCHITECTURE.md section 9).

Prompt layout, fixed so mlx_lm.server can reuse its cache (section 9.5):
  1. the unchanging opening: SYSTEM_PROMPT + the tool definitions, byte-identical every request;
  2. the conversation so far, stored exactly as it was sent;
  3. the new user message: map context + question;
  4. this turn's tool calls and results.

The turn yields Events named as in section 9.4 (text, tool, action, error, done), plus `plan`: the text
streamed in that step came before tool calls, so it was the model narrating its plan ("To answer
this, I need to...") and the Ask tab shows it dimmed. A turn is added to the history only when it
ends with an answer; a failed turn leaves the history as it was.
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from mcp import Client, StdioServerParameters

from agent_service.llm import Done, LLMClient, LLMUnavailable, TextDelta
from agent_service.prompts import DATA_TOOLS, SYSTEM_PROMPT, map_context_block
from agent_service.results import compact
from agent_service.toolcalls import ToolCallError, extract_tool_calls, strip_tool_markup
from agent_service.ui_tools import MAX_ACTIONS, SENT, SUGGESTED, UI_TOOLS, check_action

REPO = Path(__file__).resolve().parent.parent
MCP_PYTHON = os.environ.get("CHAT_MCP_PYTHON", str(REPO / ".venv" / "bin" / "python"))
MAX_STEPS = 6                 # tool steps per turn; one more model call may then answer
MAX_CALLS_PER_STEP = 6
MAX_HISTORY_CHARS = 24_000    # older turns are dropped past this (costs one cache miss)


@dataclass(frozen=True)
class Event:
    type: str                 # text | plan | tool | action | error | done
    data: dict


class ToolsUnavailable(Exception):
    code = "TOOLS_UNAVAILABLE"

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class ToolBackend(Protocol):
    tools: list[dict]         # OpenAI function definitions, in a fixed order

    async def call(self, name: str, args: dict) -> tuple[bool, str]:
        """(ok, text for the model). Tool errors are returned, not raised."""


def mcp_stdio_server() -> StdioServerParameters:
    """The project's MCP server, run by the main .venv (which has DuckDB, the pipeline, etc.)."""
    return StdioServerParameters(command=MCP_PYTHON, args=["-m", "mcp_server.server"], cwd=str(REPO),
                                 env={**os.environ, "PYTHONPATH": str(REPO)})


class MCPTools:
    """The data tools of the MCP server, as an async context manager."""

    def __init__(self, server=None):
        self.server = server if server is not None else mcp_stdio_server()
        self.client: Client | None = None
        self.tools: list[dict] = []

    async def __aenter__(self) -> MCPTools:
        self.client = Client(self.server)
        await self.client.__aenter__()
        listed = {t.name: t for t in (await self.client.list_tools()).tools}
        missing = [n for n in DATA_TOOLS if n not in listed]
        if missing:
            await self.__aexit__(None, None, None)
            raise ToolsUnavailable(f"The MCP server has no {', '.join(missing)} tool.")
        self.tools = [{"type": "function", "function": {"name": n, "description": listed[n].description,
                                                       "parameters": listed[n].input_schema}}
                      for n in DATA_TOOLS]
        return self

    async def __aexit__(self, *exc) -> None:
        if self.client is not None:
            await self.client.__aexit__(*exc)
            self.client = None

    async def call(self, name: str, args: dict) -> tuple[bool, str]:
        if name not in DATA_TOOLS:      # never reached via the Agent, which only offers DATA_TOOLS
            return False, f"UNKNOWN_TOOL: {name} is not available in chat."
        try:
            result = await self.client.call_tool(name, args)
        except Exception as exc:        # the server process died or stopped answering
            raise ToolsUnavailable(f"The crosswalk tools stopped responding ({exc.__class__.__name__}).") from exc
        text = " ".join(c.text for c in result.content if getattr(c, "text", None))
        if result.is_error:
            return False, text
        if result.structured_content is not None:
            text = json.dumps(result.structured_content, separators=(",", ":"))
        return True, text


def trim_history(history: list[dict], budget: int = MAX_HISTORY_CHARS) -> None:
    """Drop the oldest whole turns (each starts with a user message) until the history fits."""
    while len(json.dumps(history)) > budget:
        nxt = next((i for i, m in enumerate(history) if i > 0 and m["role"] == "user"), None)
        if nxt is None:
            return                      # keep the latest turn even if it's large
        del history[:nxt]


class Agent:
    def __init__(self, llm: LLMClient, tools: ToolBackend, *, ui_tools: list[dict] = UI_TOOLS,
                 max_steps: int = MAX_STEPS, max_tokens: int = 1024, temperature: float = 0.2):
        self.llm, self.tools = llm, tools
        self.max_steps, self.max_tokens, self.temperature = max_steps, max_tokens, temperature
        # Data tools, then map tools: a fixed order, so the opening stays byte-identical.
        self.tool_defs = tools.tools + ui_tools
        self.ui_names = {t["function"]["name"] for t in ui_tools}
        self.schemas = {t["function"]["name"]: t["function"]["parameters"] for t in self.tool_defs}
        self.opening = [{"role": "system", "content": SYSTEM_PROMPT}]

    async def warm_up(self) -> dict:
        """Have the model server read (and cache) the unchanging opening, so no user waits for it."""
        usage = {}
        async for event in self.llm.stream(self.opening + [{"role": "user", "content": "Hi"}],
                                           self.tool_defs, max_tokens=1):
            if isinstance(event, Done):
                usage = event.usage
        return usage

    async def run_turn(self, history: list[dict], question: str, map_context: dict | None = None,
                       *, map_control: bool = True) -> AsyncIterator[Event]:
        turn = [{"role": "user", "content": map_context_block(map_context) + question}]
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "cached": 0}
        step = actions = 0
        while True:
            step += 1
            done, shown = None, False
            try:
                async for event in self.llm.stream(self.opening + history + turn, self.tool_defs,
                                                   max_tokens=self.max_tokens, temperature=self.temperature):
                    if isinstance(event, TextDelta):
                        shown = True
                        yield Event("text", {"delta": event.text, "step": step})
                    else:
                        done = event
            except LLMUnavailable as exc:
                yield Event("error", {"code": exc.code, "detail": exc.detail})
                return
            _add_usage(usage, done.usage)
            calls, errors = extract_tool_calls(done.message, self.schemas)
            prose = strip_tool_markup(done.message.get("content"))

            if not calls and not errors:                     # the answer
                turn.append({"role": "assistant", "content": prose})
                history.extend(turn)
                trim_history(history)
                yield Event("done", {"usage": usage, "steps": step - 1})
                return
            if shown:
                yield Event("plan", {"step": step})
            if step > self.max_steps:
                yield Event("error", {"code": "STEP_LIMIT",
                                      "detail": f"Stopped after {self.max_steps} tool steps without an answer."})
                return

            errors += [ToolCallError(c.id, "TOO_MANY_CALLS",
                                     f"Only {MAX_CALLS_PER_STEP} tool calls run per step; send {c.name} again.")
                       for c in calls[MAX_CALLS_PER_STEP:]]
            calls = calls[:MAX_CALLS_PER_STEP]
            assistant = {"role": "assistant", "content": prose}
            if calls:
                assistant["tool_calls"] = [c.to_openai() for c in calls]
            turn.append(assistant)
            for call in calls:
                if call.name in self.ui_names:              # map tools run in the browser
                    problem = check_action(call.name, call.arguments)
                    if problem:
                        content = f"INVALID_ACTION: {problem}. Nothing changed on the map."
                    elif actions < MAX_ACTIONS:
                        actions += 1
                        yield Event("action", {"tool": call.name, "args": call.arguments, "step": step})
                        content = SENT if map_control else SUGGESTED
                    else:
                        content = (f"TOO_MANY_ACTIONS: at most {MAX_ACTIONS} map actions per answer; "
                                   f"{call.name} was not sent.")
                    turn.append({"role": "tool", "tool_call_id": call.id, "content": content})
                    continue
                yield Event("tool", {"name": call.name, "args": call.arguments, "status": "start", "step": step})
                started = time.perf_counter()
                try:
                    ok, text = await self.tools.call(call.name, call.arguments)
                except ToolsUnavailable as exc:
                    yield Event("error", {"code": exc.code, "detail": exc.detail})
                    return
                ms = round((time.perf_counter() - started) * 1000)
                yield Event("tool", {"name": call.name, "args": call.arguments,
                                     "status": "done" if ok else "error", "ms": ms, "step": step})
                turn.append({"role": "tool", "tool_call_id": call.id,
                             "content": compact(call.name, text) if ok else text})
            for err in errors:
                turn.append({"role": "tool", "tool_call_id": err.call_id, "content": f"{err.code}: {err.detail}"})


def _add_usage(total: dict, usage: dict) -> None:
    total["prompt_tokens"] += usage.get("prompt_tokens", 0)
    total["completion_tokens"] += usage.get("completion_tokens", 0)
    total["cached"] += (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
