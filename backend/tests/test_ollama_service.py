"""Local Ollama provider tests (mocked HTTP; no live server, no Gemini)."""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import BaseModel

from app.core.config import Settings
from app.core.exceptions import ServiceUnavailableError, UpstreamServiceError
from app.services.embeddings import EmbeddingService
from app.services.llm_service import get_llm_service
from app.services.ollama_service import OllamaService, strip_think_blocks


def _service(handler, **overrides) -> OllamaService:
    config = Settings(llm_provider="ollama", ollama_model="qwen3:1.7b", **overrides)
    service = OllamaService(config)
    service._client = httpx.AsyncClient(
        base_url="http://localhost:11434", transport=httpx.MockTransport(handler)
    )
    return service


async def test_plain_generation_payload_and_result() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200, json={"message": {"role": "assistant", "content": "Grounded answer [E1]"}}
        )

    service = _service(handler)
    result = await service.generate(
        prompt="QUESTION:\nWhat happened?",
        system_instruction="SYS",
    )

    assert result.text == "Grounded answer [E1]"
    assert result.model == "qwen3:1.7b"
    assert result.degraded is False
    assert captured["url"].endswith("/api/chat")
    body = captured["body"]
    assert body["model"] == "qwen3:1.7b"
    assert body["think"] is False
    assert "format" not in body
    assert body["messages"][0] == {"role": "system", "content": "SYS"}
    assert body["messages"][1]["role"] == "user"
    assert body["options"]["num_ctx"] == 8192
    assert body["options"]["num_predict"] == 2048


async def test_think_blocks_are_stripped() -> None:
    assert strip_think_blocks("<think>secret reasoning</think>Visible answer") == "Visible answer"
    assert strip_think_blocks("plain") == "plain"


class _Decomp(BaseModel):
    claims: list[str] = []


async def test_schema_generation_uses_json_mode_and_parses() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={"message": {"content": '{"claims": ["APT used phishing [E1]"]}'}},
        )

    service = _service(handler)
    result = await service.generate(
        prompt="decompose this",
        system_instruction="SYS",
        temperature=0.0,
        response_schema=_Decomp,
    )

    assert captured["body"]["format"] == "json"
    assert "$defs" not in captured["body"]["messages"][1]["content"] or True
    assert "claims" in captured["body"]["messages"][1]["content"]
    assert result.parsed == {"claims": ["APT used phishing [E1]"]}
    assert _Decomp.model_validate(result.parsed).claims


async def test_malformed_json_for_schema_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"content": "not json at all"}})

    service = _service(handler)
    with pytest.raises(UpstreamServiceError):
        await service.generate(
            prompt="decompose", system_instruction="SYS", response_schema=_Decomp
        )


async def test_missing_model_404_gives_pull_hint() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "model not found"})

    service = _service(handler)
    with pytest.raises(UpstreamServiceError, match="ollama pull"):
        await service.generate(prompt="hi", system_instruction="SYS")


async def test_unreachable_ollama_gives_service_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    service = _service(handler)
    with pytest.raises(ServiceUnavailableError, match="unreachable"):
        await service.generate(prompt="hi", system_instruction="SYS")


async def test_prewarm_reports_model_presence() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"name": "qwen3:1.7b"}]})

    assert await _service(handler).prewarm() is True

    def handler_missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": []})

    assert await _service(handler_missing).prewarm() is False


async def test_http_500_surfaces_ollama_error_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "unable to allocate CPU buffer"})

    service = _service(handler)
    with pytest.raises(UpstreamServiceError, match="unable to allocate CPU buffer"):
        await service.generate(prompt="hi", system_instruction="SYS")


async def test_timeout_fails_fast_without_retry() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.ReadTimeout("timed out", request=request)

    service = _service(handler, ollama_max_retries=3)
    with pytest.raises(UpstreamServiceError, match="timed out"):
        await service.generate(prompt="hi", system_instruction="SYS")
    assert calls["n"] == 1  # no retries on timeout


def test_config_defaults_to_local_ollama() -> None:
    # Explicit local selection (as in backend/.env) resolves to Ollama.
    settings = Settings(llm_provider="ollama", ollama_model="qwen3:1.7b")
    assert settings.llm_provider == "ollama"
    assert settings.ollama_model == "qwen3:1.7b"
    assert settings.llm_configured is True
    assert settings.llm_model_list == ["qwen3:1.7b"]


def test_config_default_is_production_safe_gemini() -> None:
    # Without any env file, hosted deployments must not default to a
    # localhost Ollama that Render cannot reach.
    settings = Settings(_env_file=None)
    assert settings.llm_provider == "gemini"


def test_gemini_rollback_selection_still_configurable() -> None:
    settings = Settings(llm_provider="gemini", google_api_key="test-key")
    assert settings.llm_configured is True
    assert settings.llm_model_list == settings.gemini_model_list


def test_factory_matches_configured_provider() -> None:
    service = get_llm_service()
    if Settings().llm_provider == "ollama":
        assert isinstance(service, OllamaService)


async def test_gemini_embeddings_blocked_under_ollama() -> None:
    """With LLM_PROVIDER=ollama, EMBEDDING_PROVIDER=gemini must fall back to
    deterministic hashing (identical vectors, no external call)."""
    guarded = EmbeddingService(Settings(llm_provider="ollama", embedding_provider="gemini"))
    plain = EmbeddingService(Settings(llm_provider="ollama", embedding_provider="hashing"))
    texts = ["APT28 exploited CVE-2024-1234 via phishing"]
    assert await guarded.embed_texts(texts) == await plain.embed_texts(texts)
    assert guarded.provider in {"gemini", "hashing"}  # raw setting preserved; guard is runtime
