"""Checks for faster research, better discovery, link sources and sharing roles."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from reportlab.pdfgen import canvas

from app.core.config import Settings
from app.domain.collaboration import CollaboratorRole
from app.domain.documents import DocumentType
from app.domain.ingestion import CanonicalMetadata, ParsedDocument, ParsedNode
from app.schemas.collaboration import EmailInviteCreateRequest, LinkInviteCreateRequest
from app.services.collaboration.service import _role_after_accepting
from app.services.discovery import providers as discovery_providers
from app.services.discovery import service as discovery_service
from app.services.ingestion import pipeline


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    base: dict[str, object] = dict(
        _env_file=None,
        app_environment="test",
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        document_upload_dir=tmp_path / "uploads",
        document_ingestion_backend="legacy",
        embedding_enabled=False,
        worker_enabled=False,
    )
    base.update(overrides)
    return Settings(**base)


# --- Settings -------------------------------------------------------------


def test_project_discovery_reads_three_sources_by_default(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    assert settings.project_discovery_source_limit == 3
    assert settings.discovery_pdf_parser == "fast"
    assert settings.discovery_pdf_max_pages == 30
    assert settings.openalex_api_key is None


# --- Discovery providers --------------------------------------------------


def _openalex_work(index: int) -> dict[str, object]:
    return {
        "id": f"https://openalex.org/W{index}",
        "doi": f"https://doi.org/10.1000/coral.{index}",
        "title": f"Coral reef bleaching and ocean warming study {index}",
        "publication_year": 2022,
        "cited_by_count": 500 - index,
        "type": "article",
        "open_access": {"is_oa": False},
        "abstract_inverted_index": {"Coral": [0], "reef": [1], "bleaching": [2], "warming.": [3]},
    }


_NEWS_RSS = """<?xml version="1.0"?>
<rss><channel>
  <item>
    <title>Coral reef bleaching spreads as ocean warming continues - Reuters</title>
    <link>https://news.google.com/rss/articles/CBMiCoral</link>
    <pubDate>Mon, 02 Nov 2026 10:00:00 GMT</pubDate>
    <description>Coral reef bleaching and ocean warming report</description>
    <source url="https://www.reuters.com">Reuters</source>
  </item>
</channel></rss>"""


def _discovery_handler(
    seen: list[httpx.Request] | None = None,
    *,
    wikipedia_status: int = 200,
    openalex_key_status: int | None = None,
):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        url = str(request.url)
        if url.startswith("https://api.openalex.org/works"):
            if openalex_key_status and "api_key" in request.url.params:
                return httpx.Response(openalex_key_status, json={"error": "bad key"})
            return httpx.Response(200, json={"results": [_openalex_work(i) for i in range(8)]})
        if url.startswith("https://api.crossref.org/works"):
            return httpx.Response(200, json={"message": {"items": []}})
        if url.startswith("https://export.arxiv.org/api/query"):
            return httpx.Response(200, text="<feed xmlns='http://www.w3.org/2005/Atom'></feed>")
        if url.startswith("https://en.wikipedia.org/w/api.php"):
            if wikipedia_status != 200:
                return httpx.Response(wikipedia_status, headers={"Retry-After": "60"})
            return httpx.Response(
                200,
                json={
                    "query": {
                        "pages": {
                            "1": {
                                "index": 1,
                                "title": "Coral bleaching",
                                "extract": "Coral bleaching happens when ocean warming stresses coral reef animals.",
                                "fullurl": "https://en.wikipedia.org/wiki/Coral_bleaching",
                            }
                        }
                    }
                },
            )
        if url.startswith("https://news.google.com/rss/search"):
            return httpx.Response(200, text=_NEWS_RSS)
        return httpx.Response(404)

    return handler


def test_wikipedia_and_news_keep_a_place_next_to_papers() -> None:
    with httpx.Client(transport=httpx.MockTransport(_discovery_handler())) as client:
        outcome = discovery_providers.search_curated_sources(
            "coral reef bleaching ocean warming", scope="all", limit=4, client=client
        )
    providers = [item.provider for item in outcome.items]
    assert len(outcome.items) == 4
    assert "wikipedia" in providers
    assert "news" in providers
    assert "openalex" in providers


def test_scholarly_scope_is_not_padded_with_web_results() -> None:
    with httpx.Client(transport=httpx.MockTransport(_discovery_handler())) as client:
        outcome = discovery_providers.search_curated_sources(
            "coral reef bleaching ocean warming", scope="scholarly", limit=3, client=client
        )
    assert outcome.items
    assert {item.provider for item in outcome.items} <= {"openalex", "crossref", "arxiv"}


def test_diverse_top_skips_weak_matches_and_respects_limit() -> None:
    def candidate(provider: str, index: int) -> SimpleNamespace:
        return SimpleNamespace(provider=provider, candidate_id=f"{provider}-{index}")

    scored = [
        (20.0, candidate("openalex", 1)),
        (19.0, candidate("openalex", 2)),
        (18.0, candidate("openalex", 3)),
        (6.0, candidate("wikipedia", 1)),
        (1.0, candidate("news", 1)),
    ]
    picked = discovery_providers._diverse_top(scored, 3)  # type: ignore[arg-type]
    assert [item.candidate_id for item in picked] == ["openalex-1", "openalex-2", "wikipedia-1"]
    assert discovery_providers._diverse_top(scored, 0) == []  # type: ignore[arg-type]


def test_throttled_provider_is_paused_and_other_sources_are_used() -> None:
    seen: list[httpx.Request] = []
    with httpx.Client(transport=httpx.MockTransport(_discovery_handler(seen, wikipedia_status=429))) as client:
        first = discovery_providers.search_curated_sources(
            "coral reef bleaching ocean warming", scope="all", limit=4, client=client
        )
        wiki_calls = sum(1 for r in seen if r.url.host == "en.wikipedia.org")
        second = discovery_providers.search_curated_sources(
            "coral reef bleaching ocean warming", scope="all", limit=4, client=client
        )
    assert first.items, "other providers should still return results"
    assert any("wikipedia is busy" in message for message in first.provider_errors)
    assert wiki_calls == 1
    # While paused, Wikipedia is not asked again.
    assert sum(1 for r in seen if r.url.host == "en.wikipedia.org") == wiki_calls
    assert any("wikipedia is busy" in message for message in second.provider_errors)
    assert second.items

    discovery_providers.reset_provider_cooldowns()
    assert not discovery_providers._provider_cooling_down("wikipedia")


def test_openalex_sends_the_key_and_mailto_when_set(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    settings = _settings(tmp_path, openalex_api_key="test-openalex-key", discovery_mailto="team@example.org")
    with httpx.Client(transport=httpx.MockTransport(_discovery_handler(seen))) as client:
        discovery_providers.search_curated_sources(
            "coral reef bleaching ocean warming", scope="scholarly", settings=settings, client=client
        )
    openalex = [r for r in seen if r.url.host == "api.openalex.org"]
    assert len(openalex) == 1
    assert openalex[0].url.params["api_key"] == "test-openalex-key"
    assert openalex[0].url.params["mailto"] == "team@example.org"


@pytest.mark.parametrize("status", [401, 403, 429])
def test_openalex_retries_without_a_rejected_key(status: int) -> None:
    seen: list[httpx.Request] = []
    with httpx.Client(transport=httpx.MockTransport(_discovery_handler(seen, openalex_key_status=status))) as client:
        items = discovery_providers.search_openalex("coral reef", api_key="bad-key", client=client)
    assert items
    assert len(seen) == 2
    assert "api_key" in seen[0].url.params
    assert "api_key" not in seen[1].url.params


def test_openalex_without_key_sends_no_key_param() -> None:
    seen: list[httpx.Request] = []
    with httpx.Client(transport=httpx.MockTransport(_discovery_handler(seen))) as client:
        discovery_providers.search_openalex("coral reef", client=client)
    assert len(seen) == 1
    assert "api_key" not in seen[0].url.params


# --- Papers found online use the light reader ------------------------------


def _pdf_with_pages(pages: int) -> bytes:
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    for number in range(1, pages + 1):
        pdf.drawString(72, 720, f"Coral reef page {number} discusses bleaching and warming.")
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def test_discovered_pdf_uses_fast_reader_and_trims_long_papers(tmp_path: Path, monkeypatch) -> None:
    settings = _settings(tmp_path, discovery_pdf_max_pages=2, vision_enabled=True)

    def no_full_parser(_settings: Settings):
        raise AssertionError("the full upload parser should not run for papers found online")

    monkeypatch.setattr(discovery_service, "ingestion_adapter_for", no_full_parser)
    path = tmp_path / "paper.pdf"
    path.write_bytes(_pdf_with_pages(5))

    parsed = discovery_service._parse_discovered_pdf(path, document_id=uuid4(), settings=settings)

    text = " ".join(node.text for node in parsed.nodes)
    assert "page 1" in text and "page 2" in text
    assert "page 3" not in text
    assert parsed.page_count == 2


def test_discovered_pdf_can_use_full_parser_when_asked(tmp_path: Path, monkeypatch) -> None:
    settings = _settings(tmp_path, discovery_pdf_parser="full")
    calls: list[Path] = []

    class FakeAdapter:
        def parse(self, path: Path, *, document_id, ingestion_version):
            calls.append(path)
            return "parsed"

    monkeypatch.setattr(discovery_service, "ingestion_adapter_for", lambda _s: FakeAdapter())
    path = tmp_path / "paper.pdf"
    path.write_bytes(_pdf_with_pages(1))
    assert discovery_service._parse_discovered_pdf(path, document_id=uuid4(), settings=settings) == "parsed"
    assert calls == [path]


# --- Link sources keep their text -----------------------------------------


def _parsed(document_id, text: str) -> ParsedDocument:
    return ParsedDocument(
        document_id=document_id,
        metadata=CanonicalMetadata(title="Coral bleaching explained"),
        parser_name="test",
        ingestion_version="test",
        nodes=[ParsedNode(node_id=uuid4(), text=text, chunk_index=0)],
    )


def test_link_source_text_holds_title_link_and_body() -> None:
    payload = pipeline.link_source_text(_parsed(uuid4(), "Warm water stresses corals."), "https://example.org/a")
    text = payload.decode("utf-8")
    assert text.startswith("Coral bleaching explained")
    assert "https://example.org/a" in text
    assert "Warm water stresses corals." in text


def test_web_and_youtube_documents_store_extracted_text(tmp_path: Path) -> None:
    for file_type in (DocumentType.WEB, DocumentType.YOUTUBE):
        doc = SimpleNamespace(
            id=uuid4(), file_type=file_type, source_url="https://example.org/a", size=21, mime_type="text/uri-list"
        )
        stored = tmp_path / f"{file_type.value}.txt"
        stored.write_text("https://example.org/a")
        pipeline._keep_link_source_text(doc, _parsed(doc.id, "Warm water stresses corals."), stored)  # type: ignore[arg-type]
        assert "Warm water stresses corals." in stored.read_text()
        assert doc.size == stored.stat().st_size
        assert doc.mime_type == "text/plain"


def test_pdf_documents_are_left_alone(tmp_path: Path) -> None:
    doc = SimpleNamespace(id=uuid4(), file_type=DocumentType.PDF, source_url=None, size=10, mime_type="application/pdf")
    stored = tmp_path / "file.pdf"
    stored.write_bytes(b"%PDF-1.4")
    pipeline._keep_link_source_text(doc, _parsed(doc.id, "text"), stored)  # type: ignore[arg-type]
    assert stored.read_bytes() == b"%PDF-1.4"
    assert doc.size == 10


def test_youtube_failure_gives_a_clear_message(tmp_path: Path, monkeypatch) -> None:
    from app.services.ingestion import youtube

    def broken(self, url, *, document_id, ingestion_version):
        raise RuntimeError("transcript service exploded")

    monkeypatch.setattr(youtube.YouTubeIngestionAdapter, "parse_url", broken)
    doc = SimpleNamespace(id=uuid4(), file_type=DocumentType.YOUTUBE, source_url="https://youtu.be/dQw4w9WgXcQ")
    wrapper = pipeline._MultimodalAdapterWrapper(doc, _settings(tmp_path))  # type: ignore[arg-type]
    with pytest.raises(pipeline.DocumentIngestionError) as caught:
        wrapper.parse(tmp_path / "x", document_id=doc.id, ingestion_version="test")
    assert caught.value.code == "youtube_transcript_unavailable"
    assert "captions" in str(caught.value)
    assert "exploded" not in str(caught.value)


# --- Sharing roles --------------------------------------------------------


def test_new_invites_default_to_view_only() -> None:
    assert EmailInviteCreateRequest(email="bob@example.com").role == "viewer"
    assert LinkInviteCreateRequest().role == "viewer"


def test_invite_can_lower_a_role_but_never_an_owner() -> None:
    assert _role_after_accepting(None, CollaboratorRole.EDITOR) == CollaboratorRole.EDITOR
    assert _role_after_accepting("editor", CollaboratorRole.VIEWER) == CollaboratorRole.VIEWER
    assert _role_after_accepting("viewer", CollaboratorRole.EDITOR) == CollaboratorRole.EDITOR
    assert _role_after_accepting("owner", CollaboratorRole.VIEWER) == CollaboratorRole.OWNER


# --- Background worker ----------------------------------------------------


def _fake_session(doc: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(get=lambda _model, _id: doc)


def test_worker_marks_document_failed_when_storage_cannot_load_it(tmp_path: Path, monkeypatch) -> None:
    from app.core.errors import AppError
    from app.domain.documents import DocumentStatus
    from app.services.jobs import worker

    doc = SimpleNamespace(
        id=uuid4(), status=DocumentStatus.PROCESSING, file_type=DocumentType.PDF, source_url=None, stored_name="x.pdf"
    )

    class BrokenStorage:
        def path_for(self, _name: str) -> Path:
            raise AppError("Storage is unreachable", status_code=503, code="storage_unavailable")

    marked: list[tuple[object, str]] = []
    monkeypatch.setattr(worker, "storage_for_settings", lambda _s: BrokenStorage())
    monkeypatch.setattr(
        worker.document_records, "mark_interrupted", lambda _s, doc_id, message: marked.append((doc_id, message))
    )
    monkeypatch.setattr(worker, "process_document", lambda *a, **k: pytest.fail("should not process"))

    with pytest.raises(AppError):
        worker._run_ingestion(_fake_session(doc), doc.id, _settings(tmp_path))  # type: ignore[arg-type]
    assert marked and marked[0][0] == doc.id
    assert "Storage is unreachable" in marked[0][1]


def test_worker_reads_link_sources_without_fetching_from_storage(tmp_path: Path, monkeypatch) -> None:
    from app.domain.documents import DocumentStatus
    from app.services.jobs import worker

    doc = SimpleNamespace(
        id=uuid4(),
        status=DocumentStatus.PROCESSING,
        file_type=DocumentType.WEB,
        source_url="https://example.org/a",
        stored_name="link.txt",
    )

    class RemoteStorage:
        def _path_for(self, name: str) -> Path:
            return tmp_path / name

        def path_for(self, _name: str) -> Path:
            raise AssertionError("link sources should not be fetched from remote storage")

    seen: list[Path] = []
    monkeypatch.setattr(worker, "storage_for_settings", lambda _s: RemoteStorage())
    monkeypatch.setattr(worker, "process_document", lambda _s, _d, path, _settings: seen.append(path))
    worker._run_ingestion(_fake_session(doc), doc.id, _settings(tmp_path))  # type: ignore[arg-type]
    assert seen == [tmp_path / "link.txt"]
