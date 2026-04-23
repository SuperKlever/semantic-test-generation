import os
import json
from pathlib import Path

import schemathesis
from hypothesis import settings

PROJECT_NAME = "MyCalculator"
BASE_URL = os.getenv("API_BASE_URL", "http://127.0.0.1:5000")
SCHEMA_URL = f"{BASE_URL.rstrip('/')}/openapi.json"
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "project_docs" / "api_specification.yaml"

# Required markers for the test harness
SEMANTIC_TRACE_PATH = Path(__file__).resolve()
def _execute_case(case, request):
    """Execute a Schemathesis case with the provided request overrides."""
    case = _apply_request_override(case, request)
    return case.call(base_url=BASE_URL)


def _load_schema(uri: str):
    try:
        return schemathesis.from_path(str(SCHEMA_PATH))
    except Exception:
        return schemathesis.from_uri(uri)


def _json_or_none(response):
    try:
        return response.json()
    except Exception:
        return None


def _apply_request_override(case, request):
    # Path parameters
    path_params = request.get("path_parameters", {})
    if path_params:
        case.path_parameters = path_params

    # Query parameters
    query = request.get("query", {})
    if query:
        case.query = query

    # Headers
    headers = request.get("headers", {})
    if headers:
        case.headers = headers

    # Cookies
    cookies = request.get("cookies", {})
    if cookies:
        case.cookies = cookies

    # Body
    body = request.get("body")
    if body is not None:
        if isinstance(body, dict):
            case.body = body
            case.media_type = "application/json"
        else:
            # raw payload (e.g., malformed JSON or non‑JSON)
            case.body = str(body)
    return case


# Load schema (fallback to local file if remote unavailable)
schema = _load_schema(SCHEMA_URL)


@schema.parametrize()
def test_contract_smoke(case):
    response = case.call(base_url=BASE_URL)
    assert 100 <= response.status_code < 600


@schema.parametrize(method="POST", endpoint="/calculator")
def test_T01_simple_addition(case):
    request = {
        "path_parameters": {},
        "query": {},
        "headers": {"Content-Type": "application/json"},
        "cookies": {},
        "body": {"expression": "1 + 2"},
    }
    response = _execute_case(case, request)
    content_type = response.headers.get("content-type", "").lower()
    data = _json_or_none(response) if "json" in content_type else None
    assert response.status_code == 200
    assert content_type == "application/json"
    assert isinstance(data.get("result"), str)
    assert data["result"] == "3"


@schema.parametrize(method="POST", endpoint="/calculator")
def test_T02_missing_expression_field(case):
    request = {
        "path_parameters": {},
        "query": {},
        "headers": {"Content-Type": "application/json"},
        "cookies": {},
        "body": {},
    }
    response = _execute_case(case, request)
    content_type = response.headers.get("content-type", "").lower()
    data = _json_or_none(response) if "json" in content_type else None
    assert "result" not in data


@schema.parametrize(method="POST", endpoint="/calculator")
def test_T03_malformed_json_payload(case):
    request = {
        "path_parameters": {},
        "query": {},
        "headers": {"Content-Type": "application/json"},
        "cookies": {},
        "body": "{ expression: 1+2 }",
    }
    response = _execute_case(case, request)
    content_type = response.headers.get("content-type", "").lower()
    data = _json_or_none(response) if "json" in content_type else None
    assert "result" not in data


@schema.parametrize(method="POST", endpoint="/calculator")
def test_T04_unsupported_operator(case):
    request = {
        "path_parameters": {},
        "query": {},
        "headers": {"Content-Type": "application/json"},
        "cookies": {},
        "body": {"expression": "2 ^ 3"},
    }
    response = _execute_case(case, request)
    content_type = response.headers.get("content-type", "").lower()
    data = _json_or_none(response) if "json" in content_type else None
    assert response.status_code == 400
    assert "result" not in data


@schema.parametrize(method="POST", endpoint="/calculator")
def test_T06_unsupported_media_type(case):
    request = {
        "path_parameters": {},
        "query": {},
        "headers": {"Content-Type": "text/plain"},
        "cookies": {},
        "body": "expression=1+2",
    }
    response = _execute_case(case, request)
    content_type = response.headers.get("content-type", "").lower()
    data = _json_or_none(response) if "json" in content_type else None
    assert response.status_code in (415, 400)


@schema.parametrize(method="POST", endpoint="/calculator")
def test_T07_code_injection_attempt(case):
    request = {
        "path_parameters": {},
        "query": {},
        "headers": {"Content-Type": "application/json"},
        "cookies": {},
        "body": {"expression": "__import__('os').system('rm -rf /')"},
    }
    response = _execute_case(case, request)
    content_type = response.headers.get("content-type", "").lower()
    data = _json_or_none(response) if "json" in content_type else None
    assert response.status_code == 400
    assert "result" not in data


@schema.parametrize(method="POST", endpoint="/calculator")
def test_T08_large_integer_arbitrary_precision(case):
    request = {
        "path_parameters": {},
        "query": {},
        "headers": {"Content-Type": "application/json"},
        "cookies": {},
        "body": {"expression": "999999999999999999 * 999999999999999999"},
    }
    response = _execute_case(case, request)
    content_type = response.headers.get("content-type", "").lower()
    data = _json_or_none(response) if "json" in content_type else None
    assert response.status_code == 200
    assert isinstance(data.get("result"), str)
    assert int(data["result"]) == 999999999999999999 * 999999999999999999


@schema.parametrize(method="POST", endpoint="/calculator")
def test_T09_unary_minus_handling(case):
    request = {
        "path_parameters": {},
        "query": {},
        "headers": {"Content-Type": "application/json"},
        "cookies": {},
        "body": {"expression": "-5 + 3"},
    }
    response = _execute_case(case, request)
    content_type = response.headers.get("content-type", "").lower()
    data = _json_or_none(response) if "json" in content_type else None
    assert response.status_code == 200
    assert data["result"] == "-2"
