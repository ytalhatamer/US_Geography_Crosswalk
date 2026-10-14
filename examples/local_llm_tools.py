"""Answer a question with the local Qwen model using the crosswalk MCP tools.

    .venv/bin/uvicorn backend.main:app                       # the API (:8000)
    .venv-llm/bin/mlx_lm.server --model mlx-community/Qwen3.6-27B-4bit --port 8080 \
        --chat-template-args '{"enable_thinking": false}'     # the local model (:8080)
    .venv/bin/python examples/local_llm_tools.py "Which counties does ZIP 60614 overlap?"

The minimal agent loop the planned chat service builds on (ARCHITECTURE.md, section 9.6):
MCP tool definitions -> OpenAI "tools" format -> model -> tool calls (structured, or parsed
from Qwen's text format with types taken from the tool schema) -> MCP -> results -> answer.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
from pathlib import Path

import httpx
from mcp.client import Client

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run from anywhere: repo root on the path
from mcp_server.server import INSTRUCTIONS, build_server  # noqa: E402

LLM_URL = "http://127.0.0.1:8080/v1/chat/completions"
MODEL = "mlx-community/Qwen3.6-27B-4bit"
MAX_STEPS = 6

FUNCTION = re.compile(r"<function=([\w.-]+)>(.*?)</function>", re.S)
PARAMETER = re.compile(r"<parameter=([\w.-]+)>\s*(.*?)\s*</parameter>", re.S)


def coerce(value, schema: dict):
    """Type a raw argument from the tool's JSON schema. Text fields stay text, so a ZIP like
    60614 never becomes a number (and 02139 never loses its zero)."""
    types = {schema.get("type")} | {s.get("type") for s in schema.get("anyOf", [])}
    if isinstance(value, str) and types & {"array", "object", "integer", "number", "boolean"}:
        try:
            return json.loads(value)                 # e.g. '["County"]' -> ["County"]
        except json.JSONDecodeError:
            return value
    if "string" in types and not isinstance(value, str):
        return str(value)
    return value


def normalize(call: dict, schemas: dict[str, dict]) -> tuple[str, dict]:
    name = call["function"]["name"]
    raw = call["function"]["arguments"]
    args = json.loads(raw) if isinstance(raw, str) else dict(raw)
    props = schemas.get(name, {}).get("properties", {})
    return name, {k: coerce(v, props.get(k, {})) for k, v in args.items()}


def text_tool_calls(text: str | None) -> list[dict]:
    """Qwen's own format (<function=..><parameter=..>), which the server sometimes leaves as text.
    Values are kept as raw strings; normalize() types them from the schema."""
    return [{"id": f"text-{i}", "type": "function",
             "function": {"name": name, "arguments": dict(PARAMETER.findall(body))}}
            for i, (name, body) in enumerate(FUNCTION.findall(text or ""))]


async def answer(question: str) -> str:
    async with Client(build_server(file_tools=False)) as mcp:
        listed = (await mcp.list_tools()).tools
        schemas = {t.name: t.input_schema for t in listed}
        tools = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                   "parameters": t.input_schema}} for t in listed]
        messages = [{"role": "system", "content": INSTRUCTIONS + "\nUse tools for every number."},
                    {"role": "user", "content": question}]
        async with httpx.AsyncClient(timeout=600) as llm:
            for _ in range(MAX_STEPS):
                reply = (await llm.post(LLM_URL, json={"model": MODEL, "messages": messages,
                                                       "tools": tools, "max_tokens": 600})).json()
                msg = reply["choices"][0]["message"]
                calls = msg.get("tool_calls") or text_tool_calls(msg.get("content"))
                if not calls:
                    return (msg.get("content") or "").strip()
                tidy = [normalize(c, schemas) for c in calls]
                messages.append({"role": "assistant", "content": "", "tool_calls": [
                    {"id": c.get("id") or f"call-{i}", "type": "function",
                     "function": {"name": n, "arguments": json.dumps(a)}}
                    for i, (c, (n, a)) in enumerate(zip(calls, tidy))]})
                for call, (name, args) in zip(messages[-1]["tool_calls"], tidy):
                    result = await mcp.call_tool(name, args)
                    content = result.content[0].text if result.is_error else json.dumps(result.structured_content)
                    print(f"  -> {name}({json.dumps(args)}){'  ERROR' if result.is_error else ''}", file=sys.stderr)
                    messages.append({"role": "tool", "tool_call_id": call["id"], "content": content[:6000]})
        return "(stopped after %d tool steps)" % MAX_STEPS


if __name__ == "__main__":
    logging.getLogger("httpx").setLevel(logging.WARNING)
    print(asyncio.run(answer(" ".join(sys.argv[1:]) or "Which counties does ZIP 60614 overlap?")))
