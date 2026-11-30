"""OpenData Paris (Que Faire à Paris) public JSON API collector."""

from __future__ import annotations

import datetime
import hashlib
import json
from collections.abc import Sequence

from django.utils import timezone

from giggrep.models import Artist, Event, Source
from giggrep.services.collectors.base import (
    BaseCollector,
    CandidateEvent,
    CollectionResult,
    register_collector,
)
from giggrep.services.http import JSON_CONTENT_TYPES, fetch_url, is_http_url
from giggrep.services.matcher import artist_matches_text

_MUSIC_TAGS = ("concert", "musique", "spectacle musical", "festival", "opera", "opéra")
_JAZZ_GROOVE_KEYWORDS = ("jazz", "funk", "soul", "groove", "blues")
_NON_MUSIC_TAGS = ("expo", "exposition", "atelier", "visite", "conférence", "conference", "cinéma", "cinema")


def _infer_category(tags: str, title: str, lead_text: str) -> str:
    tags_lower = tags.lower()
    combined_lower = f"{tags_lower} {title.lower()} {lead_text.lower()}"
    is_music = any(tag in tags_lower for tag in _MUSIC_TAGS)
    is_non_music = any(tag in tags_lower for tag in _NON_MUSIC_TAGS)

    if is_non_music and not is_music:
        return Event.Category.HORS_MUSIQUE
    if is_music and any(kw in combined_lower for kw in _JAZZ_GROOVE_KEYWORDS):
        return Event.Category.JAZZ_GROOVE
    if is_music:
        return Event.Category.AUTRE_MUSIQUE
    return Event.Category.HORS_MUSIQUE


def _parse_local_datetime(raw_iso: str) -> tuple[str, str]:
    if not raw_iso:
        return "", ""
    try:
        dt = datetime.datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
    except ValueError:
        return "", ""
    if timezone.is_aware(dt):
        dt = timezone.localtime(dt)
    time_str = f"{dt.hour:02d}h{dt.minute:02d}" if (dt.hour or dt.minute) else ""
    return dt.date().isoformat(), time_str


@register_collector
class OpenDataParisCollector(BaseCollector):
    source_type = "opendata_paris"
    watchdog_drop_check = True

    def collect(
        self,
        source: Source,
        active_artists: Sequence[Artist],
        *,
        force: bool = False,
    ) -> CollectionResult:
        today_iso = timezone.localdate().isoformat()
        venue_query = (source.parser_hint or source.name).strip().replace('"', "")
        params = {
            "where": f'address_name like "{venue_query}" AND date_start >= "{today_iso}"',
            "limit": "100",
            "order_by": "date_start asc",
        }
        fetched = fetch_url(
            source.url,
            allowed_content_types=JSON_CONTENT_TYPES,
            params=params,
        )
        payload = json.loads(fetched.text)
        records = list(payload.get("results") or [])

        canonical = json.dumps(records, ensure_ascii=False, sort_keys=True)
        content_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if not force and source.last_content_hash and content_hash == source.last_content_hash:
            return CollectionResult(
                status="unchanged",
                content_hash=content_hash,
                total_items_found=len(records),
                fallback_url=source.url,
            )

        events: list[CandidateEvent] = []
        valid_urls: set[str] = {source.url}

        for record in records:
            title = str(record.get("title") or "").strip()
            if not title:
                continue
            date_iso, time_str = _parse_local_datetime(str(record.get("date_start") or "").strip())
            if not date_iso:
                continue

            venue = str(record.get("address_name") or source.name).strip()
            tags = str(record.get("qfap_tags") or "")
            lead_text = str(record.get("lead_text") or "")
            event_url = str(record.get("url") or "").strip()
            if event_url and is_http_url(event_url):
                valid_urls.add(event_url)
            else:
                event_url = ""

            category = _infer_category(tags, title, lead_text)
            matched_ids: list[int] = []
            if category != Event.Category.HORS_MUSIQUE:
                matched_ids = [
                    artist.id
                    for artist in active_artists
                    if artist_matches_text(artist, title, lead_text)
                ]

            events.append(
                CandidateEvent(
                    title=title,
                    artist_text=title,
                    venue=venue,
                    date_iso=date_iso,
                    time_str=time_str,
                    event_url=event_url,
                    category=category,
                    matched_artist_ids=matched_ids,
                )
            )

        return CollectionResult(
            status="ok",
            events=events,
            total_items_found=len(records),
            content_hash=content_hash,
            valid_urls=valid_urls,
            fallback_url="https://philharmoniedeparis.fr/fr/agenda",
        )
