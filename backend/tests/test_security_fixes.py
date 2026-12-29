"""Explicit regression tests for all security, sandbox, planner, frontend, and config fixes."""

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
from app.services.ingestion import extract_schema, parse_tabular_bytes, save_parquet
from app.services.llm.local_planner import LocalAnalyticalPlanner
from app.services.sandbox import execute_in_sandbox
from tests.conftest import make_auth_headers

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Fix 1 (prev) & Fix 2 (new): Container isolation, NO storage mount, block ALL file readers
# ---------------------------------------------------------------------------
def test_fix1_sandbox_container_hardening_and_pandas_os_smuggling_blocked(tmp_path):
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    sbx = compose["services"]["sandbox"]
    assert sbx["user"] == "65532:65532"
    assert sbx["read_only"] is True
    assert sbx["mem_limit"] == "1g"
    assert "ALL" in sbx["cap_drop"]
    assert "no-new-privileges:true" in sbx["security_opt"]
    assert compose["networks"]["sandbox_net"]["internal"] is True
    assert "env_file" not in sbx
    # Sandbox MUST NOT mount the shared storage volume!
    assert "volumes" not in sbx or not sbx["volumes"]

    # Quoted package versions in sandbox/Dockerfile
    df_text = (REPO_ROOT / "sandbox" / "Dockerfile").read_text(encoding="utf-8")
    for pkg in ('"numpy>=1.26.4"', '"pandas>=2.2.2"', '"pyarrow>=17.0.0"', '"duckdb>=1.1.0"', '"scipy>=1.14.0"', '"psutil>=6.0.0"'):
        assert pkg in df_text, f"Missing quoted package {pkg} in sandbox/Dockerfile"

    pq = tmp_path / "data.parquet"
    save_parquet(pd.DataFrame({"x": [1, 2, 3]}), pq)

    exploit = "from pandas.io.common import os\nresult = os.popen('whoami').read()"
    res_ast = execute_in_sandbox(pq, exploit, language="python", skip_ast_check=False)
    assert not res_ast.success
    res_rt = execute_in_sandbox(pq, exploit, language="python", skip_ast_check=True)
    assert not res_rt.success
    res_attr = execute_in_sandbox(pq, "result = pd.io.common.os.popen('id').read()", language="python")
    assert not res_attr.success


def test_fix_cross_user_file_reading_completely_blocked(tmp_path):
    user_a_pq = tmp_path / "user_a_data.parquet"
    user_b_pq = tmp_path / "user_b_secret.parquet"
    user_b_csv = tmp_path / "user_b_secret.csv"
    save_parquet(pd.DataFrame({"metric": [10, 20]}), user_a_pq)
    save_parquet(pd.DataFrame({"secret_revenue": [999999]}), user_b_pq)
    user_b_csv.write_text("secret_token\nTOP_SECRET_VALUE\n", encoding="utf-8")

    b_pq_posix = user_b_pq.as_posix()
    b_csv_posix = user_b_csv.as_posix()

    # Every Python file-reading vector blocked BOTH with AST check and with skip_ast_check=True!
    for code in (
        f"result = pd.read_parquet({b_pq_posix!r})",
        f"result = pd.read_csv({b_csv_posix!r})",
        f"result = open({b_csv_posix!r}).read()",
        f"result = np.load({b_pq_posix!r})",
    ):
        r_ast = execute_in_sandbox(user_a_pq, code, language="python", skip_ast_check=False)
        assert not r_ast.success, f"AST should block: {code}"
        r_rt = execute_in_sandbox(user_a_pq, code, language="python", skip_ast_check=True)
        assert not r_rt.success, f"Runtime should block: {code}"
        assert "TOP_SECRET_VALUE" not in str(r_rt.rows)
        assert "999999" not in str(r_rt.rows)

    # DuckDB SQL read_parquet / read_csv blocked
    for bad_sql in (
        f"SELECT * FROM read_parquet('{b_pq_posix}')",  # noqa: S608
        f"SELECT * FROM read_csv('{b_csv_posix}')",  # noqa: S608
    ):
        r_sql = execute_in_sandbox(user_a_pq, bad_sql, language="sql")
        assert not r_sql.success


# ---------------------------------------------------------------------------
# Baseline-aware memory limit (normal queries pass on Linux & Windows; OOM killed!)
# ---------------------------------------------------------------------------
def test_fix2_post_import_network_block_and_pandas_pyarrow_memory_limit(tmp_path):
    pq = tmp_path / "wide.parquet"
    df = pd.DataFrame({"id": list(range(1000)), "val": [float(i) * 1.5 for i in range(1000)]})
    save_parquet(df, pq)

    # Normal pandas/pyarrow/duckdb workload succeeds cleanly with only 128 MB headroom above baseline!
    ok_py = execute_in_sandbox(
        pq,
        "result = {'rows': int(len(df)), 'sum_val': float(df['val'].sum())}",
        language="python",
        memory_mb=128,
    )
    assert ok_py.success, ok_py.error
    assert ok_py.rows == [{"metric": "rows", "value": 1000}, {"metric": "sum_val", "value": 749250.0}]

    # Normal SQL query succeeds cleanly too
    ok_sql = execute_in_sandbox(pq, "SELECT COUNT(*) AS n, SUM(val) AS s FROM data", language="sql", memory_mb=128)
    assert ok_sql.success, ok_sql.error
    assert ok_sql.rows == [{"n": 1000, "s": 749250.0}]

    # Network blocking active AFTER library imports (even bypassing AST check)
    net_attempt = "import socket\ns = socket.socket()\ns.connect(('1.1.1.1', 80))\nresult = 'ESCAPED'\n"
    res_net = execute_in_sandbox(pq, net_attempt, language="python", skip_ast_check=True)
    assert not res_net.success
    assert "disabled" in (res_net.error or "").lower()

    # Touching ~320 MB above post-import baseline with 128 MB headroom MUST be killed!
    oom_attempt = "arr = np.ones(40_000_000, dtype=np.float64)\nresult = float(arr[0])\n"
    res_oom = execute_in_sandbox(pq, oom_attempt, language="python", memory_mb=128, timeout_seconds=15)
    assert not res_oom.success
    assert "memory limit exceeded" in (res_oom.error or "").lower(), res_oom.error


# ---------------------------------------------------------------------------
# Local planner: OR, month filters, lowest/highest month, percentages, TRIM, exact numbers, strict refusal
# ---------------------------------------------------------------------------
def test_fix3_local_planner_exact_numbers_and_strict_refusal(tmp_path):
    # Controlled dataset with leading/trailing spaces so exact numbers prove every filter works!
    df = pd.DataFrame(
        [
            {"order_date": pd.Timestamp("2025-01-10"), "region": "  North ", "revenue": 100.0, "units": 5},
            {"order_date": pd.Timestamp("2025-01-20"), "region": "South", "revenue": 200.0, "units": 10},
            {"order_date": pd.Timestamp("2025-02-15"), "region": "North", "revenue": 300.0, "units": 30},
            {"order_date": pd.Timestamp("2025-03-05"), "region": "East", "revenue": 50.0, "units": 2},
            {"order_date": pd.Timestamp("2025-03-22"), "region": "South", "revenue": 350.0, "units": 25},
        ]
    )
    pq = tmp_path / "planner_exact.parquet"
    save_parquet(df, pq)
    schema = extract_schema(df)
    planner = LocalAnalyticalPlanner()

    def _ask_and_run(q: str):
        resp = planner.generate_with_tools(question=q, schema=schema, history=[])
        tc = resp.tool_calls[0]
        if tc.name != "run_sql":
            return tc.name, tc.arguments
        sbx = execute_in_sandbox(pq, tc.arguments["sql"], language="sql", memory_mb=256)
        assert sbx.success, f"SQL failed for {q!r}: {tc.arguments['sql']} -> {sbx.error}"
        return "run_sql", sbx.rows

    # 1. TRIM spaces in text filter: "  North " + "North" = 100 + 300 = 400.0
    kind, rows = _ask_and_run("Total revenue in North")
    assert kind == "run_sql" and rows[0]["total_revenue"] == 400.0

    # 2. OR filter: North (400) OR East (50) = 450.0
    kind, rows = _ask_and_run("Total revenue in North or East")
    assert kind == "run_sql" and rows[0]["total_revenue"] == 450.0

    # 3. Month filter (named month): January = 100 + 200 = 300.0
    kind, rows = _ask_and_run("Total revenue in January")
    assert kind == "run_sql" and rows[0]["total_revenue"] == 300.0

    # 4. Month filter (YYYY-MM): 2025-02 = 300.0
    kind, rows = _ask_and_run("Total revenue in 2025-02")
    assert kind == "run_sql" and rows[0]["total_revenue"] == 300.0

    # 5. Numeric threshold + date bound: North & units > 20 after 2025-01-31 -> 300.0
    kind, rows = _ask_and_run("Total revenue in North where units > 20 after 2025-01-31")
    assert kind == "run_sql" and rows[0]["total_revenue"] == 300.0

    # 6. Lowest month (Jan=300, Feb=300, Mar=400) & Highest month (Mar=400)
    kind, rows = _ask_and_run("Highest month revenue")
    assert kind == "run_sql" and rows[0]["total_revenue"] == 400.0
    assert str(rows[0]["period"]).startswith("2025-03")

    kind, rows = _ask_and_run("Lowest month revenue")
    assert kind == "run_sql" and rows[0]["total_revenue"] == 300.0

    # 7. Percentage share by region: Total=1000 -> South=55%, North=40%, East=5%
    kind, rows = _ask_and_run("Percentage of revenue by region")
    assert kind == "run_sql"
    share_map = {r["region"]: r["pct_share"] for r in rows}
    assert share_map == {"South": 55.0, "North": 40.0, "East": 5.0}

    # 8. Strict refusal whenever ANY part of the question is not understood
    for tricky in (
        "Total revenue in North for VIP customers",
        "Total revenue excluding refunded orders",
        "Which marketing campaign drove the highest churn?",
        "Total revenue after applying promo discount",
    ):
        kind, args = _ask_and_run(tricky)
        assert kind == "request_clarification", f"Should refuse {tricky!r}, got {args}"
        assert "cannot reliably answer" in args["question"].lower()


# ---------------------------------------------------------------------------
# Tailwind RGB opacity colors & frontend/public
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
# JWT secret, initial admin, trusted proxy XFF, default Anthropic model
# ---------------------------------------------------------------------------
def test_fix5_refuses_missing_short_or_placeholder_jwt_secret(monkeypatch):
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_secret_key="short-secret")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_secret_key="CHANGE_ME_GENERATE_A_LONG_RANDOM_SECRET_KEY_AT_LEAST_32_CHARS")
    assert len(Settings(_env_file=None, jwt_secret_key="a" * 48).jwt_secret_key) == 48


def test_fix6_first_admin_only_via_env_var(client: TestClient, monkeypatch):
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", "")
    get_settings.cache_clear()
    _, first = make_auth_headers(client, "stranger@example.com", "Stranger")
    assert first["user"]["role"] == "analyst"

    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", "root@company.com")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "RootAdminPass123!")
    get_settings.cache_clear()
    bootstrap_initial_admin()
    login = client.post("/api/v1/auth/login", json={"email": "root@company.com", "password": "RootAdminPass123!"})
    assert login.status_code == 200 and login.json()["user"]["role"] == "admin"


def test_fix7_trust_x_forwarded_for_only_from_configured_proxy(monkeypatch):
    def _fake_request(peer: str, xff: str):
        return SimpleNamespace(client=SimpleNamespace(host=peer), headers={"x-forwarded-for": xff} if xff else {})

    monkeypatch.setenv("TRUSTED_PROXY_IPS", "10.0.0.1")
    get_settings.cache_clear()
    assert resolve_client_ip(_fake_request("203.0.113.99", "1.2.3.4")) == "203.0.113.99"
    assert resolve_client_ip(_fake_request("10.0.0.1", "9.9.9.9, 198.51.100.25")) == "198.51.100.25"
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "")
    get_settings.cache_clear()
    assert resolve_client_ip(_fake_request("10.0.0.1", "198.51.100.25")) == "10.0.0.1"


def test_fix8_default_anthropic_model_is_claude_sonnet_5_6(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    assert Settings(_env_file=None, jwt_secret_key="x" * 48).anthropic_model == "claude-sonnet-5-6"
    assert "ANTHROPIC_MODEL=claude-sonnet-5-6" in (REPO_ROOT / ".env.example").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Exact-number regression tests on sample_data/sales_analytics_demo.csv
# ---------------------------------------------------------------------------
def test_sample_dataset_exact_natural_language_questions(tmp_path):
    csv_bytes = (REPO_ROOT / "sample_data" / "sales_analytics_demo.csv").read_bytes()
    df = parse_tabular_bytes(csv_bytes, ".csv")
    pq = tmp_path / "sales_analytics_demo.parquet"
    save_parquet(df, pq)
    schema = extract_schema(df)
    planner = LocalAnalyticalPlanner()

    def _run(question: str):
        resp = planner.generate_with_tools(question=question, schema=schema, history=[])
        tc = resp.tool_calls[0]
        if tc.name != "run_sql":
            return tc.name, tc.arguments, None
        sql = tc.arguments["sql"]
        sbx = execute_in_sandbox(pq, sql, language="sql", memory_mb=256)
        assert sbx.success, f"SQL failed for {question!r}: {sql} -> {sbx.error}"
        return "run_sql", sbx.rows, sql

    # 1. "Which month had the lowest revenue?" -> 2025-02 (105699.50)
    kind, rows, sql = _run("Which month had the lowest revenue?")
    assert kind == "run_sql", rows
    assert "ORDER BY" in sql.upper() and "ASC" in sql.upper()
    assert rows[0]["period"] == "2025-02"
    assert rows[0]["total_revenue"] == 105699.5

    # 2. "Which month had the highest revenue in Europe?" -> 2025-09 (160516.65)
    kind, rows, sql = _run("Which month had the highest revenue in Europe?")
    assert kind == "run_sql", rows
    assert "ORDER BY" in sql.upper() and "DESC" in sql.upper()
    assert "EUROPE" in sql.upper()
    assert rows[0]["period"] == "2025-09"
    assert rows[0]["total_revenue"] == 160516.65

    # 3. "Total revenue last month" -> 2025-12 (141099.16, 9 matching rows)
    kind, rows, sql = _run("Total revenue last month")
    assert kind == "run_sql", rows
    assert "LATEST_MONTH" in sql.upper()
    assert rows[0]["period"] == "2025-12"
    assert rows[0]["total_revenue"] == 141099.16
    assert rows[0]["matching_rows"] == 9

    # 4. "Which region had the highest profit in March 2024?"
    #    MUST rank by TOTAL (SUM) profit -> Asia Pacific (57522.55), NOT max single order!
    kind, rows, sql = _run("Which region had the highest profit in March 2024?")
    assert kind == "run_sql", rows
    assert "SUM(" in sql.upper() and "MAX(" not in sql.upper()
    assert "EXTRACT(MONTH" in sql.upper() and "EXTRACT(YEAR" in sql.upper()
    assert rows[0]["region"] == "Asia Pacific"
    assert rows[0]["total_profit"] == 57522.55
    assert rows[0]["record_count"] == 7

    # 5. "Total revenue by region last month" -> keeps BOTH "by region" grouping AND "2025-12" filter!
    kind, rows, sql = _run("Total revenue by region last month")
    assert kind == "run_sql", rows
    assert "LATEST_MONTH" in sql.upper() and "GROUP BY" in sql.upper() and '"REGION"' in sql.upper()
    assert all(r["period"] == "2025-12" for r in rows)
    by_region = {r["region"]: (r["total_revenue"], r["matching_rows"]) for r in rows}
    assert by_region == {
        "North America": (54634.94, 3),
        "Europe": (38192.96, 3),
        "Latin America": (27071.62, 1),
        "Asia Pacific": (21199.64, 2),
    }

    # Unsupported grouping column / unapplied part MUST refuse instead of silently dropping it
    for bad_q in (
        "Total revenue yesterday",
        "Total revenue last quarter",
        "Total revenue this year",
        "Total revenue last week",
        "Total revenue by nonexistent_col last month",
        "Total percentage of revenue last month",
    ):
        kind, args, _ = _run(bad_q)
        assert kind == "request_clarification", f"Expected refusal for {bad_q!r}, got {args}"
        assert "cannot reliably answer" in args["question"].lower()


# ---------------------------------------------------------------------------
# Render single-disk deployment: USE_REDIS_JOB_QUEUE=false runs reports in-process
# ---------------------------------------------------------------------------
def test_report_completes_inprocess_when_redis_job_queue_disabled(client: TestClient, monkeypatch):
    import time
    from unittest.mock import patch

    from tests.conftest import build_sales_csv_bytes

    # Verify render.yaml disables Redis job queue while keeping REDIS_URL for rate limiting
    render_cfg = yaml.safe_load((REPO_ROOT / "render.yaml").read_text(encoding="utf-8"))
    backend_svc = next(s for s in render_cfg["services"] if s["name"] == "ai-analyst-backend")
    env_map = {e["key"]: e for e in backend_svc["envVars"]}
    assert env_map["USE_REDIS_JOB_QUEUE"]["value"] == "false"
    assert "REDIS_URL" in env_map

    monkeypatch.setenv("USE_REDIS_JOB_QUEUE", "false")
    monkeypatch.setenv("JOB_FALLBACK_INPROCESS", "false")  # Proves it runs in-process even without fallback flag
    get_settings.cache_clear()
    try:
        headers, _ = make_auth_headers(client, "render@example.com")
        ds = client.post(
            "/api/v1/datasets/upload",
            headers=headers,
            files={"file": ("sales.csv", build_sales_csv_bytes(False), "text/csv")},
        ).json()

        # Fail immediately if enqueue_report_job ever tries to touch Redis when USE_REDIS_JOB_QUEUE=false
        def _must_not_call_redis():
            raise AssertionError("Redis job queue must be skipped when USE_REDIS_JOB_QUEUE=false")

        with patch("app.services.jobs._get_redis_client", side_effect=_must_not_call_redis):
            rep = client.post(
                "/api/v1/reports",
                headers=headers,
                json={
                    "dataset_id": ds["id"],
                    "title": "Render In-Process PDF",
                    "report_format": "pdf",
                    "run_async": True,
                },
            )
        assert rep.status_code == 201, rep.text
        job_id = rep.json()["job_id"]
        assert job_id is not None

        status_val = "queued"
        last_poll = {}
        for _ in range(100):
            poll = client.get(f"/api/v1/reports/jobs/{job_id}", headers=headers)
            assert poll.status_code == 200
            last_poll = poll.json()
            status_val = last_poll["status"]
            if status_val in ("completed", "failed"):
                break
            time.sleep(0.15)
        assert status_val == "completed", f"Job did not complete: {last_poll}"

        dl = client.get(f"/api/v1/reports/{rep.json()['id']}/download", headers=headers)
        assert dl.status_code == 200
        assert dl.content.startswith(b"%PDF")
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Cloud Render HTTPS & HTTPS-only Capacitor mobile app verification
# ---------------------------------------------------------------------------
def test_cloud_render_and_https_only_mobile_config():
    import json

    # 1. Settings normalizes Render's postgres:// and postgresql:// URLs for SQLAlchemy 2.x
    s1 = Settings(_env_file=None, jwt_secret_key="x" * 48, database_url="postgres://u:p@h:5432/db")
    s2 = Settings(_env_file=None, jwt_secret_key="x" * 48, database_url="postgresql://u:p@h:5432/db")
    assert s1.database_url == "postgresql+psycopg2://u:p@h:5432/db"
    assert s2.database_url == "postgresql+psycopg2://u:p@h:5432/db"

    # 2. render.yaml HTTPS URLs & strict sandbox isolation (zero DB/secret env vars, zero disk)
    render_cfg = yaml.safe_load((REPO_ROOT / "render.yaml").read_text(encoding="utf-8"))
    svcs = {s["name"]: s for s in render_cfg["services"]}

    backend_env = {e["key"]: e.get("value") for e in svcs["ai-analyst-backend"]["envVars"]}
    frontend_env = {e["key"]: e.get("value") for e in svcs["ai-analyst-frontend"]["envVars"]}
    assert str(backend_env["ALLOWED_ORIGINS"]).startswith("https://")
    assert str(frontend_env["NEXT_PUBLIC_API_URL"]).startswith("https://")
    assert str(frontend_env["NEXT_PUBLIC_API_URL"]).endswith("/api/v1")

    sbx = svcs["ai-analyst-sandbox"]
    sbx_keys = {e["key"] for e in sbx.get("envVars", [])}
    assert sbx_keys == {"SANDBOX_PORT"}
    assert "disk" not in sbx

    # 3. Mobile app: HTTPS-only cloud URL, NO Server address screen, NO port 8000 health check, NO debug cleartext overlay
    cap = json.loads((REPO_ROOT / "mobile" / "capacitor.config.json").read_text(encoding="utf-8"))
    assert cap["server"]["url"].startswith("https://")
    assert cap["server"]["cleartext"] is False
    assert cap["server"]["androidScheme"] == "https"
    assert "*" not in cap["server"]["allowNavigation"]

    nsc = (REPO_ROOT / "mobile" / "android" / "app" / "src" / "main" / "res" / "xml" / "network_security_config.xml").read_text(encoding="utf-8")
    assert 'cleartextTrafficPermitted="false"' in nsc
    assert not (REPO_ROOT / "mobile" / "android" / "app" / "src" / "debug" / "AndroidManifest.xml").exists()

    app_js = (REPO_ROOT / "mobile" / "www" / "app.js").read_text(encoding="utf-8")
    assert ":8000" not in app_js
    assert "serverInput" not in app_js


# ---------------------------------------------------------------------------
# College demo flags: DISABLE_PUBLIC_REGISTRATION + SYNC_REPORTS_ONLY
# ---------------------------------------------------------------------------
def test_college_demo_flags_disable_registration_and_sync_reports(client: TestClient, monkeypatch):
    from unittest.mock import patch

    from tests.conftest import build_sales_csv_bytes

    monkeypatch.setenv("DISABLE_PUBLIC_REGISTRATION", "true")
    monkeypatch.setenv("SYNC_REPORTS_ONLY", "true")
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", "demo@college.edu")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "DemoCollegePass123!")
    get_settings.cache_clear()
    try:
        # Public registration MUST be blocked
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "outsider@example.com", "full_name": "Outsider", "password": "StrongPass123!"},
        )
        assert reg.status_code == 403

        # Single demo login created from env vars works cleanly
        bootstrap_initial_admin()
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "demo@college.edu", "password": "DemoCollegePass123!"},
        )
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        # Upload & ask chat question
        ds = client.post(
            "/api/v1/datasets/upload",
            headers=headers,
            files={"file": ("sales.csv", build_sales_csv_bytes(False), "text/csv")},
        ).json()

        # Even with run_async=True, SYNC_REPORTS_ONLY executes synchronously without queueing
        def _must_not_enqueue(*_args, **_kwargs):
            raise AssertionError("enqueue_report_job must not be called when SYNC_REPORTS_ONLY=true")

        with patch("app.routers.reports.enqueue_report_job", side_effect=_must_not_enqueue):
            rep = client.post(
                "/api/v1/reports",
                headers=headers,
                json={"dataset_id": ds["id"], "title": "Demo Sync PDF", "report_format": "pdf", "run_async": True},
            )
        assert rep.status_code == 201, rep.text
        data = rep.json()
        assert data["status"] == "ready"
        assert data["job_id"] is None

        dl = client.get(f"/api/v1/reports/{data['id']}/download", headers=headers)
        assert dl.status_code == 200 and dl.content.startswith(b"%PDF")
    finally:
        get_settings.cache_clear()
