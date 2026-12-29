"""Explicit regression tests for all 8 security, sandbox, planner, frontend, and config fixes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.client_ip import resolve_client_ip
from app.config import Settings, get_settings
from app.main import bootstrap_initial_admin
from app.services.ingestion import save_parquet
from app.services.llm.local_planner import LocalAnalyticalPlanner
from app.services.sandbox import execute_in_sandbox
from tests.conftest import make_auth_headers

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Fix 1: Locked-down container sandbox + block `from pandas.io.common import os`
# ---------------------------------------------------------------------------
def test_fix1_sandbox_container_hardening_and_pandas_os_smuggling_blocked(tmp_path):
    # Verify docker-compose defines separate locked-down sandbox container
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    sbx = compose["services"]["sandbox"]
    assert sbx["user"] == "65532:65532"
    assert sbx["read_only"] is True
    assert "ALL" in sbx["cap_drop"]
    assert "no-new-privileges:true" in sbx["security_opt"]
    assert compose["networks"]["sandbox_net"]["internal"] is True
    assert "env_file" not in sbx
    assert any(v.endswith(":ro") for v in sbx["volumes"])
    assert (REPO_ROOT / "sandbox" / "Dockerfile").exists()
    assert (REPO_ROOT / "sandbox" / "runner.py").exists()
    assert (REPO_ROOT / "sandbox" / "server.py").exists()

    # Create dataset
    pq = tmp_path / "data.parquet"
    save_parquet(pd.DataFrame({"x": [1, 2, 3]}), pq)

    exploit = "from pandas.io.common import os\nresult = os.popen('whoami').read()"

    # Blocked by AST validation
    res_ast = execute_in_sandbox(pq, exploit, language="python", skip_ast_check=False)
    assert not res_ast.success
    assert "not allowed" in (res_ast.error or "").lower()

    # ALSO blocked at runtime even when AST validation is completely bypassed!
    res_rt = execute_in_sandbox(pq, exploit, language="python", skip_ast_check=True)
    assert not res_rt.success
    assert "disabled" in (res_rt.error or "").lower() or "import" in (res_rt.error or "").lower()

    # Attribute traversal escape also blocked
    res_attr = execute_in_sandbox(pq, "result = pd.io.common.os.popen('id').read()", language="python")
    assert not res_attr.success


# ---------------------------------------------------------------------------
# Fix 2: Network blocking AFTER library imports + memory limits work with pandas/pyarrow
# ---------------------------------------------------------------------------
def test_fix2_post_import_network_block_and_pandas_pyarrow_memory_limit(tmp_path):
    pq = tmp_path / "wide.parquet"
    df = pd.DataFrame({"id": list(range(1000)), "val": [float(i) * 1.5 for i in range(1000)]})
    save_parquet(df, pq)

    # Normal pandas/pyarrow/duckdb workload succeeds cleanly under 512 MB limit
    ok_py = execute_in_sandbox(
        pq,
        "result = {'rows': int(len(df)), 'sum_val': float(df['val'].sum())}",
        language="python",
        memory_mb=512,
    )
    assert ok_py.success, ok_py.error
    assert ok_py.rows == [{"metric": "rows", "value": 1000}, {"metric": "sum_val", "value": 749250.0}]

    # Verify network blocking is active at runtime AFTER imports (bypass AST check)
    net_attempt = (
        "import socket\n"
        "s = socket.socket()\n"
        "s.connect(('1.1.1.1', 80))\n"
        "result = 'ESCAPED'\n"
    )
    res_net = execute_in_sandbox(pq, net_attempt, language="python", skip_ast_check=True)
    assert not res_net.success
    assert "disabled" in (res_net.error or "").lower()

    # Verify excessive memory allocation (touched physical RAM) is killed by watchdog under tight limit
    oom_attempt = "arr = np.ones(60_000_000, dtype=np.float64)\nresult = float(arr[0])\n"
    res_oom = execute_in_sandbox(pq, oom_attempt, language="python", memory_mb=320, timeout_seconds=10)
    assert not res_oom.success
    assert "memory limit exceeded" in (res_oom.error or "").lower(), res_oom.error


# ---------------------------------------------------------------------------
# Fix 3: Local planner applies filters, dates, thresholds OR honestly refuses
# ---------------------------------------------------------------------------
def test_fix3_local_planner_filters_dates_thresholds_and_honest_refusal():
    planner = LocalAnalyticalPlanner()
    schema = [
        {"name": "order_date", "raw_name": "order_date", "inferred_type": "datetime", "dtype": "datetime64[ns]", "sample_values": ["2025-01-15"]},
        {"name": "region", "raw_name": "region", "inferred_type": "categorical", "dtype": "str", "sample_values": ["North", "South", "East"]},
        {"name": "revenue", "raw_name": "revenue", "inferred_type": "numeric", "dtype": "float64", "sample_values": [1200.0]},
        {"name": "units", "raw_name": "units", "inferred_type": "numeric", "dtype": "int64", "sample_values": [10]},
    ]

    # Numeric threshold + categorical filter + date bound -> exact WHERE clauses!
    r1 = planner.generate_with_tools(
        question="Total revenue in North where units > 20 after 2025-05-01",
        schema=schema,
        history=[],
    )
    assert r1.tool_calls[0].name == "run_sql"
    sql1 = r1.tool_calls[0].arguments["sql"]
    assert "WHERE" in sql1
    assert '"units"' in sql1 and "> 20.0" in sql1
    assert "North" in sql1
    assert "2025-05-01" in sql1

    # Date range + year filter
    r2 = planner.generate_with_tools(
        question="How many rows between 2025-01-01 and 2025-06-30",
        schema=schema,
        history=[],
    )
    assert r2.tool_calls[0].name == "run_sql"
    sql2 = r2.tool_calls[0].arguments["sql"]
    assert "2025-01-01" in sql2 and "2025-06-30" in sql2

    # Unparseable filter -> MUST refuse honestly, never silently answer unfiltered!
    r3 = planner.generate_with_tools(
        question="Total revenue excluding refunded orders",
        schema=schema,
        history=[],
    )
    assert r3.tool_calls[0].name == "request_clarification"
    assert "cannot reliably answer" in r3.tool_calls[0].arguments["question"].lower()

    # Unknown / unrelated question -> MUST refuse, never silently return random grouping!
    r4 = planner.generate_with_tools(
        question="Which marketing campaign drove the highest churn?",
        schema=schema,
        history=[],
    )
    assert r4.tool_calls[0].name == "request_clarification"
    assert "cannot reliably answer" in r4.tool_calls[0].arguments["question"].lower()


# ---------------------------------------------------------------------------
# Fix 4: Tailwind RGB opacity colors & frontend/public directory
# ---------------------------------------------------------------------------
def test_fix4_tailwind_rgb_opacity_and_public_dir():
    tw = (REPO_ROOT / "frontend" / "tailwind.config.ts").read_text(encoding="utf-8")
    css = (REPO_ROOT / "frontend" / "src" / "app" / "globals.css").read_text(encoding="utf-8")
    assert "rgb(var(--primary) / <alpha-value>)" in tw
    assert "rgb(var(--surface-elevated) / <alpha-value>)" in tw
    assert "--primary: 37 99 235;" in css
    assert "--primary: 59 130 246;" in css
    assert (REPO_ROOT / "frontend" / "public").is_dir()


# ---------------------------------------------------------------------------
# Fix 5: Refuse to start with missing, short, or placeholder JWT secret
# ---------------------------------------------------------------------------
def test_fix5_refuses_missing_short_or_placeholder_jwt_secret(monkeypatch):
    # Missing
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)

    # Too short
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_secret_key="short-secret")

    # Placeholder
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_secret_key="CHANGE_ME_GENERATE_A_LONG_RANDOM_SECRET_KEY_AT_LEAST_32_CHARS")

    # Valid strong secret works
    valid = Settings(_env_file=None, jwt_secret_key="a" * 48)
    assert len(valid.jwt_secret_key) == 48


# ---------------------------------------------------------------------------
# Fix 6: First admin set ONLY through env variable
# ---------------------------------------------------------------------------
def test_fix6_first_admin_only_via_env_var(client: TestClient, monkeypatch):
    # Without INITIAL_ADMIN_EMAIL, even the VERY FIRST registrant is only 'analyst'
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", "")
    get_settings.cache_clear()
    _, first = make_auth_headers(client, "stranger@example.com", "Stranger")
    assert first["user"]["role"] == "analyst"

    # Explicit bootstrap creates admin from env vars
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", "root@company.com")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "RootAdminPass123!")
    get_settings.cache_clear()
    bootstrap_initial_admin()

    login = client.post(
        "/api/v1/auth/login",
        json={"email": "root@company.com", "password": "RootAdminPass123!"},
    )
    assert login.status_code == 200
    assert login.json()["user"]["role"] == "admin"


# ---------------------------------------------------------------------------
# Fix 7: Trust X-Forwarded-For ONLY from configured proxy
# ---------------------------------------------------------------------------
def test_fix7_trust_x_forwarded_for_only_from_configured_proxy(monkeypatch):
    def _fake_request(peer: str, xff: str):
        headers = {"x-forwarded-for": xff} if xff else {}
        return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers)

    # Untrusted peer spoofing X-Forwarded-For -> header MUST be ignored
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "10.0.0.1")
    get_settings.cache_clear()
    assert resolve_client_ip(_fake_request("203.0.113.99", "1.2.3.4")) == "203.0.113.99"

    # Trusted proxy -> honors real client IP, ignoring spoofed leftmost hop
    assert resolve_client_ip(_fake_request("10.0.0.1", "9.9.9.9, 198.51.100.25")) == "198.51.100.25"

    # Empty TRUSTED_PROXY_IPS -> never trust XFF
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "")
    get_settings.cache_clear()
    assert resolve_client_ip(_fake_request("10.0.0.1", "198.51.100.25")) == "10.0.0.1"


# ---------------------------------------------------------------------------
# Fix 8: Default Anthropic model is claude-sonnet-5-6
# ---------------------------------------------------------------------------
def test_fix8_default_anthropic_model_is_claude_sonnet_5_6(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    s = Settings(_env_file=None, jwt_secret_key="x" * 48)
    assert s.anthropic_model == "claude-sonnet-5-6"
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "ANTHROPIC_MODEL=claude-sonnet-5-6" in env_example
