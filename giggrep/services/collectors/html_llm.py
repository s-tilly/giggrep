"""Generic HTML-to-Markdown + Gemini structured extraction collector with bounded pagination."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from urllib.parse import urlparse

from django.conf import settings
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
    HttpFetchError,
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


def _fetch_paginated_markdown(
    start_url: str,
    *,
    source_name: str,
) -> tuple[str, set[str], str, list[str]]:
    """Fetch start_url and follow same-domain next-page links up to MAX_PAGES_PER_SOURCE."""
    max_pages = max(1, int(getattr(settings, "MAX_PAGES_PER_SOURCE", 5)))
    first_fetched = fetch_url(start_url, allowed_content_types=HTML_CONTENT_TYPES)
    first_conversion = html_to_markdown(first_fetched.text, first_fetched.url)

    markdown_pages = [first_conversion.markdown]
    valid_urls = set(first_conversion.valid_urls)
    visited_urls = {first_fetched.url}
    warnings: list[str] = []
    next_url = first_conversion.next_page_url

    while next_url and len(markdown_pages) < max_pages:
        if (
            not is_http_url(next_url)
            or not _is_same_domain(first_fetched.url, next_url)
            or next_url in visited_urls
        ):
            break

        visited_urls.add(next_url)
        try:
            page_fetched = fetch_url(next_url, allowed_content_types=HTML_CONTENT_TYPES)
        except HttpFetchError as exc:
            logger.warning(
                "Pagination interrompue pour %s sur %s : %s",
                source_name,
                next_url,
                exc,
            )
            break

        visited_urls.add(page_fetched.url)
        page_conversion = html_to_markdown(page_fetched.text, page_fetched.url)
        if page_conversion.markdown:
            markdown_pages.append(page_conversion.markdown)
        valid_urls.update(page_conversion.valid_urls)
        next_url = page_conversion.next_page_url

    if len(markdown_pages) > 1:
        logger.info(
            "Pagination suivie pour %s : %d page(s) collectée(s).",
            source_name,
            len(markdown_pages),
        )

    combined_markdown = "\n\n---\n\n".join(markdown_pages)
    return combined_markdown, valid_urls, first_fetched.url, warnings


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
        combined_markdown, valid_urls, first_url, page_warnings = _fetch_paginated_markdown(
            source.url,
            source_name=source.name,
        )
        content_hash = _sha256_text(combined_markdown)

        if not force and source.last_content_hash and content_hash == source.last_content_hash:
            return CollectionResult(
                status="unchanged",
                content_hash=content_hash,
                total_items_found=source.last_event_count,
                fallback_url=first_url,
            )

        events, follow_url, extract_warnings, total_usage = self._extract_chunks(
            markdown=combined_markdown,
            source=source,
            page_url=first_url,
            active_artists=active_artists,
            allow_follow_url=True,
        )
        warnings = [*page_warnings, *extract_warnings]

        final_hash = content_hash
        final_valid_urls = valid_urls
        final_url = first_url

        # Controlled 1-hop follow_url when homepage yields 0 events
        if (
            not events
            and follow_url
            and is_http_url(follow_url)
            and follow_url in valid_urls
            and _is_same_domain(first_url, follow_url)
            and follow_url != first_url
        ):
            logger.info("Rebond contrôlé (1 saut) pour %s -> %s", source.name, follow_url)
            target_markdown, target_valid_urls, target_url, target_page_warnings = (
                _fetch_paginated_markdown(follow_url, source_name=source.name)
            )
            target_hash = _sha256_text(target_markdown)
            final_hash = target_hash
            final_valid_urls = target_valid_urls
            final_url = target_url
            warnings.extend(target_page_warnings)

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
                markdown=target_markdown,
                source=source,
                page_url=target_url,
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
