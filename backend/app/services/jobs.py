"""Redis-backed background job queue with persistent DB tracking and in-process fallback."""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.models import (
    AnalysisMessage,
    AnalysisSession,
    BackgroundJob,
    Dataset,
    DatasetVersion,
    Report,
    User,
)
from app.services.ingestion import save_parquet
from app.services.insights import generate_insights
from app.services.profiler import profile_dataframe
from app.services.reports import generate_excel_report, generate_pdf_report
from app.services.storage import get_report_path

logger = logging.getLogger(__name__)
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="analyst-job")


def _get_redis_client():
    settings = get_settings()
    try:
        import redis

        client = redis.Redis.from_url(
            settings.redis_url,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
            decode_responses=True,
        )
        client.ping()
        return client
    except Exception:
        return None


def execute_report_job(report_id: str, job_id: str | None = None) -> dict[str, Any]:
    """Execute report generation task (callable from Redis worker or thread fallback)."""
    import pandas as pd

    db: Session = SessionLocal()
    try:
        report = db.get(Report, report_id)
        job = db.get(BackgroundJob, job_id) if job_id else None
        if report is None:
            raise ValueError(f"Report {report_id} not found")

        if job:
            job.status = "running"
            db.commit()

        dataset = db.get(Dataset, report.dataset_id)
        owner = db.get(User, report.owner_id)
        if dataset is None or owner is None:
            raise ValueError("Dataset or owner not found")

        version = (
            db.query(DatasetVersion)
            .filter(
                DatasetVersion.dataset_id == dataset.id,
                DatasetVersion.version_number == dataset.active_version_number,
            )
            .first()
        )
        if version is None:
            raise ValueError("Active dataset version missing")

        df = pd.read_parquet(version.parquet_storage_path)
        profile = profile_dataframe(df)
        insights = generate_insights(df)

        messages_payload: list[dict[str, Any]] = []
        if report.session_id:
            session = db.get(AnalysisSession, report.session_id)
            if session and session.owner_id == owner.id:
                msgs = (
                    db.query(AnalysisMessage)
                    .filter(AnalysisMessage.session_id == session.id)
                    .order_by(AnalysisMessage.created_at.asc())
                    .all()
                )
                messages_payload = [
                    {
                        "role": m.role,
                        "status": m.status,
                        "content": m.content,
                        "code_language": m.code_language,
                        "executed_code": m.executed_code,
                    }
                    for m in msgs
                ]

        out_path = get_report_path(owner.id, report.id, f".{report.report_format}")
        if report.report_format == "pdf":
            size = generate_pdf_report(
                out_path,
                title=report.title,
                dataset_name=dataset.name,
                dataset_version=version.version_number,
                owner_email=owner.email,
                profile=profile,
                insights=insights,
                messages=messages_payload,
            )
        else:
            size = generate_excel_report(
                out_path,
                title=report.title,
                dataset_name=dataset.name,
                dataset_version=version.version_number,
                owner_email=owner.email,
                df=df,
                profile=profile,
                insights=insights,
                messages=messages_payload,
            )

        report.storage_path = str(out_path)
        report.file_size_bytes = size
        report.status = "ready"
        report.error_message = None

        result_payload = {"report_id": report.id, "file_size_bytes": size, "status": "ready"}
        if job:
            job.status = "completed"
            job.result = result_payload
        db.commit()
        return result_payload
    except Exception as exc:
        logger.exception("Report generation job failed for report_id=%s", report_id)
        db.rollback()
        report = db.get(Report, report_id)
        if report:
            report.status = "failed"
            report.error_message = str(exc)[:500]
        if job_id:
            job = db.get(BackgroundJob, job_id)
            if job:
                job.status = "failed"
                job.error_message = str(exc)[:500]
        db.commit()
        raise
    finally:
        db.close()


def enqueue_report_job(db: Session, owner_id: str, report_id: str) -> BackgroundJob:
    """Enqueue a report generation job on Redis, or run via thread pool if Redis is unavailable."""
    settings = get_settings()
    job = BackgroundJob(
        owner_id=owner_id,
        job_type="generate_report",
        status="queued",
        payload={"report_id": report_id},
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    redis_client = _get_redis_client() if settings.use_redis_job_queue else None
    if redis_client is not None:
        redis_client.rpush(
            settings.job_queue_name,
            json.dumps({"job_id": job.id, "job_type": "generate_report", "report_id": report_id}),
        )
        logger.info("Enqueued job %s to Redis queue '%s'", job.id, settings.job_queue_name)
    elif not settings.use_redis_job_queue or settings.job_fallback_inprocess:
        mode = "USE_REDIS_JOB_QUEUE=false" if not settings.use_redis_job_queue else "Redis unavailable"
        logger.info("%s; executing job %s in background thread pool", mode, job.id)
        _executor.submit(execute_report_job, report_id, job.id)
    else:
        raise RuntimeError("Redis queue is unavailable and in-process fallback is disabled.")
    return job


# Re-export save_parquet unused import check guard
_ = save_parquet
