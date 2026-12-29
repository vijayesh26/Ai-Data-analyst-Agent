"""AI Data Analyst Agent orchestrator: plan -> clarify -> code -> execute -> retry -> explain."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.services.llm.factory import get_llm_provider
from app.services.sandbox import SandboxResult, execute_in_sandbox
from app.services.visualizer import build_chart_from_rows

logger = logging.getLogger(__name__)


def run_analyst_agent(
    *,
    question: str,
    schema: list[dict[str, Any]],
    parquet_path: Path | str,
    history: list[dict[str, str]],
    clarification_choice: str | None = None,
) -> dict[str, Any]:
    """Execute the full verified agent loop against an isolated dataset snapshot."""
    settings = get_settings()
    provider = get_llm_provider()
    effective_question = f"{question} ({clarification_choice})" if clarification_choice else question
    max_attempts = max(1, settings.llm_max_retries + 1)

    feedback: str | None = None
    last_error: str | None = None
    last_code: str | None = None
    last_lang: str | None = None
    last_plan: str | None = None
    attempts = 0

    for attempt in range(1, max_attempts + 1):
        attempts = attempt
        try:
            llm_resp = provider.generate_with_tools(
                question=effective_question,
                schema=schema,
                history=history,
                feedback=feedback,
            )
        except Exception as exc:
            logger.exception("LLM provider '%s' failed on attempt %d", provider.name, attempt)
            last_error = f"LLM provider error: {exc}"
            feedback = last_error
            continue

        if not llm_resp.tool_calls:
            # Never return ungrounded numbers from free-form text without execution
            feedback = (
                "You must invoke a tool (run_sql, run_python, or request_clarification). "
                "Do not answer directly without executing code."
            )
            last_error = "Agent did not produce an executable tool call."
            continue

        tc = llm_resp.tool_calls[0]
        if tc.name == "request_clarification":
            return {
                "status": "needs_clarification",
                "content": tc.arguments.get("question") or "Could you clarify what metric you want analyzed?",
                "plan": "Question is ambiguous; requesting clarification before running code.",
                "code_language": None,
                "executed_code": None,
                "result_table": None,
                "chart_spec": None,
                "execution_meta": {"attempts": attempts, "provider": llm_resp.provider},
                "clarification_options": list(tc.arguments.get("options") or [])[:5],
                "provider_used": llm_resp.provider,
            }

        if tc.name == "run_sql":
            lang = "sql"
            code = str(tc.arguments.get("sql") or "")
            plan = str(tc.arguments.get("plan") or "Execute DuckDB SQL query.")
        elif tc.name == "run_python":
            lang = "python"
            code = str(tc.arguments.get("code") or "")
            plan = str(tc.arguments.get("plan") or "Execute Python/Pandas analysis.")
        else:
            feedback = f"Unknown tool '{tc.name}'. Use run_sql, run_python, or request_clarification."
            continue

        last_code, last_lang, last_plan = code, lang, plan
        sbx: SandboxResult = execute_in_sandbox(parquet_path=parquet_path, code=code, language=lang)

        if sbx.success:
            explanation = provider.explain_result(
                question=effective_question,
                code_language=lang,
                executed_code=sbx.code,
                columns=sbx.columns,
                rows=sbx.rows,
                row_count=sbx.row_count,
                truncated=sbx.truncated,
                summary_text=sbx.summary_text,
            )
            chart_spec = build_chart_from_rows(sbx.columns, sbx.rows, title=question[:80])
            return {
                "status": "completed",
                "content": explanation,
                "plan": plan,
                "code_language": lang,
                "executed_code": sbx.code,
                "result_table": {
                    "columns": sbx.columns,
                    "rows": sbx.rows,
                    "row_count": sbx.row_count,
                    "truncated": sbx.truncated,
                },
                "chart_spec": chart_spec,
                "execution_meta": {
                    "attempts": attempts,
                    "execution_ms": sbx.execution_ms,
                    "peak_memory_mb": sbx.peak_memory_mb,
                    "row_count": sbx.row_count,
                    "truncated": sbx.truncated,
                    "sandbox": f"isolated_{sbx.sandbox_backend}_no_network",
                    "stdout": sbx.stdout[:1000] if sbx.stdout else "",
                },
                "clarification_options": None,
                "provider_used": llm_resp.provider,
            }

        # Execution failed → feed error back to retry loop
        last_error = sbx.error or "Execution failed"
        feedback = f"Code ({lang}) failed with error: {last_error}"
        logger.info("Agent attempt %d failed (%s); retrying...", attempt, last_error)

    return {
        "status": "error",
        "content": (
            f"I could not complete this calculation safely after {attempts} attempt(s). "
            f"Last error: {last_error or 'Unknown error'}."
        ),
        "plan": last_plan,
        "code_language": last_lang,
        "executed_code": last_code,
        "result_table": None,
        "chart_spec": None,
        "execution_meta": {"attempts": attempts, "error": last_error},
        "clarification_options": None,
        "provider_used": provider.name,
    }
