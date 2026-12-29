"""Dataset profiling, cleaning plan proposal, user-approved execution, and version revert."""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_client_ip, get_owned_dataset, require_role
from app.models import CleaningPlan, Dataset, DatasetVersion, User
from app.schemas import (
    ApproveCleaningRequest,
    CleaningPlanResponse,
    DatasetResponse,
    RevertVersionRequest,
)
from app.services.audit import log_audit
from app.services.cleaner import apply_cleaning_operations, propose_cleaning_operations
from app.services.ingestion import extract_schema, save_parquet
from app.services.profiler import profile_dataframe
from app.services.storage import get_version_parquet_path

router = APIRouter(prefix="/datasets/{dataset_id}/cleaning", tags=["Profiling & Cleaning"])


def _get_active_version(db: Session, dataset: Dataset) -> DatasetVersion:
    version = (
        db.query(DatasetVersion)
        .filter(
            DatasetVersion.dataset_id == dataset.id,
            DatasetVersion.version_number == dataset.active_version_number,
        )
        .first()
    )
    if version is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active dataset version not found.")
    return version


@router.get("/profile")
def get_profile(dataset: Dataset = Depends(get_owned_dataset), db: Session = Depends(get_db)):
    version = _get_active_version(db, dataset)
    df = pd.read_parquet(version.parquet_storage_path)
    profile = profile_dataframe(df)
    profile["dataset_id"] = dataset.id
    profile["version_number"] = version.version_number
    return profile


@router.post("/plans", response_model=CleaningPlanResponse, status_code=status.HTTP_201_CREATED)
def create_cleaning_plan(
    dataset: Dataset = Depends(get_owned_dataset),
    current_user: User = Depends(require_role("analyst")),
    db: Session = Depends(get_db),
):
    version = _get_active_version(db, dataset)
    df = pd.read_parquet(version.parquet_storage_path)
    profile = profile_dataframe(df)
    ops = propose_cleaning_operations(profile)

    plan = CleaningPlan(
        dataset_id=dataset.id,
        owner_id=current_user.id,
        source_version=version.version_number,
        status="proposed",
        profile_snapshot=profile,
        operations=ops,
    )
    db.add(plan)
    db.commit()
    db.refresh(plan)
    return CleaningPlanResponse.model_validate(plan)


@router.get("/plans", response_model=list[CleaningPlanResponse])
def list_cleaning_plans(dataset: Dataset = Depends(get_owned_dataset), db: Session = Depends(get_db)):
    plans = (
        db.query(CleaningPlan)
        .filter(CleaningPlan.dataset_id == dataset.id)
        .order_by(CleaningPlan.created_at.desc())
        .all()
    )
    return [CleaningPlanResponse.model_validate(p) for p in plans]


@router.post("/plans/{plan_id}/approve", response_model=CleaningPlanResponse)
def approve_cleaning_plan(
    plan_id: str,
    payload: ApproveCleaningRequest,
    request: Request,
    dataset: Dataset = Depends(get_owned_dataset),
    current_user: User = Depends(require_role("analyst")),
    db: Session = Depends(get_db),
):
    plan = db.get(CleaningPlan, plan_id)
    if plan is None or plan.dataset_id != dataset.id or plan.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cleaning plan not found.")
    if plan.status != "proposed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cleaning plan is already '{plan.status}'.",
        )

    approved_ids = set(payload.approved_operation_ids)
    selected_ops = [op for op in plan.operations if op.get("id") in approved_ids]
    selected_ops.extend(op.model_dump() for op in payload.custom_operations)

    if not selected_ops:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Select at least one cleaning operation to approve.",
        )

    source_version = (
        db.query(DatasetVersion)
        .filter(
            DatasetVersion.dataset_id == dataset.id,
            DatasetVersion.version_number == plan.source_version,
        )
        .first()
    )
    if source_version is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source version not found.")

    df = pd.read_parquet(source_version.parquet_storage_path)
    cleaned_df, summary = apply_cleaning_operations(df, selected_ops)

    # Create a NEW immutable version — original file and v1 parquet remain untouched!
    max_v = (
        db.query(DatasetVersion.version_number)
        .filter(DatasetVersion.dataset_id == dataset.id)
        .order_by(DatasetVersion.version_number.desc())
        .first()
    )
    new_v_num = int(max_v[0]) + 1 if max_v else 2
    new_path = get_version_parquet_path(current_user.id, dataset.id, new_v_num)
    save_parquet(cleaned_df, new_path)
    new_schema = extract_schema(cleaned_df)

    new_version = DatasetVersion(
        dataset_id=dataset.id,
        version_number=new_v_num,
        parquet_storage_path=str(new_path),
        row_count=int(len(cleaned_df)),
        column_count=int(len(cleaned_df.columns)),
        schema_json=new_schema,
        summary=(
            f"Cleaned from v{source_version.version_number}: "
            f"{summary['operations_applied']} operation(s), "
            f"{summary['rows_removed']} row(s) removed, "
            f"missing {summary['missing_before']} → {summary['missing_after']}"
        ),
        applied_operations=summary["details"],
        created_by=current_user.id,
    )
    db.add(new_version)

    dataset.active_version_number = new_v_num
    dataset.row_count = int(len(cleaned_df))
    dataset.column_count = int(len(cleaned_df.columns))
    dataset.schema_json = new_schema

    plan.status = "applied"
    plan.result_version = new_v_num
    plan.applied_summary = summary
    plan.applied_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(plan)

    log_audit(
        db,
        action="dataset.cleaned",
        resource_type="dataset",
        user_id=current_user.id,
        resource_id=dataset.id,
        ip_address=get_client_ip(request),
        details={"plan_id": plan.id, "new_version": new_v_num, "summary": summary},
    )
    return CleaningPlanResponse.model_validate(plan)


@router.post("/plans/{plan_id}/reject", response_model=CleaningPlanResponse)
def reject_cleaning_plan(
    plan_id: str,
    dataset: Dataset = Depends(get_owned_dataset),
    current_user: User = Depends(require_role("analyst")),
    db: Session = Depends(get_db),
):
    plan = db.get(CleaningPlan, plan_id)
    if plan is None or plan.dataset_id != dataset.id or plan.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cleaning plan not found.")
    plan.status = "rejected"
    db.commit()
    db.refresh(plan)
    return CleaningPlanResponse.model_validate(plan)


@router.post("/revert", response_model=DatasetResponse)
def revert_version(
    payload: RevertVersionRequest,
    request: Request,
    dataset: Dataset = Depends(get_owned_dataset),
    current_user: User = Depends(require_role("analyst")),
    db: Session = Depends(get_db),
):
    target = (
        db.query(DatasetVersion)
        .filter(
            DatasetVersion.dataset_id == dataset.id,
            DatasetVersion.version_number == payload.version_number,
        )
        .first()
    )
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Version not found.")

    dataset.active_version_number = target.version_number
    dataset.row_count = target.row_count
    dataset.column_count = target.column_count
    dataset.schema_json = target.schema_json
    db.commit()
    db.refresh(dataset)

    log_audit(
        db,
        action="dataset.reverted",
        resource_type="dataset",
        user_id=current_user.id,
        resource_id=dataset.id,
        ip_address=get_client_ip(request),
        details={"reverted_to_version": target.version_number},
    )
    return DatasetResponse.model_validate(dataset)
