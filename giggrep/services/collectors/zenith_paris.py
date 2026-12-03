"""Dedicated JSON feed collector for Zénith Paris – La Villette (zero LLM tokens)."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Sequence
from urllib.parse import quote

from django.utils import timezone

from giggrep.models import Artist, Event, Source
from giggrep.services.collectors.base import (
    BaseCollector,
    CandidateEvent,
    CollectionResult,
    register_collector,
)
from giggrep.services.http import JSON_CONTENT_TYPES, fetch_url
from giggrep.services.matcher import find_matching_artists

logger = logging.getLogger(__name__)

_NON_MUSIC_KEYWORDS = (
    "holiday on ice",
    "humour",
    "stand-up",
    "stand up",
    "cirque",
    "comedy",
    "comédie",
    "catch",
    "wrestling",
    "esport",
    "conférence",
)
_JAZZ_KEYWORDS = ("jazz", "funk", "soul", "groove", "blues")


def _infer_zenith_category(title: str, artist_text: str) -> str:
    combined = f"{title} {artist_text}".lower()
    if any(k in combined for k in _NON_MUSIC_KEYWORDS):
        return Event.Category.HORS_MUSIQUE
    if any(k in combined for k in _JAZZ_KEYWORDS):
        return Event.Category.JAZZ_GROOVE
    return Event.Category.AUTRE_MUSIQUE


@register_collector
class ZenithParisCollector(BaseCollector):
    source_type = "zenith_paris"
    watchdog_drop_check = True

    def collect(
        self,
        source: Source,
        active_artists: Sequence[Artist],
        *,
        force: bool = False,
    ) -> CollectionResult:
        today_iso = timezone.localdate().isoformat()
        fetched = fetch_url(source.url, allowed_content_types=JSON_CONTENT_TYPES)
        payload = json.loads(fetched.text)
        records = payload if isinstance(payload, list) else []

        events: list[CandidateEvent] = []
        valid_urls: set[str] = {source.public_program_url}
        seen_ids: set[str] = set()

        for record in records:
            if not isinstance(record, dict):
                continue
            notes = [str(n).lower() for n in (record.get("notes") or [])]
            if any("aucun événement publié" in n or "annulé" in n for n in notes):
                continue

            date_iso = str(record.get("firstDateRaw") or "").strip()
            if not date_iso or date_iso < today_iso:
                continue

            title = str(record.get("showName") or record.get("artistName") or "").strip()
            artist_text = str(record.get("artistName") or title).strip()
            if not title:
                continue

            show_id = str(record.get("id") or f"{date_iso}|{title.lower()}")
            if show_id in seen_ids:
                continue
            seen_ids.add(show_id)

            slug = str(record.get("slug") or "").strip()
            if slug:
                event_url = f"https://le-zenith.com/shows/{quote(slug, safe='-_.~')}"
                valid_urls.add(event_url)
            else:
                event_url = ""

            category = _infer_zenith_category(title, artist_text)
            matched = find_matching_artists(active_artists, title, artist_text, category)

            events.append(
                CandidateEvent(
                    title=title,
                    artist_text=artist_text,
                    venue="Zénith Paris – La Villette",
                    date_iso=date_iso,
                    time_str="",
                    event_url=event_url,
                    category=category,
                    matched_artist_ids=[artist.id for artist in matched],
                )
            )

        events.sort(key=lambda e: (e.date_iso, e.title))
        canonical = json.dumps(
            [(e.date_iso, e.title, e.artist_text, e.event_url) for e in events],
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
            "Zénith Paris : %d concert(s) à venir extrait(s) (0 token LLM).",
            len(events),
        )
        return CollectionResult(
            status="ok",
            events=events,
            total_items_found=len(events),
            content_hash=content_hash,
            valid_urls=valid_urls,
            fallback_url=source.public_program_url,
        )
