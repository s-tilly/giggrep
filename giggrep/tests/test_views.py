"""Offline tests for web views, authentication, CSP, textarea diff, and +Suivre."""

from __future__ import annotations

import datetime
import os
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from giggrep.models import Artist, Event, ScrapeLog, Source
from giggrep.services.llm import NormalizedArtistSchema, TokenUsage
from giggrep.services.matcher import upsert_event


class WebViewsTests(TestCase):
    def setUp(self) -> None:
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="stilly", password="strong-test-password")
        self.source = Source.objects.create(
            name="New Morning",
            url="https://www.newmorning.com/programmation",
            source_type="html_llm",
            browseable=True,
        )
        self.future_date = timezone.localdate() + datetime.timedelta(days=12)

    def test_healthz_is_public_and_returns_200(self) -> None:
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"OK")

    def test_main_views_require_login(self) -> None:
        ev, _ = upsert_event(
            source=self.source,
            title="Private Concert",
            artist_text="Private Artist",
            venue="New Morning",
            event_date=self.future_date,
            time_str="20h",
            event_url="https://www.newmorning.com/private",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )
        for path in (
            "/",
            "/salles/",
            "/lieux/",
            f"/lieux/{self.source.pk}/logs/",
            "/artistes/",
            "/parametres/",
            "/parametres/mot-de-passe/",
            f"/concerts/{ev.pk}/ics/",
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/login/", response["Location"])

    def test_csp_header_and_xss_auto_escaping(self) -> None:
        self.client.force_login(self.user)
        upsert_event(
            source=self.source,
            title="<script>alert('xss')</script> Jazz Night",
            artist_text="<b>Bad</b> Artist",
            venue="New Morning",
            event_date=self.future_date,
            time_str="20h",
            event_url="https://www.newmorning.com/jazz",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )
        response = self.client.get("/salles/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("script-src 'self'", response["Content-Security-Policy"])
        self.assertContains(response, "giggrep/app.js")
        self.assertNotContains(response, "<script>alert('xss')</script>")
        self.assertContains(response, "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;")

    @patch("giggrep.views.normalize_artist_input")
    def test_artistes_textarea_diff_reactivation_and_local_rematch(self, mock_normalize) -> None:
        self.client.force_login(self.user)
        existing_active = Artist.objects.create(
            raw_input="Vulfpeck",
            canonical_name="Vulfpeck",
            aliases=["Vulf"],
            active=True,
        )
        removed_artist = Artist.objects.create(
            raw_input="Black Pumas",
            canonical_name="Black Pumas",
            aliases=[],
            active=True,
        )
        inactive_artist = Artist.objects.create(
            raw_input="Émile Parisien",
            canonical_name="Émile Parisien",
            aliases=["Emile Parisien"],
            active=False,
        )

        # Pre-existing future event in DB for the newly added artist
        future_ev, _ = upsert_event(
            source=self.source,
            title="Snarky Puppy Concert",
            artist_text="Snarky Puppy",
            venue="New Morning",
            event_date=self.future_date,
            time_str="20h30",
            event_url="https://www.newmorning.com/snarky",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )

        mock_normalize.return_value = (
            NormalizedArtistSchema(
                canonical_name="Snarky Puppy",
                aliases=[],
                disambiguation="jazz fusion collectif",
            ),
            TokenUsage(prompt_tokens=30, output_tokens=15, thoughts_tokens=0),
        )

        # Keep Vulfpeck, remove Black Pumas, reactivate Emile Parisien, add Snarky Puppy
        response = self.client.post(
            reverse("artistes"),
            {"artists_text": "Vulfpeck\nEmile Parisien\nSnarky Puppy\n"},
        )
        self.assertEqual(response.status_code, 302)

        # LLM must be called ONLY once (for Snarky Puppy)
        mock_normalize.assert_called_once_with("Snarky Puppy")

        existing_active.refresh_from_db()
        removed_artist.refresh_from_db()
        inactive_artist.refresh_from_db()
        self.assertTrue(existing_active.active)
        self.assertFalse(removed_artist.active)
        self.assertTrue(inactive_artist.active)

        new_artist = Artist.objects.get(canonical_name="Snarky Puppy")
        self.assertIn(new_artist, list(future_ev.matched_artists.all()))
        # Local rematch from /artistes/ leaves notified_at=None for next alert
        future_ev.refresh_from_db()
        self.assertIsNone(future_ev.notified_at)

    @patch("giggrep.views.normalize_artist_input")
    def test_artistes_textarea_enforces_50_additions_and_120_char_caps(self, mock_normalize) -> None:
        self.client.force_login(self.user)

        # > 120 chars line rejected with 0 LLM calls
        resp_long = self.client.post(reverse("artistes"), {"artists_text": "A" * 121})
        self.assertEqual(resp_long.status_code, 302)
        self.assertEqual(mock_normalize.call_count, 0)

        # > 50 new artists rejected with 0 LLM calls
        too_many = "\n".join(f"New Artist {i}" for i in range(51))
        resp_many = self.client.post(reverse("artistes"), {"artists_text": too_many})
        self.assertEqual(resp_many.status_code, 302)
        self.assertEqual(mock_normalize.call_count, 0)

    @patch("giggrep.views.normalize_artist_input")
    def test_follow_button_marks_clicked_event_notified_and_leaves_others_unnotified(
        self,
        mock_normalize,
    ) -> None:
        self.client.force_login(self.user)
        clicked_ev, _ = upsert_event(
            source=self.source,
            title="Moon Hooch Live",
            artist_text="Moon Hooch",
            venue="New Morning",
            event_date=self.future_date,
            time_str="20h",
            event_url="https://www.newmorning.com/moon-hooch-1",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )
        other_ev, _ = upsert_event(
            source=self.source,
            title="Moon Hooch Second Date",
            artist_text="Moon Hooch",
            venue="La Seine Musicale",
            event_date=self.future_date + datetime.timedelta(days=5),
            time_str="21h",
            event_url="https://www.newmorning.com/moon-hooch-2",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )

        mock_normalize.return_value = (
            NormalizedArtistSchema(
                canonical_name="Moon Hooch",
                aliases=[],
                disambiguation="brass funk",
            ),
            TokenUsage(),
        )

        response = self.client.post(
            reverse("follow_event_artist", args=[clicked_ev.pk]),
            {"next": "/salles/?source=" + str(self.source.pk)},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], f"/salles/?source={self.source.pk}")

        clicked_ev.refresh_from_db()
        other_ev.refresh_from_db()
        artist = Artist.objects.get(canonical_name="Moon Hooch")

        self.assertIn(artist, list(clicked_ev.matched_artists.all()))
        self.assertIn(artist, list(other_ev.matched_artists.all()))
        self.assertIsNotNone(clicked_ev.notified_at)
        self.assertIsNone(other_ev.notified_at)

    def test_concerts_view_displays_last_sync_and_error_badge(self) -> None:
        self.client.force_login(self.user)

        # Before any sync log exists
        resp_empty = self.client.get("/")
        self.assertEqual(resp_empty.status_code, 200)
        self.assertContains(resp_empty, "Aucune synchronisation effectuée pour le moment.")

        # After a sync log is recorded and one active source is in error
        self.source.consecutive_errors = 2
        self.source.save(update_fields=["consecutive_errors"])
        log = ScrapeLog.objects.create(source=self.source, status=ScrapeLog.Status.OK)
        expected_ts = timezone.localtime(log.ran_at).strftime("%d/%m/%Y à %H:%M")

        resp_synced = self.client.get("/")
        self.assertEqual(resp_synced.status_code, 200)
        self.assertContains(resp_synced, f"Dernière synchronisation : <strong>{expected_ts}</strong>")
        self.assertContains(resp_synced, "1 source(s) en erreur")

    def test_salles_multi_venue_zone_category_period_recent_and_search_filters(self) -> None:
        self.client.force_login(self.user)
        self.source.zone = Source.Zone.PARIS_JAZZ
        self.source.save(update_fields=["zone"])

        source_ouest = Source.objects.create(
            name="Le Sax — Achères",
            url="https://lesax-acheres78.fr/agenda",
            source_type="html_llm",
            browseable=True,
            zone=Source.Zone.OUEST,
            address="2 rue des Champs, 78260 Achères",
        )
        source_salle = Source.objects.create(
            name="Le Trianon",
            url="https://www.letrianon.fr/fr/programmation/",
            source_type="html_llm",
            browseable=True,
            zone=Source.Zone.PARIS_SALLES,
        )

        today = timezone.localdate()
        ev_jazz, _ = upsert_event(
            source=self.source,
            title="Chlorine Free Funk Night",
            artist_text="Chlorine Free",
            venue="New Morning",
            event_date=today + datetime.timedelta(days=3),
            time_str="20h30",
            event_url="https://www.newmorning.com/chlorine",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )
        ev_ouest, _ = upsert_event(
            source=source_ouest,
            title="Rock Local Achères",
            artist_text="Local Band",
            venue="Le Sax",
            event_date=today + datetime.timedelta(days=40),
            time_str="20h",
            event_url="https://lesax-acheres78.fr/rock",
            category=Event.Category.AUTRE_MUSIQUE,
            matched_artists=[],
        )
        ev_theatre, _ = upsert_event(
            source=source_salle,
            title="Stand-up Comedy",
            artist_text="Humoriste",
            venue="Le Trianon",
            event_date=today + datetime.timedelta(days=5),
            time_str="19h",
            event_url="https://www.letrianon.fr/standup",
            category=Event.Category.HORS_MUSIQUE,
            matched_artists=[],
        )
        # Age ev_ouest so it is excluded by ?recent=1
        Event.objects.filter(pk=ev_ouest.pk).update(
            first_seen_at=timezone.now() - datetime.timedelta(days=14)
        )

        # Multi-venue selection (?source=id1&source=id2)
        resp_multi = self.client.get(f"/salles/?source={self.source.pk}&source={source_ouest.pk}")
        self.assertContains(resp_multi, "Chlorine Free Funk Night")
        self.assertContains(resp_multi, "Rock Local Achères")
        self.assertNotContains(resp_multi, "Stand-up Comedy")

        # Zone shortcut (?zone=ouest)
        resp_zone = self.client.get("/salles/?zone=ouest")
        self.assertContains(resp_zone, "Rock Local Achères")
        self.assertNotContains(resp_zone, "Chlorine Free Funk Night")

        # Category jazz_groove only & all (including hors_musique)
        resp_jazz = self.client.get("/salles/?category=jazz_groove")
        self.assertContains(resp_jazz, "Chlorine Free Funk Night")
        self.assertNotContains(resp_jazz, "Rock Local Achères")

        resp_all = self.client.get("/salles/?category=all")
        self.assertContains(resp_all, "Stand-up Comedy")

        # Period=week excludes event 40 days out
        resp_week = self.client.get("/salles/?period=week")
        self.assertContains(resp_week, "Chlorine Free Funk Night")
        self.assertNotContains(resp_week, "Rock Local Achères")

        # Recent=1 excludes event seen 14 days ago
        resp_recent = self.client.get("/salles/?recent=1")
        self.assertContains(resp_recent, "Chlorine Free Funk Night")
        self.assertNotContains(resp_recent, "Rock Local Achères")

        # Search text ?q=chlorine
        resp_q = self.client.get("/salles/?q=chlorine")
        self.assertContains(resp_q, "Chlorine Free Funk Night")
        self.assertNotContains(resp_q, "Rock Local Achères")

        # Custom calendar date range (both ISO YYYY-MM-DD and French DD/MM/YYYY formats)
        start_iso = (today + datetime.timedelta(days=30)).isoformat()
        start_fr = (today + datetime.timedelta(days=30)).strftime("%d/%m/%Y")
        end_iso = (today + datetime.timedelta(days=45)).isoformat()
        resp_dates = self.client.get(f"/salles/?date_from={start_fr}&date_to={end_iso}")
        self.assertContains(resp_dates, "Rock Local Achères")
        self.assertNotContains(resp_dates, "Chlorine Free Funk Night")
        self.assertContains(resp_dates, f'min="{start_iso}"')
        self.assertEqual(ev_jazz.pk, ev_jazz.pk)
        self.assertEqual(ev_theatre.category, Event.Category.HORS_MUSIQUE)

    def test_star_toggle_pins_concert_in_mes_concerts_and_ics_download(self) -> None:
        self.client.force_login(self.user)
        ev, _ = upsert_event(
            source=self.source,
            title="Soirée Jam Spéciale",
            artist_text="Jam Collective",
            venue="New Morning",
            event_date=self.future_date,
            time_str="21h",
            event_url="https://www.newmorning.com/jam",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )

        # Not visible on / before starring
        self.assertNotContains(self.client.get("/"), "Soirée Jam Spéciale")

        # Toggle star ON
        resp_star = self.client.post(
            reverse("toggle_star_event", args=[ev.pk]),
            {"next": "/salles/"},
        )
        self.assertEqual(resp_star.status_code, 302)
        ev.refresh_from_db()
        self.assertTrue(ev.starred)

        # Now visible on / with star badge and .ics link
        resp_home = self.client.get("/")
        self.assertContains(resp_home, "Soirée Jam Spéciale")
        self.assertContains(resp_home, "★ Intéressé")
        self.assertContains(resp_home, reverse("event_ics", args=[ev.pk]))

        # Download .ics
        resp_ics = self.client.get(reverse("event_ics", args=[ev.pk]))
        self.assertEqual(resp_ics.status_code, 200)
        self.assertIn("text/calendar", resp_ics["Content-Type"])
        self.assertIn(b"BEGIN:VCALENDAR", resp_ics.content)
        self.assertIn(b"SUMMARY:Soir", resp_ics.content)

    def test_lieux_directory_displays_addresses_links_health_and_30d_tokens(self) -> None:
        self.client.force_login(self.user)
        self.source.zone = Source.Zone.PARIS_JAZZ
        self.source.address = "7-9 rue des Petites Écuries, 75010 Paris"
        self.source.save()

        phil = Source.objects.create(
            name="Philharmonie de Paris",
            url="https://opendata.paris.fr/api/explore/v2.1/catalog/datasets/que-faire-a-paris-/records",
            website_url="https://philharmoniedeparis.fr/fr/agenda",
            source_type="opendata_paris",
            browseable=True,
            zone=Source.Zone.PARIS_SALLES,
            address="221 avenue Jean-Jaurès, 75019 Paris",
        )
        ScrapeLog.objects.create(
            source=self.source,
            status=ScrapeLog.Status.OK,
            prompt_tokens=100,
            output_tokens=25,
            thoughts_tokens=5,
        )

        response = self.client.get(reverse("lieux"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "7-9 rue des Petites Écuries, 75010 Paris")
        self.assertContains(response, "https://philharmoniedeparis.fr/fr/agenda")
        self.assertNotContains(response, "openstreetmap.org")
        self.assertContains(response, "google.com/maps")
        self.assertContains(response, "<strong>130</strong> tokens")
        self.assertContains(response, reverse("source_logs", args=[self.source.pk]))
        self.assertEqual(phil.public_program_url, "https://philharmoniedeparis.fr/fr/agenda")

    def test_source_logs_view_displays_error_message_and_escapes_html(self) -> None:
        self.client.force_login(self.user)
        self.source.consecutive_errors = 2
        self.source.save(update_fields=["consecutive_errors"])
        ScrapeLog.objects.create(
            source=self.source,
            status=ScrapeLog.Status.ERROR,
            message="ReadTimeoutError: <script>alert(1)</script> on /agenda",
            events_found=0,
        )

        lieux_resp = self.client.get(reverse("lieux"))
        self.assertContains(lieux_resp, reverse("source_logs", args=[self.source.pk]))
        self.assertContains(lieux_resp, "badge-error")
        self.assertContains(lieux_resp, "Erreur")

        logs_resp = self.client.get(reverse("source_logs", args=[self.source.pk]))
        self.assertEqual(logs_resp.status_code, 200)
        self.assertContains(logs_resp, "ReadTimeoutError:")
        self.assertNotContains(logs_resp, "<script>alert(1)</script>")
        self.assertContains(logs_resp, "&lt;script&gt;alert(1)&lt;/script&gt;")

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        EMAIL_HOST="smtp.example.org",
        EMAIL_PORT=587,
        EMAIL_HOST_PASSWORD="SUPER_SECRET_SMTP_PASS",
        DEFAULT_FROM_EMAIL="giggrep@example.org",
        ALERT_EMAIL_TO=["stilly@example.org"],
    )
    def test_parametres_never_leaks_secrets_and_sends_test_email(self) -> None:
        self.client.force_login(self.user)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSecretValue123456"}, clear=False):
            resp = self.client.get(reverse("parametres"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "smtp.example.org")
        self.assertContains(resp, "Clé API configurée")
        self.assertContains(resp, "Mot de passe configuré")
        self.assertNotContains(resp, "SUPER_SECRET_SMTP_PASS")
        self.assertNotContains(resp, "AIzaSecretValue123456")

        # Valid POST sends test email
        resp_post = self.client.post(
            reverse("send_test_email"),
            {"recipient": "custom@example.org"},
            follow=True,
        )
        self.assertEqual(resp_post.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["custom@example.org"])
        self.assertIn("[GigGrep] E-mail de test", mail.outbox[0].subject)

        # Invalid email address is rejected with 0 emails sent
        mail.outbox.clear()
        resp_bad = self.client.post(
            reverse("send_test_email"),
            {"recipient": "not-an-email"},
            follow=True,
        )
        self.assertEqual(resp_bad.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
        self.assertContains(resp_bad, "Adresse e-mail invalide")

        # SMTP error is caught cleanly (no 500) and redacted in flash message
        with patch(
            "giggrep.services.notifier.send_mail",
            side_effect=OSError("Auth failed with apikey=SECRET999"),
        ):
            resp_err = self.client.post(
                reverse("send_test_email"),
                {"recipient": "custom@example.org"},
                follow=True,
            )
        self.assertEqual(resp_err.status_code, 200)
        self.assertNotContains(resp_err, "SECRET999")
        self.assertContains(resp_err, "Échec de l&#x27;envoi")

    def test_favicon_route_is_public_and_redirects_to_static(self) -> None:
        self.assertEqual(reverse("favicon"), "/favicon.ico")
        response = self.client.get("/favicon.ico")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/static/giggrep/favicon.ico")

    def test_base_template_includes_favicon_links_and_assets_are_valid(self) -> None:
        static_dir = Path(settings.BASE_DIR) / "giggrep" / "static" / "giggrep"
        svg_bytes = (static_dir / "favicon.svg").read_bytes()
        png32_bytes = (static_dir / "favicon-32x32.png").read_bytes()
        apple_bytes = (static_dir / "apple-touch-icon.png").read_bytes()
        ico_bytes = (static_dir / "favicon.ico").read_bytes()

        root = ET.fromstring(svg_bytes)  # noqa: S314
        self.assertTrue(root.tag.endswith("svg"))
        self.assertTrue(png32_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertTrue(apple_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertTrue(ico_bytes.startswith(b"\x00\x00\x01\x00"))

        login_resp = self.client.get("/login/")
        self.assertEqual(login_resp.status_code, 200)
        for asset in (
            "giggrep/favicon.svg",
            "giggrep/favicon-32x32.png",
            "giggrep/favicon.ico",
            "giggrep/apple-touch-icon.png",
        ):
            with self.subTest(page="/login/", asset=asset):
                self.assertContains(login_resp, asset)

        self.client.force_login(self.user)
        home_resp = self.client.get("/")
        self.assertEqual(home_resp.status_code, 200)
        self.assertContains(home_resp, 'rel="icon" type="image/svg+xml"')
        self.assertContains(home_resp, "giggrep/favicon.svg")
