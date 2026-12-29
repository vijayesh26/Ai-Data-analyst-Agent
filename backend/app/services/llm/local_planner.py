"""Built-in deterministic tool-calling analytical planner (default when no API key is set).

Strict honesty contract:
- Emits run_sql / run_python / request_clarification tool calls
- NEVER fabricates numbers; every answer comes from real sandbox execution
- Supports:
  * Numeric thresholds (>, >=, <, <=, =, !=, between A and B) and OR numeric pairs
  * Date bounds (after, since, before, until, between/from..to, year YYYY)
  * Month filters (e.g. 'in May', 'in May 2025', 'in 2025-05', 'during Jan')
  * Relative 'last month' / 'latest month' / 'most recent month' (scoped to MAX(date) in dataset)
  * Categorical equality filters with TRIM() whitespace normalization & OR lists
  * Ranking queries across months or dimensions ("Which month had the lowest revenue?",
    "Which month had the highest revenue in Europe?",
    "Which region had the highest profit in March 2024?") — ALWAYS ranked by SUM(metric),
    never by a single order's MAX/MIN!
  * Percentage / share queries (grouped share by category OR filtered share of total rows)
- Post-condition validator: if ANY time phrase or ranking word is NOT applied in the generated
  SQL, it refuses honestly instead of answering a different question.
"""

from __future__ import annotations

import re
from typing import Any

from app.services.llm.base import LLMProvider, LLMResponse, ToolCall


def _q(col: str) -> str:
    return '"' + col.replace('"', '""') + '"'


def _sql_str(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


_MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_MONTH_PATTERN = "|".join(sorted(_MONTH_MAP.keys(), key=len, reverse=True))

_UNSUPPORTED_RELATIVE_TIME_RE = re.compile(
    r"\b(yesterday|today|tomorrow|this\s+month|this\s+week|this\s+year|this\s+quarter|"
    r"last\s+week|last\s+year|last\s+quarter|previous\s+week|previous\s+year|previous\s+quarter|"
    r"next\s+month|next\s+week|next\s+year|ytd|mtd|qtd|past\s+\d+|last\s+\d+|ago)\b",
    re.IGNORECASE,
)

_RANKING_WORD_RE = re.compile(
    r"\b(lowest|highest|best|worst|top|bottom|peak|largest|smallest|least|most)\b",
    re.IGNORECASE,
)

_ALLOWED_RESIDUAL_TOKENS = {
    # Stop words & polite phrasing
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "to", "of", "in", "for", "on", "at",
    "by", "with", "from", "as", "and", "that", "this", "it", "its", "my", "our", "me", "us", "please",
    "can", "could", "would", "what", "which", "who", "how", "many", "much", "show", "give", "tell",
    "get", "list", "find", "calculate", "compute", "display", "return", "all", "each", "per", "across",
    "dataset", "data", "table", "file", "records", "record", "rows", "row", "entries", "entry", "orders",
    "order", "items", "item", "values", "value", "numbers", "number", "column", "columns", "size",
    "had", "have", "has", "do", "does", "did", "there", "single",
    # Aggregation / analytic verbs & nouns handled by this planner
    "total", "sum", "average", "avg", "mean", "median", "min", "minimum", "max", "maximum", "count",
    "frequency", "distribution", "breakdown", "compare", "comparison", "top", "bottom", "best", "worst",
    "highest", "lowest", "largest", "smallest", "least", "peak", "first", "last", "latest", "recent",
    "most", "summary", "overview", "describe", "profile", "statistics", "stats", "missing", "null",
    "nulls", "empty", "na", "correlation", "correlations", "correlate", "correlated", "relationship",
    "relationships", "trend", "trends", "over", "time", "timeline", "growth", "month", "months",
    "monthly", "day", "daily", "week", "weekly", "quarter", "quarterly", "year", "years", "yearly",
    "annual", "outlier", "outliers", "anomaly", "anomalies", "unusual", "spike", "spikes", "extreme",
    "extremes", "percent", "percentage", "pct", "share", "proportion", "ratio", "rate", "part",
    "where", "both", "between",
}

_UNHANDLED_CONSTRAINT_RE = re.compile(
    r"(>=|<=|!=|<>|>|<|"
    r"\b(?:excluding|except|without|unless|neither|greater\s+than|less\s+than|"
    r"more\s+than|fewer\s+than|at\s+least|at\s+most|above|below|under|exceeds?|"
    r"after|before|since|until|during|only|not|or)\b|"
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
        ql = question.lower()
        cat_cols = self._by_type(schema, "categorical", "boolean")
        m_group = re.search(r"\b(?:by|per|each|across|which)\s+([a-z0-9_]+)", ql)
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

    def _cat_eq_sql(self, col_name: str, val: str) -> str:
        return f"TRIM(LOWER(CAST({_q(col_name)} AS VARCHAR))) = LOWER({_sql_str(val.strip())})"

    def _extract_filters(
        self, question: str, schema: list[dict[str, Any]]
    ) -> tuple[list[str], set[str], list[str], str, bool]:
        """Returns (predicates, filtered_cols, unparsed_reasons, remaining_text, wants_latest_month)."""
        predicates: list[str] = []
        filtered_cols: set[str] = set()
        unparsed: list[str] = []
        remaining = question
        wants_latest_month = False

        def _consume(start: int, end: int) -> None:
            nonlocal remaining
            remaining = remaining[:start] + (" " * (end - start)) + remaining[end:]

        num_cols = self._by_type(schema, "numeric")
        dt_cols = self._by_type(schema, "datetime")
        cat_cols = self._by_type(schema, "categorical", "boolean")

        # 0. Unsupported relative time phrases -> refuse honestly right away!
        m_unsup = _UNSUPPORTED_RELATIVE_TIME_RE.search(remaining)
        if m_unsup:
            unparsed.append(f"Relative time phrase '{m_unsup.group(0)}' is not supported by the local planner.")
            return predicates, filtered_cols, unparsed, remaining, wants_latest_month

        # 0b. Supported relative month: "last month" / "latest month" / "most recent month"
        m_latest = re.search(r"\b(?:last|latest|most\s+recent)\s+month\b", remaining, re.IGNORECASE)
        if m_latest:
            if not dt_cols:
                unparsed.append(f"Time phrase '{m_latest.group(0)}' requested, but no datetime column exists.")
                return predicates, filtered_cols, unparsed, remaining, wants_latest_month
            wants_latest_month = True
            filtered_cols.add(dt_cols[0]["name"])
            _consume(m_latest.start(), m_latest.end())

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

        # 2. YYYY-MM month filter
        for m in list(re.finditer(r"\b(?:in|for|during)\s+(\d{4})-(\d{2})\b", remaining, re.IGNORECASE)):
            if not dt_cols:
                unparsed.append(f"Month filter '{m.group(0)}' requested, but no datetime column exists.")
                continue
            dt_col = dt_cols[0]["name"]
            yr, mo = int(m.group(1)), int(m.group(2))
            if 1 <= mo <= 12:
                predicates.append(
                    f"(EXTRACT(YEAR FROM CAST({_q(dt_col)} AS TIMESTAMP)) = {yr} "
                    f"AND EXTRACT(MONTH FROM CAST({_q(dt_col)} AS TIMESTAMP)) = {mo})"
                )
                filtered_cols.add(dt_col)
                _consume(m.start(), m.end())

        # 3. Single date bounds: after/since/before/until YYYY-MM-DD
        for m in list(
            re.finditer(r"\b(after|since|before|until)\s+(\d{4}-\d{2}-\d{2})\b", remaining, re.IGNORECASE)
        ):
            if not dt_cols:
                unparsed.append(f"Date filter '{m.group(0)}' requested, but no datetime column exists.")
                continue
            dt_col = dt_cols[0]["name"]
            op = {"after": ">", "since": ">=", "before": "<", "until": "<="}[m.group(1).lower()]
            predicates.append(f"CAST({_q(dt_col)} AS TIMESTAMP) {op} TIMESTAMP {_sql_str(m.group(2))}")
            filtered_cols.add(dt_col)
            _consume(m.start(), m.end())

        # 4. Named month filter with optional year: "in March 2024", "in Jan or Feb"
        for m in list(
            re.finditer(
                rf"\b(?:in|for|during)\s+({_MONTH_PATTERN})(?:\s+(19\d{{2}}|20\d{{2}}))?"
                rf"(?:\s+or\s+({_MONTH_PATTERN})(?:\s+(19\d{{2}}|20\d{{2}}))?)?\b",
                remaining,
                re.IGNORECASE,
            )
        ):
            if not dt_cols:
                unparsed.append(f"Month filter '{m.group(0)}' requested, but no datetime column exists.")
                continue
            dt_col = dt_cols[0]["name"]
            m1_num = _MONTH_MAP[m.group(1).lower()]
            y1 = int(m.group(2)) if m.group(2) else None
            c1 = f"EXTRACT(MONTH FROM CAST({_q(dt_col)} AS TIMESTAMP)) = {m1_num}"
            if y1:
                c1 = f"({c1} AND EXTRACT(YEAR FROM CAST({_q(dt_col)} AS TIMESTAMP)) = {y1})"
            clauses = [c1]
            if m.group(3):
                m2_num = _MONTH_MAP[m.group(3).lower()]
                y2 = int(m.group(4)) if m.group(4) else y1
                c2 = f"EXTRACT(MONTH FROM CAST({_q(dt_col)} AS TIMESTAMP)) = {m2_num}"
                if y2:
                    c2 = f"({c2} AND EXTRACT(YEAR FROM CAST({_q(dt_col)} AS TIMESTAMP)) = {y2})"
                clauses.append(c2)
            predicates.append(clauses[0] if len(clauses) == 1 else f"({' OR '.join(clauses)})")
            filtered_cols.add(dt_col)
            _consume(m.start(), m.end())

        # 5. Year filter: in/during/for 2025
        for m in list(
            re.finditer(
                r"\b(?:in|during|for)\s+(19\d{2}|20\d{2})(?:\s+or\s+(19\d{2}|20\d{2}))?\b",
                remaining,
                re.IGNORECASE,
            )
        ):
            if not dt_cols:
                unparsed.append(f"Year filter '{m.group(0)}' requested, but no datetime column exists.")
                continue
            dt_col = dt_cols[0]["name"]
            if m.group(2):
                predicates.append(
                    f"(EXTRACT(YEAR FROM CAST({_q(dt_col)} AS TIMESTAMP)) = {int(m.group(1))} "
                    f"OR EXTRACT(YEAR FROM CAST({_q(dt_col)} AS TIMESTAMP)) = {int(m.group(2))})"
                )
            else:
                predicates.append(f"EXTRACT(YEAR FROM CAST({_q(dt_col)} AS TIMESTAMP)) = {int(m.group(1))}")
            filtered_cols.add(dt_col)
            _consume(m.start(), m.end())

        # 6. Numeric BETWEEN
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

        # 7. Numeric comparisons (OR pairs first)
        op_phrase = (
            r"(>=|<=|!=|<>|>|<|=|"
            r"(?:is\s+)?(?:greater\s+than|more\s+than|over|above|exceeds?)|"
            r"(?:is\s+)?(?:at\s+least|no\s+less\s+than)|"
            r"(?:is\s+)?(?:less\s+than|fewer\s+than|under|below)|"
            r"(?:is\s+)?(?:at\s+most|no\s+more\s+than)|"
            r"(?:is|equals?))"
        )
        op_map = {
            ">=": ">=", "<=": "<=", "!=": "!=", "<>": "!=", ">": ">", "<": "<", "=": "=",
            "greater than": ">", "more than": ">", "over": ">", "above": ">", "exceed": ">", "exceeds": ">",
            "at least": ">=", "no less than": ">=",
            "less than": "<", "fewer than": "<", "under": "<", "below": "<",
            "at most": "<=", "no more than": "<=",
            "is": "=", "equal": "=", "equals": "=",
        }

        def _parse_op(raw: str) -> str | None:
            norm = re.sub(r"^is\s+", "", re.sub(r"\s+", " ", raw.strip().lower()))
            return op_map.get(norm) or ("=" if raw.strip().lower() == "is" else None)

        for col in num_cols:
            c_pat = re.escape(col["name"])
            for m in list(
                re.finditer(
                    rf"\b{c_pat}\s+{op_phrase}\s+(-?\d+(?:,\d{{3}})*(?:\.\d+)?)\s+or\s+"
                    rf"(?:{c_pat}\s+)?{op_phrase}\s+(-?\d+(?:,\d{{3}})*(?:\.\d+)?)\b",
                    remaining,
                    re.IGNORECASE,
                )
            ):
                op1, op2 = _parse_op(m.group(1)), _parse_op(m.group(3))
                if op1 and op2:
                    v1 = float(m.group(2).replace(",", ""))
                    v2 = float(m.group(4).replace(",", ""))
                    predicates.append(
                        f"(CAST({_q(col['name'])} AS DOUBLE) {op1} {v1} "
                        f"OR CAST({_q(col['name'])} AS DOUBLE) {op2} {v2})"
                    )
                    filtered_cols.add(col["name"])
                    _consume(m.start(), m.end())

        for col in num_cols:
            c_pat = re.escape(col["name"])
            for m in list(
                re.finditer(
                    rf"\b{c_pat}\s+{op_phrase}\s+(-?\d+(?:,\d{{3}})*(?:\.\d+)?)\b",
                    remaining,
                    re.IGNORECASE,
                )
            ):
                sql_op = _parse_op(m.group(1))
                if not sql_op:
                    unparsed.append(m.group(0))
                    continue
                val = float(m.group(2).replace(",", ""))
                predicates.append(f"CAST({_q(col['name'])} AS DOUBLE) {sql_op} {val}")
                filtered_cols.add(col["name"])
                _consume(m.start(), m.end())

        # 8. Quoted categorical equality & OR lists
        for col in cat_cols:
            c_pat = re.escape(col["name"])
            for m in list(
                re.finditer(
                    rf"\b{c_pat}\s*(?:=|is|equals?)\s*(['\"])([^'\"]+)\1"
                    rf"(?:\s+or\s+(?:{c_pat}\s*(?:=|is|equals?)\s*)?(['\"])([^'\"]+)\3)+",
                    remaining,
                    re.IGNORECASE,
                )
            ):
                vals = list(re.findall(r"['\"]([^'\"]+)['\"]", m.group(0)))
                predicates.append(f"({' OR '.join(self._cat_eq_sql(col['name'], v) for v in vals)})")
                filtered_cols.add(col["name"])
                _consume(m.start(), m.end())
            for m in list(
                re.finditer(
                    rf"\b{c_pat}\s*(?:=|is|equals?)\s*(['\"])([^'\"]+)\1",
                    remaining,
                    re.IGNORECASE,
                )
            ):
                predicates.append(self._cat_eq_sql(col["name"], m.group(2)))
                filtered_cols.add(col["name"])
                _consume(m.start(), m.end())

        # 9. Implicit categorical value matching (with optional OR list)
        for col in cat_cols:
            if col["name"] in filtered_cols:
                continue
            samples = [
                str(v).strip()
                for v in (col.get("sample_values") or [])
                if v is not None and len(str(v).strip()) >= 2
            ]
            samples = [
                sv for sv in sorted(set(samples), key=len, reverse=True)
                if sv.lower() not in {"true", "false", "null", "none", "all", "top", "sum", "avg", "row", "rows"}
            ]
            if not samples:
                continue
            val_pat = "|".join(re.escape(s) for s in samples)
            m_or = re.search(
                rf"\b(?:in|for|of|from|=|is)\s+({val_pat})(?:\s+or\s+({val_pat}))+\b",
                remaining,
                re.IGNORECASE,
            )
            if m_or:
                matched_vals = list(re.findall(rf"\b({val_pat})\b", m_or.group(0), re.IGNORECASE))
                if matched_vals:
                    predicates.append(
                        f"({' OR '.join(self._cat_eq_sql(col['name'], v) for v in dict.fromkeys(matched_vals))})"
                    )
                    filtered_cols.add(col["name"])
                    _consume(m_or.start(), m_or.end())
                    continue
            m_single = re.search(rf"\b(?:in|for|of|from|=|is)\s+({val_pat})\b", remaining, re.IGNORECASE)
            if m_single:
                predicates.append(self._cat_eq_sql(col["name"], m_single.group(1)))
                filtered_cols.add(col["name"])
                _consume(m_single.start(), m_single.end())

        check_text = remaining
        if re.search(r"\b(correlat\w*|relationships?)\b", question, re.IGNORECASE):
            check_text = re.sub(
                r"\bbetween\s+[a-z0-9_]+\s+and\s+[a-z0-9_]+\b", " ", check_text, flags=re.IGNORECASE
            )
        if predicates:
            check_text = re.sub(r"\bwhere\b", " ", check_text, flags=re.IGNORECASE)

        for m in _UNHANDLED_CONSTRAINT_RE.finditer(check_text):
            unparsed.append(f"Unparsed filter/constraint: '{m.group(0).strip()}'")

        return predicates, filtered_cols, unparsed, check_text, wants_latest_month

    def _find_unknown_tokens(self, residual_text: str, schema: list[dict[str, Any]]) -> list[str]:
        known_words = set(_ALLOWED_RESIDUAL_TOKENS)
        for col in schema:
            name = col["name"].lower()
            known_words.add(name)
            known_words.update(p for p in name.split("_") if p)
            raw = str(col.get("raw_name", "")).lower()
            known_words.update(re.findall(r"[a-z0-9_]+", raw))
        tokens = re.findall(r"[a-zA-Z_][a-zA-Z0-9_]*", residual_text.lower())
        return list(dict.fromkeys(tok for tok in tokens if tok not in known_words and len(tok) >= 2))

    def _verify_sql_honors_intent(
        self,
        question: str,
        sql: str,
        *,
        wants_latest_month: bool,
        predicates: list[str],
    ) -> str | None:
        """Post-condition guard: if ANY time phrase or ranking word is NOT applied in SQL, refuse!"""
        sql_up = sql.upper()
        ql = question.lower()

        if wants_latest_month and "LATEST_MONTH" not in sql_up:
            return "time phrase 'last/latest month' was not applied in the SQL query."

        if predicates and "WHERE" not in sql_up:
            return "filter condition was not applied in the SQL query."

        if re.search(rf"\b({_MONTH_PATTERN})\b", ql) and "EXTRACT(MONTH" not in sql_up:
            return "month filter in question was not applied in the SQL query."

        if re.search(r"\b(19\d{2}|20\d{2})\b", ql) and "EXTRACT(YEAR" not in sql_up and "TIMESTAMP" not in sql_up:
            return "year filter in question was not applied in the SQL query."

        # Ranking check (ignore "most recent" which is handled by latest_month)
        q_rank = re.sub(r"\bmost\s+recent\b", "", ql)
        if _RANKING_WORD_RE.search(q_rank) and "ORDER BY" not in sql_up:
            return "ranking word in question was not applied in the SQL query."

        # Grouping check: if user asked "by/per/across/each <col>", SQL MUST GROUP BY that column!
        m_grp = re.search(r"\b(?:by|per|across|each)\s+([a-z0-9_]+)\b", ql)
        if m_grp:
            grp_tok = m_grp.group(1)
            if grp_tok not in {"day", "week", "month", "quarter", "year", "order", "row", "record"}:
                if "GROUP BY" not in sql_up or grp_tok.upper() not in sql_up:
                    return f"grouping 'by {grp_tok}' was not applied in the SQL query."

        # Percentage check
        if re.search(r"\b(percent|percentage|pct|share|proportion)\b", ql) and "PCT_SHARE" not in sql_up:
            return "percentage calculation was not applied in the SQL query."

        return None

    def _cannot_answer(self, reason: str, schema: list[dict[str, Any]]) -> LLMResponse:
        num_cols = self._by_type(schema, "numeric")
        cat_cols = self._by_type(schema, "categorical", "boolean")
        suggestions: list[str] = []
        if num_cols and cat_cols:
            suggestions.append(f"Total {num_cols[0]['name']} by {cat_cols[0]['name']}")
            suggestions.append(f"Percentage of {num_cols[0]['name']} by {cat_cols[0]['name']}")
        if num_cols:
            suggestions.append(f"Which month had the lowest {num_cols[0]['name']}?")
        suggestions.append("How many rows are in this dataset?")
        return LLMResponse(
            provider=self.name,
            tool_calls=[
                ToolCall(
                    name="request_clarification",
                    arguments={
                        "question": (
                            f"I cannot reliably answer this question with the built-in local planner: {reason} "
                            "To avoid silently answering a different question, please rephrase using exact column names "
                            "or configure an external LLM provider (openai, anthropic, or ollama)."
                        ),
                        "options": suggestions[:4],
                    },
                )
            ],
        )

    def _sql_response(
        self,
        question: str,
        schema: list[dict[str, Any]],
        plan: str,
        sql: str,
        *,
        wants_latest_month: bool,
        predicates: list[str],
    ) -> LLMResponse:
        violation = self._verify_sql_honors_intent(
            question, sql, wants_latest_month=wants_latest_month, predicates=predicates
        )
        if violation:
            return self._cannot_answer(violation, schema)
        return LLMResponse(
            provider=self.name,
            tool_calls=[ToolCall(name="run_sql", arguments={"plan": plan, "sql": sql})],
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
            return self._cannot_answer(f"the previous query failed execution ({feedback[:180]}).", schema)

        predicates, filtered_cols, unparsed_constraints, residual_text, wants_latest_month = (
            self._extract_filters(q, schema)
        )
        if unparsed_constraints:
            return self._cannot_answer(unparsed_constraints[0], schema)

        unknown_tokens = self._find_unknown_tokens(residual_text, schema)
        if unknown_tokens:
            return self._cannot_answer(f"unrecognized term(s): {', '.join(unknown_tokens[:5])}.", schema)

        where_sql = f" WHERE {' AND '.join(predicates)}" if predicates else ""
        and_sql = f" AND {' AND '.join(predicates)}" if predicates else ""

        matched = self._find_columns(q, schema)
        numeric_cols = self._by_type(schema, "numeric")
        cat_cols = self._by_type(schema, "categorical", "boolean")
        dt_cols = self._by_type(schema, "datetime")
        non_filter_matched = [c for c in matched if c["name"] not in filtered_cols]

        # 1. Vague ambiguous questions -> clarify
        ambiguous_triggers = (
            re.fullmatch(
                r"\s*(show|give|tell|get|analyze|check|what about|insights?)\s+"
                r"(?:(?:me|the|a|an|top|best|worst|data|ones|items|records|results|numbers|average|avg|sum|total|trend|chart|it|this|that|some|stuff|summary)\s*){0,4}[?.!]*\s*",
                ql,
            )
            is not None
        )
        if ambiguous_triggers and not matched and not predicates and not wants_latest_month and not any(
            k in ql for k in ("summary", "overview", "describe", "row", "count", "how many", "schema", "column", "missing", "null", "correlation")
        ):
            options: list[str] = []
            if numeric_cols and cat_cols:
                options.append(f"Top {cat_cols[0]['name']} by total {numeric_cols[0]['name']}")
            if numeric_cols and dt_cols:
                options.append(f"Which month had the highest {numeric_cols[0]['name']}?")
            if numeric_cols:
                options.append("Summary statistics for all numeric columns")
            return LLMResponse(
                provider=self.name,
                tool_calls=[
                    ToolCall(
                        name="request_clarification",
                        arguments={
                            "question": "Your question is a bit broad. Which specific metric or breakdown would you like me to calculate?",
                            "options": (options or ["How many rows are in this dataset?"])[:4],
                        },
                    )
                ],
            )

        # 2. Ambiguous metric-only ask when multiple numeric columns exist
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

        # 3. Relative "last month" / "latest month" / "most recent month" (preserving "by <col>" grouping & ranking!)
        if wants_latest_month:
            dt_col = dt_cols[0]["name"]
            metric = self._pick_primary_metric(q, non_filter_matched, numeric_cols)
            group_dim = self._pick_dimension_for_grouping(q, schema, filtered_cols)
            order_dir = "ASC" if re.search(r"\b(bottom|worst|lowest|smallest|least|cheapest)\b", ql) else "DESC"
            is_which_winner = bool(re.search(r"\bwhich\b", ql)) and bool(_RANKING_WORD_RE.search(re.sub(r"\bmost\s+recent\b", "", ql)))
            top_n = 1 if is_which_winner else self._extract_top_n(q, default=15)

            explicit_single = bool(re.search(r"\b(single|per\s+order|largest\s+order|smallest\s+order)\b", ql))
            agg_fn, agg_label = "SUM", "total"
            if re.search(r"\b(average|avg|mean)\b", ql):
                agg_fn, agg_label = "AVG", "avg"
            elif re.search(r"\b(median)\b", ql):
                agg_fn, agg_label = "MEDIAN", "median"
            elif explicit_single and re.search(r"\b(max|maximum|highest|largest|peak)\b", ql):
                agg_fn, agg_label = "MAX", "max"
            elif explicit_single and re.search(r"\b(min|minimum|lowest|smallest)\b", ql):
                agg_fn, agg_label = "MIN", "min"
            elif re.search(r"\b(count|frequency|distribution)\b", ql) and not re.search(
                r"\b(revenue|sales|profit|amount|total|sum)\b", ql
            ):
                agg_fn, agg_label = "COUNT", "count"

            # Percentage share for last month (grouped by dimension)
            if re.search(r"\b(percent|percentage|pct|share|proportion)\b", ql):
                if group_dim is not None and metric:
                    sql = (
                        f"WITH bounds AS ("
                        f"SELECT DATE_TRUNC('month', MAX(CAST({_q(dt_col)} AS TIMESTAMP))) AS latest_month "
                        f"FROM data WHERE {_q(dt_col)} IS NOT NULL"
                        f"), grp AS ("
                        f"SELECT strftime(b.latest_month, '%Y-%m') AS period, "
                        f"TRIM(CAST({_q(group_dim['name'])} AS VARCHAR)) AS {_q(group_dim['name'])}, "
                        f"SUM(CAST({_q(metric['name'])} AS DOUBLE)) AS val "
                        f"FROM data CROSS JOIN bounds b "
                        f"WHERE DATE_TRUNC('month', CAST({_q(dt_col)} AS TIMESTAMP)) = b.latest_month{and_sql} "
                        f"GROUP BY 1, 2"
                        f") SELECT period, {_q(group_dim['name'])}, ROUND(val, 2) AS total_{metric['name']}, "
                        f"ROUND(100.0 * val / NULLIF(SUM(val) OVER (), 0), 2) AS pct_share "
                        f"FROM grp ORDER BY pct_share DESC NULLS LAST"
                    )
                    return self._sql_response(
                        q, schema, f"Compute percentage share of '{metric['name']}' by '{group_dim['name']}' for the latest month.",
                        sql, wants_latest_month=True, predicates=predicates,
                    )
                return self._cannot_answer("percentage with relative month requires a grouping column and metric.", schema)

            if group_dim is not None:
                eff_metric = metric or (numeric_cols[0] if numeric_cols and agg_fn != "COUNT" else None)
                if eff_metric and agg_fn != "COUNT":
                    sql = (
                        f"WITH bounds AS ("
                        f"SELECT DATE_TRUNC('month', MAX(CAST({_q(dt_col)} AS TIMESTAMP))) AS latest_month "
                        f"FROM data WHERE {_q(dt_col)} IS NOT NULL"
                        f") SELECT strftime(b.latest_month, '%Y-%m') AS period, "
                        f"TRIM(CAST({_q(group_dim['name'])} AS VARCHAR)) AS {_q(group_dim['name'])}, "
                        f"ROUND({agg_fn}(CAST({_q(eff_metric['name'])} AS DOUBLE)), 2) AS {agg_label}_{eff_metric['name']}, "
                        f"COUNT(*) AS matching_rows "
                        f"FROM data CROSS JOIN bounds b "
                        f"WHERE DATE_TRUNC('month', CAST({_q(dt_col)} AS TIMESTAMP)) = b.latest_month{and_sql} "
                        f"GROUP BY 1, 2 ORDER BY 3 {order_dir} NULLS LAST LIMIT {top_n}"
                    )
                    plan_msg = f"Compute {agg_fn}('{eff_metric['name']}') grouped by '{group_dim['name']}' for the most recent month in the dataset."
                else:
                    sql = (
                        f"WITH bounds AS ("
                        f"SELECT DATE_TRUNC('month', MAX(CAST({_q(dt_col)} AS TIMESTAMP))) AS latest_month "
                        f"FROM data WHERE {_q(dt_col)} IS NOT NULL"
                        f") SELECT strftime(b.latest_month, '%Y-%m') AS period, "
                        f"TRIM(CAST({_q(group_dim['name'])} AS VARCHAR)) AS {_q(group_dim['name'])}, "
                        f"COUNT(*) AS matching_rows "
                        f"FROM data CROSS JOIN bounds b "
                        f"WHERE DATE_TRUNC('month', CAST({_q(dt_col)} AS TIMESTAMP)) = b.latest_month{and_sql} "
                        f"GROUP BY 1, 2 ORDER BY 3 {order_dir} LIMIT {top_n}"
                    )
                    plan_msg = f"Count rows grouped by '{group_dim['name']}' for the most recent month in the dataset."
                return self._sql_response(
                    q, schema, plan_msg, sql, wants_latest_month=True, predicates=predicates,
                )

            if metric:
                sql = (
                    f"WITH bounds AS ("
                    f"SELECT DATE_TRUNC('month', MAX(CAST({_q(dt_col)} AS TIMESTAMP))) AS latest_month "
                    f"FROM data WHERE {_q(dt_col)} IS NOT NULL"
                    f") SELECT strftime(b.latest_month, '%Y-%m') AS period, "
                    f"ROUND(SUM(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS total_{metric['name']}, "
                    f"COUNT(*) AS matching_rows "
                    f"FROM data CROSS JOIN bounds b "
                    f"WHERE DATE_TRUNC('month', CAST({_q(dt_col)} AS TIMESTAMP)) = b.latest_month{and_sql} "
                    f"GROUP BY 1"
                )
                return self._sql_response(
                    q,
                    schema,
                    f"Compute total '{metric['name']}' for the most recent month present in the dataset.",
                    sql,
                    wants_latest_month=True,
                    predicates=predicates,
                )
            sql = (
                f"WITH bounds AS ("
                f"SELECT DATE_TRUNC('month', MAX(CAST({_q(dt_col)} AS TIMESTAMP))) AS latest_month "
                f"FROM data WHERE {_q(dt_col)} IS NOT NULL"
                f") SELECT strftime(b.latest_month, '%Y-%m') AS period, "
                f"COUNT(*) AS matching_rows "
                f"FROM data CROSS JOIN bounds b "
                f"WHERE DATE_TRUNC('month', CAST({_q(dt_col)} AS TIMESTAMP)) = b.latest_month{and_sql} "
                f"GROUP BY 1"
            )
            return self._sql_response(
                q, schema, "Count rows in the most recent month present in the dataset.", sql,
                wants_latest_month=True, predicates=predicates,
            )

        # 4. Ranking across MONTHS:
        #    Handles both "lowest month revenue" AND "Which month had the lowest/highest revenue [in Europe]?"
        is_month_ranking = (
            bool(dt_cols)
            and bool(re.search(r"\bmonth\b", ql))
            and bool(re.search(r"\b(lowest|highest|best|worst|peak|smallest|largest|least|most)\b", ql))
            and not bool(re.search(r"\bmonthly\s+trend\b", ql))
        )
        if is_month_ranking:
            dt_col = dt_cols[0]["name"]
            metric = self._pick_primary_metric(q, non_filter_matched, numeric_cols) or (numeric_cols[0] if numeric_cols else None)
            order_dir = "ASC" if re.search(r"\b(lowest|worst|smallest|least|min|minimum)\b", ql) else "DESC"
            if metric:
                sql = (
                    f"SELECT strftime(DATE_TRUNC('month', CAST({_q(dt_col)} AS TIMESTAMP)), '%Y-%m') AS period, "
                    f"ROUND(SUM(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS total_{metric['name']}, "
                    f"COUNT(*) AS record_count "
                    f"FROM data WHERE {_q(dt_col)} IS NOT NULL{and_sql} "
                    f"GROUP BY 1 ORDER BY 2 {order_dir} NULLS LAST LIMIT 1"
                )
            else:
                sql = (
                    f"SELECT strftime(DATE_TRUNC('month', CAST({_q(dt_col)} AS TIMESTAMP)), '%Y-%m') AS period, "
                    f"COUNT(*) AS record_count "
                    f"FROM data WHERE {_q(dt_col)} IS NOT NULL{and_sql} "
                    f"GROUP BY 1 ORDER BY 2 {order_dir} LIMIT 1"
                )
            return self._sql_response(
                q, schema, f"Rank monthly totals ({order_dir}) with applied filters.", sql,
                wants_latest_month=False, predicates=predicates,
            )

        # 5. Percentage / share queries
        if re.search(r"\b(percent|percentage|pct|share|proportion)\b", ql):
            metric = self._pick_primary_metric(q, non_filter_matched, numeric_cols)
            group_dim = self._pick_dimension_for_grouping(q, schema, filtered_cols)
            if group_dim is not None:
                if metric:
                    sql = (
                        f"WITH grp AS ("
                        f"SELECT TRIM(CAST({_q(group_dim['name'])} AS VARCHAR)) AS {_q(group_dim['name'])}, "
                        f"SUM(CAST({_q(metric['name'])} AS DOUBLE)) AS val "
                        f"FROM data{where_sql} GROUP BY 1"
                        f") SELECT {_q(group_dim['name'])}, ROUND(val, 2) AS total_{metric['name']}, "
                        f"ROUND(100.0 * val / NULLIF(SUM(val) OVER (), 0), 2) AS pct_share "
                        f"FROM grp ORDER BY pct_share DESC NULLS LAST"
                    )
                else:
                    sql = (
                        f"WITH grp AS ("
                        f"SELECT TRIM(CAST({_q(group_dim['name'])} AS VARCHAR)) AS {_q(group_dim['name'])}, "
                        f"COUNT(*) AS val FROM data{where_sql} GROUP BY 1"
                        f") SELECT {_q(group_dim['name'])}, val AS record_count, "
                        f"ROUND(100.0 * val / NULLIF(SUM(val) OVER (), 0), 2) AS pct_share "
                        f"FROM grp ORDER BY pct_share DESC"
                    )
                return self._sql_response(
                    q, schema, f"Compute percentage share by '{group_dim['name']}'.", sql,
                    wants_latest_month=False, predicates=predicates,
                )
            if predicates:
                cond = " AND ".join(predicates)
                if metric:
                    sql = (
                        f"SELECT ROUND(SUM(CASE WHEN {cond} THEN CAST({_q(metric['name'])} AS DOUBLE) ELSE 0 END), 2) AS matching_{metric['name']}, "
                        f"ROUND(SUM(CAST({_q(metric['name'])} AS DOUBLE)), 2) AS total_{metric['name']}, "
                        f"ROUND(100.0 * SUM(CASE WHEN {cond} THEN CAST({_q(metric['name'])} AS DOUBLE) ELSE 0 END) / "
                        f"NULLIF(SUM(CAST({_q(metric['name'])} AS DOUBLE)), 0), 2) AS pct_share "
                        f"FROM data"
                    )
                else:
                    sql = (
                        f"SELECT SUM(CASE WHEN {cond} THEN 1 ELSE 0 END) AS matching_rows, "
                        f"COUNT(*) AS total_rows, "
                        f"ROUND(100.0 * SUM(CASE WHEN {cond} THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 2) AS pct_share "
                        f"FROM data"
                    )
                return self._sql_response(
                    q, schema, "Compute filtered percentage of total.", sql,
                    wants_latest_month=False, predicates=predicates,
                )
            return self._cannot_answer("specify either a category to group by or a filter condition for percentage.", schema)

        # 6. Row count
        if re.search(r"\b(how many rows|row count|total rows|number of records|dataset size|how many orders|how many records|how many)\b", ql):
            sql = f"SELECT COUNT(*) AS total_rows, {len(schema)} AS total_columns FROM data{where_sql}"
            return self._sql_response(
                q, schema, "Count matching rows in dataset.", sql,
                wants_latest_month=False, predicates=predicates,
            )

        # 7. Missing / null counts
        if re.search(r"\b(missing|null|nulls|empty|na\b)\b", ql):
            parts = [
                f"SUM(CASE WHEN {_q(c['name'])} IS NULL THEN 1 ELSE 0 END) AS {_q(c['name'] + '_nulls')}"
                for c in schema[:25]
            ]
            sql = "SELECT COUNT(*) AS total_rows, " + ", ".join(parts) + f" FROM data{where_sql}"
            return self._sql_response(
                q, schema, "Count missing (NULL) values per column.", sql,
                wants_latest_month=False, predicates=predicates,
            )

        # 8. Correlation
        if re.search(r"\b(correlat\w*|relationships?)\b", ql) and len(numeric_cols) >= 2:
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
                tool_calls=[ToolCall(name="run_python", arguments={"plan": f"Compute Pearson correlation across {', '.join(target_cols)}.", "code": py_code})],
            )

        # 9. Summary / overview
        if re.search(r"\b(summary|overview|describe|profile|statistics|stats)\b", ql) and not matched and not predicates:
            return self._sql_response(
                q, schema, "Compute descriptive summary statistics via DuckDB SUMMARIZE.",
                "SUMMARIZE SELECT * FROM data", wants_latest_month=False, predicates=predicates,
            )

        # 10. Trend / over time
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
            return self._sql_response(
                q, schema, f"Compute {grain}ly trend with applied filters.", sql,
                wants_latest_month=False, predicates=predicates,
            )

        # 11. Outlier / anomaly detection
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

        # 12. Grouped breakdown / ranking ("Which region had the highest profit in March 2024?")
        #     IMPORTANT: Always rank groups by TOTAL (SUM), NEVER by MAX/MIN single order,
        #     unless the user explicitly asks for "average", "median", "single order", etc.
        metric = self._pick_primary_metric(q, non_filter_matched, numeric_cols)
        group_dim = self._pick_dimension_for_grouping(q, schema, filtered_cols)

        explicit_single_order = bool(re.search(r"\b(single|per\s+order|largest\s+order|smallest\s+order)\b", ql))
        agg_fn, agg_label = "SUM", "total"
        if re.search(r"\b(average|avg|mean)\b", ql):
            agg_fn, agg_label = "AVG", "avg"
        elif re.search(r"\b(median)\b", ql):
            agg_fn, agg_label = "MEDIAN", "median"
        elif explicit_single_order and re.search(r"\b(max|maximum|highest|largest|peak)\b", ql):
            agg_fn, agg_label = "MAX", "max"
        elif explicit_single_order and re.search(r"\b(min|minimum|lowest|smallest)\b", ql):
            agg_fn, agg_label = "MIN", "min"
        elif re.search(r"\b(count|frequency|distribution)\b", ql) and not re.search(
            r"\b(revenue|sales|profit|amount|total|sum)\b", ql
        ):
            agg_fn, agg_label = "COUNT", "count"

        order_dir = "ASC" if re.search(r"\b(bottom|worst|lowest|smallest|least|cheapest)\b", ql) else "DESC"
        is_which_winner = bool(re.search(r"\bwhich\b", ql)) and bool(_RANKING_WORD_RE.search(ql))
        top_n = 1 if is_which_winner else self._extract_top_n(q, default=15)

        if group_dim is not None:
            eff_metric = metric or (numeric_cols[0] if numeric_cols and agg_fn != "COUNT" else None)
            if eff_metric and agg_fn != "COUNT":
                sql = (
                    f"SELECT TRIM(CAST({_q(group_dim['name'])} AS VARCHAR)) AS {_q(group_dim['name'])}, "
                    f"ROUND({agg_fn}(CAST({_q(eff_metric['name'])} AS DOUBLE)), 2) AS {agg_label}_{eff_metric['name']}, "
                    f"COUNT(*) AS record_count "
                    f"FROM data{where_sql} GROUP BY 1 ORDER BY 2 {order_dir} NULLS LAST LIMIT {top_n}"
                )
            else:
                sql = (
                    f"SELECT TRIM(CAST({_q(group_dim['name'])} AS VARCHAR)) AS {_q(group_dim['name'])}, "
                    f"COUNT(*) AS record_count "
                    f"FROM data{where_sql} GROUP BY 1 ORDER BY 2 {order_dir} LIMIT {top_n}"
                )
            return self._sql_response(
                q, schema, f"Rank '{group_dim['name']}' by {agg_fn}({eff_metric['name'] if eff_metric else '*'}) ({order_dir}).",
                sql, wants_latest_month=False, predicates=predicates,
            )

        # 13. Filtered or single-metric aggregate query
        if metric and not _RANKING_WORD_RE.search(ql) and (
            predicates
            or re.search(r"\b(total|sum|average|avg|mean|median|min|max|what is)\b", ql)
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
            return self._sql_response(
                q, schema, f"Compute exact aggregate statistics for '{metric['name']}' with filters.",
                sql, wants_latest_month=False, predicates=predicates,
            )

        return self._cannot_answer(
            "I could not map your request to an exact column, ranking, or time filter.", schema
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
