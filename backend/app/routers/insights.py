"""Automated statistical insights endpoint."""

from __future__ import annotations

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_owned_dataset
from app.models import Dataset, DatasetVersion
from app.services.insights import generate_insights

router = APIRouter(prefix="/datasets/{dataset_id}/insights", tags=["Insights"])


@router.get("")
def get_dataset_insights(
    forecast_periods: int = Query(default=3, ge=1, le=12),
    dataset: Dataset = Depends(get_owned_dataset),
    db: Session = Depends(get_db),
):
    version = (
        db.query(DatasetVersion)
        .filter(
            DatasetVersion.dataset_id == dataset.id,
            DatasetVersion.version_number == dataset.active_version_number,
        )
        .first()
    )
    if version is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset version not found.")

    df = pd.read_parquet(version.parquet_storage_path)
    result = generate_insights(df, forecast_periods=forecast_periods)
    result["dataset_id"] = dataset.id
    result["version_number"] = version.version_number
    return result
