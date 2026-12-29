"""Hardened isolated execution sandbox for DuckDB SQL and Python analytics code.

Supports three execution backends selected via SANDBOX_MODE:
- container : Dedicated locked-down HTTP sandbox container (UID 65532, read-only rootfs,
              internal-only Docker network with no internet, no secrets, cap_drop: ALL).
- docker    : Ephemeral `docker run --rm --network=none --read-only --user 65532:65532
              --cap-drop=ALL --security-opt no-new-privileges:true --pids-limit=64` container.
- subprocess: Local dev/test fallback running the exact same hardened `sandbox/runner.py`
              in a stripped-env child process with a read-only data copy & psutil RSS watchdog.
"""

from __future__ import annotations

import ast
import base64
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import psutil

from app.config import get_settings

logger = logging.getLogger(__name__)

# Canonical runner script shared by container, docker, and subprocess modes
_RUNNER_SCRIPT_PATH = Path(__file__).resolve().parents[3] / "sandbox" / "runner.py"

_FORBIDDEN_SQL_PATTERNS = re.compile(
    r"\b("
    r"INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|REPLACE|MERGE|"
    r"ATTACH|DETACH|COPY|EXPORT|IMPORT|INSTALL|LOAD|PRAGMA|CALL|CHECKPOINT|"
    r"READ_CSV|READ_CSV_AUTO|READ_PARQUET|READ_JSON|READ_JSON_AUTO|READ_TEXT|GLOB|LIST_FILES|HTTPFS"
    r")\b",
    re.IGNORECASE,
)

_ALLOWED_SQL_STARTERS = ("select", "with", "summarize", "describe", "explain")

_ALLOWED_PY_IMPORTS = {
    "math",
    "statistics",
    "datetime",
    "decimal",
    "fractions",
    "collections",
    "itertools",
    "functools",
    "re",
    "json",
    "numpy",
    "pandas",
    "scipy",
}

_ALLOWED_PY_FROM_MODULES = {
    "math",
    "statistics",
    "datetime",
    "decimal",
    "fractions",
    "collections",
    "itertools",
    "functools",
    "re",
    "json",
    "numpy",
    "pandas",
    "scipy",
}

_FORBIDDEN_MODULE_NAMES = {
    "os",
    "sys",
    "subprocess",
    "socket",
    "shutil",
    "pathlib",
    "io",
    "ctypes",
    "importlib",
    "builtins",
    "urllib",
    "http",
    "requests",
    "httpx",
    "ssl",
    "ftplib",
    "tempfile",
    "glob",
    "pickle",
    "marshal",
    "codecs",
    "signal",
    "pty",
    "fcntl",
    "posix",
    "nt",
    "winreg",
    "_winapi",
    "_thread",
    "threading",
    "multiprocessing",
    "_posixsubprocess",
}

_FORBIDDEN_PY_CALLS = {
    "open",
    "eval",
    "exec",
    "compile",
    "__import__",
    "input",
    "breakpoint",
    "globals",
    "locals",
    "vars",
    "dir",
    "getattr",
    "setattr",
    "delattr",
}

_FORBIDDEN_ATTRS = {
    "__class__",
    "__bases__",
    "__base__",
    "__subclasses__",
    "__mro__",
    "__globals__",
    "__code__",
    "__closure__",
    "__builtins__",
    "__dict__",
    "__import__",
    "__loader__",
    "__spec__",
    "os",
    "sys",
    "subprocess",
    "socket",
    "shutil",
    "pathlib",
    "ctypes",
    "builtins",
    "importlib",
    "common",
    "system",
    "popen",
    "read_parquet",
    "read_csv",
    "read_excel",
    "read_table",
    "read_fwf",
    "read_json",
    "read_html",
    "read_xml",
    "read_hdf",
    "read_feather",
    "read_orc",
    "read_pickle",
    "read_sql",
    "read_sql_query",
    "read_sql_table",
    "read_stata",
    "read_sas",
    "read_spss",
    "read_gbq",
    "read_clipboard",
    "ExcelFile",
    "HDFStore",
    "to_parquet",
    "to_csv",
    "to_excel",
    "to_feather",
    "to_hdf",
    "to_pickle",
    "to_orc",
    "to_sql",
    "to_stata",
    "to_xml",
    "loadtxt",
    "genfromtxt",
    "fromfile",
    "memmap",
    "savez",
    "savez_compressed",
    "savetxt",
}


class SandboxValidationError(ValueError):
    """Raised when generated SQL or Python fails static safety validation."""


@dataclass
class SandboxResult:
    success: bool
    language: str
    code: str
    columns: list[str] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    stdout: str = ""
    summary_text: str = ""
    error: str | None = None
    execution_ms: int = 0
    peak_memory_mb: float = 0.0
    sandbox_backend: str = "subprocess"


def validate_sql(sql: str) -> str:
    """Ensure SQL is a single read-only query against the registered 'data' view."""
    cleaned = sql.strip().rstrip(";").strip()
    if not cleaned:
        raise SandboxValidationError("SQL query is empty.")
    no_comments = re.sub(r"--[^\n]*", " ", cleaned)
    no_comments = re.sub(r"/\*.*?\*/", " ", no_comments, flags=re.DOTALL).strip()
    if ";" in no_comments:
        raise SandboxValidationError("Multiple SQL statements are not allowed.")
    first_word = no_comments.split(None, 1)[0].lower() if no_comments else ""
    if first_word not in _ALLOWED_SQL_STARTERS:
        raise SandboxValidationError(
            f"Only read-only SQL queries ({', '.join(_ALLOWED_SQL_STARTERS)}) are allowed."
        )
    without_literals = re.sub(r"'(?:''|[^'])*'", "''", no_comments)
    match = _FORBIDDEN_SQL_PATTERNS.search(without_literals)
    if match:
        raise SandboxValidationError(f"Forbidden SQL keyword or function detected: {match.group(1)}")
    return cleaned


def validate_python(code: str) -> str:
    """AST-validate generated Python analytics code before running in the sandbox."""
    if not code or not code.strip():
        raise SandboxValidationError("Python code is empty.")
    if len(code) > 20_000:
        raise SandboxValidationError("Python code exceeds maximum allowed length.")
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise SandboxValidationError(f"Python syntax error: {exc.msg} (line {exc.lineno})") from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] not in _ALLOWED_PY_IMPORTS or len(parts) > 1:
                    raise SandboxValidationError(f"Import of '{alias.name}' is not allowed in the sandbox.")
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                raise SandboxValidationError("Relative imports are not allowed in the sandbox.")
            mod_name = node.module or ""
            # Block deep/internal submodule imports such as `from pandas.io.common import os`
            if mod_name not in _ALLOWED_PY_FROM_MODULES:
                raise SandboxValidationError(f"Import from '{mod_name}' is not allowed in the sandbox.")
            for alias in node.names:
                if alias.name == "*":
                    raise SandboxValidationError("Wildcard imports are not allowed in the sandbox.")
                if alias.name in _FORBIDDEN_MODULE_NAMES:
                    raise SandboxValidationError(
                        f"Importing '{alias.name}' from '{mod_name}' is not allowed in the sandbox."
                    )
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_PY_CALLS:
                raise SandboxValidationError(f"Call to '{node.func.id}()' is not allowed in the sandbox.")
        elif isinstance(node, ast.Attribute):
            if node.attr in _FORBIDDEN_ATTRS:
                raise SandboxValidationError(f"Access to '{node.attr}' is not allowed in the sandbox.")
        elif isinstance(node, ast.Name) and node.id in _FORBIDDEN_ATTRS:
            # Allow common variable names only when not matching dunder/module escapes
            if node.id.startswith("__") or node.id in _FORBIDDEN_MODULE_NAMES:
                raise SandboxValidationError(f"Reference to '{node.id}' is not allowed in the sandbox.")

    return code


def resolve_sandbox_backend() -> str:
    settings = get_settings()
    mode = settings.sandbox_mode
    if mode == "container":
        return "container"
    if mode == "docker":
        return "docker"
    if mode == "subprocess":
        return "subprocess"
    # Auto mode: prefer isolated HTTP sandbox container, then docker CLI, then subprocess
    if settings.sandbox_service_url:
        return "container"
    if shutil.which("docker"):
        return "docker"
    return "subprocess"


def _build_result_from_parsed(
    parsed: dict[str, Any] | None,
    stderr: str,
    *,
    lang: str,
    validated_code: str,
    elapsed_ms: int,
    peak_mem: float,
    backend: str,
) -> SandboxResult:
    if parsed and parsed.get("success"):
        return SandboxResult(
            success=True,
            language=lang,
            code=validated_code,
            columns=parsed.get("columns", []),
            rows=parsed.get("rows", []),
            row_count=int(parsed.get("row_count", 0)),
            truncated=bool(parsed.get("truncated", False)),
            stdout=parsed.get("stdout", ""),
            summary_text=parsed.get("summary_text", ""),
            execution_ms=elapsed_ms,
            peak_memory_mb=round(peak_mem, 2),
            sandbox_backend=backend,
        )
    err_msg = (parsed or {}).get("error") or (stderr.strip()[:500] if stderr else "Unknown sandbox error")
    return SandboxResult(
        success=False,
        language=lang,
        code=validated_code,
        error=err_msg,
        execution_ms=elapsed_ms,
        peak_memory_mb=round(peak_mem, 2),
        sandbox_backend=backend,
    )


def _execute_via_container(
    src_path: Path, lang: str, validated_code: str, timeout_s: int, mem_mb: int, max_rows: int
) -> SandboxResult:
    settings = get_settings()
    start = time.perf_counter()
    url = settings.sandbox_service_url.rstrip("/") + "/execute"
    try:
        # Send ONLY the current request's dataset bytes — sandbox has NO shared storage mount!
        parquet_b64 = base64.b64encode(src_path.read_bytes()).decode("ascii")
        with httpx.Client(timeout=timeout_s + 5.0) as client:
            resp = client.post(
                url,
                json={
                    "parquet_b64": parquet_b64,
                    "language": lang,
                    "code": validated_code,
                    "timeout_s": timeout_s,
                    "memory_mb": mem_mb,
                    "max_rows": max_rows,
                },
            )
            parsed = resp.json()
    except Exception as exc:
        return SandboxResult(
            success=False,
            language=lang,
            code=validated_code,
            error=f"Isolated sandbox container error: {exc}",
            execution_ms=int((time.perf_counter() - start) * 1000),
            sandbox_backend="container",
        )
    elapsed_ms = int((time.perf_counter() - start) * 1000)
    return _build_result_from_parsed(
        parsed,
        "",
        lang=lang,
        validated_code=validated_code,
        elapsed_ms=elapsed_ms,
        peak_mem=float((parsed or {}).get("peak_delta_mb", 0.0)),
        backend="container",
    )


def _execute_via_docker(
    src_path: Path, lang: str, validated_code: str, timeout_s: int, mem_mb: int, max_rows: int
) -> SandboxResult:
    settings = get_settings()
    start = time.perf_counter()
    payload = json.dumps(
        {
            "parquet_path": "/data/data.parquet",
            "language": lang,
            "code": validated_code,
            "memory_mb": mem_mb,
            "timeout_s": timeout_s,
            "max_rows": max_rows,
        }
    )
    cmd = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--network=none",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=64m",  # noqa: S108
        "--user",
        "65532:65532",
        "--cap-drop=ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--pids-limit=64",
        f"--memory={mem_mb}m",
        f"--memory-swap={mem_mb}m",
        "--cpus=1.0",
        "-v",
        f"{src_path.resolve()}:/data/data.parquet:ro",
        settings.sandbox_docker_image,
        "python",
        "/sandbox/runner.py",
    ]
    try:
        proc = subprocess.run(  # noqa: S603
            cmd,
            input=payload,
            capture_output=True,
            text=True,
            timeout=timeout_s + 5,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return SandboxResult(
            success=False,
            language=lang,
            code=validated_code,
            error=f"Container execution timed out after {timeout_s}s.",
            execution_ms=int((time.perf_counter() - start) * 1000),
            sandbox_backend="docker",
        )
    elapsed_ms = int((time.perf_counter() - start) * 1000)
    raw_out = (proc.stdout or "").strip().splitlines()
    parsed = None
    if raw_out:
        try:
            parsed = json.loads(raw_out[-1])
        except json.JSONDecodeError:
            parsed = None
    return _build_result_from_parsed(
        parsed,
        proc.stderr or "",
        lang=lang,
        validated_code=validated_code,
        elapsed_ms=elapsed_ms,
        peak_mem=0.0,
        backend="docker",
    )


def _execute_via_subprocess(
    src_path: Path,
    lang: str,
    validated_code: str,
    timeout_s: int,
    mem_mb: int,
    max_rows: int,
    max_bytes: int,
) -> SandboxResult:
    start = time.perf_counter()
    tmp_dir = tempfile.mkdtemp(prefix="analyst_sbx_")
    try:
        ro_data_path = Path(tmp_dir) / "data.parquet"
        shutil.copy2(src_path, ro_data_path)
        try:
            os.chmod(ro_data_path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        except OSError:
            pass

        minimal_env = {
            "PATH": os.environ.get("PATH", ""),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            "TMP": tmp_dir,
            "TEMP": tmp_dir,
            "HOME": tmp_dir,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
        }
        ready_file = Path(tmp_dir) / "ready.json"
        payload = json.dumps(
            {
                "parquet_path": str(ro_data_path),
                "ready_file": str(ready_file),
                "language": lang,
                "code": validated_code,
                "memory_mb": mem_mb,
                "timeout_s": timeout_s,
                "max_rows": max_rows,
            }
        )
        proc = subprocess.Popen(  # noqa: S603
            [sys.executable, str(_RUNNER_SCRIPT_PATH)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=tmp_dir,
            env=minimal_env,
        )

        peak_mem = 0.0
        killed_reason: list[str] = []
        stop_watch = threading.Event()

        def _memory_watchdog() -> None:
            """Enforce mem_mb STRICTLY ON TOP of post-import baseline RSS (works with pandas/pyarrow on Linux & Windows)."""
            nonlocal peak_mem
            baseline_mb: float | None = None
            try:
                p = psutil.Process(proc.pid)
                while not stop_watch.is_set() and proc.poll() is None:
                    if baseline_mb is None and ready_file.exists():
                        try:
                            baseline_mb = float(
                                json.loads(ready_file.read_text(encoding="utf-8")).get("baseline_rss_mb", 0.0)
                            )
                        except Exception:  # noqa: S110
                            pass
                    if baseline_mb is not None:
                        procs = [p]
                        try:
                            procs.extend(p.children(recursive=True))
                        except psutil.NoSuchProcess:
                            pass
                        total_rss_mb = 0.0
                        for member in procs:
                            try:
                                total_rss_mb += member.memory_info().rss / (1024 * 1024)
                            except psutil.NoSuchProcess:
                                continue
                        delta_mb = max(0.0, total_rss_mb - baseline_mb)
                        if delta_mb > peak_mem:
                            peak_mem = delta_mb
                        if delta_mb > mem_mb:
                            killed_reason.append(
                                f"Memory limit exceeded ({delta_mb:.1f} MB above baseline > {mem_mb} MB)."
                            )
                            for member in reversed(procs):
                                try:
                                    member.kill()
                                except psutil.NoSuchProcess:
                                    pass
                            break
                    stop_watch.wait(0.05)
            except Exception as exc:
                logger.debug("Memory watchdog exited: %s", exc)

        watcher = threading.Thread(target=_memory_watchdog, daemon=True)
        watcher.start()

        try:
            stdout, stderr = proc.communicate(input=payload, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return SandboxResult(
                success=False,
                language=lang,
                code=validated_code,
                error=f"Execution timed out after {timeout_s}s.",
                execution_ms=int((time.perf_counter() - start) * 1000),
                peak_memory_mb=round(peak_mem, 2),
                sandbox_backend="subprocess",
            )
        finally:
            stop_watch.set()
            watcher.join(timeout=0.5)

        elapsed_ms = int((time.perf_counter() - start) * 1000)
        if killed_reason:
            return SandboxResult(
                success=False,
                language=lang,
                code=validated_code,
                error=killed_reason[0],
                execution_ms=elapsed_ms,
                peak_memory_mb=round(peak_mem, 2),
                sandbox_backend="subprocess",
            )
        if len(stdout.encode("utf-8")) > max_bytes:
            return SandboxResult(
                success=False,
                language=lang,
                code=validated_code,
                error=f"Output exceeded maximum allowed size ({max_bytes} bytes).",
                execution_ms=elapsed_ms,
                peak_memory_mb=round(peak_mem, 2),
                sandbox_backend="subprocess",
            )
        raw_out = stdout.strip().splitlines()
        parsed = None
        if raw_out:
            try:
                parsed = json.loads(raw_out[-1])
            except json.JSONDecodeError:
                parsed = None
        return _build_result_from_parsed(
            parsed,
            stderr,
            lang=lang,
            validated_code=validated_code,
            elapsed_ms=elapsed_ms,
            peak_mem=peak_mem,
            backend="subprocess",
        )
    finally:
        for root, _, files in os.walk(tmp_dir):
            for fname in files:
                fpath = os.path.join(root, fname)
                try:
                    os.chmod(fpath, stat.S_IWUSR | stat.S_IRUSR)
                except OSError:
                    pass
        shutil.rmtree(tmp_dir, ignore_errors=True)


def execute_in_sandbox(
    parquet_path: Path | str,
    code: str,
    language: str = "sql",
    timeout_seconds: int | None = None,
    memory_mb: int | None = None,
    skip_ast_check: bool = False,
) -> SandboxResult:
    """Validate and run SQL or Python code inside the configured isolated sandbox."""
    settings = get_settings()
    timeout_s = timeout_seconds or settings.sandbox_timeout_seconds
    mem_mb = memory_mb or settings.sandbox_memory_mb
    max_rows = settings.sandbox_max_output_rows
    max_bytes = settings.sandbox_max_output_bytes

    start = time.perf_counter()
    lang = language.lower().strip()

    try:
        if lang == "sql":
            validated_code = validate_sql(code)
        elif lang == "python":
            validated_code = code if skip_ast_check else validate_python(code)
        else:
            raise SandboxValidationError(f"Unsupported sandbox language: {language}")
    except SandboxValidationError as exc:
        return SandboxResult(
            success=False,
            language=lang,
            code=code,
            error=str(exc),
            execution_ms=int((time.perf_counter() - start) * 1000),
            sandbox_backend=resolve_sandbox_backend(),
        )

    src_path = Path(parquet_path).resolve()
    if not src_path.exists():
        return SandboxResult(
            success=False,
            language=lang,
            code=validated_code,
            error="Dataset file is missing from storage.",
        )

    backend = resolve_sandbox_backend()
    if backend == "container":
        return _execute_via_container(src_path, lang, validated_code, timeout_s, mem_mb, max_rows)
    if backend == "docker":
        return _execute_via_docker(src_path, lang, validated_code, timeout_s, mem_mb, max_rows)
    return _execute_via_subprocess(src_path, lang, validated_code, timeout_s, mem_mb, max_rows, max_bytes)
