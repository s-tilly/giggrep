"""Offline unit tests for pure-Python RFC 5545 .ics calendar export."""

from __future__ import annotations

import datetime

from django.test import TestCase

from giggrep.models import Event, Source
from giggrep.services.calendar import build_event_ics
from giggrep.services.matcher import upsert_event


class CalendarIcsTests(TestCase):
    def setUp(self) -> None:
        self.source = Source.objects.create(
            name="New Morning",
            url="https://www.newmorning.com/programmation",
            source_type="html_llm",
            browseable=True,
            zone=Source.Zone.PARIS_JAZZ,
            address="7-9 rue des Petites Écuries, 75010 Paris",
        )

    def test_ics_with_time_includes_paris_tz_address_and_escaped_text(self) -> None:
        event, _ = upsert_event(
            source=self.source,
            title="Snarky Puppy, Live; Paris",
            artist_text="Snarky Puppy",
            venue="New Morning",
            event_date=datetime.date(2026, 12, 18),
            time_str="20h30",
            event_url="https://www.newmorning.com/snarky",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )
        ics = build_event_ics(event)
        self.assertIn("BEGIN:VCALENDAR\r\n", ics)
        self.assertIn("DTSTART;TZID=Europe/Paris:20261218T203000\r\n", ics)
        self.assertIn("DTEND;TZID=Europe/Paris:20261218T223000\r\n", ics)
        self.assertIn("SUMMARY:Snarky Puppy\\, Live\\; Paris\r\n", ics)
        self.assertIn("LOCATION:New Morning\\, 7-9 rue des Petites Écuries\\, 75010 Paris\r\n", ics)
        self.assertIn("URL:https://www.newmorning.com/snarky\r\n", ics)
        self.assertIn("END:VCALENDAR\r\n", ics)

    def test_ics_without_time_uses_all_day_date_value(self) -> None:
        event, _ = upsert_event(
            source=self.source,
            title="Festival Jazz",
            artist_text="Collectif",
            venue="New Morning",
            event_date=datetime.date(2027, 1, 10),
            time_str="",
            event_url="https://www.newmorning.com/fest",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )
        ics = build_event_ics(event)
        self.assertIn("DTSTART;VALUE=DATE:20270110\r\n", ics)
        self.assertIn("DTEND;VALUE=DATE:20270111\r\n", ics)
