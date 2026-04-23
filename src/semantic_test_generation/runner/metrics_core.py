from __future__ import annotations

from typing import Any


def safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def pct(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round((numerator / denominator) * 100.0, 2)


def extract_project_metrics(
    run_report: dict[str, Any],
    diff_report: dict[str, Any],
) -> dict[str, Any]:
    variants = run_report.get("variants", [])
    variants = variants if isinstance(variants, list) else []

    mutation_variants = [
        item
        for item in variants
        if isinstance(item, dict) and str(item.get("variant_id", "")).startswith("mutation_")
    ]
    diff_items = diff_report.get("mutations", [])
    diff_items = diff_items if isinstance(diff_items, list) else []
    diff_by_variant = {
        str(item.get("variant_id", "")): item
        for item in diff_items
        if isinstance(item, dict)
    }

    mutations_total = len(mutation_variants)
    mutation_run_success_count = 0
    mutation_caught_count = 0
    mutation_system_error_count = 0

    for mutation in mutation_variants:
        variant_id = str(mutation.get("variant_id", ""))
        execution_ok = mutation.get("execution_status") == "ok"
        mutation_run_success_count += int(execution_ok)
        mutation_system_error_count += int(not execution_ok)
        diff_item = diff_by_variant.get(variant_id, {})
        mutation_caught_count += int(execution_ok and bool(diff_item.get("detected", False)))

    return {
        "project": str(run_report.get("project", "")),
        "overall_status": str(run_report.get("overall_status", "")),
        "mutations_total": mutations_total,
        "mutation_run_success_count": mutation_run_success_count,
        "mutation_run_success_rate_percent": pct(mutation_run_success_count, mutations_total),
        "mutation_caught_count": mutation_caught_count,
        "mutation_caught_rate_percent": pct(mutation_caught_count, mutations_total),
        "mutation_system_error_count": mutation_system_error_count,
    }


def aggregate_global_metrics(project_rows: list[dict[str, Any]]) -> dict[str, Any]:
    projects_total = len(project_rows)
    mutations_total = sum(safe_int(row.get("mutations_total", 0), 0) for row in project_rows)
    mutation_run_success_count = sum(
        safe_int(row.get("mutation_run_success_count", 0), 0)
        for row in project_rows
    )
    mutation_caught_count = sum(
        safe_int(row.get("mutation_caught_count", 0), 0)
        for row in project_rows
    )
    mutation_system_error_count = sum(
        safe_int(row.get("mutation_system_error_count", 0), 0)
        for row in project_rows
    )

    average_successful_mutation_runs_per_project = round(
        mutation_run_success_count / projects_total,
        2,
    ) if projects_total else 0.0
    average_caught_mutations_per_project = round(
        mutation_caught_count / projects_total,
        2,
    ) if projects_total else 0.0
    average_successful_mutation_run_percent_per_project = round(
        sum(float(row.get("mutation_run_success_rate_percent", 0.0)) for row in project_rows)
        / projects_total,
        2,
    ) if projects_total else 0.0
    average_caught_mutation_percent_per_project = round(
        sum(float(row.get("mutation_caught_rate_percent", 0.0)) for row in project_rows)
        / projects_total,
        2,
    ) if projects_total else 0.0

    metrics = {
        "mutation_run_success_percent": pct(mutation_run_success_count, mutations_total),
        "mutation_detection_percent": pct(mutation_caught_count, mutations_total),
        "average_successful_mutation_runs_per_project": average_successful_mutation_runs_per_project,
        "average_caught_mutations_per_project": average_caught_mutations_per_project,
        "average_successful_mutation_run_percent_per_project": average_successful_mutation_run_percent_per_project,
        "average_caught_mutation_percent_per_project": average_caught_mutation_percent_per_project,
    }
    counts = {
        "projects_total": projects_total,
        "mutations_total": mutations_total,
        "mutation_run_success_count": mutation_run_success_count,
        "mutation_caught_count": mutation_caught_count,
        "mutation_system_error_count": mutation_system_error_count,
    }
    return {
        "metrics": metrics,
        "counts": counts,
    }
