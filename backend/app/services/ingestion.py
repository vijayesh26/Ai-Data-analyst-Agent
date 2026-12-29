"""CSV/Excel ingestion, validation, schema detection, and prompt-injection sanitization."""

from __future__ import annotations

import hashlib
import io
import re
from typing import Any

import numpy as np
import pandas as pd

from app.config import get_settings

_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_NON_IDENT_RE = re.compile(r"[^a-zA-Z0-9_]+")
_INJECTION_PATTERNS = re.compile(
    r"(ignore\s+(all\s+)?previous\s+instructions|system\s*:|assistant\s*:|<\|im_start\|>|###\s*instruction)",
    re.IGNORECASE,
)


class IngestionError(ValueError):
    """Raised when an uploaded file fails validation or parsing."""


def sanitize_column_name(raw_name: Any, fallback_index: int) -> str:
    text = _CTRL_CHARS_RE.sub("", str(raw_name or "")).strip()
    text = text.replace(" ", "_").replace("-", "_").replace("/", "_")
    text = _NON_IDENT_RE.sub("_", text).strip("_").lower()
    if not text:
        text = f"column_{fallback_index + 1}"
    if text[0].isdigit():
        text = f"col_{text}"
    return text[:64]


def deduplicate_columns(raw_columns: list[Any]) -> tuple[list[str], list[str]]:
    seen: dict[str, int] = {}
    clean_cols: list[str] = []
    raw_names: list[str] = []
    for idx, raw in enumerate(raw_columns):
        raw_str = _CTRL_CHARS_RE.sub("", str(raw)).strip()[:128] or f"Column {idx + 1}"
        base = sanitize_column_name(raw, idx)
        count = seen.get(base, 0)
        seen[base] = count + 1
        final = base if count == 0 else f"{base}_{count + 1}"
        clean_cols.append(final)
        raw_names.append(raw_str)
    return clean_cols, raw_names


def sanitize_for_llm_context(value: Any, max_len: int = 80) -> str:
    """Neutralize control characters and prompt-injection markers in untrusted data values."""
    text = _CTRL_CHARS_RE.sub(" ", str(value))
    text = text.replace("\n", " ").replace("\r", " ")
    text = _INJECTION_PATTERNS.sub("[filtered]", text)
    text = text.replace("<dataset_content>", "").replace("</dataset_content>", "")
    return text[:max_len].strip()


def validate_upload_metadata(filename: str, size_bytes: int) -> str:
    settings = get_settings()
    if not filename:
        raise IngestionError("Filename is required.")
    if size_bytes <= 0:
        raise IngestionError("Uploaded file is empty.")
    if size_bytes > settings.max_upload_bytes:
        raise IngestionError(
            f"File exceeds maximum allowed size of {settings.max_upload_size_mb} MB."
        )
    lower = filename.lower()
    matched_ext = next((ext for ext in settings.upload_extensions if lower.endswith(ext)), None)
    if not matched_ext:
        allowed = ", ".join(sorted(settings.upload_extensions))
        raise IngestionError(f"Unsupported file type. Allowed formats: {allowed}")
    return matched_ext


def compute_sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def is_text_series(series: pd.Series) -> bool:
    """True for both legacy object dtype (pandas 2) and StringDtype (pandas 3)."""
    return bool(
        series.dtype == "object"
        or pd.api.types.is_string_dtype(series)
    )


def parse_tabular_bytes(content: bytes, ext: str, sheet_name: str | int = 0) -> pd.DataFrame:
    """Parse CSV or Excel bytes into a validated, sanitized Pandas DataFrame."""
    settings = get_settings()
    ext = ext.lower()

    try:
        if ext == ".csv":
            # Detect UTF-8 (with optional BOM) then fall back to latin-1
            df = None
            last_err: Exception | None = None
            for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
                try:
                    df = pd.read_csv(io.BytesIO(content), encoding=enc, low_memory=False)
                    break
                except UnicodeDecodeError as exc:
                    last_err = exc
            if df is None:
                raise IngestionError(f"Unable to decode CSV file encoding: {last_err}")
        elif ext in (".xlsx", ".xls"):
            engine = "openpyxl" if ext == ".xlsx" else None
            df = pd.read_excel(io.BytesIO(content), sheet_name=sheet_name, engine=engine)
        else:
            raise IngestionError(f"Unsupported file extension: {ext}")
    except IngestionError:
        raise
    except Exception as exc:
        raise IngestionError(f"Failed to parse {ext} file: {exc}") from exc

    if df.empty or len(df.columns) == 0:
        raise IngestionError("The uploaded dataset contains no rows or columns.")
    if len(df) > settings.max_dataset_rows:
        raise IngestionError(
            f"Dataset has {len(df):,} rows, exceeding maximum limit of {settings.max_dataset_rows:,} rows."
        )

    clean_cols, _ = deduplicate_columns(list(df.columns))
    df.columns = clean_cols

    # Attempt safe automatic datetime parsing only for text/object columns that clearly look like dates
    for col in df.columns:
        if is_text_series(df[col]):
            sample = df[col].dropna().astype(str).head(50)
            if len(sample) >= 3 and _looks_like_dates(sample):
                parsed = pd.to_datetime(df[col], errors="coerce", format="mixed")
                if parsed.notna().mean() >= 0.8 * (df[col].notna().mean() or 1):
                    df[col] = parsed

    return df


_DATE_HINT_RE = re.compile(
    r"^\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})"
)


def _looks_like_dates(series: pd.Series) -> bool:
    matches = series.str.match(_DATE_HINT_RE, na=False).mean()
    return bool(matches >= 0.75)


def serialize_value(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, (float, np.floating)):
        if np.isnan(val) or np.isinf(val):
            return None
        return round(float(val), 6)
    if isinstance(val, (int, np.integer)):
        return int(val)
    if isinstance(val, (bool, np.bool_)):
        return bool(val)
    if isinstance(val, (pd.Timestamp,)):
        return val.isoformat()
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    return str(val)


def infer_column_type(series: pd.Series, col_name: str) -> str:
    if pd.api.types.is_bool_dtype(series):
        return "boolean"
    if pd.api.types.is_datetime64_any_dtype(series):
        return "datetime"
    if pd.api.types.is_numeric_dtype(series):
        n_non_null = int(series.notna().sum())
        n_unique = int(series.nunique(dropna=True))
        lower_name = col_name.lower()
        if (
            (lower_name == "id" or lower_name.endswith("_id"))
            and n_non_null > 5
            and n_unique == n_non_null
            and pd.api.types.is_integer_dtype(series)
        ):
            return "id"
        return "numeric"
    n_non_null = int(series.notna().sum())
    n_unique = int(series.nunique(dropna=True))
    if n_non_null > 0 and n_unique <= min(50, max(10, int(0.2 * n_non_null))):
        return "categorical"
    lower_name = col_name.lower()
    if (lower_name == "id" or lower_name.endswith("_id")) and n_unique == n_non_null and n_non_null > 0:
        return "id"
    return "text"


def extract_schema(df: pd.DataFrame, raw_names: list[str] | None = None) -> list[dict[str, Any]]:
    schema: list[dict[str, Any]] = []
    for idx, col in enumerate(df.columns):
        s = df[col]
        raw = raw_names[idx] if raw_names and idx < len(raw_names) else col
        samples = [serialize_value(v) for v in s.dropna().head(5).tolist()]
        schema.append(
            {
                "name": str(col),
                "raw_name": sanitize_for_llm_context(raw, max_len=100),
                "dtype": str(s.dtype),
                "inferred_type": infer_column_type(s, str(col)),
                "nullable": bool(s.isna().any()),
                "null_count": int(s.isna().sum()),
                "unique_count": int(s.nunique(dropna=True)),
                "sample_values": [
                    sanitize_for_llm_context(v, max_len=60) if isinstance(v, str) else v
                    for v in samples
                ],
            }
        )
    return schema


def dataframe_to_preview(df: pd.DataFrame, offset: int = 0, limit: int = 50) -> dict[str, Any]:
    slice_df = df.iloc[offset : offset + limit]
    columns = [str(c) for c in slice_df.columns]
    rows = [
        {col: serialize_value(val) for col, val in zip(columns, row, strict=False)}
        for row in slice_df.itertuples(index=False, name=None)
    ]
    return {
        "columns": columns,
        "rows": rows,
        "total_rows": int(len(df)),
        "offset": int(offset),
        "limit": int(limit),
    }


def save_parquet(df: pd.DataFrame, path) -> None:
    """Persist DataFrame to Parquet safely handling mixed object/string columns."""
    safe_df = df.copy()
    for col in safe_df.columns:
        if safe_df[col].dtype == "object":
            safe_df[col] = safe_df[col].map(lambda x: None if pd.isna(x) else str(x))
    safe_df.to_parquet(path, index=False, engine="pyarrow")
