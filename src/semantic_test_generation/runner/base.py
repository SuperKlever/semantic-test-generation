from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


HTTP_REQUEST_RE = re.compile(
    r'"(?:GET|POST|PUT|PATCH|DELETE|OPTIONS|HEAD)\s+[^"]+\s+HTTP/1\.[01]"'
)
SYSTEM_PATTERNS: list[tuple[str, str]] = [
    ("INTERNALERROR", "pytest_internal_error"),
    ("ERROR collecting", "pytest_collection_error"),
    ("KeyboardInterrupt", "pytest_interrupted"),
    ("usage: pytest", "pytest_usage_error"),
    ("no tests ran", "no_tests_collected"),
]
COLLECTED_RE = re.compile(r"collected\s+(\d+)\s+items?")
SUMMARY_COUNT_RE = re.compile(r"(\d+)\s+(passed|failed|error|errors|skipped)")
RUNNER_TOOL_VERSION = "semantic_test_runner_v2"
DEFAULT_LOG_SCHEMA_VERSION = "v2"
SENSITIVE_KEY_TOKENS = (
    "password",
    "token",
    "secret",
    "authorization",
    "cookie",
    "email",
)


@dataclass
class VariantSpec:
    variant_id: str
    app_file: Path
    mutation_meta: dict[str, Any] | None = None


@dataclass
class VariantRunResult:
    variant_id: str
    app_file: str
    mutation_meta: dict[str, Any] | None
    started_at: str
    finished_at: str
    duration_sec: float
    server_started: bool
    pytest_exit_code: int
    pytest_timed_out: bool
    collected: int
    passed: int
    failed: int
    errors: int
    skipped: int
    http_requests_count: int
    execution_status: str
    system_error_type: str | None
    message: str
    semantic_trace_path: str
    server_log: str
    pytest_log: str
    pytest_junit_xml: str


def format_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def stable_json(payload: Any) -> str:
    try:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        return repr(payload)


def short_hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:24]


def short_hash_json(payload: Any) -> str:
    return short_hash_text(stable_json(payload))


def short_hash_file(path: Path) -> str:
    if not path.exists():
        return ""
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest()[:24]


def to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    return bool(value)


def is_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        try:
            sock.connect((host, port))
            return True
        except OSError:
            return False


def wait_for_port(host: str, port: int, timeout_sec: float) -> bool:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if is_port_open(host, port, timeout=0.5):
            return True
        time.sleep(0.25)
    return False


def wait_for_port_release(host: str, port: int, timeout_sec: float = 8.0) -> bool:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if not is_port_open(host, port, timeout=0.2):
            return True
        time.sleep(0.25)
    return not is_port_open(host, port, timeout=0.2)


def _stream_pipe(pipe, target_file: Path) -> None:
    with target_file.open("a", encoding="utf-8", errors="replace") as out:
        while True:
            chunk = pipe.readline()
            if not chunk:
                break
            out.write(chunk)
            out.flush()


def resolve_server_python(server_poetry_dir: Path) -> Path | None:
    windows_python = server_poetry_dir / ".venv" / "Scripts" / "python.exe"
    unix_python = server_poetry_dir / ".venv" / "bin" / "python"
    if windows_python.exists():
        return windows_python
    if unix_python.exists():
        return unix_python
    return Path(sys.executable)


def resolve_runner_python(runner_workdir: Path) -> Path | None:
    windows_python = runner_workdir / ".venv" / "Scripts" / "python.exe"
    unix_python = runner_workdir / ".venv" / "bin" / "python"
    if windows_python.exists():
        return windows_python
    if unix_python.exists():
        return unix_python
    return Path(sys.executable)


def _python_import_check(python_executable: Path, import_name: str) -> bool:
    cmd = [str(python_executable), "-c", f"import {import_name}"]
    completed = subprocess.run(cmd, capture_output=True, text=True)
    return completed.returncode == 0


def _ensure_package_installed(python_executable: Path, package_name: str) -> tuple[bool, str]:
    cmd = [str(python_executable), "-m", "pip", "install", package_name]
    completed = subprocess.run(cmd, capture_output=True, text=True)
    if completed.returncode == 0:
        return True, "installed"
    return False, (completed.stderr or completed.stdout or "").strip()[-500:]


def _project_python_files(project_dir: Path) -> list[Path]:
    files: list[Path] = []
    for path in (project_dir / "original_code", project_dir / "mutations"):
        if path.exists():
            files.extend(sorted(path.glob("*.py")))
    return files


def _project_mentions(project_dir: Path, marker: str) -> bool:
    for py_file in _project_python_files(project_dir):
        try:
            text = py_file.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        if marker in text:
            return True
    return False


def _ensure_imghdr_shim(runner_dir: Path) -> Path:
    shim_dir = runner_dir / "runtime_shims"
    shim_dir.mkdir(parents=True, exist_ok=True)
    shim_file = shim_dir / "imghdr.py"
    if not shim_file.exists():
        shim_file.write_text(
            (
                "# Compatibility shim for Python 3.13 where stdlib imghdr was removed.\n"
                "def what(file, h=None):\n"
                "    data = h\n"
                "    if data is None:\n"
                "        try:\n"
                "            with open(file, 'rb') as fh:\n"
                "                data = fh.read(32)\n"
                "        except Exception:\n"
                "            return None\n"
                "    if not data:\n"
                "        return None\n"
                "    if data.startswith(b'\\x89PNG\\r\\n\\x1a\\n'):\n"
                "        return 'png'\n"
                "    if data.startswith(b'\\xff\\xd8'):\n"
                "        return 'jpeg'\n"
                "    if data.startswith(b'GIF87a') or data.startswith(b'GIF89a'):\n"
                "        return 'gif'\n"
                "    if data.startswith(b'BM'):\n"
                "        return 'bmp'\n"
                "    return None\n"
            ),
            encoding="utf-8",
        )
    return shim_dir


def run_compatibility_precheck(
    project_dir: Path,
    server_poetry_dir: Path,
    enabled: bool,
) -> tuple[dict[str, Any], dict[str, str]]:
    report: dict[str, Any] = {
        "project": project_dir.name,
        "generated_at": format_now(),
        "enabled": enabled,
        "status": "skipped",
        "python_executable": None,
        "checks": [],
        "applied_fixes": [],
        "blockers": [],
        "runtime_shims": [],
    }
    extra_env: dict[str, str] = {}
    if not enabled:
        return report, extra_env

    python_executable = resolve_server_python(server_poetry_dir)
    if python_executable is None:
        report["status"] = "blocked"
        report["blockers"].append("Server venv python not found")
        return report, extra_env
    report["python_executable"] = str(python_executable)

    needs_email_validator = _project_mentions(project_dir, "EmailStr") or _project_mentions(
        project_dir, "email_validator"
    )
    if needs_email_validator:
        present = _python_import_check(python_executable, "email_validator")
        report["checks"].append(
            {"check": "email_validator_import", "required": True, "present": present}
        )
        if not present:
            ok, msg = _ensure_package_installed(python_executable, "email-validator")
            if ok:
                report["applied_fixes"].append("installed email-validator")
            else:
                report["blockers"].append(f"failed to install email-validator: {msg}")

    needs_imghdr = _project_mentions(project_dir, "import imghdr")
    if needs_imghdr and not _python_import_check(python_executable, "imghdr"):
        shim_dir = _ensure_imghdr_shim(Path(__file__).resolve().parent)
        report["runtime_shims"].append(str(shim_dir))
        report["applied_fixes"].append("enabled imghdr shim via PYTHONPATH")
        current_pythonpath = os.environ.get("PYTHONPATH", "")
        extra_env["PYTHONPATH"] = str(shim_dir) + (
            os.pathsep + current_pythonpath if current_pythonpath else ""
        )

    report["status"] = "ok" if not report["blockers"] else "blocked"
    project_docs = project_dir / "project_docs"
    project_docs.mkdir(parents=True, exist_ok=True)
    report_path = project_docs / "compatibility_report.json"
    report["report_path"] = str(report_path)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report, extra_env


def start_api(
    app_file: Path,
    project_dir: Path,
    server_poetry_dir: Path,
    server_log: Path,
    host: str,
    port: int,
    startup_timeout_sec: float,
    extra_env: dict[str, str] | None = None,
) -> tuple[subprocess.Popen[str] | None, bool, str | None]:
    if not wait_for_port_release(host, port, timeout_sec=8.0):
        return None, False, f"Port {host}:{port} is busy before start"

    server_log.parent.mkdir(parents=True, exist_ok=True)
    python_executable = resolve_server_python(server_poetry_dir)
    if python_executable is not None:
        cmd = [str(python_executable), str(app_file)]
        cwd = str(project_dir)
    else:
        cmd = ["poetry", "run", "python", str(app_file)]
        cwd = str(server_poetry_dir)

    with server_log.open("w", encoding="utf-8", errors="replace") as out:
        out.write(f"$ {' '.join(cmd)}\n")
        out.write(f"cwd={cwd}\n\n")

    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)

    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    assert proc.stdout is not None
    t = threading.Thread(target=_stream_pipe, args=(proc.stdout, server_log), daemon=True)
    t.start()

    started = wait_for_port(host, port, startup_timeout_sec)
    if not started:
        stop_api(proc, grace_sec=3.0)
        return None, False, f"API did not start within {startup_timeout_sec} sec"
    return proc, True, None


def stop_api(proc: subprocess.Popen[str], grace_sec: float = 5.0) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=grace_sec)
    except Exception:
        proc.kill()
        try:
            proc.wait(timeout=2.0)
        except Exception:
            pass


def run_pytest_once(
    runner_workdir: Path,
    test_file: Path,
    pytest_log: Path,
    pytest_junit_xml: Path,
    semantic_trace_path: Path,
    variant_id: str,
    project_name: str,
    run_id: str,
    api_base_url: str,
    pytest_timeout_sec: float,
    log_schema_version: str,
    redaction_policy: str,
    emit_assertion_events: bool,
) -> tuple[int, bool]:
    pytest_log.parent.mkdir(parents=True, exist_ok=True)
    runner_python = resolve_runner_python(runner_workdir)
    if runner_python is not None:
        cmd = [
            str(runner_python),
            "-m",
            "pytest",
            str(test_file),
            "-v",
            "--maxfail=0",
            f"--junitxml={pytest_junit_xml}",
        ]
    else:
        cmd = [
            "poetry",
            "run",
            "python",
            "-m",
            "pytest",
            str(test_file),
            "-v",
            "--maxfail=0",
            f"--junitxml={pytest_junit_xml}",
        ]
    env = os.environ.copy()
    env["API_BASE_URL"] = api_base_url
    env["SEMANTIC_TRACE_PATH"] = str(semantic_trace_path)
    env["SEMANTIC_TRACE_VARIANT"] = variant_id
    env["SEMANTIC_PROJECT"] = project_name
    env["SEMANTIC_RUN_ID"] = run_id
    env["SEMANTIC_TRACE_SCHEMA_VERSION"] = log_schema_version
    env["SEMANTIC_REDACTION_POLICY"] = redaction_policy
    env["SEMANTIC_EMIT_ASSERTION_EVENTS"] = "1" if emit_assertion_events else "0"

    with pytest_log.open("w", encoding="utf-8", errors="replace") as out:
        out.write(f"$ {' '.join(cmd)}\n")
        out.write(f"API_BASE_URL={api_base_url}\n")
        out.write(f"SEMANTIC_TRACE_PATH={semantic_trace_path}\n")
        out.write(f"SEMANTIC_PROJECT={project_name}\n")
        out.write(f"SEMANTIC_RUN_ID={run_id}\n")
        out.write(f"SEMANTIC_TRACE_SCHEMA_VERSION={log_schema_version}\n")
        out.write(f"SEMANTIC_REDACTION_POLICY={redaction_policy}\n")
        out.write(f"SEMANTIC_EMIT_ASSERTION_EVENTS={emit_assertion_events}\n")
        out.write(f"timeout_sec={pytest_timeout_sec}\n\n")
        out.flush()

        proc = subprocess.Popen(
            cmd,
            cwd=str(runner_workdir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
        )
        assert proc.stdout is not None
        t = threading.Thread(target=_stream_pipe, args=(proc.stdout, pytest_log), daemon=True)
        t.start()

        timed_out = False
        try:
            proc.wait(timeout=pytest_timeout_sec)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                proc.terminate()
                proc.wait(timeout=5.0)
            except Exception:
                proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass

        t.join(timeout=2.0)
        exit_code = int(proc.returncode) if proc.returncode is not None else 124
        with pytest_log.open("a", encoding="utf-8", errors="replace") as out2:
            out2.write(f"\n[pytest_exit_code] {exit_code}\n")
            out2.write(f"[pytest_timed_out] {timed_out}\n")
    return exit_code, timed_out


def parse_pytest_log(pytest_log: Path) -> dict[str, Any]:
    if not pytest_log.exists():
        return {
            "collected": 0,
            "passed": 0,
            "failed": 0,
            "errors": 0,
            "skipped": 0,
            "text": "",
        }
    text = pytest_log.read_text(encoding="utf-8", errors="replace")
    collected = 0
    m = COLLECTED_RE.search(text)
    if m:
        collected = int(m.group(1))

    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    for raw_count, raw_key in SUMMARY_COUNT_RE.findall(text):
        key = raw_key
        if key == "error":
            key = "errors"
        if key in counts:
            counts[key] = max(counts[key], int(raw_count))

    return {
        "collected": collected,
        "passed": counts["passed"],
        "failed": counts["failed"],
        "errors": counts["errors"],
        "skipped": counts["skipped"],
        "text": text,
    }


def parse_junit_xml(pytest_junit_xml: Path) -> dict[str, int]:
    if not pytest_junit_xml.exists():
        return {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}

    try:
        tree = ET.parse(pytest_junit_xml)
        root = tree.getroot()
    except Exception:
        return {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}

    def _to_int(value: str | None) -> int:
        if value is None:
            return 0
        try:
            return int(float(value))
        except Exception:
            return 0

    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    if root.tag == "testsuite":
        totals["tests"] = _to_int(root.attrib.get("tests"))
        totals["failures"] = _to_int(root.attrib.get("failures"))
        totals["errors"] = _to_int(root.attrib.get("errors"))
        totals["skipped"] = _to_int(root.attrib.get("skipped"))
        return totals

    if root.tag == "testsuites":
        for child in root.findall("testsuite"):
            totals["tests"] += _to_int(child.attrib.get("tests"))
            totals["failures"] += _to_int(child.attrib.get("failures"))
            totals["errors"] += _to_int(child.attrib.get("errors"))
            totals["skipped"] += _to_int(child.attrib.get("skipped"))
    return totals


def count_http_requests(server_log: Path) -> int:
    if not server_log.exists():
        return 0
    text = server_log.read_text(encoding="utf-8", errors="replace")
    return len(HTTP_REQUEST_RE.findall(text))


