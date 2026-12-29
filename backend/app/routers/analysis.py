"""AI Data Analyst Agent chat sessions, plain-English questioning, clarification, and history."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.deps import get_client_ip, get_current_user
from app.models import AnalysisMessage, AnalysisSession, Dataset, DatasetVersion, User
from app.rate_limit import client_identifier, rate_limiter
from app.schemas import (
    AnalysisMessageResponse,
    AnalysisSessionDetailResponse,
    AnalysisSessionResponse,
    AskQuestionRequest,
    CreateSessionRequest,
)
from app.services.agent import run_analyst_agent
from app.services.audit import log_audit

router = APIRouter(prefix="/analysis", tags=["AI Analyst Agent"])


def _get_owned_session(db: Session, session_id: str, user: User) -> AnalysisSession:
    session = db.get(AnalysisSession, session_id)
    if session is None or session.owner_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Analysis session not found.")
    return session


@router.post("/sessions", response_model=AnalysisSessionResponse, status_code=status.HTTP_201_CREATED)
def create_session(
    payload: CreateSessionRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    dataset = db.get(Dataset, payload.dataset_id)
    if dataset is None or dataset.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found.")

    session = AnalysisSession(
        owner_id=current_user.id,
        dataset_id=dataset.id,
        title=payload.title.strip()[:200],
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return AnalysisSessionResponse.model_validate(session)


@router.get("/sessions", response_model=list[AnalysisSessionResponse])
def list_sessions(
    dataset_id: str | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(AnalysisSession).filter(AnalysisSession.owner_id == current_user.id)
    if dataset_id:
        q = q.filter(AnalysisSession.dataset_id == dataset_id)
    sessions = q.order_by(AnalysisSession.updated_at.desc()).all()
    return [AnalysisSessionResponse.model_validate(s) for s in sessions]


@router.get("/sessions/{session_id}", response_model=AnalysisSessionDetailResponse)
def get_session(
    session_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    session = _get_owned_session(db, session_id, current_user)
    return AnalysisSessionDetailResponse(
        id=session.id,
        dataset_id=session.dataset_id,
        title=session.title,
        created_at=session.created_at,
        updated_at=session.updated_at,
        messages=[AnalysisMessageResponse.model_validate(m) for m in session.messages],
    )


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_session(
    session_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    session = _get_owned_session(db, session_id, current_user)
    db.delete(session)
    db.commit()
    return None


@router.post("/sessions/{session_id}/ask", response_model=AnalysisMessageResponse)
def ask_question(
    session_id: str,
    payload: AskQuestionRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    rate_limiter.check(
        f"agent:{client_identifier(request, current_user.id)}",
        settings.rate_limit_agent_per_minute,
        60,
    )

    session = _get_owned_session(db, session_id, current_user)
    dataset = db.get(Dataset, session.dataset_id)
    if dataset is None or dataset.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found.")

    version = (
        db.query(DatasetVersion)
        .filter(
            DatasetVersion.dataset_id == dataset.id,
            DatasetVersion.version_number == dataset.active_version_number,
        )
        .first()
    )
    if version is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active dataset version missing.")

    # Persist user message
    user_text = (
        f"{payload.question.strip()} [{payload.clarification_choice}]"
        if payload.clarification_choice
        else payload.question.strip()
    )
    user_msg = AnalysisMessage(
        session_id=session.id,
        role="user",
        status="completed",
        content=user_text,
        dataset_version=version.version_number,
    )
    db.add(user_msg)
    if session.title == "New Analysis":
        session.title = payload.question.strip()[:80]
    session.updated_at = datetime.now(timezone.utc)
    db.commit()

    # Build recent conversation context
    prior = (
        db.query(AnalysisMessage)
        .filter(AnalysisMessage.session_id == session.id, AnalysisMessage.id != user_msg.id)
        .order_by(AnalysisMessage.created_at.asc())
        .all()
    )
    history = [{"role": m.role, "content": m.content} for m in prior[-8:]]

    outcome = run_analyst_agent(
        question=payload.question.strip(),
        schema=version.schema_json,
        parquet_path=version.parquet_storage_path,
        history=history,
        clarification_choice=payload.clarification_choice,
    )

    assistant_msg = AnalysisMessage(
        session_id=session.id,
        role="assistant",
        status=outcome["status"],
        content=outcome["content"],
        plan=outcome.get("plan"),
        code_language=outcome.get("code_language"),
        executed_code=outcome.get("executed_code"),
        result_table=outcome.get("result_table"),
        chart_spec=outcome.get("chart_spec"),
        execution_meta=outcome.get("execution_meta"),
        clarification_options=outcome.get("clarification_options"),
        provider_used=outcome.get("provider_used"),
        dataset_version=version.version_number,
    )
    db.add(assistant_msg)
    session.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(assistant_msg)

    log_audit(
        db,
        action="analysis.question_answered",
        resource_type="analysis_session",
        user_id=current_user.id,
        resource_id=session.id,
        ip_address=get_client_ip(request),
        details={
            "status": assistant_msg.status,
            "code_language": assistant_msg.code_language,
            "provider": assistant_msg.provider_used,
            "dataset_id": dataset.id,
        },
    )
    return AnalysisMessageResponse.model_validate(assistant_msg)
