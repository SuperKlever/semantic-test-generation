from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from .analysis import (
        _collect_run_failure_aggregates,
        _compute_detectability_and_confidence,
        build_semantic_diff_report,
        discover_projects,
        discover_variants,
        resolve_project_dir,
        run_variant,
    )
    from .base import (
        RUNNER_TOOL_VERSION,
        VariantRunResult,
        format_now,
        run_compatibility_precheck,
        short_hash_file,
        short_hash_json,
    )
    from .reporting import build_batch_quality_report, print_project_summary
except ImportError:
    from analysis import (
        _collect_run_failure_aggregates,
        _compute_detectability_and_confidence,
        build_semantic_diff_report,
        discover_projects,
        discover_variants,
        resolve_project_dir,
        run_variant,
    )
    from base import (
        RUNNER_TOOL_VERSION,
        VariantRunResult,
        format_now,
        run_compatibility_precheck,
        short_hash_file,
        short_hash_json,
    )
    from reporting import build_batch_quality_report, print_project_summary

def run_project(
    project_dir: Path,
    server_poetry_dir: Path,
    logs_root: Path,
    host: str,
    port: int,
    startup_timeout_sec: float,
    pytest_timeout_sec: float,
    stop_grace_sec: float,
    test_file_relpath: Path,
    only_original: bool,
    only_mutations: bool,
    fail_fast_system_errors: bool,
    emit_semantic_trace: bool,
    emit_diff_report: bool,
    compatibility_precheck: bool,
    log_schema_version: str,
    redaction_policy: str,
    diff_mode: str,
    emit_assertion_events: bool,
    min_soft_detection_rate: float,
) -> dict[str, Any]:
    project_dir = project_dir.resolve()
    test_file = (project_dir / test_file_relpath).resolve()
    session_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_id = session_id
    project_session_dir = logs_root / project_dir.name / session_id
    project_session_dir.mkdir(parents=True, exist_ok=True)
    spec_path = project_dir / "project_docs" / "api_specification.yaml"
    generator_report_path = project_dir / "generated_tests" / "test_generation_report.json"
    runner_config_payload = {
        "host": host,
        "port": port,
        "startup_timeout_sec": startup_timeout_sec,
        "pytest_timeout_sec": pytest_timeout_sec,
        "stop_grace_sec": stop_grace_sec,
        "test_file_relpath": str(test_file_relpath),
        "only_original": only_original,
        "only_mutations": only_mutations,
        "fail_fast_system_errors": fail_fast_system_errors,
        "emit_semantic_trace": emit_semantic_trace,
        "emit_diff_report": emit_diff_report,
        "compatibility_precheck": compatibility_precheck,
        "log_schema_version": log_schema_version,
        "redaction_policy": redaction_policy,
        "diff_mode": diff_mode,
        "emit_assertion_events": emit_assertion_events,
        "metric": "soft",
    }

    compatibility_report, extra_env = run_compatibility_precheck(
        project_dir=project_dir,
        server_poetry_dir=server_poetry_dir,
        enabled=compatibility_precheck,
    )

    variants = discover_variants(
        project_dir=project_dir,
        only_original=only_original,
        only_mutations=only_mutations,
    )

    report: dict[str, Any] = {
        "schema_version": str(log_schema_version),
        "tool_version": RUNNER_TOOL_VERSION,
        "run_id": run_id,
        "timestamp_utc": format_now(),
        "project": project_dir.name,
        "project_dir": str(project_dir),
        "session_id": session_id,
        "test_file": str(test_file),
        "server_poetry_dir": str(server_poetry_dir.resolve()),
        "api_base_url": f"http://{host}:{port}",
        "metric": "soft",
        "variants_planned": len(variants),
        "variants_executed": 0,
        "overall_status": "ok",
        "stop_reason": None,
        "compatibility": compatibility_report,
        "compatibility_precheck_status": compatibility_report.get("status", "skipped"),
        "compatibility_report_path": compatibility_report.get("report_path", ""),
        "baseline_gate": "inconclusive",
        "detectability_score": 0.0,
        "confidence": "low",
        "test_compiles": False,
        "original_baseline_status": "inconclusive",
        "mutation_detection_summary": {
            "total_mutations": 0,
            "executable_mutations": 0,
            "detected_mutations": 0,
            "assertion_delta_detected_mutations": 0,
            "response_delta_detected_mutations": 0,
            "inconclusive_mutations": 0,
            "top_soft_reasons": [],
        },
        "soft_detected_count": 0,
        "inconclusive_mutations": [],
        "mutation_outcomes": {
            "caught": [],
            "missed": [],
            "inconclusive": [],
        },
        "quality_gate": {
            "enabled": not only_original,
            "minimum_detection_rate": float(min_soft_detection_rate),
            "detected_mutations": 0,
            "executable_mutations": 0,
            "actual_detection_rate": 0.0,
            "passed": False,
            "reason": "",
        },
        "reproducibility": {
            "generator_config_hash": short_hash_file(generator_report_path),
            "spec_hash": short_hash_file(spec_path),
            "test_file_hash": "",
            "runner_config_hash": short_hash_json(runner_config_payload),
        },
        "failure_aggregates": {
            "top_assertion_id": [],
            "top_operation": [],
            "top_failure_reason": [],
        },
        "variants": [],
    }

    if compatibility_report.get("status") == "blocked":
        report["overall_status"] = "system_error"
        report["stop_reason"] = "compatibility_precheck_blocked"
        report_path = project_session_dir / "run_report.json"
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report["report_path"] = str(report_path)
        return report

    if not test_file.exists():
        report["overall_status"] = "system_error"
        report["stop_reason"] = f"Missing test file: {test_file}"
        report_path = project_session_dir / "run_report.json"
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report["report_path"] = str(report_path)
        return report

    try:
        compile(test_file.read_text(encoding="utf-8", errors="replace"), str(test_file), "exec")
        report["test_compiles"] = True
        report["reproducibility"]["test_file_hash"] = short_hash_file(test_file)
    except Exception as exc:
        report["overall_status"] = "system_error"
        report["stop_reason"] = f"Test compile failed: {exc}"
        report_path = project_session_dir / "run_report.json"
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report["report_path"] = str(report_path)
        return report

    if not variants:
        report["overall_status"] = "system_error"
        report["stop_reason"] = "No code variants discovered"
        report_path = project_session_dir / "run_report.json"
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report["report_path"] = str(report_path)
        return report

    for variant in variants:
        if not variant.app_file.exists():
            result = VariantRunResult(
                variant_id=variant.variant_id,
                app_file=str(variant.app_file),
                mutation_meta=variant.mutation_meta,
                started_at=format_now(),
                finished_at=format_now(),
                duration_sec=0.0,
                server_started=False,
                pytest_exit_code=98,
                pytest_timed_out=False,
                collected=0,
                passed=0,
                failed=0,
                errors=0,
                skipped=0,
                http_requests_count=0,
                execution_status="system_error",
                system_error_type="missing_app_file",
                message=f"Missing app file: {variant.app_file}",
                semantic_trace_path=str(project_session_dir / variant.variant_id / "semantic_trace.jsonl"),
                server_log=str(project_session_dir / variant.variant_id / "server.log"),
                pytest_log=str(project_session_dir / variant.variant_id / "pytest.log"),
                pytest_junit_xml=str(project_session_dir / variant.variant_id / "pytest.junit.xml"),
            )
        else:
            result = run_variant(
                variant=variant,
                project_dir=project_dir,
                test_file=test_file,
                variant_logs_dir=project_session_dir / variant.variant_id,
                server_poetry_dir=server_poetry_dir,
                host=host,
                port=port,
                startup_timeout_sec=startup_timeout_sec,
                pytest_timeout_sec=pytest_timeout_sec,
                stop_grace_sec=stop_grace_sec,
                emit_semantic_trace=emit_semantic_trace,
                run_id=run_id,
                log_schema_version=log_schema_version,
                redaction_policy=redaction_policy,
                emit_assertion_events=emit_assertion_events,
                extra_env=extra_env,
            )

        report["variants"].append(asdict(result))
        report["variants_executed"] += 1

        if result.execution_status == "system_error":
            report["overall_status"] = "system_error"
            report["stop_reason"] = f"System error in variant {result.variant_id}: {result.system_error_type}"
            if fail_fast_system_errors:
                break

    if report["overall_status"] != "system_error":
        any_assertion_failures = any(
            int(item["pytest_exit_code"]) == 1 for item in report["variants"]
        )
        report["overall_status"] = "logical_failures" if any_assertion_failures else "ok"

    semantic_diff_report = build_semantic_diff_report(
        report,
        diff_mode=diff_mode,
        log_schema_version=log_schema_version,
        redaction_policy=redaction_policy,
    )
    report["original_baseline_status"] = semantic_diff_report.get("baseline", {}).get(
        "status", "inconclusive"
    )
    report["baseline_gate"] = report["original_baseline_status"]
    diff_summary = semantic_diff_report.get("summary", {})
    soft_summary = {
        "total_mutations": int(diff_summary.get("total_mutations", 0)),
        "executable_mutations": int(diff_summary.get("executable_mutations", 0)),
        "detected_mutations": int(diff_summary.get("detected_mutations", 0)),
        "assertion_delta_detected_mutations": int(diff_summary.get("assertion_delta_detected_mutations", 0)),
        "response_delta_detected_mutations": int(diff_summary.get("response_delta_detected_mutations", 0)),
        "inconclusive_mutations": int(diff_summary.get("inconclusive_mutations", 0)),
        "top_soft_reasons": diff_summary.get("top_soft_reasons", []),
    }
    report["mutation_detection_summary"] = soft_summary
    soft_detected_count = int(soft_summary.get("detected_mutations", 0))
    report["soft_detected_count"] = soft_detected_count
    report["inconclusive_mutations"] = [
        item.get("variant_id")
        for item in semantic_diff_report.get("mutations", [])
        if item.get("classification") in {"inconclusive", "startup/system"}
    ]
    mutation_outcomes = {"caught": [], "missed": [], "inconclusive": []}
    for item in semantic_diff_report.get("mutations", []):
        variant_id = str(item.get("variant_id", ""))
        classification = str(item.get("classification", "inconclusive"))
        entry = {
            "variant_id": variant_id,
            "classification": classification,
            "system_error_type": item.get("system_error_type"),
            "soft_reasons": item.get("soft_reasons", []),
        }
        if classification in {"inconclusive", "startup/system"}:
            mutation_outcomes["inconclusive"].append(entry)
        elif bool(item.get("detected", False)):
            mutation_outcomes["caught"].append(entry)
        else:
            mutation_outcomes["missed"].append(entry)
    report["mutation_outcomes"] = mutation_outcomes
    report["failure_aggregates"] = _collect_run_failure_aggregates(
        report,
        log_schema_version=log_schema_version,
        redaction_policy=redaction_policy,
    )
    detectability_score, confidence = _compute_detectability_and_confidence(
        report["baseline_gate"],
        report["mutation_detection_summary"],
    )
    report["detectability_score"] = detectability_score
    report["confidence"] = confidence
    soft_exec = int(soft_summary.get("executable_mutations", 0))
    soft_detected = int(soft_summary.get("detected_mutations", 0))
    soft_rate = round((soft_detected / soft_exec), 4) if soft_exec > 0 else 0.0
    quality_gate_reason = ""
    quality_gate_enabled = not only_original
    quality_gate_passed = (
        quality_gate_enabled
        and report["baseline_gate"] == "pass"
        and soft_exec > 0
        and soft_rate >= float(min_soft_detection_rate)
    )
    if not quality_gate_enabled:
        quality_gate_reason = "skipped_for_original_only_run"
    elif report["baseline_gate"] != "pass":
        quality_gate_reason = f"baseline_gate={report['baseline_gate']}"
    elif soft_exec <= 0:
        quality_gate_reason = "no_executable_mutations"
    elif soft_rate < float(min_soft_detection_rate):
        quality_gate_reason = (
            f"soft_detection_rate={soft_rate} < target={float(min_soft_detection_rate)}"
        )
    report["quality_gate"] = {
        "enabled": quality_gate_enabled,
        "baseline_required_pass": True,
        "minimum_detection_rate": float(min_soft_detection_rate),
        "detected_mutations": soft_detected,
        "executable_mutations": soft_exec,
        "actual_detection_rate": soft_rate,
        "passed": quality_gate_passed,
        "reason": quality_gate_reason,
    }

    if emit_diff_report:
        diff_path = project_session_dir / "semantic_diff_report.json"
        diff_path.write_text(
            json.dumps(semantic_diff_report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        report["semantic_diff_report"] = str(diff_path)

    report_path = project_session_dir / "run_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["report_path"] = str(report_path)
    return report


def run_batch(
    projects_root: Path,
    server_poetry_dir: Path,
    logs_root: Path,
    host: str,
    port: int,
    startup_timeout_sec: float,
    pytest_timeout_sec: float,
    stop_grace_sec: float,
    test_file_relpath: Path,
    only_original: bool,
    only_mutations: bool,
    fail_fast_system_errors: bool,
    emit_semantic_trace: bool,
    emit_diff_report: bool,
    compatibility_precheck: bool,
    log_schema_version: str,
    redaction_policy: str,
    diff_mode: str,
    emit_assertion_events: bool,
    min_soft_detection_rate: float,
) -> tuple[dict[str, Any], int]:
    projects = discover_projects(projects_root.resolve())
    if not projects:
        raise RuntimeError(f"No FastAPI projects found in {projects_root}")

    session_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    batch_dir = logs_root / "_batch" / session_id
    batch_dir.mkdir(parents=True, exist_ok=True)

    batch_report: dict[str, Any] = {
        "schema_version": str(log_schema_version),
        "tool_version": RUNNER_TOOL_VERSION,
        "run_id": session_id,
        "session_id": session_id,
        "projects_root": str(projects_root.resolve()),
        "metric": "soft",
        "overall_status": "ok",
        "stop_reason": None,
        "projects_total": len(projects),
        "projects_executed": 0,
        "projects": [],
    }
    full_project_reports: list[dict[str, Any]] = []

    exit_code = 0
    for idx, project_dir in enumerate(projects, start=1):
        print(f"\n[{idx}/{len(projects)}] Running {project_dir.name}")
        project_report = run_project(
            project_dir=project_dir,
            server_poetry_dir=server_poetry_dir,
            logs_root=logs_root,
            host=host,
            port=port,
            startup_timeout_sec=startup_timeout_sec,
            pytest_timeout_sec=pytest_timeout_sec,
            stop_grace_sec=stop_grace_sec,
            test_file_relpath=test_file_relpath,
            only_original=only_original,
            only_mutations=only_mutations,
            fail_fast_system_errors=fail_fast_system_errors,
            emit_semantic_trace=emit_semantic_trace,
            emit_diff_report=emit_diff_report,
            compatibility_precheck=compatibility_precheck,
            log_schema_version=log_schema_version,
            redaction_policy=redaction_policy,
            diff_mode=diff_mode,
            emit_assertion_events=emit_assertion_events,
            min_soft_detection_rate=min_soft_detection_rate,
        )
        full_project_reports.append(project_report)
        batch_report["projects"].append(
            {
                "project": project_report["project"],
                "overall_status": project_report["overall_status"],
                "stop_reason": project_report["stop_reason"],
                "report_path": project_report["report_path"],
            }
        )
        batch_report["projects_executed"] += 1
        print_project_summary(project_report)

        if project_report["overall_status"] == "system_error":
            batch_report["overall_status"] = "system_error"
            batch_report["stop_reason"] = f"System error in project {project_dir.name}"
            exit_code = 1
            if fail_fast_system_errors:
                break
        elif project_report["overall_status"] == "logical_failures" and exit_code == 0:
            exit_code = 1

    batch_quality_report = build_batch_quality_report(full_project_reports, session_id)
    batch_quality_report_path = batch_dir / "batch_quality_report.json"
    batch_quality_report_path.write_text(
        json.dumps(batch_quality_report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    batch_report["batch_quality_report"] = str(batch_quality_report_path)

    batch_report_path = batch_dir / "batch_report.json"
    batch_report_path.write_text(
        json.dumps(batch_report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"\nBatch report: {batch_report_path}")
    print(f"Batch quality report: {batch_quality_report_path}")
    return batch_report, exit_code


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Run generated Schemathesis tests for original and mutated FastAPI code variants."
        )
    )
    parser.add_argument("--projects-root", type=Path, default=Path("datasets/consolidated_projects"))
    parser.add_argument("--server-poetry-dir", type=Path, default=Path("datasets/consolidated_projects"))
    parser.add_argument("--logs-root", type=Path, default=Path("./logs"))

    target_group = parser.add_mutually_exclusive_group(required=True)
    target_group.add_argument("--project", help="Project name, e.g. Calculator-Python-FastAPI")
    target_group.add_argument("--all", action="store_true", help="Run all FastAPI projects")

    parser.add_argument(
        "--test-file-relpath",
        type=Path,
        default=Path("generated_tests/schemathesis_semantic_tests.py"),
        help="Test file path relative to project directory",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--startup-timeout-sec", type=float, default=25.0)
    parser.add_argument("--pytest-timeout-sec", type=float, default=300.0)
    parser.add_argument("--stop-grace-sec", type=float, default=5.0)

    variant_group = parser.add_mutually_exclusive_group()
    variant_group.add_argument("--only-original", action="store_true")
    variant_group.add_argument("--only-mutations", action="store_true")

    parser.add_argument(
        "--no-fail-fast-system-errors",
        action="store_true",
        help="Continue after system errors in batch mode",
    )
    parser.add_argument(
        "--emit-semantic-trace",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Write per-test semantic trace in variant logs (semantic_trace.jsonl)",
    )
    parser.add_argument(
        "--emit-diff-report",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Write semantic_diff_report.json in each project session logs",
    )
    parser.add_argument(
        "--compatibility-precheck",
        action="store_true",
        help="Run compatibility checks/fixes before executing each project",
    )
    parser.add_argument(
        "--log-schema-version",
        choices=["v1", "v2"],
        default="v2",
        help="Semantic trace/report schema version",
    )
    parser.add_argument(
        "--redaction-policy",
        choices=["strict", "off"],
        default="strict",
        help="Payload redaction mode for semantic logs",
    )
    parser.add_argument(
        "--diff-mode",
        choices=["assertion-delta", "fingerprint"],
        default="assertion-delta",
        help="Primary comparison strategy in semantic_diff_report",
    )
    parser.add_argument(
        "--emit-assertion-events",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Emit assertion_evaluated events into semantic_trace.jsonl",
    )
    parser.add_argument(
        "--min-soft-detection-rate",
        type=float,
        default=0.5,
        help="Required soft mutation detection rate for the quality gate",
    )
    args = parser.parse_args()

    fail_fast_system_errors = not args.no_fail_fast_system_errors
    logs_root = args.logs_root.resolve()
    logs_root.mkdir(parents=True, exist_ok=True)

    if args.all:
        _, exit_code = run_batch(
            projects_root=args.projects_root.resolve(),
            server_poetry_dir=args.server_poetry_dir.resolve(),
            logs_root=logs_root,
            host=args.host,
            port=args.port,
            startup_timeout_sec=args.startup_timeout_sec,
            pytest_timeout_sec=args.pytest_timeout_sec,
            stop_grace_sec=args.stop_grace_sec,
            test_file_relpath=args.test_file_relpath,
            only_original=args.only_original,
            only_mutations=args.only_mutations,
            fail_fast_system_errors=fail_fast_system_errors,
            emit_semantic_trace=args.emit_semantic_trace,
            emit_diff_report=args.emit_diff_report,
            compatibility_precheck=args.compatibility_precheck,
            log_schema_version=args.log_schema_version,
            redaction_policy=args.redaction_policy,
            diff_mode=args.diff_mode,
            emit_assertion_events=args.emit_assertion_events,
            min_soft_detection_rate=args.min_soft_detection_rate,
        )
        sys.exit(exit_code)

    project_dir = resolve_project_dir(args.projects_root.resolve(), args.project)
    report = run_project(
        project_dir=project_dir,
        server_poetry_dir=args.server_poetry_dir.resolve(),
        logs_root=logs_root,
        host=args.host,
        port=args.port,
        startup_timeout_sec=args.startup_timeout_sec,
        pytest_timeout_sec=args.pytest_timeout_sec,
        stop_grace_sec=args.stop_grace_sec,
        test_file_relpath=args.test_file_relpath,
        only_original=args.only_original,
        only_mutations=args.only_mutations,
        fail_fast_system_errors=fail_fast_system_errors,
        emit_semantic_trace=args.emit_semantic_trace,
        emit_diff_report=args.emit_diff_report,
        compatibility_precheck=args.compatibility_precheck,
        log_schema_version=args.log_schema_version,
        redaction_policy=args.redaction_policy,
        diff_mode=args.diff_mode,
        emit_assertion_events=args.emit_assertion_events,
        min_soft_detection_rate=args.min_soft_detection_rate,
    )
    print_project_summary(report)
    sys.exit(1 if report["overall_status"] in {"system_error", "logical_failures"} else 0)


if __name__ == "__main__":
    main()
