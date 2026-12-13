"""Provider factory for LLM generation.

Phase 1 default is the local Ollama provider. ``LLM_PROVIDER=gemini``
remains available solely as a rollback path and is never selected when
Ollama is configured. Both providers expose the same ``generate()``
surface (``GeminiService`` / ``OllamaService``), so consumers depend on
this factory rather than a concrete SDK client.
"""

from __future__ import annotations

from typing import Union

from app.core.config import settings as default_settings
from app.services.gemini_service import GeminiService, get_gemini_service
from app.services.ollama_service import OllamaService, get_ollama_service

LLMService = Union[OllamaService, GeminiService]

_llm_service: LLMService | None = None


def get_llm_service() -> LLMService:
    global _llm_service
    if _llm_service is None:
        if default_settings.llm_provider == "gemini":
            _llm_service = get_gemini_service()
        else:
            _llm_service = get_ollama_service()
    return _llm_service
