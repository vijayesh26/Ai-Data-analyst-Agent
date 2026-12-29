"""Built-in deterministic tool-calling analytical planner (default when no API key is set).

Uses the exact same tool-calling contract as external LLMs:
- Emits run_sql / run_python / request_clarification tool calls
- NEVER fabricates numbers; every answer is generated from real sandbox execution
- Detects ambiguous questions and asks the user to clarify with clickable options
"""

from __future__ import annotations

import re
from typing import Any

from app.services.llm.base import LLMProvider, LLMResponse, ToolCall


def _q(col: str) -> str:
    return '"' + col.replace('"', '""') + '"'


class LocalAnalyticalPlanner(LLMProvider):
    name = "local"

    def _find_columns(self, question: str, schema: list[dict[str, Any]]) -> list[dict[str, Any]]:
        q_lower = question.lower()
        q_tokens = set(re.findall(r"[a-z0-9_]+", q_lower))
        matched: list[dict[str, Any]] = []
        for col in schema:
            name = col["name"]
            name_lower = name.lower()
            raw_lower = str(col.get("raw_name", "")).lower()
            parts = [p for p in name_lower.split("_") if len(p) > 2]
            if name_lower in q_lower or (raw_lower and raw_lower in q_lower):
                matched.append(col)
            elif any(p in q_tokens for p in parts):
                matched.append(col)
        return matched

    def _by_type(self, schema: list[dict[str, Any]], *types: str) -> list[dict[str, Any]]:
        tset = set(types)
        return [c for c in schema if c.get("inferred_type") in tset]

    def _pick_primary_metric(
        self, question: str, matched: list[dict[str, Any]], numeric_cols: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        m_num = [c for c in matched if c.get("inferred_type") == "numeric"]
        if m_num:
            return m_num[0]
        # Prefer common business metrics if mentioned indirectly
        q = question.lower()
        hints = [
            ("revenue", ("revenue", "sales", "amount", "income", "gmv")),
            ("sales", ("sales", "revenue", "amount", "total")),
            ("profit", ("profit", "margin", "net")),
            ("cost", ("cost", "expense", "spend")),
            ("price", ("price", "rate", "arpu")),
            ("quantity", ("quantity", "qty", "units", "volume")),
            ("customer", ("customer", "user", "count")),
        ]
        for kw, candidates in hints:
            if kw in q:
                for col in numeric_cols:
                    if any(cand in col["name"].lower() for cand in candidates):
                        return col
        return None

    def _pick_primary_dimension(
        self, matched: list[dict[str, Any]], cat_cols: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        m_cat = [c for c in matched if c.get("inferred_type") in ("categorical", "boolean")]
        if m_cat:
            return m_cat[0]
        return None

    def _extract_top_n(self, question: str, default: int = 10) -> int:
        m = re.search(r"\b(?:top|bottom|first|last|best|worst)\s+(\d{1,3})\b", question.lower())
        if m:
            return max(1, min(100, int(m.group(1))))
        return default

    def generate_with_tools(
        self,
        *,
        question: str,
        schema: list[dict[str, Any]],
        history: list[dict[str, str]],
        feedback: str | None = None,
    ) -> LLMResponse:
        q = question.strip()
        ql = q.lower()

        if not schema:
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="request_clarification",
                        arguments={
                            "question": "This dataset has no detectable columns. Please verify the file and try again.",
                            "options": ["Re-upload dataset"],
                        },
                    )
                ],
            )

        matched = self._find_columns(q, schema)
        numeric_cols = self._by_type(schema, "numeric")
        cat_cols = self._by_type(schema, "categorical", "boolean")
        dt_cols = self._by_type(schema, "datetime")

        # Handle retry feedback cleanly with safe fallback query
        if feedback:
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="run_sql",
                        arguments={
                            "plan": "Previous attempt returned an error; falling back to verified dataset summary query.",
                            "sql": "SELECT * FROM data LIMIT 20",
                        },
                    )
                ],
            )

        # 1. Ambiguous questions → request clarification
        ambiguous_triggers = (
            re.fullmatch(
                r"\s*(show|give|tell|get|analyze|check|what about|insights?)\s+"
                r"(?:(?:me|the|a|an|top|best|worst|data|ones|items|records|results|numbers|average|avg|sum|total|trend|chart|it|this|that|some|stuff|summary)\s*){0,4}[?.!]*\s*",
                ql,
            )
            is not None
        )
        if ambiguous_triggers and not matched and not any(
            k in ql for k in ("summary", "overview", "describe", "row", "count", "how many", "schema", "column", "missing", "null", "correlation")
        ):
            options: list[str] = []
            if numeric_cols and cat_cols:
                options.append(f"Top {cat_cols[0]['name']} by total {numeric_cols[0]['name']}")
            if numeric_cols and dt_cols:
                options.append(f"Monthly trend of {numeric_cols[0]['name']} over {dt_cols[0]['name']}")
            if numeric_cols:
                options.append("Summary statistics for all numeric columns")
            if len(numeric_cols) >= 2:
                options.append(f"Correlation between {numeric_cols[0]['name']} and {numeric_cols[1]['name']}")
            if not options:
                options = ["How many rows are in this dataset?", "Show the first 20 rows"]
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="request_clarification",
                        arguments={
                            "question": (
                                "Your question is a bit broad. Which specific metric or breakdown would you like me to calculate?"
                            ),
                            "options": options[:4],
                        },
                    )
                ],
            )

        # 2. Ambiguous metric-only ask ("what is the average?" / "what is the total?") when multiple numeric cols exist
        if (
            re.search(r"\b(average|avg|mean|sum|total|median|min|max|minimum|maximum)\b", ql)
            and self._pick_primary_metric(q, matched, numeric_cols) is None
            and len(numeric_cols) > 1
            and "row" not in ql
            and "all" not in ql
        ):
            agg_word = re.search(r"\b(average|avg|mean|sum|total|median|min|max|minimum|maximum)\b", ql).group(1)
            options = [f"{agg_word.title()} of {c['name']}" for c in numeric_cols[:4]]
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="request_clarification",
                        arguments={
                            "question": f"Which numeric column should I compute the {agg_word} for?",
                            "options": options,
                        },
                    )
                ],
            )

        # 3. Row count / schema / overview / summary
        if re.search(r"\b(how many rows|row count|total rows|number of records|dataset size)\b", ql):
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="run_sql",
                        arguments={
                            "plan": "Count total rows and distinct column count in the dataset.",
                            "sql": f"SELECT COUNT(*) AS total_rows, {len(schema)} AS total_columns FROM data",
                        },
                    )
                ],
            )

        if re.search(r"\b(missing|null|empty|na\b)\b", ql):
            parts = [
                f"SUM(CASE WHEN {_q(c['name'])} IS NULL THEN 1 ELSE 0 END) AS {_q(c['name'] + '_nulls')}"
                for c in schema[:25]
            ]
            sql = "SELECT COUNT(*) AS total_rows, " + ", ".join(parts) + " FROM data"
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="run_sql",
                        arguments={"plan": "Count missing (NULL) values per column.", "sql": sql},
                    )
                ],
            )

        if re.search(r"\b(correlat\w*|relationships?|depend\w*|associated)\b", ql) and len(numeric_cols) >= 2:
            m_nums = [c for c in matched if c.get("inferred_type") == "numeric"]
            target_cols = [c["name"] for c in (m_nums if len(m_nums) >= 2 else numeric_cols[:10])]
            py_code = (
                f"cols = {target_cols!r}\n"
                "num_df = df[cols].apply(pd.to_numeric, errors='coerce')\n"
                "corr = num_df.corr().round(4)\n"
                "pairs = []\n"
                "for i in range(len(cols)):\n"
                "    for j in range(i + 1, len(cols)):\n"
                "        val = corr.iloc[i, j]\n"
                "        if pd.notna(val):\n"
                "            pairs.append({'column_a': cols[i], 'column_b': cols[j], 'pearson_r': round(float(val), 4), 'abs_r': round(abs(float(val)), 4)})\n"
                "result = pd.DataFrame(pairs).sort_values('abs_r', ascending=False).reset_index(drop=True)\n"
                "summary = f'Computed Pearson correlations across {len(cols)} numeric columns.'\n"
            )
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="run_python",
                        arguments={
                            "plan": f"Compute Pearson correlation matrix across {', '.join(target_cols)}.",
                            "code": py_code,
                        },
                    )
                ],
            )

        if re.search(r"\b(summary|overview|describe|profile|statistics|stats)\b", ql) and not matched:
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="run_sql",
                        arguments={
                            "plan": "Compute descriptive summary statistics across all columns via DuckDB SUMMARIZE.",
                            "sql": "SUMMARIZE SELECT * FROM data",
                        },
                    )
                ],
            )

        # 4. Trend / over time query
        if re.search(r"\b(trend|over time|monthly|daily|yearly|quarterly|weekly|growth|timeline)\b", ql) and dt_cols:
            dt_col = next((c for c in matched if c.get("inferred_type") == "datetime"), dt_cols[0])
            metric = self._pick_primary_metric(q, matched, numeric_cols) or (numeric_cols[0] if numeric_cols else None)
            grain = "month"
            if "daily" in ql or "by day" in ql:
                grain = "day"
            elif "weekly" in ql or "by week" in ql:
                grain = "week"
            elif "quarter" in ql:
                grain = "quarter"
            elif "year" in ql or "annual" in ql:
                grain = "year"

            if metric:
                sql = (
                    f"SELECT DATE_TRUNC('{grain}', CAST({_q(dt_col['name'])} AS TIMESTAMP)) AS period, "
                    f"ROUND(SUM(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS total_{metric['name']}, "
                    f"ROUND(AVG(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS avg_{metric['name']}, "
                    f"COUNT(*) AS record_count "
                    f"FROM data WHERE {_q(dt_col['name'])} IS NOT NULL "
                    f"GROUP BY 1 ORDER BY 1 ASC"
                )
                plan = f"Aggregate {metric['name']} by {grain} using {dt_col['name']} to measure the trend."
            else:
                sql = (
                    f"SELECT DATE_TRUNC('{grain}', CAST({_q(dt_col['name'])} AS TIMESTAMP)) AS period, "
                    f"COUNT(*) AS record_count "
                    f"FROM data WHERE {_q(dt_col['name'])} IS NOT NULL "
                    f"GROUP BY 1 ORDER BY 1 ASC"
                )
                plan = f"Count records by {grain} using {dt_col['name']}."
            return LLMResponse(
                provider=self.name,
                tool_calls=[ToolCall(name="run_sql", arguments={"plan": plan, "sql": sql})],
            )

        # 5. Outlier / anomaly detection request
        if re.search(r"\b(outliers?|anomal\w*|unusual|spikes?|extremes?)\b", ql) and numeric_cols:
            metric = self._pick_primary_metric(q, matched, numeric_cols) or numeric_cols[0]
            col_name = metric["name"]
            py_code = (
                f"s = pd.to_numeric(df[{col_name!r}], errors='coerce')\n"
                "q1, q3 = s.quantile(0.25), s.quantile(0.75)\n"
                "iqr = q3 - q1\n"
                "low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr\n"
                "mask = (s < low) | (s > high)\n"
                "outliers = df.loc[mask].copy()\n"
                "outliers['_iqr_bound'] = np.where(s.loc[mask] < low, 'below_lower', 'above_upper')\n"
                f"result = outliers.sort_values({col_name!r}, ascending=False).head(50)\n"
                f"summary = f'Found {{int(mask.sum())}} IQR outliers in {col_name} outside [{{low:.2f}}, {{high:.2f}}].'\n"
            )
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="run_python",
                        arguments={
                            "plan": f"Identify statistical IQR outliers in '{col_name}'.",
                            "code": py_code,
                        },
                    )
                ],
            )

        # 6. Grouped breakdown / top-N / bottom-N / compare by category
        metric = self._pick_primary_metric(q, matched, numeric_cols) or (numeric_cols[0] if numeric_cols else None)
        dim = self._pick_primary_dimension(matched, cat_cols)

        agg_fn = "SUM"
        agg_label = "total"
        if re.search(r"\b(average|avg|mean)\b", ql):
            agg_fn, agg_label = "AVG", "avg"
        elif re.search(r"\b(median)\b", ql):
            agg_fn, agg_label = "MEDIAN", "median"
        elif re.search(r"\b(max|maximum|highest|largest|peak)\b", ql):
            agg_fn, agg_label = "MAX", "max"
        elif re.search(r"\b(min|minimum|lowest|smallest)\b", ql):
            agg_fn, agg_label = "MIN", "min"
        elif re.search(r"\b(count|frequency|distribution|how many)\b", ql) and not re.search(
            r"\b(revenue|sales|profit|amount|total|sum)\b", ql
        ):
            agg_fn, agg_label = "COUNT", "count"

        order_dir = "ASC" if re.search(r"\b(bottom|worst|lowest|smallest|least|cheapest)\b", ql) else "DESC"
        top_n = self._extract_top_n(q, default=15)

        if dim or re.search(r"\b(by |per |each |top |bottom |compare|breakdown|group)\b", ql):
            chosen_dim = dim or (cat_cols[0] if cat_cols else None)
            if chosen_dim:
                if metric and agg_fn != "COUNT":
                    sql = (
                        f"SELECT {_q(chosen_dim['name'])}, "
                        f"ROUND({agg_fn}(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS {agg_label}_{metric['name']}, "
                        f"COUNT(*) AS record_count "
                        f"FROM data GROUP BY 1 ORDER BY 2 {order_dir} NULLS LAST LIMIT {top_n}"
                    )
                    plan = f"Group by '{chosen_dim['name']}' and compute {agg_fn}({metric['name']})."
                else:
                    sql = (
                        f"SELECT {_q(chosen_dim['name'])}, COUNT(*) AS record_count "
                        f"FROM data GROUP BY 1 ORDER BY 2 {order_dir} LIMIT {top_n}"
                    )
                    plan = f"Count records grouped by '{chosen_dim['name']}'."
                return LLMResponse(
                    provider=self.name,
                    tool_calls=[ToolCall(name="run_sql", arguments={"plan": plan, "sql": sql})],
                )

        # 7. Single-metric aggregate query
        if metric and re.search(r"\b(total|sum|average|avg|mean|median|min|max|highest|lowest|what is)\b", ql):
            sql = (
                f"SELECT ROUND(SUM(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS total_{metric['name']}, "
                f"ROUND(AVG(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS avg_{metric['name']}, "
                f"ROUND(MEDIAN(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS median_{metric['name']}, "
                f"ROUND(MIN(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS min_{metric['name']}, "
                f"ROUND(MAX(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS max_{metric['name']}, "
                f"COUNT({_q(metric['name'])}) AS non_null_count "
                f"FROM data"
            )
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="run_sql",
                        arguments={"plan": f"Compute exact aggregate statistics for '{metric['name']}'.", "sql": sql},
                    )
                ],
            )

        # 8. Default: safe descriptive query or sample rows
        if numeric_cols:
            col = numeric_cols[0]
            if cat_cols:
                d = cat_cols[0]
                sql = (
                    f"SELECT {_q(d['name'])}, "
                    f"ROUND(SUM(CAST({_q(col['name'])} AS DOUBLE)), 2) AS total_{col['name']}, "
                    f"COUNT(*) AS record_count "
                    f"FROM data GROUP BY 1 ORDER BY 2 DESC LIMIT 15"
                )
                return LLMResponse(
                    provider=self.name,
                    tool_calls=[
                        ToolCall(
                            name="run_sql",
                            arguments={
                                "plan": f"Show breakdown of '{col['name']}' by '{d['name']}' (ask with specific column names to refine).",
                                "sql": sql,
                            },
                        )
                    ],
                )
        return LLMResponse(
            provider=self.name,
            tool_calls=[
                ToolCall(
                    name="run_sql",
                    arguments={"plan": "Inspect summary statistics of the dataset.", "sql": "SUMMARIZE SELECT * FROM data"},
                )
            ],
        )

    def explain_result(
        self,
        *,
        question: str,
        code_language: str,
        executed_code: str,
        columns: list[str],
        rows: list[dict[str, Any]],
        row_count: int,
        truncated: bool,
        summary_text: str = "",
    ) -> str:
        if row_count == 0 or not rows:
            return (
                f"Executed {code_language.upper()} successfully, and it returned **0 rows**. "
                "Try broadening your filter or verifying the column values."
            )

        lines: list[str] = []
        if summary_text:
            lines.append(summary_text)

        if row_count == 1 and len(columns) <= 8:
            highlights = ", ".join(
                f"**{col}**: `{rows[0].get(col)}`" for col in columns
            )
            lines.append(f"Based on the executed {code_language.upper()} query: {highlights}.")
        else:
            lines.append(
                f"Executed {code_language.upper()} and returned **{row_count:,} row(s)** across {len(columns)} column(s)."
            )
            preview_cols = columns[:4]
            top_row = rows[0]
            top_desc = ", ".join(f"{c} = `{top_row.get(c)}`" for c in preview_cols)
            lines.append(f"Top result: {top_desc}.")
            if len(rows) > 1 and len(columns) >= 2:
                # Mention range for second column if numeric
                val_col = columns[1]
                nums = [r.get(val_col) for r in rows if isinstance(r.get(val_col), (int, float))]
                if len(nums) >= 2:
                    lines.append(
                        f"For `{val_col}`, values span from `{min(nums):,.2f}` to `{max(nums):,.2f}` across the returned rows."
                    )

        if truncated:
            lines.append(
                f"_Note: Display was capped to the first {len(rows):,} of {row_count:,} total rows._"
            )
        lines.append(
            f"_Every figure above comes directly from the executed {code_language.upper()} code shown below._"
        )
        return "\n\n".join(lines)
