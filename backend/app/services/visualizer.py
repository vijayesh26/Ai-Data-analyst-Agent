"""Automatic chart selection and Plotly specification builder from verified data."""

from __future__ import annotations

from typing import Any

import pandas as pd

from app.services.ingestion import infer_column_type, serialize_value

_PALETTE = [
    "#3b82f6",
    "#10b981",
    "#f59e0b",
    "#ef4444",
    "#8b5cf6",
    "#06b6d4",
    "#ec4899",
    "#84cc16",
]


def _base_layout(title: str, x_title: str = "", y_title: str = "") -> dict[str, Any]:
    return {
        "title": {"text": title, "font": {"size": 15}},
        "autosize": True,
        "margin": {"l": 56, "r": 24, "t": 48, "b": 56},
        "paper_bgcolor": "rgba(0,0,0,0)",
        "plot_bgcolor": "rgba(0,0,0,0)",
        "colorway": _PALETTE,
        "xaxis": {"title": x_title, "automargin": True, "gridcolor": "rgba(148,163,184,0.2)"},
        "yaxis": {"title": y_title, "automargin": True, "gridcolor": "rgba(148,163,184,0.2)"},
        "legend": {"orientation": "h", "y": -0.2},
        "hovermode": "closest",
    }


def build_chart_from_rows(
    columns: list[str],
    rows: list[dict[str, Any]],
    title: str = "Analysis Chart",
    preferred_type: str = "auto",
) -> dict[str, Any] | None:
    """Auto-select a clean Plotly chart specification directly from sandbox result rows."""
    if not rows or len(columns) < 2 or len(rows) > 1000:
        return None

    df = pd.DataFrame(rows)
    # Detect column types in the query result
    col_types = {c: infer_column_type(df[c], str(c)) for c in columns}
    # Treat ISO date strings (e.g., DATE_TRUNC output) as datetime
    for c in columns:
        if col_types[c] in ("categorical", "text"):
            parsed = pd.to_datetime(df[c], errors="coerce", format="mixed")
            if parsed.notna().mean() >= 0.85:
                col_types[c] = "datetime"

    dt_cols = [c for c in columns if col_types[c] == "datetime"]
    num_cols = [c for c in columns if col_types[c] == "numeric"]
    cat_cols = [c for c in columns if col_types[c] in ("categorical", "text", "boolean")]

    # Correlation table special case
    if {"column_a", "column_b", "pearson_r"}.issubset(set(columns)):
        labels = [f"{r['column_a']} vs {r['column_b']}" for r in rows[:15]]
        vals = [r["pearson_r"] for r in rows[:15]]
        return {
            "chart_type": "bar",
            "data": [
                {
                    "type": "bar",
                    "orientation": "h",
                    "y": labels[::-1],
                    "x": vals[::-1],
                    "marker": {"color": ["#10b981" if (v or 0) >= 0 else "#ef4444" for v in vals[::-1]]},
                }
            ],
            "layout": _base_layout(title or "Pairwise Correlations (Pearson r)", "Pearson r", "Variable Pair"),
        }

    # Line chart for datetime + numeric
    if (preferred_type in ("auto", "line")) and dt_cols and num_cols:
        x_col = dt_cols[0]
        y_col = num_cols[0]
        sorted_df = df.sort_values(x_col)
        return {
            "chart_type": "line",
            "data": [
                {
                    "type": "scatter",
                    "mode": "lines+markers",
                    "name": y_col,
                    "x": [serialize_value(v) for v in sorted_df[x_col].tolist()],
                    "y": [serialize_value(v) for v in sorted_df[y_col].tolist()],
                    "line": {"width": 2.5},
                }
            ],
            "layout": _base_layout(f"{y_col} over {x_col}", x_col, y_col),
        }

    # Bar chart for categorical + numeric
    if (preferred_type in ("auto", "bar")) and cat_cols and num_cols and len(df) >= 2:
        x_col = cat_cols[0]
        y_col = num_cols[0]
        sub = df.head(30)
        return {
            "chart_type": "bar",
            "data": [
                {
                    "type": "bar",
                    "name": y_col,
                    "x": [str(v) for v in sub[x_col].tolist()],
                    "y": [serialize_value(v) for v in sub[y_col].tolist()],
                }
            ],
            "layout": _base_layout(f"{y_col} by {x_col}", x_col, y_col),
        }

    # Scatter plot for two numeric columns
    if (preferred_type in ("auto", "scatter")) and len(num_cols) >= 2:
        x_col, y_col = num_cols[0], num_cols[1]
        return {
            "chart_type": "scatter",
            "data": [
                {
                    "type": "scatter",
                    "mode": "markers",
                    "x": [serialize_value(v) for v in df[x_col].tolist()],
                    "y": [serialize_value(v) for v in df[y_col].tolist()],
                    "marker": {"size": 8, "opacity": 0.78},
                }
            ],
            "layout": _base_layout(f"{y_col} vs {x_col}", x_col, y_col),
        }

    return None


def build_interactive_chart(
    df: pd.DataFrame,
    *,
    x_column: str | None = None,
    y_column: str | None = None,
    aggregation: str = "sum",
    chart_type: str = "auto",
    color_column: str | None = None,
    limit: int = 30,
) -> dict[str, Any]:
    """Build an interactive Plotly chart from a dataset DataFrame and user parameters."""
    cols = list(df.columns)
    col_types = {c: infer_column_type(df[c], str(c)) for c in cols}
    num_cols = [c for c in cols if col_types[c] == "numeric"]
    dt_cols = [c for c in cols if col_types[c] == "datetime"]
    cat_cols = [c for c in cols if col_types[c] in ("categorical", "boolean")]

    # Validate explicit columns
    if x_column and x_column not in df.columns:
        raise ValueError(f"Column '{x_column}' does not exist in dataset.")
    if y_column and y_column not in df.columns:
        raise ValueError(f"Column '{y_column}' does not exist in dataset.")
    if color_column and color_column not in df.columns:
        raise ValueError(f"Column '{color_column}' does not exist in dataset.")

    # Auto-pick sensible columns if omitted
    if x_column is None:
        if chart_type == "line" and dt_cols:
            x_column = dt_cols[0]
        elif chart_type == "histogram" and num_cols:
            x_column = num_cols[0]
        elif dt_cols and num_cols and chart_type == "auto":
            x_column = dt_cols[0]
        elif cat_cols:
            x_column = cat_cols[0]
        elif num_cols:
            x_column = num_cols[0]
        else:
            x_column = cols[0]

    if y_column is None and chart_type not in ("histogram",):
        candidates = [c for c in num_cols if c != x_column]
        y_column = candidates[0] if candidates else (num_cols[0] if num_cols else None)

    # Determine effective chart type
    eff_type = chart_type
    if eff_type == "auto":
        x_type = col_types.get(x_column, "text")
        if y_column is None:
            eff_type = "histogram" if x_type == "numeric" else "bar"
        elif x_type == "datetime":
            eff_type = "line"
        elif x_type == "numeric" and col_types.get(y_column) == "numeric":
            eff_type = "scatter"
        else:
            eff_type = "bar"

    if eff_type == "heatmap":
        if len(num_cols) < 2:
            raise ValueError("Heatmap requires at least two numeric columns.")
        corr_df = df[num_cols[:12]].apply(pd.to_numeric, errors="coerce").corr().round(3)
        return {
            "chart_type": "heatmap",
            "source_code": f"df[{num_cols[:12]!r}].corr().round(3)",
            "data": [
                {
                    "type": "heatmap",
                    "z": corr_df.values.tolist(),
                    "x": list(corr_df.columns),
                    "y": list(corr_df.index),
                    "colorscale": "RdBu",
                    "zmin": -1,
                    "zmax": 1,
                }
            ],
            "layout": _base_layout("Correlation Heatmap", "", ""),
        }

    if eff_type == "histogram":
        vals = df[x_column].dropna()
        return {
            "chart_type": "histogram",
            "source_code": f"SELECT {x_column} FROM data WHERE {x_column} IS NOT NULL",
            "data": [{"type": "histogram", "x": [serialize_value(v) for v in vals.head(5000).tolist()]}],
            "layout": _base_layout(f"Distribution of {x_column}", x_column, "Count"),
        }

    if eff_type == "box" and y_column:
        if x_column and x_column != y_column and col_types.get(x_column) in ("categorical", "boolean"):
            groups = df[x_column].dropna().astype(str).value_counts().head(limit).index.tolist()
            traces = []
            for g in groups:
                y_vals = pd.to_numeric(df.loc[df[x_column].astype(str) == g, y_column], errors="coerce").dropna()
                traces.append(
                    {"type": "box", "name": g, "y": [serialize_value(v) for v in y_vals.head(1000).tolist()]}
                )
            return {
                "chart_type": "box",
                "source_code": f"Box plot of {y_column} grouped by {x_column}",
                "data": traces,
                "layout": _base_layout(f"{y_column} Distribution by {x_column}", x_column, y_column),
            }
        y_vals = pd.to_numeric(df[y_column], errors="coerce").dropna()
        return {
            "chart_type": "box",
            "source_code": f"Box plot of {y_column}",
            "data": [{"type": "box", "name": y_column, "y": [serialize_value(v) for v in y_vals.head(2000).tolist()]}],
            "layout": _base_layout(f"{y_column} Box Plot", "", y_column),
        }

    if eff_type == "scatter" and y_column:
        sub = df[[x_column, y_column] + ([color_column] if color_column else [])].dropna().head(2000)
        if color_column:
            traces = []
            for grp, gdf in sub.groupby(color_column):
                traces.append(
                    {
                        "type": "scatter",
                        "mode": "markers",
                        "name": str(grp),
                        "x": [serialize_value(v) for v in gdf[x_column].tolist()],
                        "y": [serialize_value(v) for v in gdf[y_column].tolist()],
                        "marker": {"size": 7, "opacity": 0.78},
                    }
                )
        else:
            traces = [
                {
                    "type": "scatter",
                    "mode": "markers",
                    "name": f"{y_column} vs {x_column}",
                    "x": [serialize_value(v) for v in sub[x_column].tolist()],
                    "y": [serialize_value(v) for v in sub[y_column].tolist()],
                    "marker": {"size": 7, "opacity": 0.78},
                }
            ]
        return {
            "chart_type": "scatter",
            "source_code": f"SELECT {x_column}, {y_column} FROM data LIMIT 2000",
            "data": traces,
            "layout": _base_layout(f"{y_column} vs {x_column}", x_column, y_column),
        }

    # Grouped aggregation for bar / line / pie
    agg_map = {"sum": "sum", "mean": "mean", "count": "count", "min": "min", "max": "max", "median": "median"}
    fn = agg_map.get(aggregation, "sum")
    if y_column is None or fn == "count":
        grouped = df.groupby(x_column, dropna=False).size().reset_index(name="count")
        val_col = "count"
        sql_label = f"SELECT {x_column}, COUNT(*) AS count FROM data GROUP BY 1 ORDER BY 2 DESC LIMIT {limit}"
    else:
        tmp = df[[x_column, y_column]].copy()
        tmp[y_column] = pd.to_numeric(tmp[y_column], errors="coerce")
        grouped = tmp.groupby(x_column, dropna=False)[y_column].agg(fn).reset_index()
        val_col = y_column
        sql_label = (
            f"SELECT {x_column}, {fn.upper()}({y_column}) AS {y_column} "
            f"FROM data GROUP BY 1 ORDER BY 2 DESC LIMIT {limit}"
        )

    if col_types.get(x_column) == "datetime":
        grouped = grouped.sort_values(x_column).head(max(limit, 120))
    else:
        grouped = grouped.sort_values(val_col, ascending=False).head(limit)

    x_vals = [serialize_value(v) for v in grouped[x_column].tolist()]
    y_vals = [serialize_value(v) for v in grouped[val_col].tolist()]

    if eff_type == "pie":
        return {
            "chart_type": "pie",
            "source_code": sql_label,
            "data": [{"type": "pie", "labels": [str(v) for v in x_vals], "values": y_vals, "hole": 0.35}],
            "layout": _base_layout(f"{fn.title()} of {val_col} by {x_column}"),
        }

    if eff_type == "line":
        return {
            "chart_type": "line",
            "source_code": sql_label,
            "data": [
                {
                    "type": "scatter",
                    "mode": "lines+markers",
                    "name": f"{fn.title()}({val_col})",
                    "x": x_vals,
                    "y": y_vals,
                    "line": {"width": 2.5},
                }
            ],
            "layout": _base_layout(f"{fn.title()} of {val_col} over {x_column}", x_column, val_col),
        }

    return {
        "chart_type": "bar",
        "source_code": sql_label,
        "data": [{"type": "bar", "name": f"{fn.title()}({val_col})", "x": [str(v) for v in x_vals], "y": y_vals}],
        "layout": _base_layout(f"{fn.title()} of {val_col} by {x_column}", x_column, val_col),
    }
