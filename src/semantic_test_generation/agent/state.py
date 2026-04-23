from __future__ import annotations

from typing import Any, TypedDict


class GenerationState(TypedDict, total=False):
    project_dir: str
    project_name: str
    api_spec_text: str
    normalized_api_spec_text: str
    short_description: str
    extended_description: str
    selected_description: str
    selected_description_source: str
    valid_operations: list[tuple[str, str]]
    draft_tests_text: str
    critique_text: str
    final_tests_text: str
    final_tests_json: dict[str, Any]
    generated_code: str
    output_path: str
    report_path: str
