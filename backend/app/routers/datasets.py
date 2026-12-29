"""Dataset upload, validation, schema detection, preview, versioning, and deletion."""

from __future__ import annotations

import uuid
from pathlib import Path

import pandas as pd
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.deps import get_client_ip, get_current_user, get_owned_dataset, require_role
from app.models import Dataset, DatasetVersion, User
from app.schemas import DatasetPreviewResponse, DatasetResponse, DatasetVersionResponse
from app.services.audit import log_audit
from app.services.ingestion import (
    IngestionError,
    compute_sha256,
    dataframe_to_preview,
    deduplicate_columns,
    extract_schema,
    parse_tabular_bytes,
    save_parquet,
    validate_upload_metadata,
)
from app.services.storage import (
    delete_dataset_files,
    get_version_parquet_path,
    save_original_file,
)

router = APIRouter(prefix="/datasets", tags=["Datasets"])


@router.post("/upload", response_model=DatasetResponse, status_code=status.HTTP_201_CREATED)
async def upload_dataset(
    request: Request,
    file: UploadFile = File(...),
    name: str | None = Form(default=None),
    description: str = Form(default=""),
    current_user: User = Depends(require_role("analyst")),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    filename = Path(file.filename or "").name  # Strip any client-supplied directory path

    # Stream-read with hard byte cap so attackers cannot exhaust RAM with giant uploads
    chunks: list[bytes] = []
    total_size = 0
    cap = settings.max_upload_bytes + 1
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total_size += len(chunk)
        if total_size > cap:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"File exceeds maximum allowed size of {settings.max_upload_size_mb} MB.",
            )
        chunks.append(chunk)
    content = b"".join(chunks)

    try:
        ext = validate_upload_metadata(filename, len(content))
        # Preserve original headers before sanitization
        raw_df_preview = parse_tabular_bytes(content, ext)
    except IngestionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    # Capture original raw column names cleanly for CSV/XLSX
    raw_names = [str(c) for c in raw_df_preview.columns]
    if ext == ".csv":
        import io

        for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                head_df = pd.read_csv(io.BytesIO(content), encoding=enc, nrows=0)
                _, raw_names = deduplicate_columns(list(head_df.columns))
                break
            except Exception:  # noqa: S112
                continue

    dataset_id = str(uuid.uuid4())
    checksum = compute_sha256(content)
    orig_path = save_original_file(current_user.id, dataset_id, ext, content)
    v1_path = get_version_parquet_path(current_user.id, dataset_id, 1)
    save_parquet(raw_df_preview, v1_path)
    schema = extract_schema(raw_df_preview, raw_names=raw_names)

    display_name = (name or Path(filename).stem).strip()[:200] or "Untitled Dataset"
    dataset = Dataset(
        id=dataset_id,
        owner_id=current_user.id,
        name=display_name,
        description=description.strip()[:1000],
        original_filename=filename[:255],
        file_format=ext.lstrip("."),
        file_size_bytes=len(content),
        checksum_sha256=checksum,
        original_storage_path=str(orig_path),
        active_version_number=1,
        row_count=int(len(raw_df_preview)),
        column_count=int(len(raw_df_preview.columns)),
        schema_json=schema,
        status="ready",
    )
    version = DatasetVersion(
        dataset_id=dataset_id,
        version_number=1,
        parquet_storage_path=str(v1_path),
        row_count=int(len(raw_df_preview)),
        column_count=int(len(raw_df_preview.columns)),
        schema_json=schema,
        summary="Original uploaded dataset (immutable)",
        applied_operations=[],
        created_by=current_user.id,
    )
    db.add(dataset)
    db.add(version)
    db.commit()
    db.refresh(dataset)

    log_audit(
        db,
        action="dataset.uploaded",
        resource_type="dataset",
        user_id=current_user.id,
        resource_id=dataset.id,
        ip_address=get_client_ip(request),
        details={
            "filename": filename,
            "rows": dataset.row_count,
            "columns": dataset.column_count,
            "size_bytes": dataset.file_size_bytes,
        },
    )
    return DatasetResponse.model_validate(dataset)


@router.get("", response_model=list[DatasetResponse])
def list_datasets(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(Dataset)
        .filter(Dataset.owner_id == current_user.id)
        .order_by(Dataset.created_at.desc())
        .all()
    )
    return [DatasetResponse.model_validate(d) for d in rows]


@router.get("/{dataset_id}", response_model=DatasetResponse)
def get_dataset(dataset: Dataset = Depends(get_owned_dataset)):
    return DatasetResponse.model_validate(dataset)


@router.get("/{dataset_id}/versions", response_model=list[DatasetVersionResponse])
def list_versions(dataset: Dataset = Depends(get_owned_dataset), db: Session = Depends(get_db)):
    versions = (
        db.query(DatasetVersion)
        .filter(DatasetVersion.dataset_id == dataset.id)
        .order_by(DatasetVersion.version_number.asc())
        .all()
    )
    return [DatasetVersionResponse.model_validate(v) for v in versions]


@router.get("/{dataset_id}/preview", response_model=DatasetPreviewResponse)
def preview_dataset(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    version_number: int | None = Query(default=None, ge=1),
    dataset: Dataset = Depends(get_owned_dataset),
    db: Session = Depends(get_db),
):
    target_v = version_number or dataset.active_version_number
    version = (
        db.query(DatasetVersion)
        .filter(DatasetVersion.dataset_id == dataset.id, DatasetVersion.version_number == target_v)
        .first()
    )
    if version is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset version not found.")

    df = pd.read_parquet(version.parquet_storage_path)
    preview = dataframe_to_preview(df, offset=offset, limit=limit)
    return DatasetPreviewResponse(dataset_id=dataset.id, version_number=version.version_number, **preview)


@router.get("/{dataset_id}/download-original")
def download_original(dataset: Dataset = Depends(get_owned_dataset)):
    path = Path(dataset.original_storage_path)
    if not path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Original file not found.")
    return FileResponse(path=str(path), filename=dataset.original_filename)


@router.delete("/{dataset_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_dataset(
    request: Request,
    dataset: Dataset = Depends(get_owned_dataset),
    current_user: User = Depends(require_role("analyst")),
    db: Session = Depends(get_db),
):
    ds_id = dataset.id
    owner_id = dataset.owner_id
    db.delete(dataset)
    db.commit()
    delete_dataset_files(owner_id, ds_id)
    log_audit(
        db,
        action="dataset.deleted",
        resource_type="dataset",
        user_id=current_user.id,
        resource_id=ds_id,
        ip_address=get_client_ip(request),
    )
    return None
