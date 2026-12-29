"""Production PDF (ReportLab) and multi-sheet Excel (OpenPyXL) report generators."""

from __future__ import annotations

import io
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import matplotlib
import pandas as pd

matplotlib.use("Agg")
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def _escape_rl(text: Any) -> str:
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _render_trend_chart_png(trend: dict[str, Any]) -> io.BytesIO | None:
    series = trend.get("series") or []
    if len(series) < 2:
        return None
    periods = [p["period"] for p in series]
    values = [p["value"] for p in series]
    # Thread-safe object-oriented Matplotlib API (safe inside background worker threads)
    fig = Figure(figsize=(6.5, 2.4), dpi=130)
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)
    ax.plot(periods, values, marker="o", linewidth=2, color="#2563eb")
    ax.set_title(f"{trend['metric']} ({trend['grain'].title()}ly Trend)", fontsize=10, fontweight="bold")
    ax.tick_params(axis="x", rotation=30, labelsize=7)
    ax.tick_params(axis="y", labelsize=8)
    ax.grid(True, linestyle="--", alpha=0.35)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    buf.seek(0)
    return buf


def generate_pdf_report(
    output_path: Path,
    *,
    title: str,
    dataset_name: str,
    dataset_version: int,
    owner_email: str,
    profile: dict[str, Any],
    insights: dict[str, Any],
    messages: list[dict[str, Any]],
) -> int:
    """Build a structured PDF executive analytics report and return file size in bytes."""
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ReportTitle", parent=styles["Title"], textColor=colors.HexColor("#0f172a"), fontSize=20, spaceAfter=6
    )
    h2_style = ParagraphStyle(
        "H2", parent=styles["Heading2"], textColor=colors.HexColor("#1e40af"), spaceBefore=12, spaceAfter=6
    )
    body_style = ParagraphStyle("Body", parent=styles["BodyText"], fontSize=9.5, leading=13)
    code_style = ParagraphStyle(
        "Code",
        parent=styles["Code"],
        fontSize=7.5,
        leading=9.5,
        backColor=colors.HexColor("#f1f5f9"),
        borderPadding=4,
    )

    story: list[Any] = [
        Paragraph(_escape_rl(title), title_style),
        Paragraph(
            _escape_rl(
                f"Dataset: {dataset_name} (v{dataset_version})  |  Author: {owner_email}  |  "
                f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
            ),
            body_style,
        ),
        Spacer(1, 0.2 * inch),
    ]

    # Executive Summary Table
    story.append(Paragraph("1. Data Quality Overview", h2_style))
    kpi_data = [
        ["Metric", "Value", "Metric", "Value"],
        ["Rows", f"{profile.get('row_count', 0):,}", "Columns", f"{profile.get('column_count', 0):,}"],
        [
            "Completeness",
            f"{profile.get('completeness_pct', 0)}%",
            "Quality Score",
            f"{profile.get('quality_score', 0)} / 100",
        ],
        [
            "Missing Cells",
            f"{profile.get('total_missing_cells', 0):,}",
            "Duplicate Rows",
            f"{profile.get('duplicate_rows', 0):,}",
        ],
    ]
    kpi_table = Table(kpi_data, colWidths=[1.5 * inch, 1.5 * inch, 1.5 * inch, 1.5 * inch])
    kpi_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#f8fafc")),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(kpi_table)
    story.append(Spacer(1, 0.15 * inch))

    # Key Insights
    story.append(Paragraph("2. Key Statistical Insights", h2_style))
    highlights = insights.get("highlights") or []
    if highlights:
        for h in highlights[:8]:
            story.append(Paragraph(f"&bull; {_escape_rl(h)}", body_style))
            story.append(Spacer(1, 3))
    else:
        story.append(Paragraph("No automated insights detected for this dataset.", body_style))

    # Embedded Trend Chart (first trend)
    trends = insights.get("trends") or []
    if trends:
        chart_buf = _render_trend_chart_png(trends[0])
        if chart_buf is not None:
            story.append(Spacer(1, 0.1 * inch))
            story.append(Image(chart_buf, width=6.2 * inch, height=2.25 * inch))

    # Limitations
    limitations = insights.get("limitations") or []
    if limitations:
        story.append(Paragraph("3. Analytical Limitations & Assumptions", h2_style))
        for lim in limitations:
            story.append(Paragraph(f"&bull; {_escape_rl(lim)}", body_style))
            story.append(Spacer(1, 2))

    # Column Profile Table
    story.append(Paragraph("4. Column Profile Summary", h2_style))
    col_rows = [["Column", "Type", "Missing (%)", "Unique", "IQR Outliers"]]
    for c in (profile.get("columns") or [])[:30]:
        col_rows.append(
            [
                str(c.get("name", ""))[:26],
                str(c.get("inferred_type", "")),
                f"{c.get('missing_count', 0)} ({c.get('missing_pct', 0)}%)",
                f"{c.get('unique_count', 0):,}",
                str(c.get("outliers_iqr_count", 0)),
            ]
        )
    col_table = Table(col_rows, colWidths=[1.9 * inch, 1.0 * inch, 1.25 * inch, 0.9 * inch, 1.0 * inch])
    col_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e40af")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("PADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(col_table)

    # Analysis Q&A Audit Trail
    if messages:
        story.append(Paragraph("5. Analysis Q&amp;A &amp; Executed Code Audit Trail", h2_style))
        for msg in messages:
            role_label = "Question" if msg.get("role") == "user" else "Verified Answer"
            story.append(Paragraph(f"<b>{role_label}:</b> {_escape_rl(msg.get('content', ''))}", body_style))
            if msg.get("executed_code"):
                story.append(Spacer(1, 3))
                lang = str(msg.get("code_language") or "code").upper()
                story.append(
                    Paragraph(
                        f"<b>Executed {lang}:</b><br/>{_escape_rl(msg['executed_code']).replace(chr(10), '<br/>')}",
                        code_style,
                    )
                )
            story.append(Spacer(1, 7))

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=letter,
        leftMargin=0.75 * inch,
        rightMargin=0.75 * inch,
        topMargin=0.65 * inch,
        bottomMargin=0.65 * inch,
        title=title,
    )
    doc.build(story)
    return int(output_path.stat().st_size)


def generate_excel_report(
    output_path: Path,
    *,
    title: str,
    dataset_name: str,
    dataset_version: int,
    owner_email: str,
    df: pd.DataFrame,
    profile: dict[str, Any],
    insights: dict[str, Any],
    messages: list[dict[str, Any]],
) -> int:
    """Build a styled multi-sheet Excel report workbook and return file size in bytes."""
    wb = Workbook()
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)

    def _style_header(ws, row_idx: int = 1) -> None:
        for cell in ws[row_idx]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="left", vertical="center")

    def _autofit(ws, max_width: int = 48) -> None:
        for col_idx, col_cells in enumerate(ws.columns, start=1):
            length = max((len(str(c.value or "")) for c in list(col_cells)[:100]), default=10)
            ws.column_dimensions[get_column_letter(col_idx)].width = min(max_width, max(12, length + 3))

    # Sheet 1: Summary
    ws_sum = wb.active
    ws_sum.title = "Summary"
    ws_sum.append(["Field", "Value"])
    _style_header(ws_sum)
    ws_sum.append(["Report Title", title])
    ws_sum.append(["Dataset Name", dataset_name])
    ws_sum.append(["Dataset Version", f"v{dataset_version}"])
    ws_sum.append(["Author", owner_email])
    ws_sum.append(["Generated At (UTC)", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")])
    ws_sum.append(["Rows", profile.get("row_count", 0)])
    ws_sum.append(["Columns", profile.get("column_count", 0)])
    ws_sum.append(["Completeness (%)", profile.get("completeness_pct", 0)])
    ws_sum.append(["Quality Score", profile.get("quality_score", 0)])
    ws_sum.append(["Missing Cells", profile.get("total_missing_cells", 0)])
    ws_sum.append(["Duplicate Rows", profile.get("duplicate_rows", 0)])
    ws_sum.append([])
    ws_sum.append(["Key Insights", ""])
    for h in insights.get("highlights") or []:
        ws_sum.append(["Insight", h])
    ws_sum.append([])
    ws_sum.append(["Limitations", ""])
    for lim in insights.get("limitations") or []:
        ws_sum.append(["Limitation", lim])
    _autofit(ws_sum, max_width=70)

    # Sheet 2: Column Profile
    ws_prof = wb.create_sheet("Column Profile")
    ws_prof.append(["Column", "Dtype", "Inferred Type", "Missing Count", "Missing %", "Unique", "IQR Outliers", "Z-Score Outliers", "Mean", "Median", "Min", "Max"])
    _style_header(ws_prof)
    for c in profile.get("columns") or []:
        st = c.get("stats") or {}
        ws_prof.append(
            [
                c.get("name"),
                c.get("dtype"),
                c.get("inferred_type"),
                c.get("missing_count"),
                c.get("missing_pct"),
                c.get("unique_count"),
                c.get("outliers_iqr_count"),
                c.get("outliers_zscore_count"),
                st.get("mean"),
                st.get("median"),
                st.get("min"),
                st.get("max"),
            ]
        )
    _autofit(ws_prof)

    # Sheet 3: Insights Detail
    ws_ins = wb.create_sheet("Insights")
    ws_ins.append(["Section", "Item", "Metric 1", "Metric 2", "Details"])
    _style_header(ws_ins)
    for corr in insights.get("correlations") or []:
        ws_ins.append(
            [
                "Correlation",
                f"{corr['column_a']} vs {corr['column_b']}",
                corr["pearson_r"],
                corr["p_value"],
                corr["interpretation"],
            ]
        )
    for tr in insights.get("trends") or []:
        ws_ins.append(
            [
                "Trend",
                tr["metric"],
                tr["slope_per_period"],
                tr["r_squared"],
                f"{tr['direction']} ({tr['first_period']} to {tr['last_period']}), p={tr['p_value']}",
            ]
        )
    for fc in insights.get("forecasts") or []:
        for pt in fc.get("forecast") or []:
            ws_ins.append(
                [
                    "Forecast",
                    f"{fc['metric']} ({pt['period']})",
                    pt["predicted"],
                    f"[{pt['lower_95']}, {pt['upper_95']}]",
                    fc["method"],
                ]
            )
    _autofit(ws_ins, max_width=60)

    # Sheet 4: Analysis Q&A Log
    if messages:
        ws_qa = wb.create_sheet("Analysis Q&A")
        ws_qa.append(["Role", "Status", "Language", "Message", "Executed Code"])
        _style_header(ws_qa)
        for m in messages:
            ws_qa.append(
                [
                    m.get("role"),
                    m.get("status"),
                    m.get("code_language") or "",
                    m.get("content") or "",
                    m.get("executed_code") or "",
                ]
            )
        _autofit(ws_qa, max_width=65)

    # Sheet 5: Data Sample (up to 5,000 rows)
    ws_data = wb.create_sheet("Data Sample")
    sample_df = df.head(5000)
    ws_data.append([str(c) for c in sample_df.columns])
    _style_header(ws_data)
    for row in sample_df.itertuples(index=False, name=None):
        safe_row = []
        for v in row:
            if pd.isna(v):
                safe_row.append(None)
            elif hasattr(v, "isoformat"):
                safe_row.append(v.isoformat())
            elif isinstance(v, (int, float, bool, str)):
                # Neutralize Excel formula injection (=, +, -, @)
                if isinstance(v, str) and v and v[0] in ("=", "+", "-", "@"):
                    safe_row.append("'" + v)
                else:
                    safe_row.append(v)
            else:
                safe_row.append(str(v))
        ws_data.append(safe_row)
    _autofit(ws_data, max_width=32)

    wb.save(str(output_path))
    return int(output_path.stat().st_size)
