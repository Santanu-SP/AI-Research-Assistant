"""Model picker: current model list per provider and checking a chosen model."""

from types import SimpleNamespace

import httpx
import pytest

from app.providers import model_catalog
from app.providers.model_catalog import (
    LiveModelList,
    get_live_models,
    is_known_model,
    pick_suggested_models,
    reset_model_catalog_cache,
)

GEMINI_LIST = {
    "models": [
        {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-3.8-flash-tts", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-3.1-flash-image", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-embedding-001", "supportedGenerationMethods": ["embedContent"]},
    ]
}

OPENROUTER_LIST = {
    "data": [
        {"id": "google/gemma-4-31b-it:free", "architecture": {"output_modalities": ["text"]}},
        {"id": "openai/gpt-6-luna", "architecture": {"output_modalities": ["text"]}},
        {"id": "some/image-maker:free", "architecture": {"output_modalities": ["image"]}},
    ]
}


@pytest.fixture(autouse=True)
def _clean_cache():
    reset_model_catalog_cache()
    yield
    reset_model_catalog_cache()


def _settings(**overrides):
    values = dict(
        app_environment="production",
        model_catalog_live_enabled=True,
        model_catalog_cache_hours=6.0,
        gemini_api_key="test-gemini-key",
        gemini_base_url="https://gemini.test/v1beta",
        openrouter_api_key=None,
        openrouter_base_url="https://openrouter.test/api/v1",
        groq_api_key=None,
        groq_base_url="https://groq.test/openai/v1",
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def _client(routes: dict[str, tuple[int, object]], calls: list[str]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url.copy_with(query=None)))
        for prefix, (status, body) in routes.items():
            if str(request.url).startswith(prefix):
                return httpx.Response(status, json=body)
        return httpx.Response(404, json={})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_gemini_list_keeps_only_chat_models_and_is_cached() -> None:
    calls: list[str] = []
    client = _client({"https://gemini.test/v1beta/models": (200, GEMINI_LIST)}, calls)
    settings = _settings()

    live = get_live_models("gemini", settings, client=client)
    assert live is not None
    assert live.chat_models == ("gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-2.5-pro")
    assert "gemini-embedding-001" not in live.all_models

    again = get_live_models("gemini", settings, client=client)
    assert again is live
    assert len(calls) == 1  # second call served from the cache


def test_openrouter_suggests_only_free_models_but_accepts_any_listed_id() -> None:
    calls: list[str] = []
    client = _client({"https://openrouter.ai/api/v1/models": (200, OPENROUTER_LIST)}, calls)
    live = get_live_models("openrouter", _settings(), client=client)
    assert live is not None
    assert live.chat_models == ("openrouter/free", "google/gemma-4-31b-it:free")
    assert is_known_model(live, "openai/gpt-6-luna") is True
    assert is_known_model(live, "some/image-maker:free") is False

    picked = pick_suggested_models(
        ["openrouter/free", "openai/gpt-6-luna", "retired/model:free"],
        live,
        server_default="openrouter/free",
    )
    assert picked == ["openrouter/free", "google/gemma-4-31b-it:free"]


def test_failed_lookup_falls_back_to_curated_list() -> None:
    calls: list[str] = []
    client = _client({"https://gemini.test/v1beta/models": (500, {})}, calls)
    live = get_live_models("gemini", _settings(), client=client)
    assert live is None
    assert is_known_model(live, "anything") is None
    assert pick_suggested_models(["b", "c"], None, server_default="a") == ["a", "b", "c"]


def test_no_key_and_no_public_endpoint_means_no_lookup() -> None:
    calls: list[str] = []
    client = _client({}, calls)
    assert get_live_models("groq", _settings(), client=client) is None
    assert calls == []


def test_lookup_is_off_in_tests_and_when_disabled() -> None:
    calls: list[str] = []
    client = _client({"https://gemini.test/v1beta/models": (200, GEMINI_LIST)}, calls)
    assert get_live_models("gemini", _settings(app_environment="test"), client=client) is None
    assert (
        get_live_models("gemini", _settings(model_catalog_live_enabled=False), client=client)
        is None
    )
    assert calls == []


def test_pick_drops_retired_curated_models_and_fills_from_live() -> None:
    live = LiveModelList(
        "gemini",
        ("gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-2.5-pro", "gemini-3.5-flash"),
        frozenset({"gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-2.5-pro", "gemini-3.5-flash"}),
    )
    picked = pick_suggested_models(
        ["gemini-1.5-flash", "gemini-3.5-flash-lite"],
        live,
        server_default="gemini-3.8-flash",
    )
    assert picked[:2] == ["gemini-3.8-flash", "gemini-3.5-flash-lite"]
    assert "gemini-1.5-flash" not in picked
    assert len(picked) == 4


def _fake_live(monkeypatch) -> None:
    live = LiveModelList(
        "gemini",
        ("gemini-3.8-flash", "gemini-3.5-flash-lite"),
        frozenset({"gemini-3.8-flash", "gemini-3.5-flash-lite"}),
    )

    def fake(provider, settings, **_kwargs):
        return live if provider == "gemini" else None

    monkeypatch.setattr("app.api.routes.api_keys.get_live_models", fake)
    monkeypatch.setattr(
        "app.api.routes.api_keys.probe_ollama_models",
        lambda *_a, **_k: (False, [], None),
    )


def test_models_status_lists_live_models_in_a_fixed_order(client, monkeypatch) -> None:
    _fake_live(monkeypatch)
    saved = client.post(
        "/api/v1/auth/api-keys/provider-model",
        json={"provider": "gemini", "modelName": "gemini-3.5-flash-lite"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["selectedModel"] == "gemini-3.5-flash-lite"

    body = client.get("/api/v1/auth/api-keys/models-status").json()
    gemini = {p["id"]: p for p in body["providers"]}["gemini"]
    assert gemini["modelsSource"] == "live"
    assert gemini["selectedModel"] == "gemini-3.5-flash-lite"
    assert gemini["defaultModel"] == "gemini-3.5-flash-lite"
    assert gemini["selectedModelAvailable"] is True
    # Fixed order: the saved choice is not pulled to the front.
    assert gemini["availableModels"][0] == gemini["serverDefaultModel"]
    assert gemini["suggestedModels"][0] == "gemini-3.5-flash-lite"

    groq = {p["id"]: p for p in body["providers"]}["groq"]
    assert groq["modelsSource"] == "curated"
    assert "qwen/qwen3.8-27b" in groq["availableModels"]


def test_choosing_a_model_the_provider_does_not_list_is_rejected(client, monkeypatch) -> None:
    _fake_live(monkeypatch)
    res = client.post(
        "/api/v1/auth/api-keys/provider-model",
        json={"provider": "gemini", "modelName": "gemini-9-imaginary"},
    )
    assert res.status_code == 422
    assert "not an available gemini model" in res.text

    # Nothing was saved.
    body = client.get("/api/v1/auth/api-keys/models-status").json()
    gemini = {p["id"]: p for p in body["providers"]}["gemini"]
    assert gemini["selectedModel"] is None


def test_unknown_list_still_accepts_well_formed_ids(client, monkeypatch) -> None:
    _fake_live(monkeypatch)
    res = client.post(
        "/api/v1/auth/api-keys/provider-model",
        json={"provider": "groq", "modelName": "qwen/qwen3.8-27b"},
    )
    assert res.status_code == 200
    bad = client.post(
        "/api/v1/auth/api-keys/provider-model",
        json={"provider": "groq", "modelName": "bad model id?"},
    )
    assert bad.status_code == 422


def test_public_list_urls_are_used_without_a_key() -> None:
    assert model_catalog._PUBLIC_LIST_URLS["openrouter"].startswith("https://openrouter.ai/")
