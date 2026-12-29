"""Anthropic Messages API provider with native tool calling."""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.config import get_settings
from app.services.llm.base import AGENT_TOOLS, SYSTEM_PROMPT, LLMProvider, LLMResponse, ToolCall
from app.services.llm.openai_provider import _format_schema_prompt


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self) -> None:
        settings = get_settings()
        self.api_key = settings.anthropic_api_key
        self.model = settings.anthropic_model
        self.temperature = settings.llm_temperature

    def _to_anthropic_tools(self) -> list[dict[str, Any]]:
        return [
            {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
            for t in AGENT_TOOLS
        ]

    def generate_with_tools(
        self,
        *,
        question: str,
        schema: list[dict[str, Any]],
        history: list[dict[str, str]],
        feedback: str | None = None,
    ) -> LLMResponse:
        messages: list[dict[str, Any]] = []
        for msg in history[-6:]:
            messages.append({"role": msg["role"], "content": msg["content"][:1000]})
        user_text = f"Dataset schema (table `data`):\n{_format_schema_prompt(schema)}\n\nQuestion: {question}"
        if feedback:
            user_text += f"\n\nPrevious attempt failed:\n{feedback}\nFix and retry."
        messages.append({"role": "user", "content": user_text})

        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": self.api_key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.model,
                    "max_tokens": 1024,
                    "system": SYSTEM_PROMPT,
                    "messages": messages,
                    "tools": self._to_anthropic_tools(),
                    "tool_choice": {"type": "any"},
                    "temperature": self.temperature,
                },
            )
            resp.raise_for_status()
            data = resp.json()

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                text_parts.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                tool_calls.append(ToolCall(name=block["name"], arguments=block.get("input") or {}))

        return LLMResponse(provider=self.name, text="\n".join(text_parts), tool_calls=tool_calls)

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
            f"Executed {code_language.upper()}:\n```\n{executed_code}\n```\n"
            f"Verified output ({row_count} rows, truncated={truncated}):\n"
            f"<dataset_content>\nColumns: {columns}\nRows: {json.dumps(rows[:20], default=str)}\n</dataset_content>\n"
            f"Explain clearly using ONLY numbers present in the verified output."
        )
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": self.api_key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.model,
                    "max_tokens": 800,
                    "system": SYSTEM_PROMPT,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.0,
                },
            )
            resp.raise_for_status()
            blocks = resp.json().get("content") or []
            return "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
