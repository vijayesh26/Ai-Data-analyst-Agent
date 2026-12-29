"""Isolated HTTP execution server running inside the locked-down sandbox container.

Security properties:
- NO shared storage volume mounted — receives ONLY the current request's dataset bytes
  (base64-encoded Parquet) in the POST body. Cannot see any other user's dataset.
- Runs as UID/GID 65532 on an internal-only Docker network (no internet, no DB/Redis, no secrets).
- Enforces baseline-aware RSS memory limit (memory_mb ON TOP of post-import baseline RSS)
  and wall-clock timeout per execution.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import psutil

RUNNER_PATH = Path(__file__).parent / "runner.py"
MAX_REQUEST_BYTES = int(os.environ.get("SANDBOX_MAX_REQUEST_BYTES", str(80 * 1024 * 1024)))


def _run_with_baseline_watchdog(worker_payload: dict, tmp_dir: str, timeout_s: int, memory_mb: int) -> dict:
    ready_file = Path(tmp_dir) / "ready.json"
    worker_payload["ready_file"] = str(ready_file)
    minimal_env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": tmp_dir,
        "TMP": tmp_dir,
        "TEMP": tmp_dir,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
    }
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, str(RUNNER_PATH)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=tmp_dir,
        env=minimal_env,
    )
    killed_reason: list[str] = []
    stop_watch = threading.Event()
    peak_delta_mb = 0.0

    def _watchdog() -> None:
        nonlocal peak_delta_mb
        baseline_mb: float | None = None
        try:
            parent = psutil.Process(proc.pid)
            while not stop_watch.is_set() and proc.poll() is None:
                if baseline_mb is None and ready_file.exists():
                    try:
                        baseline_mb = float(json.loads(ready_file.read_text(encoding="utf-8")).get("baseline_rss_mb", 0.0))
                    except Exception:  # noqa: S110
                        pass
                if baseline_mb is not None:
                    procs = [parent]
                    try:
                        procs.extend(parent.children(recursive=True))
                    except psutil.NoSuchProcess:
                        pass
                    total_rss = 0.0
                    for m in procs:
                        try:
                            total_rss += m.memory_info().rss / (1024 * 1024)
                        except psutil.NoSuchProcess:
                            continue
                    delta = max(0.0, total_rss - baseline_mb)
                    if delta > peak_delta_mb:
                        peak_delta_mb = delta
                    if delta > memory_mb:
                        killed_reason.append(
                            f"Memory limit exceeded ({delta:.1f} MB above baseline > {memory_mb} MB)."
                        )
                        for m in reversed(procs):
                            try:
                                m.kill()
                            except psutil.NoSuchProcess:
                                pass
                        break
                stop_watch.wait(0.05)
        except Exception:  # noqa: S110
            pass

    watcher = threading.Thread(target=_watchdog, daemon=True)
    watcher.start()
    try:
        stdout, stderr = proc.communicate(input=json.dumps(worker_payload), timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return {"success": False, "error": f"Execution timed out after {timeout_s}s."}
    finally:
        stop_watch.set()
        watcher.join(timeout=0.5)

    if killed_reason:
        return {"success": False, "error": killed_reason[0]}

    lines = (stdout or "").strip().splitlines()
    if lines:
        parsed = json.loads(lines[-1])
        parsed["peak_delta_mb"] = round(peak_delta_mb, 2)
        return parsed
    return {"success": False, "error": (stderr or "Sandbox failed")[:500]}


class SandboxHandler(BaseHTTPRequestHandler):
    def log_message(self, _format: str, *_args) -> None:
        return

    def _send_json(self, status: int, body: dict) -> None:
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "uid": os.getuid() if hasattr(os, "getuid") else -1})
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        if self.path != "/execute":
            self._send_json(404, {"error": "Not found"})
            return
        tmp_dir: str | None = None
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_REQUEST_BYTES:
                self._send_json(400, {"success": False, "error": "Invalid payload size"})
                return
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not payload.get("parquet_b64"):
                self._send_json(400, {"success": False, "error": "Missing parquet_b64 dataset payload"})
                return
            timeout_s = max(1, min(60, int(payload.get("timeout_s", 15))))
            memory_mb = max(32, min(1024, int(payload.get("memory_mb", 512))))
            max_rows = max(1, min(5000, int(payload.get("max_rows", 1000))))

            tmp_dir = tempfile.mkdtemp(prefix="sbx_", dir="/tmp")  # noqa: S108
            worker_payload = {
                "parquet_b64": payload["parquet_b64"],
                "language": payload.get("language", "sql"),
                "code": payload.get("code", ""),
                "memory_mb": memory_mb,
                "timeout_s": timeout_s,
                "max_rows": max_rows,
            }
            result = _run_with_baseline_watchdog(worker_payload, tmp_dir, timeout_s, memory_mb)
            self._send_json(200 if result.get("success") else 422, result)
        except Exception as exc:
            self._send_json(500, {"success": False, "error": str(exc)})
        finally:
            if tmp_dir:
                shutil.rmtree(tmp_dir, ignore_errors=True)


def main() -> None:
    port = int(os.environ.get("SANDBOX_PORT", "9000"))
    server = HTTPServer(("0.0.0.0", port), SandboxHandler)
    server.serve_forever()


if __name__ == "__main__":
    main()
