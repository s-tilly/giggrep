"""Dedicated monthly collector for Sunset-Sunside jazz club (zero LLM tokens)."""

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
from django.utils import timezone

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

_MONTH_URL_RE = re.compile(r"/agenda/(\d{4})/(\d{2})/?$")
_FRENCH_MONTH_ABBR = {
    "jan": 1,
    "janv": 1,
    "fev": 2,
    "fevr": 2,
    "mar": 3,
    "mars": 3,
    "avr": 4,
    "mai": 5,
    "juin": 6,
    "juil": 7,
    "aou": 8,
    "aout": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


def _is_same_domain(url_a: str, url_b: str) -> bool:
    host_a = (urlparse(url_a).hostname or "").lower()
    host_b = (urlparse(url_b).hostname or "").lower()
    return bool(host_a) and host_a == host_b


def _extract_monthly_urls(html: str, base_url: str, today: datetime.date) -> list[tuple[int, int, str]]:
    """Extract sorted upcoming /agenda/YYYY/MM/ links from Sunset-Sunside agenda HTML."""
    soup = BeautifulSoup(html, "html.parser")
    found: dict[tuple[int, int], str] = {}
    for anchor in soup.find_all("a", href=True):
        abs_url = urljoin(base_url, str(anchor["href"]).strip())
        if not is_http_url(abs_url) or not _is_same_domain(base_url, abs_url):
            continue
        match = _MONTH_URL_RE.search(urlparse(abs_url).path)
        if not match:
            continue
        year = int(match.group(1))
        month = int(match.group(2))
        if not (1 <= month <= 12):
            continue
        if (year, month) < (today.year, today.month):
            continue
        found.setdefault((year, month), abs_url)

    return [(year, month, url) for (year, month), url in sorted(found.items())]


def _parse_month_cards(
    html: str,
    *,
    page_url: str,
    year: int,
    month: int,
    active_artists: Sequence[Artist],
) -> tuple[list[CandidateEvent], set[str]]:
    """Parse all concert cards from a single Sunset-Sunside monthly HTML page."""
    soup = BeautifulSoup(html, "html.parser")
    events: list[CandidateEvent] = []
    valid_urls: set[str] = set()

    for anchor in soup.find_all("a", href=True):
        raw_href = str(anchor["href"]).strip()
        if "/concert/" not in raw_href:
            continue
        title_tag = anchor.find("h3", class_="titre-item")
        if title_tag is None:
            continue
        title = " ".join(title_tag.get_text(" ", strip=True).split())
        if not title:
            continue

        # Primary date is the <p class="date"> outside <div class="crosssell">
        date_p = next(
            (
                p
                for p in anchor.find_all("p", class_="date")
                if not p.find_parent("div", class_="crosssell")
            ),
            None,
        )
        if date_p is None:
            continue
        day_tag = date_p.find("span", class_="jour")
        if day_tag is None:
            continue
        day_digits = re.sub(r"\D+", "", day_tag.get_text(strip=True))
        if not day_digits:
            continue

        card_month = month
        month_tag = date_p.find("span", class_="mois")
        if month_tag is not None:
            abbr = normalize_text(month_tag.get_text(strip=True))
            if abbr in _FRENCH_MONTH_ABBR:
                card_month = _FRENCH_MONTH_ABBR[abbr]

        try:
            event_date = datetime.date(year, card_month, int(day_digits))
        except ValueError:
            continue

        room_tag = anchor.find("span", class_="lieu")
        room = room_tag.get_text(" ", strip=True) if room_tag else ""
        venue = f"Sunset-Sunside ({room})" if room else "Sunset-Sunside"

        times = [
            " ".join(span.get_text(" ", strip=True).split())
            for span in anchor.find_all("span", class_="heure")
            if span.get_text(strip=True)
        ]
        time_str = ", ".join(times)[:20]

        event_url = urljoin(page_url, raw_href)
        if is_http_url(event_url):
            valid_urls.add(event_url)
        else:
            event_url = ""

        matched = find_matching_artists(
            active_artists,
            title,
            title,
            Event.Category.JAZZ_GROOVE,
        )
        events.append(
            CandidateEvent(
                title=title,
                artist_text=title,
                venue=venue,
                date_iso=event_date.isoformat(),
                time_str=time_str,
                event_url=event_url,
                category=Event.Category.JAZZ_GROOVE,
                matched_artist_ids=[artist.id for artist in matched],
            )
        )

    return events, valid_urls


@register_collector
class SunsetSunsideCollector(BaseCollector):
    source_type = "sunset_sunside"
    watchdog_drop_check = True

    def collect(
        self,
        source: Source,
        active_artists: Sequence[Artist],
        *,
        force: bool = False,
    ) -> CollectionResult:
        today = timezone.localdate()
        max_months = max(1, int(getattr(settings, "MAX_PAGES_PER_SOURCE", 5)))

        root_fetched = fetch_url(source.url, allowed_content_types=HTML_CONTENT_TYPES)
        month_targets = _extract_monthly_urls(root_fetched.text, root_fetched.url, today)[
            :max_months
        ]
        if not month_targets:
            month_targets = [(today.year, today.month, root_fetched.url)]

        all_events: list[CandidateEvent] = []
        valid_urls: set[str] = {source.url}
        seen_keys: set[tuple[str, str, str]] = set()
        pages_fetched = 0

        for year, month, month_url in month_targets:
            if (year, month) == (today.year, today.month):
                page_html = root_fetched.text
                page_url = root_fetched.url
            else:
                try:
                    fetched = fetch_url(month_url, allowed_content_types=HTML_CONTENT_TYPES)
                except HttpFetchError as exc:
                    logger.warning("Échec mensuel Sunset-Sunside %s : %s", month_url, exc)
                    continue
                page_html = fetched.text
                page_url = fetched.url

            pages_fetched += 1
            page_events, page_urls = _parse_month_cards(
                page_html,
                page_url=page_url,
                year=year,
                month=month,
                active_artists=active_artists,
            )
            valid_urls.update(page_urls)
            for item in page_events:
                dedup_key = (item.date_iso, item.venue.lower(), item.title.lower())
                if dedup_key not in seen_keys:
                    seen_keys.add(dedup_key)
                    all_events.append(item)

        canonical_payload = json.dumps(
            [
                (e.date_iso, e.time_str, e.venue, e.title, e.event_url)
                for e in all_events
            ],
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
            "Sunset-Sunside : %d concert(s) extrait(s) sur %d mois (0 token LLM).",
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
