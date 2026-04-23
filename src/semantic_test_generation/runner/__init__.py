from __future__ import annotations

try:
    from .analysis import build_semantic_diff_report
    from .base import VariantRunResult, VariantSpec
    from .orchestrator import main, run_batch, run_project
    from .reporting import build_batch_quality_report
    from .trace import parse_semantic_trace
except ImportError:
    from analysis import build_semantic_diff_report
    from base import VariantRunResult, VariantSpec
    from orchestrator import main, run_batch, run_project
    from reporting import build_batch_quality_report
    from trace import parse_semantic_trace

__all__ = [
    "VariantSpec",
    "VariantRunResult",
    "parse_semantic_trace",
    "build_semantic_diff_report",
    "build_batch_quality_report",
    "run_project",
    "run_batch",
    "main",
]


if __name__ == "__main__":
    main()
