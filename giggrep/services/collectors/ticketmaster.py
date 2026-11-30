"""Ticketmaster Discovery API collector (30 km around Paris)."""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Sequence

from giggrep.models import Artist, Source
from giggrep.services.collectors.base import (
    BaseCollector,
    CandidateEvent,
    CollectionResult,
    register_collector,
)
from giggrep.services.http import JSON_CONTENT_TYPES, fetch_url, is_http_url
from giggrep.services.matcher import artist_matches_text

logger = logging.getLogger(__name__)

PARIS_LATLONG = "48.8566,2.3522"
PARIS_RADIUS_KM = "30"


@register_collector
class TicketmasterCollector(BaseCollector):
    source_type = "ticketmaster"
    watchdog_drop_check = False
    request_delay_seconds: float = 0.25

    def collect(
        self,
        source: Source,
        active_artists: Sequence[Artist],
        *,
        force: bool = False,
    ) -> CollectionResult:
        # Lazy read of TICKETMASTER_API_KEY only at runtime
        api_key = os.environ.get("TICKETMASTER_API_KEY", "").strip()
        if not api_key:
            logger.info("TICKETMASTER_API_KEY absente : source %s ignorée.", source.name)
            return CollectionResult(
                status="skipped",
                message="TICKETMASTER_API_KEY non définie ; source ignorée.",
            )

        events_by_tm_id: dict[str, CandidateEvent] = {}
        valid_urls: set[str] = {source.url}

        for idx, artist in enumerate(active_artists):
            if idx > 0 and self.request_delay_seconds > 0:
                time.sleep(self.request_delay_seconds)

            params = {
                "apikey": api_key,
                "keyword": artist.canonical_name,
                "latlong": PARIS_LATLONG,
                "radius": PARIS_RADIUS_KM,
                "unit": "km",
                "countryCode": "FR",
                "classificationName": "Music",
                "size": "20",
            }
            fetched = fetch_url(
                source.url,
                allowed_content_types=JSON_CONTENT_TYPES,
                params=params,
            )
            payload = json.loads(fetched.text)
            raw_events = (payload.get("_embedded") or {}).get("events") or []

            for raw_event in raw_events:
                tm_id = str(raw_event.get("id") or "").strip()
                title = str(raw_event.get("name") or "").strip()
                if not title:
                    continue

                embedded = raw_event.get("_embedded") or {}
                attractions = [
                    str(a.get("name") or "").strip()
                    for a in (embedded.get("attractions") or [])
                    if a.get("name")
                ]
                artist_text = ", ".join(attractions) if attractions else title

                # Filter out loose Ticketmaster keyword noise (homonyms/tributes/unrelated acts)
                if not artist_matches_text(artist, title, artist_text):
                    continue

                venues = embedded.get("venues") or []
                venue_name = (
                    str(venues[0].get("name") or "").strip() if venues else ""
                ) or "Paris"

                start_info = (raw_event.get("dates") or {}).get("start") or {}
                date_iso = str(start_info.get("localDate") or "").strip()
                raw_time = str(start_info.get("localTime") or "").strip()
                time_str = raw_time[:5] if len(raw_time) >= 5 else raw_time

                event_url = str(raw_event.get("url") or "").strip()
                if event_url and is_http_url(event_url):
                    valid_urls.add(event_url)
                else:
                    event_url = ""

                category = self._infer_category(raw_event)
                dedup_key = tm_id or f"{date_iso}|{venue_name}|{title}"
                existing = events_by_tm_id.get(dedup_key)
                if existing is not None:
                    if artist.id not in existing.matched_artist_ids:
                        existing.matched_artist_ids.append(artist.id)
                else:
                    events_by_tm_id[dedup_key] = CandidateEvent(
                        title=title,
                        artist_text=artist_text,
                        venue=venue_name,
                        date_iso=date_iso,
                        time_str=time_str,
                        event_url=event_url,
                        category=category,
                        matched_artist_ids=[artist.id],
                    )

        events = list(events_by_tm_id.values())
        return CollectionResult(
            status="ok",
            events=events,
            total_items_found=len(events),
            valid_urls=valid_urls,
            fallback_url=source.url,
        )

    @staticmethod
    def _infer_category(raw_event: dict) -> str:
        classifications = raw_event.get("classifications") or []
        genre_tokens: list[str] = []
        for item in classifications:
            for field in ("genre", "subGenre"):
                name = str((item.get(field) or {}).get("name") or "").lower()
                if name:
                    genre_tokens.append(name)
        joined = " ".join(genre_tokens)
        if any(k in joined for k in ("jazz", "funk", "soul", "groove", "blues", "r&b")):
            return "jazz_groove"
        return "autre_musique"
