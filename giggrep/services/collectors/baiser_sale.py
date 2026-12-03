"""Dedicated paginated collector for Le Baiser Salé jazz club (zero LLM tokens)."""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import re
from collections.abc import Sequence
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from django.conf import settings

from giggrep.models import Artist, Event, Source
from giggrep.services.collectors.base import (
    BaseCollector,
    CandidateEvent,
    CollectionResult,
    register_collector,
)
from giggrep.services.http import HTML_CONTENT_TYPES, HttpFetchError, fetch_url, is_http_url
from giggrep.services.matcher import find_matching_artists, normalize_text

logger = logging.getLogger(__name__)

_PAGE_NUM_RE = re.compile(r"/agenda/page-(\d+)/?$")
_FR_DATE_RE = re.compile(r"(\d{1,2})\s+([a-zA-Zéèêëàâîïôöùûüç.]+)\s+(\d{4})")
_TIME_RE = re.compile(r"(\d{1,2})\s*[:hH]\s*(\d{2})")

_FRENCH_MONTHS = {
    "jan": 1,
    "janv": 1,
    "janvier": 1,
    "fev": 2,
    "fevr": 2,
    "fevrier": 2,
    "mar": 3,
    "mars": 3,
    "avr": 4,
    "avril": 4,
    "mai": 5,
    "juin": 6,
    "juil": 7,
    "juillet": 7,
    "aou": 8,
    "aout": 8,
    "sep": 9,
    "sept": 9,
    "septembre": 9,
    "oct": 10,
    "octobre": 10,
    "nov": 11,
    "novembre": 11,
    "dec": 12,
    "decembre": 12,
}


def _parse_french_date(raw_text: str) -> str:
    match = _FR_DATE_RE.search(raw_text)
    if not match:
        return ""
    day = int(match.group(1))
    month_token = normalize_text(match.group(2))
    year = int(match.group(3))
    month = _FRENCH_MONTHS.get(month_token)
    if month is None:
        return ""
    try:
        return datetime.date(year, month, day).isoformat()
    except ValueError:
        return ""


def _parse_agenda_page(
    html: str,
    *,
    page_url: str,
    active_artists: Sequence[Artist],
) -> tuple[list[CandidateEvent], set[str], list[tuple[int, str]]]:
    soup = BeautifulSoup(html, "html.parser")
    events: list[CandidateEvent] = []
    valid_urls: set[str] = set()
    page_links: dict[int, str] = {}

    base_host = (urlparse(page_url).hostname or "").lower()
    for anchor in soup.find_all("a", href=True):
        abs_url = urljoin(page_url, str(anchor["href"]).strip())
        if not is_http_url(abs_url) or (urlparse(abs_url).hostname or "").lower() != base_host:
            continue
        m_page = _PAGE_NUM_RE.search(urlparse(abs_url).path)
        if m_page:
            page_num = int(m_page.group(1))
            if page_num >= 2:
                page_links.setdefault(page_num, abs_url)

    for block in soup.find_all("div", class_="agenda-list"):
        current_date_iso = ""
        for child in block.find_all("div", class_="agenda-line", recursive=False):
            classes = child.get("class") or []
            if "date-timeline" in classes:
                parsed = _parse_french_date(child.get_text(" ", strip=True))
                if parsed:
                    current_date_iso = parsed
                continue

            if not current_date_iso:
                continue

            for wrapper in child.find_all("div", class_="artist-wrapper"):
                name_tag = wrapper.find(["h2", "h3"], class_="artist-name")
                subtitle_tag = wrapper.find(["h3", "h4"], class_="artist-title")
                title = " ".join(name_tag.get_text(" ", strip=True).split()) if name_tag else ""
                artist_text = (
                    " ".join(subtitle_tag.get_text(" ", strip=True).split())
                    if subtitle_tag
                    else title
                )
                if not title and artist_text:
                    title = artist_text
                if not title:
                    continue

                time_tag = wrapper.find("div", class_="artist-date")
                time_str = ""
                if time_tag is not None:
                    m_time = _TIME_RE.search(time_tag.get_text(" ", strip=True))
                    if m_time:
                        time_str = f"{int(m_time.group(1)):02d}h{m_time.group(2)}"

                link_tag = wrapper.find("a", class_="link-concert", href=True)
                event_url = (
                    urljoin(page_url, str(link_tag["href"]).strip())
                    if link_tag is not None
                    else ""
                )
                if event_url and is_http_url(event_url):
                    valid_urls.add(event_url)
                else:
                    event_url = ""

                matched = find_matching_artists(
                    active_artists,
                    title,
                    artist_text,
                    Event.Category.JAZZ_GROOVE,
                )
                events.append(
                    CandidateEvent(
                        title=title,
                        artist_text=artist_text,
                        venue="Le Baiser Salé",
                        date_iso=current_date_iso,
                        time_str=time_str,
                        event_url=event_url,
                        category=Event.Category.JAZZ_GROOVE,
                        matched_artist_ids=[artist.id for artist in matched],
                    )
                )

    return events, valid_urls, sorted(page_links.items())


@register_collector
class BaiserSaleCollector(BaseCollector):
    source_type = "baiser_sale"
    watchdog_drop_check = True

    def collect(
        self,
        source: Source,
        active_artists: Sequence[Artist],
        *,
        force: bool = False,
    ) -> CollectionResult:
        max_pages = max(1, int(getattr(settings, "MAX_PAGES_PER_SOURCE", 5)))
        first_fetched = fetch_url(source.url, allowed_content_types=HTML_CONTENT_TYPES)

        first_events, valid_urls, next_pages = _parse_agenda_page(
            first_fetched.text,
            page_url=first_fetched.url,
            active_artists=active_artists,
        )
        valid_urls.add(source.url)

        all_events: list[CandidateEvent] = []
        seen_keys: set[tuple[str, str, str]] = set()
        pages_fetched = 1

        def add_events(items: Sequence[CandidateEvent]) -> None:
            for item in items:
                key = (item.date_iso, item.time_str, item.title.lower())
                if key not in seen_keys:
                    seen_keys.add(key)
                    all_events.append(item)

        add_events(first_events)

        for _, next_url in next_pages[: max_pages - 1]:
            try:
                fetched = fetch_url(next_url, allowed_content_types=HTML_CONTENT_TYPES)
            except HttpFetchError as exc:
                logger.warning("Pagination Le Baiser Salé interrompue sur %s : %s", next_url, exc)
                break
            pages_fetched += 1
            page_events, page_urls, _ = _parse_agenda_page(
                fetched.text,
                page_url=fetched.url,
                active_artists=active_artists,
            )
            valid_urls.update(page_urls)
            add_events(page_events)

        canonical_payload = json.dumps(
            [(e.date_iso, e.time_str, e.title, e.artist_text, e.event_url) for e in all_events],
            ensure_ascii=False,
        )
        content_hash = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()

        if not force and source.last_content_hash and content_hash == source.last_content_hash:
            return CollectionResult(
                status="unchanged",
                content_hash=content_hash,
                total_items_found=len(all_events),
                fallback_url=source.url,
            )

        logger.info(
            "Le Baiser Salé : %d concert(s) extrait(s) sur %d page(s) (0 token LLM).",
            len(all_events),
            pages_fetched,
        )
        return CollectionResult(
            status="ok",
            events=all_events,
            total_items_found=len(all_events),
            content_hash=content_hash,
            valid_urls=valid_urls,
            fallback_url=source.url,
        )
