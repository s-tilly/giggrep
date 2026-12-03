"""Dedicated JSON REST API collector for L'Olympia (zero LLM tokens)."""

from __future__ import annotations

import hashlib
import html
import json
import logging
import re
from collections.abc import Sequence

from django.conf import settings
from django.utils import timezone

from giggrep.models import Artist, Event, Source
from giggrep.services.collectors.base import (
    BaseCollector,
    CandidateEvent,
    CollectionResult,
    register_collector,
)
from giggrep.services.http import JSON_CONTENT_TYPES, fetch_url, is_http_url
from giggrep.services.matcher import find_matching_artists

logger = logging.getLogger(__name__)

_TIME_RE = re.compile(r"(\d{2}):(\d{2})")
_JAZZ_KEYWORDS = ("jazz", "funk", "soul", "groove", "blues", "rnb", "r&b")
_NON_MUSIC_KEYWORDS = ("humour", "danse", "podcast", "enfants", "théâtre", "theatre", "conférence", "magie")


def _infer_olympia_category(item: dict) -> str:
    terms = item.get("terms") or {}
    term_tokens: list[str] = []
    for entries in terms.values():
        if not isinstance(entries, list):
            continue
        for term in entries:
            if isinstance(term, dict):
                term_tokens.append(str(term.get("name") or "").lower())
                term_tokens.append(str(term.get("slug") or "").lower())
    joined = " ".join(term_tokens)
    if any(k in joined for k in _JAZZ_KEYWORDS):
        return Event.Category.JAZZ_GROOVE
    if any(k in joined for k in _NON_MUSIC_KEYWORDS):
        return Event.Category.HORS_MUSIQUE
    return Event.Category.AUTRE_MUSIQUE


@register_collector
class OlympiaCollector(BaseCollector):
    source_type = "olympia"
    watchdog_drop_check = True

    def collect(
        self,
        source: Source,
        active_artists: Sequence[Artist],
        *,
        force: bool = False,
    ) -> CollectionResult:
        today_iso = timezone.localdate().isoformat()
        max_pages = max(1, int(getattr(settings, "MAX_PAGES_PER_SOURCE", 5)))

        # Page 1 tells us nb_pages; Olympia returns events ordered chronologically so future events sit on the last pages
        first_res = fetch_url(
            source.url,
            allowed_content_types=JSON_CONTENT_TYPES,
            params={"lang": "fr", "page": "1", "posts_per_page": "100"},
        )
        first_data = json.loads(first_res.text)
        nb_pages = max(1, int(first_data.get("nb_pages") or 1))

        raw_future_items: list[dict] = []
        pages_scanned = 0

        if nb_pages == 1:
            pages_to_fetch = [1]
        else:
            start_page = nb_pages
            min_page = max(1, nb_pages - max_pages + 1)
            pages_to_fetch = list(range(start_page, min_page - 1, -1))

        for page_num in pages_to_fetch:
            if page_num == 1:
                page_data = first_data
            else:
                res = fetch_url(
                    source.url,
                    allowed_content_types=JSON_CONTENT_TYPES,
                    params={"lang": "fr", "page": str(page_num), "posts_per_page": "100"},
                )
                page_data = json.loads(res.text)

            pages_scanned += 1
            items = list(page_data.get("items") or [])
            page_future = [
                it
                for it in items
                if str((it.get("meta") or {}).get("begin_date_ymd") or "") >= today_iso
            ]
            raw_future_items.extend(page_future)
            if not page_future and page_num != 1:
                break

        events: list[CandidateEvent] = []
        valid_urls: set[str] = {source.public_program_url}
        seen_ids: set[str] = set()

        for item in raw_future_items:
            post_id = str(item.get("ID") or item.get("post_id") or "")
            if post_id and post_id in seen_ids:
                continue
            if post_id:
                seen_ids.add(post_id)

            title = html.unescape(str(item.get("post_title") or "")).strip()
            if not title:
                continue

            meta = item.get("meta") or {}
            date_iso = str(meta.get("begin_date_ymd") or "").strip()
            if not date_iso or date_iso < today_iso:
                continue

            begin_full = str(meta.get("begin_date") or "")
            time_match = _TIME_RE.search(begin_full[10:]) if len(begin_full) > 10 else None
            time_str = f"{time_match.group(1)}h{time_match.group(2)}" if time_match else ""

            event_url = str(item.get("permalink") or "").strip()
            if event_url and is_http_url(event_url):
                valid_urls.add(event_url)
            else:
                event_url = ""

            category = _infer_olympia_category(item)
            matched = find_matching_artists(active_artists, title, title, category)

            events.append(
                CandidateEvent(
                    title=title,
                    artist_text=title,
                    venue="L'Olympia",
                    date_iso=date_iso,
                    time_str=time_str,
                    event_url=event_url,
                    category=category,
                    matched_artist_ids=[artist.id for artist in matched],
                )
            )

        events.sort(key=lambda e: (e.date_iso, e.time_str, e.title))
        canonical = json.dumps(
            [(e.date_iso, e.time_str, e.title, e.event_url, e.category) for e in events],
            ensure_ascii=False,
        )
        content_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

        if not force and source.last_content_hash and content_hash == source.last_content_hash:
            return CollectionResult(
                status="unchanged",
                content_hash=content_hash,
                total_items_found=len(events),
                fallback_url=source.public_program_url,
            )

        logger.info(
            "L'Olympia : %d concert(s) à venir extrait(s) sur %d page(s) JSON (0 token LLM).",
            len(events),
            pages_scanned,
        )
        return CollectionResult(
            status="ok",
            events=events,
            total_items_found=len(events),
            content_hash=content_hash,
            valid_urls=valid_urls,
            fallback_url=source.public_program_url,
        )
