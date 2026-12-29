"""Phase 3 tests: profiling, cleaning plan proposal, user approval, original preservation, and revert."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import build_sales_csv_bytes, make_auth_headers


def test_profile_propose_approve_and_preserve_original(client: TestClient):
    headers, _ = make_auth_headers(client, "clean@example.com")
    raw_bytes = build_sales_csv_bytes(include_dirty=True)
    ds = client.post(
        "/api/v1/datasets/upload",
        headers=headers,
        files={"file": ("dirty_sales.csv", raw_bytes, "text/csv")},
    ).json()
    ds_id = ds["id"]
    assert ds["row_count"] == 13

    # Profile detects missing values, duplicates, whitespace, and outliers
    prof = client.get(f"/api/v1/datasets/{ds_id}/cleaning/profile", headers=headers)
    assert prof.status_code == 200
    p = prof.json()
    assert p["duplicate_rows"] == 1
    assert p["total_missing_cells"] >= 2
    assert len(p["outlier_summary"]) >= 1

    # Propose plan (does NOT mutate data until user approves)
    plan_resp = client.post(f"/api/v1/datasets/{ds_id}/cleaning/plans", headers=headers)
    assert plan_resp.status_code == 201
    plan = plan_resp.json()
    assert plan["status"] == "proposed"
    assert len(plan["operations"]) >= 3

    # Verify dataset still untouched before approval
    assert client.get(f"/api/v1/datasets/{ds_id}", headers=headers).json()["row_count"] == 13

    # Approve selected operations
    approved_ids = [op["id"] for op in plan["operations"] if op["selected"]]
    app_resp = client.post(
        f"/api/v1/datasets/{ds_id}/cleaning/plans/{plan['id']}/approve",
        headers=headers,
        json={"approved_operation_ids": approved_ids},
    )
    assert app_resp.status_code == 200, app_resp.text
    applied = app_resp.json()
    assert applied["status"] == "applied"
    assert applied["result_version"] == 2
    assert applied["applied_summary"]["rows_removed"] == 1

    # Original file bytes remain 100% preserved & downloadable
    orig_dl = client.get(f"/api/v1/datasets/{ds_id}/download-original", headers=headers)
    assert orig_dl.status_code == 200
    assert orig_dl.content == raw_bytes

    # Active dataset now points to cleaned v2 (12 rows)
    after = client.get(f"/api/v1/datasets/{ds_id}", headers=headers).json()
    assert after["active_version_number"] == 2
    assert after["row_count"] == 12

    # Revert back to v1 works cleanly
    rev = client.post(
        f"/api/v1/datasets/{ds_id}/cleaning/revert",
        headers=headers,
        json={"version_number": 1},
    )
    assert rev.status_code == 200
    assert rev.json()["active_version_number"] == 1
    assert rev.json()["row_count"] == 13
