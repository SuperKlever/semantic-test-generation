from __future__ import annotations

import json
from pathlib import Path
from typing import Any

try:
    from .base import (
        DEFAULT_LOG_SCHEMA_VERSION,
        SENSITIVE_KEY_TOKENS,
        format_now,
        to_int,
    )
except ImportError:
    from base import (
        DEFAULT_LOG_SCHEMA_VERSION,
        SENSITIVE_KEY_TOKENS,
        format_now,
        to_int,
    )

def _is_sensitive_key(name: str) -> bool:
    lowered = str(name).lower()
    return any(token in lowered for token in SENSITIVE_KEY_TOKENS)


def _redact_payload(value: Any, key_path: str = "", policy: str = "strict") -> tuple[Any, set[str]]:
    if policy != "strict":
        return value, set()
    if isinstance(value, dict):
        redacted: dict[Any, Any] = {}
        rules: set[str] = set()
        for key, item in value.items():
            key_text = str(key)
            next_path = (f"{key_path}.{key_text}" if key_path else key_text).lower()
            if _is_sensitive_key(key_text) or _is_sensitive_key(next_path):
                redacted[key] = "***REDACTED***"
                rules.add(key_text.lower())
                continue
            clean_item, child_rules = _redact_payload(item, next_path, policy=policy)
            redacted[key] = clean_item
            rules.update(child_rules)
        return redacted, rules
    if isinstance(value, list):
        redacted_list: list[Any] = []
        rules: set[str] = set()
        for index, item in enumerate(value):
            clean_item, child_rules = _redact_payload(
                item,
                f"{key_path}[{index}]",
                policy=policy,
            )
            redacted_list.append(clean_item)
            rules.update(child_rules)
        return redacted_list, rules
    if isinstance(value, str) and "email" in key_path.lower() and "@" in value:
        return "***REDACTED***", {"email"}
    return value, set()


def _empty_test_meta() -> dict[str, str]:
    return {
        "test_id": "",
        "test_name": "",
        "scenario_kind": "",
        "operation": "",
        "assertion_id": "",
        "assertion_text": "",
    }


def _empty_request_meta() -> dict[str, Any]:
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


def _empty_expected() -> dict[str, Any]:
    return {
        "status_codes": [],
        "assertions_expected": 0,
        "focus": "",
    }


def _empty_actual() -> dict[str, Any]:
    return {
        "status": -1,
        "content_type": "",
        "body_preview": "",
        "response_fingerprint": "",
        "redaction_applied": False,
        "redaction_rules": [],
    }


def _empty_result() -> dict[str, Any]:
    return {
        "status": "unknown",
        "failure_reason": "",
        "assertions_passed": 0,
        "assertions_failed": 0,
    }


def _empty_diagnostics() -> dict[str, str]:
    return {
        "stage": "",
        "operation": "",
        "error_type": "",
        "message": "",
    }


def _sanitize_request_meta(request_meta: dict[str, Any], policy: str) -> dict[str, Any]:
    headers = request_meta.get("headers", {})
    query = request_meta.get("query", {})
    body_preview = request_meta.get("body_preview", "")
    red_headers, rules_h = _redact_payload(headers, "request.headers", policy=policy)
    red_query, rules_q = _redact_payload(query, "request.query", policy=policy)
    red_body, rules_b = _redact_payload(body_preview, "request.body_preview", policy=policy)
    all_rules = sorted(set(rules_h).union(rules_q).union(rules_b))
    return {
        "method": str(request_meta.get("method", "")),
        "path": str(request_meta.get("path", "")),
        "headers": red_headers if isinstance(red_headers, dict) else {},
        "query": red_query if isinstance(red_query, dict) else {},
        "body_preview": str(red_body),
        "fingerprint": str(request_meta.get("fingerprint", "")),
        "redaction_applied": bool(request_meta.get("redaction_applied", False) or all_rules),
        "redaction_rules": all_rules
        if policy == "strict"
        else list(request_meta.get("redaction_rules", [])),
    }


def _sanitize_actual(actual: dict[str, Any], policy: str) -> dict[str, Any]:
    body_preview = actual.get("body_preview", "")
    red_body, rules = _redact_payload(body_preview, "response.body_preview", policy=policy)
    try:
        status = int(actual.get("status", -1))
    except Exception:
        status = -1
    return {
        "status": status,
        "content_type": str(actual.get("content_type", "")),
        "body_preview": str(red_body),
        "response_fingerprint": str(actual.get("response_fingerprint", "")),
        "redaction_applied": bool(actual.get("redaction_applied", False) or rules),
        "redaction_rules": sorted(rules)
        if policy == "strict"
        else list(actual.get("redaction_rules", [])),
    }


def _normalize_trace_event_v1(
    item: dict[str, Any],
    *,
    project: str,
    variant_id: str,
    log_schema_version: str,
    policy: str,
) -> dict[str, Any]:
    test_id = str(item.get("test_id", ""))
    operation = str(item.get("operation", ""))
    expected_obj = item.get("expected", {})
    expected_status = []
    if isinstance(expected_obj, dict):
        raw = expected_obj.get("status", [])
        if isinstance(raw, list):
            expected_status = [to_int(value, -1) for value in raw if str(value).strip()]
    actual_obj = item.get("actual", {}) if isinstance(item.get("actual", {}), dict) else {}
    request_meta = _sanitize_request_meta(
        {
            "method": operation.split(" ", 1)[0] if " " in operation else "",
            "path": operation.split(" ", 1)[1] if " " in operation else "",
            "headers": {},
            "query": {},
            "body_preview": "",
            "fingerprint": str(item.get("request_fingerprint", "")),
            "redaction_applied": False,
            "redaction_rules": [],
        },
        policy=policy,
    )
    actual = _sanitize_actual(
        {
            "status": actual_obj.get("status", -1),
            "content_type": actual_obj.get("content_type", ""),
            "body_preview": actual_obj.get("body_preview", ""),
            "response_fingerprint": actual_obj.get("response_fingerprint", ""),
            "redaction_applied": False,
            "redaction_rules": [],
        },
        policy=policy,
    )
    status = str(item.get("status", "unknown"))
    failure_reason = str(item.get("failure_reason", ""))
    return {
        "schema_version": str(log_schema_version),
        "run_id": "",
        "project": project,
        "variant_id": variant_id,
        "timestamp_utc": format_now(),
        "tool_version": "legacy_trace_v1",
        "event_type": "test_finished",
        "test_meta": {
            "test_id": test_id,
            "test_name": test_id,
            "scenario_kind": str(item.get("scenario_kind", "")),
            "operation": operation,
            "assertion_id": "",
            "assertion_text": "",
        },
        "request_meta": request_meta,
        "expected": {
            "status_codes": [value for value in expected_status if value >= 0],
            "assertions_expected": 0,
            "focus": "",
        },
        "actual": actual,
        "result": {
            "status": status,
            "failure_reason": failure_reason,
            "assertions_passed": 1 if status == "pass" else 0,
            "assertions_failed": 1 if status == "fail" else 0,
        },
        "diagnostics": {
            "stage": "legacy_import",
            "operation": operation,
            "error_type": "AssertionError" if status == "fail" else "",
            "message": failure_reason,
        },
    }


def _normalize_trace_event_v2(
    item: dict[str, Any],
    *,
    project: str,
    variant_id: str,
    log_schema_version: str,
    policy: str,
) -> dict[str, Any]:
    test_meta = item.get("test_meta", {}) if isinstance(item.get("test_meta", {}), dict) else {}
    request_meta = item.get("request_meta", {}) if isinstance(item.get("request_meta", {}), dict) else {}
    expected = item.get("expected", {}) if isinstance(item.get("expected", {}), dict) else {}
    actual = item.get("actual", {}) if isinstance(item.get("actual", {}), dict) else {}
    result = item.get("result", {}) if isinstance(item.get("result", {}), dict) else {}
    diagnostics = item.get("diagnostics", {}) if isinstance(item.get("diagnostics", {}), dict) else {}
    statuses = expected.get("status_codes", [])
    if not isinstance(statuses, list):
        statuses = []
    return {
        "schema_version": str(item.get("schema_version", log_schema_version)),
        "run_id": str(item.get("run_id", "")),
        "project": str(item.get("project", project)),
        "variant_id": str(item.get("variant_id", variant_id)),
        "timestamp_utc": str(item.get("timestamp_utc", format_now())),
        "tool_version": str(item.get("tool_version", "unknown")),
        "event_type": str(item.get("event_type", "unknown")),
        "test_meta": {
            "test_id": str(test_meta.get("test_id", "")),
            "test_name": str(test_meta.get("test_name", "")),
            "scenario_kind": str(test_meta.get("scenario_kind", "")),
            "operation": str(test_meta.get("operation", "")),
            "assertion_id": str(test_meta.get("assertion_id", "")),
            "assertion_text": str(test_meta.get("assertion_text", "")),
        },
        "request_meta": _sanitize_request_meta(request_meta, policy=policy),
        "expected": {
            "status_codes": [to_int(value, -1) for value in statuses if to_int(value, -1) >= 0],
            "assertions_expected": to_int(expected.get("assertions_expected", 0), 0),
            "focus": str(expected.get("focus", "")),
        },
        "actual": _sanitize_actual(actual, policy=policy),
        "result": {
            "status": str(result.get("status", "unknown")),
            "failure_reason": str(result.get("failure_reason", "")),
            "assertions_passed": to_int(result.get("assertions_passed", 0), 0),
            "assertions_failed": to_int(result.get("assertions_failed", 0), 0),
        },
        "diagnostics": {
            "stage": str(diagnostics.get("stage", "")),
            "operation": str(diagnostics.get("operation", "")),
            "error_type": str(diagnostics.get("error_type", "")),
            "message": str(diagnostics.get("message", "")),
        },
    }


def _trace_event_has_required_blocks(event: dict[str, Any]) -> bool:
    required_keys = (
        "schema_version",
        "run_id",
        "project",
        "variant_id",
        "timestamp_utc",
        "tool_version",
        "event_type",
        "test_meta",
        "request_meta",
        "expected",
        "actual",
        "result",
        "diagnostics",
    )
    for key in required_keys:
        if key not in event:
            return False
    return (
        isinstance(event.get("test_meta"), dict)
        and isinstance(event.get("request_meta"), dict)
        and isinstance(event.get("expected"), dict)
        and isinstance(event.get("actual"), dict)
        and isinstance(event.get("result"), dict)
        and isinstance(event.get("diagnostics"), dict)
    )


def parse_semantic_trace(
    trace_path: Path,
    *,
    log_schema_version: str = DEFAULT_LOG_SCHEMA_VERSION,
    project: str = "",
    variant_id: str = "",
    redaction_policy: str = "strict",
) -> list[dict[str, Any]]:
    if not trace_path.exists():
        return []
    events: list[dict[str, Any]] = []
    for line in trace_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except Exception:
            continue
        if not isinstance(item, dict):
            continue
        if "event_type" in item and isinstance(item.get("test_meta"), dict):
            normalized = _normalize_trace_event_v2(
                item,
                project=project,
                variant_id=variant_id,
                log_schema_version=log_schema_version,
                policy=redaction_policy,
            )
        else:
            normalized = _normalize_trace_event_v1(
                item,
                project=project,
                variant_id=variant_id,
                log_schema_version=log_schema_version,
                policy=redaction_policy,
            )
        if _trace_event_has_required_blocks(normalized):
            events.append(normalized)
    return events


def _read_json_file(path: Path | str) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}
    return payload


def read_run_report_with_fallback(path: Path | str) -> dict[str, Any]:
    payload = _read_json_file(path)
    if not payload:
        return {}
    if str(payload.get("schema_version", "")) == "v2":
        return payload
    normalized = dict(payload)
    normalized.setdefault("schema_version", "v2")
    normalized.setdefault("tool_version", "legacy_run_report_v1")
    normalized.setdefault("run_id", str(normalized.get("session_id", "")))
    normalized.setdefault("metric", "soft")
    normalized.setdefault(
        "baseline_gate",
        str(normalized.get("original_baseline_status", "inconclusive")),
    )
    normalized.setdefault("detectability_score", 0.0)
    normalized.setdefault("confidence", "low")
    normalized.setdefault(
        "mutation_detection_summary",
        {
            "total_mutations": 0,
            "executable_mutations": 0,
            "detected_mutations": 0,
            "assertion_delta_detected_mutations": 0,
            "response_delta_detected_mutations": 0,
            "inconclusive_mutations": 0,
            "top_soft_reasons": [],
        },
    )
    normalized.setdefault("soft_detected_count", 0)
    normalized.setdefault(
        "failure_aggregates",
        {
            "top_assertion_id": [],
            "top_operation": [],
            "top_failure_reason": [],
        },
    )
    normalized.setdefault(
        "reproducibility",
        {
            "generator_config_hash": "",
            "spec_hash": "",
            "test_file_hash": "",
            "runner_config_hash": "",
        },
    )
    return normalized


def read_semantic_diff_report_with_fallback(path: Path | str) -> dict[str, Any]:
    payload = _read_json_file(path)
    if not payload:
        return {}
    if str(payload.get("schema_version", "")) == "v2":
        return payload
    normalized = dict(payload)
    normalized.setdefault("schema_version", "v2")
    normalized.setdefault("tool_version", "legacy_diff_report_v1")
    normalized.setdefault("run_id", str(normalized.get("session_id", "")))
    normalized.setdefault("diff_mode", "assertion-delta")
    normalized.setdefault("metric", "soft")
    normalized.setdefault(
        "summary",
        {
            "total_mutations": 0,
            "executable_mutations": 0,
            "detected_mutations": 0,
            "assertion_delta_detected_mutations": 0,
            "response_delta_detected_mutations": 0,
            "inconclusive_mutations": 0,
            "top_soft_reasons": [],
        },
    )
    return normalized


def read_batch_quality_report_with_fallback(path: Path | str) -> dict[str, Any]:
    payload = _read_json_file(path)
    if not payload:
        return {}
    if str(payload.get("schema_version", "")) == "v2":
        return payload
    normalized = dict(payload)
    normalized.setdefault("schema_version", "v2")
    normalized.setdefault("tool_version", "legacy_batch_quality_v1")
    normalized.setdefault("run_id", str(normalized.get("session_id", "")))
    normalized.setdefault("metric", "soft")
    normalized.setdefault(
        "metrics",
        {
            "mutation_run_success_rate": 0.0,
            "mutation_detection_rate": 0.0,
            "average_successful_mutation_runs_per_project": 0.0,
            "average_caught_mutations_per_project": 0.0,
        },
    )
    normalized.setdefault("top_soft_reasons", [])
    return normalized


