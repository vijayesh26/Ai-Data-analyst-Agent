"""Pytest fixtures providing isolated database, storage, and FastAPI test client."""

from __future__ import annotations

import io
import os
import tempfile
from collections.abc import Generator
from pathlib import Path

import pandas as pd
import pytest

# Configure isolated test environment BEFORE importing app modules
_TEST_TMP = Path(tempfile.mkdtemp(prefix="analyst_pytest_"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TEST_TMP / 'test.db').as_posix()}"
os.environ["STORAGE_DIR"] = str(_TEST_TMP / "storage")
os.environ["JWT_SECRET_KEY"] = "test-secret-key-which-is-at-least-32-characters-long"
os.environ["INITIAL_ADMIN_EMAIL"] = ""
os.environ["INITIAL_ADMIN_PASSWORD"] = ""
os.environ["TRUSTED_PROXY_IPS"] = ""
os.environ["SANDBOX_MODE"] = "subprocess"
os.environ["LLM_PROVIDER"] = "local"
os.environ["RATE_LIMIT_ENABLED"] = "true"
os.environ["RATE_LIMIT_REQUESTS_PER_MINUTE"] = "500"
os.environ["RATE_LIMIT_AUTH_PER_MINUTE"] = "500"
os.environ["RATE_LIMIT_AGENT_PER_MINUTE"] = "500"
os.environ["SANDBOX_TIMEOUT_SECONDS"] = "10"

from fastapi.testclient import TestClient  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.rate_limit import rate_limiter  # noqa: E402


@pytest.fixture(autouse=True)
def reset_db_and_limits() -> Generator[None, None, None]:
    get_settings.cache_clear()
    rate_limiter.reset()
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    db = SessionLocal()
    db.close()


@pytest.fixture
def client() -> Generator[TestClient, None, None]:
    with TestClient(app) as tc:
        yield tc


def make_auth_headers(client: TestClient, email: str, full_name: str = "Test User", password: str = "StrongPass123!") -> tuple[dict[str, str], dict]:
    resp = client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": full_name, "password": password},
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return {"Authorization": f"Bearer {data['access_token']}"}, data


def build_sales_csv_bytes(include_dirty: bool = True) -> bytes:
    rows = [
        {"order_date": "2025-01-15", "region": "North", "category": "Software", "revenue": 1200.0, "cost": 400.0, "units": 10},
        {"order_date": "2025-02-10", "region": "South", "category": "Hardware", "revenue": 2400.0, "cost": 1500.0, "units": 20},
        {"order_date": "2025-03-05", "region": "East", "category": "Software", "revenue": 1800.0, "cost": 500.0, "units": 15},
        {"order_date": "2025-04-20", "region": "North", "category": "Services", "revenue": 3000.0, "cost": 1000.0, "units": 25},
        {"order_date": "2025-05-12", "region": "West", "category": "Hardware", "revenue": 3600.0, "cost": 2000.0, "units": 30},
        {"order_date": "2025-06-18", "region": "North", "category": "Software", "revenue": 4200.0, "cost": 1200.0, "units": 35},
        {"order_date": "2025-07-22", "region": "South", "category": "Services", "revenue": 4500.0, "cost": 1400.0, "units": 38},
        {"order_date": "2025-08-09", "region": "East", "category": "Hardware", "revenue": 5000.0, "cost": 2600.0, "units": 42},
        {"order_date": "2025-09-14", "region": "West", "category": "Software", "revenue": 5400.0, "cost": 1500.0, "units": 45},
        {"order_date": "2025-10-03", "region": "North", "category": "Software", "revenue": 6000.0, "cost": 1700.0, "units": 50},
    ]
    if include_dirty:
        # Add exact duplicate, missing numeric & categorical values, whitespace, and an extreme outlier
        rows.append(dict(rows[0]))
        rows.append({"order_date": "2025-11-01", "region": "  North ", "category": None, "revenue": None, "cost": 900.0, "units": 12})
        rows.append({"order_date": "2025-11-15", "region": "East", "category": "Software", "revenue": 95000.0, "cost": 1100.0, "units": 9})
    df = pd.DataFrame(rows)
    return df.to_csv(index=False).encode("utf-8")


def build_sales_xlsx_bytes() -> bytes:
    df = pd.DataFrame(
        [
            {"date": "2025-01-01", "product": "Alpha", "sales": 500, "profit": 150},
            {"date": "2025-02-01", "product": "Beta", "sales": 700, "profit": 210},
            {"date": "2025-03-01", "product": "Alpha", "sales": 900, "profit": 280},
        ]
    )
    buf = io.BytesIO()
    df.to_excel(buf, index=False, engine="openpyxl")
    return buf.getvalue()
