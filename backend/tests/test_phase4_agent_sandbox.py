"""Phase 4 tests: agent loop, ambiguity clarification, grounded numbers, and sandbox isolation."""

from __future__ import annotations

import pandas as pd
from fastapi.testclient import TestClient

from app.services.ingestion import save_parquet
from app.services.sandbox import execute_in_sandbox
from tests.conftest import build_sales_csv_bytes, make_auth_headers


def test_agent_executes_real_sql_python_and_clarifies_ambiguous(client: TestClient):
    headers, _ = make_auth_headers(client, "agent@example.com")
    ds = client.post(
        "/api/v1/datasets/upload",
        headers=headers,
        files={"file": ("sales.csv", build_sales_csv_bytes(False), "text/csv")},
    ).json()

    sess = client.post(
        "/api/v1/analysis/sessions",
        headers=headers,
        json={"dataset_id": ds["id"], "title": "Revenue Review"},
    ).json()

    # 1. Ambiguous question triggers clarification
    amb = client.post(
        f"/api/v1/analysis/sessions/{sess['id']}/ask",
        headers=headers,
        json={"question": "show me the top ones"},
    )
    assert amb.status_code == 200
    amb_data = amb.json()
    assert amb_data["status"] == "needs_clarification"
    assert len(amb_data["clarification_options"]) >= 2

    # 2. Exact SQL aggregation matches manual sum (37,100)
    q1 = client.post(
        f"/api/v1/analysis/sessions/{sess['id']}/ask",
        headers=headers,
        json={"question": "What is total revenue?"},
    )
    assert q1.status_code == 200
    a1 = q1.json()
    assert a1["status"] == "completed"
    assert a1["code_language"] == "sql"
    assert "SELECT" in a1["executed_code"].upper()
    assert a1["result_table"]["rows"][0]["total_revenue"] == 37100.0
    assert a1["execution_meta"]["sandbox"] == "isolated_subprocess_no_network"

    # 3. Grouped question auto-generates Plotly chart spec
    q2 = client.post(
        f"/api/v1/analysis/sessions/{sess['id']}/ask",
        headers=headers,
        json={"question": "Show total revenue by region"},
    )
    assert q2.status_code == 200
    a2 = q2.json()
    assert a2["status"] == "completed"
    assert a2["chart_spec"] is not None
    assert a2["chart_spec"]["chart_type"] == "bar"

    # 4. Correlation question runs Python in sandbox
    q3 = client.post(
        f"/api/v1/analysis/sessions/{sess['id']}/ask",
        headers=headers,
        json={"question": "What is the correlation between revenue and cost?"},
    )
    assert q3.status_code == 200
    a3 = q3.json()
    assert a3["status"] == "completed"
    assert a3["code_language"] == "python"
    assert len(a3["result_table"]["rows"]) >= 1

    # 5. Trend question produces line chart
    q4 = client.post(
        f"/api/v1/analysis/sessions/{sess['id']}/ask",
        headers=headers,
        json={"question": "Show monthly trend of revenue"},
    )
    assert q4.status_code == 200
    assert q4.json()["chart_spec"]["chart_type"] == "line"


def test_sandbox_blocks_dangerous_code_network_and_timeouts(tmp_path):
    pq = tmp_path / "sample.parquet"
    save_parquet(pd.DataFrame({"x": [1, 2, 3, 4], "y": [10, 20, 30, 40]}), pq)

    # Blocks destructive / exfiltrating SQL
    for bad_sql in [
        "DROP TABLE data",
        "COPY data TO 'evil.csv'",
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT 1; SELECT 2",
        "INSTALL httpfs",
    ]:
        res = execute_in_sandbox(pq, bad_sql, language="sql")
        assert not res.success, f"SQL should have been blocked: {bad_sql}"

    # Blocks dangerous Python imports, builtins, and dunder escapes
    for bad_py in [
        "import os\nresult = os.listdir('.')",
        "import socket\nresult = socket.gethostname()",
        "import subprocess\nresult = subprocess.check_output(['whoami'])",
        "result = open('secret.txt').read()",
        "result = eval('1+1')",
        "result = ().__class__.__bases__[0].__subclasses__()",
    ]:
        res = execute_in_sandbox(pq, bad_py, language="python")
        assert not res.success, f"Python should have been blocked: {bad_py}"

    # Enforces wall-clock timeout
    timeout_res = execute_in_sandbox(pq, "while True:\n    pass\n", language="python", timeout_seconds=2)
    assert not timeout_res.success
    assert "timed out" in (timeout_res.error or "").lower()

    # Valid Python returns exact computed answer
    ok_res = execute_in_sandbox(pq, "result = {'sum_x': int(df['x'].sum()), 'mean_y': float(df['y'].mean())}", language="python")
    assert ok_res.success
    assert ok_res.rows == [{"metric": "sum_x", "value": 10}, {"metric": "mean_y", "value": 25.0}]
