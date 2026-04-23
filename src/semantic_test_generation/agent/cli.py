from __future__ import annotations

import argparse
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate Schemathesis semantic tests via LangGraph multi-agent workflow."
    )
    parser.add_argument("--project-dir", type=Path, help="Single project directory.")
    parser.add_argument("--projects-root", type=Path, default=Path("datasets/consolidated_projects"))
    parser.add_argument("--all", action="store_true", help="Process all FastAPI projects in --projects-root.")
    parser.add_argument("--project", help="Optional project name filter (e.g. Calculator-Python-FastAPI).")
    parser.add_argument("--output-filename", default="schemathesis_semantic_tests.py")
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--model", default=None)
    parser.add_argument("--temperature", type=float, default=0.1)
    parser.add_argument(
        "--repair-attempts",
        type=int,
        default=2,
        help="Max LLM repair attempts when generated test file fails validation/quality gates",
    )
    args = parser.parse_args()

    try:
        from .console import safe_print
        from .core import LangGraphSemanticTestAgent
    except ImportError:
        from console import safe_print
        from core import LangGraphSemanticTestAgent

    if args.project_dir and args.all:
        raise SystemExit("Use either --project-dir or --all, not both.")

    agent = LangGraphSemanticTestAgent(
        model=args.model,
        temperature=args.temperature,
        env_file=args.env_file,
        output_filename=args.output_filename,
        repair_attempts=args.repair_attempts,
    )

    if args.all:
        results = agent.generate_for_all(args.projects_root, project_name=args.project)
        ok_count = sum(1 for item in results if item["status"] == "ok")
        err_count = len(results) - ok_count
        safe_print(f"Summary: ok={ok_count}, error={err_count}, total={len(results)}")
        if err_count > 0:
            raise SystemExit(1)
        return

    target_project_dir: Path | None = None
    if args.project_dir:
        target_project_dir = args.project_dir.resolve()
    elif args.project:
        target_project_dir = (args.projects_root / args.project).resolve()

    if target_project_dir is None:
        raise SystemExit("Provide --project-dir, or --all, or --project with --projects-root.")

    result = agent.generate_for_project(target_project_dir)
    if result["status"] == "ok":
        safe_print(f"[OK] {result['project']} -> {result['output_path']}")
        return

    safe_print(f"[ERR] {result['project']} -> {result['message']}")
    raise SystemExit(1)


if __name__ == "__main__":
    main()
