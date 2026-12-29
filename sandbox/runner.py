"""Minimal isolated sandbox runner script (executed as unprivileged user UID 65532).

Security guarantees:
1. Receives ONLY the current request's dataset (base64 parquet bytes OR single temp path
   which is unlinked immediately after loading into memory — zero filesystem exposure).
2. Heavy C-extension libraries (duckdb, numpy, pandas, pyarrow) are imported FIRST and
   the dataset is loaded into memory cleanly.
3. Writes `baseline_rss_mb` to `ready_file` (if provided) so the parent psutil RSS-delta
   watchdog applies `memory_mb` STRICTLY ON TOP of the post-import baseline memory.
4. ONLY AFTER imports & dataset loading complete:
   - ALL file readers (pd.read_parquet, pd.read_csv, pd.read_excel, np.load, pyarrow.*,
     builtins.open, etc.) and file writers are disabled.
   - Network access is disabled (socket, create_connection, getaddrinfo, urllib, http.client).
   - Process-spawning APIs (os.system, os.popen, subprocess.*) are disabled.
   - POSIX CPU limit is applied cleanly.
5. User/LLM code runs in a restricted namespace with hardened __import__ blocking
   module-attribute smuggling such as `from pandas.io.common import os`.
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import math
import os
import subprocess
import sys
import traceback
import types
from pathlib import Path


def _apply_cpu_limit(timeout_s: int) -> None:
    try:
        import resource

        cpu_limit = max(2, int(timeout_s) + 2)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit))
    except Exception:  # noqa: S110
        pass


def _disable_io_network_and_exec(pd, np) -> None:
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

    def _blocked_file_io(*_args, **_kwargs):
        raise PermissionError("File I/O is disabled inside the sandbox.")

    # Block ALL pandas file readers & constructors
    for fn_name in (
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
        "to_pickle",
    ):
        if hasattr(pd, fn_name):
            setattr(pd, fn_name, _blocked_file_io)

    # Block pandas DataFrame file write methods when given a path/buffer
    for method_name in (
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
    ):
        if hasattr(pd.DataFrame, method_name):
            setattr(pd.DataFrame, method_name, _blocked_file_io)

    # Block numpy file readers/writers
    for fn_name in ("load", "loadtxt", "genfromtxt", "fromfile", "memmap", "save", "savez", "savez_compressed", "savetxt"):
        if hasattr(np, fn_name):
            setattr(np, fn_name, _blocked_file_io)

    # Block pyarrow file readers if already imported
    for pa_mod_name in ("pyarrow", "pyarrow.parquet", "pyarrow.csv", "pyarrow.ipc", "pyarrow.feather"):
        pa_mod = sys.modules.get(pa_mod_name)
        if pa_mod is not None:
            for attr in ("read_table", "read_csv", "read_feather", "OSFile", "memory_map", "ParquetFile", "open_file"):
                if hasattr(pa_mod, attr):
                    setattr(pa_mod, attr, _blocked_file_io)

    # Block builtins.open and os.open/listdir/scandir
    import builtins as _bi

    _bi.open = _blocked_file_io
    for attr in ("open", "listdir", "scandir", "walk", "remove", "unlink", "rename", "mkdir", "makedirs", "rmdir"):
        if hasattr(os, attr):
            setattr(os, attr, _blocked_file_io)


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
    forbidden_items = {
        "os",
        "sys",
        "subprocess",
        "socket",
        "shutil",
        "pathlib",
        "ctypes",
        "builtins",
        "importlib",
        "io",
        "urllib",
        "http",
        "requests",
        "ssl",
        "pyarrow",
    }

    def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level != 0:
            raise ImportError("Relative imports are disabled inside the sandbox.")
        root = name.split(".")[0]
        if root not in allowed_roots:
            raise ImportError(f"Import of '{root}' is disabled inside the sandbox.")
        if name.startswith("pandas.") and name not in {"pandas.api", "pandas.tseries"}:
            raise ImportError(f"Submodule import '{name}' is disabled inside the sandbox.")
        mod = orig_import(name, globals, locals, fromlist, level)
        if fromlist:
            for item in fromlist:
                if item == "*":
                    raise ImportError("Wildcard imports are disabled inside the sandbox.")
                if item in forbidden_items:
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
    language = payload["language"]
    code = payload["code"]
    memory_mb = int(payload["memory_mb"])
    timeout_s = int(payload["timeout_s"])
    max_rows = int(payload["max_rows"])
    ready_file = payload.get("ready_file")

    # STEP 1: Import data libraries & load ONLY the current request's dataset into memory
    import duckdb
    import numpy as np
    import pandas as pd

    if payload.get("parquet_b64"):
        raw_bytes = base64.b64decode(payload["parquet_b64"])
        df_src = pd.read_parquet(io.BytesIO(raw_bytes))
        del raw_bytes
    else:
        pq_path = Path(payload["parquet_path"])
        df_src = pd.read_parquet(pq_path)
        # Immediately unlink request copy so no dataset file exists on disk during execution
        try:
            pq_path.unlink(missing_ok=True)
        except OSError:
            pass

    # Measure baseline RSS strictly AFTER imports and dataset load
    baseline_rss_mb = 0.0
    try:
        import psutil

        baseline_rss_mb = psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
    except Exception:  # noqa: S110
        pass

    # Signal baseline to parent watchdog so memory_mb is applied ON TOP of post-import baseline
    if ready_file:
        try:
            Path(ready_file).write_text(json.dumps({"baseline_rss_mb": baseline_rss_mb}), encoding="utf-8")
        except OSError:
            pass

    # STEP 2: Apply CPU limit, disable ALL file readers/writers, network, and OS execution
    _apply_cpu_limit(timeout_s)
    _disable_io_network_and_exec(pd, np)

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
