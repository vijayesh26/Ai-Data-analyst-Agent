"""Minimal isolated sandbox runner script (executed as unprivileged user UID 65532).

Ordering guarantee:
1. Heavy C-extension libraries (numpy, pandas, pyarrow, duckdb) are imported FIRST and
   the read-only parquet file is loaded into memory cleanly.
2. ONLY AFTER imports complete:
   - Network access is disabled (socket, create_connection, getaddrinfo, urllib, http.client)
   - Process-spawning & file-write APIs (subprocess, os.system, os.popen, builtins.open) are blocked
   - POSIX CPU and data-segment limits are applied (RLIMIT_DATA, never pre-import RLIMIT_AS
     which breaks pandas/pyarrow/OpenBLAS virtual memory mappings)
3. User/LLM code runs in a restricted namespace with hardened __import__ blocking
   module-attribute smuggling such as `from pandas.io.common import os`.
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import os
import subprocess
import sys
import traceback
import types


def _apply_post_import_limits(memory_mb: int, timeout_s: int) -> None:
    try:
        import resource

        # Apply CPU limit safely
        cpu_limit = max(2, int(timeout_s) + 2)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit))

        # Apply RLIMIT_DATA (heap growth cap) rather than RLIMIT_AS so Arrow/OpenBLAS
        # virtual address reservations do not crash legitimate pandas/pyarrow workloads.
        mem_bytes = int(memory_mb) * 1024 * 1024
        try:
            current_soft, current_hard = resource.getrlimit(resource.RLIMIT_DATA)
            if current_hard == resource.RLIM_INFINITY or mem_bytes <= current_hard:
                resource.setrlimit(resource.RLIMIT_DATA, (mem_bytes, current_hard))
        except (ValueError, OSError):
            pass
    except Exception:  # noqa: S110
        # Non-POSIX platforms (Windows) rely on the parent psutil RSS memory watchdog.
        pass


def _disable_network_and_exec() -> None:
    import socket

    def _blocked_net(*_args, **_kwargs):
        raise PermissionError("Network access is disabled inside the sandbox.")

    socket.socket = _blocked_net
    socket.create_connection = _blocked_net
    socket.getaddrinfo = _blocked_net
    socket.socketpair = _blocked_net

    for mod_name, attrs in (
        ("urllib.request", ("urlopen",)),
        ("http.client", ("HTTPConnection", "HTTPSConnection")),
    ):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            for attr in attrs:
                if hasattr(mod, attr):
                    setattr(mod, attr, _blocked_net)

    def _blocked_exec(*_args, **_kwargs):
        raise PermissionError("OS command execution is disabled inside the sandbox.")

    for attr in ("system", "popen", "execv", "execl", "execve", "execlp", "spawnv", "spawnl", "fork"):
        if hasattr(os, attr):
            setattr(os, attr, _blocked_exec)
    for attr in ("Popen", "run", "call", "check_call", "check_output"):
        if hasattr(subprocess, attr):
            setattr(subprocess, attr, _blocked_exec)


def _serialize_val(v):
    if v is None:
        return None
    try:
        import numpy as np
        import pandas as pd

        if isinstance(v, (np.bool_, bool)):
            return bool(v)
        if isinstance(v, np.integer):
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
    except Exception:  # noqa: S110
        pass
    if isinstance(v, (int, str, bool)):
        return v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return round(v, 6)
    return str(v)


def _df_to_payload(df, max_rows: int):
    truncated = len(df) > max_rows
    sliced = df.head(max_rows)
    cols = [str(c) for c in sliced.columns]
    rows = [
        {col: _serialize_val(val) for col, val in zip(cols, tup, strict=False)}
        for tup in sliced.itertuples(index=False, name=None)
    ]
    return cols, rows, int(len(df)), truncated


def _make_safe_import(orig_import, allowed_roots: set[str]):
    def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level != 0:
            raise ImportError("Relative imports are disabled inside the sandbox.")
        root = name.split(".")[0]
        if root not in allowed_roots:
            raise ImportError(f"Import of '{root}' is disabled inside the sandbox.")
        # Reject internal submodule smuggling like `pandas.io.common`
        if name.startswith("pandas.") and name not in {"pandas.api", "pandas.tseries"}:
            raise ImportError(f"Submodule import '{name}' is disabled inside the sandbox.")
        mod = orig_import(name, globals, locals, fromlist, level)
        if fromlist:
            for item in fromlist:
                if item == "*":
                    raise ImportError("Wildcard imports are disabled inside the sandbox.")
                if item in {"os", "sys", "subprocess", "socket", "shutil", "pathlib", "ctypes", "builtins", "importlib", "io", "urllib", "http", "requests", "ssl"}:
                    raise ImportError(f"Import of '{item}' from '{name}' is disabled inside the sandbox.")
                attr = getattr(mod, item, None)
                if isinstance(attr, types.ModuleType):
                    attr_root = (attr.__name__ or "").split(".")[0]
                    if attr_root not in allowed_roots:
                        raise ImportError(
                            f"Smuggled module '{attr.__name__}' via '{name}.{item}' is disabled inside the sandbox."
                        )
        return mod

    return _safe_import


def main() -> None:
    payload = json.loads(sys.stdin.read())
    parquet_path = payload["parquet_path"]
    language = payload["language"]
    code = payload["code"]
    memory_mb = int(payload["memory_mb"])
    timeout_s = int(payload["timeout_s"])
    max_rows = int(payload["max_rows"])

    # STEP 1: Import data libraries & read parquet BEFORE disabling network / setting heap limits
    import duckdb
    import numpy as np
    import pandas as pd

    df_src = pd.read_parquet(parquet_path)

    # Record baseline RSS after imports so container/watchdog measures user code growth properly
    baseline_rss_mb = 0.0
    try:
        import psutil

        baseline_rss_mb = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
    except Exception:  # noqa: S110
        pass

    # STEP 2: Apply post-import resource limits, network disabling & OS-exec lockdown
    _apply_post_import_limits(memory_mb, timeout_s)
    _disable_network_and_exec()

    if language == "sql":
        conn = duckdb.connect(
            database=":memory:",
            config={
                "enable_external_access": False,
                "threads": 2,
                "memory_limit": f"{max(128, int(memory_mb * 0.75))}MB",
            },
        )
        try:
            conn.register("data", df_src)
            result_df = conn.execute(code).fetchdf()
        finally:
            conn.close()
        cols, rows, row_count, truncated = _df_to_payload(result_df, max_rows)
        print(
            json.dumps(
                {
                    "success": True,
                    "columns": cols,
                    "rows": rows,
                    "row_count": row_count,
                    "truncated": truncated,
                    "stdout": "",
                    "summary_text": "",
                    "baseline_rss_mb": round(baseline_rss_mb, 2),
                }
            )
        )
        return

    # STEP 3: Python execution with restricted builtins and hardened __import__
    import builtins as _bi

    allowed_mods = {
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
    safe_import = _make_safe_import(_bi.__import__, allowed_mods)

    def _blocked_open(*_args, **_kwargs):
        raise PermissionError("File I/O is disabled inside the sandbox.")

    _bi.open = _blocked_open

    safe_builtins = {
        "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
        "enumerate": enumerate, "filter": filter, "float": float, "int": int,
        "len": len, "list": list, "map": map, "max": max, "min": min,
        "pow": pow, "print": print, "range": range, "reversed": reversed,
        "round": round, "set": set, "sorted": sorted, "str": str, "sum": sum,
        "tuple": tuple, "zip": zip, "True": True, "False": False, "None": None,
        "isinstance": isinstance, "bytearray": bytearray, "bytes": bytes,
        "__import__": safe_import,
    }

    env_globals = {
        "__builtins__": safe_builtins,
        "df": df_src.copy(deep=True),
        "pd": pd,
        "np": np,
        "result": None,
        "summary": "",
    }
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        exec(compile(code, "<sandbox>", "exec"), env_globals, env_globals)  # noqa: S102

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
        cols, rows, row_count, truncated = _df_to_payload(pd.DataFrame(res), max_rows)
    elif res is not None:
        cols = ["result"]
        rows = [{"result": _serialize_val(res)}]
        row_count = 1
        truncated = False
    else:
        cols, rows, row_count, truncated = [], [], 0, False

    print(
        json.dumps(
            {
                "success": True,
                "columns": cols,
                "rows": rows,
                "row_count": row_count,
                "truncated": truncated,
                "stdout": stdout_text,
                "summary_text": summary_text[:4000],
                "baseline_rss_mb": round(baseline_rss_mb, 2),
            }
        )
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            json.dumps(
                {
                    "success": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "traceback": traceback.format_exc(limit=3)[-1000:],
                }
            )
        )
        sys.exit(1)
