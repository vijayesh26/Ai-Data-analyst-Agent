"""Phase 2 tests: CSV/Excel upload, validation, schema detection, preview, and tenant isolation."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import build_sales_csv_bytes, build_sales_xlsx_bytes, make_auth_headers


def test_csv_and_excel_upload_preview_and_versions(client: TestClient):
    headers, _ = make_auth_headers(client, "ing@example.com")

    # CSV upload
    csv_resp = client.post(
        "/api/v1/datasets/upload",
        headers=headers,
        files={"file": ("sales_2025.csv", build_sales_csv_bytes(include_dirty=False), "text/csv")},
        data={"name": "Sales 2025", "description": "Monthly sales data"},
    )
    assert csv_resp.status_code == 201, csv_resp.text
    ds = csv_resp.json()
    assert ds["row_count"] == 10
    assert ds["column_count"] == 6
    assert ds["active_version_number"] == 1
    assert len(ds["checksum_sha256"]) == 64

    schema_map = {c["name"]: c["inferred_type"] for c in ds["schema_json"]}
    assert schema_map["order_date"] == "datetime"
    assert schema_map["revenue"] == "numeric"
    assert schema_map["region"] == "categorical"

    # Preview pagination
    prev = client.get(f"/api/v1/datasets/{ds['id']}/preview?offset=2&limit=3", headers=headers)
    assert prev.status_code == 200
    assert len(prev.json()["rows"]) == 3
    assert prev.json()["total_rows"] == 10

    # Excel upload
    xlsx_resp = client.post(
        "/api/v1/datasets/upload",
        headers=headers,
        files={
            "file": (
                "products.xlsx",
                build_sales_xlsx_bytes(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert xlsx_resp.status_code == 201, xlsx_resp.text
    assert xlsx_resp.json()["file_format"] == "xlsx"
    assert xlsx_resp.json()["row_count"] == 3


def test_upload_validation_rejects_bad_files(client: TestClient):
    headers, _ = make_auth_headers(client, "val@example.com")

    # Disallowed extension
    bad_ext = client.post(
        "/api/v1/datasets/upload",
        headers=headers,
        files={"file": ("malware.exe", b"MZ1234", "application/octet-stream")},
    )
    assert bad_ext.status_code == 400

    # Empty file
    empty = client.post(
        "/api/v1/datasets/upload",
        headers=headers,
        files={"file": ("empty.csv", b"", "text/csv")},
    )
    assert empty.status_code == 400


def test_strict_dataset_tenant_isolation(client: TestClient):
    h1, _ = make_auth_headers(client, "alice@example.com")
    h2, _ = make_auth_headers(client, "bob@example.com")

    ds = client.post(
        "/api/v1/datasets/upload",
        headers=h1,
        files={"file": ("secret.csv", build_sales_csv_bytes(False), "text/csv")},
    ).json()

    # Bob cannot see, preview, download, or delete Alice's dataset
    assert client.get("/api/v1/datasets", headers=h2).json() == []
    assert client.get(f"/api/v1/datasets/{ds['id']}", headers=h2).status_code == 404
    assert client.get(f"/api/v1/datasets/{ds['id']}/preview", headers=h2).status_code == 404
    assert client.get(f"/api/v1/datasets/{ds['id']}/download-original", headers=h2).status_code == 404
    assert client.delete(f"/api/v1/datasets/{ds['id']}", headers=h2).status_code == 404
