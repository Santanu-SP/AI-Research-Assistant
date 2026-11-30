"""Unit, integration, and end-to-end tests for Controlled Discovery."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from uuid import UUID

from fastapi.testclient import TestClient
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.domain.documents import ContentLevel, DocumentStatus, DocumentType, SourceType
from app.models.document import Document, DocumentChunk
from app.models.report import Source
from app.models.research import Research
from app.services.discovery import providers as discovery_providers
from app.services.discovery import service as discovery_service
from app.schemas.discovery import DiscoverySearchResponse
from app.services.documents.storage import LocalDocumentStorage
from app.services.ingestion import pipeline as ingestion_service
from app.services.rag import query as rag_service
from conftest import FRONTEND_HEADERS
from test_architecture_upgrade import DeterministicEmbeddingService, KeywordAwareReranker
from test_documents_api import make_pdf


_ARXIV_ATOM_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/1706.03762v7</id>
    <published>2017-06-12T00:00:00Z</published>
    <title>Attention Is All You Need</title>
    <summary>The dominant sequence transduction models are based on complex recurrent or convolutional neural networks. We propose a new simple network architecture, the Transformer.</summary>
    <author><name>Ashish Vaswani</name></author>
    <author><name>Noam Shazeer</name></author>
    <arxiv:doi>10.48550/arXiv.1706.03762</arxiv:doi>
    <link rel="alternate" type="text/html" href="http://arxiv.org/abs/1706.03762v7"/>
    <link title="pdf" rel="related" type="application/pdf" href="http://arxiv.org/pdf/1706.03762v7"/>
  </entry>
</feed>
"""


def _build_mock_transport(
    *,
    pdf_bytes: bytes,
    fail_wikipedia: bool = False,
    paywall_pdf_urls: set[str] | None = None,
    requested_urls: list[str] | None = None,
) -> httpx.MockTransport:
    paywalled = paywall_pdf_urls or set()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if requested_urls is not None:
            requested_urls.append(url)
        if url.startswith("https://api.semanticscholar.org/"):
            return httpx.Response(200, json={"data": []})
        if url.startswith("https://www.ebi.ac.uk/europepmc/"):
            return httpx.Response(200, json={"resultList": {"result": []}})

        if url in paywalled:
            return httpx.Response(403, text="Subscription required")

        if url.startswith("https://api.openalex.org/works"):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W2626778328",
                            "doi": "https://doi.org/10.5555/3295222.3295349",
                            "title": "Attention Is All You Need",
                            "publication_year": 2017,
                            "cited_by_count": 98000,
                            "type": "article",
                            "open_access": {"is_oa": True, "oa_url": "https://arxiv.org/pdf/1706.03762.pdf"},
                            "best_oa_location": {
                                "landing_page_url": "https://papers.nips.cc/paper/7181-attention-is-all-you-need",
                                "pdf_url": "https://arxiv.org/pdf/1706.03762.pdf",
                            },
                            "primary_location": {
                                "landing_page_url": "https://papers.nips.cc/paper/7181-attention-is-all-you-need",
                                "source": {"display_name": "NeurIPS"},
                            },
                            "authorships": [
                                {"author": {"display_name": "Ashish Vaswani"}},
                                {"author": {"display_name": "Noam Shazeer"}},
                            ],
                            "abstract_inverted_index": {
                                "Transformer": [0],
                                "self-attention": [1],
                                "replaces": [2],
                                "recurrence": [3],
                                "completely.": [4],
                            },
                        }
                    ]
                },
            )

        if url.startswith("https://api.crossref.org/works"):
            return httpx.Response(
                200,
                json={
                    "message": {
                        "items": [
                            {
                                "DOI": "10.5555/3295222.3295349",
                                "title": ["Attention Is All You Need"],
                                "author": [{"given": "Ashish", "family": "Vaswani"}],
                                "published-print": {"date-parts": [[2017]]},
                                "container-title": ["NeurIPS"],
                                "abstract": "<jats:p>A longer Crossref verified abstract about self-attention sequence transduction models.</jats:p>",
                                "is-referenced-by-count": 42000,
                                "URL": "https://doi.org/10.5555/3295222.3295349",
                                "type": "proceedings-article",
                            },
                            {
                                "DOI": "10.1000/paywalled.study",
                                "title": ["Paywalled Clinical Study"],
                                "author": [{"given": "Grace", "family": "Hopper"}],
                                "published-online": {"date-parts": [[2023]]},
                                "container-title": ["Journal of Verified Science"],
                                "abstract": "<jats:p>Randomized clinical findings demonstrating measurable reliability gains from curated evidence.</jats:p>",
                                "is-referenced-by-count": 125,
                                "URL": "https://publisher.example.org/study",
                                "type": "journal-article",
                                "link": [
                                    {
                                        "URL": "https://publisher.example.org/paywalled.pdf",
                                        "content-type": "application/pdf",
                                    }
                                ],
                            },
                        ]
                    }
                },
            )

        if url.startswith("https://export.arxiv.org/api/query"):
            return httpx.Response(200, text=_ARXIV_ATOM_SAMPLE)

        if url.startswith("https://en.wikipedia.org/w/api.php"):
            if fail_wikipedia:
                return httpx.Response(503, text="Wikipedia maintenance")
            return httpx.Response(
                200,
                json={
                    "query": {
                        "pages": {
                            "12345": {
                                "index": 1,
                                "title": "Transformer (deep learning architecture)",
                                "extract": "A transformer is a deep learning architecture developed by researchers at Google and based on the multi-head attention mechanism.",
                                "fullurl": "https://en.wikipedia.org/wiki/Transformer_(deep_learning_architecture)",
                            }
                        }
                    }
                },
            )

        if url.startswith("https://arxiv.org/pdf/"):
            return httpx.Response(200, content=pdf_bytes, headers={"content-type": "application/pdf"})

        if url.startswith("https://en.wikipedia.org/wiki/") or url.startswith("https://r.jina.ai/"):
            return httpx.Response(
                200,
                text="<html><head><title>Transformer</title></head><body><main><h1>Overview</h1><p>A transformer uses self-attention across all sequence positions.</p></main></body></html>",
                headers={"content-type": "text/html"},
            )

        return httpx.Response(404, text="Not found")

    return httpx.MockTransport(handler)


class _CitedGenerator:
    def __init__(self) -> None:
        self.calls = 0

    def generate(self, question: str, evidence, **_kwargs) -> str:
        self.calls += 1
        assert len(evidence) >= 1
        return f"Self-attention replaces recurrence in Transformer models [{evidence[0].source_id}]."


def test_provider_normalization_deduplication_and_partial_outage() -> None:
    assert discovery_providers.normalize_doi("https://doi.org/10.1000/XYZ.") == "10.1000/xyz"
    assert discovery_providers.strip_jats_xml("<jats:p>Hello &amp; <b>world</b>.</jats:p>") == "Hello & world ."
    assert (
        discovery_providers.reconstruct_openalex_abstract({"Self": [0], "attention": [1], "works": [2]})
        == "Self attention works"
    )
    assert discovery_providers.is_trusted_domain("en.wikipedia.org") is True
    assert discovery_providers.is_trusted_domain("stanford.edu") is True
    assert discovery_providers.is_trusted_domain("random-seo-blog.biz") is False

    transport = _build_mock_transport(pdf_bytes=make_pdf("Transformer self-attention"), fail_wikipedia=True)
    with httpx.Client(transport=transport) as mock_client:
        outcome = discovery_providers.search_curated_sources(
            "transformer attention",
            scope="all",
            limit=8,
            client=mock_client,
        )

    assert len(outcome.provider_errors) == 1
    assert "wikipedia" in outcome.provider_errors[0].lower()

    titles = [item.title for item in outcome.items]
    # OpenAlex + Crossref (same DOI) + arXiv (normalized identical title) deduplicate into one canonical entry!
    assert titles.count("Attention Is All You Need") == 1
    attention = next(item for item in outcome.items if item.title == "Attention Is All You Need")
    assert attention.provider == "openalex"
    assert attention.trust_tier == "peer-reviewed"
    assert attention.open_access_pdf_url == "https://arxiv.org/pdf/1706.03762"
    assert attention.content_level == ContentLevel.FULL_TEXT
    assert attention.abstract is not None and "sequence transduction models" in attention.abstract

    paywalled = next(item for item in outcome.items if item.title == "Paywalled Clinical Study")
    assert paywalled.doi == "10.1000/paywalled.study"
    assert paywalled.publisher == "Journal of Verified Science"


def test_import_enforces_ssrf_oa_pdf_full_text_and_abstract_fallback(
    client: TestClient,
    db_session: Session,
    upload_dir: Path,
    test_settings: Settings,
    monkeypatch,
) -> None:
    test_settings.embedding_enabled = True
    test_settings.allow_sqlite_retrieval_fallback = True
    embeddings = DeterministicEmbeddingService()
    monkeypatch.setattr(ingestion_service, "embedding_service_for", lambda _s: embeddings)

    me = client.get("/api/v1/auth/me").json()
    user_id = UUID(me["id"])

    requested_urls: list[str] = []
    pdf_bytes = make_pdf(
        "1 INTRODUCTION\nTransformers compute scaled dot-product self-attention across sequence tokens.",
        title="Attention Is All You Need",
    )
    transport = _build_mock_transport(
        pdf_bytes=pdf_bytes,
        paywall_pdf_urls={"https://publisher.example.org/paywalled.pdf"},
        requested_urls=requested_urls,
    )

    from app.schemas.discovery import DiscoveredSourceCandidate

    ssrf_candidate = DiscoveredSourceCandidate(
        candidate_id="openalex-ssrf",
        provider="openalex",
        trust_tier="peer-reviewed",
        source_type=SourceType.OPENALEX,
        content_level=ContentLevel.FULL_TEXT,
        title="Internal Secret",
        url="https://example.org/paper",
        open_access_pdf_url="http://127.0.0.1/secret.pdf",
        abstract="Fallback text should never execute when PDF URL is unsafe SSRF.",
    )
    oa_candidate = DiscoveredSourceCandidate(
        candidate_id="openalex-oa",
        provider="openalex",
        trust_tier="peer-reviewed",
        source_type=SourceType.OPENALEX,
        content_level=ContentLevel.FULL_TEXT,
        title="Attention Is All You Need",
        authors=["Ashish Vaswani"],
        publication_year=2017,
        publisher="NeurIPS",
        doi="10.5555/3295222.3295349",
        openalex_id="W2626778328",
        url="https://papers.nips.cc/paper/7181-attention-is-all-you-need",
        open_access_pdf_url="https://arxiv.org/pdf/1706.03762.pdf",
        abstract="Fallback abstract.",
        is_open_access=True,
    )
    paywalled_candidate = DiscoveredSourceCandidate(
        candidate_id="crossref-paywall",
        provider="crossref",
        trust_tier="peer-reviewed",
        source_type=SourceType.CROSSREF,
        content_level=ContentLevel.FULL_TEXT,
        title="Paywalled Clinical Study",
        authors=["Grace Hopper"],
        publication_year=2023,
        publisher="Journal of Verified Science",
        doi="10.1000/paywalled.study",
        crossref_id="10.1000/paywalled.study",
        url="https://publisher.example.org/study",
        open_access_pdf_url="https://publisher.example.org/paywalled.pdf",
        abstract="Randomized clinical findings demonstrating measurable reliability gains from curated evidence.",
        is_open_access=False,
    )

    storage = LocalDocumentStorage(upload_dir, test_settings.document_max_upload_bytes)
    with httpx.Client(transport=transport) as mock_client:
        result = discovery_service.import_discovered_sources(
            db_session,
            [ssrf_candidate, oa_candidate, paywalled_candidate],
            storage=storage,
            settings=test_settings,
            user_id=user_id,
            fetch_full_text=True,
            embeddings=embeddings,
            client=mock_client,
        )

    assert not any("127.0.0.1" in u for u in requested_urls)
    assert len(result.failed) == 1
    assert "Private" in result.failed[0].reason or "loopback" in result.failed[0].reason

    assert result.imported_count == 2
    assert len(result.documents) == 2

    oa_doc, abstract_doc = result.documents
    assert oa_doc.status == DocumentStatus.INDEXED
    assert oa_doc.file_type == DocumentType.PDF
    assert oa_doc.content_level == ContentLevel.FULL_TEXT
    assert (oa_doc.canonical_metadata or {}).get("publisher") == "NeurIPS"
    assert oa_doc.publication_year == 2017

    assert abstract_doc.status == DocumentStatus.INDEXED
    assert abstract_doc.file_type == DocumentType.WEB
    assert abstract_doc.content_level == ContentLevel.ABSTRACT
    chunks = list(db_session.scalars(select(DocumentChunk).where(DocumentChunk.document_id == abstract_doc.id)))
    assert len(chunks) >= 1
    assert "Randomized clinical findings" in chunks[0].text
    # The stored file holds the text that was read, not just the link.
    abstract_row = db_session.get(Document, abstract_doc.id)
    assert abstract_row is not None
    stored_text = storage.path_for(abstract_row.stored_name).read_text(encoding="utf-8")
    assert "Randomized clinical findings" in stored_text
    assert abstract_row.size == len(stored_text.encode("utf-8"))
    assert abstract_row.size > len("https://publisher.example.org/study")


def test_discovery_api_library_annotation_reuse_and_project_isolation(
    client: TestClient,
    test_app,
    monkeypatch,
) -> None:
    pdf_bytes = make_pdf("Self-attention replaces recurrent connections cleanly.")
    transport = _build_mock_transport(pdf_bytes=pdf_bytes)
    real_client = httpx.Client

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: real_client(transport=transport),
    )

    status_res = client.get("/api/v1/discovery/status")
    assert status_res.status_code == 200
    assert status_res.json()["enabled"] is True

    search_res = client.post(
        "/api/v1/discovery/search",
        json={"query": "Attention Is All You Need", "scope": "all", "limit": 8},
    )
    assert search_res.status_code == 200, search_res.text
    items = search_res.json()["items"]
    assert len(items) >= 2
    assert all(item["alreadyInLibrary"] is False for item in items)

    chosen = next(item for item in items if item["title"] == "Attention Is All You Need")
    first_import = client.post(
        "/api/v1/discovery/import",
        json={"items": [chosen], "fetchFullText": True},
    )
    assert first_import.status_code == 201, first_import.text
    import_body = first_import.json()
    assert import_body["importedCount"] == 1
    assert import_body["reusedCount"] == 0
    doc_id = import_body["documents"][0]["id"]

    # Searching again must mark the same source as alreadyInLibrary with its documentId.
    search_again = client.post(
        "/api/v1/discovery/search",
        json={"query": "Attention Is All You Need", "scope": "all"},
    )
    assert search_again.status_code == 200
    matched = next(item for item in search_again.json()["items"] if item["title"] == "Attention Is All You Need")
    assert matched["alreadyInLibrary"] is True
    assert matched["existingDocumentId"] == doc_id

    # Importing again idempotently reuses the existing indexed document.
    second_import = client.post(
        "/api/v1/discovery/import",
        json={"items": [chosen], "fetchFullText": True},
    )
    assert second_import.status_code == 201
    assert second_import.json()["importedCount"] == 0
    assert second_import.json()["reusedCount"] == 1
    assert second_import.json()["documents"][0]["id"] == doc_id

    # Foreign project isolation: user B's project returns 404 for user A.
    with TestClient(test_app, headers=FRONTEND_HEADERS) as other_client:
        reg = other_client.post(
            "/api/v1/auth/register",
            json={"name": "Other", "email": "other-disc@example.com", "password": "other-password-123"},
        )
        assert reg.status_code == 201
        login = other_client.post(
            "/api/v1/auth/login",
            json={"email": "other-disc@example.com", "password": "other-password-123"},
        )
        assert login.status_code == 200
        foreign_proj = other_client.post("/api/v1/projects", json={"name": "Secret Project"}).json()

    forbidden_search = client.post(
        "/api/v1/discovery/search",
        json={"query": "Attention", "projectId": foreign_proj["id"]},
    )
    assert forbidden_search.status_code == 404

    forbidden_import = client.post(
        "/api/v1/discovery/import",
        json={"items": [chosen], "projectId": foreign_proj["id"]},
    )
    assert forbidden_import.status_code == 404


def test_auto_discover_opt_in_end_to_end_and_default_guard(
    client: TestClient,
    db_session: Session,
    monkeypatch,
) -> None:
    # Default mode without autoDiscover still enforces explicit local document requirement.
    blocked = client.post(
        "/api/v1/research/query",
        json={"query": "What is self-attention?", "documentIds": [], "autoDiscover": False},
    )
    assert blocked.status_code == 422
    assert blocked.json()["error"]["code"] == "research_documents_required"

    settings = client.app.state.settings
    settings.embedding_enabled = True
    settings.allow_sqlite_retrieval_fallback = True
    embeddings = DeterministicEmbeddingService()
    monkeypatch.setattr("app.services.ingestion.pipeline.embedding_service_for", lambda _s: embeddings)
    monkeypatch.setattr("app.services.rag.retrieval.embedding_service_for", lambda _s: embeddings)
    monkeypatch.setattr(rag_service, "reranker_service_for", lambda _s: KeywordAwareReranker())
    generator = _CitedGenerator()
    monkeypatch.setattr(rag_service, "generation_service_for", lambda _s: generator)

    pdf_bytes = make_pdf(
        "1 INTRODUCTION\nSelf-attention replaces recurrence in Transformer models and improves parallelization.",
        title="Attention Is All You Need",
    )
    transport = _build_mock_transport(pdf_bytes=pdf_bytes)
    real_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: real_client(transport=transport),
    )

    response = client.post(
        "/api/v1/research/query",
        json={
            "query": "How does self-attention work in Transformer models?",
            "documentIds": [],
            "autoDiscover": True,
            "discoveryScope": "scholarly",
            "researchDepth": "quick",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert generator.calls == 1
    assert body["insufficientEvidence"] is False
    assert len(body["citations"]) >= 1
    first_citation = body["citations"][0]
    assert first_citation["url"] is not None
    assert first_citation["publisher"] is not None
    assert first_citation["year"] is not None

    research_id = UUID(body["researchId"])
    record = db_session.get(Research, research_id)
    assert record is not None
    assert record.documents_scoped is True
    assert len(record.document_ids) >= 1

    sources = list(
        db_session.scalars(select(Source).where(Source.research_id == research_id).order_by(Source.number))
    )
    assert len(sources) >= 1
    assert sources[0].source_type.value == "peer-reviewed"
    assert sources[0].publisher == "NeurIPS"
    assert sources[0].year == 2017
    assert sources[0].doi == "10.5555/3295222.3295349"
    assert sources[0].url is not None


def test_auto_discover_job_returns_at_once_and_discovers_in_the_background(
    client: TestClient,
    db_session: Session,
    monkeypatch,
) -> None:
    settings = client.app.state.settings
    settings.embedding_enabled = True
    settings.allow_sqlite_retrieval_fallback = True
    embeddings = DeterministicEmbeddingService()
    monkeypatch.setattr("app.services.ingestion.pipeline.embedding_service_for", lambda _s: embeddings)
    monkeypatch.setattr("app.services.rag.retrieval.embedding_service_for", lambda _s: embeddings)
    monkeypatch.setattr(rag_service, "reranker_service_for", lambda _s: KeywordAwareReranker())
    generator = _CitedGenerator()
    monkeypatch.setattr(rag_service, "generation_service_for", lambda _s: generator)

    pdf_bytes = make_pdf(
        "1 INTRODUCTION\nSelf-attention replaces recurrence in Transformer models and improves parallelization.",
        title="Attention Is All You Need",
    )
    requested_urls: list[str] = []
    transport = _build_mock_transport(pdf_bytes=pdf_bytes, requested_urls=requested_urls)
    real_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: real_client(transport=transport),
    )

    queued = client.post(
        "/api/v1/research/jobs",
        json={
            "query": "How does self-attention work in Transformer models?",
            "autoDiscover": True,
            "discoveryScope": "scholarly",
        },
    )
    assert queued.status_code == 202, queued.text
    research_id = queued.json()["id"]
    # Nothing is searched or downloaded while the request is open.
    assert requested_urls == []
    assert generator.calls == 0
    record = db_session.get(Research, UUID(research_id))
    assert record is not None
    assert record.discovery_scope == "scholarly"
    assert record.documents_scoped is False

    progress = client.get(f"/api/v1/research/{research_id}/status").json()
    assert progress["status"] == "researching"
    assert progress["autoDiscover"] is True
    titles = [step["title"] for step in progress["steps"]]
    assert "Finding sources" in titles

    assert client.app.state.job_worker.run_until_empty() == 1
    assert requested_urls
    assert generator.calls == 1
    progress = client.get(f"/api/v1/research/{research_id}/status").json()
    assert progress["status"] == "completed"

    db_session.expire_all()
    record = db_session.get(Research, UUID(research_id))
    assert record.documents_scoped is True
    assert len(record.document_ids) >= 1
    report = client.get(f"/api/v1/research/{research_id}/report").json()
    assert report["report"]["sourceCount"] >= 1


def test_auto_discover_job_that_finds_nothing_fails_on_the_progress_page(
    client: TestClient,
    monkeypatch,
) -> None:
    def no_results(_session, *, query, scope, **_kwargs):
        return DiscoverySearchResponse(query=query, scope=scope, items=[])

    monkeypatch.setattr(discovery_service, "search_and_annotate", no_results)

    queued = client.post(
        "/api/v1/research/jobs",
        json={"query": "Something nobody has written about?", "autoDiscover": True},
    )
    assert queued.status_code == 202, queued.text
    research_id = queued.json()["id"]

    client.app.state.job_worker.run_until_empty()
    progress = client.get(f"/api/v1/research/{research_id}/status").json()
    assert progress["status"] == "failed"
    assert progress["failureReason"] == "no_discoverable_sources"
    failed_steps = [step for step in progress["steps"] if step["status"] == "failed"]
    assert [step["id"] for step in failed_steps] == ["searching_sources"]


def test_auto_discover_job_is_refused_up_front_when_discovery_is_off(client: TestClient) -> None:
    client.app.state.settings.discovery_enabled = False
    response = client.post(
        "/api/v1/research/jobs",
        json={"query": "How does self-attention work?", "autoDiscover": True},
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "discovery_disabled"


def test_query_distillation_relevance_scoring_and_wikipedia_sections() -> None:
    assert (
        discovery_providers.distill_search_query(
            "tell me about lithium carbonate usage in medical terms, how it works?"
        )
        == "lithium carbonate medical"
    )
    assert (
        discovery_providers.distill_search_query("attention is all you need")
        == "attention is all you need"
    )

    from app.schemas.discovery import DiscoveredSourceCandidate

    off_topic = DiscoveredSourceCandidate(
        candidate_id="oa-offtopic",
        provider="openalex",
        trust_tier="peer-reviewed",
        source_type=SourceType.OPENALEX,
        content_level=ContentLevel.FULL_TEXT,
        title="Self-Tracking for Health and the Quantified Self",
        abstract="Digital health tracking applications in general care.",
        url="https://example.org/offtopic",
        citation_count=50000,
    )
    wiki_medical = DiscoveredSourceCandidate(
        candidate_id="wiki-lithium",
        provider="wikipedia",
        trust_tier="institutional",
        source_type=SourceType.WEB_PAGE,
        content_level=ContentLevel.WEB_PAGE,
        title="Lithium carbonate",
        abstract="Lithium carbonate is used medically as a mood stabilizer in bipolar disorder.",
        url="https://en.wikipedia.org/wiki/Lithium_carbonate",
    )
    core_terms = {"lithium", "carbonate", "medical"}
    subject_terms = {"lithium", "carbonate"}
    assert discovery_providers._score_candidate(
        wiki_medical, core_terms, subject_terms, "lithium carbonate"
    ) > discovery_providers._score_candidate(
        off_topic, core_terms, subject_terms, "lithium carbonate"
    )

    parsed_wiki = discovery_service._parse_wikipedia_extract(
        wiki_medical,
        "Lead intro paragraph explaining mood stabilization.\n\n"
        "== Medical uses ==\nLithium carbonate treats acute mania and bipolar disorder.\n\n"
        "== References ==\n1. Citation should be skipped.",
        document_id=UUID("11111111-1111-1111-1111-111111111111"),
        ingestion_version="v1",
        chunk_size=1000,
        overlap=100,
    )
    assert parsed_wiki is not None
    headings = [node.section for node in parsed_wiki.nodes]
    assert "Medical uses" in headings
    assert "References" not in headings


def test_reputable_news_rss_multi_part_distillation_and_contradiction_prompt(
    tmp_path: Path,
) -> None:
    from app.schemas.rag import EvidenceItem
    from app.services.documents.storage import R2DocumentStorage
    from app.services.rag import query as query_mod
    from app.services.rag.generation import build_grounding_prompt

    # Multi-part news/historical question distills cleanly without conversational/temporal noise.
    assert (
        discovery_providers.distill_search_query(
            "Why Israel and Iran war happening? What is the historical reason behind it? What is the latest news about it?"
        )
        == "israel iran war"
    )

    bing_rss = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0" xmlns:News="http://schemas.microsoft.com/news/2008">
      <channel>
        <item>
          <title>Israel and Iran trade strikes amid regional escalation</title>
          <link>https://www.bing.com/news/apiclick.aspx?url=https%3A%2F%2Fwww.reuters.com%2Fworld%2Fmiddle-east%2Fisrael-iran-strikes&amp;tid=1</link>
          <description>Officials gave conflicting casualty estimates following overnight strikes.</description>
          <pubDate>Tue, 24 Nov 2026 01:00:00 GMT</pubDate>
          <News:Source>Reuters</News:Source>
        </item>
        <item>
          <title>Random Unverified Blog Post About Rumors</title>
          <link>https://random-gossip-blog.example.com/post</link>
          <description>Unverified rumor post that should be filtered out.</description>
          <pubDate>Tue, 24 Nov 2026 01:00:00 GMT</pubDate>
          <News:Source>Random Gossip Blog</News:Source>
        </item>
      </channel>
    </rss>"""

    google_rss = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0">
      <channel>
        <item>
          <title>Diplomatic rift deepens over Iran-Israel conflict - Al Jazeera</title>
          <link>https://news.google.com/rss/articles/CBMiTestArticle</link>
          <pubDate>Mon, 23 Nov 2026 12:00:00 GMT</pubDate>
          <description>&lt;a href="https://news.google.com/rss/articles/CBMiTestArticle"&gt;Diplomatic rift deepens&lt;/a&gt; Al Jazeera</description>
          <source url="https://www.aljazeera.com">Al Jazeera</source>
        </item>
      </channel>
    </rss>"""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://www.bing.com/news/search"):
            return httpx.Response(200, text=bing_rss)
        if url.startswith("https://news.google.com/rss/search"):
            return httpx.Response(200, text=google_rss)
        return httpx.Response(404, text="Not found")

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_client:
        news_items = discovery_providers.search_reputable_news(
            "israel iran war",
            limit=4,
            client=mock_client,
        )

    assert [item.publisher for item in news_items] == ["Reuters", "Al Jazeera"]
    # News is labelled as news, not as Wikipedia or an institution.
    assert {item.provider for item in news_items} == {"news"}
    assert {item.trust_tier for item in news_items} == {"news"}
    assert news_items[0].url == "https://www.reuters.com/world/middle-east/israel-iran-strikes"
    assert "conflicting casualty estimates" in (news_items[0].abstract or "")
    assert news_items[0].publication_year == 2026
    assert news_items[1].title == "Diplomatic rift deepens over Iran-Israel conflict"

    # Source selection interleaves scholarly, Wikipedia, and reputable news sources under scope="all".
    wiki_cand = discovery_providers.DiscoveredSourceCandidate(
        candidate_id="wiki-1",
        provider="wikipedia",
        trust_tier="institutional",
        source_type=SourceType.WEB_PAGE,
        content_level=ContentLevel.WEB_PAGE,
        title="Iran-Israel proxy conflict",
        publisher="Wikipedia",
        abstract="Historical background on the Iran-Israel conflict.",
        url="https://en.wikipedia.org/wiki/Iran%E2%80%93Israel_proxy_conflict",
    )
    scholarly_cands = [
        discovery_providers.DiscoveredSourceCandidate(
            candidate_id=f"oa-{i}",
            provider="openalex",
            trust_tier="peer-reviewed",
            source_type=SourceType.OPENALEX,
            content_level=ContentLevel.ABSTRACT,
            title=f"Academic Paper {i}",
            publisher="Journal",
            abstract="Peer reviewed historical analysis.",
            url=f"https://doi.org/10.1000/test.{i}",
        )
        for i in range(3)
    ]
    diversified = query_mod._select_diverse_discovery_candidates(
        [*scholarly_cands, wiki_cand, *news_items],
        scope="all",
    )
    first_three_publishers = [item.publisher for item in diversified[:3]]
    assert "Reuters" in first_three_publishers
    assert "Wikipedia" in first_three_publishers
    assert "Journal" in first_three_publishers

    # R2 endpoint normalization strips trailing /{bucket} and whitespace/quotes, and discovery keeps local copy on R2 error.
    r2 = R2DocumentStorage(
        tmp_path / "uploads",
        1024 * 1024,
        bucket_name="research-documents",
        access_key_id="access-key",
        secret_access_key="secret-key",
        endpoint_url=' "https://acct123.r2.cloudflarestorage.com/research-documents/" ',
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(403, text="Forbidden"))
        ),
    )
    assert r2.endpoint_url == "https://acct123.r2.cloudflarestorage.com"
    stored_name, backend_name, _checksum, size = discovery_service._save_stored_bytes(
        r2, b"discovery evidence", extension=".web", content_type="text/plain"
    )
    assert backend_name == "local"
    assert size == len(b"discovery evidence")
    assert (r2.root / stored_name).is_file()

    # Grounding prompt exposes publisher + year and instructs surfacing contradictions.
    prompt = build_grounding_prompt(
        "Why Israel and Iran war happening? What is the latest news?",
        [
            EvidenceItem(
                source_id="S1",
                node_id="n1",
                document_id=UUID("11111111-1111-1111-1111-111111111111"),
                source_type=SourceType.WEB_PAGE,
                content_level=ContentLevel.WEB_PAGE,
                chunk_id=UUID("22222222-2222-2222-2222-222222222222"),
                paper_title="Reuters Report",
                authors=None,
                doi=None,
                page=1,
                section="Report",
                publisher="Reuters",
                year=2026,
                text="Reuters reports casualty figure A.",
                rerank_score=0.9,
            ),
        ],
    )
    assert 'publisher="Reuters"' in prompt
    assert 'year="2026"' in prompt
    assert "contradiction" in prompt.lower()


def test_arxiv_requires_every_key_word_then_falls_back_to_loose_query() -> None:
    seen: list[str] = []
    empty_feed = '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'

    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params["search_query"]
        seen.append(query)
        if " AND " in query:
            return httpx.Response(200, text=empty_feed)
        return httpx.Response(200, text=_ARXIV_ATOM_SAMPLE)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        items = discovery_providers.search_arxiv("retrieval augmented generation reranking", client=client)

    assert seen == [
        "all:retrieval AND all:augmented AND all:generation AND all:reranking",
        "all:retrieval AND all:augmented AND all:generation",
        "all:retrieval augmented generation reranking",
    ]
    assert len(items) == 1


def test_arxiv_single_word_query_skips_the_strict_search() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params["search_query"])
        return httpx.Response(200, text=_ARXIV_ATOM_SAMPLE)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        discovery_providers.search_arxiv("transformers", client=client)

    assert seen == ["all:transformers"]


def test_arxiv_pdf_links_skip_the_relative_redirect() -> None:
    canonical = discovery_providers.canonical_arxiv_pdf_url
    assert canonical("https://arxiv.org/pdf/1706.03762.pdf") == "https://arxiv.org/pdf/1706.03762"
    assert canonical("http://arxiv.org/pdf/2312.10997v5.pdf") == "https://arxiv.org/pdf/2312.10997v5"
    assert canonical("https://arxiv.org/pdf/hep-th/9901001v1") == "https://arxiv.org/pdf/hep-th/9901001v1"
    assert canonical("https://publisher.example.org/paper.pdf") == "https://publisher.example.org/paper.pdf"
    assert canonical(None) is None


def test_vague_website_query_skips_external_discovery_and_filters_nsfw() -> None:
    """Vague meta queries must not search external indexes, and irrelevant/NSFW results are dropped."""
    assert discovery_providers.is_vague_discovery_query("tell me about the website") is True
    assert discovery_providers.is_vague_discovery_query("explain this app") is True
    assert discovery_providers.is_vague_discovery_query("How does FastAPI dependency injection work?") is False

    outbound_calls: list[str] = []

    def fail_if_called_transport(request: httpx.Request) -> httpx.Response:
        outbound_calls.append(str(request.url))
        raise AssertionError(f"Unexpected external discovery call: {request.url}")

    with httpx.Client(transport=httpx.MockTransport(fail_if_called_transport)) as guard_client:
        vague_outcome = discovery_providers.search_curated_sources(
            "tell me about the website",
            scope="all",
            strict_relevance=True,
            client=guard_client,
        )
    assert vague_outcome.items == []
    assert outbound_calls == []

    # Verify NSFW and off-topic results are filtered in strict auto-discovery mode while genuine hits remain.
    def noisy_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://en.wikipedia.org/w/api.php"):
            return httpx.Response(
                200,
                json={
                    "query": {
                        "pages": {
                            "1": {
                                "index": 1,
                                "title": "Pornhub",
                                "extract": "Pornhub is an adult video sharing website on the internet.",
                                "fullurl": "https://en.wikipedia.org/wiki/Pornhub",
                            },
                            "2": {
                                "index": 2,
                                "title": "FastAPI",
                                "extract": "FastAPI is a modern, fast Python web framework for building APIs.",
                                "fullurl": "https://en.wikipedia.org/wiki/FastAPI",
                            },
                            "3": {
                                "index": 3,
                                "title": "Minnesota United FC",
                                "extract": "Minnesota United FC is a professional soccer club in Saint Paul.",
                                "fullurl": "https://en.wikipedia.org/wiki/Minnesota_United_FC",
                            },
                        }
                    }
                },
            )
        if url.startswith("https://api.openalex.org/works"):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W999",
                            "doi": "https://doi.org/10.1000/unrelated.site",
                            "title": "Feasibility Study of Multi-Site Clinical Splice Variants",
                            "publication_year": 2024,
                            "cited_by_count": 5,
                            "type": "article",
                            "open_access": {"is_oa": True},
                            "abstract_inverted_index": {"Clinical": [0], "variants": [1], "study.": [2]},
                        }
                    ]
                },
            )
        if url.startswith("https://api.crossref.org/works"):
            return httpx.Response(200, json={"message": {"items": []}})
        if url.startswith("https://export.arxiv.org/api/query"):
            return httpx.Response(200, text="<feed xmlns='http://www.w3.org/2005/Atom'></feed>")
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(noisy_handler)) as noisy_client:
        strict_outcome = discovery_providers.search_curated_sources(
            "FastAPI Python framework",
            scope="all",
            strict_relevance=True,
            client=noisy_client,
        )
    titles = [item.title for item in strict_outcome.items]
    assert titles == ["FastAPI"]


def test_explicit_url_in_query_returns_direct_web_candidate() -> None:
    """Queries naming a public website URL resolve directly to that URL and ignore SSRF targets."""
    outbound_calls: list[str] = []

    def no_search_transport(request: httpx.Request) -> httpx.Response:
        outbound_calls.append(str(request.url))
        raise AssertionError(f"Should not query search indexes when direct URL is given: {request.url}")

    with httpx.Client(transport=httpx.MockTransport(no_search_transport)) as direct_client:
        outcome = discovery_providers.search_curated_sources(
            "tell me about https://fastapi.tiangolo.com and http://127.0.0.1/admin",
            scope="all",
            strict_relevance=True,
            client=direct_client,
        )
        blocked_only = discovery_providers.search_curated_sources(
            "tell me about http://127.0.0.1/admin",
            scope="all",
            strict_relevance=True,
            client=direct_client,
        )

    assert outbound_calls == []
    assert len(outcome.items) == 1
    assert outcome.items[0].provider == "web"
    assert outcome.items[0].url == "https://fastapi.tiangolo.com"
    assert outcome.items[0].publisher == "fastapi.tiangolo.com"
    assert blocked_only.items == []


def test_intent_classification_dedup_and_query_rewrite() -> None:
    from types import SimpleNamespace
    from app.services.discovery import query_rewrite

    assert query_rewrite.classify_query_intent("Tata Motors Apollo Tyres deal") == "news_web"
    assert (
        query_rewrite.classify_query_intent("attention is all you need transformer paper")
        == "scholarly"
    )
    assert query_rewrite.classify_query_intent("FastAPI Python framework") == "general"

    # Repeated terms like "deal" must not consume extra slots in the 6-token budget.
    distilled = discovery_providers.distill_search_query(
        "Tell me about the deal of Tata Motors and Apollo Tyres, what is the deal about, why deal happened?"
    )
    assert distilled == "deal tata motors apollo tyres"

    class _MockRouter:
        def __init__(self, content: str | None = None, exc: Exception | None = None) -> None:
            self._content = content
            self._exc = exc

        def generate(self, *_args, **_kwargs):
            if self._exc is not None:
                raise self._exc
            return SimpleNamespace(content=self._content or "")

    settings = Settings(app_environment="development", generation_runtime="router")
    plan = query_rewrite.rewrite_discovery_query(
        "Tell me about the deal of Tata Motors and Appolo Tyres, what is the del about, why deal happened?",
        settings=settings,
        router=_MockRouter(
            content='```json\n{"query": "Tata Motors Apollo Tyres deal", "intent": "news_web"}\n```'
        ),
    )
    assert plan.search_query == "Tata Motors Apollo Tyres deal"
    assert plan.intent == "news_web"

    # Falls back cleanly on LLM timeout/error.
    fallback_plan = query_rewrite.rewrite_discovery_query(
        "Tata Motors Apollo Tyres deal",
        settings=settings,
        router=_MockRouter(exc=RuntimeError("timeout")),
    )
    assert fallback_plan.search_query == "Tata Motors Apollo Tyres deal"
    assert fallback_plan.intent == "news_web"


def test_web_search_duckduckgo_and_bing_fallback() -> None:
    ddg_html = """
    <html><body>
      <div class="result results_links">
        <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Feconomictimes.indiatimes.com%2Findustry%2Fauto%2Ftata-motors-apollo-tyres-deal">
          Tata Motors and Apollo Tyres OEM Supply Partnership
        </a>
        <a class="result__snippet">Apollo Tyres supplies OEM tyres for Tata Motors passenger and EV models.</a>
      </div>
      <div class="result results_links">
        <a class="result__a" href="https://www.quora.com/What-about-Tata-Motors">Quora Junk Result</a>
        <a class="result__snippet">Should be filtered out as junk domain.</a>
      </div>
    </body></html>
    """
    bing_web_rss = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0">
      <channel>
        <item>
          <title>Tata Power and Apollo Tyres EV Charging Deal</title>
          <link>https://www.livemint.com/companies/news/tata-power-apollo-tyres-ev-charging</link>
          <description>Tata Power partnered with Apollo Tyres to install EV chargers across outlets.</description>
        </item>
      </channel>
    </rss>"""

    def ddg_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "html.duckduckgo.com":
            return httpx.Response(200, text=ddg_html)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(ddg_handler)) as ddg_client:
        ddg_items = discovery_providers.search_web_sources(
            "Tata Motors Apollo Tyres deal", limit=5, client=ddg_client
        )

    assert len(ddg_items) == 1
    assert ddg_items[0].provider == "web"
    assert ddg_items[0].trust_tier == "news"
    assert ddg_items[0].publisher == "economictimes.indiatimes.com"
    assert (
        ddg_items[0].url
        == "https://economictimes.indiatimes.com/industry/auto/tata-motors-apollo-tyres-deal"
    )

    def bing_fallback_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "html.duckduckgo.com":
            return httpx.Response(503, text="Rate limited")
        if request.url.host == "www.bing.com":
            return httpx.Response(200, text=bing_web_rss)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(bing_fallback_handler)) as bing_client:
        bing_items = discovery_providers.search_web_sources(
            "Tata Power Apollo Tyres deal", limit=5, client=bing_client
        )

    assert len(bing_items) == 1
    assert bing_items[0].publisher == "livemint.com"
    assert bing_items[0].trust_tier == "news"


def test_news_web_intent_skips_scholarly_and_drops_single_token_noise() -> None:
    requested_hosts: list[str] = []
    assert discovery_providers._is_reputable_outlet("Economic Times", None) is True
    assert discovery_providers._is_reputable_outlet("Mint", "https://www.livemint.com/news") is True

    ddg_html = """
    <html><body>
      <div class="result">
        <a class="result__a" href="https://www.business-standard.com/companies/news/tata-motors-apollo-tyres-deal">
          Tata Motors and Apollo Tyres Partnership Details
        </a>
        <a class="result__snippet">Details on the Tata Motors and Apollo Tyres supply deal and EV tie-up.</a>
      </div>
      <div class="result">
        <a class="result__a" href="https://example.org/math-del-pezzo">
          Algebraic Surfaces and del Pezzo Monodromy
        </a>
        <a class="result__snippet">Pure mathematics study of del Pezzo surfaces.</a>
      </div>
    </body></html>
    """
    news_rss = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0" xmlns:News="http://schemas.microsoft.com/news/2008">
      <channel>
        <item>
          <title>Tata Motors Apollo Tyres deal explained</title>
          <link>https://economictimes.indiatimes.com/markets/tata-motors-apollo-tyres</link>
          <description>Why the Tata Motors and Apollo Tyres deal happened for EV and OEM supply.</description>
          <pubDate>Mon, 23 Nov 2026 12:00:00 GMT</pubDate>
          <News:Source>Economic Times</News:Source>
        </item>
      </channel>
    </rss>"""

    def handler(request: httpx.Request) -> httpx.Response:
        requested_hosts.append(request.url.host)
        if request.url.host == "html.duckduckgo.com":
            return httpx.Response(200, text=ddg_html)
        if request.url.host == "www.bing.com" and "/news/search" in request.url.path:
            return httpx.Response(200, text=news_rss)
        if request.url.host == "en.wikipedia.org":
            return httpx.Response(200, json={"query": {"pages": {}}})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        outcome = discovery_providers.search_curated_sources(
            "Tell me about the deal of Tata Motors and Apollo Tyres, what is the deal about, why deal happened?",
            scope="all",
            strict_relevance=True,
            client=client,
        )

    # Scholarly providers must not be queried for a business/news_web question.
    assert "api.openalex.org" not in requested_hosts
    assert "export.arxiv.org" not in requested_hosts
    assert "api.crossref.org" not in requested_hosts

    # Single-token off-topic match ("del") is filtered out; relevant web & news remain.
    titles = [item.title for item in outcome.items]
    assert "Algebraic Surfaces and del Pezzo Monodromy" not in titles
    assert "Tata Motors and Apollo Tyres Partnership Details" in titles
    assert "Tata Motors Apollo Tyres deal explained" in titles

    # Interleaving without scholarly items keeps web, news, and wikipedia balanced.
    from app.schemas.discovery import DiscoveredSourceCandidate
    from app.services.rag import query as query_mod

    wiki = DiscoveredSourceCandidate(
        candidate_id="wiki-tata",
        provider="wikipedia",
        trust_tier="institutional",
        source_type=SourceType.WEB_PAGE,
        content_level=ContentLevel.WEB_PAGE,
        title="Tata Motors",
        publisher="Wikipedia",
        abstract="Tata Motors is an Indian automotive manufacturer.",
        url="https://en.wikipedia.org/wiki/Tata_Motors",
    )
    ordered = query_mod._select_diverse_discovery_candidates(
        [outcome.items[0], outcome.items[1], wiki],
        scope="all",
    )
    assert {item.provider for item in ordered[:3]} == {"web", "news", "wikipedia"}


def test_unverified_web_trust_tier_fallback_gating_and_prompt_transparency() -> None:
    from app.schemas.rag import EvidenceItem
    from app.services.rag.generation import build_grounding_prompt

    # _build_web_candidate assigns distinct trust tiers based on domain verification.
    news_cand = discovery_providers._build_web_candidate(
        title="Reuters Deal Report",
        url="https://www.reuters.com/business/autos/tata-apollo",
        snippet="Verified news report.",
    )
    doc_cand = discovery_providers._build_web_candidate(
        title="Python Docs",
        url="https://docs.python.org/3/library/asyncio.html",
        snippet="Official documentation.",
    )
    unverified_cand = discovery_providers._build_web_candidate(
        title="Random Auto Blog",
        url="https://random-auto-blog.example/tata-apollo-deal",
        snippet="Unverified blog commentary.",
    )
    assert news_cand is not None and news_cand.trust_tier == "news"
    assert doc_cand is not None and doc_cand.trust_tier == "official-documentation"
    assert unverified_cand is not None and unverified_cand.trust_tier == "unverified-web"

    # When >= 3 verified candidates exist, unverified-web candidates are excluded.
    ddg_mixed_html = """
    <html><body>
      <div class="result">
        <a class="result__a" href="https://random-auto-blog.example/tata-motors-apollo-tyres-deal">
          Tata Motors Apollo Tyres Deal Blog
        </a>
        <a class="result__snippet">Blog commentary on Tata Motors and Apollo Tyres deal.</a>
      </div>
      <div class="result">
        <a class="result__a" href="https://www.business-standard.com/tata-motors-apollo-tyres-deal">
          Tata Motors Apollo Tyres Deal Business Standard
        </a>
        <a class="result__snippet">Business Standard report on Tata Motors Apollo Tyres deal.</a>
      </div>
      <div class="result">
        <a class="result__a" href="https://www.livemint.com/tata-motors-apollo-tyres-deal">
          Tata Motors Apollo Tyres Deal Mint
        </a>
        <a class="result__snippet">Mint report on Tata Motors Apollo Tyres deal.</a>
      </div>
      <div class="result">
        <a class="result__a" href="https://www.reuters.com/tata-motors-apollo-tyres-deal">
          Tata Motors Apollo Tyres Deal Reuters
        </a>
        <a class="result__snippet">Reuters report on Tata Motors Apollo Tyres deal.</a>
      </div>
    </body></html>
    """
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, text=ddg_mixed_html)
            if req.url.host == "html.duckduckgo.com"
            else httpx.Response(404)
        )
    ) as client:
        enough_verified = discovery_providers.search_curated_sources(
            "Tata Motors Apollo Tyres deal",
            scope="all",
            limit=4,
            strict_relevance=True,
            client=client,
        )
    assert len(enough_verified.items) >= 3
    assert all(item.trust_tier != "unverified-web" for item in enough_verified.items)

    # When < 3 verified candidates exist, unverified-web candidates are included as fallback behind verified ones.
    ddg_sparse_html = """
    <html><body>
      <div class="result">
        <a class="result__a" href="https://random-auto-blog.example/tata-motors-apollo-tyres-deal">
          Tata Motors Apollo Tyres Deal Blog A
        </a>
        <a class="result__snippet">Unverified blog A on Tata Motors and Apollo Tyres deal.</a>
      </div>
      <div class="result">
        <a class="result__a" href="https://www.reuters.com/tata-motors-apollo-tyres-deal">
          Tata Motors Apollo Tyres Deal Reuters
        </a>
        <a class="result__snippet">Reuters report on Tata Motors Apollo Tyres deal.</a>
      </div>
    </body></html>
    """
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, text=ddg_sparse_html)
            if req.url.host == "html.duckduckgo.com"
            else httpx.Response(404)
        )
    ) as client:
        fallback_outcome = discovery_providers.search_curated_sources(
            "Tata Motors Apollo Tyres deal",
            scope="all",
            limit=4,
            strict_relevance=True,
            client=client,
        )
    assert fallback_outcome.items[0].trust_tier == "news"
    assert any(item.trust_tier == "unverified-web" for item in fallback_outcome.items)

    # Grounding prompt flags unverified-web sources and demands contradiction & source-count reporting.
    prompt = build_grounding_prompt(
        "Tell me about the Tata Motors Apollo Tyres deal",
        [
            EvidenceItem(
                source_id="S1",
                node_id="n1",
                document_id=UUID("11111111-1111-1111-1111-111111111111"),
                source_type=SourceType.WEB_PAGE,
                content_level=ContentLevel.WEB_PAGE,
                chunk_id=UUID("22222222-2222-2222-2222-222222222222"),
                paper_title="Blog A",
                authors=None,
                doi=None,
                page=1,
                section="Overview",
                publisher="blog-a.example",
                trust_tier="unverified-web",
                year=2026,
                text="Blog A claims a partnership.",
                rerank_score=0.8,
            ),
            EvidenceItem(
                source_id="S2",
                node_id="n2",
                document_id=UUID("33333333-3333-3333-3333-333333333333"),
                source_type=SourceType.WEB_PAGE,
                content_level=ContentLevel.WEB_PAGE,
                chunk_id=UUID("44444444-4444-4444-4444-444444444444"),
                paper_title="Reuters Report",
                authors=None,
                doi=None,
                page=1,
                section="Overview",
                publisher="Reuters",
                trust_tier="news",
                year=2026,
                text="Reuters states routine OEM tyre supply.",
                rerank_score=0.9,
            ),
        ],
    )
    assert 'trust_tier="unverified-web"' in prompt
    assert 'trust_tier="news"' in prompt
    assert "1 of 2 source(s)" in prompt
    assert "how many websites/sources" in prompt.lower()
    assert "source agreement and contradictions" in prompt.lower()


def test_trust_audit_intent_ordering_and_report_labeling() -> None:
    from app.domain.reports import SourceType as ReportSourceType
    from app.schemas.discovery import DiscoveredSourceCandidate
    from app.schemas.rag import EvidenceItem, ValidatedCitation
    from app.services.discovery import query_rewrite
    from app.services.rag import query as query_mod

    # Engineering/science queries with words like "motors" or "steel" stay general (not news_web).
    assert query_rewrite.classify_query_intent("electric motors efficiency") == "general"
    assert query_rewrite.classify_query_intent("steel alloy tensile strength") == "general"
    assert query_rewrite.classify_query_intent("Tata Motors Apollo Tyres deal") == "news_web"

    # Unverified web candidates never displace verified sources in _select_diverse_discovery_candidates.
    unverified_first = DiscoveredSourceCandidate(
        candidate_id="web-unverified",
        provider="web",
        trust_tier="unverified-web",
        source_type=SourceType.WEB_PAGE,
        content_level=ContentLevel.WEB_PAGE,
        title="Random Blog",
        publisher="blog.example",
        abstract="Unverified post.",
        url="https://blog.example/post",
    )
    news_cand = DiscoveredSourceCandidate(
        candidate_id="news-reuters",
        provider="news",
        trust_tier="news",
        source_type=SourceType.WEB_PAGE,
        content_level=ContentLevel.WEB_PAGE,
        title="Reuters Article",
        publisher="Reuters",
        abstract="Verified news.",
        url="https://www.reuters.com/world/item",
    )
    wiki_cand = DiscoveredSourceCandidate(
        candidate_id="wiki-item",
        provider="wikipedia",
        trust_tier="institutional",
        source_type=SourceType.WEB_PAGE,
        content_level=ContentLevel.WEB_PAGE,
        title="Wikipedia Entry",
        publisher="Wikipedia",
        abstract="Encyclopedia overview.",
        url="https://en.wikipedia.org/wiki/Item",
    )
    ordered = query_mod._select_diverse_discovery_candidates(
        [unverified_first, news_cand, wiki_cand],
        scope="all",
    )
    assert [item.candidate_id for item in ordered] == [
        "news-reuters",
        "wiki-item",
        "web-unverified",
    ]

    # _report_source_type never labels unverified-web as institutional, and _report_payload flags publisher.
    unverified_ev = EvidenceItem(
        source_id="S1",
        node_id="n1",
        document_id=UUID("11111111-1111-1111-1111-111111111111"),
        source_type=SourceType.WEB_PAGE,
        content_level=ContentLevel.WEB_PAGE,
        chunk_id=UUID("22222222-2222-2222-2222-222222222222"),
        paper_title="Blog Post",
        authors=None,
        doi=None,
        page=1,
        section="Overview",
        publisher="blog.example",
        trust_tier="unverified-web",
        year=2026,
        text="Blog Post claim.",
        rerank_score=0.7,
    )
    docs_ev = EvidenceItem(
        source_id="S2",
        node_id="n2",
        document_id=UUID("33333333-3333-3333-3333-333333333333"),
        source_type=SourceType.WEB_PAGE,
        content_level=ContentLevel.WEB_PAGE,
        chunk_id=UUID("44444444-4444-4444-4444-444444444444"),
        paper_title="FastAPI Docs",
        authors=None,
        doi=None,
        page=1,
        section="Intro",
        publisher="fastapi.tiangolo.com",
        trust_tier="official-documentation",
        year=2026,
        text="FastAPI docs claim.",
        rerank_score=0.9,
    )
    assert query_mod._report_source_type(unverified_ev) == ReportSourceType.TECHNICAL_REPORT
    assert query_mod._report_source_type(docs_ev) == ReportSourceType.OFFICIAL_DOCUMENTATION

    report = query_mod._report_payload(
        research_id=UUID("55555555-5555-5555-5555-555555555555"),
        title="Audit Check",
        answer="Claim from blog [S1] and docs [S2].",
        citations=[
            ValidatedCitation(
                citation_id="S1",
                node_id="n1",
                document_id=unverified_ev.document_id,
                source_type=SourceType.WEB_PAGE,
                content_level=ContentLevel.WEB_PAGE,
                chunk_id=unverified_ev.chunk_id,
                paper_title="Blog Post",
                authors=None,
                doi=None,
                url="https://blog.example/post",
                publisher="blog.example",
                trust_tier="unverified-web",
                year=2026,
                page=1,
                section="Overview",
                excerpt="Blog Post claim.",
            ),
            ValidatedCitation(
                citation_id="S2",
                node_id="n2",
                document_id=docs_ev.document_id,
                source_type=SourceType.WEB_PAGE,
                content_level=ContentLevel.WEB_PAGE,
                chunk_id=docs_ev.chunk_id,
                paper_title="FastAPI Docs",
                authors=None,
                doi=None,
                url="https://fastapi.tiangolo.com",
                publisher="fastapi.tiangolo.com",
                trust_tier="official-documentation",
                year=2026,
                page=1,
                section="Intro",
                excerpt="FastAPI docs claim.",
            ),
        ],
        evidence=[unverified_ev, docs_ev],
    )
    assert report.sources[0].publisher == "blog.example (unverified web)"
    assert report.sources[0].source_type == ReportSourceType.TECHNICAL_REPORT
    assert report.sources[1].source_type == ReportSourceType.OFFICIAL_DOCUMENTATION
