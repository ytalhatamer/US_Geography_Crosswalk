"""API documentation: the guide shown at the top of the reference, and the reference page.

The reference at /reference is Scalar rendering /openapi.json: a two-panel layout (prose left,
request/response examples and generated curl/Python/JS snippets right) in the style of Stripe's
and Twilio's API references. Swagger UI (/docs) and ReDoc (/redoc) render the same spec.
"""
from __future__ import annotations

from fastapi.responses import HTMLResponse

from backend.errors import errors_markdown
from pipeline.registry import GEOGRAPHIES

SCALAR_VERSION = "1.73.0"
SCALAR_JS = f"https://cdn.jsdelivr.net/npm/@scalar/api-reference@{SCALAR_VERSION}/dist/browser/standalone.js"

# Real GEOIDs from the store (checked by backend/tests/test_real_data.py).
GEOID_EXAMPLES = {
    "CensusBlockGroup": ("010010201001", "county + tract + block group"),
    "CensusTract": ("01001020100", "county + tract"),
    "ZCTA": ("36067", "ZIP area; **no** state prefix"),
    "County": ("01001", "state + county FIPS"),
    "Place": ("0162328", "state + place FIPS"),
    "UnifiedSchoolDistrict": ("0100005", "state + district (2020)"),
    "ElementarySchoolDistrict": ("0400004", "state + district (2020)"),
    "SecondarySchoolDistrict": ("0400082", "state + district (2020)"),
    "PUMA": ("0100100", "state + PUMA (2022)"),
    "CBSA": ("33860", "metro area (2023); **no** state prefix"),
    "CD119": ("0101", "state + district (at-large: 00)"),
    "CD120": ("0101", "state + district (at-large: 00)"),
    "SLDU": ("01001", "state + district (2026); may contain letters, e.g. VT `50ADD`"),
    "SLDL": ("01105", "state + district (2026); may contain letters, e.g. VT `50A-1`"),
}


def _geoid_table() -> str:
    rows = "\n".join(f"| `{g.token}` | `{GEOID_EXAMPLES[g.token][0]}` ({g.geoid_length}) | "
                     f"{GEOID_EXAMPLES[g.token][1]} |" for g in GEOGRAPHIES)
    return "| Geography | Example (length) | Made of |\n|---|---|---|\n" + rows


DESCRIPTION = f"""
Crosswalks between 12 US geographies (block group, tract, ZCTA, county, place, school
districts, PUMA, CBSA, 119th/120th congressional districts), weighted by **population**,
**housing units** or **land area**. The data comes from the
[Missouri Census Data Center's Geocorr 2022](https://mcdc.missouri.edu/applications/geocorr2022.html)
and is built from 2020 census blocks.

## Quickstart

No API key is needed. Every response is JSON except exports.

```bash
# 1. Which ZCTAs does census tract 01001020100 fall into?
curl "http://localhost:8000/api/v1/crosswalk/CensusTract/ZCTA?ids=01001020100"

# 2. Move tract counts into ZCTAs
curl -X POST http://localhost:8000/api/v1/apportion -H "Content-Type: application/json" \\
  -d '{{"source":"CensusTract","target":"ZCTA","values":{{"01001020100":100,"01001020200":50}}}}'

# 3. Download Alabama's tract → county crosswalk
curl -o tract_county_AL.csv "http://localhost:8000/api/v1/crosswalk/CensusTract/County/export?state=01"
```

## GEOIDs

IDs are strings of digits (state legislative districts can also contain letters and `-`); keep the
leading zeros (`01001`, not `1001`).

{_geoid_table()}

> **County and ZCTA codes look the same.** Both are 5 digits, and 1,506 codes are both a county
> and a ZCTA: `01001` is Autauga County, AL **and** ZCTA 01001 in Agawam, MA. The geography in
> the URL (`source`/`target`) decides which one is meant. State legislative districts (`SLDU`, `SLDL`)
> and CBSAs are 5 characters as well. The API never mixes them, but it cannot
> tell if you sent a ZCTA where a county was expected. Check a code with
> `GET /api/v1/geoids/{{geoid}}`. A ZCTA's first two digits are **not** a state code, which is
> why `state` filters never match on ZCTA or CBSA codes.

## Key fields

| Field | Meaning |
|---|---|
| `weight_value` | Population, housing units or land (sq. mi.) in the piece where source and target overlap |
| `afact` | Share of the source in the target. Sums to 1 per source. Recomputed exactly from the weights, because Geocorr rounds to 4 decimals and that can lose up to ~10% on large areas |
| `afact_geocorr` | Geocorr's own rounded value, for reference |
| `afact_reverse` | Share of the target that comes from this source |
| `target_geoid: null` | The part of the source in no target area, named `[not in any ZCTA]`, `[not in any CBSA]`, etc. |
| `afact: null` | The source has zero weight (e.g. no population), so no share can be computed |

**Which method?** Use `sum` to move counts (people, households, dollars): it conserves the
total. Use `mean` for rates, medians and averages (income, unemployment %).

## Errors

Errors use [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem details
(`application/problem+json`) with a stable `code`. Programs should branch on `code`; `detail` is
written for people and may change. Every code has an anchor on the [error page](/errors).

```json
{{
  "type": "/errors#INVALID_GEOID",
  "title": "Malformed GEOID",
  "status": 422,
  "code": "INVALID_GEOID",
  "detail": "1 ID is not a valid County GEOID (expected 5 digits).",
  "instance": "/api/v1/crosswalk/County/ZCTA",
  "invalid_ids": ["01001020100"]
}}
```

{errors_markdown()}

## Caching

The data only changes when the store is rebuilt. GET responses carry `ETag` (the `build_id`) and
`Cache-Control: public, max-age=3600`; send `If-None-Match` to get `304 Not Modified`. Responses
over 1 KB are gzip-compressed when the client accepts it.
"""

TAGS = [
    {"name": "Catalog", "description": "Which geographies, weights and GEOIDs exist."},
    {"name": "Crosswalks", "description": "How source areas split across target areas."},
    {"name": "Apportion", "description": "Move your own values from one geography to another."},
    {"name": "Export", "description": "Download whole crosswalks as CSV or Parquet."},
]


# Two overlapping regions: the crosswalk idea in one glyph.
FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect x="3" y="7" width="17" height="17" rx="3" fill="#2563eb" fill-opacity=".85"/>'
    '<rect x="12" y="3" width="17" height="17" rx="3" fill="#f59e0b" fill-opacity=".85"/></svg>'
)


def reference_page() -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>API Reference · US Geography Crosswalk</title>
  <link rel="icon" href="/favicon.svg" type="image/svg+xml">
</head>
<body>
  <noscript>This page needs JavaScript. The raw spec is at <a href="/openapi.json">/openapi.json</a>;
  error codes are at <a href="/errors">/errors</a>.</noscript>
  <div id="app"></div>
  <script src="{SCALAR_JS}"></script>
  <script>
    Scalar.createApiReference('#app', {{
      url: '/openapi.json',
      // Absolute URLs in generated snippets, wherever the API is hosted.
      baseServerURL: window.location.origin,
      layout: 'modern',
      defaultHttpClient: {{ targetKey: 'shell', clientKey: 'curl' }},
      hideClientButton: true,
      // Scalar's hosted-product features (AI chat, MCP, share/deploy toolbar) don't apply here.
      showDeveloperTools: 'never',
      agent: {{ disabled: true }},
      mcp: {{ disabled: true }},
      favicon: '/favicon.svg',
      metaData: {{ title: 'US Geography Crosswalk API' }},
    }})
  </script>
</body>
</html>""")
