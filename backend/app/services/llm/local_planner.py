"""Built-in deterministic tool-calling analytical planner (default when no API key is set).

Strict honesty contract:
- Emits run_sql / run_python / request_clarification tool calls
- NEVER fabricates numbers; every answer comes from real sandbox execution
- Parses numeric thresholds, date bounds, year filters, and categorical equality filters into SQL WHERE clauses
- If ANY filter, date, threshold, or question intent cannot be faithfully translated,
  it explicitly says it cannot answer reliably rather than silently answering a different question
"""

from __future__ import annotations

import re
from typing import Any

from app.services.llm.base import LLMProvider, LLMResponse, ToolCall


def _q(col: str) -> str:
    return '"' + col.replace('"', '""') + '"'


def _sql_str(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


_UNHANDLED_CONSTRAINT_RE = re.compile(
    r"(>=|<=|!=|<>|>|<|"
    r"\b(?:where|excluding|except|without|unless|neither|greater\s+than|less\s+than|"
    r"more\s+than|fewer\s+than|at\s+least|at\s+most|above|below|over|under|exceeds?|"
    r"between|after|before|since|until|during|only\s+for|excluding)\b|"
    r"\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)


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
            if re.search(rf"\b{re.escape(name_lower)}\b", q_lower) or (
                raw_lower and re.search(rf"\b{re.escape(raw_lower)}\b", q_lower)
            ):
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

    def _pick_dimension_for_grouping(
        self, question: str, schema: list[dict[str, Any]], filtered_cols: set[str]
    ) -> dict[str, Any] | None:
        """Pick categorical column explicitly targeted by 'by <col>' or 'per <col>' (not filter columns)."""
        ql = question.lower()
        cat_cols = self._by_type(schema, "categorical", "boolean")
        m_group = re.search(r"\b(?:by|per|each|across)\s+([a-z0-9_]+)", ql)
        if m_group:
            target = m_group.group(1)
            for col in cat_cols:
                if target == col["name"].lower() or target in col["name"].lower().split("_"):
                    return col
        for col in cat_cols:
            if col["name"] in filtered_cols:
                continue
            if re.search(rf"\b{re.escape(col['name'].lower())}\b", ql):
                return col
        return None

    def _extract_top_n(self, question: str, default: int = 15) -> int:
        m = re.search(r"\b(?:top|bottom|first|last|best|worst)\s+(\d{1,3})\b", question.lower())
        if m:
            return max(1, min(100, int(m.group(1))))
        return default

    def _extract_filters(
        self, question: str, schema: list[dict[str, Any]]
    ) -> tuple[list[str], set[str], list[str], str]:
        """Extract exact SQL WHERE predicates and track any unparsed constraints.

        Returns:
            (sql_predicates, filtered_column_names, unparsed_reasons, remaining_unconsumed_text)
        """
        predicates: list[str] = []
        filtered_cols: set[str] = set()
        unparsed: list[str] = []
        remaining = question

        def _consume(span_start: int, span_end: int) -> None:
            nonlocal remaining
            remaining = remaining[:span_start] + (" " * (span_end - span_start)) + remaining[span_end:]

        num_cols = self._by_type(schema, "numeric")
        dt_cols = self._by_type(schema, "datetime")
        cat_cols = self._by_type(schema, "categorical", "boolean")

        # 1. Date range: between/from YYYY-MM-DD and/to YYYY-MM-DD
        for m in list(
            re.finditer(
                r"\b(?:between|from)\s+(\d{4}-\d{2}-\d{2})\s+(?:and|to)\s+(\d{4}-\d{2}-\d{2})\b",
                remaining,
                re.IGNORECASE,
            )
        ):
            if not dt_cols:
                unparsed.append(f"Date filter '{m.group(0)}' requested, but no datetime column exists.")
                continue
            dt_col = dt_cols[0]["name"]
            d1, d2 = m.group(1), m.group(2)
            predicates.append(
                f"CAST({_q(dt_col)} AS TIMESTAMP) >= TIMESTAMP {_sql_str(d1)} "
                f"AND CAST({_q(dt_col)} AS TIMESTAMP) <= TIMESTAMP {_sql_str(d2 + ' 23:59:59')}"
            )
            filtered_cols.add(dt_col)
            _consume(m.start(), m.end())

        # 2. Single date bounds: after/since/before/until YYYY-MM-DD
        for m in list(
            re.finditer(
                r"\b(after|since|before|until)\s+(\d{4}-\d{2}-\d{2})\b",
                remaining,
                re.IGNORECASE,
            )
        ):
            if not dt_cols:
                unparsed.append(f"Date filter '{m.group(0)}' requested, but no datetime column exists.")
                continue
            dt_col = dt_cols[0]["name"]
            kw = m.group(1).lower()
            d = m.group(2)
            op = {"after": ">", "since": ">=", "before": "<", "until": "<="}[kw]
            predicates.append(f"CAST({_q(dt_col)} AS TIMESTAMP) {op} TIMESTAMP {_sql_str(d)}")
            filtered_cols.add(dt_col)
            _consume(m.start(), m.end())

        # 3. Year filter: in/during/for 2025
        for m in list(re.finditer(r"\b(?:in|during|for)\s+(19\d{2}|20\d{2})\b", remaining, re.IGNORECASE)):
            if not dt_cols:
                unparsed.append(f"Year filter '{m.group(0)}' requested, but no datetime column exists.")
                continue
            dt_col = dt_cols[0]["name"]
            year = int(m.group(1))
            predicates.append(f"EXTRACT(YEAR FROM CAST({_q(dt_col)} AS TIMESTAMP)) = {year}")
            filtered_cols.add(dt_col)
            _consume(m.start(), m.end())

        # 4. Numeric BETWEEN: <col> between A and B
        for col in num_cols:
            c_pat = re.escape(col["name"])
            for m in list(
                re.finditer(
                    rf"\b{c_pat}\s+between\s+(-?\d+(?:\.\d+)?)\s+and\s+(-?\d+(?:\.\d+)?)\b",
                    remaining,
                    re.IGNORECASE,
                )
            ):
                low, high = float(m.group(1)), float(m.group(2))
                predicates.append(f"CAST({_q(col['name'])} AS DOUBLE) BETWEEN {low} AND {high}")
                filtered_cols.add(col["name"])
                _consume(m.start(), m.end())

        # 5. Numeric symbol / word comparisons: <col> >= 20, <col> greater than 100, etc.
        op_phrase = (
            r"(>=|<=|!=|<>|>|<|=|"
            r"(?:is\s+)?(?:greater\s+than|more\s+than|over|above|exceeds?)|"
            r"(?:is\s+)?(?:at\s+least|no\s+less\s+than)|"
            r"(?:is\s+)?(?:less\s+than|fewer\s+than|under|below)|"
            r"(?:is\s+)?(?:at\s+most|no\s+more\s+than)|"
            r"(?:is|equals?))"
        )
        op_map = {
            ">=": ">=",
            "<=": "<=",
            "!=": "!=",
            "<>": "!=",
            ">": ">",
            "<": "<",
            "=": "=",
            "greater than": ">",
            "more than": ">",
            "over": ">",
            "above": ">",
            "exceed": ">",
            "exceeds": ">",
            "at least": ">=",
            "no less than": ">=",
            "less than": "<",
            "fewer than": "<",
            "under": "<",
            "below": "<",
            "at most": "<=",
            "no more than": "<=",
            "is": "=",
            "equal": "=",
            "equals": "=",
        }
        for col in num_cols:
            c_pat = re.escape(col["name"])
            for m in list(
                re.finditer(
                    rf"\b{c_pat}\s+{op_phrase}\s+(-?\d+(?:,\d{{3}})*(?:\.\d+)?)\b",
                    remaining,
                    re.IGNORECASE,
                )
            ):
                raw_op = re.sub(r"^is\s+", "", re.sub(r"\s+", " ", m.group(1).strip().lower()))
                sql_op = op_map.get(raw_op) or ("=" if m.group(1).strip().lower() == "is" else None)
                if not sql_op:
                    unparsed.append(m.group(0))
                    continue
                val = float(m.group(2).replace(",", ""))
                predicates.append(f"CAST({_q(col['name'])} AS DOUBLE) {sql_op} {val}")
                filtered_cols.add(col["name"])
                _consume(m.start(), m.end())

        # 6. Explicit categorical equality: <col> = 'North' / <col> is North / <col> equals "Software"
        for col in cat_cols:
            c_pat = re.escape(col["name"])
            for m in list(
                re.finditer(
                    rf"\b{c_pat}\s*(?:=|is|equals?)\s*(['\"])([^'\"]+)\1",
                    remaining,
                    re.IGNORECASE,
                )
            ):
                val = m.group(2).strip()
                predicates.append(f"LOWER(CAST({_q(col['name'])} AS VARCHAR)) = LOWER({_sql_str(val)})")
                filtered_cols.add(col["name"])
                _consume(m.start(), m.end())

        # 7. Implicit categorical value matching via sample_values (e.g., "revenue in North")
        for col in cat_cols:
            if col["name"] in filtered_cols:
                continue
            samples = [str(v).strip() for v in (col.get("sample_values") or []) if v is not None and len(str(v).strip()) >= 2]
            for sv in sorted(set(samples), key=len, reverse=True):
                if sv.lower() in {"true", "false", "null", "none", "all", "top", "sum", "avg"}:
                    continue
                m = re.search(
                    rf"\b(?:in|for|of|from|=)\s+{re.escape(sv)}\b",
                    remaining,
                    re.IGNORECASE,
                )
                if m:
                    predicates.append(f"LOWER(CAST({_q(col['name'])} AS VARCHAR)) = LOWER({_sql_str(sv)})")
                    filtered_cols.add(col["name"])
                    _consume(m.start(), m.end())
                    break

        # 8. Strip leading "where" only when we already parsed at least one real predicate
        if predicates:
            remaining = re.sub(r"\bwhere\b", " ", remaining, flags=re.IGNORECASE)

        # 9. Detect any leftover constraint keywords or ISO dates we could NOT parse faithfully
        # Allow "between <colA> and <colB>" when the question is explicitly asking for correlation
        check_text = remaining
        if re.search(r"\b(correlat\w*|relationships?)\b", question, re.IGNORECASE):
            check_text = re.sub(
                r"\bbetween\s+[a-z0-9_]+\s+and\s+[a-z0-9_]+\b",
                " ",
                check_text,
                flags=re.IGNORECASE,
            )
        for m in _UNHANDLED_CONSTRAINT_RE.finditer(check_text):
            token = m.group(0).strip()
            unparsed.append(f"Unparsed filter/constraint: '{token}'")

        return predicates, filtered_cols, unparsed, remaining

    def _cannot_answer(self, reason: str, schema: list[dict[str, Any]]) -> LLMResponse:
        num_cols = self._by_type(schema, "numeric")
        cat_cols = self._by_type(schema, "categorical", "boolean")
        suggestions: list[str] = []
        if num_cols and cat_cols:
            suggestions.append(f"Total {num_cols[0]['name']} by {cat_cols[0]['name']}")
        if num_cols:
            suggestions.append(f"Average {num_cols[0]['name']} where {num_cols[0]['name']} > 0")
        suggestions.append("How many rows are in this dataset?")
        return LLMResponse(
            provider=self.name,
            tool_calls=[
                ToolCall(
                    name="request_clarification",
                    arguments={
                        "question": (
                            f"I cannot reliably answer this question with the built-in local planner: {reason} "
                            "To avoid giving you an answer to a different question, please rephrase using exact column names "
                            "or configure an external LLM provider (openai, anthropic, or ollama)."
                        ),
                        "options": suggestions[:4],
                    },
                )
            ],
        )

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

        if feedback:
            return self._cannot_answer(
                f"the previous query failed execution ({feedback[:180]}).", schema
            )

        # Parse filters / dates / thresholds FIRST so we NEVER drop them
        predicates, filtered_cols, unparsed_constraints, _remaining = self._extract_filters(q, schema)
        if unparsed_constraints:
            return self._cannot_answer(unparsed_constraints[0], schema)

        where_sql = f" WHERE {' AND '.join(predicates)}" if predicates else ""
        and_sql = f" AND {' AND '.join(predicates)}" if predicates else ""

        matched = self._find_columns(q, schema)
        numeric_cols = self._by_type(schema, "numeric")
        cat_cols = self._by_type(schema, "categorical", "boolean")
        dt_cols = self._by_type(schema, "datetime")

        # 1. Ambiguous vague questions -> request clarification
        ambiguous_triggers = (
            re.fullmatch(
                r"\s*(show|give|tell|get|analyze|check|what about|insights?)\s+"
                r"(?:(?:me|the|a|an|top|best|worst|data|ones|items|records|results|numbers|average|avg|sum|total|trend|chart|it|this|that|some|stuff|summary)\s*){0,4}[?.!]*\s*",
                ql,
            )
            is not None
        )
        if ambiguous_triggers and not matched and not predicates and not any(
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
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="request_clarification",
                        arguments={
                            "question": (
                                "Your question is a bit broad. Which specific metric or breakdown would you like me to calculate?"
                            ),
                            "options": (options or ["How many rows are in this dataset?"])[:4],
                        },
                    )
                ],
            )

        # 2. Ambiguous metric-only ask when multiple numeric columns exist
        non_filter_matched = [c for c in matched if c["name"] not in filtered_cols]
        if (
            re.search(r"\b(average|avg|mean|sum|total|median|min|max|minimum|maximum)\b", ql)
            and self._pick_primary_metric(q, non_filter_matched, numeric_cols) is None
            and len(numeric_cols) > 1
            and "row" not in ql
            and "all" not in ql
        ):
            agg_word = re.search(r"\b(average|avg|mean|sum|total|median|min|max|minimum|maximum)\b", ql).group(1)
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="request_clarification",
                        arguments={
                            "question": f"Which numeric column should I compute the {agg_word} for?",
                            "options": [f"{agg_word.title()} of {c['name']}" for c in numeric_cols[:4]],
                        },
                    )
                ],
            )

        # 3. Row count (with filters applied!)
        if re.search(r"\b(how many rows|row count|total rows|number of records|dataset size|how many orders|how many records)\b", ql):
            sql = f"SELECT COUNT(*) AS total_rows, {len(schema)} AS total_columns FROM data{where_sql}"
            return LLMResponse(
                provider=self.name,
                tool_calls=[ToolCall(name="run_sql", arguments={"plan": "Count matching rows in dataset.", "sql": sql})],
            )

        # 4. Missing / null counts
        if re.search(r"\b(missing|null|empty|na\b)\b", ql):
            parts = [
                f"SUM(CASE WHEN {_q(c['name'])} IS NULL THEN 1 ELSE 0 END) AS {_q(c['name'] + '_nulls')}"
                for c in schema[:25]
            ]
            sql = "SELECT COUNT(*) AS total_rows, " + ", ".join(parts) + f" FROM data{where_sql}"
            return LLMResponse(
                provider=self.name,
                tool_calls=[ToolCall(name="run_sql", arguments={"plan": "Count missing (NULL) values per column.", "sql": sql})],
            )

        # 5. Correlation (rejects if filters requested because Python snippet here is unfiltered unless applied)
        if re.search(r"\b(correlat\w*|relationships?|depend\w*|associated)\b", ql) and len(numeric_cols) >= 2:
            if predicates:
                return self._cannot_answer("filtered correlations require an external LLM provider.", schema)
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
                        arguments={"plan": f"Compute Pearson correlation across {', '.join(target_cols)}.", "code": py_code},
                    )
                ],
            )

        # 6. Summary / overview (only when no specific filters/columns)
        if re.search(r"\b(summary|overview|describe|profile|statistics|stats)\b", ql) and not matched and not predicates:
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="run_sql",
                        arguments={"plan": "Compute descriptive summary statistics via DuckDB SUMMARIZE.", "sql": "SUMMARIZE SELECT * FROM data"},
                    )
                ],
            )

        # 7. Trend / over time (with filters applied!)
        if re.search(r"\b(trend|over time|monthly|daily|yearly|quarterly|weekly|growth|timeline)\b", ql) and dt_cols:
            dt_col = next((c for c in matched if c.get("inferred_type") == "datetime"), dt_cols[0])
            metric = self._pick_primary_metric(q, non_filter_matched, numeric_cols) or (numeric_cols[0] if numeric_cols else None)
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
                    f"FROM data WHERE {_q(dt_col['name'])} IS NOT NULL{and_sql} "
                    f"GROUP BY 1 ORDER BY 1 ASC"
                )
            else:
                sql = (
                    f"SELECT DATE_TRUNC('{grain}', CAST({_q(dt_col['name'])} AS TIMESTAMP)) AS period, "
                    f"COUNT(*) AS record_count "
                    f"FROM data WHERE {_q(dt_col['name'])} IS NOT NULL{and_sql} "
                    f"GROUP BY 1 ORDER BY 1 ASC"
                )
            return LLMResponse(
                provider=self.name,
                tool_calls=[ToolCall(name="run_sql", arguments={"plan": f"Compute {grain}ly trend with applied filters.", "sql": sql})],
            )

        # 8. Outlier / anomaly detection
        if re.search(r"\b(outliers?|anomal\w*|unusual|spikes?|extremes?)\b", ql) and numeric_cols:
            if predicates:
                return self._cannot_answer("filtered anomaly detection requires an external LLM provider.", schema)
            metric = self._pick_primary_metric(q, non_filter_matched, numeric_cols) or numeric_cols[0]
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
                tool_calls=[ToolCall(name="run_python", arguments={"plan": f"Detect IQR outliers in '{col_name}'.", "code": py_code})],
            )

        # 9. Grouped breakdown / top-N / bottom-N (only when metric & grouping match question!)
        metric = self._pick_primary_metric(q, non_filter_matched, numeric_cols)
        group_dim = self._pick_dimension_for_grouping(q, schema, filtered_cols)

        agg_fn, agg_label = "SUM", "total"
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

        if group_dim is not None:
            eff_metric = metric or (numeric_cols[0] if numeric_cols and agg_fn != "COUNT" else None)
            if eff_metric and agg_fn != "COUNT":
                sql = (
                    f"SELECT {_q(group_dim['name'])}, "
                    f"ROUND({agg_fn}(CAST({_q(eff_metric['name'])} AS DOUBLE)), 2) AS {agg_label}_{eff_metric['name']}, "
                    f"COUNT(*) AS record_count "
                    f"FROM data{where_sql} GROUP BY 1 ORDER BY 2 {order_dir} NULLS LAST LIMIT {top_n}"
                )
            else:
                sql = (
                    f"SELECT {_q(group_dim['name'])}, COUNT(*) AS record_count "
                    f"FROM data{where_sql} GROUP BY 1 ORDER BY 2 {order_dir} LIMIT {top_n}"
                )
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="run_sql",
                        arguments={"plan": f"Group by '{group_dim['name']}' with applied filters.", "sql": sql},
                    )
                ],
            )

        # 10. Filtered or single-metric aggregate query
        if metric and (
            predicates
            or re.search(r"\b(total|sum|average|avg|mean|median|min|max|highest|lowest|what is)\b", ql)
        ):
            sql = (
                f"SELECT ROUND(SUM(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS total_{metric['name']}, "
                f"ROUND(AVG(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS avg_{metric['name']}, "
                f"ROUND(MEDIAN(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS median_{metric['name']}, "
                f"ROUND(MIN(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS min_{metric['name']}, "
                f"ROUND(MAX(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS max_{metric['name']}, "
                f"COUNT(*) AS matching_rows "
                f"FROM data{where_sql}"
            )
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="run_sql",
                        arguments={"plan": f"Compute exact aggregate statistics for '{metric['name']}' with filters.", "sql": sql},
                    )
                ],
            )

        # 11. Filtered row listing ("show rows where ...")
        if predicates:
            sql = f"SELECT * FROM data{where_sql} LIMIT {top_n}"
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(name="run_sql", arguments={"plan": "Return rows matching exact filters.", "sql": sql})
                ],
            )

        # NEVER silently answer a different question!
        return self._cannot_answer(
            "I could not map your request to an exact column, metric, or filter.", schema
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
            highlights = ", ".join(f"**{col}**: `{rows[0].get(col)}`" for col in columns)
            lines.append(f"Based on the executed {code_language.upper()} query: {highlights}.")
        else:
            lines.append(
                f"Executed {code_language.upper()} and returned **{row_count:,} row(s)** across {len(columns)} column(s)."
            )
            top_row = rows[0]
            top_desc = ", ".join(f"{c} = `{top_row.get(c)}`" for c in columns[:4])
            lines.append(f"Top result: {top_desc}.")
            if len(rows) > 1 and len(columns) >= 2:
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
