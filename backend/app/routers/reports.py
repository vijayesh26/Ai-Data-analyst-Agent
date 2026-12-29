"""Report generation (PDF & Excel), background job polling, download, and cleanup."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.deps import get_client_ip, get_current_user
from app.models import AnalysisSession, BackgroundJob, Dataset, Report, User
from app.schemas import CreateReportRequest, JobStatusResponse, ReportResponse
from app.services.audit import log_audit
from app.services.jobs import enqueue_report_job, execute_report_job
from app.services.storage import delete_file_if_exists

router = APIRouter(prefix="/reports", tags=["Reports & Jobs"])


@router.post("", response_model=ReportResponse, status_code=status.HTTP_201_CREATED)
def create_report(
    payload: CreateReportRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    dataset = db.get(Dataset, payload.dataset_id)
    if dataset is None or dataset.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found.")

    if payload.session_id:
        session = db.get(AnalysisSession, payload.session_id)
        if session is None or session.owner_id != current_user.id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Analysis session not found.")

    report = Report(
        owner_id=current_user.id,
        dataset_id=dataset.id,
        session_id=payload.session_id,
        title=payload.title.strip(),
        report_format=payload.report_format,
        status="pending",
    )
    db.add(report)
    db.commit()
    db.refresh(report)

    settings = get_settings()
    if payload.run_async and not settings.sync_reports_only:
        job = enqueue_report_job(db, current_user.id, report.id)
        report.job_id = job.id
        db.commit()
        db.refresh(report)
    else:
        execute_report_job(report.id)
        db.refresh(report)

    log_audit(
        db,
        action="report.created",
        resource_type="report",
        user_id=current_user.id,
        resource_id=report.id,
        ip_address=get_client_ip(request),
        details={"format": report.report_format, "async": payload.run_async},
    )
    return ReportResponse.model_validate(report)


@router.get("", response_model=list[ReportResponse])
def list_reports(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(Report)
        .filter(Report.owner_id == current_user.id)
        .order_by(Report.created_at.desc())
        .all()
    )
    return [ReportResponse.model_validate(r) for r in rows]


@router.get("/jobs/{job_id}", response_model=JobStatusResponse)
def get_job_status(
    job_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    job = db.get(BackgroundJob, job_id)
    if job is None or job.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
    return JobStatusResponse.model_validate(job)


@router.get("/{report_id}/download")
def download_report(
    report_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    report = db.get(Report, report_id)
    if report is None or report.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Report not found.")
    if report.status != "ready" or not report.storage_path:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Report is not ready yet (status: {report.status}).",
        )
    path = Path(report.storage_path)
    if not path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Report file missing.")

    media_type = (
        "application/pdf"
        if report.report_format == "pdf"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in report.title)[:60] or "report"
    return FileResponse(
        path=str(path),
        media_type=media_type,
        filename=f"{safe_name}.{report.report_format}",
    )


@router.delete("/{report_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_report(
    report_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    report = db.get(Report, report_id)
    if report is None or report.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Report not found.")
    path = report.storage_path
    db.delete(report)
    db.commit()
    delete_file_if_exists(path)
    return None
