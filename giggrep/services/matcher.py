"""Text normalization, Event deduplication/upsert, and deterministic local re-matching."""

from __future__ import annotations

import datetime
import hashlib
import re
import unicodedata
from collections.abc import Sequence

from django.utils import timezone

from giggrep.models import Artist, Event, Source

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_TRIBUTE_RE = re.compile(r"\b(?:tribute|hommage|cover)\b", re.IGNORECASE)


def normalize_text(text: str) -> str:
    """Normalize text for deterministic matching/hashing (lowercase, ASCII, collapsed spaces)."""
    if not text:
        return ""
    replaced = text.replace("œ", "oe").replace("Œ", "oe").replace("æ", "ae").replace("Æ", "ae")
    decomposed = unicodedata.normalize("NFKD", replaced)
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    lowered = without_accents.lower()
    return _NON_ALNUM_RE.sub(" ", lowered).strip()


def compute_unique_hash(event_date: datetime.date, venue: str, title: str) -> str:
    """Deterministic SHA-256 hash of (date, normalized venue, normalized title)."""
    key = f"{event_date.isoformat()}|{normalize_text(venue)}|{normalize_text(title)}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def is_tribute_or_cover(title: str, artist_text: str) -> bool:
    """Return True if the event title or artist text mentions tribute/hommage/cover."""
    combined = normalize_text(f"{title} {artist_text}")
    return bool(_TRIBUTE_RE.search(combined))


def _contains_whole_phrase(haystack_norm: str, needle_norm: str) -> bool:
    if not haystack_norm or not needle_norm:
        return False
    pattern = rf"(?:^|\s){re.escape(needle_norm)}(?:$|\s)"
    return bool(re.search(pattern, haystack_norm))


def artist_matches_text(artist: Artist, title: str, artist_text: str) -> bool:
    """100% deterministic Python word-boundary matching against canonical_name and aliases."""
    if is_tribute_or_cover(title, artist_text):
        return False

    haystacks = [normalize_text(artist_text), normalize_text(title)]
    candidates = [artist.canonical_name, *(artist.aliases or [])]

    for candidate in candidates:
        needle = normalize_text(str(candidate))
        if not needle:
            continue
        if any(_contains_whole_phrase(haystack, needle) for haystack in haystacks):
            return True
    return False


def find_matching_artists(
    active_artists: Sequence[Artist],
    title: str,
    artist_text: str,
    category: str,
) -> list[Artist]:
    """Return all active artists deterministically matching a musical event."""
    if category == Event.Category.HORS_MUSIQUE:
        return []
    return [
        artist
        for artist in active_artists
        if artist_matches_text(artist, title, artist_text)
    ]


def rematch_artist_on_future_events(
    artist: Artist,
    *,
    exclude_event_id: int | None = None,
) -> list[Event]:
    """Match an artist locally against future musical events already stored in SQLite."""
    today = timezone.localdate()
    queryset = Event.objects.filter(date__gte=today).exclude(category=Event.Category.HORS_MUSIQUE)
    if exclude_event_id is not None:
        queryset = queryset.exclude(pk=exclude_event_id)

    matched: list[Event] = []
    for event in queryset.prefetch_related("matched_artists"):
        if artist_matches_text(artist, event.title, event.artist_text):
            if not event.matched_artists.filter(pk=artist.pk).exists():
                event.matched_artists.add(artist)
                matched.append(event)
    return matched


def rematch_active_artists_on_future_events(
    active_artists: Sequence[Artist],
    *,
    source_ids: Sequence[int] | None = None,
) -> int:
    """Ensure all future musical events in DB are matched against active artists locally."""
    if not active_artists:
        return 0

    today = timezone.localdate()
    queryset = Event.objects.filter(date__gte=today).exclude(category=Event.Category.HORS_MUSIQUE)
    if source_ids is not None:
        queryset = queryset.filter(source_id__in=source_ids)

    links_created = 0
    for event in queryset.prefetch_related("matched_artists"):
        existing_ids = {artist.pk for artist in event.matched_artists.all()}
        to_add = [
            artist
            for artist in active_artists
            if artist.pk not in existing_ids
            and artist_matches_text(artist, event.title, event.artist_text)
        ]
        if to_add:
            event.matched_artists.add(*to_add)
            links_created += len(to_add)
    return links_created


def upsert_event(
    *,
    source: Source,
    title: str,
    artist_text: str,
    venue: str,
    event_date: datetime.date,
    time_str: str,
    event_url: str,
    category: str,
    matched_artists: Sequence[Artist],
) -> tuple[Event, bool]:
    """Insert or update an Event by unique_hash, preserving browseable=True source ownership."""
    clean_title = title.strip()[:255]
    clean_artist_text = (artist_text or title).strip()[:255]
    clean_venue = (venue or source.name).strip()[:255]
    clean_time = time_str.strip()[:20]
    unique_hash = compute_unique_hash(event_date, clean_venue, clean_title)

    valid_categories = {choice for choice, _ in Event.Category.choices}
    clean_category = category if category in valid_categories else Event.Category.AUTRE_MUSIQUE

    existing = Event.objects.select_related("source").filter(unique_hash=unique_hash).first()
    if existing is None:
        event = Event.objects.create(
            source=source,
            title=clean_title,
            artist_text=clean_artist_text,
            venue=clean_venue,
            date=event_date,
            time_str=clean_time,
            event_url=event_url,
            category=clean_category,
            unique_hash=unique_hash,
        )
        if matched_artists:
            event.matched_artists.add(*matched_artists)
        return event, True

    # Upsert collision: a browseable=True venue source always takes priority over browseable=False
    should_update_owner = source.browseable or not existing.source.browseable
    if should_update_owner:
        existing.source = source
        existing.event_url = event_url
        existing.title = clean_title
        existing.artist_text = clean_artist_text
        existing.venue = clean_venue
        if clean_time:
            existing.time_str = clean_time
        existing.category = clean_category
        existing.save(
            update_fields=[
                "source",
                "event_url",
                "title",
                "artist_text",
                "venue",
                "time_str",
                "category",
            ]
        )

    if matched_artists:
        existing.matched_artists.add(*matched_artists)

    return existing, False
