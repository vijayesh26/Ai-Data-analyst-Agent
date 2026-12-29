"""Comprehensive dataset profiling: missingness, duplicates, outliers, and type fixes."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from app.services.ingestion import infer_column_type, is_text_series, serialize_value


def _detect_type_fix_suggestion(series: pd.Series) -> dict[str, Any] | None:
    """Suggest safe casting when a text/object column is actually numeric or datetime."""
    if not is_text_series(series):
        return None
    non_null = series.dropna().astype(str).str.strip()
    if len(non_null) < 3:
        return None

    # Numeric string check (allowing commas and currency symbols)
    cleaned_num = non_null.str.replace(r"[,$€£]", "", regex=True)
    parsed_num = pd.to_numeric(cleaned_num, errors="coerce")
    if parsed_num.notna().mean() >= 0.85:
        return {
            "target_type": "numeric",
            "match_rate": round(float(parsed_num.notna().mean()), 3),
            "note": f"{int(parsed_num.notna().sum())}/{len(non_null)} values parse cleanly as numbers",
        }

    # Datetime check
    parsed_dt = pd.to_datetime(non_null, errors="coerce", format="mixed")
    if parsed_dt.notna().mean() >= 0.85:
        return {
            "target_type": "datetime",
            "match_rate": round(float(parsed_dt.notna().mean()), 3),
            "note": f"{int(parsed_dt.notna().sum())}/{len(non_null)} values parse cleanly as dates",
        }

    return None


def _detect_whitespace_issues(series: pd.Series) -> int:
    if not is_text_series(series):
        return 0
    non_null = series.dropna().astype(str)
    return int((non_null != non_null.str.strip()).sum())


def profile_dataframe(df: pd.DataFrame) -> dict[str, Any]:
    total_rows = int(len(df))
    total_cols = int(len(df.columns))
    duplicate_rows = int(df.duplicated().sum())
    memory_bytes = int(df.memory_usage(deep=True).sum())

    total_cells = max(total_rows * total_cols, 1)
    total_missing = int(df.isna().sum().sum())
    completeness_pct = round(100.0 * (1.0 - total_missing / total_cells), 2)

    columns_profile: list[dict[str, Any]] = []
    outlier_columns: list[dict[str, Any]] = []

    for col in df.columns:
        s = df[col]
        col_name = str(col)
        missing_count = int(s.isna().sum())
        missing_pct = round(100.0 * missing_count / max(total_rows, 1), 2)
        unique_count = int(s.nunique(dropna=True))
        inferred = infer_column_type(s, col_name)

        info: dict[str, Any] = {
            "name": col_name,
            "dtype": str(s.dtype),
            "inferred_type": inferred,
            "missing_count": missing_count,
            "missing_pct": missing_pct,
            "unique_count": unique_count,
            "type_fix_suggestion": _detect_type_fix_suggestion(s),
            "whitespace_issues": _detect_whitespace_issues(s),
            "outliers_iqr_count": 0,
            "outliers_zscore_count": 0,
            "stats": {},
        }

        if pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s):
            clean = pd.to_numeric(s, errors="coerce").dropna()
            if len(clean) > 0:
                q1 = float(clean.quantile(0.25))
                q3 = float(clean.quantile(0.75))
                iqr = q3 - q1
                low = q1 - 1.5 * iqr
                high = q3 + 1.5 * iqr
                iqr_mask = (clean < low) | (clean > high) if iqr > 0 else pd.Series(False, index=clean.index)
                iqr_count = int(iqr_mask.sum())

                std = float(clean.std(ddof=0))
                z_count = 0
                if std > 0:
                    z_scores = np.abs((clean - float(clean.mean())) / std)
                    z_count = int((z_scores > 3.0).sum())

                info["outliers_iqr_count"] = iqr_count
                info["outliers_zscore_count"] = z_count
                info["stats"] = {
                    "min": serialize_value(clean.min()),
                    "max": serialize_value(clean.max()),
                    "mean": serialize_value(clean.mean()),
                    "median": serialize_value(clean.median()),
                    "std": serialize_value(std),
                    "q1": serialize_value(q1),
                    "q3": serialize_value(q3),
                    "iqr_lower": serialize_value(low),
                    "iqr_upper": serialize_value(high),
                }
                if iqr_count > 0:
                    outlier_columns.append(
                        {
                            "column": col_name,
                            "iqr_outliers": iqr_count,
                            "zscore_outliers": z_count,
                            "lower_bound": serialize_value(low),
                            "upper_bound": serialize_value(high),
                        }
                    )
        elif pd.api.types.is_datetime64_any_dtype(s):
            clean = s.dropna()
            if len(clean) > 0:
                info["stats"] = {
                    "min": clean.min().isoformat(),
                    "max": clean.max().isoformat(),
                    "range_days": int((clean.max() - clean.min()).days),
                }
        else:
            top_values = s.dropna().astype(str).value_counts().head(5)
            info["stats"] = {
                "top_values": [
                    {"value": str(k)[:80], "count": int(v)} for k, v in top_values.items()
                ]
            }

        columns_profile.append(info)

    # Data quality score (transparent weighted formula)
    dup_penalty = min(20.0, (duplicate_rows / max(total_rows, 1)) * 100.0)
    missing_penalty = min(40.0, (total_missing / total_cells) * 100.0 * 1.5)
    total_outliers = sum(c["iqr_outliers"] for c in outlier_columns)
    outlier_penalty = min(15.0, (total_outliers / max(total_rows, 1)) * 30.0)
    quality_score = round(max(0.0, 100.0 - dup_penalty - missing_penalty - outlier_penalty), 1)

    return {
        "row_count": total_rows,
        "column_count": total_cols,
        "duplicate_rows": duplicate_rows,
        "total_missing_cells": total_missing,
        "completeness_pct": completeness_pct,
        "memory_bytes": memory_bytes,
        "quality_score": quality_score,
        "outlier_summary": outlier_columns,
        "columns": columns_profile,
    }
