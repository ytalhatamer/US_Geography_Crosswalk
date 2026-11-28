"""Tool-call extraction and typing, against real Qwen replies (fixtures/qwen_replies.json)."""
import json
from pathlib import Path

import pytest

from agent_service.toolcalls import ToolCall, coerce, extract_tool_calls, strip_tool_markup

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "qwen_replies.json").read_text())
SCHEMAS = FIXTURE["tool_schemas"]


def reply(name):
    return FIXTURE["replies"][name]["message"]


def only_call(name):
    calls, errors = extract_tool_calls(reply(name), SCHEMAS)
    assert errors == [] and len(calls) == 1, (calls, errors)
    return calls[0]


# ---- real replies -----------------------------------------------------------------------------

def test_text_format_first_reply():
    call = only_call("real_text_call_first_reply")
    assert call.name == "find_geography"
    assert call.arguments == {"query": "60614", "geo_type": "ZCTA"}
    assert isinstance(call.arguments["query"], str)          # a ZIP is text, never a number


def test_text_format_keeps_leading_zero():
    assert only_call("real_text_call_leading_zero").arguments["query"] == "02139"


def test_structured_call_keeps_id():
    call = only_call("real_structured_ambiguous")
    assert (call.id, call.name, call.arguments) == ("call-placeholder-1", "find_geography", {"query": "01001"})


def test_list_sent_as_text_becomes_a_list():
    call = only_call("real_structured_targets_as_text")
    assert call.arguments == {"geo_type": "ZCTA", "geoid": "60614", "targets": ["County"]}


def test_plain_text_has_no_calls():
    assert extract_tool_calls(reply("real_plain_text"), SCHEMAS) == ([], [])


# ---- edge cases -------------------------------------------------------------------------------

def test_opening_tag_preamble_and_typed_values():
    msg = reply("synthetic_opening_tag_and_preamble")
    call = only_call("synthetic_opening_tag_and_preamble")
    assert call.arguments == {"geo_type": "ZCTA", "geoid": "36067", "targets": ["County", "CD119"], "top": 5}
    assert strip_tool_markup(msg["content"]) == "Let me look that up."


def test_two_calls_get_distinct_ids():
    calls, errors = extract_tool_calls(reply("synthetic_two_text_calls"), SCHEMAS)
    assert errors == [] and [c.arguments["query"] for c in calls] == ["Prattville", "01001"]
    assert len({c.id for c in calls}) == 2


def test_unknown_tool_is_an_error_not_a_crash():
    calls, errors = extract_tool_calls(reply("synthetic_unknown_tool"), SCHEMAS)
    assert calls == [] and [e.code for e in errors] == ["UNKNOWN_TOOL"]
    assert "get_weather" in errors[0].detail and "find_geography" in errors[0].detail  # lists real tools


def test_broken_json_arguments_is_an_error():
    calls, errors = extract_tool_calls(reply("synthetic_broken_json_arguments"), SCHEMAS)
    assert calls == [] and [e.code for e in errors] == ["BAD_ARGUMENTS"]
    assert errors[0].call_id == "call-placeholder-3"


def test_number_written_for_a_text_field_becomes_text():
    assert only_call("synthetic_number_for_text_field").arguments == {"query": "60614"}


def test_structured_calls_win_over_text():
    msg = {"role": "assistant", "content": "<function=find_geography><parameter=query>99999</parameter></function>",
           "tool_calls": [{"id": "c1", "type": "function",
                           "function": {"name": "find_geography", "arguments": {"query": "60614"}}}]}
    calls, _ = extract_tool_calls(msg, SCHEMAS)
    assert [(c.id, c.arguments) for c in calls] == [("c1", {"query": "60614"})]


def test_openai_round_trip_shape():
    call = only_call("real_structured_targets_as_text")
    msg = call.to_openai()
    assert msg["id"] == call.id and msg["type"] == "function"
    assert json.loads(msg["function"]["arguments"]) == call.arguments   # arguments re-encoded as JSON text


# ---- coerce -----------------------------------------------------------------------------------

@pytest.mark.parametrize("value, schema, expected", [
    ("60614", {"type": "string"}, "60614"),
    ("02139", {"type": "string"}, "02139"),
    (60614, {"type": "string"}, "60614"),
    ("5", {"type": "integer"}, 5),
    ("0.5", {"type": "number"}, 0.5),
    ("true", {"type": "boolean"}, True),
    ('["County"]', {"anyOf": [{"type": "array"}, {"type": "null"}]}, ["County"]),
    ('{"01001": 1}', {"type": "object"}, {"01001": 1}),          # keys stay text
    ("not json", {"type": "array"}, "not json"),               # left for the tool to reject
    ("ZCTA", {}, "ZCTA"),                                       # unknown schema: unchanged
])
def test_coerce(value, schema, expected):
    assert coerce(value, schema) == expected


def test_number_cannot_recover_a_lost_zero():
    # Known limit: if the model writes ZIP 02139 as the JSON number 2139, the zero is already gone.
    # The API then answers INVALID_GEOID and the model retries with text (verified in Step 5b).
    assert coerce(2139, {"type": "string"}) == "2139"


def test_toolcall_is_hashable_value():
    assert ToolCall("a", "find_geography", {"query": "1"}).name == "find_geography"


def test_python_style_tool_code_is_parsed_without_executing():
    calls, errors = extract_tool_calls({"content": "<tool_code>\nout_of_scope()\n</tool_code>"}, {**SCHEMAS, "out_of_scope": {}})
    assert [(c.name, c.arguments) for c in calls] == [("out_of_scope", {})] and errors == []
    calls, _ = extract_tool_calls({"content": '<tool_code>find_geography(query="02139", limit=2)</tool_code>'}, SCHEMAS)
    assert calls[0].arguments == {"query": "02139", "limit": 2}
    # anything that isn't a plain call with literal values is ignored, never evaluated
    calls, _ = extract_tool_calls({"content": "<tool_code>__import__('os').system('ls')</tool_code>"}, SCHEMAS)
    assert calls == []
    assert strip_tool_markup("Sure. <tool_code>out_of_scope()</tool_code>") == "Sure."
