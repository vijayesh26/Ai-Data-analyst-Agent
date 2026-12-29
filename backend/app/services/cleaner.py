"""Non-destructive cleaning plan generator and transactional applier."""

from __future__ import annotations

import uuid
from typing import Any

import pandas as pd


def propose_cleaning_operations(profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Generate human-reviewable cleaning operations based on profiling results."""
    ops: list[dict[str, Any]] = []

    dup_count = int(profile.get("duplicate_rows", 0))
    if dup_count > 0:
        ops.append(
            {
                "id": str(uuid.uuid4()),
                "type": "drop_duplicates",
                "column": None,
                "params": {},
                "reason": f"Detected {dup_count} exact duplicate row(s).",
                "estimated_impact": f"Removes {dup_count} duplicate row(s).",
                "selected": True,
            }
        )

    for col in profile.get("columns", []):
        name = col["name"]
        inferred = col["inferred_type"]
        missing_count = int(col.get("missing_count", 0))
        missing_pct = float(col.get("missing_pct", 0.0))
        ws_issues = int(col.get("whitespace_issues", 0))
        type_fix = col.get("type_fix_suggestion")
        iqr_outliers = int(col.get("outliers_iqr_count", 0))

        if ws_issues > 0:
            ops.append(
                {
                    "id": str(uuid.uuid4()),
                    "type": "trim_whitespace",
                    "column": name,
                    "params": {},
                    "reason": f"{ws_issues} value(s) in '{name}' have leading/trailing whitespace.",
                    "estimated_impact": f"Normalizes {ws_issues} string value(s).",
                    "selected": True,
                }
            )

        if type_fix:
            target = type_fix["target_type"]
            ops.append(
                {
                    "id": str(uuid.uuid4()),
                    "type": "cast_type",
                    "column": name,
                    "params": {"target_type": target},
                    "reason": f"Column '{name}' is stored as text but {type_fix['note']}.",
                    "estimated_impact": f"Casts '{name}' to {target} (unparseable values become null).",
                    "selected": True,
                }
            )

        if missing_count > 0:
            if inferred == "numeric":
                median_val = (col.get("stats") or {}).get("median")
                ops.append(
                    {
                        "id": str(uuid.uuid4()),
                        "type": "fill_missing_median",
                        "column": name,
                        "params": {},
                        "reason": f"'{name}' has {missing_count} missing numeric value(s) ({missing_pct}%).",
                        "estimated_impact": f"Imputes nulls with median ({median_val}).",
                        "selected": missing_pct <= 40.0,
                    }
                )
            elif inferred in ("categorical", "boolean"):
                top_vals = ((col.get("stats") or {}).get("top_values")) or []
                mode_val = top_vals[0]["value"] if top_vals else "Unknown"
                ops.append(
                    {
                        "id": str(uuid.uuid4()),
                        "type": "fill_missing_mode",
                        "column": name,
                        "params": {},
                        "reason": f"'{name}' has {missing_count} missing categorical value(s) ({missing_pct}%).",
                        "estimated_impact": f"Imputes nulls with mode ('{mode_val}').",
                        "selected": missing_pct <= 40.0,
                    }
                )
            else:
                ops.append(
                    {
                        "id": str(uuid.uuid4()),
                        "type": "fill_missing_constant",
                        "column": name,
                        "params": {"value": "Unknown"},
                        "reason": f"'{name}' has {missing_count} missing value(s) ({missing_pct}%).",
                        "estimated_impact": "Fills missing entries with 'Unknown' (unchecked by default).",
                        "selected": False,
                    }
                )

        if iqr_outliers > 0 and inferred == "numeric":
            stats = col.get("stats") or {}
            ops.append(
                {
                    "id": str(uuid.uuid4()),
                    "type": "cap_outliers_iqr",
                    "column": name,
                    "params": {},
                    "reason": (
                        f"'{name}' has {iqr_outliers} IQR outlier(s) outside "
                        f"[{stats.get('iqr_lower')}, {stats.get('iqr_upper')}]."
                    ),
                    "estimated_impact": "Winsorizes (caps) extreme values to IQR bounds without deleting rows.",
                    "selected": False,  # Require explicit user opt-in before altering extreme values
                }
            )

    return ops


def apply_cleaning_operations(
    df: pd.DataFrame, operations: list[dict[str, Any]]
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Apply user-approved operations to a copy of the DataFrame and return an exact audit summary."""
    cleaned = df.copy()
    rows_before = int(len(cleaned))
    missing_before = int(cleaned.isna().sum().sum())
    applied_log: list[dict[str, Any]] = []

    for op in operations:
        op_type = op.get("type")
        col = op.get("column")
        params = op.get("params") or {}

        if col is not None and col not in cleaned.columns:
            applied_log.append(
                {"type": op_type, "column": col, "status": "skipped", "detail": "Column not found"}
            )
            continue

        if op_type == "drop_duplicates":
            before = len(cleaned)
            cleaned = cleaned.drop_duplicates().reset_index(drop=True)
            removed = before - len(cleaned)
            applied_log.append(
                {"type": op_type, "column": None, "status": "applied", "rows_removed": int(removed)}
            )

        elif op_type == "trim_whitespace" and col is not None:
            mask = cleaned[col].notna()
            cleaned.loc[mask, col] = cleaned.loc[mask, col].astype(str).str.strip()
            applied_log.append({"type": op_type, "column": col, "status": "applied"})

        elif op_type == "cast_type" and col is not None:
            target = params.get("target_type", "numeric")
            if target == "numeric":
                cleaned_str = cleaned[col].astype(str).str.replace(r"[,$€£]", "", regex=True)
                cleaned[col] = pd.to_numeric(cleaned_str.where(cleaned[col].notna()), errors="coerce")
            elif target == "datetime":
                cleaned[col] = pd.to_datetime(cleaned[col], errors="coerce", format="mixed")
            elif target == "string":
                cleaned[col] = cleaned[col].astype(str)
            applied_log.append(
                {"type": op_type, "column": col, "status": "applied", "target_type": target}
            )

        elif op_type == "fill_missing_median" and col is not None:
            numeric_col = pd.to_numeric(cleaned[col], errors="coerce")
            nulls = int(numeric_col.isna().sum())
            if nulls > 0 and numeric_col.notna().any():
                med = float(numeric_col.median())
                cleaned[col] = numeric_col.fillna(med)
                applied_log.append(
                    {"type": op_type, "column": col, "status": "applied", "filled": nulls, "value": med}
                )

        elif op_type == "fill_missing_mean" and col is not None:
            numeric_col = pd.to_numeric(cleaned[col], errors="coerce")
            nulls = int(numeric_col.isna().sum())
            if nulls > 0 and numeric_col.notna().any():
                avg = float(numeric_col.mean())
                cleaned[col] = numeric_col.fillna(avg)
                applied_log.append(
                    {"type": op_type, "column": col, "status": "applied", "filled": nulls, "value": avg}
                )

        elif op_type == "fill_missing_mode" and col is not None:
            nulls = int(cleaned[col].isna().sum())
            modes = cleaned[col].dropna().mode()
            if nulls > 0 and len(modes) > 0:
                val = modes.iloc[0]
                cleaned[col] = cleaned[col].fillna(val)
                applied_log.append(
                    {"type": op_type, "column": col, "status": "applied", "filled": nulls, "value": str(val)}
                )

        elif op_type == "fill_missing_constant" and col is not None:
            nulls = int(cleaned[col].isna().sum())
            val = params.get("value", "Unknown")
            cleaned[col] = cleaned[col].fillna(val)
            applied_log.append(
                {"type": op_type, "column": col, "status": "applied", "filled": nulls, "value": val}
            )

        elif op_type == "drop_missing_rows":
            before = len(cleaned)
            subset = [col] if col else None
            cleaned = cleaned.dropna(subset=subset).reset_index(drop=True)
            applied_log.append(
                {"type": op_type, "column": col, "status": "applied", "rows_removed": int(before - len(cleaned))}
            )

        elif op_type == "cap_outliers_iqr" and col is not None:
            numeric_col = pd.to_numeric(cleaned[col], errors="coerce")
            q1 = numeric_col.quantile(0.25)
            q3 = numeric_col.quantile(0.75)
            iqr = q3 - q1
            if pd.notna(iqr) and iqr > 0:
                low = float(q1 - 1.5 * iqr)
                high = float(q3 + 1.5 * iqr)
                capped = int(((numeric_col < low) | (numeric_col > high)).sum())
                cleaned[col] = numeric_col.clip(lower=low, upper=high)
                applied_log.append(
                    {
                        "type": op_type,
                        "column": col,
                        "status": "applied",
                        "capped_count": capped,
                        "bounds": [low, high],
                    }
                )

        elif op_type == "remove_outliers_iqr" and col is not None:
            numeric_col = pd.to_numeric(cleaned[col], errors="coerce")
            q1 = numeric_col.quantile(0.25)
            q3 = numeric_col.quantile(0.75)
            iqr = q3 - q1
            if pd.notna(iqr) and iqr > 0:
                low = float(q1 - 1.5 * iqr)
                high = float(q3 + 1.5 * iqr)
                before = len(cleaned)
                keep_mask = numeric_col.isna() | ((numeric_col >= low) & (numeric_col <= high))
                cleaned = cleaned.loc[keep_mask].reset_index(drop=True)
                applied_log.append(
                    {
                        "type": op_type,
                        "column": col,
                        "status": "applied",
                        "rows_removed": int(before - len(cleaned)),
                    }
                )

    summary = {
        "rows_before": rows_before,
        "rows_after": int(len(cleaned)),
        "rows_removed": int(rows_before - len(cleaned)),
        "missing_before": missing_before,
        "missing_after": int(cleaned.isna().sum().sum()),
        "operations_applied": len([a for a in applied_log if a["status"] == "applied"]),
        "details": applied_log,
    }
    return cleaned, summary
