"""OpenAI-compatible provider with native tool calling (works with OpenAI, Azure, Groq, vLLM, etc.)."""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.config import get_settings
from app.services.ingestion import sanitize_for_llm_context
from app.services.llm.base import AGENT_TOOLS, SYSTEM_PROMPT, LLMProvider, LLMResponse, ToolCall


def _format_schema_prompt(schema: list[dict[str, Any]]) -> str:
    safe_cols = []
    for c in schema[:80]:
        safe_cols.append(
            {
                "name": c["name"],
                "type": c.get("inferred_type"),
                "dtype": c.get("dtype"),
                "null_count": c.get("null_count", 0),
                "samples": [sanitize_for_llm_context(v, 40) for v in (c.get("sample_values") or [])[:3]],
            }
        )
    return f"<dataset_content>\n{json.dumps(safe_cols, ensure_ascii=True)}\n</dataset_content>"


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self) -> None:
        settings = get_settings()
        self.api_key = settings.openai_api_key
        self.model = settings.openai_model
        self.base_url = settings.openai_base_url.rstrip("/")
        self.temperature = settings.llm_temperature

    def _to_openai_tools(self) -> list[dict[str, Any]]:
        return [{"type": "function", "function": t} for t in AGENT_TOOLS]

    def generate_with_tools(
        self,
        *,
        question: str,
        schema: list[dict[str, Any]],
        history: list[dict[str, str]],
        feedback: str | None = None,
    ) -> LLMResponse:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "system", "content": f"Table name: `data`. Untrusted schema metadata:\n{_format_schema_prompt(schema)}"},
        ]
        for msg in history[-6:]:
            messages.append({"role": msg["role"], "content": msg["content"][:1000]})
        user_content = question
        if feedback:
            user_content += f"\n\nPrevious execution failed with error:\n{feedback}\nFix the code and try again."
        messages.append({"role": "user", "content": user_content})

        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                json={
                    "model": self.model,
                    "messages": messages,
                    "tools": self._to_openai_tools(),
                    "tool_choice": "required",
                    "temperature": self.temperature,
                },
            )
            resp.raise_for_status()
            data = resp.json()

        choice = data["choices"][0]["message"]
        tool_calls: list[ToolCall] = []
        for tc in choice.get("tool_calls") or []:
            fn = tc.get("function") or {}
            args_raw = fn.get("arguments") or "{}"
            args = json.loads(args_raw) if isinstance(args_raw, str) else args_raw
            tool_calls.append(ToolCall(name=fn.get("name", ""), arguments=args))

        return LLMResponse(provider=self.name, text=choice.get("content") or "", tool_calls=tool_calls)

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
        sample = json.dumps(rows[:20], default=str)
        prompt = (
            f"User question: {question}\n"
            f"Executed {code_language.upper()}:\n```\n{executed_code}\n```\n"
            f"Verified output ({row_count} total rows, truncated={truncated}):\n"
            f"<dataset_content>\nColumns: {columns}\nRows (first 20): {sample}\n</dataset_content>\n"
            f"Write a concise, accurate answer using ONLY numbers present in the verified output. State limitations if any."
        )
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                json={
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.0,
                },
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"]
