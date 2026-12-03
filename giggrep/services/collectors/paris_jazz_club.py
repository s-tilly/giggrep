"""Dedicated per-artist search collector for Paris Jazz Club (Schema.org, zero LLM tokens)."""

from __future__ import annotations

import datetime
import logging
import re
import time
from collections.abc import Sequence
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from django.utils import timezone

from giggrep.models import Artist, Event, Source
from giggrep.services.collectors.base import (
    BaseCollector,
    CandidateEvent,
    CollectionResult,
    register_collector,
)
from giggrep.services.http import HTML_CONTENT_TYPES, fetch_url, is_http_url
from giggrep.services.matcher import artist_matches_text

logger = logging.getLogger(__name__)

_TIME_PART_RE = re.compile(r"(\d{2}):(\d{2})")


def _parse_schema_start(raw: str) -> tuple[str, str]:
    cleaned = raw.strip()
    if len(cleaned) < 10:
        return "", ""
    date_part = cleaned[:10]
    try:
        datetime.date.fromisoformat(date_part)
    except ValueError:
        return "", ""
    time_match = _TIME_PART_RE.search(cleaned[10:])
    time_str = f"{time_match.group(1)}h{time_match.group(2)}" if time_match else ""
    return date_part, time_str


@register_collector
class ParisJazzClubCollector(BaseCollector):
    source_type = "paris_jazz_club"
    watchdog_drop_check = False
    request_delay_seconds: float = 0.15

    def collect(
        self,
        source: Source,
        active_artists: Sequence[Artist],
        *,
        force: bool = False,
    ) -> CollectionResult:
        today_iso = timezone.localdate().isoformat()
        events_by_key: dict[str, CandidateEvent] = {}
        valid_urls: set[str] = {source.url}

        for idx, artist in enumerate(active_artists):
            if idx > 0 and self.request_delay_seconds > 0:
                time.sleep(self.request_delay_seconds)

            fetched = fetch_url(
                source.url,
                allowed_content_types=HTML_CONTENT_TYPES,
                params={"q": artist.canonical_name},
            )
            soup = BeautifulSoup(fetched.text, "html.parser")
            schema_cards = soup.find_all(attrs={"itemtype": "http://schema.org/Event"})

            for card in schema_cards:
                name_tag = card.find(attrs={"itemprop": "name"})
                start_tag = card.find(attrs={"itemprop": "startDate"})
                if name_tag is None or start_tag is None:
                    continue

                title = " ".join(name_tag.get_text(" ", strip=True).split())
                if not title:
                    continue

                raw_start = str(start_tag.get("content") or start_tag.get_text(" ", strip=True))
                date_iso, time_str = _parse_schema_start(raw_start)
                if not date_iso or date_iso < today_iso:
                    continue

                if not artist_matches_text(artist, title, title):
                    continue

                loc_tag = card.find(attrs={"itemprop": "location"})
                venue = (
                    " ".join(loc_tag.get_text(" ", strip=True).split())
                    if loc_tag is not None
                    else "Paris Jazz Club"
                )
                # Strip trailing arrondissement label if concatenated without separator
                venue = re.sub(r"\s+Paris\s+\d+\s*(?:er|ème|e)\b.*$", "", venue, flags=re.IGNORECASE).strip() or "Paris Jazz Club"

                link_tag = card.find("a", href=True)
                event_url = urljoin(fetched.url, str(link_tag["href"]).strip()) if link_tag else ""
                if event_url and is_http_url(event_url):
                    valid_urls.add(event_url)
                else:
                    event_url = ""

                dedup_key = event_url or f"{date_iso}|{venue.lower()}|{title.lower()}"
                existing = events_by_key.get(dedup_key)
                if existing is not None:
                    if artist.id not in existing.matched_artist_ids:
                        existing.matched_artist_ids.append(artist.id)
                else:
                    events_by_key[dedup_key] = CandidateEvent(
                        title=title,
                        artist_text=title,
                        venue=venue,
                        date_iso=date_iso,
                        time_str=time_str,
                        event_url=event_url,
                        category=Event.Category.JAZZ_GROOVE,
                        matched_artist_ids=[artist.id],
                    )

        events = list(events_by_key.values())
        logger.info(
            "Paris Jazz Club : %d concert(s) suivi(s) trouvé(s) pour %d artiste(s) (0 token LLM).",
            len(events),
            len(active_artists),
        )
        return CollectionResult(
            status="ok",
            events=events,
            total_items_found=len(events),
            valid_urls=valid_urls,
            fallback_url=source.url,
        )
