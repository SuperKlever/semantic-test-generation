from __future__ import annotations

from collections import Counter
from typing import Any

try:
    from .base import DEFAULT_LOG_SCHEMA_VERSION, RUNNER_TOOL_VERSION, to_int
except ImportError:
    from base import DEFAULT_LOG_SCHEMA_VERSION, RUNNER_TOOL_VERSION, to_int


def print_project_summary(report: dict[str, Any]) -> None:
    print(f"\n=== Project: {report['project']} ===")
    print(
        f"overall_status={report['overall_status']}, "
        f"variants={report['variants_executed']}/{report['variants_planned']}, "
        f"baseline={report.get('original_baseline_status', 'n/a')}, "
        f"soft_detected={report.get('soft_detected_count', 0)}"
    )
    quality_gate = report.get("quality_gate", {})
    if isinstance(quality_gate, dict) and quality_gate.get("enabled"):
        print(
            "quality_gate="
            f"{quality_gate.get('passed', False)} "
            f"(target_rate={quality_gate.get('minimum_detection_rate', 0)}, "
            f"actual_rate={quality_gate.get('actual_detection_rate', 0)})"
        )
        if quality_gate.get("reason"):
            print(f"quality_gate_reason={quality_gate['reason']}")
    if report.get("stop_reason"):
        print(f"stop_reason={report['stop_reason']}")
    for variant in report["variants"]:
        print(
            f"- {variant['variant_id']}: {variant['execution_status']} "
            f"(exit={variant['pytest_exit_code']}, collected={variant['collected']}, "
            f"http={variant['http_requests_count']})"
        )
        print(f"  pytest_log={variant['pytest_log']}")
        print(f"  server_log={variant['server_log']}")
        if variant.get("semantic_trace_path"):
            print(f"  semantic_trace={variant['semantic_trace_path']}")
    if report.get("semantic_diff_report"):
        print(f"semantic_diff_report={report['semantic_diff_report']}")
    print(f"run_report={report['report_path']}")


def build_batch_quality_report(
    project_reports: list[dict[str, Any]],
    session_id: str,
) -> dict[str, Any]:
    projects_total = len(project_reports)
    total_mutations = 0
    mutation_run_success_count = 0
    mutation_caught_count = 0
    mutation_system_error_count = 0
    system_error_counter: Counter[str] = Counter()
    project_quality: list[dict[str, Any]] = []

    for report in project_reports:
        summary = report.get("mutation_detection_summary", {})
        project_total_mutations = to_int(summary.get("total_mutations", 0), 0)
        project_caught_mutations = to_int(summary.get("detected_mutations", 0), 0)
        project_successful_mutation_runs = 0
        project_system_errors = 0
        for variant in report.get("variants", []):
            if not str(variant.get("variant_id", "")).startswith("mutation_"):
                continue
            if variant.get("execution_status") == "ok":
                project_successful_mutation_runs += 1
            else:
                project_system_errors += 1
                system_error_counter[str(variant.get("system_error_type") or "unknown")] += 1

        total_mutations += project_total_mutations
        mutation_run_success_count += project_successful_mutation_runs
        mutation_caught_count += project_caught_mutations
        mutation_system_error_count += project_system_errors

        project_quality.append(
            {
                "project": report.get("project"),
                "mutations_total": project_total_mutations,
                "mutation_run_success_count": project_successful_mutation_runs,
                "mutation_caught_count": project_caught_mutations,
                "mutation_system_error_count": project_system_errors,
                "overall_status": report.get("overall_status"),
            }
        )

    def _ratio(num: int, den: int) -> float:
        if den <= 0:
            return 0.0
        return round(num / den, 4)

    return {
        "schema_version": DEFAULT_LOG_SCHEMA_VERSION,
        "tool_version": RUNNER_TOOL_VERSION,
        "run_id": session_id,
        "session_id": session_id,
        "metric": "mutation_run_and_detection",
        "projects_total": projects_total,
        "metrics": {
            "mutation_run_success_rate": _ratio(mutation_run_success_count, total_mutations),
            "mutation_detection_rate": _ratio(mutation_caught_count, total_mutations),
            "average_successful_mutation_runs_per_project": round(
                mutation_run_success_count / projects_total,
                2,
            ) if projects_total else 0.0,
            "average_caught_mutations_per_project": round(
                mutation_caught_count / projects_total,
                2,
            ) if projects_total else 0.0,
        },
        "counts": {
            "total_mutations": total_mutations,
            "mutation_run_success_count": mutation_run_success_count,
            "mutation_caught_count": mutation_caught_count,
            "mutation_system_error_count": mutation_system_error_count,
        },
        "project_quality": project_quality,
        "top_root_causes": [
            {"system_error_type": key, "count": count}
            for key, count in system_error_counter.most_common()
        ],
    }
