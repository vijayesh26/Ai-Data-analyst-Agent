"""FastAPI application factory with middleware, security headers, rate limiting, and error handling."""

from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import __version__
from app.config import get_settings
from app.database import SessionLocal, init_db
from app.logging_config import configure_logging, request_id_ctx, user_id_ctx
from app.models import User
from app.rate_limit import client_identifier, rate_limiter
from app.routers import analysis, auth, charts, cleaning, datasets, insights, reports, system
from app.security import hash_password

logger = logging.getLogger("analyst.api")


def bootstrap_initial_admin() -> None:
    """Create the initial admin account from env vars if configured and absent."""
    settings = get_settings()
    if not settings.initial_admin_email or not settings.initial_admin_password:
        return
    db = SessionLocal()
    try:
        existing = db.query(User).filter(User.email == settings.initial_admin_email).first()
        if existing is None:
            db.add(
                User(
                    email=settings.initial_admin_email,
                    full_name=settings.initial_admin_name.strip() or "Administrator",
                    password_hash=hash_password(settings.initial_admin_password),
                    role="admin",
                    is_active=True,
                )
            )
            db.commit()
            logger.info("Bootstrapped initial admin user: %s", settings.initial_admin_email)
    finally:
        db.close()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level)
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    init_db()
    bootstrap_initial_admin()
    logger.info(
        "Started %s v%s (env=%s, llm=%s)",
        settings.app_name,
        __version__,
        settings.app_env,
        settings.effective_llm_provider,
    )
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        description=(
            "Production-grade AI Data Analyst Agent: upload CSV/Excel data, profile & clean "
            "with human approval, ask plain-English questions executed in an isolated sandbox, "
            "visualize interactively, discover statistical insights, and export PDF/Excel reports."
        ),
        openapi_url=f"{settings.api_v1_prefix}/openapi.json",
        docs_url=f"{settings.api_v1_prefix}/docs",
        redoc_url=f"{settings.api_v1_prefix}/redoc",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    )

    @app.middleware("http")
    async def request_context_and_security_headers(request: Request, call_next):
        req_id = request.headers.get("x-request-id") or str(uuid.uuid4())
        request_id_ctx.set(req_id)
        user_id_ctx.set("-")
        start = time.perf_counter()

        # Global API rate limit (excluding health probes)
        if not request.url.path.endswith("/system/health"):
            try:
                rate_limiter.check(
                    f"global:{client_identifier(request)}",
                    settings.rate_limit_requests_per_minute,
                    60,
                )
            except HTTPException as exc:
                return JSONResponse(
                    status_code=exc.status_code,
                    content={"detail": exc.detail, "request_id": req_id},
                    headers=exc.headers or {},
                )

        response = await call_next(request)
        duration_ms = round((time.perf_counter() - start) * 1000, 2)

        # Security headers
        response.headers["X-Request-ID"] = req_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"

        logger.info(
            "%s %s -> %d (%.2fms)",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
            extra={
                "event": "http_request",
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "detail": "Request validation failed",
                "errors": exc.errors(),
                "request_id": request_id_ctx.get(),
            },
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception):
        logger.exception("Unhandled server exception: %s", exc)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "detail": "An unexpected internal error occurred.",
                "request_id": request_id_ctx.get(),
            },
        )

    prefix = settings.api_v1_prefix
    app.include_router(system.router, prefix=prefix)
    app.include_router(auth.router, prefix=prefix)
    app.include_router(datasets.router, prefix=prefix)
    app.include_router(cleaning.router, prefix=prefix)
    app.include_router(analysis.router, prefix=prefix)
    app.include_router(charts.router, prefix=prefix)
    app.include_router(insights.router, prefix=prefix)
    app.include_router(reports.router, prefix=prefix)

    @app.get("/", include_in_schema=False)
    def root():
        return {
            "service": settings.app_name,
            "version": __version__,
            "docs": f"{prefix}/docs",
            "health": f"{prefix}/system/health",
        }

    return app


app = create_app()
