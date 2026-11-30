"""Query normalization and intent routing for Controlled Discovery.

Classifies a question into ``scholarly``, ``news_web``, or ``general`` so
business, current-events, and general web questions are not crowded out by
academic papers, and optionally uses a fast LLM pass to fix typos and
condense multi-part questions into clean search keywords.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import re
from typing import Literal

from app.core.config import Settings
from app.providers.base import LLMRequest
from app.providers.router import get_cached_router_for_settings

logger = logging.getLogger(__name__)

DiscoveryQueryIntent = Literal["scholarly", "news_web", "general"]
_VALID_INTENTS: frozenset[str] = frozenset({"scholarly", "news_web", "general"})

_NEWS_WEB_SIGNAL_RE = re.compile(
    r"\b(?:"
    r"deal|merger|mergers|acquisition|acquisitions|acquire|acquired|partnership|partnerships|"
    r"joint\s+venture|stake|ipo|valuation|crore|crores|lakh|lakhs|"
    r"share\s+price|stock|stocks|ceo|cfo|announced|announcement|"
    r"tariff|tariffs|sanction|sanctions|election|elections|war|conflict|ceasefire|"
    r"tyre|tyres|cricket|ipl|"
    r"box\s+office|latest\s+news|breaking|headline|headlines|rumour|rumor|news"
    r")\b",
    re.IGNORECASE,
)

_SCHOLARLY_SIGNAL_RE = re.compile(
    r"\b(?:"
    r"paper|papers|study|studies|clinical|trial|trials|meta-analysis|"
    r"systematic\s+review|peer-reviewed|doi|arxiv|pubmed|algorithm|algorithms|"
    r"neural|transformer|transformers|attention|theorem|proof|genome|protein|"
    r"pharmacokinetics|pathophysiology|biomarker|biomarkers|in\s+vitro|in\s+vivo|"
    r"randomized|randomised|etiology|epidemiology"
    r")\b",
    re.IGNORECASE,
)

_REWRITE_SYSTEM_PROMPT = """Rewrite the user's question into a clean search query and classify its intent.

Return ONLY valid JSON with two fields:
{"query": "<3 to 8 search keywords>", "intent": "scholarly" | "news_web" | "general"}

Rules:
- Fix obvious spelling typos (for example "Appolo" -> "Apollo", "del" -> "deal").
- Preserve all named entities, companies, people, products, and places.
- Remove filler words ("tell me about", "what is", "why happened").
- Intent meanings:
  - "scholarly": academic research, scientific papers, medicine, biology, math, CS theory.
  - "news_web": companies, deals, partnerships, stocks, markets, politics, wars, current events.
  - "general": software docs, products, how-tos, encyclopedic topics."""

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


@dataclass(frozen=True)
class DiscoveryQueryPlan:
    """Normalized query and routing intent for Controlled Discovery."""

    search_query: str
    intent: DiscoveryQueryIntent


def classify_query_intent(query: str) -> DiscoveryQueryIntent:
    """Heuristically classify a query as scholarly, news_web, or general."""
    cleaned = " ".join((query or "").split()).strip()
    if not cleaned:
        return "general"
    has_scholarly = bool(_SCHOLARLY_SIGNAL_RE.search(cleaned))
    has_news_web = bool(_NEWS_WEB_SIGNAL_RE.search(cleaned))
    if has_scholarly and not has_news_web:
        return "scholarly"
    if has_news_web and not has_scholarly:
        return "news_web"
    return "general"


def _parse_rewrite_payload(raw_text: str, fallback_query: str) -> DiscoveryQueryPlan | None:
    cleaned = _JSON_FENCE_RE.sub("", (raw_text or "").strip()).strip()
    match = _JSON_OBJECT_RE.search(cleaned)
    if not match:
        return None
    try:
        payload = json.loads(match.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None

    raw_query = " ".join(str(payload.get("query") or "").split()).strip()
    if not raw_query or len(raw_query) > 160:
        return None

    raw_intent = str(payload.get("intent") or "").strip().lower()
    intent: DiscoveryQueryIntent = (
        raw_intent  # type: ignore[assignment]
        if raw_intent in _VALID_INTENTS
        else classify_query_intent(raw_query or fallback_query)
    )
    return DiscoveryQueryPlan(search_query=raw_query, intent=intent)


def rewrite_discovery_query(
    raw_query: str,
    settings: Settings | None = None,
    *,
    router=None,
) -> DiscoveryQueryPlan:
    """Fix typos and classify discovery intent via a fast best-effort LLM call.

    Falls back immediately to deterministic heuristic classification whenever
    query rewriting is disabled, in test environments, for direct URLs/vague
    queries, or on any LLM error/timeout.
    """
    from app.services.discovery.providers import extract_query_urls, is_vague_discovery_query

    cleaned = " ".join((raw_query or "").split()).strip()
    heuristic_intent = classify_query_intent(cleaned)
    fallback = DiscoveryQueryPlan(search_query=cleaned or raw_query, intent=heuristic_intent)

    if not cleaned or extract_query_urls(cleaned) or is_vague_discovery_query(cleaned):
        return fallback
    if settings is None or not settings.discovery_query_rewrite_enabled:
        return fallback
    if router is None and settings.app_environment == "test":
        return fallback
    if router is None and settings.generation_runtime.strip().lower() != "router":
        return fallback

    try:
        active_router = router or get_cached_router_for_settings(settings)
        response = active_router.generate(
            LLMRequest(
                system_prompt=_REWRITE_SYSTEM_PROMPT,
                user_prompt=cleaned[:400],
                max_tokens=80,
                temperature=0.0,
                timeout_seconds=4.0,
                provider_timeout_seconds=4.0,
                primary_timeout_seconds=4.0,
                allow_sticky_fallback=True,
            ),
            local_fallback_enabled=False,
        )
        parsed = _parse_rewrite_payload(response.content, cleaned)
        if parsed is not None:
            return parsed
    except Exception as exc:
        logger.debug("Discovery query rewrite skipped; using heuristic plan (%s)", exc)

    return fallback
