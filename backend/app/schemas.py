"""Pydantic v2 request and response schemas for all API endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ---------------------------------------------------------------------------
# Auth & Users
# ---------------------------------------------------------------------------
class RegisterRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=255)
    full_name: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        email = value.strip().lower()
        if "@" not in email or "." not in email.split("@", 1)[-1]:
            raise ValueError("Invalid email address")
        return email


class LoginRequest(BaseModel):
    email: str
    password: str

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class RefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=10)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    full_name: str
    role: str
    is_active: bool
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserResponse


class RoleUpdateRequest(BaseModel):
    role: Literal["admin", "analyst", "viewer"]


# ---------------------------------------------------------------------------
# Datasets & Ingestion
# ---------------------------------------------------------------------------
class ColumnSchema(BaseModel):
    name: str
    raw_name: str
    dtype: str
    inferred_type: str  # numeric | datetime | categorical | boolean | text | id
    nullable: bool
    null_count: int
    unique_count: int
    sample_values: list[Any] = Field(default_factory=list)


class DatasetVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    version_number: int
    row_count: int
    column_count: int
    schema_json: list[dict[str, Any]]
    summary: str
    applied_operations: list[dict[str, Any]]
    created_at: datetime


class DatasetResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str
    original_filename: str
    file_format: str
    file_size_bytes: int
    checksum_sha256: str
    active_version_number: int
    row_count: int
    column_count: int
    schema_json: list[dict[str, Any]]
    status: str
    created_at: datetime
    updated_at: datetime


class DatasetPreviewResponse(BaseModel):
    dataset_id: str
    version_number: int
    columns: list[str]
    rows: list[dict[str, Any]]
    total_rows: int
    offset: int
    limit: int


# ---------------------------------------------------------------------------
# Profiling & Cleaning
# ---------------------------------------------------------------------------
class CleaningOperation(BaseModel):
    id: str
    type: Literal[
        "drop_duplicates",
        "fill_missing_median",
        "fill_missing_mean",
        "fill_missing_mode",
        "fill_missing_constant",
        "drop_missing_rows",
        "cast_type",
        "cap_outliers_iqr",
        "remove_outliers_iqr",
        "trim_whitespace",
    ]
    column: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    reason: str
    estimated_impact: str
    selected: bool = True


class CleaningPlanResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    dataset_id: str
    source_version: int
    status: str
    profile_snapshot: dict[str, Any]
    operations: list[dict[str, Any]]
    result_version: int | None = None
    applied_summary: dict[str, Any] | None = None
    created_at: datetime
    applied_at: datetime | None = None


class ApproveCleaningRequest(BaseModel):
    approved_operation_ids: list[str] = Field(default_factory=list)
    custom_operations: list[CleaningOperation] = Field(default_factory=list)


class RevertVersionRequest(BaseModel):
    version_number: int = Field(..., ge=1)


# ---------------------------------------------------------------------------
# Agent & Analysis Sessions
# ---------------------------------------------------------------------------
class CreateSessionRequest(BaseModel):
    dataset_id: str
    title: str = Field(default="New Analysis", min_length=1, max_length=200)


class AskQuestionRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=2000)
    clarification_choice: str | None = None


class AnalysisMessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    session_id: str
    role: str
    status: str
    content: str
    plan: str | None = None
    code_language: str | None = None
    executed_code: str | None = None
    result_table: dict[str, Any] | None = None
    chart_spec: dict[str, Any] | None = None
    execution_meta: dict[str, Any] | None = None
    clarification_options: list[str] | None = None
    provider_used: str | None = None
    dataset_version: int | None = None
    created_at: datetime


class AnalysisSessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    dataset_id: str
    title: str
    created_at: datetime
    updated_at: datetime


class AnalysisSessionDetailResponse(AnalysisSessionResponse):
    messages: list[AnalysisMessageResponse] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Visualization & Pinned Charts
# ---------------------------------------------------------------------------
class AutoChartRequest(BaseModel):
    dataset_id: str
    x_column: str | None = None
    y_column: str | None = None
    aggregation: Literal["sum", "mean", "count", "min", "max", "median"] = "sum"
    chart_type: Literal["auto", "bar", "line", "scatter", "histogram", "box", "pie", "heatmap"] = "auto"
    color_column: str | None = None
    limit: int = Field(default=30, ge=1, le=500)


class PinChartRequest(BaseModel):
    dataset_id: str
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)
    chart_type: str = Field(..., min_length=1, max_length=40)
    plotly_spec: dict[str, Any]
    source_code: str | None = None


class PinnedChartResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    dataset_id: str
    title: str
    description: str
    chart_type: str
    plotly_spec: dict[str, Any]
    source_code: str | None = None
    position: int
    created_at: datetime


class UpdateChartPositionRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    position: int | None = Field(default=None, ge=0)


# ---------------------------------------------------------------------------
# Reports & Background Jobs
# ---------------------------------------------------------------------------
class CreateReportRequest(BaseModel):
    dataset_id: str
    session_id: str | None = None
    title: str = Field(..., min_length=1, max_length=200)
    report_format: Literal["pdf", "xlsx"]
    run_async: bool = False


class ReportResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    dataset_id: str
    session_id: str | None = None
    title: str
    report_format: str
    status: str
    file_size_bytes: int | None = None
    error_message: str | None = None
    job_id: str | None = None
    created_at: datetime


class JobStatusResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    job_type: str
    status: str
    result: dict[str, Any] | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime


class AuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str | None = None
    action: str
    resource_type: str
    resource_id: str | None = None
    ip_address: str | None = None
    details: dict[str, Any]
    created_at: datetime
