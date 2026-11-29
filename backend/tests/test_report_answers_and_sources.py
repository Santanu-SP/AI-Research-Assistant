"""Longer, better-sourced answers: providers, ranking, prompts, limits and uploads."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.core.config import Settings
from app.core.errors import AppError
from app.domain.documents import ContentLevel, SourceType
from app.models.document import DocumentType
from app.providers.base import LLMResponse
from app.providers.compatible import GroqProviderAdapter
from app.schemas.rag import EvidenceItem
from app.schemas.retrieval import RetrievalCandidate
from app.services.discovery import providers
from app.services.discovery.providers import (
    DiscoveredSourceCandidate,
    is_junk_source,
    search_europe_pmc,
    search_semantic_scholar,
)
from app.services.ingestion import pipeline
from app.services.ingestion.pipeline import DocumentIngestionError, is_transient_ingestion_error
from app.services.ingestion.youtube import YouTubeIngestionAdapter, _FetchProblems
from app.services.rag.evidence import EvidenceBuilder
from app.services.rag.generation import (
    GenerationService,
    answer_format_hint,
    build_grounding_prompt,
    drop_repeated_sentences,
)
from app.services.rag.query import (
    FOLLOWUP_MAX_OUTPUT_TOKENS,
    REPORT_MIN_OUTPUT_TOKENS,
    answer_style_for,
    widen_for_online_sources,
)


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


# --- New scholarly providers -------------------------------------------------


def test_europe_pmc_parses_open_access_papers_and_skips_empty_ones() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(
            200,
            json={
                "resultList": {
                    "result": [
                        {
                            "title": "Heat stress and <i>coral</i> bleaching.",
                            "abstractText": "Corals bleach when water is too warm.",
                            "doi": "10.1000/coral.1",
                            "pmcid": "PMC123",
                            "isOpenAccess": "Y",
                            "pubYear": "2023",
                            "citedByCount": 12,
                            "authorString": "Smith J, Rao K.",
                            "journalInfo": {"journal": {"title": "Coral Reefs"}},
                            "bookOrReportDetails": None,
                        },
                        {"title": "No abstract and no PDF", "pmid": "999"},
                    ]
                }
            },
        )

    items = search_europe_pmc("coral bleaching heat", client=_client(handler))
    assert "resultType=core" in seen["url"]
    assert len(items) == 1
    paper = items[0]
    assert paper.provider == "europepmc"
    assert paper.title == "Heat stress and coral bleaching"
    assert paper.trust_tier == "peer-reviewed"
    assert paper.open_access_pdf_url == "https://europepmc.org/articles/PMC123?pdf=render"
    assert paper.publisher == "Coral Reefs"
    assert paper.publication_year == 2023
    assert paper.citation_count == 12
    assert paper.authors == ["Smith J", "Rao K"]


def test_semantic_scholar_uses_arxiv_pdf_and_retries_without_a_bad_key() -> None:
    calls: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.headers.get("x-api-key"))
        if request.headers.get("x-api-key"):
            return httpx.Response(403)
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "paperId": "abc",
                        "title": "Attention Is All You Need",
                        "abstract": "We propose the Transformer.",
                        "year": 2017,
                        "venue": "NeurIPS",
                        "citationCount": 100000,
                        "externalIds": {"ArXiv": "1706.03762", "DOI": "10.5555/3295222"},
                        "authors": [{"name": "A. Vaswani"}],
                        "publicationTypes": ["JournalArticle"],
                    },
                    {"paperId": "x", "title": "Nothing to read"},
                ]
            },
        )

    items = search_semantic_scholar("transformer attention", api_key="wrong", client=_client(handler))
    assert calls == ["wrong", None]
    assert len(items) == 1
    paper = items[0]
    assert paper.provider == "semanticscholar"
    assert paper.trust_tier == "peer-reviewed"
    assert paper.open_access_pdf_url and paper.open_access_pdf_url.startswith("https://arxiv.org/pdf/1706.03762")
    assert paper.url == "https://doi.org/10.5555/3295222"


def test_new_providers_can_be_switched_off() -> None:
    settings = Settings(
        _env_file=None,
        discovery_semantic_scholar_enabled=False,
        discovery_europe_pmc_enabled=False,
    )
    assert settings.discovery_semantic_scholar_enabled is False
    assert settings.discovery_europe_pmc_enabled is False
    assert Settings(_env_file=None).discovery_semantic_scholar_enabled is True


# --- Ranking and filtering ---------------------------------------------------


def _paper(**overrides) -> DiscoveredSourceCandidate:
    values = dict(
        candidate_id="c1",
        content_level=ContentLevel.ABSTRACT,
        provider="openalex",
        trust_tier="peer-reviewed",
        source_type=SourceType.DOI,
        title="A paper",
        url="https://doi.org/10.1000/x",
        doi="10.1000/x",
        publisher="Nature",
        abstract="word " * 120,
        publication_year=2024,
    )
    values.update(overrides)
    return DiscoveredSourceCandidate(**values)


@pytest.mark.parametrize(
    ("url", "junk"),
    [
        ("https://www.coursehero.com/file/123", True),
        ("https://scribd.com/doc/1", True),
        ("https://www.omicsonline.org/paper", True),
        ("https://www.nature.com/articles/x", False),
        ("https://arxiv.org/abs/1706.03762", False),
        (None, False),
    ],
)
def test_junk_sites_are_recognised(url: str | None, junk: bool) -> None:
    assert is_junk_source(url) is junk


def test_recent_peer_reviewed_papers_rank_higher() -> None:
    recent = _paper(publication_year=2025)
    old = _paper(publication_year=1990)
    assert providers._recency_bonus(recent) > providers._recency_bonus(old) == 0.0
    assert providers._venue_bonus(_paper()) > providers._venue_bonus(_paper(publisher=None, doi=None))
    wiki = _paper(provider="wikipedia", trust_tier="institutional")
    assert providers._recency_bonus(wiki) == 0.0
    assert providers._venue_bonus(wiki) == 0.0


# --- Answer layout and limits --------------------------------------------------


def test_answer_style_depends_on_depth_and_online_sources() -> None:
    assert answer_style_for("Why do corals bleach?", "quick", online=True) is None
    assert answer_style_for("Why do corals bleach?", "deep", online=False) == "report"
    assert answer_style_for("Why do corals bleach?", "standard", online=True) == "report"
    assert answer_style_for("What is the title of this file?", "standard", online=False) is None


def test_report_prompt_asks_for_structure_and_length() -> None:
    hint = answer_format_hint("Why do corals bleach?", depth="standard", answer_style="report")
    for part in ("### Overview", "### Key findings", "### How the sources compare", "### Limitations"):
        assert part in hint
    assert "350" in hint
    deep = answer_format_hint("Why do corals bleach?", depth="deep", answer_style="report")
    assert "600" in deep
    compare = answer_format_hint("Compare CNNs and transformers", answer_style="report")
    assert "table" in compare
    followup = answer_format_hint("And what about recovery?", answer_style="followup")
    assert "150-400 words" in followup
    # Without a style, quick answers keep the old short layout.
    assert "### Overview" not in answer_format_hint("Why do corals bleach?", depth="quick")


def _evidence(index: int, document_id=None) -> EvidenceItem:
    return EvidenceItem(
        source_id=f"S{index}",
        document_id=document_id or uuid4(),
        chunk_id=uuid4(),
        paper_title=f"Paper {index}",
        authors=None,
        doi=None,
        page=None,
        section=None,
        text=f"Finding number {index} about coral heat stress.",
        rerank_score=1.0,
    )


def test_grounding_prompt_carries_the_report_layout() -> None:
    prompt = build_grounding_prompt(
        "Why do corals bleach?", [_evidence(1), _evidence(2)], research_depth="standard", answer_style="report"
    )
    assert "### Key findings" in prompt
    assert "Finding number 2" in prompt


class _Router:
    def __init__(self, content: str) -> None:
        self.content = content
        self.requests = []

    def generate(self, request, **_kwargs):
        self.requests.append(request)
        return LLMResponse(provider="gemini", model="m", content=self.content)


def test_generation_uses_the_bigger_token_limit_and_drops_loops() -> None:
    looping = (
        "### Overview\n\nCorals bleach when the water stays too warm for weeks [S1]. "
        "Corals bleach when the water stays too warm for weeks [S1]. Short one [S2]."
    )
    router = _Router(looping)
    service = GenerationService(router=router, max_new_tokens=700)
    answer = service.generate(
        "Why do corals bleach?",
        [_evidence(1), _evidence(2)],
        research_depth="standard",
        answer_style="report",
        max_new_tokens=REPORT_MIN_OUTPUT_TOKENS["standard"],
    )
    assert router.requests[0].max_tokens == 1536
    assert "### Key findings" in router.requests[0].user_prompt
    assert answer.count("too warm for weeks") == 1
    assert "Short one [S2]." in answer

    service.generate("Why?", [_evidence(1)])
    assert router.requests[1].max_tokens == 700
    assert FOLLOWUP_MAX_OUTPUT_TOKENS == 1024


def test_drop_repeated_sentences_keeps_normal_text() -> None:
    text = "### Key findings\n\n- First point [S1].\n- Second point [S2].\n\n| a | b |\n| - | - |"
    assert drop_repeated_sentences(text) == text


def test_online_runs_read_more_context() -> None:
    base = Settings(_env_file=None, final_context_k=6, evidence_char_budget=8000)
    wide = widen_for_online_sources(base)
    assert wide.final_context_k >= 10
    assert wide.evidence_char_budget >= 14000
    assert wide.evidence_max_items >= 20
    assert base.final_context_k == 6
    roomy = widen_for_online_sources(Settings(_env_file=None, final_context_k=12))
    assert roomy.final_context_k == 12


def _candidate(document_id, score: float, text: str) -> RetrievalCandidate:
    return RetrievalCandidate(
        chunk_id=uuid4(),
        document_id=document_id,
        paper_title=None,
        authors=None,
        doi=None,
        page=None,
        section=None,
        text=text,
        hybrid_score=score,
        rerank_score=score,
    )


def test_evidence_uses_every_online_source_before_more_of_one() -> None:
    long_paper, other_a, other_b = uuid4(), uuid4(), uuid4()
    candidates = [
        _candidate(long_paper, 0.95, "long 1"),
        _candidate(long_paper, 0.94, "long 2"),
        _candidate(long_paper, 0.93, "long 3"),
        _candidate(other_a, 0.60, "other a"),
        _candidate(other_b, 0.55, "other b"),
    ]
    plain = EvidenceBuilder().build(candidates, limit=3)
    assert {item.document_id for item in plain} == {long_paper}
    mixed = EvidenceBuilder().build(candidates, limit=3, diversify=True, min_extra_score=0.1)
    assert {item.document_id for item in mixed} == {long_paper, other_a, other_b}
    assert [item.source_id for item in mixed] == ["S1", "S2", "S3"]


# --- Provider request details ------------------------------------------------


def test_groq_reasoning_models_keep_the_budget_for_the_answer() -> None:
    adapter = GroqProviderAdapter(api_key="test")
    assert adapter.extra_payload("openai/gpt-oss-120b") == {"reasoning_effort": "low"}
    assert adapter.extra_payload("llama-3.3-70b-versatile") == {}


# --- Uploads -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("file_type", "expected"),
    [
        (DocumentType.PPTX, True),
        (DocumentType.XLSX, True),
        (DocumentType.PDF, False),
        (DocumentType.DOCX, False),
    ],
)
def test_slides_and_sheets_keep_their_file_name(file_type, expected) -> None:
    document = SimpleNamespace(name="helios_costs.xlsx", source_type=SourceType.UPLOADED_FILE, file_type=file_type)
    assert pipeline._shows_original_filename(document) is expected
    linked = SimpleNamespace(name="x.pptx", source_type=SourceType.WEB_PAGE, file_type=DocumentType.PPTX)
    assert pipeline._shows_original_filename(linked) is False


def test_which_upload_errors_are_retried() -> None:
    assert is_transient_ingestion_error(RuntimeError("cold start"))
    assert is_transient_ingestion_error(httpx.ReadTimeout("slow"))
    assert is_transient_ingestion_error(AppError("busy", status_code=503, code="x"))
    assert not is_transient_ingestion_error(AppError("bad", status_code=422, code="x"))
    assert not is_transient_ingestion_error(DocumentIngestionError("empty file"))


def test_youtube_proxy_and_blocked_message() -> None:
    adapter = YouTubeIngestionAdapter(client=_client(lambda r: httpx.Response(404)), proxy_url=" http://proxy:8080 ")
    assert adapter._proxy_url == "http://proxy:8080"
    assert adapter._use_transcript_library is False
    problems = _FetchProblems()
    problems.blocked = True
    message = str(problems.to_error())
    assert "upload the video or audio file" in message
    assert "text file" in message


def test_an_upload_that_fails_once_is_tried_again(client, monkeypatch) -> None:
    from tests.test_ingestion import DOCX_MIME, FakeDoclingAdapter, make_docx

    class FlakyAdapter(FakeDoclingAdapter):
        def parse(self, path, *, document_id, ingestion_version):
            if self.calls == 0:
                self.calls += 1
                raise RuntimeError("parser still warming up")
            return super().parse(path, document_id=document_id, ingestion_version=ingestion_version)

    flaky = FlakyAdapter()
    monkeypatch.setattr(pipeline, "ingestion_adapter_for", lambda settings: flaky)
    monkeypatch.setattr(pipeline, "INGESTION_RETRY_DELAY_SECONDS", 0)
    response = client.post("/api/v1/documents", files={"file": ("slides.docx", make_docx(), DOCX_MIME)})
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "indexed"
    assert flaky.calls == 2


def test_an_upload_that_keeps_failing_still_reports_the_error(client, monkeypatch) -> None:
    from tests.test_ingestion import DOCX_MIME, make_docx

    class Broken:
        calls = 0

        def parse(self, path, *, document_id, ingestion_version):
            Broken.calls += 1
            raise DocumentIngestionError("The fixture could not be parsed")

    monkeypatch.setattr(pipeline, "ingestion_adapter_for", lambda settings: Broken())
    response = client.post("/api/v1/documents", files={"file": ("bad.docx", make_docx(), DOCX_MIME)})
    assert response.status_code == 422
    assert Broken.calls == 1
