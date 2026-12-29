"""System health, readiness, and non-secret runtime status endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import __version__
from app.config import get_settings
from app.database import get_db
from app.services.jobs import _get_redis_client
from app.services.sandbox import resolve_sandbox_backend

router = APIRouter(prefix="/system", tags=["System"])


@router.get("/health")
def health():
    return {"status": "ok", "version": __version__}


@router.get("/ready")
def readiness(db: Session = Depends(get_db)):
    settings = get_settings()
    db_ok = False
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False

    redis_ok = _get_redis_client() is not None
    return {
        "status": "ready" if db_ok else "degraded",
        "database": "ok" if db_ok else "error",
        "redis": "ok" if redis_ok else "fallback_inprocess",
        "llm_provider_configured": settings.llm_provider,
        "llm_provider_effective": settings.effective_llm_provider,
        "sandbox_mode": f"isolated_{resolve_sandbox_backend()}_no_network",
        "version": __version__,
    }
