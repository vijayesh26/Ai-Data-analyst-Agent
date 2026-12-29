"""Hardened isolated execution sandbox for DuckDB SQL and Python analytics code.

Security guarantees:
- Executed in a fresh child subprocess with stripped environment (zero secrets leaked).
- Read-only access to a temporary copy of the target dataset (file chmod read-only,
  DuckDB read-only memory table registered from the isolated parquet file).
- No network access: blocked via AST validation AND runtime socket/urllib disabling.
- Wall-clock timeout and RSS memory watchdog (plus POSIX rlimits on Linux/Docker).
- Strict output row and byte limits.
"""

from __future__ import annotations

import ast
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

import psutil

from app.config import get_settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Static validators (defense in depth alongside subprocess isolation)
# ---------------------------------------------------------------------------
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
    "np",
    "pandas",
    "pd",
    "scipy",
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

_FORBIDDEN_DUNDER_ATTRS = {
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


def validate_sql(sql: str) -> str:
    """Ensure SQL is a single read-only query against the registered 'data' view."""
    cleaned = sql.strip().rstrip(";").strip()
    if not cleaned:
        raise SandboxValidationError("SQL query is empty.")
    # Strip SQL line/block comments before inspecting
    no_comments = re.sub(r"--[^\n]*", " ", cleaned)
    no_comments = re.sub(r"/\*.*?\*/", " ", no_comments, flags=re.DOTALL).strip()
    if ";" in no_comments:
        raise SandboxValidationError("Multiple SQL statements are not allowed.")
    first_word = no_comments.split(None, 1)[0].lower() if no_comments else ""
    if first_word not in _ALLOWED_SQL_STARTERS:
        raise SandboxValidationError(
            f"Only read-only SQL queries ({', '.join(_ALLOWED_SQL_STARTERS)}) are allowed."
        )
    # Remove single-quoted string literals so words like 'delete' inside data filters pass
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
                root_pkg = alias.name.split(".")[0]
                if root_pkg not in _ALLOWED_PY_IMPORTS:
                    raise SandboxValidationError(f"Import of '{root_pkg}' is not allowed in the sandbox.")
        elif isinstance(node, ast.ImportFrom):
            root_pkg = (node.module or "").split(".")[0]
            if root_pkg not in _ALLOWED_PY_IMPORTS:
                raise SandboxValidationError(f"Import from '{root_pkg}' is not allowed in the sandbox.")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_PY_CALLS:
                raise SandboxValidationError(f"Call to '{node.func.id}()' is not allowed in the sandbox.")
        elif isinstance(node, ast.Attribute):
            if node.attr in _FORBIDDEN_DUNDER_ATTRS:
                raise SandboxValidationError(f"Access to '{node.attr}' is not allowed in the sandbox.")
        elif isinstance(node, ast.Name) and node.id in _FORBIDDEN_DUNDER_ATTRS:
            raise SandboxValidationError(f"Reference to '{node.id}' is not allowed in the sandbox.")

    return code


# ---------------------------------------------------------------------------
# Subprocess runner script (executed in isolated child process)
# ---------------------------------------------------------------------------
_RUNNER_SCRIPT = r'''
import io
import json
import math
import os
import sys
import traceback
import contextlib

# Apply POSIX resource limits when running on Linux/macOS (Docker)
def _apply_limits(memory_mb, timeout_s):
    try:
        import resource
        mem_bytes = int(memory_mb) * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
        resource.setrlimit(resource.RLIMIT_CPU, (int(timeout_s) + 2, int(timeout_s) + 2))
    except Exception:
        pass

# Disable network access at runtime inside the sandbox process
def _disable_network():
    import socket
    def _blocked(*args, **kwargs):
        raise PermissionError("Network access is disabled inside the sandbox.")
    socket.socket = _blocked
    socket.create_connection = _blocked
    socket.getaddrinfo = _blocked

def _serialize_val(v):
    if v is None:
        return None
    try:
        import numpy as np
        import pandas as pd
        if isinstance(v, (np.bool_, bool)):
            return bool(v)
        if isinstance(v, (np.integer,)):
            return int(v)
        if isinstance(v, (np.floating, float)):
            fv = float(v)
            if math.isnan(fv) or math.isinf(fv):
                return None
            return round(fv, 6)
        if isinstance(v, pd.Timestamp):
            return v.isoformat()
        if pd.isna(v):
            return None
    except Exception:
        pass
    if isinstance(v, (int, str, bool)):
        return v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return round(v, 6)
    return str(v)

def _df_to_payload(df, max_rows):
    truncated = len(df) > max_rows
    sliced = df.head(max_rows)
    cols = [str(c) for c in sliced.columns]
    rows = [
        {col: _serialize_val(val) for col, val in zip(cols, tup)}
        for tup in sliced.itertuples(index=False, name=None)
    ]
    return cols, rows, int(len(df)), truncated

def main():
    payload = json.loads(sys.stdin.read())
    parquet_path = payload["parquet_path"]
    language = payload["language"]
    code = payload["code"]
    memory_mb = int(payload["memory_mb"])
    timeout_s = int(payload["timeout_s"])
    max_rows = int(payload["max_rows"])

    _apply_limits(memory_mb, timeout_s)
    _disable_network()

    import numpy as np
    import pandas as pd
    import duckdb

    if language == "sql":
        conn = duckdb.connect(database=":memory:", config={
            "enable_external_access": False,
            "threads": 2,
            "memory_limit": f"{max(128, int(memory_mb * 0.75))}MB",
        })
        try:
            # Load read-only parquet before disabling external access by creating a table via pandas
            df_src = pd.read_parquet(parquet_path)
            conn.register("data", df_src)
            result_df = conn.execute(code).fetchdf()
        finally:
            conn.close()
        cols, rows, row_count, truncated = _df_to_payload(result_df, max_rows)
        print(json.dumps({
            "success": True,
            "columns": cols,
            "rows": rows,
            "row_count": row_count,
            "truncated": truncated,
            "stdout": "",
            "summary_text": "",
        }))
        return

    # Python mode: read-only dataframe copy, restricted builtins, no open/eval/exec
    df = pd.read_parquet(parquet_path)
    safe_builtins = {
        "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
        "enumerate": enumerate, "filter": filter, "float": float, "int": int,
        "len": len, "list": list, "map": map, "max": max, "min": min,
        "pow": pow, "print": print, "range": range, "reversed": reversed,
        "round": round, "set": set, "sorted": sorted, "str": str, "sum": sum,
        "tuple": tuple, "zip": zip, "True": True, "False": False, "None": None,
        "isinstance": isinstance,
    }
    import builtins as _bi
    orig_import = _bi.__import__
    allowed_mods = {
        "math", "statistics", "datetime", "decimal", "fractions",
        "collections", "itertools", "functools", "re", "json",
        "numpy", "pandas", "scipy",
    }
    def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
        root = name.split(".")[0]
        if root not in allowed_mods:
            raise ImportError(f"Import of '{root}' is disabled inside the sandbox.")
        return orig_import(name, globals, locals, fromlist, level)
    safe_builtins["__import__"] = _safe_import

    # Block direct file writing via builtins.open
    def _blocked_open(*args, **kwargs):
        raise PermissionError("File I/O is disabled inside the sandbox.")
    _bi.open = _blocked_open

    env_globals = {
        "__builtins__": safe_builtins,
        "df": df.copy(deep=True),
        "pd": pd,
        "np": np,
        "result": None,
        "summary": "",
    }
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        exec(compile(code, "<sandbox>", "exec"), env_globals, env_globals)

    res = env_globals.get("result")
    summary_text = str(env_globals.get("summary") or "")
    stdout_text = buf.getvalue()[:10000]

    if isinstance(res, pd.DataFrame):
        cols, rows, row_count, truncated = _df_to_payload(res, max_rows)
    elif isinstance(res, pd.Series):
        cols, rows, row_count, truncated = _df_to_payload(res.reset_index(), max_rows)
    elif isinstance(res, dict):
        cols = ["metric", "value"]
        rows = [{"metric": str(k), "value": _serialize_val(v)} for k, v in list(res.items())[:max_rows]]
        row_count = len(res)
        truncated = len(res) > max_rows
    elif isinstance(res, (list, tuple)) and res and isinstance(res[0], dict):
        out_df = pd.DataFrame(res)
        cols, rows, row_count, truncated = _df_to_payload(out_df, max_rows)
    elif res is not None:
        cols = ["result"]
        rows = [{"result": _serialize_val(res)}]
        row_count = 1
        truncated = False
    else:
        cols, rows, row_count, truncated = [], [], 0, False

    print(json.dumps({
        "success": True,
        "columns": cols,
        "rows": rows,
        "row_count": row_count,
        "truncated": truncated,
        "stdout": stdout_text,
        "summary_text": summary_text[:4000],
    }))

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps({
            "success": False,
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(limit=3)[-1000:],
        }))
        sys.exit(1)
'''


def execute_in_sandbox(
    parquet_path: Path | str,
    code: str,
    language: str = "sql",
    timeout_seconds: int | None = None,
    memory_mb: int | None = None,
) -> SandboxResult:
    """Run SQL or Python code against a read-only copy of parquet_path inside an isolated subprocess."""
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
            validated_code = validate_python(code)
        else:
            raise SandboxValidationError(f"Unsupported sandbox language: {language}")
    except SandboxValidationError as exc:
        return SandboxResult(
            success=False,
            language=lang,
            code=code,
            error=str(exc),
            execution_ms=int((time.perf_counter() - start) * 1000),
        )

    src_path = Path(parquet_path).resolve()
    if not src_path.exists():
        return SandboxResult(
            success=False,
            language=lang,
            code=validated_code,
            error="Dataset file is missing from storage.",
        )

    tmp_dir = tempfile.mkdtemp(prefix="analyst_sbx_")
    try:
        ro_data_path = Path(tmp_dir) / "data.parquet"
        shutil.copy2(src_path, ro_data_path)
        try:
            os.chmod(ro_data_path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        except OSError:
            pass

        # Strip ALL secrets from child environment
        minimal_env = {
            "PATH": os.environ.get("PATH", ""),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),  # Needed on Windows for sockets/dlls
            "TMP": tmp_dir,
            "TEMP": tmp_dir,
            "HOME": tmp_dir,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
        }

        payload = json.dumps(
            {
                "parquet_path": str(ro_data_path),
                "language": lang,
                "code": validated_code,
                "memory_mb": mem_mb,
                "timeout_s": timeout_s,
                "max_rows": max_rows,
            }
        )

        proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", _RUNNER_SCRIPT],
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
            nonlocal peak_mem
            try:
                p = psutil.Process(proc.pid)
                while not stop_watch.is_set() and proc.poll() is None:
                    try:
                        rss_mb = p.memory_info().rss / (1024 * 1024)
                        if rss_mb > peak_mem:
                            peak_mem = rss_mb
                        if rss_mb > mem_mb * 1.15:  # Allow slight Python/Arrow baseline headroom
                            killed_reason.append(f"Memory limit exceeded ({rss_mb:.1f} MB > {mem_mb} MB).")
                            proc.kill()
                            break
                    except psutil.NoSuchProcess:
                        break
                    stop_watch.wait(0.1)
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
            )

        if len(stdout.encode("utf-8")) > max_bytes:
            return SandboxResult(
                success=False,
                language=lang,
                code=validated_code,
                error=f"Output exceeded maximum allowed size ({max_bytes} bytes).",
                execution_ms=elapsed_ms,
                peak_memory_mb=round(peak_mem, 2),
            )

        raw_out = stdout.strip().splitlines()
        parsed: dict[str, Any] | None = None
        if raw_out:
            try:
                parsed = json.loads(raw_out[-1])
            except json.JSONDecodeError:
                parsed = None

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
            )

        err_msg = (parsed or {}).get("error") or (stderr.strip()[:500] if stderr else "Unknown sandbox error")
        return SandboxResult(
            success=False,
            language=lang,
            code=validated_code,
            error=err_msg,
            execution_ms=elapsed_ms,
            peak_memory_mb=round(peak_mem, 2),
        )
    finally:
        # Ensure read-only copy can be removed cleanly on Windows
        for root, _, files in os.walk(tmp_dir):
            for fname in files:
                fpath = os.path.join(root, fname)
                try:
                    os.chmod(fpath, stat.S_IWUSR | stat.S_IRUSR)
                except OSError:
                    pass
        shutil.rmtree(tmp_dir, ignore_errors=True)
