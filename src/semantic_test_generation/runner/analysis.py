from __future__ import annotations

import json
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Any

try:
    from .base import (
        RUNNER_TOOL_VERSION,
        SYSTEM_PATTERNS,
        VariantRunResult,
        VariantSpec,
        count_http_requests,
        format_now,
        parse_junit_xml,
        parse_pytest_log,
        run_pytest_once,
        start_api,
        stop_api,
        to_int,
    )
    from .trace import (
        _empty_actual,
        _empty_expected,
        _empty_request_meta,
        parse_semantic_trace,
    )
except ImportError:
    from base import (
        RUNNER_TOOL_VERSION,
        SYSTEM_PATTERNS,
        VariantRunResult,
        VariantSpec,
        count_http_requests,
        format_now,
        parse_junit_xml,
        parse_pytest_log,
        run_pytest_once,
        start_api,
        stop_api,
        to_int,
    )
    from trace import (
        _empty_actual,
        _empty_expected,
        _empty_request_meta,
        parse_semantic_trace,
    )

def classify_execution(
    server_started: bool,
    pytest_exit_code: int,
    pytest_timed_out: bool,
    collected: int,
    pytest_log_text: str,
    http_requests_count: int,
) -> tuple[str, str | None, str]:
    if not server_started:
        return "system_error", "startup_failed", "API did not start"
    if pytest_timed_out:
        return "system_error", "pytest_timeout", "Pytest timed out"

    for pattern, system_type in SYSTEM_PATTERNS:
        if pattern in pytest_log_text:
            return "system_error", system_type, f"Detected system pattern: {pattern}"

    if pytest_exit_code not in {0, 1}:
        code_map = {
            2: "pytest_interrupted",
            3: "pytest_internal_error",
            4: "pytest_usage_error",
            5: "no_tests_collected",
            98: "startup_failed",
            124: "pytest_timeout",
        }
        sys_type = code_map.get(pytest_exit_code, "pytest_unexpected_exit")
        return "system_error", sys_type, f"Pytest exit code is {pytest_exit_code}"
    if collected < 1:
        return "system_error", "no_tests_collected", "Collected tests count is zero"

    if http_requests_count < 1:
        return "system_error", "no_http_activity", "No HTTP requests found in server log"

    if pytest_exit_code == 0:
        return "ok", None, "Tests executed successfully"
    return "ok", None, "Tests executed with assertion failures"


def load_mutation_specs(project_dir: Path) -> list[VariantSpec]:
    mutations_dir = project_dir / "mutations"
    dataset_path = mutations_dir / "mutations_dataset.json"
    variants: list[VariantSpec] = []
    seen_paths: set[Path] = set()

    if dataset_path.exists():
        try:
            data = json.loads(dataset_path.read_text(encoding="utf-8"))
            files = data.get("mutated_files", [])
            if isinstance(files, list):
                for index, item in enumerate(files, start=1):
                    if not isinstance(item, dict):
                        continue
                    filename = str(item.get("file", "")).strip()
                    if not filename:
                        continue
                    app_file = (mutations_dir / filename).resolve()
                    if not app_file.exists() or app_file in seen_paths:
                        continue
                    seen_paths.add(app_file)
                    variants.append(
                        VariantSpec(
                            variant_id=f"mutation_{index:02d}",
                            app_file=app_file,
                            mutation_meta=item,
                        )
                    )
        except Exception:
            pass

    if variants:
        return variants

    fallback_files = sorted(mutations_dir.glob("app_mutation_*.py"))
    for index, app_file in enumerate(fallback_files, start=1):
        variants.append(
            VariantSpec(
                variant_id=f"mutation_{index:02d}",
                app_file=app_file.resolve(),
                mutation_meta={"file": app_file.name},
            )
        )
    return variants


def discover_variants(
    project_dir: Path,
    only_original: bool,
    only_mutations: bool,
) -> list[VariantSpec]:
    variants: list[VariantSpec] = []
    original_app = (project_dir / "original_code" / "app.py").resolve()

    if not only_mutations:
        variants.append(VariantSpec(variant_id="original", app_file=original_app))

    if not only_original:
        variants.extend(load_mutation_specs(project_dir))

    return variants


def run_variant(
    variant: VariantSpec,
    project_dir: Path,
    test_file: Path,
    variant_logs_dir: Path,
    server_poetry_dir: Path,
    host: str,
    port: int,
    startup_timeout_sec: float,
    pytest_timeout_sec: float,
    stop_grace_sec: float,
    emit_semantic_trace: bool,
    run_id: str,
    log_schema_version: str,
    redaction_policy: str,
    emit_assertion_events: bool,
    extra_env: dict[str, str] | None,
) -> VariantRunResult:
    started_at = format_now()
    t0 = time.time()

    server_log = variant_logs_dir / "server.log"
    pytest_log = variant_logs_dir / "pytest.log"
    pytest_junit_xml = variant_logs_dir / "pytest.junit.xml"
    semantic_trace_path = variant_logs_dir / "semantic_trace.jsonl"
    variant_logs_dir.mkdir(parents=True, exist_ok=True)
    if semantic_trace_path.exists():
        semantic_trace_path.unlink()

    proc: subprocess.Popen[str] | None = None
    server_started = False
    pytest_exit_code = 98
    pytest_timed_out = False
    startup_error_message: str | None = None

    try:
        proc, server_started, startup_error_message = start_api(
            app_file=variant.app_file,
            project_dir=project_dir,
            server_poetry_dir=server_poetry_dir,
            server_log=server_log,
            host=host,
            port=port,
            startup_timeout_sec=startup_timeout_sec,
            extra_env=extra_env,
        )
        if server_started:
            pytest_exit_code, pytest_timed_out = run_pytest_once(
                runner_workdir=Path(__file__).resolve().parent,
                test_file=test_file,
                pytest_log=pytest_log,
                pytest_junit_xml=pytest_junit_xml,
                semantic_trace_path=semantic_trace_path,
                variant_id=variant.variant_id,
                project_name=project_dir.name,
                run_id=run_id,
                api_base_url=f"http://{host}:{port}",
                pytest_timeout_sec=pytest_timeout_sec,
                log_schema_version=log_schema_version,
                redaction_policy=redaction_policy,
                emit_assertion_events=emit_assertion_events,
            )
        else:
            with pytest_log.open("w", encoding="utf-8", errors="replace") as out:
                out.write(startup_error_message or "Server failed to start.\n")
                out.write("\n[pytest_exit_code] 98\n")
                out.write("[pytest_timed_out] False\n")
    finally:
        if proc is not None:
            stop_api(proc, grace_sec=stop_grace_sec)

    pytest_info = parse_pytest_log(pytest_log)
    junit = parse_junit_xml(pytest_junit_xml)
    collected = max(pytest_info["collected"], junit["tests"])
    passed = max(pytest_info["passed"], max(0, junit["tests"] - junit["failures"] - junit["errors"] - junit["skipped"]))
    failed = max(pytest_info["failed"], junit["failures"])
    errors = max(pytest_info["errors"], junit["errors"])
    skipped = max(pytest_info["skipped"], junit["skipped"])
    http_requests_count = count_http_requests(server_log)

    execution_status, system_error_type, message = classify_execution(
        server_started=server_started,
        pytest_exit_code=pytest_exit_code,
        pytest_timed_out=pytest_timed_out,
        collected=collected,
        pytest_log_text=pytest_info["text"],
        http_requests_count=http_requests_count,
    )
    if not emit_semantic_trace and semantic_trace_path.exists():
        semantic_trace_path.unlink()

    duration_sec = round(time.time() - t0, 3)
    finished_at = format_now()
    return VariantRunResult(
        variant_id=variant.variant_id,
        app_file=str(variant.app_file),
        mutation_meta=variant.mutation_meta,
        started_at=started_at,
        finished_at=finished_at,
        duration_sec=duration_sec,
        server_started=server_started,
        pytest_exit_code=pytest_exit_code,
        pytest_timed_out=pytest_timed_out,
        collected=collected,
        passed=passed,
        failed=failed,
        errors=errors,
        skipped=skipped,
        http_requests_count=http_requests_count,
        execution_status=execution_status,
        system_error_type=system_error_type,
        message=message,
        semantic_trace_path=str(semantic_trace_path),
        server_log=str(server_log),
        pytest_log=str(pytest_log),
        pytest_junit_xml=str(pytest_junit_xml),
    )


def resolve_project_dir(projects_root: Path, project_name: str) -> Path:
    project_dir = (projects_root / project_name).resolve()
    if not project_dir.exists():
        raise FileNotFoundError(f"Project not found: {project_dir}")
    if not project_dir.is_dir():
        raise NotADirectoryError(f"Path is not a directory: {project_dir}")
    return project_dir


def discover_projects(projects_root: Path) -> list[Path]:
    return sorted(
        p
        for p in projects_root.iterdir()
        if p.is_dir()
        and p.name.endswith("-Python-FastAPI")
        and (p / "original_code" / "app.py").exists()
        and (p / "generated_tests" / "schemathesis_semantic_tests.py").exists()
    )


def _collect_variant_semantic_index(events: list[dict[str, Any]]) -> dict[str, Any]:
    assertion_map: dict[str, dict[str, Any]] = {}
    test_map: dict[str, dict[str, Any]] = {}
    assertions_by_fingerprint: dict[str, list[dict[str, Any]]] = {}
    tests_by_fingerprint: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        event_type = str(event.get("event_type", ""))
        test_meta = event.get("test_meta", {}) if isinstance(event.get("test_meta", {}), dict) else {}
        test_id = str(test_meta.get("test_id", ""))
        if not test_id:
            continue
        operation = str(test_meta.get("operation") or event.get("diagnostics", {}).get("operation", ""))
        actual = event.get("actual", {}) if isinstance(event.get("actual", {}), dict) else {}
        result = event.get("result", {}) if isinstance(event.get("result", {}), dict) else {}
        request_meta = event.get("request_meta", {}) if isinstance(event.get("request_meta", {}), dict) else {}
        expected = event.get("expected", {}) if isinstance(event.get("expected", {}), dict) else {}
        request_fingerprint = str(request_meta.get("fingerprint", ""))

        test_item = test_map.setdefault(
            test_id,
            {
                "test_id": test_id,
                "operation": operation,
                "status": "unknown",
                "failure_reason": "",
                "expected": expected,
                "actual": _empty_actual(),
                "request_meta": _empty_request_meta(),
                "request_fingerprint": request_fingerprint,
            },
        )
        if operation:
            test_item["operation"] = operation
        if request_fingerprint:
            test_item["request_fingerprint"] = request_fingerprint
        if event_type == "http_call_completed":
            test_item["actual"] = actual
            test_item["request_meta"] = request_meta
        if event_type == "test_finished":
            test_item["status"] = str(result.get("status", "unknown"))
            test_item["failure_reason"] = str(result.get("failure_reason", ""))
            test_item["actual"] = actual
            test_item["expected"] = expected
            test_item["request_meta"] = request_meta
        if event_type == "assertion_evaluated":
            assertion_id = str(test_meta.get("assertion_id", ""))
            if not assertion_id:
                continue
            key = f"{test_id}::{assertion_id}"
            assertion_item = {
                "test_id": test_id,
                "operation": operation,
                "assertion_id": assertion_id,
                "assertion_text": str(test_meta.get("assertion_text", "")),
                "status": str(result.get("status", "unknown")),
                "failure_reason": str(result.get("failure_reason", "")),
                "actual": actual,
                "expected": expected,
                "request_fingerprint": request_fingerprint,
            }
            assertion_map[key] = assertion_item
            if request_fingerprint:
                assertions_by_fingerprint.setdefault(request_fingerprint, []).append(assertion_item)
    for test_item in test_map.values():
        request_fingerprint = str(test_item.get("request_fingerprint", ""))
        if request_fingerprint:
            tests_by_fingerprint.setdefault(request_fingerprint, []).append(test_item)
    return {
        "assertions": assertion_map,
        "tests": test_map,
        "assertions_by_fingerprint": assertions_by_fingerprint,
        "tests_by_fingerprint": tests_by_fingerprint,
    }


def _baseline_gate(original_variant: dict[str, Any]) -> str:
    if original_variant.get("execution_status") != "ok":
        return "inconclusive"
    if to_int(original_variant.get("pytest_exit_code", 1), 1) == 0:
        return "pass"
    return "fail"


def _status_class(status_code: int) -> str:
    if status_code < 100:
        return "unknown"
    return f"{status_code // 100}xx"


def _difference_type(assertion_id: str, reason: str) -> str:
    if assertion_id.startswith("status_") or "Expected status" in reason:
        return "contract_violation"
    return "semantic_mismatch"


def _classify_by_differences(differences: list[dict[str, Any]], fallback: str = "no_difference") -> str:
    if not differences:
        return fallback
    return "contract_violation" if any(item.get("type") == "contract_violation" for item in differences) else "semantic_mismatch"


def build_semantic_diff_report(
    report: dict[str, Any],
    *,
    diff_mode: str,
    log_schema_version: str,
    redaction_policy: str,
) -> dict[str, Any]:
    variants = [item for item in report.get("variants", []) if isinstance(item, dict)]
    by_id = {item.get("variant_id"): item for item in variants}
    original = by_id.get("original")
    diff_report: dict[str, Any] = {
        "schema_version": str(log_schema_version),
        "tool_version": RUNNER_TOOL_VERSION,
        "run_id": str(report.get("session_id", "")),
        "project": report.get("project"),
        "session_id": report.get("session_id"),
        "generated_at": format_now(),
        "diff_mode": diff_mode,
        "metric": "soft",
        "baseline": {},
        "mutations": [],
        "summary": {
            "total_mutations": 0,
            "executable_mutations": 0,
            "detected_mutations": 0,
            "assertion_delta_detected_mutations": 0,
            "response_delta_detected_mutations": 0,
            "inconclusive_mutations": 0,
            "top_soft_reasons": [],
        },
    }
    if not original:
        diff_report["baseline"] = {"status": "missing_original"}
        return diff_report

    baseline_events = parse_semantic_trace(
        Path(original.get("semantic_trace_path", "")),
        log_schema_version=log_schema_version,
        project=str(report.get("project", "")),
        variant_id="original",
        redaction_policy=redaction_policy,
    )
    baseline_index = _collect_variant_semantic_index(baseline_events)
    baseline_status = _baseline_gate(original)
    diff_report["baseline"] = {
        "variant_id": "original",
        "status": baseline_status,
        "pytest_exit_code": original.get("pytest_exit_code"),
        "trace_events": len(baseline_events),
        "assertion_events": sum(1 for event in baseline_events if event.get("event_type") == "assertion_evaluated"),
    }
    soft_reason_counter: Counter[str] = Counter()

    for variant in variants:
        variant_id = str(variant.get("variant_id", ""))
        if not variant_id.startswith("mutation_"):
            continue
        diff_report["summary"]["total_mutations"] += 1
        item: dict[str, Any] = {
            "variant_id": variant_id,
            "execution_status": variant.get("execution_status"),
            "system_error_type": variant.get("system_error_type"),
            "classification": "inconclusive",
            "detected": False,
            "differences": [],
            "soft_reasons": [],
        }
        if variant.get("execution_status") != "ok":
            item["classification"] = "startup/system"
            diff_report["summary"]["inconclusive_mutations"] += 1
            diff_report["mutations"].append(item)
            continue

        mutation_events = parse_semantic_trace(
            Path(variant.get("semantic_trace_path", "")),
            log_schema_version=log_schema_version,
            project=str(report.get("project", "")),
            variant_id=variant_id,
            redaction_policy=redaction_policy,
        )
        mutation_index = _collect_variant_semantic_index(mutation_events)

        soft_differences: list[dict[str, Any]] = []
        soft_reasons: set[str] = set()
        diff_report["summary"]["executable_mutations"] += 1
        baseline_assertions_by_fp = baseline_index.get("assertions_by_fingerprint", {})
        mutation_assertions_by_fp = mutation_index.get("assertions_by_fingerprint", {})
        for fingerprint in sorted(set(baseline_assertions_by_fp).intersection(mutation_assertions_by_fp)):
            if not fingerprint:
                continue
            base_assertions = baseline_assertions_by_fp.get(fingerprint, [])
            mut_assertions = mutation_assertions_by_fp.get(fingerprint, [])
            mut_by_assertion_id = {
                str(item.get("assertion_id", "")): item
                for item in mut_assertions
                if str(item.get("assertion_id", ""))
            }
            for base_assertion in base_assertions:
                assertion_id = str(base_assertion.get("assertion_id", ""))
                mutation_assertion = mut_by_assertion_id.get(assertion_id)
                if not mutation_assertion:
                    continue
                base_status = str(base_assertion.get("status", "unknown"))
                mutation_status = str(mutation_assertion.get("status", "unknown"))
                base_reason = str(base_assertion.get("failure_reason", ""))
                mutation_reason = str(mutation_assertion.get("failure_reason", ""))
                if base_status == "pass" and mutation_status == "fail":
                    reason_key = "assertion_pass_to_fail"
                    soft_reasons.add(reason_key)
                    soft_differences.append(
                        {
                            "test_id": mutation_assertion.get("test_id", ""),
                            "operation": mutation_assertion.get("operation", ""),
                            "type": _difference_type(assertion_id, mutation_reason),
                            "source": "assertion_delta",
                            "assertion_id": assertion_id,
                            "assertion_text": mutation_assertion.get("assertion_text", ""),
                            "expected": base_assertion.get("expected", _empty_expected()),
                            "actual_original": base_assertion.get("actual", _empty_actual()),
                            "actual_mutation": mutation_assertion.get("actual", _empty_actual()),
                            "failure_reason": mutation_reason,
                            "request_fingerprint": fingerprint,
                            "soft_reason": reason_key,
                        }
                    )
                if base_reason != mutation_reason:
                    reason_key = "failure_reason_changed"
                    soft_reasons.add(reason_key)
                    soft_differences.append(
                        {
                            "test_id": mutation_assertion.get("test_id", ""),
                            "operation": mutation_assertion.get("operation", ""),
                            "type": "semantic_mismatch",
                            "source": "assertion_delta",
                            "assertion_id": assertion_id,
                            "assertion_text": mutation_assertion.get("assertion_text", ""),
                            "expected": base_assertion.get("expected", _empty_expected()),
                            "actual_original": base_assertion.get("actual", _empty_actual()),
                            "actual_mutation": mutation_assertion.get("actual", _empty_actual()),
                            "failure_reason": f"original={base_reason}; mutation={mutation_reason}",
                            "request_fingerprint": fingerprint,
                            "soft_reason": reason_key,
                        }
                    )

        baseline_tests_by_fp = baseline_index.get("tests_by_fingerprint", {})
        mutation_tests_by_fp = mutation_index.get("tests_by_fingerprint", {})
        for fingerprint in sorted(set(baseline_tests_by_fp).intersection(mutation_tests_by_fp)):
            if not fingerprint:
                continue
            base_tests = baseline_tests_by_fp.get(fingerprint, [])
            mut_tests = mutation_tests_by_fp.get(fingerprint, [])
            if not base_tests or not mut_tests:
                continue
            baseline_test = base_tests[0]
            mutation_test = mut_tests[0]
            base_status = str(baseline_test.get("status", "unknown"))
            mutation_status = str(mutation_test.get("status", "unknown"))
            baseline_actual = baseline_test.get("actual", _empty_actual())
            mutation_actual = mutation_test.get("actual", _empty_actual())
            baseline_status_code = to_int(baseline_actual.get("status", -1), -1)
            mutation_status_code = to_int(mutation_actual.get("status", -1), -1)
            baseline_response_fp = str(baseline_actual.get("response_fingerprint", ""))
            mutation_response_fp = str(mutation_actual.get("response_fingerprint", ""))

            signals: list[tuple[str, str, str]] = []
            if base_status == "pass" and mutation_status == "fail":
                signals.append(("test_pass_to_fail", "semantic_mismatch", mutation_test.get("failure_reason", "")))
            if baseline_status_code != mutation_status_code:
                signals.append(
                    (
                        "status_code_changed",
                        "contract_violation",
                        f"{baseline_status_code} -> {mutation_status_code}",
                    )
                )
            if _status_class(baseline_status_code) != _status_class(mutation_status_code):
                signals.append(
                    (
                        "status_class_changed",
                        "contract_violation",
                        f"{_status_class(baseline_status_code)} -> {_status_class(mutation_status_code)}",
                    )
                )
            if diff_mode == "fingerprint" and baseline_response_fp != mutation_response_fp:
                signals.append(
                    (
                        "response_fingerprint_changed",
                        "semantic_mismatch",
                        f"{baseline_response_fp} -> {mutation_response_fp}",
                    )
                )
            for signal_name, signal_type, signal_reason in signals:
                soft_reasons.add(signal_name)
                soft_differences.append(
                    {
                        "test_id": mutation_test.get("test_id", baseline_test.get("test_id", "")),
                        "operation": mutation_test.get("operation", baseline_test.get("operation", "")),
                        "type": signal_type,
                        "source": "response_delta",
                        "assertion_id": "",
                        "assertion_text": "",
                        "expected": baseline_test.get("expected", _empty_expected()),
                        "actual_original": baseline_actual,
                        "actual_mutation": mutation_actual,
                        "failure_reason": str(signal_reason),
                        "request_fingerprint": fingerprint,
                        "soft_reason": signal_name,
                    }
                )

        item["differences"] = soft_differences
        item["detected"] = bool(soft_differences)
        item["classification"] = _classify_by_differences(soft_differences) if soft_differences else "no_difference"
        item["soft_reasons"] = sorted(soft_reasons)
        if soft_differences:
            diff_report["summary"]["detected_mutations"] += 1
            if any(diff.get("source") == "assertion_delta" for diff in soft_differences):
                diff_report["summary"]["assertion_delta_detected_mutations"] += 1
            if any(diff.get("source") == "response_delta" for diff in soft_differences):
                diff_report["summary"]["response_delta_detected_mutations"] += 1
        for reason in soft_reasons:
            soft_reason_counter[reason] += 1
        diff_report["mutations"].append(item)

    diff_report["summary"]["top_soft_reasons"] = _counter_to_top(
        soft_reason_counter,
        key_name="reason",
    )
    return diff_report


def _counter_to_top(counter: Counter[str], limit: int = 10, key_name: str = "value") -> list[dict[str, Any]]:
    return [{key_name: name, "count": count} for name, count in counter.most_common(limit)]


def _collect_run_failure_aggregates(
    report: dict[str, Any],
    *,
    log_schema_version: str,
    redaction_policy: str,
) -> dict[str, Any]:
    assertion_counter: Counter[str] = Counter()
    operation_counter: Counter[str] = Counter()
    reason_counter: Counter[str] = Counter()

    for variant in report.get("variants", []):
        if not isinstance(variant, dict):
            continue
        trace_path = Path(str(variant.get("semantic_trace_path", "")))
        events = parse_semantic_trace(
            trace_path,
            log_schema_version=log_schema_version,
            project=str(report.get("project", "")),
            variant_id=str(variant.get("variant_id", "")),
            redaction_policy=redaction_policy,
        )
        for event in events:
            if event.get("event_type") != "assertion_evaluated":
                continue
            result = event.get("result", {}) if isinstance(event.get("result", {}), dict) else {}
            if str(result.get("status", "")) != "fail":
                continue
            test_meta = event.get("test_meta", {}) if isinstance(event.get("test_meta", {}), dict) else {}
            diagnostics = event.get("diagnostics", {}) if isinstance(event.get("diagnostics", {}), dict) else {}
            assertion_id = str(test_meta.get("assertion_id", "") or "unknown_assertion")
            operation = str(test_meta.get("operation") or diagnostics.get("operation", "") or "unknown_operation")
            reason = str(result.get("failure_reason", "") or "unknown_failure_reason")
            assertion_counter[assertion_id] += 1
            operation_counter[operation] += 1
            reason_counter[reason] += 1

    return {
        "top_assertion_id": _counter_to_top(assertion_counter, key_name="assertion_id"),
        "top_operation": _counter_to_top(operation_counter, key_name="operation"),
        "top_failure_reason": _counter_to_top(reason_counter, key_name="failure_reason"),
    }


def _compute_detectability_and_confidence(
    baseline_gate: str,
    mutation_summary: dict[str, Any],
) -> tuple[float, str]:
    if baseline_gate != "pass":
        return 0.0, "low"
    executable = to_int(mutation_summary.get("executable_mutations", 0), 0)
    detected = to_int(mutation_summary.get("detected_mutations", 0), 0)
    assertion_delta = to_int(mutation_summary.get("assertion_delta_detected_mutations", 0), 0)
    if executable <= 0:
        return 0.0, "low"
    detectability = round(detected / executable, 4)
    assertion_ratio = assertion_delta / executable
    if detectability >= 0.7 and assertion_ratio >= 0.5:
        return detectability, "high"
    if detectability >= 0.3:
        return detectability, "medium"
    return detectability, "low"


