"""Local Ollama provider (Phase 1 replacement for Gemini generation).

Implements the same ``generate()`` surface as ``GeminiService`` so callers
(RAG, claim decomposition/verification, evaluation) need no logic changes.
Inference is strictly sequential: one request at a time, sized for an
8 GB RAM machine. Thinking output is disabled and defensively stripped;
structured output uses Ollama JSON mode plus the existing tolerant JSON
parser, so malformed local output degrades to the callers' labelled
fallbacks instead of being silently accepted.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel

from app.core.config import Settings, settings as default_settings
from app.core.exceptions import ServiceUnavailableError, UpstreamServiceError
from app.services.gemini_service import parse_json_object

logger = logging.getLogger(__name__)

SchemaT = TypeVar("SchemaT", bound=BaseModel)

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)


@dataclass(slots=True)
class LLMResult:
    """Provider-neutral generation result (mirrors ``GeminiResult``)."""

    text: str
    model: str
    degraded: bool = False
    parsed: dict[str, Any] | None = None
    errors: list[str] = field(default_factory=list)


def strip_think_blocks(text: str) -> str:
    """Remove Qwen3 ``<think>`` reasoning blocks if any leak into output."""
    cleaned = _THINK_BLOCK_RE.sub("", text or "")
    return cleaned.strip()


def _schema_hint(schema: type[BaseModel]) -> str:
    try:
        return schema.model_json_schema()
    except Exception:  # pragma: no cover - schema introspection guard
        return "{}"


class OllamaService:
    def __init__(self, config: Settings | None = None) -> None:
        self._settings = config or default_settings
        self._client: httpx.AsyncClient | None = None

    @property
    def configured(self) -> bool:
        return self._settings.llm_configured and self._settings.llm_provider == "ollama"

    @property
    def models(self) -> list[str]:
        return self._settings.llm_model_list

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=(self._settings.ollama_base_url or "http://localhost:11434").rstrip("/"),
                timeout=httpx.Timeout(self._settings.ollama_timeout_seconds),
            )
        return self._client

    async def prewarm(self) -> bool:
        """Best-effort reachability + model-presence check. Never raises."""
        if not self.configured:
            return False
        try:
            client = self._get_client()
            response = await client.get("/api/tags", timeout=5.0)
            response.raise_for_status()
            names = {
                entry.get("name") or entry.get("model")
                for entry in response.json().get("models", [])
            }
            present = self._settings.ollama_model in names
            if not present:
                logger.warning(
                    "Ollama reachable but model %s not pulled (available: %s)",
                    self._settings.ollama_model,
                    ", ".join(sorted(n for n in names if n)) or "none",
                )
            return present
        except Exception as exc:  # noqa: BLE001 - startup must not block on LLM
            logger.warning("Ollama prewarm failed (offline fallback remains active): %s", exc)
            return False

    async def generate(
        self,
        *,
        prompt: str,
        system_instruction: str,
        temperature: float | None = None,
        response_schema: type[BaseModel] | None = None,
        model_override: str | None = None,
        max_output_tokens: int | None = None,
    ) -> LLMResult:
        if not self.configured:
            raise ServiceUnavailableError(
                "Ollama is not configured. Set LLM_PROVIDER=ollama with "
                "OLLAMA_BASE_URL and OLLAMA_MODEL on the server."
            )
        model = (model_override or self._settings.ollama_model).strip()
        user_prompt = prompt
        if response_schema is not None:
            user_prompt = (
                f"{prompt}\n\nReturn JSON only, matching this schema:\n"
                f"{_schema_hint(response_schema)}"
            )
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "think": False,
            "options": {
                "temperature": (
                    self._settings.ollama_temperature if temperature is None else temperature
                ),
                "num_predict": max_output_tokens or self._settings.ollama_max_output_tokens,
                "num_ctx": self._settings.ollama_num_ctx,
            },
            "keep_alive": self._settings.ollama_keep_alive,
        }
        if response_schema is not None:
            payload["format"] = "json"

        errors: list[str] = []
        attempts = self._settings.ollama_max_retries + 1
        for attempt in range(attempts):
            try:
                response = await self._get_client().post("/api/chat", json=payload)
                if response.status_code == 404:
                    raise UpstreamServiceError(
                        f"Ollama model '{model}' not found. Pull it with: ollama pull {model}"
                    )
                response.raise_for_status()
                body = response.json()
                message = body.get("message") or {}
                raw_text = message.get("content") or body.get("response") or ""
                text = strip_think_blocks(str(raw_text))
                if not text:
                    raise UpstreamServiceError("Ollama returned an empty response")
                parsed: dict[str, Any] | None = None
                if response_schema is not None:
                    parsed = parse_json_object(text)
                    if not parsed:
                        raise UpstreamServiceError("Ollama returned malformed JSON")
                logger.info("Ollama generation succeeded with model=%s", model)
                return LLMResult(
                    text=text.strip(),
                    model=model,
                    degraded=False,
                    parsed=parsed,
                    errors=errors,
                )
            except (ServiceUnavailableError, UpstreamServiceError):
                raise
            except httpx.HTTPStatusError as exc:
                detail = ""
                try:
                    detail = exc.response.text[:300]
                except Exception:  # pragma: no cover - error-path guard
                    detail = ""
                raise UpstreamServiceError(
                    f"Ollama returned HTTP {exc.response.status_code}: {detail or exc}"
                ) from exc
            except httpx.ConnectError as exc:
                raise ServiceUnavailableError(
                    f"Ollama is unreachable at {self._settings.ollama_base_url}. "
                    "Start Ollama (`ollama serve`) and retry."
                ) from exc
            except httpx.TimeoutException as exc:
                # Do not retry timeouts: the same prompt would just double the
                # wait on a slow local model. Fail fast so callers degrade to
                # the labelled extractive fallback within their time budget.
                raise UpstreamServiceError(
                    f"Ollama generation timed out after {self._settings.ollama_timeout_seconds}s "
                    f"(model={model})."
                ) from exc
            except Exception as exc:  # noqa: BLE001 - facade mirrors Gemini resilience
                message_text = f"{model}: {type(exc).__name__}: {exc}"
                errors.append(message_text[:500])
                logger.warning("Ollama attempt failed (%s)", message_text[:300])
                if attempt < attempts - 1:
                    await asyncio.sleep(1.0 * (attempt + 1))
                    continue
                raise UpstreamServiceError(
                    "Ollama generation failed.",
                    context={"errors": errors[-3:]},
                ) from exc
        raise UpstreamServiceError("Ollama generation failed.", context={"errors": errors[-3:]})


_ollama_service: OllamaService | None = None


def get_ollama_service() -> OllamaService:
    global _ollama_service
    if _ollama_service is None:
        _ollama_service = OllamaService()
    return _ollama_service
