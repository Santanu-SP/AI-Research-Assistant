"""Open-access papers should be saved in full, not as an abstract."""

from __future__ import annotations

import httpx
import pytest

from app.core.errors import AppError
from app.services.discovery import service as discovery_service
from app.services.ingestion.web import get_following_safe_redirects
from tests.test_documents_api import make_pdf

@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    """Resolve every test hostname to a public address, so the SSRF guard
    behaves the same with or without network access."""
    import socket

    from app.services.ingestion import web

    monkeypatch.setattr(
        web.socket,
        "getaddrinfo",
        lambda host, *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))],
    )


FRONTIERS_PDF = "https://www.frontiersin.org/articles/10.3389/fpsyg.2018.01475/pdf"
FRONTIERS_PDF_FINAL = "https://www.frontiersin.org/journals/psychology/articles/10.3389/fpsyg.2018.01475/pdf"


def test_relative_redirects_are_followed_for_open_access_pdfs() -> None:
    pdf = make_pdf("Psychedelics and meditation alter self-consciousness.")

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == FRONTIERS_PDF:
            # Frontiers (and arXiv) answer with a relative Location header.
            return httpx.Response(301, headers={"location": "/journals/psychology/articles/10.3389/fpsyg.2018.01475/pdf"})
        if str(request.url) == FRONTIERS_PDF_FINAL:
            return httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        content = discovery_service._download_open_access_pdf(
            FRONTIERS_PDF, max_bytes=10_000_000, timeout_seconds=5, client=client
        )

    assert content.startswith(b"%PDF-")


def test_redirects_to_private_addresses_are_still_blocked() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://127.0.0.1/secret.pdf"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AppError):
            get_following_safe_redirects(client, "https://www.frontiersin.org/articles/x/pdf")


def test_redirect_loops_stop() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "/again"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(Exception, match="redirected too many times"):
            get_following_safe_redirects(client, "https://www.frontiersin.org/start")


# --- importing a paper whose first PDF link fails ---------------------------

from pathlib import Path  # noqa: E402
from uuid import UUID  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.domain.documents import ContentLevel, DocumentStatus, DocumentType, SourceType  # noqa: E402
from app.models.document import DocumentChunk  # noqa: E402
from app.schemas.discovery import DiscoveredSourceCandidate  # noqa: E402
from app.services.discovery import fulltext  # noqa: E402
from app.services.documents.storage import LocalDocumentStorage  # noqa: E402
from app.services.ingestion import pipeline as ingestion_service  # noqa: E402
from tests.test_architecture_upgrade import DeterministicEmbeddingService  # noqa: E402

DOI = "10.3389/fpsyg.2018.01475"
LANDING = "https://www.frontiersin.org/journals/psychology/articles/10.3389/fpsyg.2018.01475/full"
ABSTRACT = "Psychedelics and meditation both alter self-consciousness; this review compares their neural correlates."
ARTICLE_PARAGRAPH = (
    "Meditation practices and psychedelic substances can both disrupt the sense of self. "
    "Neuroimaging studies report reduced activity in the default mode network during both states. "
)
LOGIN_PAGE = (
    "<html><head><title>Login</title></head><body><main><h1>Login</h1>"
    "<p>Please log in or register to continue.</p><p>Sign in with your institutional access.</p>"
    "</main></body></html>"
)


def _candidate(**overrides) -> DiscoveredSourceCandidate:
    values = dict(
        candidate_id="openalex-frontiers",
        provider="openalex",
        trust_tier="peer-reviewed",
        source_type=SourceType.OPENALEX,
        content_level=ContentLevel.FULL_TEXT,
        title="Psychedelics, Meditation, and Self-Consciousness",
        doi=DOI,
        url=f"https://doi.org/{DOI}",
        open_access_pdf_url="https://www.frontiersin.org/articles/10.3389/fpsyg.2018.01475/pdf-gone",
        abstract=ABSTRACT,
        is_open_access=True,
    )
    values.update(overrides)
    return DiscoveredSourceCandidate(**values)


def _landing_html(*, pdf_meta: str | None = None, paragraphs: int = 30) -> str:
    meta = f'<meta name="citation_pdf_url" content="{pdf_meta}">' if pdf_meta else ""
    body = "".join(f"<p>{ARTICLE_PARAGRAPH}</p>" for _ in range(paragraphs))
    return (
        f"<html><head><title>Frontiers | Psychedelics</title>{meta}</head>"
        f"<body><main><h1>Psychedelics, Meditation, and Self-Consciousness</h1><h2>Introduction</h2>{body}"
        "</main></body></html>"
    )


def _import(client, db_session, upload_dir, test_settings, monkeypatch, handler, candidate=None):
    test_settings.embedding_enabled = True
    test_settings.allow_sqlite_retrieval_fallback = True
    embeddings = DeterministicEmbeddingService()
    monkeypatch.setattr(ingestion_service, "embedding_service_for", lambda _s: embeddings)
    user_id = UUID(client.get("/api/v1/auth/me").json()["id"])
    storage = LocalDocumentStorage(upload_dir, test_settings.document_max_upload_bytes)
    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_client:
        result = discovery_service.import_discovered_sources(
            db_session,
            [candidate or _candidate()],
            storage=storage,
            settings=test_settings,
            user_id=user_id,
            fetch_full_text=True,
            embeddings=embeddings,
            client=mock_client,
        )
    return result, storage


def _paper_pdf() -> bytes:
    return make_pdf(*[ARTICLE_PARAGRAPH * 3 for _ in range(3)], title="Psychedelics, Meditation, and Self-Consciousness")


def test_pdf_link_on_the_landing_page_is_used_when_the_first_link_fails(
    client: TestClient, db_session: Session, upload_dir: Path, test_settings: Settings, monkeypatch
) -> None:
    pdf = _paper_pdf()
    real_pdf = "https://www.frontiersin.org/journals/psychology/articles/10.3389/fpsyg.2018.01475/pdf"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f"https://doi.org/{DOI}":
            return httpx.Response(302, headers={"location": LANDING})
        if url == LANDING:
            return httpx.Response(200, text=_landing_html(pdf_meta=real_pdf), headers={"content-type": "text/html"})
        if url == real_pdf:
            return httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})
        return httpx.Response(404)

    result, _ = _import(client, db_session, upload_dir, test_settings, monkeypatch, handler)

    assert not result.failed
    document = result.documents[0]
    assert document.file_type == DocumentType.PDF
    assert document.content_level == ContentLevel.FULL_TEXT
    assert document.source_uri == real_pdf
    assert document.size == len(pdf)


def test_other_openalex_locations_are_tried(
    client: TestClient, db_session: Session, upload_dir: Path, test_settings: Settings, monkeypatch
) -> None:
    pdf = _paper_pdf()
    repository_pdf = "https://philpapers.org/archive/MILPMA-4.pdf"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(f"https://api.openalex.org/works/doi:{DOI}"):
            return httpx.Response(
                200,
                json={
                    "best_oa_location": {"pdf_url": "https://www.frontiersin.org/articles/10.3389/fpsyg.2018.01475/pdf-gone"},
                    "locations": [{"pdf_url": None}, {"pdf_url": repository_pdf}],
                },
            )
        if url == repository_pdf:
            return httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})
        return httpx.Response(404)

    result, _ = _import(client, db_session, upload_dir, test_settings, monkeypatch, handler)

    document = result.documents[0]
    assert document.file_type == DocumentType.PDF
    assert document.source_uri == repository_pdf


def test_full_article_page_is_saved_when_no_pdf_can_be_downloaded(
    client: TestClient, db_session: Session, upload_dir: Path, test_settings: Settings, monkeypatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f"https://doi.org/{DOI}":
            return httpx.Response(302, headers={"location": LANDING})
        if url == LANDING:
            return httpx.Response(200, text=_landing_html(), headers={"content-type": "text/html; charset=utf-8"})
        return httpx.Response(403, text="Forbidden")

    result, _ = _import(client, db_session, upload_dir, test_settings, monkeypatch, handler)

    document = result.documents[0]
    assert document.status == DocumentStatus.INDEXED
    assert document.file_type == DocumentType.HTML
    assert document.content_level == ContentLevel.FULL_TEXT
    text = " ".join(
        chunk.text for chunk in db_session.scalars(select(DocumentChunk).where(DocumentChunk.document_id == document.id))
    )
    assert "default mode network" in text
    assert len(text) > 3000


def test_login_walls_fall_back_to_the_abstract_and_keep_its_text(
    client: TestClient, db_session: Session, upload_dir: Path, test_settings: Settings, monkeypatch
) -> None:
    # The iJES publisher now sends every visitor, PDF link included, to a login page.
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://api.openalex.org/"):
            return httpx.Response(404)
        if url == "https://online-journals.org/index.php/i-jes/login":
            return httpx.Response(200, text=LOGIN_PAGE, headers={"content-type": "text/html"})
        return httpx.Response(302, headers={"location": "https://online-journals.org/index.php/i-jes/login"})

    candidate = _candidate(
        candidate_id="openalex-ijes",
        title="The Role of Sleep and Impact on Brain and Learning",
        doi="10.3991/ijes.v8i3.17099",
        url="https://doi.org/10.3991/ijes.v8i3.17099",
        open_access_pdf_url="https://online-journals.org/index.php/i-jes/article/download/17099/7935",
        abstract="In this review, it is supported that sleep is a natural mechanism which supports learning.",
    )
    result, storage = _import(client, db_session, upload_dir, test_settings, monkeypatch, handler, candidate)

    from app.models.document import Document

    document = db_session.get(Document, result.documents[0].id)
    assert document.file_type == DocumentType.WEB
    assert document.content_level == ContentLevel.ABSTRACT
    saved = storage.path_for(document.stored_name).read_text(encoding="utf-8")
    # The saved file holds the abstract we indexed, not just the 39-byte link.
    assert "sleep is a natural mechanism" in saved
    assert document.size == len(saved.encode("utf-8"))
    assert "Login" not in saved
    # The dead PDF link is not shown as the source.
    assert document.source_uri == "https://doi.org/10.3991/ijes.v8i3.17099"


def test_placeholder_abstracts_are_not_saved_as_sources(
    client: TestClient, db_session: Session, upload_dir: Path, test_settings: Settings, monkeypatch
) -> None:
    candidate = _candidate(open_access_pdf_url=None, abstract="No abstract available.")

    result, _ = _import(client, db_session, upload_dir, test_settings, monkeypatch, lambda request: httpx.Response(404), candidate)

    assert result.imported_count == 0
    assert len(result.failed) == 1


def test_short_pages_and_login_forms_are_not_full_text() -> None:
    assert not fulltext.is_substantial_text("Login. Please log in or register. Sign in with institutional access.")
    assert not fulltext.is_substantial_text("A short teaser paragraph.")
    assert fulltext.is_substantial_text(ARTICLE_PARAGRAPH * 20)


def test_pdf_links_are_read_from_scholar_meta_tags() -> None:
    page = fulltext.LandingPage(
        url=LANDING,
        html='<html><head><meta name="citation_pdf_url" content="/journals/psychology/articles/x/pdf">'
        '<link rel="alternate" type="application/pdf" href="https://www.frontiersin.org/other.pdf"></head></html>',
    )

    assert fulltext.pdf_links_on_page(page) == [
        "https://www.frontiersin.org/journals/psychology/articles/x/pdf",
        "https://www.frontiersin.org/other.pdf",
    ]
