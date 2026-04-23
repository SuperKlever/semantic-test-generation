from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import sys
import textwrap
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*_: Any, **__: Any) -> bool:
        return False

try:
    from langchain_core.messages import SystemMessage
    from langchain_core.output_parsers import StrOutputParser
    from langchain_core.prompts import ChatPromptTemplate
    from langchain_openai import ChatOpenAI
    from langgraph.graph import END, START, StateGraph
except ImportError:
    SystemMessage = None
    StrOutputParser = None
    ChatPromptTemplate = None
    ChatOpenAI = None
    END = None
    START = None
    StateGraph = None

try:
    from .console import configure_stdio_utf8, safe_print
    from .prompts import (
        CODEGEN_SYSTEM_PROMPT,
        CODEGEN_USER_PROMPT,
        CODE_REPAIR_SYSTEM_PROMPT,
        CODE_REPAIR_USER_PROMPT,
        CRITIQUE_SYSTEM_PROMPT,
        CRITIQUE_USER_PROMPT,
        DRAFT_SYSTEM_PROMPT,
        DRAFT_USER_PROMPT,
        FINALIZE_REPAIR_SYSTEM_PROMPT,
        FINALIZE_REPAIR_USER_PROMPT,
        FINALIZE_SYSTEM_PROMPT,
        FINALIZE_USER_PROMPT,
    )
    from .state import GenerationState
except ImportError:
    from console import configure_stdio_utf8, safe_print
    from prompts import (
        CODEGEN_SYSTEM_PROMPT,
        CODEGEN_USER_PROMPT,
        CODE_REPAIR_SYSTEM_PROMPT,
        CODE_REPAIR_USER_PROMPT,
        CRITIQUE_SYSTEM_PROMPT,
        CRITIQUE_USER_PROMPT,
        DRAFT_SYSTEM_PROMPT,
        DRAFT_USER_PROMPT,
        FINALIZE_REPAIR_SYSTEM_PROMPT,
        FINALIZE_REPAIR_USER_PROMPT,
        FINALIZE_SYSTEM_PROMPT,
        FINALIZE_USER_PROMPT,
    )
    from state import GenerationState

AGENT_TOOL_VERSION = "semantic_test_agent_v2"


class LangGraphSemanticTestAgent:
    def __init__(
        self,
        model: str | None = None,
        temperature: float = 0.1,
        env_file: str | None = ".env",
        output_filename: str = "schemathesis_semantic_tests.py",
        repair_attempts: int = 2,
    ) -> None:
        configure_stdio_utf8()

        if env_file:
            resolved_env = self._resolve_env_file(env_file)
            load_dotenv(resolved_env)

        self.output_filename = output_filename
        self.max_tests_per_operation = 2
        self.repair_attempts = max(0, int(repair_attempts))
        self.model_name = (
            model
            or os.getenv("MODEL")
            or os.getenv("OPENAI_MODEL")
            or "gpt-4.1-mini"
        )
        self.api_key = os.getenv("API_KEY") or os.getenv("OPENAI_API_KEY")
        self.base_url = os.getenv("BASE_URL") or os.getenv("OPENAI_BASE_URL")
        self.llm_enabled = bool(self.api_key)
        if not self.api_key:
            raise ValueError(
                "API key is required. Set API_KEY in .env or OPENAI_API_KEY."
            )
        if self.llm_enabled and (
            ChatOpenAI is None
            or ChatPromptTemplate is None
            or StrOutputParser is None
            or SystemMessage is None
        ):
            raise ValueError(
                "LLM dependencies are not installed. Run `pip install -e .`."
            )

        self.llm = None
        self.parser = None
        self.draft_chain = None
        self.critique_chain = None
        self.finalize_chain = None
        self.finalize_repair_chain = None
        self.codegen_chain = None
        self.codegen_repair_chain = None

        if self.llm_enabled:
            llm_kwargs: dict[str, Any] = {
                "model": self.model_name,
                "temperature": temperature,
                "api_key": self.api_key,
            }
            if self.base_url:
                llm_kwargs["base_url"] = self.base_url

            self.llm = ChatOpenAI(**llm_kwargs)
            self.parser = StrOutputParser()
            self.draft_chain = (
                ChatPromptTemplate.from_messages(
                    [SystemMessage(content=DRAFT_SYSTEM_PROMPT), ("user", DRAFT_USER_PROMPT)]
                )
                | self.llm
                | self.parser
            )
            self.critique_chain = (
                ChatPromptTemplate.from_messages(
                    [SystemMessage(content=CRITIQUE_SYSTEM_PROMPT), ("user", CRITIQUE_USER_PROMPT)]
                )
                | self.llm
                | self.parser
            )
            self.finalize_chain = (
                ChatPromptTemplate.from_messages(
                    [SystemMessage(content=FINALIZE_SYSTEM_PROMPT), ("user", FINALIZE_USER_PROMPT)]
                )
                | self.llm
                | self.parser
            )
            self.finalize_repair_chain = (
                ChatPromptTemplate.from_messages(
                    [
                        SystemMessage(content=FINALIZE_REPAIR_SYSTEM_PROMPT),
                        ("user", FINALIZE_REPAIR_USER_PROMPT),
                    ]
                )
                | self.llm
                | self.parser
            )
            self.codegen_chain = (
                ChatPromptTemplate.from_messages(
                    [SystemMessage(content=CODEGEN_SYSTEM_PROMPT), ("user", CODEGEN_USER_PROMPT)]
                )
                | self.llm
                | self.parser
            )
            self.codegen_repair_chain = (
                ChatPromptTemplate.from_messages(
                    [SystemMessage(content=CODE_REPAIR_SYSTEM_PROMPT), ("user", CODE_REPAIR_USER_PROMPT)]
                )
                | self.llm
                | self.parser
            )

        self.graph = None
        if StateGraph is not None:
            graph_builder = StateGraph(GenerationState)
            graph_builder.add_node("load_context", self.load_context)
            graph_builder.add_node("draft_step", self.draft_tests_text)
            graph_builder.add_node("critique_step", self.critique_tests_text)
            graph_builder.add_node("finalize_step", self.finalize_tests_text)
            graph_builder.add_node("codegen_step", self.generate_test_code)
            graph_builder.add_node("save_outputs", self.save_outputs)

            graph_builder.add_edge(START, "load_context")
            graph_builder.add_edge("load_context", "draft_step")
            graph_builder.add_edge("draft_step", "critique_step")
            graph_builder.add_edge("critique_step", "finalize_step")
            graph_builder.add_edge("finalize_step", "codegen_step")
            graph_builder.add_edge("codegen_step", "save_outputs")
            graph_builder.add_edge("save_outputs", END)

            self.graph = graph_builder.compile()

    @staticmethod
    def _resolve_env_file(env_file: str) -> str:
        raw = Path(env_file)
        if raw.is_file():
            return str(raw)
        fallback = Path(__file__).resolve().parent / env_file
        return str(fallback) if fallback.is_file() else env_file

    @staticmethod
    def _extract_json(text: str) -> dict[str, Any]:
        raw = text.strip()
        fenced = re.search(r"```json\s*(\{.*\})\s*```", raw, flags=re.DOTALL)
        if fenced:
            raw = fenced.group(1).strip()
        else:
            generic = re.search(r"(\{.*\})", raw, flags=re.DOTALL)
            if generic:
                raw = generic.group(1).strip()

        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass

        repaired = re.sub(r",\s*([}\]])", r"\1", raw)
        try:
            return json.loads(repaired)
        except json.JSONDecodeError:
            pass

        pythonish = (
            repaired.replace("null", "None")
            .replace("true", "True")
            .replace("false", "False")
        )
        obj = ast.literal_eval(pythonish)
        if not isinstance(obj, dict):
            raise ValueError("LLM output is not a JSON object")
        return obj

    @staticmethod
    def _sanitize_name(value: str, fallback: str) -> str:
        normalized = re.sub(r"[^a-zA-Z0-9_]+", "_", value.strip().lower())
        normalized = re.sub(r"_+", "_", normalized).strip("_")
        return normalized or fallback

    @staticmethod
    def _is_dangerous_assertion(line: str) -> bool:
        candidate = line.lower()
        blocked_tokens = (
            "import ",
            "__",
            "open(",
            "exec(",
            "eval(",
            "subprocess",
            "os.system(",
            "pathlib.path(",
            "shutil.",
        )
        return any(token in candidate for token in blocked_tokens)

    @staticmethod
    def _assertion_has_only_allowed_names(line: str) -> bool:
        stripped = line.strip()
        if stripped.startswith("assert "):
            expr = stripped[len("assert ") :].strip()
        elif stripped.startswith("if ") and stripped.endswith(":"):
            expr = stripped[len("if ") : -1].strip()
        elif stripped.startswith("elif ") and stripped.endswith(":"):
            expr = stripped[len("elif ") : -1].strip()
        elif stripped.startswith("else:"):
            return True
        else:
            return False
        if not expr:
            return False
        try:
            tree = ast.parse(expr, mode="eval")
        except Exception:
            return False
        allowed_names = {"response", "data", "content_type", "True", "False", "None"}
        allowed_builtins = {
            "len",
            "isinstance",
            "str",
            "int",
            "float",
            "bool",
            "dict",
            "list",
            "set",
            "tuple",
            "min",
            "max",
            "sum",
            "any",
            "all",
            "sorted",
            "abs",
            "round",
        }
        local_vars: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                local_vars.add(node.id)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                if node.id in allowed_names or node.id in allowed_builtins or node.id in local_vars:
                    continue
                return False
        return True

    @staticmethod
    def _sanitize_assertion_lines(lines: list[str]) -> list[str]:
        sanitized: list[str] = []
        allowed_prefixes = ("assert ", "if ", "elif ", "else:")
        for line in lines:
            candidate = str(line).rstrip()
            if not candidate:
                continue
            if LangGraphSemanticTestAgent._is_dangerous_assertion(candidate):
                continue
            stripped = candidate.lstrip()
            if not stripped.startswith(allowed_prefixes):
                continue
            if stripped.startswith(("if ", "elif ", "else:")):
                sanitized.append(candidate)
                continue
            if not LangGraphSemanticTestAgent._assertion_has_only_allowed_names(stripped):
                continue
            sanitized.append(candidate)
        return sanitized

    @staticmethod
    def _is_safe_enrichment_assertion(line: str) -> bool:
        candidate = line.strip()
        if not (
            candidate.startswith("assert ")
            or candidate.startswith("if ")
            or candidate.startswith("elif ")
            or candidate.startswith("else:")
        ):
            return False
        return not LangGraphSemanticTestAgent._is_dangerous_assertion(candidate)

    @staticmethod
    def _sanitize_request_payload(request_obj: Any) -> dict[str, Any]:
        def _normalize_value(value: Any, key_name: str = "") -> Any:
            if isinstance(value, dict):
                return {k: _normalize_value(v, str(k)) for k, v in value.items()}
            if isinstance(value, list):
                return [_normalize_value(item, key_name) for item in value]
            if isinstance(value, str):
                cleaned = value.strip()
                cleaned = cleaned.replace("{UNIQUE}", "__UNIQUE_STRING__")
                if key_name.lower().endswith("email") or "@" in cleaned:
                    if "__UNIQUE_EMAIL" in cleaned:
                        cleaned = "__UNIQUE_EMAIL__"
                    cleaned = cleaned.replace("__UNIQUE_STRING__", "__UNIQUE_EMAIL__")
                    if "__UNIQUE_EMAIL__" in cleaned and cleaned != "__UNIQUE_EMAIL__":
                        cleaned = "__UNIQUE_EMAIL__"
                    cleaned = cleaned.replace(" ", "")
                    if "__UNIQUE_EMAIL__" in cleaned and cleaned.count("@") != 1:
                        cleaned = "__UNIQUE_EMAIL__"
                return cleaned
            return value

        empty: dict[str, Any] = {
            "path_parameters": {},
            "query": {},
            "headers": {},
            "cookies": {},
            "body": None,
        }
        if not isinstance(request_obj, dict):
            return empty

        for key in ("path_parameters", "query", "headers", "cookies"):
            value = request_obj.get(key, {})
            empty[key] = _normalize_value(value, key) if isinstance(value, dict) else {}
        empty["body"] = _normalize_value(request_obj.get("body", None), "body")
        return empty

    @staticmethod
    def _extract_valid_operations(api_spec_text: str) -> list[tuple[str, str]]:
        try:
            spec_obj = yaml.safe_load(api_spec_text) or {}
        except Exception:
            spec_obj = {}
        paths_obj = spec_obj.get("paths", {})
        operations: list[tuple[str, str]] = []
        if isinstance(paths_obj, dict):
            for raw_path, raw_ops in paths_obj.items():
                if not isinstance(raw_path, str) or not isinstance(raw_ops, dict):
                    continue
                path = raw_path if raw_path.startswith("/") else f"/{raw_path}"
                for method in ("get", "post", "put", "patch", "delete", "options", "head"):
                    if method in raw_ops and isinstance(raw_ops[method], dict):
                        operations.append((method.upper(), path))
        # Stable order keeps generated output reproducible.
        return sorted(set(operations), key=lambda x: (x[1], x[0]))

    @staticmethod
    def _strip_code_fences(text: str) -> str:
        raw = text.strip()
        fenced = re.search(r"```(?:python)?\s*(.*?)\s*```", raw, flags=re.DOTALL)
        if fenced:
            return fenced.group(1).strip() + "\n"
        return raw + ("\n" if not raw.endswith("\n") else "")

    @staticmethod
    def _normalize_schemathesis_endpoint_helper(code: str) -> str:
        helper = '''def _endpoint(method: str, path: str):
    """Return a Schemathesis operation for the current installed API."""
    method_key = method.lower()
    candidates = [path]
    if not path.endswith("/"):
        candidates.append(path.rstrip("/") + "/")
    for candidate in candidates:
        operations = schema.get(candidate)
        if operations is None:
            continue
        operation = operations.get(method_key)
        if operation is not None:
            return operation
    raise KeyError(f"Endpoint {method.upper()} {path} not found in the schema.")


'''
        pattern = re.compile(
            r"def _endpoint\(method: str, path: str\):.*?(?=\n@schema\.parametrize\(\))",
            flags=re.DOTALL,
        )
        if pattern.search(code):
            code = pattern.sub(helper, code)
        code = re.sub(
            r"_schema_definition\s*=\s*_load_schema\(SCHEMA_URL\)\s*\n\s*schema\s*=\s*schemathesis\.from_dict\(_schema_definition\)",
            "schema = _load_schema(SCHEMA_URL)",
            code,
        )
        return code

    @staticmethod
    def _looks_like_mojibake(text: str) -> bool:
        if not text:
            return False
        suspicious_tokens = ("Р", "С", "Ð", "Ñ", "â")
        suspicious = sum(text.count(token) for token in suspicious_tokens)
        return suspicious >= max(10, len(text) // 8)

    @staticmethod
    def _validate_generated_code(code: str, filename: str) -> str | None:
        try:
            compile(code, filename, "exec")
        except SyntaxError as exc:
            return f"SyntaxError: {exc}"
        except Exception as exc:
            return f"CompileError: {exc}"

        required_markers = (
            "SCHEMA_PATH",
            'project_docs',
            "api_specification.yaml",
            "SEMANTIC_TRACE_PATH",
            "def _execute_case(",
        )
        missing = [marker for marker in required_markers if marker not in code]
        if missing:
            return "Missing required markers: " + ", ".join(missing)
        return None

    @staticmethod
    def _build_assertion_blocks(assertions: list[str]) -> list[list[str]]:
        blocks: list[list[str]] = []
        i = 0
        while i < len(assertions):
            line = assertions[i]
            stripped = line.lstrip()
            if stripped.startswith("assert "):
                blocks.append([stripped])
                i += 1
                continue
            if stripped.startswith("if "):
                if ":" in stripped and stripped.split(":", 1)[1].strip():
                    blocks.append([stripped])
                    i += 1
                    continue
                block = [stripped]
                i += 1
                while i < len(assertions):
                    nxt = assertions[i]
                    nxt_stripped = nxt.lstrip()
                    nxt_indent = len(nxt) - len(nxt_stripped)
                    if nxt_stripped.startswith("if ") and nxt_indent == 0:
                        break
                    if nxt_stripped.startswith("assert ") and nxt_indent == 0:
                        break
                    if (
                        (nxt_stripped.startswith("assert ") and nxt_indent > 0)
                        or nxt_stripped.startswith("elif ")
                        or nxt_stripped.startswith("else:")
                        or nxt_indent > 0
                    ):
                        block.append(nxt)
                        i += 1
                        continue
                    break
                if len(block) == 1:
                    block.append("    assert True")
                blocks.append(block)
                continue
            i += 1
        return blocks

    @staticmethod
    def _is_status_only_assertion(line: str) -> bool:
        stripped = line.strip()
        if "status_code" not in stripped:
            return False
        non_status_markers = ("data", "content_type", "response.text", "response.json", "len(", "isinstance(")
        return not any(marker in stripped for marker in non_status_markers)

    @staticmethod
    def _has_non_status_assertions(final_tests_json: dict[str, Any]) -> bool:
        tests = final_tests_json.get("tests", [])
        if not isinstance(tests, list):
            return False
        for test in tests:
            if not isinstance(test, dict):
                continue
            assertions = test.get("assertions", [])
            if not isinstance(assertions, list):
                continue
            for line in assertions:
                text = str(line).strip()
                if not text or text.startswith("if "):
                    continue
                if text.startswith("assert ") and not LangGraphSemanticTestAgent._is_status_only_assertion(text):
                    return True
        return False

    @staticmethod
    def _infer_negative_scenario(name: str, focus: str, scenario_kind: str) -> str:
        raw = scenario_kind.strip().lower()
        if raw in {"positive", "negative"}:
            return raw
        hint = f"{name} {focus}".lower()
        negative_tokens = (
            "negative",
            "invalid",
            "missing",
            "duplicate",
            "wrong",
            "unauthorized",
            "forbidden",
            "not_allowed",
            "malformed",
            "reject",
            "extra",
            "error",
        )
        return "negative" if any(token in hint for token in negative_tokens) else "positive"

    @staticmethod
    def _normalize_assertions_for_status_flex(
        assertions: list[str],
        expected_status: list[int],
    ) -> list[str]:
        has_422 = 422 in expected_status
        has_429 = 429 in expected_status
        multi_status = len(set(expected_status)) > 1
        normalized: list[str] = []
        for line in assertions:
            stripped = str(line).strip()
            if not stripped:
                continue
            if stripped.startswith("assert response.status_code ==") and multi_status:
                continue
            if (
                multi_status
                and "unsupported media type" in stripped.lower()
                and not stripped.startswith("if ")
            ):
                normalized.append("if response.status_code == 415:")
                normalized.append(f"    {stripped}")
                normalized.append("if response.status_code != 415:")
                normalized.append("    assert isinstance(data, dict)")
                normalized.append("    assert ('detail' in data) or ('message' in data)")
                continue
            if has_429 and "Too Many Requests" in stripped and not stripped.startswith("if "):
                normalized.append("if response.status_code == 429:")
                normalized.append(f"    {stripped}")
                continue
            if multi_status and "data.get('message')" in stripped and "Invalid email or password" in stripped and not stripped.startswith("if "):
                normalized.append("if response.status_code == 401:")
                normalized.append(f"    {stripped}")
                continue
            if multi_status and 'data.get("message")' in stripped and "Invalid email or password" in stripped and not stripped.startswith("if "):
                normalized.append("if response.status_code == 401:")
                normalized.append(f"    {stripped}")
                continue
            if multi_status and "Unsupported Media Type" in stripped and not stripped.startswith("if "):
                normalized.append("if response.status_code == 415:")
                normalized.append(f"    {stripped}")
                continue
            if has_422 and "data.get('message'" in stripped and ("invalid" in stripped.lower() or "email" in stripped.lower()) and not stripped.startswith("if "):
                normalized.append("if response.status_code != 422:")
                normalized.append(f"    {stripped}")
                normalized.append("if response.status_code == 422:")
                normalized.append("    assert isinstance(data, dict)")
                normalized.append("    assert ('detail' in data) or ('message' in data)")
                continue
            if has_422 and 'data.get("message"' in stripped and ("invalid" in stripped.lower() or "email" in stripped.lower()) and not stripped.startswith("if "):
                normalized.append("if response.status_code != 422:")
                normalized.append(f"    {stripped}")
                normalized.append("if response.status_code == 422:")
                normalized.append("    assert isinstance(data, dict)")
                normalized.append("    assert ('detail' in data) or ('message' in data)")
                continue
            if has_422 and "data.get('message')" in stripped and "==" in stripped and not stripped.startswith("if "):
                normalized.append("if response.status_code != 422:")
                normalized.append(f"    {stripped}")
                normalized.append("if response.status_code == 422:")
                normalized.append("    assert isinstance(data, dict)")
                normalized.append("    assert ('detail' in data) or ('message' in data)")
                continue
            if has_422 and 'data.get("message")' in stripped and "==" in stripped and not stripped.startswith("if "):
                normalized.append("if response.status_code != 422:")
                normalized.append(f"    {stripped}")
                normalized.append("if response.status_code == 422:")
                normalized.append("    assert isinstance(data, dict)")
                normalized.append("    assert ('detail' in data) or ('message' in data)")
                continue
            if "data.get('message')" in stripped and "is not None" in stripped:
                normalized.append("assert isinstance(data, dict)")
                normalized.append("assert ('message' in data) or ('detail' in data)")
                continue
            if 'data.get("message")' in stripped and "is not None" in stripped:
                normalized.append("assert isinstance(data, dict)")
                normalized.append("assert ('message' in data) or ('detail' in data)")
                continue
            if has_422 and ("data['message']" in stripped or 'data["message"]' in stripped) and not stripped.startswith("if "):
                normalized.append("if response.status_code != 422:")
                normalized.append(f"    {stripped}")
                normalized.append("if response.status_code == 422:")
                normalized.append("    assert isinstance(data, dict)")
                normalized.append("    assert ('detail' in data) or ('message' in data)")
                continue
            normalized.append(stripped)
        if not normalized:
            normalized = [
                "assert isinstance(data, dict) or data is None",
            ]
        return normalized

    @staticmethod
    def _resolve_schema_ref(
        schema: Any,
        components_schemas: dict[str, Any],
        seen: set[str] | None = None,
    ) -> Any:
        if not isinstance(schema, dict):
            return schema
        ref = schema.get("$ref")
        if not isinstance(ref, str):
            return schema
        if not ref.startswith("#/components/schemas/"):
            return schema
        key = ref.split("/")[-1]
        if not key:
            return schema
        local_seen = seen or set()
        if key in local_seen:
            return schema
        target = components_schemas.get(key)
        if not isinstance(target, dict):
            return schema
        local_seen = set(local_seen)
        local_seen.add(key)
        return LangGraphSemanticTestAgent._resolve_schema_ref(target, components_schemas, local_seen)

    @staticmethod
    def _extract_schema_fields(
        schema: Any,
        components_schemas: dict[str, Any],
        seen: set[str] | None = None,
    ) -> set[str]:
        if not isinstance(schema, dict):
            return set()
        resolved = LangGraphSemanticTestAgent._resolve_schema_ref(schema, components_schemas, seen)
        if not isinstance(resolved, dict):
            return set()
        fields: set[str] = set()
        properties = resolved.get("properties", {})
        if isinstance(properties, dict):
            fields.update(str(name) for name in properties.keys())
        for union_key in ("allOf", "anyOf", "oneOf"):
            union_items = resolved.get(union_key, [])
            if isinstance(union_items, list):
                for item in union_items:
                    fields.update(
                        LangGraphSemanticTestAgent._extract_schema_fields(item, components_schemas, seen)
                    )
        return fields

    @staticmethod
    def _extract_required_fields(
        schema: Any,
        components_schemas: dict[str, Any],
    ) -> list[str]:
        if not isinstance(schema, dict):
            return []
        resolved = LangGraphSemanticTestAgent._resolve_schema_ref(schema, components_schemas)
        if not isinstance(resolved, dict):
            return []
        required = resolved.get("required", [])
        if isinstance(required, list):
            return [str(item) for item in required if isinstance(item, str)]
        return []

    @staticmethod
    def _select_json_media(content: Any) -> tuple[str | None, dict[str, Any] | None]:
        if not isinstance(content, dict) or not content:
            return None, None
        for media_type, media_cfg in content.items():
            if isinstance(media_type, str) and "json" in media_type.lower() and isinstance(media_cfg, dict):
                return media_type, media_cfg
        media_type, media_cfg = next(iter(content.items()), (None, None))
        if isinstance(media_type, str) and isinstance(media_cfg, dict):
            return media_type, media_cfg
        return None, None

    def _build_operation_contract_index(self, api_spec_text: str) -> dict[tuple[str, str], dict[str, Any]]:
        try:
            spec_obj = yaml.safe_load(api_spec_text) or {}
        except Exception:
            spec_obj = {}
        components = spec_obj.get("components", {}) if isinstance(spec_obj.get("components", {}), dict) else {}
        components_schemas = (
            components.get("schemas", {}) if isinstance(components.get("schemas", {}), dict) else {}
        )
        index: dict[tuple[str, str], dict[str, Any]] = {}
        paths_obj = spec_obj.get("paths", {})
        if not isinstance(paths_obj, dict):
            return index

        for raw_path, ops in paths_obj.items():
            if not isinstance(raw_path, str) or not isinstance(ops, dict):
                continue
            path = raw_path if raw_path.startswith("/") else f"/{raw_path}"
            for method in ("get", "post", "put", "patch", "delete", "options", "head"):
                operation = ops.get(method)
                if not isinstance(operation, dict):
                    continue
                key = (method.upper(), path)
                contract: dict[str, Any] = {
                    "request_body_required": False,
                    "request_content_type": "",
                    "request_schema": {},
                    "request_required_fields": [],
                    "success_statuses": [],
                    "error_statuses": [],
                    "response_fields_by_status": {},
                    "success_response_fields": [],
                    "error_response_fields": [],
                }

                request_body = operation.get("requestBody", {})
                if isinstance(request_body, dict):
                    media_type, media_cfg = self._select_json_media(request_body.get("content", {}))
                    schema = media_cfg.get("schema", {}) if isinstance(media_cfg, dict) else {}
                    contract["request_body_required"] = bool(request_body.get("required", False))
                    contract["request_content_type"] = str(media_type or "")
                    contract["request_schema"] = (
                        self._resolve_schema_ref(schema, components_schemas)
                        if isinstance(schema, dict)
                        else {}
                    )
                    contract["request_required_fields"] = self._extract_required_fields(
                        schema, components_schemas
                    )

                response_fields_by_status: dict[int, list[str]] = {}
                success_statuses: list[int] = []
                error_statuses: list[int] = []
                success_field_set: set[str] = set()
                error_field_set: set[str] = set()

                responses = operation.get("responses", {})
                if isinstance(responses, dict):
                    for raw_code, response_cfg in responses.items():
                        if not isinstance(raw_code, str) or not raw_code.isdigit():
                            continue
                        status = int(raw_code)
                        content_obj = response_cfg.get("content", {}) if isinstance(response_cfg, dict) else {}
                        _, media_cfg = self._select_json_media(content_obj)
                        schema = media_cfg.get("schema", {}) if isinstance(media_cfg, dict) else {}
                        fields = sorted(
                            self._extract_schema_fields(schema, components_schemas)
                        )
                        response_fields_by_status[status] = fields
                        if 200 <= status < 300:
                            success_statuses.append(status)
                            success_field_set.update(fields)
                        elif 400 <= status < 500:
                            error_statuses.append(status)
                            error_field_set.update(fields)

                contract["response_fields_by_status"] = response_fields_by_status
                contract["success_statuses"] = sorted(set(success_statuses))
                contract["error_statuses"] = sorted(set(error_statuses))
                contract["success_response_fields"] = sorted(success_field_set)
                contract["error_response_fields"] = sorted(error_field_set)
                index[key] = contract
        return index

    def _align_expected_status_with_contract(
        self,
        expected_status: list[int],
        scenario_kind: str,
        contract: dict[str, Any],
    ) -> list[int]:
        status_set = {int(code) for code in expected_status if isinstance(code, int)}
        success_statuses = [
            int(code)
            for code in contract.get("success_statuses", [])
            if isinstance(code, int)
        ]
        error_statuses = [
            int(code)
            for code in contract.get("error_statuses", [])
            if isinstance(code, int)
        ]
        if scenario_kind == "positive" and success_statuses:
            status_set = set(success_statuses)
        if scenario_kind == "negative":
            if not any(400 <= code < 500 for code in status_set):
                if error_statuses:
                    status_set.update(error_statuses)
                else:
                    status_set.update({400, 422})
        if not status_set:
            status_set = {200} if scenario_kind == "positive" else {400, 422}
        return sorted(status_set)

    def _align_request_with_contract(
        self,
        request: dict[str, Any],
        scenario_kind: str,
        contract: dict[str, Any],
    ) -> dict[str, Any]:
        aligned = self._sanitize_request_payload(request)
        if scenario_kind != "positive":
            return aligned

        request_schema = contract.get("request_schema", {})
        required_fields = [
            str(field)
            for field in contract.get("request_required_fields", [])
            if isinstance(field, str)
        ]
        has_required_body = bool(contract.get("request_body_required"))
        body = aligned.get("body", None)
        schema_type = request_schema.get("type") if isinstance(request_schema, dict) else None

        if has_required_body and (body is None or body == {}):
            aligned["body"] = self._sample_from_schema(request_schema, "body")
            body = aligned["body"]

        if isinstance(body, dict) and isinstance(request_schema, dict):
            for field in required_fields:
                if field not in body:
                    field_schema = request_schema.get("properties", {}).get(field, {})
                    body[field] = self._sample_from_schema(field_schema, field)
            aligned["body"] = body
        elif has_required_body and schema_type == "object" and not isinstance(body, dict):
            aligned["body"] = self._sample_from_schema(request_schema, "body")

        content_type = str(contract.get("request_content_type", "")).strip()
        if content_type and isinstance(aligned.get("headers"), dict):
            aligned["headers"].setdefault("Content-Type", content_type)
        return aligned

    @staticmethod
    def _extract_data_field_refs(assertion_line: str) -> set[str]:
        refs = set(re.findall(r"data\.get\(\s*['\"]([^'\"]+)['\"]", assertion_line))
        refs.update(re.findall(r"data\[['\"]([^'\"]+)['\"]\]", assertion_line))
        refs.update(re.findall(r"['\"]([^'\"]+)['\"]\s+in\s+data", assertion_line))
        return {str(ref) for ref in refs if isinstance(ref, str)}

    def _prune_assertions_by_contract(
        self,
        assertions: list[str],
        scenario_kind: str,
        expected_status: list[int],
        contract: dict[str, Any],
    ) -> list[str]:
        if not assertions:
            return assertions
        response_fields_by_status = contract.get("response_fields_by_status", {})
        allowed: set[str] = set()
        for code in expected_status:
            if isinstance(code, int):
                allowed.update(
                    str(field)
                    for field in response_fields_by_status.get(code, [])
                    if isinstance(field, str)
                )
        if not allowed:
            if scenario_kind == "positive":
                allowed.update(
                    str(field)
                    for field in contract.get("success_response_fields", [])
                    if isinstance(field, str)
                )
            else:
                allowed.update(
                    str(field)
                    for field in contract.get("error_response_fields", [])
                    if isinstance(field, str)
                )

        generic_allowed = {
            "message",
            "detail",
            "error",
            "errors",
            "token",
            "access_token",
            "jwt",
            "auth_token",
        }
        allowed.update(generic_allowed)
        pruned: list[str] = []
        for line in assertions:
            stripped = str(line).strip()
            if not stripped:
                continue
            refs = self._extract_data_field_refs(stripped)
            if refs and any(ref not in allowed for ref in refs):
                # Skip brittle checks against fields absent from contract.
                continue
            pruned.append(stripped)
        if pruned:
            return pruned
        return ["assert response.status_code < 500"]

    def _quality_validate_generated_file(
        self,
        output_path: Path,
        final_tests_json: dict[str, Any],
    ) -> list[str]:
        errors: list[str] = []
        try:
            code = output_path.read_text(encoding="utf-8")
            compile(code, str(output_path), "exec")
        except Exception as exc:
            return [f"compile_failed: {exc}"]

        try:
            spec = importlib.util.spec_from_file_location("generated_semantic_tests_quality", str(output_path))
            if spec is None or spec.loader is None:
                errors.append("import_smoke_failed: cannot create module spec")
            else:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                loader = getattr(module, "_load_schema", None)
                schema_url = getattr(module, "SCHEMA_URL", "")
                if not callable(loader):
                    errors.append("dry_schema_load_failed: _load_schema missing")
                else:
                    schema_obj = loader(schema_url)
                    if schema_obj is None:
                        errors.append("dry_schema_load_failed: schema loader returned None")
        except Exception as exc:
            errors.append(f"import_smoke_failed: {exc}")

        if not self._has_non_status_assertions(final_tests_json):
            errors.append("semantic_assertion_quality_failed: only status-centric assertions were found")
        return errors

    def _invoke_chain_with_retry(
        self,
        chain: Any,
        payload: dict[str, Any],
        *,
        attempts: int = 3,
        retry_delay_sec: float = 2.0,
    ) -> str:
        if chain is None:
            raise RuntimeError("LLM chain is not initialized")
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                result = chain.invoke(payload)
                return str(result).strip()
            except Exception as exc:
                last_error = exc
                if attempt < attempts:
                    safe_print(
                        f"[WARN] LLM call failed (attempt {attempt}/{attempts}): {type(exc).__name__}"
                    )
                    time.sleep(retry_delay_sec * attempt)
        raise RuntimeError(f"LLM call failed after {attempts} attempts: {last_error}")

    def _tests_json_to_plain_text(self, payload: dict[str, Any]) -> str:
        tests = payload.get("tests", [])
        if not isinstance(tests, list) or not tests:
            return "No tests generated."

        lines: list[str] = []
        for index, test in enumerate(tests, start=1):
            if not isinstance(test, dict):
                continue
            test_id = str(test.get("id", f"T{index:02d}"))
            name = str(test.get("name", f"case_{index}"))
            method = str(test.get("method", "GET")).upper()
            path = str(test.get("path", "/"))
            expected_status = test.get("expected_status", [200])
            focus = str(test.get("focus", "semantic check"))
            lines.append(
                f"{test_id} | {name} | {method} {path} | expected={expected_status} | {focus}"
            )
        return "\n".join(lines).strip()

    @staticmethod
    def _drop_openapi_examples(obj: Any) -> Any:
        if isinstance(obj, dict):
            clean: dict[str, Any] = {}
            for key, value in obj.items():
                if key in {"example", "examples"}:
                    continue
                clean[key] = LangGraphSemanticTestAgent._drop_openapi_examples(value)
            return clean
        if isinstance(obj, list):
            return [LangGraphSemanticTestAgent._drop_openapi_examples(item) for item in obj]
        return obj

    def _normalize_openapi_spec_text(self, api_spec_text: str) -> str:
        try:
            spec_obj = yaml.safe_load(api_spec_text) or {}
        except Exception:
            return api_spec_text
        normalized_obj = self._drop_openapi_examples(spec_obj)
        return yaml.safe_dump(normalized_obj, allow_unicode=True, sort_keys=False)

    def _render_fallback_code(self, project_name: str, final_tests_json: dict[str, Any]) -> str:
        tests = final_tests_json.get("tests", [])
        if not isinstance(tests, list):
            tests = []

        header = textwrap.dedent(
            f"""
            import hashlib
            import base64
            import json
            import os
            from datetime import datetime, timezone
            from pathlib import Path

            import requests
            import schemathesis

            PROJECT_NAME = os.getenv("SEMANTIC_PROJECT", {project_name!r})
            TOOL_VERSION = {AGENT_TOOL_VERSION!r}
            SCHEMA_VERSION = os.getenv("SEMANTIC_TRACE_SCHEMA_VERSION", "v2")
            RUN_ID = os.getenv("SEMANTIC_RUN_ID", "")
            BASE_URL = os.getenv("API_BASE_URL", "http://127.0.0.1:5000")
            SCHEMA_URL = f"{{BASE_URL.rstrip('/')}}/openapi.json"
            SCHEMA_PATH = Path(__file__).resolve().parents[1] / "project_docs" / "api_specification.yaml"
            SEMANTIC_TRACE_PATH = os.getenv("SEMANTIC_TRACE_PATH", "")
            SEMANTIC_TRACE_VARIANT = os.getenv("SEMANTIC_TRACE_VARIANT", "unknown")
            SEMANTIC_REDACTION_POLICY = os.getenv("SEMANTIC_REDACTION_POLICY", "strict").strip().lower()
            EMIT_ASSERTION_EVENTS = os.getenv("SEMANTIC_EMIT_ASSERTION_EVENTS", "1").strip().lower() not in {{"0", "false", "no"}}
            SENSITIVE_KEY_TOKENS = (
                "password",
                "token",
                "secret",
                "authorization",
                "cookie",
                "email",
            )
            _RUN_UNIQ = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
            _STATE = {{}}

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
                        return {{}}
                    payload_part = parts[1]
                    payload_part += "=" * (-len(payload_part) % 4)
                    raw = base64.urlsafe_b64decode(payload_part.encode("utf-8"))
                    parsed = json.loads(raw.decode("utf-8"))
                    return parsed if isinstance(parsed, dict) else {{}}
                except Exception:
                    return {{}}

            def _materialize_dynamic_values(value):
                if isinstance(value, dict):
                    return {{k: _materialize_dynamic_values(v) for k, v in value.items()}}
                if isinstance(value, list):
                    return [_materialize_dynamic_values(v) for v in value]
                if isinstance(value, str):
                    token = _STATE.get("bearer_token", "test-token")
                    replacements = {{
                        "__UNIQUE_EMAIL__": f"user_{{_RUN_UNIQ}}@example.com",
                        "__UNIQUE_STRING__": f"value_{{_RUN_UNIQ}}",
                        "__UNIQUE_PASSWORD__": f"StrongPass!{{_RUN_UNIQ}}",
                    }}
                    rendered = value
                    for marker, marker_value in replacements.items():
                        if marker in rendered:
                            rendered = rendered.replace(marker, marker_value)
                    if "__BEARER_TOKEN__" in rendered:
                        if rendered.strip() == "__BEARER_TOKEN__":
                            rendered = f"Bearer {{token}}"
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
                    redacted = {{}}
                    rules = set()
                    for key, item in value.items():
                        key_text = str(key)
                        next_path = (f"{{key_path}}.{{key_text}}" if key_path else key_text).lower()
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
                        clean_item, item_rules = _redact_payload(item, f"{{key_path}}[{{idx}}]")
                        redacted_list.append(clean_item)
                        rules.update(item_rules)
                    return redacted_list, rules
                if isinstance(value, str) and "email" in key_path.lower() and "@" in value:
                    return "***REDACTED***", {{"email"}}
                return value, set()

            def _empty_test_meta():
                return {{
                    "test_id": "",
                    "test_name": "",
                    "scenario_kind": "",
                    "operation": "",
                    "assertion_id": "",
                    "assertion_text": "",
                }}

            def _empty_request_meta():
                return {{
                    "method": "",
                    "path": "",
                    "headers": {{}},
                    "query": {{}},
                    "body_preview": "",
                    "fingerprint": "",
                    "redaction_applied": False,
                    "redaction_rules": [],
                }}

            def _empty_expected():
                return {{
                    "status_codes": [],
                    "assertions_expected": 0,
                    "focus": "",
                }}

            def _empty_actual():
                return {{
                    "status": -1,
                    "content_type": "",
                    "body_preview": "",
                    "response_fingerprint": "",
                    "redaction_applied": False,
                    "redaction_rules": [],
                }}

            def _empty_result():
                return {{
                    "status": "unknown",
                    "failure_reason": "",
                    "assertions_passed": 0,
                    "assertions_failed": 0,
                }}

            def _empty_diagnostics():
                return {{
                    "stage": "",
                    "operation": "",
                    "error_type": "",
                    "message": "",
                }}

            def _trace_event(event_type, test_meta=None, request_meta=None, expected=None, actual=None, result=None, diagnostics=None):
                if not SEMANTIC_TRACE_PATH:
                    return
                payload = {{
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
                }}
                with open(SEMANTIC_TRACE_PATH, "a", encoding="utf-8", errors="replace") as fh:
                    fh.write(json.dumps(payload, ensure_ascii=False) + "\\n")

            def _merge_request(request_override):
                request = {{
                    "path_parameters": {{}},
                    "query": {{}},
                    "headers": {{}},
                    "cookies": {{}},
                    "body": None,
                }}
                if not isinstance(request_override, dict):
                    return request
                for key in ("path_parameters", "query", "headers", "cookies"):
                    value = request_override.get(key, {{}})
                    request[key] = value if isinstance(value, dict) else {{}}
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
                for key, value in (path_parameters or {{}}).items():
                    rendered = rendered.replace("{{" + str(key) + "}}", str(value))
                return rendered

            def _build_request_meta(method, path_value, request_obj):
                headers = request_obj.get("headers", {{}}) if isinstance(request_obj.get("headers", {{}}), dict) else {{}}
                query = request_obj.get("query", {{}}) if isinstance(request_obj.get("query", {{}}), dict) else {{}}
                body = request_obj.get("body", None)
                red_headers, header_rules = _redact_payload(headers, "request.headers")
                red_query, query_rules = _redact_payload(query, "request.query")
                red_body, body_rules = _redact_payload(body, "request.body")
                all_rules = sorted(set(header_rules).union(query_rules).union(body_rules))
                return {{
                    "method": str(method).upper(),
                    "path": str(path_value),
                    "headers": red_headers if isinstance(red_headers, dict) else {{}},
                    "query": red_query if isinstance(red_query, dict) else {{}},
                    "body_preview": _clip(red_body),
                    "fingerprint": _fingerprint(
                        {{
                            "method": str(method).upper(),
                            "path": str(path_value),
                            "headers": red_headers,
                            "query": red_query,
                            "body": red_body,
                        }}
                    ),
                    "redaction_applied": bool(all_rules),
                    "redaction_rules": all_rules,
                }}

            def _build_actual_meta(response, data, content_type):
                body_source = data if data is not None else getattr(response, "text", "")
                red_body, body_rules = _redact_payload(body_source, "response.body")
                status_code = getattr(response, "status_code", -1)
                try:
                    status_value = int(status_code)
                except Exception:
                    status_value = -1
                return {{
                    "status": status_value,
                    "content_type": str(content_type or ""),
                    "body_preview": _clip(red_body),
                    "response_fingerprint": _fingerprint(
                        {{
                            "status": status_value,
                            "content_type": str(content_type or ""),
                            "body": red_body,
                        }}
                    ),
                    "redaction_applied": bool(body_rules),
                    "redaction_rules": sorted(body_rules),
                }}

            def _call_api(method, path, request_override):
                request_obj = _merge_request(request_override)
                path_value = _render_path(path, request_obj.get("path_parameters", {{}}))
                url = BASE_URL.rstrip("/") + path_value
                kwargs = {{
                    "params": request_obj.get("query", {{}}),
                    "headers": request_obj.get("headers", {{}}),
                    "cookies": request_obj.get("cookies", {{}}),
                    "timeout": 20,
                }}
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
                operation = f"{{method.upper()}} {{path}}"
                request_meta = _empty_request_meta()
                actual_meta = _empty_actual()
                expected = {{
                    "status_codes": [int(code) for code in expected_statuses],
                    "assertions_expected": 0,
                    "focus": "",
                }}
                diagnostics = {{
                    "stage": "start",
                    "operation": operation,
                    "error_type": "",
                    "message": "",
                }}
                test_meta_base = {{
                    "test_id": str(test_id),
                    "test_name": str(test_name),
                    "scenario_kind": str(scenario_kind),
                    "operation": operation,
                    "assertion_id": "",
                    "assertion_text": "",
                }}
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
                    result={{
                        "status": "started",
                        "failure_reason": "",
                        "assertions_passed": 0,
                        "assertions_failed": 0,
                    }},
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
                        result={{
                            "status": "pass" if passed else "fail",
                            "failure_reason": str(reason or ""),
                            "assertions_passed": 1 if passed else 0,
                            "assertions_failed": 0 if passed else 1,
                        }},
                        diagnostics={{
                            "stage": "assertion",
                            "operation": operation,
                            "error_type": "AssertionError" if not passed else "",
                            "message": str(reason or ""),
                        }},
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
                        result={{
                            "status": "http_ok",
                            "failure_reason": "",
                            "assertions_passed": 0,
                            "assertions_failed": 0,
                        }},
                        diagnostics={{
                            "stage": "http_call",
                            "operation": operation,
                            "error_type": "",
                            "message": "",
                        }},
                    )
                    _capture_state(method, path, response, data)

                    _status_assertion = "response.status_code < 500"
                    try:
                        assert response.status_code < 500, f"Unexpected 5xx: {{response.status_code}}"
                        _record_assertion("status_lt_500", _status_assertion, True, "")
                    except AssertionError as status_exc:
                        _record_assertion("status_lt_500", _status_assertion, False, str(status_exc))
                        raise

                    _expected_status_assertion = "response.status_code in expected_statuses"
                    try:
                        assert response.status_code in expected_statuses, (
                            f"Expected status in {{expected_statuses}}, got {{response.status_code}}"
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
                        failure_reason = f"{{type(exc).__name__}}: {{exc}}"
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
                        result={{
                            "status": result_status,
                            "failure_reason": str(failure_reason),
                            "assertions_passed": int(assertions_passed),
                            "assertions_failed": int(assertions_failed),
                        }},
                        diagnostics=diagnostics,
                    )

            def test_schema_loads_from_url_or_file():
                assert schema is not None
            """
        ).strip()
        lines: list[str] = [header, ""]

        for index, test in enumerate(tests, start=1):
            if not isinstance(test, dict):
                continue
            method = str(test.get("method", "GET")).upper().strip() or "GET"
            path = str(test.get("path", "/")).strip() or "/"
            if not path.startswith("/"):
                path = "/" + path
            scenario_kind = str(test.get("scenario_kind", "positive")).strip() or "positive"
            test_id = str(test.get("id", f"T{index:02d}")).strip() or f"T{index:02d}"
            test_name = self._sanitize_name(str(test.get("name", "")), f"case_{index}")
            func_name = f"test_semantic_{index:02d}_{test_name}"
            request_literal = repr(self._sanitize_request_payload(test.get("request", {})))

            expected_status = test.get("expected_status", [200, 422])
            status_values: list[int] = []
            if isinstance(expected_status, list):
                for value in expected_status:
                    try:
                        status_values.append(int(value))
                    except Exception:
                        continue
            if not status_values:
                status_values = [200, 422]
            status_values = sorted(set(status_values))
            assertions = self._sanitize_assertion_lines(test.get("assertions", []))
            if not assertions:
                assertions = [
                    "assert response.status_code < 500",
                    "if 'json' in content_type and response.status_code < 400: assert data is not None",
                ]

            lines.append(f"def {func_name}():")
            lines.append(f"    request_override = {request_literal}")
            lines.append(f"    expected_statuses = {tuple(status_values)}")
            lines.append("    def _semantic_check(response, data, content_type, record_assertion):")
            assertion_idx = 1
            for block in self._build_assertion_blocks(assertions):
                base_indent = "        "
                assertion_id = f"{test_id}_A{assertion_idx:02d}"
                assertion_idx += 1
                assertion_text = "\\n".join(line.rstrip() for line in block)
                lines.append(f"{base_indent}_assertion_text = {assertion_text!r}")
                lines.append(f"{base_indent}try:")
                for block_index, raw_line in enumerate(block):
                    stripped_line = raw_line.lstrip()
                    leading_spaces = max(0, len(raw_line) - len(stripped_line))
                    normalized_spaces = 0 if block_index == 0 else leading_spaces
                    rendered = (" " * normalized_spaces) + stripped_line
                    lines.append(f"{base_indent}    {rendered}")
                lines.append(
                    f"{base_indent}    record_assertion({assertion_id!r}, _assertion_text, True, \"\")"
                )
                lines.append(f"{base_indent}except AssertionError as _assert_exc:")
                lines.append(
                    f"{base_indent}    record_assertion({assertion_id!r}, _assertion_text, False, str(_assert_exc) or _assertion_text)"
                )
                lines.append(f"{base_indent}    raise")
            lines.append("    _execute_case(")
            lines.append(f"        test_id={test_id!r},")
            lines.append(f"        test_name={test_name!r},")
            lines.append(f"        scenario_kind={scenario_kind!r},")
            lines.append(f"        method={method!r},")
            lines.append(f"        path={path!r},")
            lines.append("        request_override=request_override,")
            lines.append("        expected_statuses=expected_statuses,")
            lines.append("        semantic_check=_semantic_check,")
            lines.append("    )")
            lines.append("")

        code = "\n".join(lines).strip() + "\n"
        compile(code, self.output_filename, "exec")
        return code

    def _normalize_final_tests(
        self,
        payload: dict[str, Any],
        valid_operations: list[tuple[str, str]] | None = None,
        api_spec_text: str | None = None,
    ) -> dict[str, Any]:
        valid_ops = valid_operations or []
        valid_ops_set = {(m.upper(), p if p.startswith("/") else f"/{p}") for m, p in valid_ops}
        operation_contracts = self._build_operation_contract_index(api_spec_text or "")

        def _choose_valid_operation(
            method: str,
            path: str,
            scenario_kind: str,
            focus: str,
            name: str,
        ) -> tuple[str, str]:
            normalized_path = path if path.startswith("/") else f"/{path}"
            normalized_method = method.upper()
            if not valid_ops_set:
                return normalized_method, normalized_path
            if (normalized_method, normalized_path) in valid_ops_set:
                return normalized_method, normalized_path

            # Keep path if possible. For negative / method-not-allowed scenarios,
            # preserve the non-existing method intentionally.
            path_methods = sorted([m for (m, p) in valid_ops_set if p == normalized_path])
            if path_methods:
                scenario_hint = " ".join([scenario_kind.lower(), focus.lower(), name.lower()])
                if "negative" in scenario_hint or "method" in scenario_hint or "not_allowed" in scenario_hint:
                    return normalized_method, normalized_path
                return path_methods[0], normalized_path

            # Fall back to first valid operation from schema
            fallback_method, fallback_path = sorted(valid_ops_set, key=lambda x: (x[1], x[0]))[0]
            return fallback_method, fallback_path

        raw_tests = payload.get("tests", [])
        normalized_tests: list[dict[str, Any]] = []
        for index, item in enumerate(raw_tests):
            if not isinstance(item, dict):
                continue

            test_id = str(item.get("id", f"T{index+1:02d}")).strip() or f"T{index+1:02d}"
            name = self._sanitize_name(str(item.get("name", "")), f"semantic_case_{index+1}")
            method = str(item.get("method", "GET")).upper().strip()
            path = str(item.get("path", "/")).strip()
            focus = str(item.get("focus", "semantic behavior mismatch")).strip()
            scenario_kind = self._infer_negative_scenario(
                name,
                focus,
                str(item.get("scenario_kind", "")),
            )
            request = self._sanitize_request_payload(item.get("request", {}))

            expected_status_raw = item.get("expected_status", [200])
            expected_status: list[int] = []
            if isinstance(expected_status_raw, list):
                for status in expected_status_raw:
                    try:
                        expected_status.append(int(status))
                    except Exception:
                        continue
            if not expected_status:
                expected_status = [200]
            hint = f"{name} {focus}".lower()
            expected_status_set = set(expected_status)
            if scenario_kind == "negative":
                validation_hint_tokens = ("missing", "invalid", "malformed", "extra", "content", "format", "empty")
                if any(token in hint for token in validation_hint_tokens):
                    expected_status_set.update({422})
                if "content_type" in hint or "content-type" in hint or "non-json" in hint:
                    expected_status_set.update({400, 415, 422})
                if "extra" in hint or "unknown field" in hint:
                    expected_status_set.update({200, 201, 204, 400, 422})
            expected_status = sorted(expected_status_set)

            assertions_raw = item.get("assertions", [])
            assertions = self._sanitize_assertion_lines(
                assertions_raw if isinstance(assertions_raw, list) else []
            )
            if not assertions:
                assertions = [
                    "assert response.status_code < 500",
                    "if 'json' in content_type and response.status_code < 400: assert data is not None",
                ]

            if not path.startswith("/"):
                path = "/" + path
            if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"}:
                method = "GET"
            method, path = _choose_valid_operation(method, path, scenario_kind, focus, name)
            contract = operation_contracts.get((method, path), {})
            request = self._align_request_with_contract(request, scenario_kind, contract)
            expected_status = self._align_expected_status_with_contract(
                expected_status,
                scenario_kind,
                contract,
            )
            assertions = self._normalize_assertions_for_status_flex(assertions, expected_status)
            assertions = self._prune_assertions_by_contract(
                assertions,
                scenario_kind,
                expected_status,
                contract,
            )

            normalized_tests.append(
                {
                    "id": test_id,
                    "name": name,
                    "method": method,
                    "path": path,
                    "scenario_kind": scenario_kind,
                    "focus": focus,
                    "request": request,
                    "expected_status": expected_status,
                    "assertions": assertions,
                }
            )

        if not normalized_tests:
            normalized_tests.append(
                {
                    "id": "T01",
                    "name": "semantic_fallback",
                    "method": "GET",
                    "path": "/",
                    "scenario_kind": "positive",
                    "focus": "fallback semantic check",
                    "request": {
                        "path_parameters": {},
                        "query": {},
                        "headers": {},
                        "cookies": {},
                        "body": None,
                    },
                    "expected_status": [200, 404],
                    "assertions": [
                        "assert response.status_code < 500",
                        "if 'json' in content_type and response.status_code < 400: assert data is not None",
                    ],
                }
            )

        return {"tests": normalized_tests}

    @staticmethod
    def _sample_from_schema(schema: Any, field_name: str = "value") -> Any:
        if not isinstance(schema, dict):
            return "sample_value"
        if "example" in schema:
            return schema["example"]
        if "default" in schema:
            return schema["default"]
        if "const" in schema:
            return schema["const"]
        if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
            return schema["enum"][0]
        schema_type = schema.get("type")
        fmt = str(schema.get("format", "")).lower()
        if schema_type == "string":
            min_len = int(schema.get("minLength", 1) or 1)
            max_len_raw = schema.get("maxLength")
            max_len = int(max_len_raw) if isinstance(max_len_raw, int) and max_len_raw > 0 else max(min_len, 24)
            if fmt == "email":
                return "__UNIQUE_EMAIL__"
            if fmt in {"uuid", "guid"}:
                return "11111111-1111-1111-1111-111111111111"
            if "password" in field_name.lower():
                return "__UNIQUE_PASSWORD__"
            if "name" in field_name.lower():
                return "Test User"
            if "token" in field_name.lower() or "auth" in field_name.lower():
                return "__BEARER_TOKEN__"
            sample = f"{field_name}_value"
            if len(sample) < min_len:
                sample = sample + ("x" * (min_len - len(sample)))
            return sample[:max_len]
        if schema_type == "integer":
            minimum = schema.get("minimum")
            exclusive_min = schema.get("exclusiveMinimum")
            if isinstance(minimum, int):
                return minimum
            if isinstance(exclusive_min, int):
                return exclusive_min + 1
            return 1
        if schema_type == "number":
            minimum = schema.get("minimum")
            exclusive_min = schema.get("exclusiveMinimum")
            if isinstance(minimum, (int, float)):
                return float(minimum)
            if isinstance(exclusive_min, (int, float)):
                return float(exclusive_min) + 1.0
            return 1.5
        if schema_type == "boolean":
            return True
        if schema_type == "array":
            return [LangGraphSemanticTestAgent._sample_from_schema(schema.get("items", {}), field_name)]
        if schema_type == "object":
            result: dict[str, Any] = {}
            props = schema.get("properties", {})
            required = schema.get("required", [])
            if isinstance(props, dict):
                for prop_name, prop_schema in props.items():
                    if required and prop_name not in required:
                        continue
                    result[prop_name] = LangGraphSemanticTestAgent._sample_from_schema(
                        prop_schema, prop_name
                    )
            return result
        return "sample_value"

    @staticmethod
    def _invalid_from_valid(value: Any) -> Any:
        if isinstance(value, bool):
            return "invalid_boolean"
        if isinstance(value, int):
            return "invalid_int"
        if isinstance(value, float):
            return "invalid_number"
        if isinstance(value, dict):
            return []
        if isinstance(value, list):
            return {}
        if value is None:
            return "unexpected_non_null"
        return 12345

    @staticmethod
    def _extract_status_codes(operation: dict[str, Any], prefer_success: bool) -> list[int]:
        responses = operation.get("responses", {})
        parsed: list[int] = []
        if isinstance(responses, dict):
            for raw_code in responses.keys():
                if isinstance(raw_code, str) and raw_code.isdigit():
                    parsed.append(int(raw_code))
        if prefer_success:
            success = sorted([code for code in parsed if 200 <= code < 300])
            if success:
                return success[:3]
            fallback = sorted([code for code in parsed if code < 500])
            return fallback[:3] or [200]
        errors = sorted([code for code in parsed if 400 <= code < 500])
        return errors[:4] or [400, 422]

    def _build_request_candidates(
        self,
        operation: dict[str, Any],
        path: str,
        security_schemes: dict[str, Any] | None = None,
        global_security: list[Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        positive = {"path_parameters": {}, "query": {}, "headers": {}, "cookies": {}, "body": None}
        negative = {"path_parameters": {}, "query": {}, "headers": {}, "cookies": {}, "body": None}
        neg_reason = "validation_negative"

        parameters = operation.get("parameters", [])
        if isinstance(parameters, list):
            for parameter in parameters:
                if not isinstance(parameter, dict):
                    continue
                location = str(parameter.get("in", "")).strip().lower()
                name = str(parameter.get("name", "")).strip()
                required = bool(parameter.get("required", False))
                if not name or not location:
                    continue
                value = self._sample_from_schema(parameter.get("schema", {}), name)
                if location == "path":
                    positive["path_parameters"][name] = value
                    negative["path_parameters"][name] = value
                elif location == "query":
                    if required:
                        positive["query"][name] = value
                    negative["query"][name] = value
                elif location == "header":
                    if required:
                        positive["headers"][name] = value
                    negative["headers"][name] = value
                elif location == "cookie":
                    if required:
                        positive["cookies"][name] = value
                    negative["cookies"][name] = value

        request_body = operation.get("requestBody", {})
        if isinstance(request_body, dict):
            content = request_body.get("content", {})
            if isinstance(content, dict):
                media_type, media_cfg = next(iter(content.items()), (None, None))
                if media_type and isinstance(media_cfg, dict):
                    body_schema = media_cfg.get("schema", {})
                    sample_body = self._sample_from_schema(body_schema, "body")
                    positive["body"] = sample_body
                    negative["headers"]["Content-Type"] = media_type
                    if "json" in media_type.lower():
                        positive["headers"]["Content-Type"] = media_type
                    if isinstance(sample_body, dict) and sample_body:
                        required_fields = body_schema.get("required", []) if isinstance(body_schema, dict) else []
                        target_field = None
                        if isinstance(required_fields, list):
                            for field in required_fields:
                                if field in sample_body:
                                    target_field = field
                                    break
                        if target_field is None:
                            target_field = next(iter(sample_body.keys()))
                        trimmed = dict(sample_body)
                        trimmed.pop(target_field, None)
                        if trimmed:
                            negative["body"] = trimmed
                            neg_reason = "missing_required_body_field"
                        else:
                            invalid = dict(sample_body)
                            invalid[target_field] = self._invalid_from_valid(sample_body[target_field])
                            negative["body"] = invalid
                            neg_reason = "wrong_body_field_type"
                    else:
                        negative["body"] = self._invalid_from_valid(sample_body)
                        neg_reason = "invalid_body_type"

        schemes = security_schemes if isinstance(security_schemes, dict) else {}
        security_requirements = operation.get("security")
        if security_requirements is None:
            security_requirements = global_security if isinstance(global_security, list) else []
        if isinstance(security_requirements, list):
            for req in security_requirements:
                if not isinstance(req, dict):
                    continue
                for scheme_name in req.keys():
                    scheme = schemes.get(scheme_name, {})
                    if not isinstance(scheme, dict):
                        continue
                    scheme_type = str(scheme.get("type", "")).lower()
                    if scheme_type == "http" and str(scheme.get("scheme", "")).lower() == "bearer":
                        positive["headers"]["Authorization"] = "__BEARER_TOKEN__"
                    elif scheme_type == "apiKey":
                        api_key_name = str(scheme.get("name", "X-API-Key"))
                        location = str(scheme.get("in", "header")).lower()
                        if location == "query":
                            positive["query"][api_key_name] = "__UNIQUE_STRING__"
                        elif location == "cookie":
                            positive["cookies"][api_key_name] = "__UNIQUE_STRING__"
                        else:
                            positive["headers"][api_key_name] = "__UNIQUE_STRING__"

        if "{" in path and not positive["path_parameters"]:
            for placeholder in re.findall(r"\{([^}]+)\}", path):
                positive["path_parameters"][placeholder] = "1"
                negative["path_parameters"][placeholder] = "1"
        return positive, negative, neg_reason

    def _merge_llm_assertions(
        self,
        base_payload: dict[str, Any],
        llm_payload: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if not llm_payload:
            return base_payload
        llm_tests = llm_payload.get("tests", [])
        if not isinstance(llm_tests, list):
            return base_payload
        map_by_operation: dict[tuple[str, str], list[str]] = {}
        for item in llm_tests:
            if not isinstance(item, dict):
                continue
            method = str(item.get("method", "")).upper().strip()
            path = str(item.get("path", "")).strip()
            if not method or not path:
                continue
            if not path.startswith("/"):
                path = "/" + path
            lines = [
                line
                for line in self._sanitize_assertion_lines(item.get("assertions", []))
                if self._is_safe_enrichment_assertion(line)
            ]
            if lines:
                map_by_operation.setdefault((method, path), []).extend(lines)

        merged: list[dict[str, Any]] = []
        for test in base_payload.get("tests", []):
            if not isinstance(test, dict):
                continue
            key = (str(test.get("method", "")).upper(), str(test.get("path", "")))
            existing = self._sanitize_assertion_lines(test.get("assertions", []))
            enriched = map_by_operation.get(key, [])
            test["assertions"] = list(dict.fromkeys(existing + enriched)) or [
                "assert response.status_code < 500"
            ]
            merged.append(test)
        return {"tests": merged}

    def _build_minimal_tests_from_spec(self, api_spec_text: str) -> dict[str, Any]:
        try:
            spec_obj = yaml.safe_load(api_spec_text) or {}
        except Exception:
            spec_obj = {}

        paths_obj = spec_obj.get("paths", {})
        components = spec_obj.get("components", {}) if isinstance(spec_obj.get("components", {}), dict) else {}
        security_schemes = components.get("securitySchemes", {}) if isinstance(components.get("securitySchemes", {}), dict) else {}
        global_security = spec_obj.get("security", []) if isinstance(spec_obj.get("security", []), list) else []
        tests: list[dict[str, Any]] = []
        index = 1
        if isinstance(paths_obj, dict):
            for raw_path, operations in paths_obj.items():
                if not isinstance(raw_path, str) or not isinstance(operations, dict):
                    continue
                path = raw_path if raw_path.startswith("/") else f"/{raw_path}"
                for method in ("get", "post", "put", "patch", "delete", "options", "head"):
                    operation = operations.get(method)
                    if not isinstance(operation, dict):
                        continue
                    positive_req, negative_req, neg_reason = self._build_request_candidates(
                        operation,
                        path,
                        security_schemes=security_schemes,
                        global_security=global_security,
                    )
                    tests.append(
                        {
                            "id": f"T{index:02d}",
                            "name": f"positive_{method}_{self._sanitize_name(path, 'root')}",
                            "method": method.upper(),
                            "path": path,
                            "scenario_kind": "positive",
                            "focus": "positive semantic check from OpenAPI contract",
                            "request": positive_req,
                            "expected_status": self._extract_status_codes(operation, prefer_success=True),
                            "assertions": [
                                "assert response.status_code < 500",
                                "if response.status_code < 400 and 'json' in content_type: assert data is not None",
                                "if response.status_code < 400 and isinstance(data, dict): assert len(data) >= 1",
                            ],
                        }
                    )
                    index += 1

                    if self.max_tests_per_operation >= 2:
                        tests.append(
                            {
                                "id": f"T{index:02d}",
                                "name": f"negative_{method}_{self._sanitize_name(path, 'root')}",
                                "method": method.upper(),
                                "path": path,
                                "scenario_kind": "negative",
                                "focus": f"negative semantic check ({neg_reason})",
                                "request": negative_req,
                                "expected_status": self._extract_status_codes(operation, prefer_success=False),
                                "assertions": [
                                    "assert response.status_code < 500",
                                    "if response.status_code >= 400 and 'json' in content_type and isinstance(data, dict): assert bool(data)",
                                    "if 'json' in content_type and isinstance(data, dict): assert all(k is not None for k in data.keys())",
                                ],
                            }
                        )
                        index += 1
                    if len(tests) >= 80:
                        break
                if len(tests) >= 80:
                    break

        if not tests:
            tests = [
                {
                    "id": "T01",
                    "name": "minimal_root_fallback",
                    "method": "GET",
                    "path": "/",
                    "scenario_kind": "positive",
                    "focus": "minimal root fallback test",
                    "request": {"path_parameters": {}, "query": {}, "headers": {}, "cookies": {}, "body": None},
                    "expected_status": [200, 404, 422],
                    "assertions": [
                        "assert response.status_code < 500",
                        "if 'json' in content_type and response.status_code < 400: assert data is not None",
                    ],
                }
            ]
        return {"tests": tests}

    @staticmethod
    def _iter_project_dirs(projects_root: Path) -> list[Path]:
        return sorted(
            p
            for p in projects_root.iterdir()
            if p.is_dir()
            and p.name.endswith("-Python-FastAPI")
            and (p / "project_docs" / "api_specification.yaml").exists()
        )

    def load_context(self, state: GenerationState) -> GenerationState:
        project_dir = Path(state["project_dir"]).resolve()
        spec_path = project_dir / "project_docs" / "api_specification.yaml"
        description_path = project_dir / "project_docs" / "project_description.json"

        if not spec_path.exists():
            raise FileNotFoundError(f"OpenAPI spec not found: {spec_path}")
        if not description_path.exists():
            raise FileNotFoundError(f"Project description not found: {description_path}")

        spec_text = spec_path.read_text(encoding="utf-8")
        normalized_spec_text = self._normalize_openapi_spec_text(spec_text)
        spec_obj = yaml.safe_load(normalized_spec_text) or {}
        project_name = str(spec_obj.get("info", {}).get("title", project_dir.name)).strip() or project_dir.name
        valid_operations = self._extract_valid_operations(normalized_spec_text)

        description_obj = json.loads(description_path.read_text(encoding="utf-8"))
        short_description = str(description_obj.get("short_description", "")).strip()
        extended_description = str(description_obj.get("extended_description", "")).strip()

        selected_description = extended_description or short_description or str(
            spec_obj.get("info", {}).get("description", "")
        ).strip()
        selected_source = "extended_description"
        if not extended_description:
            selected_source = "short_description"
        if self._looks_like_mojibake(selected_description) and short_description:
            selected_description = short_description
            selected_source = "short_description_fallback_due_to_encoding"

        return {
            "project_dir": str(project_dir),
            "project_name": project_name,
            "api_spec_text": spec_text,
            "normalized_api_spec_text": normalized_spec_text,
            "short_description": short_description,
            "extended_description": extended_description,
            "selected_description": selected_description,
            "selected_description_source": selected_source,
            "valid_operations": valid_operations,
        }

    def draft_tests_text(self, state: GenerationState) -> GenerationState:
        draft = self._invoke_chain_with_retry(
            self.draft_chain,
            {
                "project_name": state["project_name"],
                "project_description": state["selected_description"],
                "api_spec_yaml": state["api_spec_text"],
            },
        )
        return {"draft_tests_text": draft}

    def critique_tests_text(self, state: GenerationState) -> GenerationState:
        critique = self._invoke_chain_with_retry(
            self.critique_chain,
            {
                "project_name": state["project_name"],
                "project_description": state["selected_description"],
                "api_spec_yaml": state["api_spec_text"],
                "draft_tests_text": state["draft_tests_text"],
            },
        )
        return {"critique_text": critique}

    def finalize_tests_text(self, state: GenerationState) -> GenerationState:
        raw_final = self._invoke_chain_with_retry(
            self.finalize_chain,
            {
                "project_name": state["project_name"],
                "project_description": state["selected_description"],
                "api_spec_yaml": state["api_spec_text"],
                "draft_tests_text": state["draft_tests_text"],
                "critique_text": state["critique_text"],
            },
        )
        try:
            usable_payload = self._extract_json(raw_final)
        except Exception:
            repaired_final = self._invoke_chain_with_retry(
                self.finalize_repair_chain,
                {"raw_candidate": raw_final},
            )
            usable_payload = self._extract_json(repaired_final)
        if not isinstance(usable_payload, dict) or not isinstance(usable_payload.get("tests", []), list) or not usable_payload.get("tests"):
            raise ValueError("LLM finalize step did not produce a usable tests payload.")

        normalized_payload = self._normalize_final_tests(
            usable_payload,
            valid_operations=state.get("valid_operations"),
            api_spec_text=state.get("normalized_api_spec_text"),
        )
        return {
            "final_tests_json": normalized_payload,
            "final_tests_text": json.dumps(normalized_payload, ensure_ascii=False, indent=2),
        }

    def generate_test_code(self, state: GenerationState) -> GenerationState:
        final_tests_json = json.dumps(state["final_tests_json"], ensure_ascii=False, indent=2)
        generated = self._invoke_chain_with_retry(
            self.codegen_chain,
            {
                "project_name": state["project_name"],
                "final_tests_json": final_tests_json,
            },
        )
        code = self._normalize_schemathesis_endpoint_helper(
            self._strip_code_fences(generated)
        )

        validation_error: str | None = None
        for attempt in range(self.repair_attempts + 1):
            validation_error = self._validate_generated_code(code, self.output_filename)
            if not validation_error:
                break
            if attempt >= self.repair_attempts:
                raise ValueError(f"Generated code is invalid after LLM repairs: {validation_error}")
            repaired = self._invoke_chain_with_retry(
                self.codegen_repair_chain,
                {
                    "validation_error": validation_error,
                    "current_code": code,
                    "final_tests_json": final_tests_json,
                },
            )
            code = self._normalize_schemathesis_endpoint_helper(
                self._strip_code_fences(repaired)
            )

        return {"generated_code": code}

    def save_outputs(self, state: GenerationState) -> GenerationState:
        project_dir = Path(state["project_dir"]).resolve()
        generated_tests_dir = project_dir / "generated_tests"
        generated_tests_dir.mkdir(parents=True, exist_ok=True)
        project_docs_dir = project_dir / "project_docs"
        project_docs_dir.mkdir(parents=True, exist_ok=True)

        for old_py in generated_tests_dir.glob("*.py"):
            old_py.unlink()

        output_path = generated_tests_dir / self.output_filename
        normalized_spec_path = project_docs_dir / "api_specification.normalized.yaml"
        normalized_spec_path.write_text(state["normalized_api_spec_text"], encoding="utf-8")

        generated_code = state["generated_code"]
        quality_errors: list[str] = []
        repair_attempts_used = 0
        for attempt in range(self.repair_attempts + 1):
            output_path.write_text(generated_code, encoding="utf-8")
            quality_errors = self._quality_validate_generated_file(
                output_path,
                state["final_tests_json"],
            )
            if not quality_errors:
                repair_attempts_used = attempt
                break
            if attempt >= self.repair_attempts:
                joined = " | ".join(quality_errors)
                raise ValueError(f"Quality validation failed: {joined}")
            repair_attempts_used = attempt + 1
            repaired = self._invoke_chain_with_retry(
                self.codegen_repair_chain,
                {
                    "validation_error": " | ".join(quality_errors),
                    "current_code": generated_code,
                    "final_tests_json": json.dumps(state["final_tests_json"], ensure_ascii=False, indent=2),
                },
            )
            generated_code = self._normalize_schemathesis_endpoint_helper(
                self._strip_code_fences(repaired)
            )
            structure_error = self._validate_generated_code(generated_code, self.output_filename)
            if structure_error:
                quality_errors = [f"structure_validation_failed: {structure_error}"]
                if attempt + 1 >= self.repair_attempts:
                    raise ValueError(f"Quality validation failed: {quality_errors[0]}")

        report = {
            "task_id": project_dir.name,
            "project_name": state["project_name"],
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "model": self.model_name,
            "generator": {
                "mode": "llm",
                "llm_enabled": self.llm_enabled,
                "max_tests_per_operation": self.max_tests_per_operation,
                "repair_attempts": self.repair_attempts,
            },
            "inputs": {
                "api_specification": str((project_dir / "project_docs" / "api_specification.yaml")),
                "normalized_api_specification": str(normalized_spec_path),
                "project_description": str((project_dir / "project_docs" / "project_description.json")),
                "selected_description_source": state["selected_description_source"],
            },
            "pipeline": {
                "draft_tests_text": state["draft_tests_text"],
                "critique_text": state["critique_text"],
                "final_tests_json": state["final_tests_json"],
            },
            "outputs": {
                "test_file": str(output_path),
            },
            "validation": {
                "quality_errors": quality_errors,
                "repair_attempts_used": repair_attempts_used,
            },
            "status": "ok",
        }
        report_path = generated_tests_dir / "test_generation_report.json"
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

        return {
            "output_path": str(output_path),
            "report_path": str(report_path),
        }

    def _write_error_report(self, project_dir: Path, error_message: str, tb_text: str) -> Path:
        generated_tests_dir = project_dir / "generated_tests"
        generated_tests_dir.mkdir(parents=True, exist_ok=True)
        report_path = generated_tests_dir / "test_generation_report.json"
        payload = {
            "task_id": project_dir.name,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "model": self.model_name,
            "status": "error",
            "error": error_message,
            "traceback": tb_text,
        }
        report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return report_path

    def generate_for_project(self, project_dir: Path) -> dict[str, Any]:
        project_dir = project_dir.resolve()
        try:
            if self.graph is not None:
                state = self.graph.invoke({"project_dir": str(project_dir)})
            else:
                state = self.load_context({"project_dir": str(project_dir)})
                state.update(self.draft_tests_text(state))
                state.update(self.critique_tests_text(state))
                state.update(self.finalize_tests_text(state))
                state.update(self.generate_test_code(state))
                state.update(self.save_outputs(state))
            return {
                "project": project_dir.name,
                "status": "ok",
                "message": "generated",
                "output_path": state.get("output_path", ""),
                "report_path": state.get("report_path", ""),
            }
        except Exception as exc:
            error_message = f"{type(exc).__name__}: {exc}"
            report_path = self._write_error_report(project_dir, error_message, traceback.format_exc())
            return {
                "project": project_dir.name,
                "status": "error",
                "message": error_message,
                "output_path": "",
                "report_path": str(report_path),
            }

    def generate_for_all(
        self,
        projects_root: Path,
        project_name: str | None = None,
    ) -> list[dict[str, Any]]:
        projects = self._iter_project_dirs(projects_root.resolve())
        if project_name:
            projects = [p for p in projects if p.name == project_name]
        if not projects:
            raise ValueError(f"No matching FastAPI projects found in: {projects_root}")

        results: list[dict[str, Any]] = []
        total = len(projects)
        for index, project_dir in enumerate(projects, start=1):
            safe_print(f"[{index}/{total}] Processing {project_dir.name}")
            result = self.generate_for_project(project_dir)
            results.append(result)
            if result["status"] == "ok":
                safe_print(f"[OK] {project_dir.name} -> {result['output_path']}")
            else:
                safe_print(f"[ERR] {project_dir.name} -> {result['message']}")

        return results
