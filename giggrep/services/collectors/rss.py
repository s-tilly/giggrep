"""RSS/Atom feed collector with automatic <link rel='alternate'> discovery."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Sequence
from urllib.parse import urljoin

import feedparser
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
from giggrep.services.http import (
    FEED_CONTENT_TYPES,
    HttpFetchError,
    fetch_url,
    html_to_markdown,
    is_http_url,
)
from giggrep.services.llm import TokenUsage, extract_events_from_rss_entries

logger = logging.getLogger(__name__)

RSS_ENTRIES_PER_BATCH = 25


def _strip_html(raw_text: str) -> str:
    if not raw_text:
        return ""
    if "<" not in raw_text:
        return " ".join(raw_text.split())
    return " ".join(BeautifulSoup(raw_text, "html.parser").get_text(" ").split())


@register_collector
class RssCollector(BaseCollector):
    source_type = "rss"
    watchdog_drop_check = True

    def collect(
        self,
        source: Source,
        active_artists: Sequence[Artist],
        *,
        force: bool = False,
    ) -> CollectionResult:
        fetched = fetch_url(source.url, allowed_content_types=FEED_CONTENT_TYPES)
        feed_url = fetched.url
        feed_text = fetched.text

        # Auto-discover native RSS/Atom link when source.url points to an HTML agenda page
        if "html" in fetched.content_type.lower():
            conversion = html_to_markdown(fetched.text, fetched.url)
            if not conversion.rss_url:
                raise HttpFetchError(
                    f"Aucun flux RSS/Atom (<link rel='alternate'>) détecté sur {source.url}."
                )
            feed_fetched = fetch_url(conversion.rss_url, allowed_content_types=FEED_CONTENT_TYPES)
            feed_url = feed_fetched.url
            feed_text = feed_fetched.text

        parsed_feed = feedparser.parse(feed_text)
        entries = list(parsed_feed.entries or [])
        if getattr(parsed_feed, "bozo", False) and not entries:
            raise HttpFetchError(f"Flux RSS/Atom invalide pour {source.name}.")

        normalized_entries: list[dict[str, str]] = []
        valid_urls: set[str] = {source.url}
        for entry in entries:
            raw_link = str(entry.get("link") or "").strip()
            abs_link = urljoin(feed_url, raw_link) if raw_link else ""
            if abs_link and is_http_url(abs_link):
                valid_urls.add(abs_link)
            else:
                abs_link = ""

            normalized_entries.append(
                {
                    "id": str(entry.get("id") or abs_link or entry.get("title") or "").strip(),
                    "title": _strip_html(str(entry.get("title") or "")),
                    "summary": _strip_html(str(entry.get("summary") or entry.get("description") or ""))[:1500],
                    "link": abs_link,
                    "published": str(entry.get("published") or entry.get("updated") or "").strip(),
                }
            )

        canonical_payload = json.dumps(normalized_entries, ensure_ascii=False, sort_keys=True)
        content_hash = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()

        if not force and source.last_content_hash and content_hash == source.last_content_hash:
            return CollectionResult(
                status="unchanged",
                content_hash=content_hash,
                total_items_found=len(normalized_entries),
                fallback_url=source.url,
            )

        entries_to_process = normalized_entries
        if not force:
            known_urls = set(
                Event.objects.filter(source=source).values_list("event_url", flat=True)
            )
            unseen = [e for e in normalized_entries if not e["link"] or e["link"] not in known_urls]
            if unseen:
                entries_to_process = unseen

        max_batches = int(getattr(settings, "MAX_CHUNKS_PER_SOURCE", 5))
        batches = [
            entries_to_process[i : i + RSS_ENTRIES_PER_BATCH]
            for i in range(0, len(entries_to_process), RSS_ENTRIES_PER_BATCH)
        ]
        warnings: list[str] = []
        if len(batches) > max_batches:
            batches = batches[:max_batches]
            warnings.append(
                f"Entrées RSS tronquées au plafond de {max_batches} lots pour {source.name}."
            )

        today = timezone.localdate()
        events: list[CandidateEvent] = []
        total_usage = TokenUsage()

        for batch in batches:
            if not batch:
                continue
            schema_result, batch_usage = extract_events_from_rss_entries(
                batch,
                source_name=source.name,
                source_url=source.url,
                parser_hint=source.parser_hint,
                active_artists=active_artists,
                today=today,
            )
            total_usage.add(batch_usage)
            for item in schema_result.events:
                events.append(
                    CandidateEvent(
                        title=item.title,
                        artist_text=item.artist_text,
                        venue=item.venue or source.name,
                        date_iso=item.date_iso,
                        time_str=item.time_str,
                        event_url=item.event_url,
                        category=item.category,
                        matched_artist_ids=list(item.matched_artist_ids),
                    )
                )

        return CollectionResult(
            status="ok",
            events=events,
            total_items_found=len(normalized_entries),
            content_hash=content_hash,
            valid_urls=valid_urls,
            fallback_url=source.url,
            warnings=warnings,
            usage=total_usage,
        )
