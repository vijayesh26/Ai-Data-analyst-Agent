"""Phase 1 tests: authentication, password hashing, JWT refresh/logout, RBAC, and audit logs."""

from __future__ import annotations

import os

from fastapi.testclient import TestClient

from app.config import get_settings
from tests.conftest import make_auth_headers


def test_register_login_refresh_logout_flow(client: TestClient, monkeypatch):
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", "admin@example.com")
    get_settings.cache_clear()

    headers, reg = make_auth_headers(client, "admin@example.com", "Admin User")
    assert reg["user"]["role"] == "admin"

    # Subsequent user defaults to analyst
    _, reg2 = make_auth_headers(client, "analyst@example.com", "Analyst User")
    assert reg2["user"]["role"] == "analyst"

    # Duplicate email rejected
    dup = client.post(
        "/api/v1/auth/register",
        json={"email": "admin@example.com", "full_name": "Dup", "password": "Password123!"},
    )
    assert dup.status_code == 409

    # /me returns authenticated profile
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "admin@example.com"

    # Wrong password rejected
    bad_login = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": "WrongPassword!"},
    )
    assert bad_login.status_code == 401

    # Valid login + refresh rotation
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": "StrongPass123!"},
    )
    assert login.status_code == 200
    rt1 = login.json()["refresh_token"]

    refreshed = client.post("/api/v1/auth/refresh", json={"refresh_token": rt1})
    assert refreshed.status_code == 200
    rt2 = refreshed.json()["refresh_token"]
    assert rt2 != rt1

    # Old rotated token must be rejected
    reused = client.post("/api/v1/auth/refresh", json={"refresh_token": rt1})
    assert reused.status_code == 401

    # Logout revokes refresh token
    logout = client.post("/api/v1/auth/logout", json={"refresh_token": rt2})
    assert logout.status_code == 204
    after_logout = client.post("/api/v1/auth/refresh", json={"refresh_token": rt2})
    assert after_logout.status_code == 401


def test_rbac_admin_only_endpoints(client: TestClient, monkeypatch):
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", "boss@example.com")
    get_settings.cache_clear()

    admin_headers, _ = make_auth_headers(client, "boss@example.com", "Boss")
    analyst_headers, analyst = make_auth_headers(client, "user@example.com", "Analyst")

    # Analyst cannot list users or audit logs
    assert client.get("/api/v1/auth/users", headers=analyst_headers).status_code == 403
    assert client.get("/api/v1/auth/audit-logs", headers=analyst_headers).status_code == 403

    # Admin can list users and update role
    users = client.get("/api/v1/auth/users", headers=admin_headers)
    assert users.status_code == 200
    assert len(users.json()) == 2

    upd = client.patch(
        f"/api/v1/auth/users/{analyst['user']['id']}/role",
        headers=admin_headers,
        json={"role": "viewer"},
    )
    assert upd.status_code == 200
    assert upd.json()["role"] == "viewer"

    # Viewer cannot upload datasets
    token = client.post(
        "/api/v1/auth/login",
        json={"email": "user@example.com", "password": "StrongPass123!"},
    ).json()["access_token"]
    viewer_headers = {"Authorization": f"Bearer {token}"}
    upload = client.post(
        "/api/v1/datasets/upload",
        headers=viewer_headers,
        files={"file": ("x.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert upload.status_code == 403

    logs = client.get("/api/v1/auth/audit-logs", headers=admin_headers)
    assert logs.status_code == 200
    assert any(entry["action"] == "admin.role_updated" for entry in logs.json())
    os.environ["INITIAL_ADMIN_EMAIL"] = ""
