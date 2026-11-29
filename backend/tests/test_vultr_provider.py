"""Tests for Vultr Serverless Inference provider wiring and router integration."""

import json

import httpx

from app.core.config import Settings
from app.providers.base import LLMRequest
from app.providers.compatible import VultrProviderAdapter
from app.providers.router import build_router_for_settings
from app.services.auth.api_keys import SUPPORTED_BYOK_PROVIDERS
from app.services.discovery.providers import search_openalex


def test_vultr_provider_adapter_calls_chat_completions() -> None:
    captured: dict[str, object] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": "deepseek-v4.1-flash-1017",
                "choices": [{"message": {"content": "Grounded answer [S1]."}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    adapter = VultrProviderAdapter(api_key="placeholder-vultr-value", client=client)

    assert adapter.provider_name == "vultr"
    assert adapter.default_model == "deepseek-v4.1-flash-1017"
    assert adapter.is_configured() is True

    response = adapter.generate(
        LLMRequest(
            system_prompt="Cite sources.",
            user_prompt="Summarize S1.",
            max_tokens=128,
            temperature=0.1,
            timeout_seconds=10.0,
        )
    )

    assert captured["url"] == "https://api.vultrinference.com/v1/chat/completions"
    assert captured["auth"] == "Bearer placeholder-vultr-value"
    assert captured["body"]["model"] == "deepseek-v4.1-flash-1017"
    assert response.provider == "vultr"
    assert response.model == "deepseek-v4.1-flash-1017"
    assert response.content == "Grounded answer [S1]."
    assert response.usage.total_tokens == 18


def test_vultr_registered_in_router_and_byok() -> None:
    assert "vultr" in SUPPORTED_BYOK_PROVIDERS
    settings = Settings(
        _env_file=None,
        app_environment="test",
        vultr_api_key="placeholder-vultr-value",
        llm_router_providers=["vultr"],
    )
    router = build_router_for_settings(settings)
    assert "vultr" in router.catalog
    assert router.catalog["vultr"].default_model == "deepseek-v4.1-flash-1017"
    assert [adapter.provider_name for adapter in router.adapters] == ["vultr"]


def test_vultr_hybrid_production_settings_valid() -> None:
    settings = Settings(
        _env_file=None,
        app_environment="production",
        auth_cookie_secure=True,
        api_key_encryption_secret="test-encryption-passphrase-1234",
        document_ingestion_backend="docling",
        embedding_provider="cloudflare",
        reranker_provider="cloudflare",
        adaptive_fast_path_enabled=False,
        worker_threads=2,
        research_worker_threads=3,
        project_discovery_source_limit=8,
        llm_router_providers=["gemini", "groq", "vultr", "openrouter"],
        gemini_api_key="placeholder-gemini-value",
        groq_api_key="placeholder-groq-value",
        vultr_api_key="placeholder-vultr-value",
        openrouter_api_key="placeholder-openrouter-value",
    )
    settings.validate_production_startup()
    router = build_router_for_settings(settings)
    assert [adapter.provider_name for adapter in router.adapters] == [
        "gemini",
        "groq",
        "vultr",
        "openrouter",
    ]


def test_search_openalex_sends_mailto_and_optional_api_key() -> None:
    captured_params: dict[str, str] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_params.update(dict(request.url.params))
        return httpx.Response(200, json={"results": []})

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    results = search_openalex(
        "retrieval augmented generation",
        limit=3,
        mailto="contact@example.com",
        api_key="placeholder-openalex-value",
        client=client,
    )

    assert results == []
    assert captured_params["mailto"] == "contact@example.com"
    assert captured_params["api_key"] == "placeholder-openalex-value"
