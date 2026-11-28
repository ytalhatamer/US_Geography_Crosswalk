"""The API reference: /reference page, OpenAPI content, and that its examples actually work."""
import pytest

from backend.docs import GEOID_EXAMPLES, SCALAR_VERSION
from backend.errors import ERRORS, PROBLEM_JSON
from pipeline.registry import GEOGRAPHIES


@pytest.fixture(scope="module")
def spec(client):
    return client.get("/openapi.json").json()


def operations(spec):
    for path, methods in spec["paths"].items():
        for method, op in methods.items():
            yield path, method, op


def test_reference_page_loads_pinned_scalar(client):
    r = client.get("/reference")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert f"@scalar/api-reference@{SCALAR_VERSION}/" in r.text
    assert "url: '/openapi.json'" in r.text


def test_swagger_and_redoc_still_available(client):
    assert client.get("/docs").status_code == 200
    assert client.get("/redoc").status_code == 200


def test_guide_covers_quickstart_geoids_and_errors(spec):
    text = spec["info"]["description"]
    for heading in ("## Quickstart", "## GEOIDs", "## Key fields", "## Errors", "## Caching"):
        assert heading in text
    assert "County and ZCTA codes look the same" in text
    for code in ERRORS:
        assert f"`{code}`" in text
    for geo in GEOGRAPHIES:
        assert f"`{geo.token}` | `{GEOID_EXAMPLES[geo.token][0]}` ({geo.geoid_length})" in text


def test_geoid_examples_have_the_right_length():
    for geo in GEOGRAPHIES:
        assert len(GEOID_EXAMPLES[geo.token][0]) == geo.geoid_length, geo.token


def test_every_operation_is_documented(spec):
    tags = {t["name"] for t in spec["tags"]}
    for path, method, op in operations(spec):
        assert op.get("summary") and op.get("description"), (method, path)
        assert set(op["tags"]) <= tags, (method, path)


def test_every_operation_documents_its_errors(spec):
    for path, method, op in operations(spec):
        responses = op["responses"]
        for status in ("422", "500"):
            assert status in responses, (method, path, status)
        for status, resp in responses.items():
            if status.startswith(("4", "5")):
                examples = resp["content"][PROBLEM_JSON]["examples"]
                assert all(e["value"]["code"] in ERRORS for e in examples.values())


def test_documented_error_codes_match_behaviour(spec):
    lookup = spec["paths"]["/api/v1/crosswalk/{source}/{target}"]["get"]["responses"]
    assert set(lookup["400"]["content"][PROBLEM_JSON]["examples"]) == {
        "EMPTY_IDS", "TOO_MANY_IDS", "SAME_GEOGRAPHY"}
    assert set(lookup["404"]["content"][PROBLEM_JSON]["examples"]) == {"PAIR_NOT_AVAILABLE"}
    assert set(lookup["422"]["content"][PROBLEM_JSON]["examples"]) == {
        "INVALID_GEOID", "VALIDATION_ERROR"}
    export = spec["paths"]["/api/v1/crosswalk/{source}/{target}/export"]["get"]["responses"]
    assert "STATE_FILTER_UNSUPPORTED" in export["400"]["content"][PROBLEM_JSON]["examples"]


def test_body_examples_are_valid_requests(client, spec):
    """Every request-body example in the docs must pass validation (it may still 404 on the
    small test store, which lacks most pairs)."""
    checked = 0
    for path, method, op in operations(spec):
        content = op.get("requestBody", {}).get("content", {}).get("application/json", {})
        for name, example in content.get("examples", {}).items():
            url = path.replace("{source}", "CensusTract").replace("{target}", "ZCTA")
            r = client.post(url, json=example["value"])
            assert r.status_code in (200, 404), (path, name, r.text)
            if r.status_code == 404:
                assert r.json()["code"] == "PAIR_NOT_AVAILABLE"
            checked += 1
    assert checked >= 5
