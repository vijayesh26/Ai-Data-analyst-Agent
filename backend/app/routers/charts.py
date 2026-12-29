"""Interactive chart generation, pinning, layout management, and chart export."""

from __future__ import annotations

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models import Dataset, DatasetVersion, PinnedChart, User
from app.schemas import (
    AutoChartRequest,
    PinChartRequest,
    PinnedChartResponse,
    UpdateChartPositionRequest,
)
from app.services.visualizer import build_interactive_chart

router = APIRouter(prefix="/charts", tags=["Visualization & Dashboard"])


@router.post("/generate")
def generate_chart(
    payload: AutoChartRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    dataset = db.get(Dataset, payload.dataset_id)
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
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset version not found.")

    df = pd.read_parquet(version.parquet_storage_path)
    try:
        spec = build_interactive_chart(
            df,
            x_column=payload.x_column,
            y_column=payload.y_column,
            aggregation=payload.aggregation,
            chart_type=payload.chart_type,
            color_column=payload.color_column,
            limit=payload.limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    spec["dataset_id"] = dataset.id
    spec["version_number"] = version.version_number
    return spec


@router.post("/pinned", response_model=PinnedChartResponse, status_code=status.HTTP_201_CREATED)
def pin_chart(
    payload: PinChartRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    dataset = db.get(Dataset, payload.dataset_id)
    if dataset is None or dataset.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found.")

    count = db.query(PinnedChart).filter(PinnedChart.owner_id == current_user.id).count()
    chart = PinnedChart(
        owner_id=current_user.id,
        dataset_id=dataset.id,
        title=payload.title.strip(),
        description=payload.description.strip(),
        chart_type=payload.chart_type,
        plotly_spec=payload.plotly_spec,
        source_code=payload.source_code,
        position=count,
    )
    db.add(chart)
    db.commit()
    db.refresh(chart)
    return PinnedChartResponse.model_validate(chart)


@router.get("/pinned", response_model=list[PinnedChartResponse])
def list_pinned_charts(
    dataset_id: str | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    q = db.query(PinnedChart).filter(PinnedChart.owner_id == current_user.id)
    if dataset_id:
        q = q.filter(PinnedChart.dataset_id == dataset_id)
    charts = q.order_by(PinnedChart.position.asc(), PinnedChart.created_at.desc()).all()
    return [PinnedChartResponse.model_validate(c) for c in charts]


@router.patch("/pinned/{chart_id}", response_model=PinnedChartResponse)
def update_pinned_chart(
    chart_id: str,
    payload: UpdateChartPositionRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chart = db.get(PinnedChart, chart_id)
    if chart is None or chart.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pinned chart not found.")
    if payload.title is not None:
        chart.title = payload.title.strip()
    if payload.description is not None:
        chart.description = payload.description.strip()
    if payload.position is not None:
        chart.position = payload.position
    db.commit()
    db.refresh(chart)
    return PinnedChartResponse.model_validate(chart)


@router.get("/pinned/{chart_id}/export-json")
def export_pinned_chart_json(
    chart_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    import json

    chart = db.get(PinnedChart, chart_id)
    if chart is None or chart.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pinned chart not found.")
    body = json.dumps(
        {"title": chart.title, "chart_type": chart.chart_type, "spec": chart.plotly_spec, "source_code": chart.source_code},
        indent=2,
    )
    return Response(
        content=body,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="chart_{chart.id[:8]}.json"'},
    )


@router.delete("/pinned/{chart_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_pinned_chart(
    chart_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    chart = db.get(PinnedChart, chart_id)
    if chart is None or chart.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pinned chart not found.")
    db.delete(chart)
    db.commit()
    return None
