"""The MCP server end to end, through an in-memory MCP client."""
import pytest
from mcp.client import Client

from mcp_server.server import build_server

pytestmark = pytest.mark.anyio

ALL_TOOLS = {"list_geographies", "find_geography", "get_overlaps", "crosswalk", "apportion",
             "inspect_csv", "apportion_csv"}


async def test_tools_have_schemas_and_annotations(kit):
    async with Client(build_server(kit)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert set(tools) == ALL_TOOLS
        for tool in tools.values():
            assert tool.description and tool.output_schema, tool.name
        assert tools["find_geography"].annotations.read_only_hint
        assert tools["apportion_csv"].annotations.read_only_hint is False
        enum = tools["get_overlaps"].input_schema["properties"]["geo_type"]["enum"]
        assert "ZCTA" in enum and "CD120" in enum and len(enum) == 14


async def test_http_mode_has_no_file_tools(kit):
    async with Client(build_server(kit, file_tools=False)) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert names == ALL_TOOLS - {"inspect_csv", "apportion_csv"}


async def test_structured_result(kit):
    async with Client(build_server(kit)) as client:
        res = await client.call_tool("find_geography", {"query": "01001"})
        assert not res.is_error and res.structured_content["ambiguous"] is True
        assert {c["geo_type"] for c in res.structured_content["candidates"]} == {"County", "ZCTA"}


async def test_api_errors_become_tool_errors_with_code(kit):
    async with Client(build_server(kit)) as client:
        res = await client.call_tool("crosswalk", {"source": "County", "target": "CensusTract",
                                                   "ids": ["01001020100"]})
        assert res.is_error and "INVALID_GEOID" in res.content[0].text
        bad = await client.call_tool("get_overlaps", {"geo_type": "Nation", "geoid": "1"})
        assert bad.is_error  # rejected by the enum in the input schema


async def test_resources_and_prompts(kit):
    async with Client(build_server(kit)) as client:
        guide = (await client.read_resource("crosswalk://guide")).contents[0].text
        assert "County and ZCTA codes look the same" in guide
        errors = (await client.read_resource("crosswalk://errors")).contents[0].text
        assert "INVALID_GEOID" in errors and "PAIR_NOT_AVAILABLE" in errors
        prompts = {p.name for p in (await client.list_prompts()).prompts}
        assert prompts == {"rollup_csv", "explain_area"}
        text = (await client.get_prompt("rollup_csv", {"path": "zips.csv", "target": "County"})
                ).messages[0].content.text
        assert "inspect_csv" in text and "wait for my confirmation" in text
