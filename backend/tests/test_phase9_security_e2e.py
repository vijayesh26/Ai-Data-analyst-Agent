"""Additional Phase 9 security, retry-loop, rate-limiting, cross-tenant, and async job tests."""

from __future__ import annotations

import time
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient

from app.config import get_settings
from app.rate_limit import rate_limiter
from app.services.agent import run_analyst_agent
from app.services.ingestion import save_parquet
from app.services.llm.base import LLMResponse, ToolCall
from tests.conftest import build_sales_csv_bytes, make_auth_headers


def test_rate_limiter_enforces_429_with_retry_after(client: TestClient):
    settings = get_settings()
    orig = settings.rate_limit_auth_per_minute
    settings.rate_limit_auth_per_minute = 2
    rate_limiter.reset()
    try:
        r1 = client.post("/api/v1/auth/login", json={"email": "a@b.com", "password": "wrong"})
        r2 = client.post("/api/v1/auth/login", json={"email": "a@b.com", "password": "wrong"})
        r3 = client.post("/api/v1/auth/login", json={"email": "a@b.com", "password": "wrong"})
        assert r1.status_code == 401
        assert r2.status_code == 401
        assert r3.status_code == 429
        assert "retry-after" in r3.headers
    finally:
        settings.rate_limit_auth_per_minute = orig
        rate_limiter.reset()


def test_cross_tenant_isolation_for_sessions_charts_and_reports(client: TestClient):
    h1, _ = make_auth_headers(client, "owner@example.com")
    h2, _ = make_auth_headers(client, "attacker@example.com")

    ds = client.post(
        "/api/v1/datasets/upload",
        headers=h1,
        files={"file": ("data.csv", build_sales_csv_bytes(False), "text/csv")},
    ).json()
    sess = client.post(
        "/api/v1/analysis/sessions",
        headers=h1,
        json={"dataset_id": ds["id"], "title": "Private"},
    ).json()
    chart = client.post(
        "/api/v1/charts/pinned",
        headers=h1,
        json={
            "dataset_id": ds["id"],
            "title": "Private Chart",
            "chart_type": "bar",
            "plotly_spec": {"data": [], "layout": {}},
        },
    ).json()
    rep = client.post(
        "/api/v1/reports",
        headers=h1,
        json={"dataset_id": ds["id"], "title": "Private Report", "report_format": "pdf"},
    ).json()

    # Attacker cannot read/ask/delete owner's session, chart, or report
    assert client.get(f"/api/v1/analysis/sessions/{sess['id']}", headers=h2).status_code == 404
    assert (
        client.post(
            f"/api/v1/analysis/sessions/{sess['id']}/ask",
            headers=h2,
            json={"question": "Total revenue?"},
        ).status_code
        == 404
    )
    assert client.delete(f"/api/v1/charts/pinned/{chart['id']}", headers=h2).status_code == 404
    assert client.get(f"/api/v1/reports/{rep['id']}/download", headers=h2).status_code == 404
    assert client.delete(f"/api/v1/reports/{rep['id']}", headers=h2).status_code == 404


def test_agent_retry_recovers_from_bad_sql_attempt(tmp_path):
    pq = tmp_path / "retry.parquet"
    df = pd.DataFrame({"region": ["North", "South"], "revenue": [100.0, 250.0]})
    save_parquet(df, pq)
    schema = [
        {"name": "region", "inferred_type": "categorical", "dtype": "str"},
        {"name": "revenue", "inferred_type": "numeric", "dtype": "float64"},
    ]

    class FlakyProvider:
        name = "flaky-test"
        calls = 0

        def generate_with_tools(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    provider=self.name,
                    tool_calls=[
                        ToolCall(
                            name="run_sql",
                            arguments={"plan": "Attempt 1 bad column", "sql": "SELECT nonexistent_col FROM data"},
                        )
                    ],
                )
            assert "nonexistent_col" in (kwargs.get("feedback") or "")
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="run_sql",
                        arguments={"plan": "Attempt 2 fixed query", "sql": "SELECT SUM(revenue) AS total_rev FROM data"},
                    )
                ],
            )

        def explain_result(self, **kwargs):
            return f"Verified total is {kwargs['rows'][0]['total_rev']}"

    with patch("app.services.agent.get_llm_provider", return_value=FlakyProvider()):
        out = run_analyst_agent(question="Total revenue?", schema=schema, parquet_path=pq, history=[])

    assert out["status"] == "completed"
    assert out["execution_meta"]["attempts"] == 2
    assert out["result_table"]["rows"][0]["total_rev"] == 350.0


def test_async_report_job_queue_and_polling(client: TestClient):
    headers, _ = make_auth_headers(client, "jobs@example.com")
    ds = client.post(
        "/api/v1/datasets/upload",
        headers=headers,
        files={"file": ("sales.csv", build_sales_csv_bytes(False), "text/csv")},
    ).json()

    rep = client.post(
        "/api/v1/reports",
        headers=headers,
        json={"dataset_id": ds["id"], "title": "Async Excel", "report_format": "xlsx", "run_async": True},
    )
    assert rep.status_code == 201, rep.text
    job_id = rep.json()["job_id"]
    assert job_id is not None

    # Poll until completed (in-process thread pool completes in < 3s)
    status_val = "queued"
    for _ in range(40):
        poll = client.get(f"/api/v1/reports/jobs/{job_id}", headers=headers)
        assert poll.status_code == 200
        status_val = poll.json()["status"]
        if status_val in ("completed", "failed"):
            break
        time.sleep(0.15)
    assert status_val == "completed"

    dl = client.get(f"/api/v1/reports/{rep.json()['id']}/download", headers=headers)
    assert dl.status_code == 200
    assert dl.content[:2] == b"PK"  # Valid .xlsx zip header
