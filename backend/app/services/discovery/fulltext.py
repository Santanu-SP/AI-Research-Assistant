"""Find the free full text of an open-access paper when the first PDF link fails.

Links from OpenAlex, Crossref and others are often stale, blocked or point at a
landing page. This module looks in a few more places, in this order:

1. ``citation_pdf_url`` and other PDF links on the paper's landing page;
2. every PDF location OpenAlex knows for the DOI;
3. Unpaywall (only when ``DISCOVERY_MAILTO`` is set, as Unpaywall asks for it);
4. the article text on the landing page itself.

Every request goes through the same SSRF checks as the rest of discovery.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup
import httpx

from app.services.ingestion.web import (
    extract_clean_html_sections,
    get_following_safe_redirects,
    validate_public_url,
)

logger = logging.getLogger(__name__)

# Below this, extracted page text is a cookie banner, a login form or a
# teaser, not a paper.
MIN_FULL_TEXT_CHARS = 1500
MAX_LANDING_PAGE_BYTES = 8 * 1024 * 1024
MAX_PDF_LINKS = 4

USER_AGENT = (
    "Mozilla/5.0 (compatible; AIResearchAssistant/1.0; "
    "+https://github.com/Santanu-SP/AI-Research-Assistant)"
)
HTML_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
}
JSON_HEADERS = {"User-Agent": USER_AGENT, "Accept": "application/json"}

_LOGIN_HINTS = re.compile(
    r"\b(log ?in|sign ?in|register|subscribe|purchase|access denied|"
    r"institutional access|verify you are human|just a moment)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class LandingPage:
    url: str
    html: str


def fetch_landing_page(url: str, client: httpx.Client) -> LandingPage | None:
    """Fetch the paper's landing page (DOI links redirect to the publisher)."""
    try:
        response = get_following_safe_redirects(client, url, headers=HTML_HEADERS)
    except Exception as exc:  # noqa: BLE001 - a missing page only means "try the next place"
        logger.info("Landing page fetch failed for %s (%s)", url, exc)
        return None
    if response.status_code != 200:
        logger.info("Landing page %s answered %s", url, response.status_code)
        return None
    content_type = response.headers.get("content-type", "").lower()
    if "html" not in content_type and "xml" not in content_type:
        return None
    if len(response.content) > MAX_LANDING_PAGE_BYTES:
        return None
    return LandingPage(url=str(response.url), html=response.text)


def pdf_links_on_page(page: LandingPage) -> list[str]:
    """PDF links publishers put in the page head for indexers (Google Scholar tags)."""
    soup = BeautifulSoup(page.html, "html.parser")
    links: list[str] = []
    for meta in soup.find_all("meta"):
        name = str(meta.get("name") or meta.get("property") or "").strip().lower()
        if name in {"citation_pdf_url", "bepress_citation_pdf_url", "eprints.document_url"}:
            links.append(str(meta.get("content") or ""))
    for link in soup.find_all("link"):
        if str(link.get("type") or "").lower() == "application/pdf":
            links.append(str(link.get("href") or ""))
    return _unique_urls(urljoin(page.url, link.strip()) for link in links if link and link.strip())


def openalex_pdf_links(doi: str, client: httpx.Client, *, mailto: str | None = None) -> list[str]:
    """Every PDF location OpenAlex lists for a DOI, best one first."""
    params = {"select": "best_oa_location,locations"}
    if mailto:
        params["mailto"] = mailto
    try:
        response = client.get(
            f"https://api.openalex.org/works/doi:{quote(doi, safe='/')}",
            params=params,
            headers=JSON_HEADERS,
        )
        if response.status_code != 200:
            return []
        work = response.json()
    except Exception as exc:  # noqa: BLE001
        logger.info("OpenAlex location lookup failed for %s (%s)", doi, exc)
        return []
    if not isinstance(work, dict):
        return []
    locations = [work.get("best_oa_location") or {}, *(work.get("locations") or [])]
    return _unique_urls(
        str(location.get("pdf_url") or "")
        for location in locations
        if isinstance(location, dict) and location.get("pdf_url")
    )


def unpaywall_pdf_links(doi: str, client: httpx.Client, *, mailto: str | None) -> list[str]:
    """PDF links from Unpaywall. Unpaywall needs a contact email, so skip without one."""
    if not mailto:
        return []
    try:
        response = client.get(
            f"https://api.unpaywall.org/v2/{quote(doi, safe='/')}",
            params={"email": mailto},
            headers=JSON_HEADERS,
        )
        if response.status_code != 200:
            return []
        record = response.json()
    except Exception as exc:  # noqa: BLE001
        logger.info("Unpaywall lookup failed for %s (%s)", doi, exc)
        return []
    locations = [record.get("best_oa_location") or {}, *(record.get("oa_locations") or [])]
    return _unique_urls(
        str(location.get("url_for_pdf") or "")
        for location in locations
        if isinstance(location, dict) and location.get("url_for_pdf")
    )


def article_sections(page: LandingPage) -> tuple[str | None, list[tuple[str | None, str]]] | None:
    """The article text on the landing page, or None when it is not a full paper."""
    title, sections = extract_clean_html_sections(page.html)
    text = "\n".join(body for _, body in sections)
    if not is_substantial_text(text):
        return None
    return title, sections


def is_substantial_text(text: str, *, minimum: int = MIN_FULL_TEXT_CHARS) -> bool:
    """True for real article text; False for near-empty pages and login walls."""
    cleaned = " ".join((text or "").split())
    if len(cleaned) < minimum:
        return False
    # A login or paywall page is short and mostly about signing in.
    if len(cleaned) < minimum * 3 and len(_LOGIN_HINTS.findall(cleaned)) >= 3:
        return False
    return True


def _unique_urls(urls) -> list[str]:
    seen: list[str] = []
    for url in urls:
        cleaned = (url or "").strip()
        if not cleaned or cleaned in seen:
            continue
        try:
            validate_public_url(cleaned)
        except Exception:  # noqa: BLE001 - unsafe or odd links are skipped, not followed
            continue
        seen.append(cleaned)
    return seen
