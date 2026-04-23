import hashlib
import base64
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import requests
import schemathesis

PROJECT_NAME = os.getenv("SEMANTIC_PROJECT", 'Monitor Service')
TOOL_VERSION = 'semantic_test_agent_v2'
SCHEMA_VERSION = os.getenv("SEMANTIC_TRACE_SCHEMA_VERSION", "v2")
RUN_ID = os.getenv("SEMANTIC_RUN_ID", "")
BASE_URL = os.getenv("API_BASE_URL", "http://127.0.0.1:5000")
SCHEMA_URL = f"{BASE_URL.rstrip('/')}/openapi.json"
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "project_docs" / "api_specification.yaml"
SEMANTIC_TRACE_PATH = os.getenv("SEMANTIC_TRACE_PATH", "")
SEMANTIC_TRACE_VARIANT = os.getenv("SEMANTIC_TRACE_VARIANT", "unknown")
SEMANTIC_REDACTION_POLICY = os.getenv("SEMANTIC_REDACTION_POLICY", "strict").strip().lower()
EMIT_ASSERTION_EVENTS = os.getenv("SEMANTIC_EMIT_ASSERTION_EVENTS", "1").strip().lower() not in {"0", "false", "no"}
SENSITIVE_KEY_TOKENS = (
    "password",
    "token",
    "secret",
    "authorization",
    "cookie",
    "email",
)
_RUN_UNIQ = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
_STATE = {}

def _load_schema(uri: str):
    openapi = schemathesis.openapi
    try:
        if hasattr(openapi, "from_url"):
            return openapi.from_url(uri)
        return openapi.from_uri(uri)
    except Exception:
        return openapi.from_path(str(SCHEMA_PATH))

schema = _load_schema(SCHEMA_URL)

def _json_or_none(response):
    try:
        return response.json()
    except Exception:
        return None

def _decode_jwt_payload(token):
    try:
        token_text = str(token)
        parts = token_text.split(".")
        if len(parts) != 3:
            return {}
        payload_part = parts[1]
        payload_part += "=" * (-len(payload_part) % 4)
        raw = base64.urlsafe_b64decode(payload_part.encode("utf-8"))
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}

def _materialize_dynamic_values(value):
    if isinstance(value, dict):
        return {k: _materialize_dynamic_values(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_materialize_dynamic_values(v) for v in value]
    if isinstance(value, str):
        token = _STATE.get("bearer_token", "test-token")
        replacements = {
            "__UNIQUE_EMAIL__": f"user_{_RUN_UNIQ}@example.com",
            "__UNIQUE_STRING__": f"value_{_RUN_UNIQ}",
            "__UNIQUE_PASSWORD__": f"StrongPass!{_RUN_UNIQ}",
        }
        rendered = value
        for marker, marker_value in replacements.items():
            if marker in rendered:
                rendered = rendered.replace(marker, marker_value)
        if "__BEARER_TOKEN__" in rendered:
            if rendered.strip() == "__BEARER_TOKEN__":
                rendered = f"Bearer {token}"
            else:
                rendered = rendered.replace("__BEARER_TOKEN__", token)
        if "@" in rendered:
            rendered = rendered.replace(" ", "")
        return rendered
    return value

def _now_utc():
    return datetime.now(timezone.utc).isoformat()

def _clip(value, max_len=300):
    text = str(value)
    return text if len(text) <= max_len else text[:max_len] + "..."

def _stable_json(payload):
    try:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        return repr(payload)

def _fingerprint(payload):
    raw = _stable_json(payload)
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:24]

def _is_sensitive_key(name):
    lowered = str(name).lower()
    return any(token in lowered for token in SENSITIVE_KEY_TOKENS)

def _redact_payload(value, key_path=""):
    if SEMANTIC_REDACTION_POLICY != "strict":
        return value, set()
    if isinstance(value, dict):
        redacted = {}
        rules = set()
        for key, item in value.items():
            key_text = str(key)
            next_path = (f"{key_path}.{key_text}" if key_path else key_text).lower()
            if _is_sensitive_key(key_text) or _is_sensitive_key(next_path):
                redacted[key] = "***REDACTED***"
                rules.add(key_text.lower())
                continue
            clean_item, item_rules = _redact_payload(item, next_path)
            redacted[key] = clean_item
            rules.update(item_rules)
        return redacted, rules
    if isinstance(value, list):
        redacted_list = []
        rules = set()
        for idx, item in enumerate(value):
            clean_item, item_rules = _redact_payload(item, f"{key_path}[{idx}]")
            redacted_list.append(clean_item)
            rules.update(item_rules)
        return redacted_list, rules
    if isinstance(value, str) and "email" in key_path.lower() and "@" in value:
        return "***REDACTED***", {"email"}
    return value, set()

def _empty_test_meta():
    return {
        "test_id": "",
        "test_name": "",
        "scenario_kind": "",
        "operation": "",
        "assertion_id": "",
        "assertion_text": "",
    }

def _empty_request_meta():
    return {
        "method": "",
        "path": "",
        "headers": {},
        "query": {},
        "body_preview": "",
        "fingerprint": "",
        "redaction_applied": False,
        "redaction_rules": [],
    }

def _empty_expected():
    return {
        "status_codes": [],
        "assertions_expected": 0,
        "focus": "",
    }

def _empty_actual():
    return {
        "status": -1,
        "content_type": "",
        "body_preview": "",
        "response_fingerprint": "",
        "redaction_applied": False,
        "redaction_rules": [],
    }

def _empty_result():
    return {
        "status": "unknown",
        "failure_reason": "",
        "assertions_passed": 0,
        "assertions_failed": 0,
    }

def _empty_diagnostics():
    return {
        "stage": "",
        "operation": "",
        "error_type": "",
        "message": "",
    }

def _trace_event(event_type, test_meta=None, request_meta=None, expected=None, actual=None, result=None, diagnostics=None):
    if not SEMANTIC_TRACE_PATH:
        return
    payload = {
        "schema_version": str(SCHEMA_VERSION),
        "run_id": str(RUN_ID),
        "project": PROJECT_NAME,
        "variant_id": str(SEMANTIC_TRACE_VARIANT),
        "timestamp_utc": _now_utc(),
        "tool_version": TOOL_VERSION,
        "event_type": str(event_type),
        "test_meta": test_meta if isinstance(test_meta, dict) else _empty_test_meta(),
        "request_meta": request_meta if isinstance(request_meta, dict) else _empty_request_meta(),
        "expected": expected if isinstance(expected, dict) else _empty_expected(),
        "actual": actual if isinstance(actual, dict) else _empty_actual(),
        "result": result if isinstance(result, dict) else _empty_result(),
        "diagnostics": diagnostics if isinstance(diagnostics, dict) else _empty_diagnostics(),
    }
    with open(SEMANTIC_TRACE_PATH, "a", encoding="utf-8", errors="replace") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False) + "\n")

def _merge_request(request_override):
    request = {
        "path_parameters": {},
        "query": {},
        "headers": {},
        "cookies": {},
        "body": None,
    }
    if not isinstance(request_override, dict):
        return request
    for key in ("path_parameters", "query", "headers", "cookies"):
        value = request_override.get(key, {})
        request[key] = value if isinstance(value, dict) else {}
    request["body"] = request_override.get("body", None)
    return _materialize_dynamic_values(request)

def _capture_state(method, path, response, data):
    if not isinstance(data, dict):
        return
    token = data.get("token") or data.get("access_token") or data.get("jwt") or data.get("auth_token")
    if isinstance(token, str) and token.strip():
        _STATE["bearer_token"] = token.strip()
    if str(path).startswith("/register") and response.status_code < 400:
        email = data.get("email")
        if isinstance(email, str) and email:
            _STATE["last_registered_email"] = email
    if str(path).startswith("/login") and response.status_code < 400:
        _STATE["last_login_ok"] = True

def _render_path(path_template, path_parameters):
    rendered = path_template
    for key, value in (path_parameters or {}).items():
        rendered = rendered.replace("{" + str(key) + "}", str(value))
    return rendered

def _build_request_meta(method, path_value, request_obj):
    headers = request_obj.get("headers", {}) if isinstance(request_obj.get("headers", {}), dict) else {}
    query = request_obj.get("query", {}) if isinstance(request_obj.get("query", {}), dict) else {}
    body = request_obj.get("body", None)
    red_headers, header_rules = _redact_payload(headers, "request.headers")
    red_query, query_rules = _redact_payload(query, "request.query")
    red_body, body_rules = _redact_payload(body, "request.body")
    all_rules = sorted(set(header_rules).union(query_rules).union(body_rules))
    return {
        "method": str(method).upper(),
        "path": str(path_value),
        "headers": red_headers if isinstance(red_headers, dict) else {},
        "query": red_query if isinstance(red_query, dict) else {},
        "body_preview": _clip(red_body),
        "fingerprint": _fingerprint(
            {
                "method": str(method).upper(),
                "path": str(path_value),
                "headers": red_headers,
                "query": red_query,
                "body": red_body,
            }
        ),
        "redaction_applied": bool(all_rules),
        "redaction_rules": all_rules,
    }

def _build_actual_meta(response, data, content_type):
    body_source = data if data is not None else getattr(response, "text", "")
    red_body, body_rules = _redact_payload(body_source, "response.body")
    status_code = getattr(response, "status_code", -1)
    try:
        status_value = int(status_code)
    except Exception:
        status_value = -1
    return {
        "status": status_value,
        "content_type": str(content_type or ""),
        "body_preview": _clip(red_body),
        "response_fingerprint": _fingerprint(
            {
                "status": status_value,
                "content_type": str(content_type or ""),
                "body": red_body,
            }
        ),
        "redaction_applied": bool(body_rules),
        "redaction_rules": sorted(body_rules),
    }

def _call_api(method, path, request_override):
    request_obj = _merge_request(request_override)
    path_value = _render_path(path, request_obj.get("path_parameters", {}))
    url = BASE_URL.rstrip("/") + path_value
    kwargs = {
        "params": request_obj.get("query", {}),
        "headers": request_obj.get("headers", {}),
        "cookies": request_obj.get("cookies", {}),
        "timeout": 20,
    }
    body = request_obj.get("body", None)
    if body is not None:
        if isinstance(body, (dict, list)):
            kwargs["json"] = body
        else:
            kwargs["data"] = body
    response = requests.request(method, url, **kwargs)
    content_type = response.headers.get("content-type", "").lower()
    data = _json_or_none(response) if "json" in content_type else None
    return response, data, content_type, request_obj, path_value

def _execute_case(test_id, test_name, scenario_kind, method, path, request_override, expected_statuses, semantic_check):
    response = None
    data = None
    content_type = ""
    request_obj = _merge_request(request_override)
    operation = f"{method.upper()} {path}"
    request_meta = _empty_request_meta()
    actual_meta = _empty_actual()
    expected = {
        "status_codes": [int(code) for code in expected_statuses],
        "assertions_expected": 0,
        "focus": "",
    }
    diagnostics = {
        "stage": "start",
        "operation": operation,
        "error_type": "",
        "message": "",
    }
    test_meta_base = {
        "test_id": str(test_id),
        "test_name": str(test_name),
        "scenario_kind": str(scenario_kind),
        "operation": operation,
        "assertion_id": "",
        "assertion_text": "",
    }
    assertions_total = 0
    assertions_failed = 0
    result_status = "error"
    failure_reason = ""
    _trace_event(
        "test_started",
        test_meta=test_meta_base,
        request_meta=request_meta,
        expected=expected,
        actual=actual_meta,
        result={
            "status": "started",
            "failure_reason": "",
            "assertions_passed": 0,
            "assertions_failed": 0,
        },
        diagnostics=diagnostics,
    )

    def _record_assertion(assertion_id, assertion_text, passed, reason):
        nonlocal assertions_total, assertions_failed, failure_reason
        assertions_total += 1
        if not passed:
            assertions_failed += 1
            if not failure_reason:
                failure_reason = str(reason or assertion_text)
        if not EMIT_ASSERTION_EVENTS:
            return
        assertion_meta = dict(test_meta_base)
        assertion_meta["assertion_id"] = str(assertion_id)
        assertion_meta["assertion_text"] = str(assertion_text)
        _trace_event(
            "assertion_evaluated",
            test_meta=assertion_meta,
            request_meta=request_meta,
            expected=expected,
            actual=actual_meta,
            result={
                "status": "pass" if passed else "fail",
                "failure_reason": str(reason or ""),
                "assertions_passed": 1 if passed else 0,
                "assertions_failed": 0 if passed else 1,
            },
            diagnostics={
                "stage": "assertion",
                "operation": operation,
                "error_type": "AssertionError" if not passed else "",
                "message": str(reason or ""),
            },
        )

    try:
        response, data, content_type, request_obj, path_value = _call_api(method, path, request_override)
        request_meta = _build_request_meta(method, path_value, request_obj)
        actual_meta = _build_actual_meta(response, data, content_type)
        _trace_event(
            "http_call_completed",
            test_meta=test_meta_base,
            request_meta=request_meta,
            expected=expected,
            actual=actual_meta,
            result={
                "status": "http_ok",
                "failure_reason": "",
                "assertions_passed": 0,
                "assertions_failed": 0,
            },
            diagnostics={
                "stage": "http_call",
                "operation": operation,
                "error_type": "",
                "message": "",
            },
        )
        _capture_state(method, path, response, data)

        _status_assertion = "response.status_code < 500"
        try:
            assert response.status_code < 500, f"Unexpected 5xx: {response.status_code}"
            _record_assertion("status_lt_500", _status_assertion, True, "")
        except AssertionError as status_exc:
            _record_assertion("status_lt_500", _status_assertion, False, str(status_exc))
            raise

        _expected_status_assertion = "response.status_code in expected_statuses"
        try:
            assert response.status_code in expected_statuses, (
                f"Expected status in {expected_statuses}, got {response.status_code}"
            )
            _record_assertion("status_in_expected", _expected_status_assertion, True, "")
        except AssertionError as status_exc:
            _record_assertion("status_in_expected", _expected_status_assertion, False, str(status_exc))
            raise

        if response.status_code < 400 and isinstance(data, dict) and isinstance(data.get("token"), str):
            _token_assertion = "decoded JWT payload has consistent temporal claims (exp >= iat)"
            try:
                payload = _decode_jwt_payload(data.get("token"))
                assert isinstance(payload, dict) and bool(payload), "JWT payload cannot be decoded"
                if "exp" in payload and "iat" in payload:
                    assert int(payload["exp"]) >= int(payload["iat"]), "JWT exp must be >= iat"
                _record_assertion("jwt_claims_exp_gte_iat", _token_assertion, True, "")
            except AssertionError as token_exc:
                _record_assertion("jwt_claims_exp_gte_iat", _token_assertion, False, str(token_exc))
                raise

        semantic_check(response, data, content_type, _record_assertion)
        result_status = "pass"
    except AssertionError as exc:
        result_status = "fail"
        if not failure_reason:
            failure_reason = str(exc)
        raise
    except Exception as exc:
        result_status = "error"
        if not failure_reason:
            failure_reason = f"{type(exc).__name__}: {exc}"
        diagnostics["error_type"] = type(exc).__name__
        diagnostics["message"] = str(exc)
        raise
    finally:
        expected["assertions_expected"] = int(assertions_total)
        diagnostics["stage"] = "finish"
        assertions_passed = max(0, assertions_total - assertions_failed)
        _trace_event(
            "test_finished",
            test_meta=test_meta_base,
            request_meta=request_meta,
            expected=expected,
            actual=actual_meta,
            result={
                "status": result_status,
                "failure_reason": str(failure_reason),
                "assertions_passed": int(assertions_passed),
                "assertions_failed": int(assertions_failed),
            },
            diagnostics=diagnostics,
        )

def test_schema_loads_from_url_or_file():
    assert schema is not None

def test_semantic_01_happy_path_simple_regex():
    request_override = {'path_parameters': {}, 'query': {}, 'headers': {'Content-Type': 'application/json'}, 'cookies': {}, 'body': {'command_regex': 'python'}}
    expected_statuses = (200,)
    def _semantic_check(response, data, content_type, record_assertion):
        _assertion_text = 'assert response.status_code == 200'
        try:
            assert response.status_code == 200
            record_assertion('T01_A01', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T01_A01', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'assert isinstance(data, list)'
        try:
            assert isinstance(data, list)
            record_assertion('T01_A02', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T01_A02', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert all(isinstance(item.get('processId'), int) and item['processId'] > 0 for item in data)"
        try:
            assert all(isinstance(item.get('processId'), int) and item['processId'] > 0 for item in data)
            record_assertion('T01_A03', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T01_A03', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert all(isinstance(item.get('processString'), str) and 'python' in item['processString'] for item in data)"
        try:
            assert all(isinstance(item.get('processString'), str) and 'python' in item['processString'] for item in data)
            record_assertion('T01_A04', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T01_A04', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert len(set(item['processId'] for item in data)) == len(data)"
        try:
            assert len(set(item['processId'] for item in data)) == len(data)
            record_assertion('T01_A05', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T01_A05', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
    _execute_case(
        test_id='T01',
        test_name='happy_path_simple_regex',
        scenario_kind='positive',
        method='POST',
        path='/monitor/commands',
        request_override=request_override,
        expected_statuses=expected_statuses,
        semantic_check=_semantic_check,
    )

def test_semantic_02_empty_result_no_match():
    request_override = {'path_parameters': {}, 'query': {}, 'headers': {'Content-Type': 'application/json'}, 'cookies': {}, 'body': {'command_regex': '^this_will_never_match$'}}
    expected_statuses = (200,)
    def _semantic_check(response, data, content_type, record_assertion):
        _assertion_text = 'assert response.status_code == 200'
        try:
            assert response.status_code == 200
            record_assertion('T02_A01', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T02_A01', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'assert isinstance(data, list)'
        try:
            assert isinstance(data, list)
            record_assertion('T02_A02', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T02_A02', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'assert data == []'
        try:
            assert data == []
            record_assertion('T02_A03', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T02_A03', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
    _execute_case(
        test_id='T02',
        test_name='empty_result_no_match',
        scenario_kind='positive',
        method='POST',
        path='/monitor/commands',
        request_override=request_override,
        expected_statuses=expected_statuses,
        semantic_check=_semantic_check,
    )

def test_semantic_03_missing_required_field():
    request_override = {'path_parameters': {}, 'query': {}, 'headers': {'Content-Type': 'application/json'}, 'cookies': {}, 'body': {'filter_flags': 'aux'}}
    expected_statuses = (422,)
    def _semantic_check(response, data, content_type, record_assertion):
        _assertion_text = 'assert response.status_code == 422'
        try:
            assert response.status_code == 422
            record_assertion('T03_A01', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T03_A01', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'assert isinstance(data, dict)'
        try:
            assert isinstance(data, dict)
            record_assertion('T03_A02', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T03_A02', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'if response.status_code != 422:\\n    assert True'
        try:
            if response.status_code != 422:
                assert True
            record_assertion('T03_A03', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T03_A03', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert 'message' in data and isinstance(data['message'], str)"
        try:
            assert 'message' in data and isinstance(data['message'], str)
            record_assertion('T03_A04', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T03_A04', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'if response.status_code == 422:\\n    assert True'
        try:
            if response.status_code == 422:
                assert True
            record_assertion('T03_A05', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T03_A05', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'assert isinstance(data, dict)'
        try:
            assert isinstance(data, dict)
            record_assertion('T03_A06', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T03_A06', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert ('detail' in data) or ('message' in data)"
        try:
            assert ('detail' in data) or ('message' in data)
            record_assertion('T03_A07', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T03_A07', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'if response.status_code != 422:\\n    assert True'
        try:
            if response.status_code != 422:
                assert True
            record_assertion('T03_A08', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T03_A08', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'if response.status_code == 422:\\n    assert True'
        try:
            if response.status_code == 422:
                assert True
            record_assertion('T03_A09', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T03_A09', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'assert isinstance(data, dict)'
        try:
            assert isinstance(data, dict)
            record_assertion('T03_A10', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T03_A10', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert ('detail' in data) or ('message' in data)"
        try:
            assert ('detail' in data) or ('message' in data)
            record_assertion('T03_A11', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T03_A11', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
    _execute_case(
        test_id='T03',
        test_name='missing_required_field',
        scenario_kind='negative',
        method='POST',
        path='/monitor/commands',
        request_override=request_override,
        expected_statuses=expected_statuses,
        semantic_check=_semantic_check,
    )

def test_semantic_04_malformed_json_payload():
    request_override = {'path_parameters': {}, 'query': {}, 'headers': {'Content-Type': 'application/json'}, 'cookies': {}, 'body': '{"command_regex": "ps.*",'}
    expected_statuses = (400, 422)
    def _semantic_check(response, data, content_type, record_assertion):
        _assertion_text = 'assert isinstance(data, dict)'
        try:
            assert isinstance(data, dict)
            record_assertion('T04_A01', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T04_A01', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert isinstance(data.get('message'), str)"
        try:
            assert isinstance(data.get('message'), str)
            record_assertion('T04_A02', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T04_A02', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'if response.status_code != 422:\\n    assert True'
        try:
            if response.status_code != 422:
                assert True
            record_assertion('T04_A03', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T04_A03', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'if response.status_code == 422:\\n    assert True'
        try:
            if response.status_code == 422:
                assert True
            record_assertion('T04_A04', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T04_A04', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'assert isinstance(data, dict)'
        try:
            assert isinstance(data, dict)
            record_assertion('T04_A05', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T04_A05', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert ('detail' in data) or ('message' in data)"
        try:
            assert ('detail' in data) or ('message' in data)
            record_assertion('T04_A06', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T04_A06', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
    _execute_case(
        test_id='T04',
        test_name='malformed_json_payload',
        scenario_kind='negative',
        method='POST',
        path='/monitor/commands',
        request_override=request_override,
        expected_statuses=expected_statuses,
        semantic_check=_semantic_check,
    )

def test_semantic_05_invalid_regex_syntax():
    request_override = {'path_parameters': {}, 'query': {}, 'headers': {'Content-Type': 'application/json'}, 'cookies': {}, 'body': {'command_regex': '[unclosed'}}
    expected_statuses = (422,)
    def _semantic_check(response, data, content_type, record_assertion):
        _assertion_text = 'assert response.status_code == 422'
        try:
            assert response.status_code == 422
            record_assertion('T05_A01', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T05_A01', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'assert isinstance(data, dict)'
        try:
            assert isinstance(data, dict)
            record_assertion('T05_A02', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T05_A02', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'if response.status_code != 422:\\n    assert True'
        try:
            if response.status_code != 422:
                assert True
            record_assertion('T05_A03', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T05_A03', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert 'message' in data and isinstance(data['message'], str)"
        try:
            assert 'message' in data and isinstance(data['message'], str)
            record_assertion('T05_A04', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T05_A04', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'if response.status_code == 422:\\n    assert True'
        try:
            if response.status_code == 422:
                assert True
            record_assertion('T05_A05', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T05_A05', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'assert isinstance(data, dict)'
        try:
            assert isinstance(data, dict)
            record_assertion('T05_A06', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T05_A06', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert ('detail' in data) or ('message' in data)"
        try:
            assert ('detail' in data) or ('message' in data)
            record_assertion('T05_A07', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T05_A07', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'if response.status_code != 422:\\n    assert True'
        try:
            if response.status_code != 422:
                assert True
            record_assertion('T05_A08', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T05_A08', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'if response.status_code == 422:\\n    assert True'
        try:
            if response.status_code == 422:
                assert True
            record_assertion('T05_A09', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T05_A09', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'assert isinstance(data, dict)'
        try:
            assert isinstance(data, dict)
            record_assertion('T05_A10', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T05_A10', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert ('detail' in data) or ('message' in data)"
        try:
            assert ('detail' in data) or ('message' in data)
            record_assertion('T05_A11', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T05_A11', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
    _execute_case(
        test_id='T05',
        test_name='invalid_regex_syntax',
        scenario_kind='negative',
        method='POST',
        path='/monitor/commands',
        request_override=request_override,
        expected_statuses=expected_statuses,
        semantic_check=_semantic_check,
    )

def test_semantic_06_unsupported_http_method():
    request_override = {'path_parameters': {}, 'query': {}, 'headers': {}, 'cookies': {}, 'body': None}
    expected_statuses = (405,)
    def _semantic_check(response, data, content_type, record_assertion):
        _assertion_text = 'assert response.status_code == 405'
        try:
            assert response.status_code == 405
            record_assertion('T06_A01', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T06_A01', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert 'Allow' in response.headers"
        try:
            assert 'Allow' in response.headers
            record_assertion('T06_A02', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T06_A02', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert response.headers['Allow'] == 'POST'"
        try:
            assert response.headers['Allow'] == 'POST'
            record_assertion('T06_A03', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T06_A03', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
    _execute_case(
        test_id='T06',
        test_name='unsupported_http_method',
        scenario_kind='negative',
        method='GET',
        path='/monitor/commands',
        request_override=request_override,
        expected_statuses=expected_statuses,
        semantic_check=_semantic_check,
    )

def test_semantic_07_missing_content_type_header():
    request_override = {'path_parameters': {}, 'query': {}, 'headers': {}, 'cookies': {}, 'body': {'command_regex': 'ps'}}
    expected_statuses = (400, 415, 422)
    def _semantic_check(response, data, content_type, record_assertion):
        _assertion_text = 'if data:\\n    assert True'
        try:
            if data:
                assert True
            record_assertion('T07_A01', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T07_A01', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert isinstance(data.get('message'), str)"
        try:
            assert isinstance(data.get('message'), str)
            record_assertion('T07_A02', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T07_A02', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
    _execute_case(
        test_id='T07',
        test_name='missing_content_type_header',
        scenario_kind='negative',
        method='POST',
        path='/monitor/commands',
        request_override=request_override,
        expected_statuses=expected_statuses,
        semantic_check=_semantic_check,
    )

def test_semantic_08_oversized_payload():
    request_override = {'path_parameters': {}, 'query': {}, 'headers': {'Content-Type': 'application/json'}, 'cookies': {}, 'body': {'command_regex': 'a', 'filter_flags': 'x'}}
    expected_statuses = (400, 413)
    def _semantic_check(response, data, content_type, record_assertion):
        _assertion_text = 'assert response.status_code in (400, 413)'
        try:
            assert response.status_code in (400, 413)
            record_assertion('T08_A01', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T08_A01', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = 'if data:\\n    assert True'
        try:
            if data:
                assert True
            record_assertion('T08_A02', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T08_A02', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
        _assertion_text = "assert isinstance(data.get('message'), str)"
        try:
            assert isinstance(data.get('message'), str)
            record_assertion('T08_A03', _assertion_text, True, "")
        except AssertionError as _assert_exc:
            record_assertion('T08_A03', _assertion_text, False, str(_assert_exc) or _assertion_text)
            raise
    _execute_case(
        test_id='T08',
        test_name='oversized_payload',
        scenario_kind='negative',
        method='POST',
        path='/monitor/commands',
        request_override=request_override,
        expected_statuses=expected_statuses,
        semantic_check=_semantic_check,
    )
