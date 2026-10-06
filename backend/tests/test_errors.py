"""Every error code in the catalog is reachable and returned as RFC 9457 problem details."""
import pytest
from fastapi.testclient import TestClient

from backend.errors import ERRORS, PROBLEM_JSON
from backend.services import crosswalk_service

T1 = "01001020100"

# One request per error code. (method, url, params-or-json)
TRIGGERS = {
    "VALIDATION_ERROR": ("GET", "/api/v1/crosswalk/CensusTract/ZCTA", {"ids": T1, "weight": "Income"}),
    "INVALID_GEOID": ("GET", "/api/v1/crosswalk/County/CensusTract", {"ids": f"01001,{T1},1001"}),
    "EMPTY_IDS": ("GET", "/api/v1/crosswalk/CensusTract/ZCTA", {"ids": " , "}),
    "TOO_MANY_IDS": ("GET", "/api/v1/crosswalk/CensusTract/ZCTA",
                     {"ids": ",".join(f"{i:011d}" for i in range(1001))}),
    "SAME_GEOGRAPHY": ("GET", "/api/v1/crosswalk/ZCTA/ZCTA", {"ids": "36067"}),
    "STATE_FILTER_UNSUPPORTED": None,  # needs a ZCTA -> CBSA pair; see test_export.py
    "PAIR_NOT_AVAILABLE": ("GET", "/api/v1/crosswalk/ZCTA/CBSA", {"ids": "36067"}),
    "NOT_FOUND": ("GET", "/api/v1/crosswalks", {}),
    "METHOD_NOT_ALLOWED": ("GET", "/api/v1/apportion", {}),
    "INTERNAL_ERROR": None,  # see test_internal_error_hides_details
}


def call(client, method, url, payload):
    if method == "GET":
        return client.get(url, params=payload)
    return client.post(url, json=payload)


def assert_problem(r, code):
    spec = ERRORS[code]
    assert r.status_code == spec.status, r.text
    assert r.headers["content-type"].startswith(PROBLEM_JSON)
    body = r.json()
    assert body["code"] == code
    assert body["type"] == f"/errors#{code}"
    assert body["title"] == spec.title and body["status"] == spec.status
    assert body["detail"] and body["instance"].startswith("/")
    return body


def test_every_catalog_code_has_a_trigger():
    assert set(TRIGGERS) == set(ERRORS)


@pytest.mark.parametrize("code", [c for c, t in TRIGGERS.items() if t])
def test_error_code(client, code):
    assert_problem(call(client, *TRIGGERS[code]), code)


def test_validation_error_lists_each_parameter(client):
    r = client.get("/api/v1/crosswalk/Nation/ZCTA", params={"weight": "Income"})
    body = assert_problem(r, "VALIDATION_ERROR")
    params = {e["param"] for e in body["errors"]}
    assert {"path.source", "query.weight", "query.ids"} <= params
    assert body["detail"] == f"{len(body['errors'])} parameters are invalid."


def test_validation_error_in_body(client):
    r = client.post("/api/v1/apportion", json={"source": "CensusTract", "target": "ZCTA",
                                               "values": {}, "method": "median"})
    body = assert_problem(r, "VALIDATION_ERROR")
    assert {"body.values", "body.method"} <= {e["param"] for e in body["errors"]}


def test_invalid_geoid_reports_offending_ids(client):
    body = assert_problem(call(client, *TRIGGERS["INVALID_GEOID"]), "INVALID_GEOID")
    assert body["invalid_ids"] == [T1, "1001"]
    assert body["detail"] == "2 IDs are not valid County GEOIDs (expected 5 digits)."


def test_invalid_geoid_lists_at_most_20(client):
    ids = [f"{i:04d}" for i in range(30)]
    body = assert_problem(client.post("/api/v1/crosswalk/County/CensusTract", json={"ids": ids}),
                          "INVALID_GEOID")
    assert len(body["invalid_ids"]) == 20 and body["detail"].startswith("30 IDs")


def test_invalid_geoid_in_apportion(client):
    body = assert_problem(client.post("/api/v1/apportion", json={
        "source": "CensusTract", "target": "ZCTA", "values": {"bogus": 1}}), "INVALID_GEOID")
    assert body["invalid_ids"] == ["bogus"]


def test_too_many_ids_points_to_post(client):
    body = assert_problem(call(client, *TRIGGERS["TOO_MANY_IDS"]), "TOO_MANY_IDS")
    assert "POST /api/v1/crosswalk/CensusTract/ZCTA" in body["detail"]


def test_post_lookup_limit(client):
    r = client.post("/api/v1/crosswalk/CensusTract/ZCTA", json={"ids": [T1] * 50_001})
    assert_problem(r, "VALIDATION_ERROR")


def test_apportion_errors(client):
    assert_problem(client.post("/api/v1/apportion", json={
        "source": "ZCTA", "target": "ZCTA", "values": {"36067": 1}}), "SAME_GEOGRAPHY")
    assert_problem(client.post("/api/v1/apportion", json={
        "source": "ZCTA", "target": "CBSA", "values": {"36067": 1}}), "PAIR_NOT_AVAILABLE")


def test_internal_error_hides_details(client, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("secret path /var/db/password")
    monkeypatch.setattr(crosswalk_service, "lookup", boom)
    # No `with`: entering would rerun the lifespan and close the shared store on exit.
    r = TestClient(client.app, raise_server_exceptions=False).get(
        "/api/v1/crosswalk/CensusTract/ZCTA", params={"ids": T1})
    body = assert_problem(r, "INTERNAL_ERROR")
    assert "secret" not in r.text and body["detail"] == "An unexpected error occurred."


def test_errors_are_not_cached(client):
    r = call(client, *TRIGGERS["PAIR_NOT_AVAILABLE"])
    assert "ETag" not in r.headers and "Cache-Control" not in r.headers


def test_errors_page_documents_every_code(client):
    r = client.get("/errors")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    for code, spec in ERRORS.items():
        assert f'id="{code}"' in r.text and spec.title in r.text
    assert "`" not in r.text.split("<table>")[1]  # Markdown code spans are rendered
