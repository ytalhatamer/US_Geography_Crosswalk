# Using the crosswalk MCP server

The MCP server (`mcp_server/`) lets AI agents use the crosswalk API. Agents include Claude Code, Claude Desktop, the MCP Inspector, your own scripts, and later the local Qwen chatbot. It's a separate process that calls the REST API. **Start the API first:**

```bash
.venv/bin/uvicorn backend.main:app          # http://localhost:8000
```

All results below are real outputs from the full store. For plain HTTP use without an agent, see [REST_EXAMPLES.md](REST_EXAMPLES.md).

## Connect

### Claude Code
The repo's `.mcp.json` registers the server, so open Claude Code in this folder:
1. Approve **us-geography-crosswalk** when prompted.
2. Run `/mcp` to check that it shows as connected and lists 7 tools.
3. If you change server code, run `/mcp` → reconnect, or restart Claude Code.

### Claude Desktop
Add this to `~/Library/Application Support/Claude/claude_desktop_config.json`, then restart Claude Desktop:

```json
{
  "mcpServers": {
    "us-geography-crosswalk": {
      "command": "/Users/ytamer/Documents/DataScience/US_Geography_Crosswalk/.venv/bin/python",
      "args": ["-m", "mcp_server.server"],
      "env": {
        "PYTHONPATH": "/Users/ytamer/Documents/DataScience/US_Geography_Crosswalk",
        "CROSSWALK_API_URL": "http://localhost:8000",
        "CROSSWALK_FILES_DIR": "/Users/ytamer/Documents/crosswalk-files"
      }
    }
  }
}
```
The file tools (`inspect_csv`, `apportion_csv`) only read and write inside `CROSSWALK_FILES_DIR`. Put the CSVs you want rolled up there.

### MCP Inspector (try tools by hand in a browser)
```bash
npx @modelcontextprotocol/inspector .venv/bin/python -m mcp_server.server
```

### Over HTTP (remote-ready)
```bash
.venv/bin/python -m mcp_server.server --http --port 8765    # http://127.0.0.1:8765/mcp
```
- Any MCP client that speaks Streamable HTTP can connect.
- HTTP mode has **no file tools** and **no authentication yet**, so keep it on localhost.

## Things to ask an agent

### "Which school districts and congressional districts does ZIP 60614 overlap?"
The agent calls `find_geography("60614")` → ZCTA 60614, Chicago, IL. Then it calls `get_overlaps(geo_type="ZCTA", geoid="60614")`:

| Geography | Overlaps (share of the ZIP's population / land) |
|---|---|
| County | Cook IL: 100% / 100% |
| Unified school district | Chicago Public School District 299: 100% / 100% |
| Congressional district (119th) | IL-05: 96.1% / 96.8%; IL-07: 3.9% / 3.2% |

### "What is 01001?"
`find_geography("01001")` returns `ambiguous: true`. That code is **ZCTA 01001 (Agawam, MA)** and also **County 01001 (Autauga, AL)**. The server's instructions tell the agent to ask you which one you mean rather than guess. In the real data, 1,506 codes are both a county and a ZCTA.

### "Roll up my ZIP-level CSV to counties"
Use the **rollup_csv** prompt, or just ask. The agent will:
1. **Inspect:** call `inspect_csv`. On a test file of 1,185 Massachusetts and Alabama ZIPs with real 2020 populations:

   ```
   ID column 'zip' -> ZCTA (match 100%, 536 need a leading zero); ambiguous=False
       (it also matches County for 48% of codes: Massachusetts ZIPs 01xxx look like Alabama county codes)
   total_population: sum   (name suggests a count)
   median_household_income: mean   (name suggests a rate or average: median)
   ```
2. **Confirm with you:** the ID column, that it's ZCTA, and sum/mean per column.
3. **Roll up:** call `apportion_csv(path, id_column="zip", source="ZCTA", target="County", columns={"total_population": "sum", "median_household_income": "mean"})`.

   ```
   1,185 ZIPs -> 82 counties; population 12,028,070 in, 12,028,070 out, conserved=True
   County_geoid,name,total_population,...
   01001,Autauga AL,58805,...
   01073,Jefferson AL,674721,...
   ```
   Autauga and Jefferson match their 2020 census populations exactly.

### "Move these tract counts to ZCTAs"
```
apportion(source="CensusTract", target="ZCTA",
          values={"01001020100": 100, "01001020200": 50}, method="sum")
-> 36067 Prattville, AL: 150.0      total in 150, out 150, unassigned 0
```
Use `method="mean"` for rates, medians and averages: each target gets an average weighted by the population (or housing, or land) of each overlap.

### Mistakes the agent fixes itself
```
crosswalk(source="County", target="ZCTA", ids=["1001"])
-> error: INVALID_GEOID: 1 ID is not a valid County GEOID (expected 5 digits). invalid_ids=['1001']
```
The error code tells the agent what went wrong, so it retries with `01001`. The full list of codes is in the `crosswalk://errors` resource.

## Use it from Python
`examples/mcp_demo.py` drives the server with the official MCP client: list tools, call them, read structured results. In stdio mode it also rolls up a small synthetic CSV, where ZIP 01002 (Amherst) splits between Hampshire and Franklin counties.

```bash
.venv/bin/python examples/mcp_demo.py                                   # stdio, includes a CSV rollup
.venv/bin/python -m mcp_server.server --http &                          # or over HTTP
.venv/bin/python examples/mcp_demo.py --http http://127.0.0.1:8765/mcp
```
The core of it:

```python
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

server = StdioServerParameters(command=".venv/bin/python", args=["-m", "mcp_server.server"])
async with Client(server) as client:                    # or Client("http://127.0.0.1:8765/mcp")
    result = await client.call_tool("get_overlaps", {"geo_type": "ZCTA", "geoid": "60614",
                                                     "targets": ["CD119"]})
    for row in result.structured_content["targets"][0]["rows"]:
        print(row["name"], row["population_share"])     # IL-05 0.961, IL-07 0.039, ...
```

## Using the tools from a local model (Qwen via MLX)
The same tools work with the local Qwen3.6-27B model. `examples/local_llm_tools.py` is the minimal agent loop the planned map chatbot builds on (ARCHITECTURE.md §9.6). It:
1. converts the MCP tool definitions to the OpenAI `tools` format;
2. asks the local `mlx_lm.server`;
3. runs the tool calls through MCP and returns the results;
4. repeats until the model answers.

```bash
.venv-llm/bin/mlx_lm.server --model mlx-community/Qwen3.6-27B-4bit --port 8080 \
    --chat-template-args '{"enable_thinking": false}'          # ~15.5 GB memory while running
.venv/bin/python examples/local_llm_tools.py "Which unified school districts overlap ZIP 02139, and with what population shares?"
```
```
  -> find_geography({"query": "02139", "geo_type": "ZCTA"})
  -> get_overlaps({"geo_type": "ZCTA", "geoid": "02139", "targets": ["UnifiedSchoolDistrict"], "top": 20})
ZIP code 02139 (Cambridge, MA) overlaps with one unified school district:
* Cambridge School District (GEOID: 2503270)
  * 100% of the population in ZIP 02139 is within this district.
  * This district contains 33.2% of its total population within ZIP 02139.
```

Two things the loop handles that a local model needs:
- **Tool calls left as text.** On a first reply, `mlx_lm.server` often returns Qwen's call as text (`<function=find_geography><parameter=query>02139</parameter>…`) instead of structured `tool_calls`. The example parses that format too.
- **Argument types.** Every argument is typed from the tool's own schema, so text fields stay text. Without that, ZIP `60614` becomes the number 60614 and the tool rejects it, and `02139` would lose its zero. `'["County"]'` written as text is turned back into a list.

**Speed:** about 15 s for the question above, including two tool calls. The first question after starting the server takes about a minute, because the model reads the ~3,400-token tool definitions once and then reuses them; the planned chat service does that warm-up at startup. All numbers in the answer come from the tools; the model only words them.

**Coming next:** in the map chatbot, the model will also get UI tools (`select_area`, `show_overlaps`, `focus_list`, …) that run in the browser. The assistant will then be able to point at what it's describing on the map and in the overlap list. See ARCHITECTURE.md §9.3.

## Reference

| Tool | Inputs | Returns | Notes |
|---|---|---|---|
| `list_geographies` | — | 12 types (GEOID digits, example, state-prefixed?), weights, guidance | read-only |
| `find_geography` | `query`, `geo_type?`, `limit` | candidates with type; `ambiguous`; `note` (e.g. leading zero restored) | read-only |
| `get_overlaps` | `geo_type`, `geoid`, `targets?`, `top` | per target: rows with population/housing/land shares, share of the target, `more` | read-only |
| `crosswalk` | `source`, `target`, `ids`, `weight`, `limit` | raw rows (`weight_value`, `afact`, `afact_reverse`), `not_found` | read-only |
| `apportion` | `source`, `target`, `values`, `method`, `weight` | target values, totals, `unassigned_value`, `zero_weight` | read-only |
| `inspect_csv` | `path` | columns, ID columns with geography match rates, suggested methods | stdio only |
| `apportion_csv` | `path`, `id_column`, `source`, `target`, `columns`, `weight`, `output_path?` | output path, rows in/out, per-column totals and conservation check | stdio only, writes a file |

- **Resources:** `crosswalk://guide` (GEOIDs, shares, sum vs mean) and `crosswalk://errors`.
- **Prompts:** `rollup_csv(path, target)` and `explain_area(area)`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `HTTP_ERROR` / connection refused | Start the API: `.venv/bin/uvicorn backend.main:app` |
| `PATH_NOT_ALLOWED` | The file is outside `CROSSWALK_FILES_DIR`; move it there or change the setting |
| `inspect_csv` missing | You're connected over HTTP; file tools only exist in stdio mode |
| `PAIR_NOT_AVAILABLE` | That crosswalk isn't in the store; rebuild with `pipeline/build_store.py` |
| Server not listed in Claude Code | Open Claude Code in the repo root, run `/mcp`, approve the server |
