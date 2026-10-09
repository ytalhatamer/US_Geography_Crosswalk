"""Use the crosswalk MCP server from Python with the official MCP client.

    .venv/bin/uvicorn backend.main:app                  # the API must be running
    .venv/bin/python examples/mcp_demo.py                # stdio: starts the server itself
    .venv/bin/python examples/mcp_demo.py --http http://127.0.0.1:8765/mcp
                                                         # an already running --http server

This is what an agent does behind the scenes: list the tools, call them, read structured results.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys
import tempfile
from pathlib import Path

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]


def pct(x: float | None) -> str:
    return "—" if x is None else f"{x:.1%}"


async def call(client: Client, tool: str, **args) -> dict:
    result = await client.call_tool(tool, args)
    if result.is_error:
        # Errors start with a stable code, e.g. "INVALID_GEOID: ..."; agents use it to self-correct.
        raise RuntimeError(result.content[0].text)
    return result.structured_content


async def demo(target, files_dir: Path | None) -> None:
    async with Client(target) as client:
        tools = [t.name for t in (await client.list_tools()).tools]
        print(f"Connected. Tools: {', '.join(tools)}\n")

        print("1. What is 60614?")
        found = await call(client, "find_geography", query="60614")
        for c in found["candidates"]:
            print(f"   {c['geo_type']} {c['geoid']}: {c['name']}")

        print("\n2. Which counties, school districts and congressional districts overlap ZIP 60614?")
        overlaps = await call(client, "get_overlaps", geo_type="ZCTA", geoid="60614",
                              targets=["County", "UnifiedSchoolDistrict", "CD119"], top=3)
        for target_ in overlaps["targets"]:
            rows = [f"{r['name']} (pop {pct(r['population_share'])}, land {pct(r['land_share'])})"
                    for r in target_["rows"] if r["geoid"]]
            print(f"   {target_['geo_type']}: {'; '.join(rows)}")

        print("\n3. An ambiguous code: 01001")
        amb = await call(client, "find_geography", query="01001")
        print(f"   ambiguous={amb['ambiguous']}:",
              " | ".join(f"{c['geo_type']} = {c['name']}" for c in amb["candidates"]))

        print("\n4. Move tract counts to ZCTAs (method=sum)")
        moved = await call(client, "apportion", source="CensusTract", target="ZCTA",
                           values={"01001020100": 100, "01001020200": 50}, method="sum")
        for r in moved["results"]:
            print(f"   {r['target_geoid']} {r['target_name']}: {r['value']:.1f}")
        print(f"   total in {moved['total_in']:.0f}, out {moved['total_out']:.0f}, "
              f"unassigned {moved['unassigned_value']:.0f}")

        print("\n5. A mistake the agent can fix: county '1001' (leading zero dropped)")
        try:
            await call(client, "crosswalk", source="County", target="ZCTA", ids=["1001"])
        except RuntimeError as err:
            print(f"   error: {str(err).split(': ', 1)[1][:90]}")
            fixed = await call(client, "crosswalk", source="County", target="ZCTA", ids=["01001"], limit=3)
            print(f"   retried with 01001: {len(fixed['rows'])} rows shown, {fixed['more']} more")

        if files_dir is None:
            print("\n(CSV rollup skipped: file tools exist only in stdio mode.)")
            return

        print("\n6. Roll up a CSV of ZIP data to counties (synthetic sample values)")
        sample = files_dir / "zip_sample.csv"
        with sample.open("w", newline="") as fh:
            csv.writer(fh).writerows([
                ["zip", "total_population", "median_household_income"],
                ["1001", "1000", "70000"],      # ZCTA 01001 (Agawam, MA), written without its leading zero
                ["1002", "2000", "50000"],      # ZCTA 01002 (Amherst, MA)
                ["36067", "3000", "60000"],     # ZCTA 36067 (Prattville, AL)
                ["36003", "4000", "40000"],     # ZCTA 36003 (Autaugaville, AL)
            ])
        info = await call(client, "inspect_csv", path=sample.name)
        idcol = info["id_columns"][0]
        best = idcol["matches"][0]
        print(f"   ID column '{idcol['column']}' -> {best['geo_type']} (match {best['match_rate']:.0%}, "
              f"{best['needs_zero_padding']} need a leading zero); ambiguous={idcol['ambiguous']}")
        for col in info["columns"]:
            if col["suggested_method"]:
                print(f"   {col['name']}: {col['suggested_method']} ({col['reason']})")
        # An agent would confirm these choices with the user here.
        summary = await call(client, "apportion_csv", path=sample.name, id_column="zip", source="ZCTA",
                             target="County", columns={"total_population": "sum",
                                                       "median_household_income": "mean"})
        pop = next(c for c in summary["columns"] if c["column"] == "total_population")
        print(f"   {summary['rows_in']} ZIPs -> {summary['rows_out']} counties; population "
              f"{pop['total_in']:.0f} in, {pop['total_out']:.0f} out, conserved={pop['conserved']}")
        print(f"   wrote {Path(summary['output_path']).name}:")
        for line in Path(summary["output_path"]).read_text().splitlines():
            print(f"     {line}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--http", metavar="URL", help="connect to a running Streamable HTTP server instead")
    args = parser.parse_args()
    if args.http:
        asyncio.run(demo(args.http, None))
        return
    with tempfile.TemporaryDirectory() as tmp:
        server = StdioServerParameters(
            command=sys.executable, args=["-m", "mcp_server.server"], cwd=str(ROOT),
            env={**os.environ, "CROSSWALK_API_URL": os.environ.get("CROSSWALK_API_URL", "http://localhost:8000"),
                 "CROSSWALK_FILES_DIR": tmp})
        asyncio.run(demo(server, Path(tmp)))


if __name__ == "__main__":
    main()
