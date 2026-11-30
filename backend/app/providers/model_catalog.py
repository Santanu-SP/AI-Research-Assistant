"""Live list of chat models per provider, used by the model picker.

Each provider's "list models" endpoint is free to call (it never runs a
model), so we ask it which models exist and keep the answer for a few hours.
If the call fails or no key is set, the curated list in
``app.services.auth.api_keys.SUGGESTED_PROVIDER_MODELS`` is used instead.
"""

from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass
from time import monotonic
from typing import Any

import httpx

# Providers whose list-models endpoint works without a key.
_PUBLIC_LIST_URLS: dict[str, str] = {
    "openrouter": "https://openrouter.ai/api/v1/models",
    "cerebras": "https://api.cerebras.ai/public/v1/models",
    "vultr": "https://api.vultrinference.com/v1/models",
}

_BASE_URL_ATTR: dict[str, str] = {
    "gemini": "gemini_base_url",
    "groq": "groq_base_url",
    "openai": "openai_base_url",
    "claude": "claude_base_url",
    "grok": "grok_base_url",
    "openrouter": "openrouter_base_url",
    "cerebras": "cerebras_base_url",
    "mistral": "mistral_base_url",
    "vultr": "vultr_base_url",
}

_KEY_ATTR: dict[str, str] = {
    "gemini": "gemini_api_key",
    "groq": "groq_api_key",
    "openai": "openai_api_key",
    "claude": "claude_api_key",
    "grok": "grok_api_key",
    "openrouter": "openrouter_api_key",
    "cerebras": "cerebras_api_key",
    "mistral": "mistral_api_key",
    "vultr": "vultr_api_key",
}

# Model ids that are not text chat models (speech, images, safety filters, ...).
_NOT_CHAT_RE = re.compile(
    r"(whisper|tts|transcribe|speech|audio|realtime|embed|rerank|moderation|guard|"
    r"safeguard|image|imagen|veo|lyria|banana|robotics|computer-use|customtools|"
    r"orpheus|ocr|aqa|safety|antigravity|deep-research|dall-e|sora|vision-preview|"
    r"search-preview|codex|omni)",
    re.IGNORECASE,
)

FAILED_RESULT_TTL_SECONDS = 600.0


@dataclass(frozen=True)
class LiveModelList:
    provider: str
    # Chat models, newest/preferred first as the provider returned them.
    chat_models: tuple[str, ...]
    # Every id the provider reported (used to check a typed model id).
    all_models: frozenset[str]


_cache: dict[tuple[str, str], tuple[float, LiveModelList | None]] = {}
_cache_lock = threading.Lock()


def reset_model_catalog_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _is_chat_model(model_id: str) -> bool:
    return not _NOT_CHAT_RE.search(model_id)


def _parse_gemini(data: dict[str, Any]) -> LiveModelList:
    chat: list[str] = []
    every: set[str] = set()
    for item in data.get("models") or []:
        name = str(item.get("name") or "").removeprefix("models/")
        if not name:
            continue
        methods = item.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        every.add(name)
        if _is_chat_model(name) and (name.startswith("gemini-") or name.startswith("gemma-")):
            chat.append(name)
    return LiveModelList("gemini", tuple(chat), frozenset(every))


def _parse_openai_style(provider: str, data: dict[str, Any]) -> LiveModelList:
    chat: list[str] = []
    every: set[str] = set()
    for item in data.get("data") or []:
        model_id = str(item.get("id") or "").strip()
        if not model_id:
            continue
        if item.get("active") is False:  # Groq marks retired models this way.
            continue
        outputs = item.get("output_modalities")
        if isinstance(outputs, list) and outputs:
            kinds = {
                (o.get("type") if isinstance(o, dict) else str(o)) for o in outputs
            }
            if "text" not in kinds:
                continue
        arch = item.get("architecture")
        if isinstance(arch, dict):
            out_mods = arch.get("output_modalities")
            if isinstance(out_mods, list) and out_mods and "text" not in out_mods:
                continue
        every.add(model_id)
        if not _is_chat_model(model_id):
            continue
        if provider == "openrouter" and not (
            model_id.endswith(":free") or model_id == "openrouter/free"
        ):
            # The shared OpenRouter key should only offer free models.
            continue
        chat.append(model_id)
    if provider == "openrouter":
        every.add("openrouter/free")
        if "openrouter/free" not in chat:
            chat.insert(0, "openrouter/free")
    return LiveModelList(provider, tuple(chat), frozenset(every))


def _fetch(
    provider: str,
    settings: Any,
    api_key: str | None,
    client: httpx.Client | None,
    timeout_seconds: float,
) -> LiveModelList | None:
    headers: dict[str, str] = {}
    params: dict[str, str] = {}
    if provider == "gemini":
        if not api_key:
            return None
        base = str(getattr(settings, "gemini_base_url", "")).rstrip("/")
        url = f"{base}/models"
        headers["x-goog-api-key"] = api_key
        params["pageSize"] = "1000"
    elif provider == "claude":
        if not api_key:
            return None
        base = str(getattr(settings, "claude_base_url", "")).rstrip("/")
        url = f"{base}/models"
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
        params["limit"] = "100"
    elif api_key:
        base = str(getattr(settings, _BASE_URL_ATTR[provider], "")).rstrip("/")
        url = f"{base}/models"
        headers["Authorization"] = f"Bearer {api_key}"
    elif provider in _PUBLIC_LIST_URLS:
        url = _PUBLIC_LIST_URLS[provider]
    else:
        return None

    try:
        if client is not None:
            response = client.get(url, headers=headers, params=params, timeout=timeout_seconds)
        else:
            with httpx.Client(timeout=timeout_seconds) as temp:
                response = temp.get(url, headers=headers, params=params)
    except httpx.HTTPError:
        return None
    if response.status_code >= 400:
        return None
    try:
        data = response.json()
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    if provider == "gemini":
        result = _parse_gemini(data)
    else:
        result = _parse_openai_style(provider, data)
    if not result.all_models:
        return None
    return result


def get_live_models(
    provider: str,
    settings: Any,
    *,
    client: httpx.Client | None = None,
    timeout_seconds: float = 3.0,
) -> LiveModelList | None:
    """Return the provider's current chat models, or None when unknown.

    Uses the server key from settings (or a public endpoint) and caches the
    answer for ``model_catalog_cache_hours``; failed lookups are retried after
    10 minutes.
    """
    if provider not in _BASE_URL_ATTR:
        return None
    if not bool(getattr(settings, "model_catalog_live_enabled", True)):
        return None
    if getattr(settings, "app_environment", None) == "test":
        return None
    api_key = getattr(settings, _KEY_ATTR[provider], None) or None
    key_tag = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12] if api_key else "-"
    cache_key = (provider, key_tag)
    ttl = float(getattr(settings, "model_catalog_cache_hours", 6.0)) * 3600.0
    now = monotonic()
    with _cache_lock:
        cached = _cache.get(cache_key)
    if cached is not None:
        stored_at, value = cached
        limit = ttl if value is not None else min(ttl, FAILED_RESULT_TTL_SECONDS)
        if now - stored_at < limit:
            return value
    value = _fetch(provider, settings, api_key, client, timeout_seconds)
    with _cache_lock:
        _cache[cache_key] = (monotonic(), value)
    return value


def pick_suggested_models(
    curated: list[str],
    live: LiveModelList | None,
    *,
    server_default: str | None,
    minimum: int = 4,
    maximum: int = 6,
) -> list[str]:
    """Build a short, stable list of working models for the picker.

    Order: server default, then curated picks the provider still lists, then
    other live chat models to reach ``minimum``. Without a live list the
    curated list is returned unchanged.
    """
    ordered: list[str] = []

    def add(model: str | None) -> None:
        cleaned = (model or "").strip()
        if cleaned and cleaned not in ordered:
            ordered.append(cleaned)

    if live is None:
        add(server_default)
        for item in curated:
            add(item)
        return ordered[: max(maximum, len(curated) + 1)]

    if server_default and server_default in live.all_models:
        add(server_default)
    for item in curated:
        if item in live.chat_models or (
            live.provider != "openrouter" and item in live.all_models
        ):
            add(item)
    for item in live.chat_models:
        if len(ordered) >= minimum:
            break
        add(item)
    if not ordered:
        add(server_default)
    return ordered[:maximum]


def is_known_model(live: LiveModelList | None, model_name: str) -> bool | None:
    """True/False when the live list can tell, None when it can't."""
    if live is None:
        return None
    return model_name in live.all_models
