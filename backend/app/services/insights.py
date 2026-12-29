"""Automated statistical insights: trends, correlations, anomalies, and forecasting with limitations."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from scipy import stats as scipy_stats

from app.services.ingestion import infer_column_type, serialize_value


def generate_insights(df: pd.DataFrame, forecast_periods: int = 3) -> dict[str, Any]:
    """Compute real, reproducible statistical insights directly from df."""
    n_rows = len(df)
    col_types = {str(c): infer_column_type(df[c], str(c)) for c in df.columns}
    num_cols = [c for c, t in col_types.items() if t == "numeric"]
    dt_cols = [c for c, t in col_types.items() if t == "datetime"]
    cat_cols = [c for c, t in col_types.items() if t in ("categorical", "boolean")]

    # 1. Strong Correlations (Pearson & Spearman)
    correlations: list[dict[str, Any]] = []
    if len(num_cols) >= 2:
        num_df = df[num_cols[:12]].apply(pd.to_numeric, errors="coerce")
        for i in range(len(num_df.columns)):
            for j in range(i + 1, len(num_df.columns)):
                c1, c2 = num_df.columns[i], num_df.columns[j]
                pair = num_df[[c1, c2]].dropna()
                if len(pair) < 5 or pair[c1].std() == 0 or pair[c2].std() == 0:
                    continue
                r_val, p_val = scipy_stats.pearsonr(pair[c1], pair[c2])
                s_val, _ = scipy_stats.spearmanr(pair[c1], pair[c2])
                if abs(float(r_val)) >= 0.25:
                    strength = (
                        "strong" if abs(r_val) >= 0.7 else ("moderate" if abs(r_val) >= 0.4 else "weak")
                    )
                    direction = "positive" if r_val > 0 else "negative"
                    correlations.append(
                        {
                            "column_a": c1,
                            "column_b": c2,
                            "pearson_r": round(float(r_val), 4),
                            "spearman_r": round(float(s_val), 4),
                            "p_value": round(float(p_val), 6),
                            "sample_size": int(len(pair)),
                            "interpretation": f"{strength.title()} {direction} correlation (r = {r_val:.3f}, p = {p_val:.4f})",
                        }
                    )
        correlations.sort(key=lambda x: abs(x["pearson_r"]), reverse=True)

    # 2. Trends (monthly aggregation + OLS linear slope & R² + p-value)
    trends: list[dict[str, Any]] = []
    forecasts: list[dict[str, Any]] = []
    if dt_cols and num_cols:
        dt_col = dt_cols[0]
        parsed_dt = pd.to_datetime(df[dt_col], errors="coerce")
        for metric in num_cols[:5]:
            tmp = pd.DataFrame(
                {"dt": parsed_dt, "val": pd.to_numeric(df[metric], errors="coerce")}
            ).dropna()
            if len(tmp) < 4:
                continue
            tmp["period"] = tmp["dt"].dt.to_period("M").dt.to_timestamp()
            ts = tmp.groupby("period")["val"].sum().sort_index()
            if len(ts) < 3:
                continue

            x = np.arange(len(ts), dtype=float)
            y = ts.values.astype(float)
            reg = scipy_stats.linregress(x, y)
            first_val, last_val = float(y[0]), float(y[-1])
            pct_change = round(((last_val - first_val) / abs(first_val)) * 100.0, 2) if first_val != 0 else None
            direction = "upward" if reg.slope > 0 else ("downward" if reg.slope < 0 else "flat")
            significant = bool(reg.pvalue < 0.05)

            trends.append(
                {
                    "date_column": dt_col,
                    "metric": metric,
                    "grain": "month",
                    "periods_count": int(len(ts)),
                    "direction": direction,
                    "slope_per_period": round(float(reg.slope), 2),
                    "r_squared": round(float(reg.rvalue ** 2), 4),
                    "p_value": round(float(reg.pvalue), 6),
                    "statistically_significant": significant,
                    "first_period": ts.index[0].strftime("%Y-%m"),
                    "last_period": ts.index[-1].strftime("%Y-%m"),
                    "first_value": round(first_val, 2),
                    "last_value": round(last_val, 2),
                    "pct_change_first_to_last": pct_change,
                    "series": [
                        {"period": idx.strftime("%Y-%m"), "value": round(float(val), 2)}
                        for idx, val in ts.items()
                    ],
                }
            )

            # 4. Basic Forecast (OLS linear trend projection with 95% prediction interval)
            if len(ts) >= 4:
                horizon = max(1, min(12, forecast_periods))
                x_future = np.arange(len(ts), len(ts) + horizon, dtype=float)
                y_hat_train = reg.intercept + reg.slope * x
                resid = y - y_hat_train
                dof = max(len(ts) - 2, 1)
                s_err = float(np.sqrt(np.sum(resid ** 2) / dof))
                x_mean = float(np.mean(x))
                ssx = float(np.sum((x - x_mean) ** 2)) or 1.0
                t_crit = float(scipy_stats.t.ppf(0.975, dof))

                future_points = []
                last_dt = ts.index[-1]
                for step_idx, xf in enumerate(x_future, start=1):
                    pred = float(reg.intercept + reg.slope * xf)
                    se_pred = s_err * float(np.sqrt(1.0 + 1.0 / len(ts) + ((xf - x_mean) ** 2) / ssx))
                    margin = t_crit * se_pred
                    future_dt = last_dt + pd.DateOffset(months=step_idx)
                    future_points.append(
                        {
                            "period": future_dt.strftime("%Y-%m"),
                            "predicted": round(pred, 2),
                            "lower_95": round(pred - margin, 2),
                            "upper_95": round(pred + margin, 2),
                        }
                    )

                forecasts.append(
                    {
                        "metric": metric,
                        "method": "OLS Linear Trend Projection (95% prediction interval)",
                        "historical_periods": int(len(ts)),
                        "r_squared": round(float(reg.rvalue ** 2), 4),
                        "forecast": future_points,
                    }
                )

    # 3. Anomalies (IQR & |Z-score| > 3)
    anomalies: list[dict[str, Any]] = []
    for metric in num_cols[:8]:
        s = pd.to_numeric(df[metric], errors="coerce").dropna()
        if len(s) < 10:
            continue
        q1, q3 = float(s.quantile(0.25)), float(s.quantile(0.75))
        iqr = q3 - q1
        if iqr <= 0:
            continue
        low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        mask = (s < low) | (s > high)
        count = int(mask.sum())
        if count > 0:
            std = float(s.std(ddof=0))
            extreme_idx = (s - s.median()).abs().sort_values(ascending=False).head(5).index
            examples = []
            for idx in extreme_idx:
                if mask.loc[idx]:
                    val = float(s.loc[idx])
                    z = abs((val - float(s.mean())) / std) if std > 0 else 0.0
                    examples.append(
                        {
                            "row_index": int(idx) if isinstance(idx, (int, np.integer)) else str(idx),
                            "value": serialize_value(val),
                            "z_score": round(float(z), 2),
                        }
                    )
            anomalies.append(
                {
                    "column": metric,
                    "iqr_anomaly_count": count,
                    "anomaly_pct": round(100.0 * count / len(s), 2),
                    "lower_bound": round(low, 2),
                    "upper_bound": round(high, 2),
                    "examples": examples,
                }
            )

    # 5. Category concentration highlights
    highlights: list[str] = []
    if cat_cols and num_cols:
        cat, met = cat_cols[0], num_cols[0]
        grouped = (
            df[[cat, met]]
            .assign(**{met: pd.to_numeric(df[met], errors="coerce")})
            .groupby(cat)[met]
            .sum()
            .sort_values(ascending=False)
        )
        total = float(grouped.sum())
        if len(grouped) > 0 and total > 0:
            top_name = str(grouped.index[0])
            top_val = float(grouped.iloc[0])
            share = 100.0 * top_val / total
            highlights.append(
                f"Top {cat} by total {met} is '{top_name}' ({top_val:,.2f}, {share:.1f}% of total)."
            )

    for t in trends[:2]:
        sig_label = "statistically significant" if t["statistically_significant"] else "not statistically significant"
        highlights.append(
            f"{t['metric']} shows a {t['direction']} monthly trend ({t['slope_per_period']:+,.2f}/month, "
            f"R²={t['r_squared']:.2f}, {sig_label}, p={t['p_value']:.4f})."
        )
    for c in correlations[:2]:
        highlights.append(f"{c['column_a']} & {c['column_b']}: {c['interpretation']}.")
    for a in anomalies[:2]:
        highlights.append(
            f"{a['column']} has {a['iqr_anomaly_count']} IQR anomaly value(s) ({a['anomaly_pct']}% of non-null rows)."
        )

    # Explicit, honest analytical limitations
    limitations: list[str] = [
        "Correlations measure statistical association only and do not establish causation.",
        "Forecasts use a simple OLS linear trend model; they do not capture seasonality, sudden shocks, or structural breaks.",
        "Anomaly detection uses IQR bounds (1.5 × IQR), which may flag legitimate heavy-tailed values (e.g. enterprise orders).",
    ]
    if n_rows < 50:
        limitations.append(
            f"Small sample size ({n_rows} rows): p-values, correlations, and outlier bounds have higher uncertainty."
        )
    if not dt_cols:
        limitations.append("No datetime column was detected, so time-series trends and forecasting were skipped.")
    elif not trends:
        limitations.append("Fewer than 3 distinct monthly periods were found; trend/forecast calculation was skipped.")

    return {
        "row_count": int(n_rows),
        "numeric_columns": num_cols,
        "datetime_columns": dt_cols,
        "categorical_columns": cat_cols,
        "highlights": highlights,
        "trends": trends,
        "correlations": correlations,
        "anomalies": anomalies,
        "forecasts": forecasts,
        "limitations": limitations,
    }
