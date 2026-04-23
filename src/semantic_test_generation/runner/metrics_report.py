from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from .metrics_core import aggregate_global_metrics, extract_project_metrics
    from .trace import read_run_report_with_fallback, read_semantic_diff_report_with_fallback
except ImportError:
    from metrics_core import aggregate_global_metrics, extract_project_metrics
    from trace import read_run_report_with_fallback, read_semantic_diff_report_with_fallback

pd: Any = None
plt: Any = None


def _load_report_dependencies() -> None:
    global pd, plt
    if pd is not None and plt is not None:
        return

    import matplotlib
    import pandas as pandas_module

    matplotlib.use("Agg")
    import matplotlib.pyplot as pyplot_module

    pd = pandas_module
    plt = pyplot_module


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _resolve_batch_dir(logs_root: Path, batch_session: str | None, latest: bool) -> Path:
    batch_root = logs_root / "_batch"
    if not batch_root.exists():
        raise FileNotFoundError(f"Batch logs folder not found: {batch_root}")
    if batch_session:
        target = batch_root / batch_session
        if not target.exists():
            raise FileNotFoundError(f"Batch session not found: {target}")
        return target

    if not latest:
        raise ValueError("Use either --batch-session <id> or --latest")

    session_pattern = re.compile(r"^\d{8}_\d{6}$")
    sessions = sorted(
        [
            item
            for item in batch_root.iterdir()
            if item.is_dir() and session_pattern.fullmatch(item.name)
        ],
        key=lambda p: p.name,
    )
    if not sessions:
        raise RuntimeError(
            f"No batch sessions with format YYYYMMDD_HHMMSS found in: {batch_root}"
        )
    return sessions[-1]


def _build_project_rows(batch_report: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    projects = batch_report.get("projects", [])
    if not isinstance(projects, list):
        return rows

    for project_item in projects:
        if not isinstance(project_item, dict):
            continue
        report_path = Path(str(project_item.get("report_path", "")))
        run_report = read_run_report_with_fallback(report_path)
        if not run_report:
            continue
        diff_path_raw = run_report.get("semantic_diff_report")
        diff_report = (
            read_semantic_diff_report_with_fallback(Path(str(diff_path_raw)))
            if diff_path_raw
            else {}
        )
        rows.append(extract_project_metrics(run_report, diff_report))
    return rows


def _annotate_count_bars(data: pd.DataFrame, total_column: str, value_column: str) -> None:
    for index, row in data.reset_index(drop=True).iterrows():
        value = int(row[value_column])
        total = int(row[total_column])
        plt.text(
            value + 0.04,
            index,
            f"{value}/{total}",
            va="center",
            fontsize=8,
        )


def _configure_presentation_style() -> None:
    plt.rcParams.update(
        {
            "font.size": 11,
            "axes.titlesize": 15,
            "axes.labelsize": 12,
            "xtick.labelsize": 10,
            "ytick.labelsize": 9,
            "figure.facecolor": "white",
            "axes.facecolor": "white",
            "axes.edgecolor": "#D0D7DE",
            "grid.color": "#E6EAF0",
            "grid.linewidth": 0.8,
        }
    )


def _plot_mutation_run_success_by_project(
    df: pd.DataFrame,
    session_id: str,
    output_path: Path,
) -> None:
    data = df.sort_values("project", ascending=True).reset_index(drop=True)
    max_total = max(int(data["mutations_total"].max()), 1)
    plt.figure(figsize=(15, 10.5))
    plt.barh(data["project"], data["mutation_run_success_count"], color="#2E86AB")
    plt.xlim(0, max_total + 0.6)
    plt.xlabel("Количество успешных запусков")
    plt.ylabel("Проект")
    plt.title("Успешные запуски тестов на мутированном коде")
    plt.grid(axis="x", linestyle="-", alpha=0.9)
    plt.gca().invert_yaxis()
    _annotate_count_bars(data, "mutations_total", "mutation_run_success_count")
    plt.tight_layout()
    plt.savefig(output_path, dpi=180)
    plt.close()


def _plot_mutation_detection_by_project(
    df: pd.DataFrame,
    session_id: str,
    output_path: Path,
) -> None:
    data = df.sort_values("project", ascending=True).reset_index(drop=True)
    max_total = max(int(data["mutations_total"].max()), 1)
    plt.figure(figsize=(15, 10.5))
    plt.barh(data["project"], data["mutation_caught_count"], color="#A23B72")
    plt.xlim(0, max_total + 0.6)
    plt.xlabel("Количество отловленных мутаций")
    plt.ylabel("Проект")
    plt.title("Отловленные мутации по проектам")
    plt.grid(axis="x", linestyle="-", alpha=0.9)
    plt.gca().invert_yaxis()
    _annotate_count_bars(data, "mutations_total", "mutation_caught_count")
    plt.tight_layout()
    plt.savefig(output_path, dpi=180)
    plt.close()


def _plot_average_mutation_summary(
    metrics: dict[str, Any],
    session_id: str,
    output_path: Path,
) -> None:
    labels = ["Успешные запуски", "Отловленные мутации"]
    values = [
        float(metrics.get("average_successful_mutation_run_percent_per_project", 0.0)),
        float(metrics.get("average_caught_mutation_percent_per_project", 0.0)),
    ]
    colors = ["#2E86AB", "#A23B72"]
    plt.figure(figsize=(10, 6.5))
    bars = plt.bar(labels, values, color=colors)
    plt.ylabel("Среднее значение по проектам, %")
    plt.title("Средние показатели по датасету")
    plt.ylim(0, 112)
    plt.grid(axis="y", linestyle="-", alpha=0.9)
    for bar, value in zip(bars, values):
        plt.text(
            bar.get_x() + bar.get_width() / 2,
            min(value + 2.5, 107),
            f"{value:.2f}%",
            ha="center",
            va="bottom",
            fontsize=10,
            fontweight="bold",
        )
    plt.tight_layout()
    plt.savefig(output_path, dpi=180)
    plt.close()


def _write_summary(
    summary_path: Path,
    *,
    session_id: str,
    batch_dir: Path,
    batch_report_path: Path,
    global_payload: dict[str, Any],
) -> None:
    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "batch_session": session_id,
        "batch_dir": str(batch_dir),
        "source_files": {
            "batch_report": str(batch_report_path),
        },
        "metrics": global_payload["metrics"],
        "counts": global_payload["counts"],
        "formulas": {
            "mutation_run_success_percent": "count(mutation.execution_status == 'ok') / total_mutations",
            "mutation_detection_percent": "count(mutation.execution_status == 'ok' and semantic_diff.detected == true) / total_mutations",
            "average_successful_mutation_runs_per_project": "count(successful mutation runs) / total_projects",
            "average_caught_mutations_per_project": "count(caught mutations) / total_projects",
            "average_successful_mutation_run_percent_per_project": "average(project successful mutation runs / project total mutations)",
            "average_caught_mutation_percent_per_project": "average(project caught mutations / project total mutations)",
        },
        "charts": {
            "mutation_run_success_by_project": "charts/mutation_run_success_by_project.png",
            "mutation_detection_by_project": "charts/mutation_detection_by_project.png",
            "average_mutation_summary": "charts/average_mutation_summary.png",
        },
    }
    summary_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compute mutation run and detection metrics from runner logs.",
    )
    parser.add_argument("--logs-root", type=Path, default=Path("./logs"))
    parser.add_argument("--output-dir", type=Path, default=None)

    target_group = parser.add_mutually_exclusive_group(required=True)
    target_group.add_argument("--batch-session", help="Batch session id, e.g. 20260411_153727")
    target_group.add_argument("--latest", action="store_true", help="Use latest batch session")

    args = parser.parse_args()
    _load_report_dependencies()
    _configure_presentation_style()

    batch_dir = _resolve_batch_dir(
        logs_root=args.logs_root.resolve(),
        batch_session=args.batch_session,
        latest=args.latest,
    )
    batch_report_path = batch_dir / "batch_report.json"
    batch_report = _read_json(batch_report_path)
    if not batch_report:
        raise RuntimeError(f"Cannot read batch report: {batch_report_path}")

    session_id = str(batch_report.get("session_id") or batch_dir.name)
    output_dir = args.output_dir.resolve() if args.output_dir else batch_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    charts_dir = output_dir / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)

    project_rows = _build_project_rows(batch_report)
    if not project_rows:
        raise RuntimeError("No project run reports found in batch_report.json")

    df = pd.DataFrame(project_rows)
    csv_path = output_dir / "metrics_per_project.csv"
    df.to_csv(csv_path, index=False, encoding="utf-8")

    global_payload = aggregate_global_metrics(project_rows)
    summary_path = output_dir / "metrics_summary.json"
    _write_summary(
        summary_path,
        session_id=session_id,
        batch_dir=batch_dir,
        batch_report_path=batch_report_path,
        global_payload=global_payload,
    )

    _plot_mutation_run_success_by_project(
        df,
        session_id=session_id,
        output_path=charts_dir / "mutation_run_success_by_project.png",
    )
    _plot_mutation_detection_by_project(
        df,
        session_id=session_id,
        output_path=charts_dir / "mutation_detection_by_project.png",
    )
    _plot_average_mutation_summary(
        global_payload["metrics"],
        session_id=session_id,
        output_path=charts_dir / "average_mutation_summary.png",
    )

    print(f"Batch session: {session_id}")
    print(f"Summary: {summary_path}")
    print(f"Per-project CSV: {csv_path}")
    print(f"Charts dir: {charts_dir}")
    print("Metrics:")
    for key, value in global_payload["metrics"].items():
        suffix = "%" if key.endswith("_percent") else ""
        print(f"- {key} = {value:.2f}{suffix}")


if __name__ == "__main__":
    main()
