"""Turn an assistant message from mlx_lm.server into clean, typed tool calls.

Three shapes reach us:
  * structured OpenAI `tool_calls` (usually on later replies);
  * Qwen's own text format left in `content` (always seen on first replies), e.g.
    <function=find_geography><parameter=query>60614</parameter></function></tool_call>
  * occasionally a Python-style call, seen 2026-10-24: <tool_code>out_of_scope()</tool_code>
    (arguments are read with ast.literal_eval, never executed).

Arguments are typed from each tool's JSON schema, so text fields stay text: a ZIP like
60614 never becomes a number and 02139 never loses its zero. Problems come back as
ToolCallError values (sent to the model so it can correct itself), never as exceptions.
"""
from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field

FUNCTION = re.compile(r"<function=([\w.-]+)>(.*?)</function>", re.S)
PARAMETER = re.compile(r"<parameter=([\w.-]+)>(.*?)</parameter>", re.S)
TOOL_CODE = re.compile(r"<tool_code>\s*(.*?)\s*</tool_code>", re.S)
MARKUP = re.compile(r"<tool_call>|</tool_call>|<function=[\w.-]+>.*?</function>|<tool_code>.*?(?:</tool_code>|$)", re.S)
STRUCTURED_TYPES = {"array", "object", "integer", "number", "boolean"}


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict = field(hash=False)

    def to_openai(self) -> dict:
        """The assistant `tool_calls` entry to put back into the conversation."""
        return {"id": self.id, "type": "function",
                "function": {"name": self.name, "arguments": json.dumps(self.arguments)}}


@dataclass(frozen=True)
class ToolCallError:
    call_id: str
    code: str        # UNKNOWN_TOOL | BAD_ARGUMENTS
    detail: str


def _types(schema: dict) -> set[str]:
    return {schema.get("type")} | {s.get("type") for s in schema.get("anyOf", [])} - {None}


def coerce(value, schema: dict):
    """Type one raw argument from its JSON schema (see module docstring)."""
    types = _types(schema)
    if isinstance(value, str) and types & STRUCTURED_TYPES and "string" not in types:
        try:
            return json.loads(value)            # '["County"]' -> ["County"], "5" -> 5, "true" -> True
        except json.JSONDecodeError:
            return value                        # leave it for the tool's own validation to reject
    if "string" in types and not isinstance(value, str) and value is not None:
        return str(value)                       # 60614 -> "60614" (a lost leading zero can't be recovered)
    return value


def strip_tool_markup(text: str | None) -> str:
    """The prose around any text-format calls, e.g. 'Let me look that up.'"""
    return MARKUP.sub("", text or "").strip()


def _python_call(source: str) -> tuple[str, dict] | None:
    """`name(key="value", n=3)` -> (name, {...}); anything else (or non-literal values) -> None."""
    try:
        node = ast.parse(source.strip(), mode="eval").body
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.args:
            return node.func.id, {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords if kw.arg}
    except (SyntaxError, ValueError):
        pass
    return None


def _raw_calls(message: dict) -> list[tuple[str, str, object]]:
    """(id, name, raw arguments) from structured tool_calls, else from the text formats."""
    structured = message.get("tool_calls") or []
    if structured:
        return [(c.get("id") or f"call-{i}", c["function"]["name"], c["function"].get("arguments") or {})
                for i, c in enumerate(structured)]
    content = message.get("content") or ""
    calls = [(f"text-{i}", name, {k: v.strip() for k, v in PARAMETER.findall(body)})
             for i, (name, body) in enumerate(FUNCTION.findall(content))]
    for i, block in enumerate(TOOL_CODE.findall(content)):
        parsed = _python_call(block)
        if parsed:
            calls.append((f"code-{i}", *parsed))
    return calls


def extract_tool_calls(message: dict, schemas: dict[str, dict]) -> tuple[list[ToolCall], list[ToolCallError]]:
    """All tool calls in an assistant message, typed against `schemas` (tool name -> input schema)."""
    calls, errors = [], []
    for call_id, name, raw in _raw_calls(message):
        if name not in schemas:
            errors.append(ToolCallError(call_id, "UNKNOWN_TOOL",
                                        f"There is no tool named {name!r}. Available tools: {', '.join(schemas)}."))
            continue
        if isinstance(raw, str):
            try:
                raw = json.loads(raw) if raw.strip() else {}
            except json.JSONDecodeError as exc:
                errors.append(ToolCallError(call_id, "BAD_ARGUMENTS",
                                            f"Arguments for {name} are not valid JSON ({exc.msg}). "
                                            "Send them again as a JSON object."))
                continue
        if not isinstance(raw, dict):
            errors.append(ToolCallError(call_id, "BAD_ARGUMENTS", f"Arguments for {name} must be an object."))
            continue
        props = schemas[name].get("properties", {})
        calls.append(ToolCall(call_id, name, {k: coerce(v, props.get(k, {})) for k, v in raw.items()}))
    return calls, errors
