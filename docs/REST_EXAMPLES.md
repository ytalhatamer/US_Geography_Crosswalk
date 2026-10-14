# Using the REST API

The REST API is the interface for programs and scripts. Agents can use it too, through the MCP server (see [MCP_EXAMPLES.md](MCP_EXAMPLES.md)).
- **Interactive reference:** http://localhost:8000/reference
- **Error codes:** http://localhost:8000/errors

```bash
.venv/bin/uvicorn backend.main:app          # base URL: http://localhost:8000/api/v1
```

Every output below is a real response from the full store, shortened only where marked `…`.

## Quick reference

| Method | Path | Use it to |
|---|---|---|
| GET | `/geographies` | List geography types, weights, loaded pairs, build id |
| GET | `/geographies/{type}?q=&state=&limit=&offset=` | Search one geography type by name or GEOID prefix |
| GET | `/geoids/{geoid}` | See every geography type that uses a code |
| GET | `/crosswalk/{source}/{target}?ids=…&weight=` | Crosswalk rows for up to 1,000 source IDs |
| POST | `/crosswalk/{source}/{target}` | The same, for up to 50,000 IDs |
| POST | `/apportion` | Move your values from source areas to target areas |
| GET | `/crosswalk/{source}/{target}/export?format=csv\|parquet&state=` | Download a whole crosswalk |

- **Geography tokens:** `CensusBlockGroup`, `CensusTract`, `ZCTA`, `County`, `Place`, `UnifiedSchoolDistrict`, `ElementarySchoolDistrict`, `SecondarySchoolDistrict`, `PUMA`, `CBSA`, `CD119`, `CD120`.
- **Weights:** `Population` (the default), `HousingUnits`, `LandArea`.

> **GEOIDs are text.** Keep leading zeros (`01001`, not `1001`). County and ZCTA codes are both 5 digits, and 1,506 codes are both, so the geography in the URL decides which one you mean.

## 1. Find areas

**Search by name** within one geography:
```bash
curl "http://localhost:8000/api/v1/geographies/Place?q=Prattville&limit=2"
```
```json
{"geo_type":"Place","total":2,"items":[
  {"geo_type":"Place","geoid":"0162328","name":"Prattville city, AL","state_fips":"01"},
  {"geo_type":"Place","geoid":"0658618","name":"Prattville CDP, CA","state_fips":"06"}]}
```

**Check what a code means** before using it:
```bash
curl http://localhost:8000/api/v1/geoids/01001
```
```json
{"geoid":"01001","matches":[
  {"geo_type":"ZCTA","geoid":"01001","name":"Agawam, MA","state_fips":null},
  {"geo_type":"County","geoid":"01001","name":"Autauga AL","state_fips":"01"}]}
```

## 2. Look up crosswalk rows

```bash
curl "http://localhost:8000/api/v1/crosswalk/ZCTA/County?ids=36003&weight=Population"
```
```json
{"source":"ZCTA","target":"County","weight":"Population","rows":[
  {"source_geoid":"36003","target_geoid":"01001","target_name":"Autauga AL",
   "weight_value":1780.0,"afact":1.0,"afact_geocorr":1.0,"afact_reverse":0.0302695349034946}],
 "not_found":[]}
```
How to read that row:
- **`weight_value`:** 1,780 people live where ZIP 36003 and Autauga County overlap.
- **`afact` 1.0:** all of the ZIP's population is in Autauga County.
- **`afact_reverse` 0.030:** that population is about 3% of Autauga County's.

**Many IDs** (up to 50,000) go in a POST body. Here they're weighted by housing units, with unassigned pieces hidden:
```bash
curl -X POST http://localhost:8000/api/v1/crosswalk/CensusTract/ZCTA \
  -H "Content-Type: application/json" \
  -d '{"ids":["01001020100","01001020200"],"weight":"HousingUnits","include_unassigned":false}'
```
```json
{"source":"CensusTract","target":"ZCTA","weight":"HousingUnits","rows":[
  {"source_geoid":"01001020100","target_geoid":"36067","target_name":"Prattville, AL",
   "weight_value":719.0,"afact":1.0,"afact_geocorr":1.0,"afact_reverse":0.0634},
  {"source_geoid":"01001020200","target_geoid":"36067","target_name":"Prattville, AL",
   "weight_value":806.0,"afact":1.0,"afact_geocorr":1.0,"afact_reverse":0.0711}],
 "not_found":[]}
```

## 3. Move your own numbers between geographies

**Counts (`sum`):** each target gets Σ value × afact, so the total is conserved.
```bash
curl -X POST http://localhost:8000/api/v1/apportion -H "Content-Type: application/json" \
  -d '{"source":"ZCTA","target":"County","method":"sum","values":{"36003":1000,"36067":500}}'
```
```json
{"source":"ZCTA","target":"County","weight":"Population","method":"sum",
 "results":[{"target_geoid":"01001","target_name":"Autauga AL","value":1500.0,"source_count":2}],
 "unassigned_value":0.0,"not_found":[],"zero_weight":[]}
```

**Rates, medians and averages (`mean`):** each target gets an average weighted by the population of each overlap.
```bash
curl -X POST http://localhost:8000/api/v1/apportion -H "Content-Type: application/json" \
  -d '{"source":"ZCTA","target":"County","method":"mean","values":{"36003":40000,"36067":60000}}'
```
```json
{"source":"ZCTA","target":"County","weight":"Population","method":"mean",
 "results":[{"target_geoid":"01001","target_name":"Autauga AL","value":58785.56,"source_count":2}],
 "unassigned_value":0.0,"not_found":[],"zero_weight":[]}
```
ZIP 36067 has far more people in Autauga than 36003 does, so the average sits close to its 60,000.

What to watch in the response:
- **`unassigned_value`:** value that fell outside every target area.
- **`zero_weight`:** sources with no population (or housing, or land), whose value couldn't be split.
- **`not_found`:** well-formed IDs that aren't in this crosswalk.

## 4. Download a whole crosswalk

```bash
curl -o zcta_county_AL.csv "http://localhost:8000/api/v1/crosswalk/ZCTA/County/export?state=01"
```
```
"source_geoid","source_name","target_geoid","target_name","weight_value","afact","afact_geocorr","afact_reverse"
"30165","Rome, GA","01019","Cherokee AL",51,0.0012159359130248194,0.0012,0.002042369148211926
"35004","Moody, AL","01115","St. Clair AL",11477,1,1,0.12597828831103255
…
```
- **`state=01`** keeps the pieces located in Alabama. That's why Rome, GA appears: 51 of its residents live in Cherokee County, AL.
- **Parquet** is smaller and typed: add `&format=parquet`, which gave 27 KB for this slice.
- **Unassigned rows** have an empty GEOID and a name like `[not in any ZCTA]`.

## 5. Caching

Responses carry an `ETag`, which changes only when the data is rebuilt. Send it back and an unchanged response costs nothing:
```bash
curl -sI http://localhost:8000/api/v1/geographies | grep -i etag      # ETag: "1791013531"
curl -s -o /dev/null -w "%{http_code}\n" -H 'If-None-Match: "1791013531"' http://localhost:8000/api/v1/geographies
# 304
```
Responses over 1 KB are gzip-compressed when the client asks (`Accept-Encoding: gzip`).

## 6. Errors

Every error is [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem JSON with a stable `code`. Branch on `code`, never on `detail`.

```bash
curl "http://localhost:8000/api/v1/crosswalk/County/ZCTA?ids=1001"
```
```json
{"type":"/errors#INVALID_GEOID","title":"Malformed GEOID","status":422,"code":"INVALID_GEOID",
 "detail":"1 ID is not a valid County GEOID (expected 5 digits).",
 "instance":"/api/v1/crosswalk/County/ZCTA","invalid_ids":["1001"]}
```
```bash
curl "http://localhost:8000/api/v1/crosswalk/ZCTA/CBSA/export?state=01"
```
```json
{"type":"/errors#STATE_FILTER_UNSUPPORTED","title":"State filter not supported for this pair","status":400,
 "code":"STATE_FILTER_UNSUPPORTED","detail":"State filter not supported for ZCTA -> CBSA.",
 "instance":"/api/v1/crosswalk/ZCTA/CBSA/export"}
```
An unknown geography or weight gives `VALIDATION_ERROR`, and `errors` names the parameter and the allowed values:
```json
{"code":"VALIDATION_ERROR","detail":"1 parameter is invalid.",
 "errors":[{"param":"path.source","message":"Input should be 'CensusBlockGroup', 'CensusTract', 'ZCTA', …"}]}
```

| Code | HTTP | Typical cause |
|---|---|---|
| `VALIDATION_ERROR` | 422 | Unknown geography/weight/format, missing parameter |
| `INVALID_GEOID` | 422 | Wrong digit count for the source geography (often a dropped leading zero) |
| `EMPTY_IDS` / `TOO_MANY_IDS` | 400 | No IDs / more than 1,000 on GET (use POST) |
| `SAME_GEOGRAPHY` | 400 | Source and target are the same |
| `STATE_FILTER_UNSUPPORTED` | 400 | `state` on a pair where neither side has a state code |
| `PAIR_NOT_AVAILABLE` | 404 | That crosswalk isn't loaded |
| `NOT_FOUND` / `METHOD_NOT_ALLOWED` | 404 / 405 | Wrong URL / wrong HTTP method |
| `INTERNAL_ERROR` | 500 | Unexpected; safe to retry |

## 7. From code

### Python (`httpx`)
```python
import httpx

api = httpx.Client(base_url="http://localhost:8000/api/v1", timeout=60)

def crosswalk(source, target, ids, weight="Population"):
    r = api.post(f"/crosswalk/{source}/{target}", json={"ids": ids, "weight": weight})
    if r.is_error:
        problem = r.json()                       # RFC 9457
        raise ValueError(f"{problem['code']}: {problem['detail']}")
    return r.json()["rows"]

for row in crosswalk("ZCTA", "County", ["60614", "36003"]):
    print(row["source_geoid"], "->", row["target_name"], f"{row['afact']:.1%}")
# 36003 -> Autauga AL 100.0%
# 60614 -> Cook IL 100.0%
```

### pandas: roll a ZIP-level table up to counties
```python
import pandas as pd

xw = pd.read_csv("http://localhost:8000/api/v1/crosswalk/ZCTA/County/export?state=01",
                 dtype={"source_geoid": str, "target_geoid": str})     # keep leading zeros!
zips = pd.DataFrame({"zcta": ["36003", "36067"], "population": [1000, 500]})
county = (zips.merge(xw, left_on="zcta", right_on="source_geoid")
              .assign(value=lambda d: d.population * d.afact)
              .groupby(["target_geoid", "target_name"], as_index=False)["value"].sum())
print(county)   # 01001  Autauga AL  1500.0   (same as POST /apportion with method=sum)
```

### JavaScript (`fetch`, browser or Node 18+)
```js
const API = "http://localhost:8000/api/v1";
const res = await fetch(`${API}/crosswalk/ZCTA/County?ids=60614`);
const body = await res.json();
if (!res.ok) throw new Error(`${body.code}: ${body.detail}`);     // RFC 9457
console.log(body.rows.map((r) => `${r.target_name} ${(r.afact * 100).toFixed(1)}%`));
// [ 'Cook IL 100.0%' ]
```

For a browser app on another origin, start the API with `CROSSWALK_CORS_ORIGINS=http://localhost:5173` (comma-separated).
