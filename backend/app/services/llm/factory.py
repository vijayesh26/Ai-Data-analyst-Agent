"""Factory for resolving the configured LLM provider with safe fallback."""

from __future__ import annotations

import logging

from app.config import get_settings
from app.services.llm.anthropic_provider import AnthropicProvider
from app.services.llm.base import LLMProvider
from app.services.llm.local_planner import LocalAnalyticalPlanner
from app.services.llm.ollama_provider import OllamaProvider
from app.services.llm.openai_provider import OpenAIProvider

logger = logging.getLogger(__name__)


def get_llm_provider() -> LLMProvider:
    settings = get_settings()
    effective = settings.effective_llm_provider
    if effective != settings.llm_provider:
        logger.warning(
            "LLM_PROVIDER=%s requested without API key; falling back to 'local' deterministic tool-calling planner.",
            settings.llm_provider,
        )
    if effective == "openai":
        return OpenAIProvider()
    if effective == "anthropic":
        return AnthropicProvider()
    if effective == "ollama":
        return OllamaProvider()
    return LocalAnalyticalPlanner()
