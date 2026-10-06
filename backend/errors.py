"""Error catalog and RFC 9457 problem-details responses.

Every error the API returns is `application/problem+json`:

    {"type": "/errors#PAIR_NOT_AVAILABLE", "title": "Crosswalk not available", "status": 404,
     "code": "PAIR_NOT_AVAILABLE", "detail": "No LandArea crosswalk for ZCTA -> CBSA.",
     "instance": "/api/v1/crosswalk/ZCTA/CBSA"}

`code` is stable and meant for programs; `title`/`detail` are for humans. The catalog below is
the single source of truth for the handlers, the OpenAPI spec and the /errors page.
"""
from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("crosswalk.api")
PROBLEM_JSON = "application/problem+json"


@dataclass(frozen=True)
class ErrorSpec:
    code: str
    status: int
    title: str
    description: str   # when it happens and how to fix it (shown in docs)
    example: str       # example `detail`


ERRORS: dict[str, ErrorSpec] = {e.code: e for e in (
    ErrorSpec("VALIDATION_ERROR", 422, "Request validation failed",
              "A path, query or body parameter is missing or has the wrong type or value, e.g. an "
              "unknown geography, weight or format. `errors` lists each problem with its parameter.",
              "1 parameter is invalid."),
    ErrorSpec("INVALID_GEOID", 422, "Malformed GEOID",
              "An ID does not have the digit count of the geography in the URL (e.g. an 11-digit "
              "tract GEOID sent as a County). Counties and ZCTAs are both 5 digits, so a ZCTA sent "
              "as a County is well-formed: use GET /api/v1/geoids/{geoid} to check which "
              "geographies a code belongs to. `invalid_ids` lists up to 20 offending IDs.",
              "2 IDs are not valid County GEOIDs (expected 5 digits)."),
    ErrorSpec("EMPTY_IDS", 400, "No IDs given",
              "The `ids` query parameter is empty.",
              "Pass at least one source GEOID in `ids`."),
    ErrorSpec("TOO_MANY_IDS", 400, "Too many IDs for a GET request",
              "GET lookups accept up to 1,000 IDs. Use POST /api/v1/crosswalk/{source}/{target} "
              "for up to 50,000.",
              "1500 IDs given; GET accepts at most 1000."),
    ErrorSpec("SAME_GEOGRAPHY", 400, "Source and target are the same",
              "A crosswalk needs two different geographies.",
              "Source and target are both ZCTA."),
    ErrorSpec("STATE_FILTER_UNSUPPORTED", 400, "State filter not supported for this pair",
              "Neither geography in the pair encodes a state (ZCTA, CBSA), so `state` cannot be "
              "applied. Export the whole pair instead.",
              "State filter not supported for ZCTA -> CBSA."),
    ErrorSpec("PAIR_NOT_AVAILABLE", 404, "Crosswalk not available",
              "No crosswalk is loaded for this source, target and weight. GET /api/v1/geographies "
              "reports how many pairs are loaded.",
              "No LandArea crosswalk for ZCTA -> CBSA."),
    ErrorSpec("NOT_FOUND", 404, "Not found",
              "The URL does not match any endpoint.",
              "No endpoint at /api/v1/crosswalks."),
    ErrorSpec("METHOD_NOT_ALLOWED", 405, "Method not allowed",
              "The endpoint exists but not for this HTTP method (e.g. GET /api/v1/apportion).",
              "GET is not allowed for /api/v1/apportion."),
    ErrorSpec("INTERNAL_ERROR", 500, "Internal server error",
              "An unexpected error. The response never contains internal details; the server log "
              "has them. Retrying is safe: all endpoints are read-only.",
              "An unexpected error occurred."),
)}


class ParamError(BaseModel):
    param: str = Field(examples=["query.weight"])
    message: str = Field(examples=["Input should be 'Population', 'LandArea' or 'HousingUnits'"])


class Problem(BaseModel):
    """RFC 9457 problem details."""
    type: str = Field(examples=["/errors#PAIR_NOT_AVAILABLE"],
                      description="Link to this error's documentation")
    title: str = Field(examples=["Crosswalk not available"])
    status: int = Field(examples=[404])
    code: str = Field(examples=["PAIR_NOT_AVAILABLE"], description="Stable machine-readable code")
    detail: str = Field(examples=["No LandArea crosswalk for ZCTA -> CBSA."])
    instance: str = Field(examples=["/api/v1/crosswalk/ZCTA/CBSA"], description="Request path")
    errors: list[ParamError] | None = Field(None, description="VALIDATION_ERROR only")
    invalid_ids: list[str] | None = Field(None, description="INVALID_GEOID only")


class ApiError(Exception):
    def __init__(self, code: str, detail: str, **extra: Any):
        super().__init__(detail)
        self.spec = ERRORS[code]
        self.detail = detail
        self.extra = extra


def problem(request: Request, code: str, detail: str, **extra: Any) -> JSONResponse:
    spec = ERRORS[code]
    body = {"type": f"/errors#{code}", "title": spec.title, "status": spec.status, "code": code,
            "detail": detail, "instance": request.url.path, **extra}
    return JSONResponse(body, status_code=spec.status, media_type=PROBLEM_JSON)


def error_responses(*codes: str) -> dict[int | str, dict]:
    """OpenAPI `responses` for a route, with one named example per error code."""
    by_status: dict[int, list[ErrorSpec]] = {}
    for code in codes + ("VALIDATION_ERROR", "INTERNAL_ERROR"):
        spec = ERRORS[code]
        if spec not in by_status.setdefault(spec.status, []):
            by_status[spec.status].append(spec)
    return {
        status: {
            "model": Problem,
            "description": " / ".join(s.title for s in specs),
            "content": {PROBLEM_JSON: {"examples": {
                s.code: {"summary": s.title, "value": {
                    "type": f"/errors#{s.code}", "title": s.title, "status": s.status,
                    "code": s.code, "detail": s.example, "instance": "/api/v1/..."}}
                for s in specs}}},
        }
        for status, specs in by_status.items()
    }


def errors_markdown() -> str:
    rows = "\n".join(f"| `{e.code}` | {e.status} | **{e.title}.** {e.description} |"
                     for e in ERRORS.values())
    return "| Code | HTTP | Meaning |\n|---|---|---|\n" + rows


def _inline_code(text: str) -> str:
    """Escape, then render Markdown `code` spans (descriptions are shared with the reference)."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(text))


def errors_page() -> HTMLResponse:
    rows = "\n".join(
        f'<tr id="{e.code}"><td><a href="#{e.code}"><code>{e.code}</code></a></td>'
        f"<td>{e.status}</td><td><strong>{html.escape(e.title)}</strong><br>"
        f"{_inline_code(e.description)}<br><span class=ex>Example detail: "
        f"{_inline_code(e.example)}</span></td></tr>"
        for e in ERRORS.values())
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Error codes · US Geography Crosswalk API</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<style>
:root{{color-scheme:light dark}}
body{{font:15px/1.55 system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #8884;padding:.6rem;
text-align:left;vertical-align:top}}tr:target{{background:#ffd70033}}code{{font-size:.9em}}
.ex{{opacity:.75;font-size:.9em}}pre{{background:#8881;padding:1rem;overflow-x:auto}}
.wrap{{overflow-x:auto}}
</style></head><body>
<p><a href="/reference">← API reference</a></p>
<h1>Error codes</h1>
<p>Errors are returned as <a href="https://www.rfc-editor.org/rfc/rfc9457">RFC 9457</a> problem
details (<code>application/problem+json</code>). Branch on <code>code</code>, not on
<code>title</code> or <code>detail</code>, which may be reworded.</p>
<pre>{{
  "type": "/errors#PAIR_NOT_AVAILABLE",
  "title": "Crosswalk not available",
  "status": 404,
  "code": "PAIR_NOT_AVAILABLE",
  "detail": "No LandArea crosswalk for ZCTA -> CBSA.",
  "instance": "/api/v1/crosswalk/ZCTA/CBSA"
}}</pre>
<div class=wrap><table><thead><tr><th>Code</th><th>HTTP</th><th>Meaning</th></tr></thead><tbody>
{rows}
</tbody></table></div></body></html>""")


def _param(loc: tuple) -> str:
    return ".".join(str(p) for p in loc)


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError):
        return problem(request, exc.spec.code, exc.detail, **exc.extra)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        errors = [{"param": _param(e["loc"]), "message": e["msg"]} for e in exc.errors()]
        noun = "parameter is" if len(errors) == 1 else "parameters are"
        return problem(request, "VALIDATION_ERROR", f"{len(errors)} {noun} invalid.", errors=errors)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 405:
            return problem(request, "METHOD_NOT_ALLOWED",
                           f"{request.method} is not allowed for {request.url.path}.")
        if exc.status_code == 404:
            return problem(request, "NOT_FOUND", f"No endpoint at {request.url.path}.")
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return problem(request, "INTERNAL_ERROR", ERRORS["INTERNAL_ERROR"].example)
