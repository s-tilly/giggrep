"""Generic HTML-to-Markdown + Gemini structured extraction collector."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from urllib.parse import urlparse

from django.utils import timezone

from giggrep.models import Artist, Source
from giggrep.services.collectors.base import (
    BaseCollector,
    CandidateEvent,
    CollectionResult,
    register_collector,
)
from giggrep.services.http import (
    HTML_CONTENT_TYPES,
    chunk_markdown,
    fetch_url,
    html_to_markdown,
    is_http_url,
)
from giggrep.services.llm import (
    TokenUsage,
    extract_events_from_markdown,
)

logger = logging.getLogger(__name__)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_same_domain(url_a: str, url_b: str) -> bool:
    host_a = (urlparse(url_a).hostname or "").lower()
    host_b = (urlparse(url_b).hostname or "").lower()
    return bool(host_a) and host_a == host_b


@register_collector
class HtmlLlmCollector(BaseCollector):
    source_type = "html_llm"
    watchdog_drop_check = True

    def _extract_chunks(
        self,
        *,
        markdown: str,
        source: Source,
        page_url: str,
        active_artists: Sequence[Artist],
        allow_follow_url: bool,
    ) -> tuple[list[CandidateEvent], str | None, list[str], TokenUsage]:
        chunks, truncated = chunk_markdown(markdown)
        warnings: list[str] = []
        if truncated:
            warnings.append(
                f"Contenu Markdown tronqué au plafond de {len(chunks)} chunks pour {source.name}."
            )

        today = timezone.localdate()
        events: list[CandidateEvent] = []
        follow_url: str | None = None
        usage = TokenUsage()

        for idx, chunk in enumerate(chunks):
            schema_result, chunk_usage = extract_events_from_markdown(
                chunk,
                source_name=source.name,
                source_url=page_url,
                parser_hint=source.parser_hint,
                active_artists=active_artists,
                today=today,
                allow_follow_url=allow_follow_url and idx == 0,
            )
            usage.add(chunk_usage)
            if allow_follow_url and idx == 0 and schema_result.follow_url:
                follow_url = schema_result.follow_url.strip()
            for item in schema_result.events:
                events.append(
                    CandidateEvent(
                        title=item.title,
                        artist_text=item.artist_text,
                        venue=item.venue,
                        date_iso=item.date_iso,
                        time_str=item.time_str,
                        event_url=item.event_url,
                        category=item.category,
                        matched_artist_ids=list(item.matched_artist_ids),
                    )
                )

        return events, follow_url, warnings, usage

    def collect(
        self,
        source: Source,
        active_artists: Sequence[Artist],
        *,
        force: bool = False,
    ) -> CollectionResult:
        fetched = fetch_url(source.url, allowed_content_types=HTML_CONTENT_TYPES)
        conversion = html_to_markdown(fetched.text, fetched.url)
        content_hash = _sha256_text(conversion.markdown)

        if not force and source.last_content_hash and content_hash == source.last_content_hash:
            return CollectionResult(
                status="unchanged",
                content_hash=content_hash,
                total_items_found=source.last_event_count,
                fallback_url=fetched.url,
            )

        events, follow_url, warnings, total_usage = self._extract_chunks(
            markdown=conversion.markdown,
            source=source,
            page_url=fetched.url,
            active_artists=active_artists,
            allow_follow_url=True,
        )

        final_hash = content_hash
        final_valid_urls = conversion.valid_urls
        final_url = fetched.url

        # Controlled 1-hop follow_url when homepage yields 0 events
        if (
            not events
            and follow_url
            and is_http_url(follow_url)
            and follow_url in conversion.valid_urls
            and _is_same_domain(fetched.url, follow_url)
            and follow_url != fetched.url
        ):
            logger.info("Rebond contrôlé (1 saut) pour %s -> %s", source.name, follow_url)
            target_fetched = fetch_url(follow_url, allowed_content_types=HTML_CONTENT_TYPES)
            target_conversion = html_to_markdown(target_fetched.text, target_fetched.url)
            target_hash = _sha256_text(target_conversion.markdown)
            final_hash = target_hash
            final_valid_urls = target_conversion.valid_urls
            final_url = target_fetched.url

            if not force and source.last_content_hash and target_hash == source.last_content_hash:
                return CollectionResult(
                    status="unchanged",
                    content_hash=target_hash,
                    total_items_found=source.last_event_count,
                    fallback_url=final_url,
                    warnings=warnings,
                    usage=total_usage,
                )

            target_events, _, target_warnings, target_usage = self._extract_chunks(
                markdown=target_conversion.markdown,
                source=source,
                page_url=target_fetched.url,
                active_artists=active_artists,
                allow_follow_url=False,
            )
            events = target_events
            warnings.extend(target_warnings)
            total_usage.add(target_usage)

        return CollectionResult(
            status="ok",
            events=events,
            total_items_found=len(events),
            content_hash=final_hash,
            valid_urls=final_valid_urls,
            fallback_url=final_url,
            warnings=warnings,
            usage=total_usage,
        )
