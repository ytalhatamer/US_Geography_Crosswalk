"""MCP server for the US Geography Crosswalk API.

    python -m mcp_server.server                 # stdio (Claude Code / Claude Desktop)
    python -m mcp_server.server --http          # Streamable HTTP on 127.0.0.1:8765/mcp

Needs the REST API running (CROSSWALK_API_URL, default http://localhost:8000).
File tools (inspect_csv, apportion_csv) only exist in stdio mode and only touch files under
CROSSWALK_FILES_DIR (default: the working directory).
"""
from __future__ import annotations

import argparse
import logging
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from mcp_server.toolkit import (
    ApiCallError,
    ApportionResult,
    Catalog,
    CrosswalkResult,
    CsvInspection,
    FindResult,
    Overlaps,
    RollupSummary,
    Toolkit,
)
from pipeline.registry import GEOGRAPHIES, WEIGHTS

GeoType = Literal[tuple(g.token for g in GEOGRAPHIES)]  # type: ignore[valid-type]
WeightType = Literal[tuple(w.token for w in WEIGHTS)]   # type: ignore[valid-type]

INSTRUCTIONS = """\
Crosswalks between 14 US geographies (ZCTA/ZIP, county, tract, block group, place, school
districts, PUMA, CBSA, 119th/120th congressional districts, 2026 state legislative districts
upper/lower), weighted by population, housing units or land area (Census 2020, via Geocorr 2022).

How to work with it:
- Resolve areas with find_geography before using codes. County and ZCTA codes are both 5 digits
  and 1,506 codes are both (01001 = Autauga County, AL and ZCTA 01001 in Agawam, MA); CBSA and
  SLDU/SLDL codes are 5 characters too (SLD codes can contain letters, e.g. VT 50A-1). If
  find_geography says `ambiguous`, ask the user which one they mean.
- get_overlaps answers "what does this area overlap?" with population/housing/land shares.
- To move numbers between geographies use method "sum" for counts and "mean" for rates,
  medians and averages. Report unassigned_value and zero_weight caveats to the user.
- For a CSV: inspect_csv first, confirm the ID column, source geography and sum/mean per column
  with the user, then apportion_csv.
- Errors start with a stable code (e.g. INVALID_GEOID, PAIR_NOT_AVAILABLE); see crosswalk://errors.
"""

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITES_FILE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True,
                              open_world_hint=False)


def build_server(toolkit: Toolkit | None = None, *, file_tools: bool = True) -> MCPServer:
    """`toolkit` is injectable for tests; by default one is created on first use."""
    mcp = MCPServer("us-geography-crosswalk", title="US Geography Crosswalk",
                    instructions=INSTRUCTIONS, version="1.0.0")
    state: dict[str, Toolkit] = {}

    def kit() -> Toolkit:
        if "kit" not in state:
            state["kit"] = toolkit or Toolkit()
        return state["kit"]

    async def run(coro):
        try:
            return await coro
        except ApiCallError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool(annotations=READ_ONLY)
    async def list_geographies() -> Catalog:
        """List the 14 geography types (GEOID length, an example code, whether codes start with a
        state FIPS) and the 3 weights, plus guidance on sum vs mean."""
        return await run(kit().list_geographies())

    @mcp.tool(annotations=READ_ONLY)
    async def find_geography(
        query: Annotated[str, Field(description="A name (e.g. 'Prattville') or a GEOID (e.g. '01001')")],
        geo_type: Annotated[GeoType | None, Field(description="Limit to one geography type")] = None,
        limit: Annotated[int, Field(ge=1, le=25, description="Max name matches per type")] = 5,
    ) -> FindResult:
        """Find areas by name or code. Codes return every geography that uses them; when
        `ambiguous` is true (e.g. a code that is both a county and a ZCTA), ask the user. A code
        missing a leading zero (ZIP 1001) is retried as 01001 and noted."""
        return await run(kit().find_geography(query, geo_type, limit))

    @mcp.tool(annotations=READ_ONLY)
    async def get_overlaps(
        geo_type: Annotated[GeoType, Field(description="Geography of the area")],
        geoid: Annotated[str, Field(description="Its GEOID, e.g. '36067'")],
        targets: Annotated[list[GeoType] | None,
                           Field(description="Only these geographies (default: all others)")] = None,
        top: Annotated[int, Field(ge=1, le=100, description="Rows per geography")] = 10,
    ) -> Overlaps:
        """Which areas of other geographies overlap this one, with the share of its population,
        housing units and land in each, and the share of each overlapping area's population that
        lies inside it. Also lists other geography types that use the same code."""
        return await run(kit().get_overlaps(geo_type, geoid, targets, top))

    @mcp.tool(annotations=READ_ONLY)
    async def crosswalk(
        source: Annotated[GeoType, Field(description="Geography of the IDs")],
        target: GeoType,
        ids: Annotated[list[str], Field(min_length=1, description="Source GEOIDs")],
        weight: WeightType = "Population",
        limit: Annotated[int, Field(ge=1, le=5000)] = 200,
    ) -> CrosswalkResult:
        """Raw crosswalk rows (source -> target, weight value, afact = share of the source,
        afact_reverse = share of the target) for many source IDs."""
        return await run(kit().crosswalk(source, target, ids, weight, limit))

    @mcp.tool(annotations=READ_ONLY)
    async def apportion(
        source: GeoType,
        target: GeoType,
        values: Annotated[dict[str, float], Field(description="Source GEOID -> value")],
        method: Annotated[Literal["sum", "mean"],
                          Field(description="'sum' for counts, 'mean' for rates/medians/averages")] = "sum",
        weight: WeightType = "Population",
    ) -> ApportionResult:
        """Move values from source areas to target areas. sum: Σ value × share; mean: average
        weighted by the overlap's population/housing/land. Reports the value that falls outside
        every target (unassigned_value) and sources with zero weight."""
        return await run(kit().apportion(source, target, values, method, weight))

    if file_tools:
        @mcp.tool(annotations=READ_ONLY)
        async def inspect_csv(
            path: Annotated[str, Field(description="CSV path, relative to the allowed folder or inside it")],
        ) -> CsvInspection:
            """Look at a CSV before rolling it up: columns with samples, which columns hold GEOIDs
            and which geographies they match (match rate, dropped leading zeros, county/ZCTA
            ambiguity), and a suggested sum/mean method per numeric column with the reason.
            Confirm these with the user before calling apportion_csv."""
            return await run(kit().inspect_csv(path))

        @mcp.tool(annotations=WRITES_FILE)
        async def apportion_csv(
            path: str,
            id_column: Annotated[str, Field(description="Column holding the source GEOIDs")],
            source: Annotated[GeoType, Field(description="Geography of id_column, confirmed with the user")],
            target: GeoType,
            columns: Annotated[dict[str, Literal["sum", "mean"]], Field(description="Value column -> method")],
            weight: WeightType = "Population",
            output_path: Annotated[str | None,
                                   Field(description="Default: <input>_<Target>.csv next to the input")] = None,
        ) -> RollupSummary:
            """Roll a CSV up (or down) to the target geography and write the result as a new CSV.
            Restores dropped leading zeros, rejects duplicate IDs, and returns per-column totals
            with a conservation check for sum columns plus unmatched and zero-weight IDs."""
            return await run(kit().apportion_csv(path, id_column, source, target, columns, weight, output_path))

    @mcp.resource("crosswalk://guide", mime_type="text/markdown",
                  description="GEOID formats, what the shares mean, sum vs mean, error codes")
    def guide() -> str:
        from backend.docs import DESCRIPTION
        return DESCRIPTION

    @mcp.resource("crosswalk://errors", mime_type="text/markdown", description="API error codes")
    def errors() -> str:
        from backend.errors import errors_markdown
        return "# Error codes\n\n" + errors_markdown()

    @mcp.prompt(title="Roll up a CSV to another geography")
    def rollup_csv(path: str, target: str = "County") -> str:
        return (f"Roll up the data in {path} to {target}.\n"
                "1. Call inspect_csv on the file.\n"
                "2. Tell me which column holds the GEOIDs and which geography they are. If the match "
                "is ambiguous (e.g. county vs ZCTA) or below 90%, ask me before going on.\n"
                "3. List each numeric column with your proposed method (sum for counts, mean for "
                "rates, medians and averages) and why, and wait for my confirmation.\n"
                "4. Call apportion_csv, then report the output path, rows in/out, totals and whether "
                "sum columns were conserved, and any unmatched or zero-weight IDs.")

    @mcp.prompt(title="Explain an area's overlaps")
    def explain_area(area: str) -> str:
        return (f"Explain how {area} overlaps other US geographies.\n"
                "Use find_geography to identify it (ask me if it's ambiguous), then get_overlaps. "
                "Summarize the main overlapping areas per geography with their population and land "
                "shares, and point out notable splits (e.g. a ZIP split across counties).")

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--http", action="store_true", help="serve Streamable HTTP instead of stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    # httpx logs every request at INFO; MCP clients surface server stderr in their logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.http:
        # No file tools over HTTP: a remote client must not read or write this machine's files.
        build_server(file_tools=False).run("streamable-http", host=args.host, port=args.port)
    else:
        build_server().run("stdio")


if __name__ == "__main__":
    main()
