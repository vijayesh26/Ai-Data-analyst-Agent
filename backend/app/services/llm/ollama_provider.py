"""Ollama local LLM provider with tool calling."""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.config import get_settings
from app.services.llm.base import AGENT_TOOLS, SYSTEM_PROMPT, LLMProvider, LLMResponse, ToolCall
from app.services.llm.openai_provider import _format_schema_prompt


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(self) -> None:
        settings = get_settings()
        self.base_url = settings.ollama_base_url.rstrip("/")
        self.model = settings.ollama_model
        self.temperature = settings.llm_temperature

    def generate_with_tools(
        self,
        *,
        question: str,
        schema: list[dict[str, Any]],
        history: list[dict[str, str]],
        feedback: str | None = None,
    ) -> LLMResponse:
        tools = [{"type": "function", "function": t} for t in AGENT_TOOLS]
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "system", "content": f"Table name: `data`.\n{_format_schema_prompt(schema)}"},
            *[m for m in history[-4:]],
            {"role": "user", "content": question + (f"\nPrevious error: {feedback}" if feedback else "")},
        ]
        with httpx.Client(timeout=45.0) as client:
            resp = client.post(
                f"{self.base_url}/api/chat",
                json={
                    "model": self.model,
                    "messages": messages,
                    "tools": tools,
                    "stream": False,
                    "options": {"temperature": self.temperature},
                },
            )
            resp.raise_for_status()
            msg = resp.json().get("message") or {}

        tool_calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                args = json.loads(args)
            tool_calls.append(ToolCall(name=fn.get("name", ""), arguments=args))
        return LLMResponse(provider=self.name, text=msg.get("content") or "", tool_calls=tool_calls)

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
        prompt = (
            f"Question: {question}\n"
            f"Executed {code_language.upper()}:\n{executed_code}\n"
            f"Verified output ({row_count} rows): <dataset_content>{json.dumps(rows[:15], default=str)}</dataset_content>\n"
            f"Answer using ONLY these verified numbers."
        )
        with httpx.Client(timeout=45.0) as client:
            resp = client.post(
                f"{self.base_url}/api/chat",
                json={
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": prompt},
                    ],
                    "stream": False,
                },
            )
            resp.raise_for_status()
            return (resp.json().get("message") or {}).get("content") or ""
