"""Pure-Python RFC 5545 iCalendar (.ics) generator for GigGrep events."""

from __future__ import annotations

import datetime
import re

from django.utils import timezone

from giggrep.models import Event

_TIME_RE = re.compile(r"(\d{1,2})\s*[hH:]\s*(\d{2})?")


def _escape_ics_text(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
    )


def _parse_start_time(time_str: str) -> datetime.time | None:
    if not time_str:
        return None
    match = _TIME_RE.search(time_str)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return datetime.time(hour=hour, minute=minute)
    return None


def build_event_ics(event: Event) -> str:
    """Build an RFC 5545 VCALENDAR payload for a single concert Event."""
    now_utc = timezone.now().astimezone(datetime.UTC)
    dtstamp = now_utc.strftime("%Y%m%dT%H%M%SZ")

    parsed_time = _parse_start_time(event.time_str)
    if parsed_time is not None:
        start_dt = datetime.datetime.combine(event.date, parsed_time)
        end_dt = start_dt + datetime.timedelta(hours=2)
        date_lines = [
            f"DTSTART;TZID=Europe/Paris:{start_dt:%Y%m%dT%H%M%S}",
            f"DTEND;TZID=Europe/Paris:{end_dt:%Y%m%dT%H%M%S}",
        ]
    else:
        next_day = event.date + datetime.timedelta(days=1)
        date_lines = [
            f"DTSTART;VALUE=DATE:{event.date:%Y%m%d}",
            f"DTEND;VALUE=DATE:{next_day:%Y%m%d}",
        ]

    location = event.venue
    source_address = (event.source.address or "").strip() if event.source_id else ""
    if source_address and source_address.lower() not in location.lower():
        location = f"{location}, {source_address}"

    desc_parts = [f"Spectacle : {event.title}"]
    if event.artist_text and event.artist_text != event.title:
        desc_parts.append(f"Artiste : {event.artist_text}")
    desc_parts.append(f"Salle : {location}")
    desc_parts.append(f"Lien : {event.event_url}")

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//GigGrep//Concert Watcher//FR",
        "CALSCALE:GREGORIAN",
        "BEGIN:VEVENT",
        f"UID:event-{event.pk}@giggrep",
        f"DTSTAMP:{dtstamp}",
        *date_lines,
        f"SUMMARY:{_escape_ics_text(event.title)}",
        f"LOCATION:{_escape_ics_text(location)}",
        f"DESCRIPTION:{_escape_ics_text(chr(10).join(desc_parts))}",
        f"URL:{event.event_url}",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ]
    return "\r\n".join(lines)
