"""Offline end-to-end tests for sync_concerts, Watchdog cooldown, digest, and log purge."""

from __future__ import annotations

import datetime
from unittest.mock import patch

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from giggrep.models import Artist, Event, ScrapeLog, Source
from giggrep.services.collectors.base import CandidateEvent, CollectionResult
from giggrep.services.http import HttpFetchError
from giggrep.services.llm import TokenUsage
from giggrep.services.matcher import upsert_event
from giggrep.services.notifier import sanitize_email_subject


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    ALERT_EMAIL_TO=["alerts@example.com"],
    DEFAULT_FROM_EMAIL="giggrep@example.com",
)
class SyncConcertsTests(TestCase):
    def setUp(self) -> None:
        self.artist = Artist.objects.create(
            raw_input="Snarky Puppy",
            canonical_name="Snarky Puppy",
            aliases=[],
            disambiguation="jazz fusion",
        )
        self.source = Source.objects.create(
            name="New Morning",
            url="https://www.newmorning.com/programmation",
            source_type="html_llm",
            browseable=True,
        )
        self.future_date = (timezone.localdate() + datetime.timedelta(days=25)).isoformat()

    @patch("giggrep.management.commands.sync_concerts.get_collector")
    def test_sync_fallback_url_tokens_artist_alert_and_local_digest(self, mock_get_collector) -> None:
        outer = self

        class BoundCollector:
            watchdog_drop_check = True

            def collect(self, source, active_artists, *, force=False):
                return CollectionResult(
                    status="ok",
                    events=[
                        CandidateEvent(
                            title="Snarky Puppy Live",
                            artist_text="Snarky Puppy",
                            venue="New Morning",
                            date_iso=outer.future_date,
                            time_str="20h30",
                            # Invented URL not in valid_urls -> must fallback to source.url
                            event_url="https://www.newmorning.com/invented-by-llm",
                            category=Event.Category.JAZZ_GROOVE,
                            matched_artist_ids=[outer.artist.id],
                        )
                    ],
                    total_items_found=1,
                    content_hash="abc123",
                    valid_urls={"https://www.newmorning.com/real-show"},
                    fallback_url=outer.source.url,
                    usage=TokenUsage(prompt_tokens=200, output_tokens=50, thoughts_tokens=12),
                )

        mock_get_collector.return_value = BoundCollector()

        # Create an old ScrapeLog (> 90 days) to verify automatic maintenance purge
        old_log = ScrapeLog.objects.create(source=self.source, status=ScrapeLog.Status.OK)
        ScrapeLog.objects.filter(pk=old_log.pk).update(
            ran_at=timezone.now() - datetime.timedelta(days=95)
        )

        call_command("sync_concerts", "--local-digest")

        # Verify fallback URL & Event creation
        event = Event.objects.get(title="Snarky Puppy Live")
        self.assertEqual(event.event_url, self.source.url)
        self.assertIsNotNone(event.notified_at)
        self.assertIsNotNone(event.digest_sent_at)

        # Verify token logging and old log purge
        self.assertFalse(ScrapeLog.objects.filter(pk=old_log.pk).exists())
        log = ScrapeLog.objects.get(source=self.source)
        self.assertEqual(log.status, ScrapeLog.Status.OK)
        self.assertEqual(log.prompt_tokens, 200)
        self.assertEqual(log.output_tokens, 50)
        self.assertEqual(log.thoughts_tokens, 12)

        # 2 emails sent: 1 artist alert + 1 local digest
        self.assertEqual(len(mail.outbox), 2)

        # Running --local-digest again does NOT re-send already digested events
        mail.outbox.clear()
        call_command("sync_concerts", "--local-digest")
        self.assertEqual(len(mail.outbox), 0)

    @patch("giggrep.management.commands.sync_concerts.get_collector")
    def test_watchdog_drop_zero_error_and_7_day_cooldown(self, mock_get_collector) -> None:
        self.source.last_event_count = 10
        self.source.save(update_fields=["last_event_count"])

        # Case 1: > 70% drop (10 -> 2 events) triggers watchdog email & sets cooldown
        class DropCollector:
            watchdog_drop_check = True

            def collect(self, source, active_artists, *, force=False):
                return CollectionResult(
                    status="ok",
                    events=[],
                    total_items_found=2,
                    content_hash="drop-hash",
                    fallback_url=source.url,
                )

        mock_get_collector.return_value = DropCollector()
        call_command("sync_concerts")

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Watchdog", mail.outbox[0].subject)
        self.source.refresh_from_db()
        self.assertIsNotNone(self.source.last_watchdog_alert_at)
        self.assertEqual(ScrapeLog.objects.first().status, ScrapeLog.Status.WARNING)

        # Case 2: Immediate second run with 0 events is logged as WARNING but suppressed by 7-day cooldown
        mail.outbox.clear()

        class ZeroCollector:
            watchdog_drop_check = True

            def collect(self, source, active_artists, *, force=False):
                return CollectionResult(
                    status="ok",
                    events=[],
                    total_items_found=0,
                    content_hash="zero-hash",
                    fallback_url=source.url,
                )

        mock_get_collector.return_value = ZeroCollector()
        call_command("sync_concerts")
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(ScrapeLog.objects.first().status, ScrapeLog.Status.WARNING)

        # Case 3: After 8 days, HTTP error triggers a new watchdog email
        self.source.last_watchdog_alert_at = timezone.now() - datetime.timedelta(days=8)
        self.source.save(update_fields=["last_watchdog_alert_at"])

        class ErrorCollector:
            watchdog_drop_check = True

            def collect(self, source, active_artists, *, force=False):
                raise HttpFetchError("HTTP 500 pour https://api.example.org?apikey=SECRET_KEY")

        mock_get_collector.return_value = ErrorCollector()
        call_command("sync_concerts")
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("SECRET_KEY", mail.outbox[0].body)
        self.source.refresh_from_db()
        self.assertEqual(self.source.consecutive_errors, 1)

        # Case 4: Recovery resets consecutive_errors and cooldown
        mail.outbox.clear()

        class HealthyCollector:
            watchdog_drop_check = True

            def collect(self, source, active_artists, *, force=False):
                return CollectionResult(
                    status="ok",
                    events=[],
                    total_items_found=10,
                    content_hash="healthy-hash",
                    fallback_url=source.url,
                )

        mock_get_collector.return_value = HealthyCollector()
        call_command("sync_concerts")
        self.source.refresh_from_db()
        self.assertEqual(self.source.consecutive_errors, 0)
        self.assertIsNone(self.source.last_watchdog_alert_at)

    @patch("giggrep.management.commands.sync_concerts.get_collector")
    def test_ticketmaster_zero_events_does_not_trigger_watchdog(self, mock_get_collector) -> None:
        self.source.active = False
        self.source.save(update_fields=["active"])

        tm_source = Source.objects.create(
            name="Ticketmaster Paris",
            url="https://app.ticketmaster.com/discovery/v2/events.json",
            source_type="ticketmaster",
            browseable=False,
            last_event_count=5,
        )

        class TmEmptyCollector:
            watchdog_drop_check = False

            def collect(self, source, active_artists, *, force=False):
                return CollectionResult(
                    status="ok",
                    events=[],
                    total_items_found=0,
                    fallback_url=source.url,
                )

        mock_get_collector.return_value = TmEmptyCollector()
        call_command("sync_concerts")
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(ScrapeLog.objects.get(source=tm_source).status, ScrapeLog.Status.OK)

    def test_sanitize_email_subject_strips_crlf(self) -> None:
        self.assertEqual(
            sanitize_email_subject("Concert\r\nBcc: evil@example.com"),
            "Concert Bcc: evil@example.com",
        )

    @patch("giggrep.management.commands.sync_concerts.get_collector")
    def test_sync_deterministic_fallback_catches_llm_omitted_artist_id(self, mock_get_collector) -> None:
        chlorine = Artist.objects.create(
            raw_input="Chlorine Free",
            canonical_name="Chlorine Free",
            aliases=["Chlorine Free!"],
            disambiguation="jazz funk hip-hop français",
        )
        outer = self

        class OmittingLlmCollector:
            watchdog_drop_check = True

            def collect(self, source, active_artists, *, force=False):
                return CollectionResult(
                    status="ok",
                    events=[
                        CandidateEvent(
                            title="Chlorine Free",
                            artist_text="Chlorine Free",
                            venue="New Morning",
                            date_iso=outer.future_date,
                            time_str="20h30",
                            event_url="https://www.newmorning.com/chlorine",
                            category=Event.Category.JAZZ_GROOVE,
                            # Simulate LLM forgetting to include chlorine.id
                            matched_artist_ids=[],
                        ),
                        CandidateEvent(
                            title="Chlorine Free — Conférence",
                            artist_text="Chlorine Free",
                            venue="New Morning",
                            date_iso=outer.future_date,
                            time_str="18h00",
                            event_url="https://www.newmorning.com/conf",
                            category=Event.Category.HORS_MUSIQUE,
                            matched_artist_ids=[],
                        ),
                    ],
                    total_items_found=2,
                    content_hash="chlorine-hash",
                    valid_urls={
                        "https://www.newmorning.com/chlorine",
                        "https://www.newmorning.com/conf",
                    },
                    fallback_url=outer.source.url,
                )

        mock_get_collector.return_value = OmittingLlmCollector()
        call_command("sync_concerts")

        concert = Event.objects.get(title="Chlorine Free")
        conf = Event.objects.get(title="Chlorine Free — Conférence")
        self.assertIn(chlorine, list(concert.matched_artists.all()))
        self.assertFalse(conf.matched_artists.exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Chlorine Free", mail.outbox[0].body)

    @patch("giggrep.management.commands.sync_concerts.get_collector")
    def test_sync_unchanged_source_still_rematches_existing_future_events(
        self,
        mock_get_collector,
    ) -> None:
        chlorine = Artist.objects.create(
            raw_input="Chlorine Free",
            canonical_name="Chlorine Free",
            aliases=["Chlorine Free!"],
            disambiguation="jazz funk hip-hop français",
        )
        # Pre-existing event in DB (e.g. scraped before artist was added via Admin)
        ev, _ = upsert_event(
            source=self.source,
            title="Chlorine Free",
            artist_text="Chlorine Free",
            venue="New Morning",
            event_date=datetime.date.fromisoformat(self.future_date),
            time_str="20h30",
            event_url="https://www.newmorning.com/chlorine",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )

        class UnchangedCollector:
            watchdog_drop_check = True

            def collect(self, source, active_artists, *, force=False):
                return CollectionResult(
                    status="unchanged",
                    content_hash="same-hash",
                    total_items_found=1,
                    fallback_url=source.url,
                )

        mock_get_collector.return_value = UnchangedCollector()
        call_command("sync_concerts", "--source", "New Morning")

        ev.refresh_from_db()
        self.assertIn(chlorine, list(ev.matched_artists.all()))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Chlorine Free", mail.outbox[0].body)
