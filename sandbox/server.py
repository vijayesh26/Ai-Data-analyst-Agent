"""Isolated HTTP execution server running inside the locked-down sandbox container.

Deployed on an internal-only Docker network (no internet, no DB/Redis, no secrets,
read-only rootfs, UID 65532, cap_drop: ALL, no-new-privileges, read-only /storage mount).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ALLOWED_STORAGE_ROOT = Path(os.environ.get("SANDBOX_STORAGE_ROOT", "/storage")).resolve()
RUNNER_PATH = Path(__file__).parent / "runner.py"


def _resolve_ro_parquet(relative_path: str) -> Path:
    candidate = (ALLOWED_STORAGE_ROOT / relative_path.lstrip("/")).resolve()
    candidate.relative_to(ALLOWED_STORAGE_ROOT)
    if not candidate.exists() or candidate.suffix.lower() != ".parquet":
        raise FileNotFoundError("Parquet dataset not found")
    return candidate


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
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 200_000:
                self._send_json(400, {"success": False, "error": "Invalid payload size"})
                return
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            pq = _resolve_ro_parquet(str(payload["relative_parquet_path"]))
            timeout_s = max(1, min(60, int(payload.get("timeout_s", 15))))
            memory_mb = max(128, min(2048, int(payload.get("memory_mb", 512))))
            max_rows = max(1, min(5000, int(payload.get("max_rows", 1000))))
        except Exception as exc:
            self._send_json(400, {"success": False, "error": str(exc)})
            return

        worker_payload = json.dumps(
            {
                "parquet_path": str(pq),
                "language": payload.get("language", "sql"),
                "code": payload.get("code", ""),
                "memory_mb": memory_mb,
                "timeout_s": timeout_s,
                "max_rows": max_rows,
            }
        )
        tmp_dir = tempfile.mkdtemp(prefix="sbx_", dir="/tmp")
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
        try:
            proc = subprocess.run(  # noqa: S603
                [sys.executable, str(RUNNER_PATH)],
                input=worker_payload,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                cwd=tmp_dir,
                env=minimal_env,
                check=False,
            )
            lines = (proc.stdout or "").strip().splitlines()
            if lines:
                parsed = json.loads(lines[-1])
                self._send_json(200 if parsed.get("success") else 422, parsed)
                return
            self._send_json(500, {"success": False, "error": (proc.stderr or "Sandbox failed")[:500]})
        except subprocess.TimeoutExpired:
            self._send_json(408, {"success": False, "error": f"Execution timed out after {timeout_s}s."})
        except Exception as exc:
            self._send_json(500, {"success": False, "error": str(exc)})


def main() -> None:
    port = int(os.environ.get("SANDBOX_PORT", "9000"))
    server = HTTPServer(("0.0.0.0", port), SandboxHandler)
    server.serve_forever()


if __name__ == "__main__":
    main()
