"""Offline tests for collectors (html_llm, rss, ticketmaster) and follow_url."""

from __future__ import annotations

import datetime
import json
import os
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from giggrep.models import Artist, Event, ScrapeLog, Source
from giggrep.services.collectors import get_collector
from giggrep.services.http import FetchResult
from giggrep.services.llm import (
    ExtractedEventSchema,
    HtmlExtractionSchema,
    RssExtractionSchema,
    TokenUsage,
)


class HtmlLlmCollectorTests(TestCase):
    def setUp(self) -> None:
        self.artist = Artist.objects.create(
            raw_input="Snarky Puppy",
            canonical_name="Snarky Puppy",
            aliases=[],
            disambiguation="jazz fusion",
        )
        self.source = Source.objects.create(
            name="New Morning",
            url="https://venue.example.org/programmation",
            source_type="html_llm",
            browseable=True,
        )
        self.future_date = (timezone.localdate() + datetime.timedelta(days=20)).isoformat()

    @patch("giggrep.services.collectors.html_llm.extract_events_from_markdown")
    @patch("giggrep.services.collectors.html_llm.fetch_url")
    def test_sha256_short_circuit_skips_llm_when_unchanged(
        self,
        mock_fetch,
        mock_extract,
    ) -> None:
        html = "<main><a href='/show/1'>Snarky Puppy</a></main>"
        mock_fetch.return_value = FetchResult(
            url=self.source.url,
            content_type="text/html",
            content=html.encode("utf-8"),
            text=html,
        )
        mock_extract.return_value = (
            HtmlExtractionSchema(
                events=[
                    ExtractedEventSchema(
                        title="Snarky Puppy Live",
                        artist_text="Snarky Puppy",
                        venue="New Morning",
                        date_iso=self.future_date,
                        event_url="https://venue.example.org/show/1",
                        category="jazz_groove",
                        matched_artist_ids=[self.artist.id],
                    )
                ]
            ),
            TokenUsage(prompt_tokens=120, output_tokens=45, thoughts_tokens=10),
        )

        collector = get_collector("html_llm")
        first = collector.collect(self.source, [self.artist])
        self.assertEqual(first.status, "ok")
        self.assertEqual(mock_extract.call_count, 1)
        self.assertEqual(first.usage.prompt_tokens, 120)
        self.assertEqual(first.usage.output_tokens, 45)
        self.assertEqual(first.usage.thoughts_tokens, 10)

        # Save hash and run again without --force -> 0 LLM calls
        self.source.last_content_hash = first.content_hash
        self.source.save(update_fields=["last_content_hash"])

        second = collector.collect(self.source, [self.artist], force=False)
        self.assertEqual(second.status, "unchanged")
        self.assertEqual(mock_extract.call_count, 1)

    @patch("giggrep.services.collectors.html_llm.extract_events_from_markdown")
    @patch("giggrep.services.collectors.html_llm.fetch_url")
    def test_controlled_one_hop_follow_url_same_domain(
        self,
        mock_fetch,
        mock_extract,
    ) -> None:
        home_html = "<main><a href='/saison-2026-2027'>Découvrir la saison</a></main>"
        season_html = "<main><a href='/spectacle/tigran'>Tigran Hamasyan</a></main>"

        mock_fetch.side_effect = [
            FetchResult(
                url="https://tad.example.org/",
                content_type="text/html",
                content=home_html.encode(),
                text=home_html,
            ),
            FetchResult(
                url="https://tad.example.org/saison-2026-2027",
                content_type="text/html",
                content=season_html.encode(),
                text=season_html,
            ),
        ]
        mock_extract.side_effect = [
            (
                HtmlExtractionSchema(
                    events=[],
                    follow_url="https://tad.example.org/saison-2026-2027",
                ),
                TokenUsage(prompt_tokens=50, output_tokens=15, thoughts_tokens=5),
            ),
            (
                HtmlExtractionSchema(
                    events=[
                        ExtractedEventSchema(
                            title="Tigran Hamasyan",
                            artist_text="Tigran Hamasyan",
                            venue="TAD",
                            date_iso=self.future_date,
                            event_url="https://tad.example.org/spectacle/tigran",
                            category="jazz_groove",
                        )
                    ],
                    follow_url="https://tad.example.org/other-page",  # Must NOT follow a 2nd hop
                ),
                TokenUsage(prompt_tokens=80, output_tokens=30, thoughts_tokens=8),
            ),
        ]

        tad_source = Source.objects.create(
            name="TAD Test",
            url="https://tad.example.org/",
            source_type="html_llm",
            browseable=True,
            parser_hint="Suivre le lien de la saison.",
        )
        result = get_collector("html_llm").collect(tad_source, [self.artist])
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.events), 1)
        self.assertEqual(mock_fetch.call_count, 2)
        self.assertEqual(result.usage.prompt_tokens, 130)
        self.assertEqual(result.fallback_url, "https://tad.example.org/saison-2026-2027")

    @patch("giggrep.services.collectors.html_llm.extract_events_from_markdown")
    @patch("giggrep.services.collectors.html_llm.fetch_url")
    def test_follow_url_rejects_cross_domain_link(
        self,
        mock_fetch,
        mock_extract,
    ) -> None:
        home_html = "<main><a href='https://evil.other.org/phish'>External</a></main>"
        mock_fetch.return_value = FetchResult(
            url="https://tad.example.org/",
            content_type="text/html",
            content=home_html.encode(),
            text=home_html,
        )
        mock_extract.return_value = (
            HtmlExtractionSchema(
                events=[],
                follow_url="https://evil.other.org/phish",
            ),
            TokenUsage(prompt_tokens=20, output_tokens=10, thoughts_tokens=0),
        )
        result = get_collector("html_llm").collect(self.source, [self.artist])
        self.assertEqual(mock_fetch.call_count, 1)
        self.assertEqual(len(result.events), 0)

    @override_settings(MAX_PAGES_PER_SOURCE=2)
    @patch("giggrep.services.collectors.html_llm.extract_events_from_markdown")
    @patch("giggrep.services.collectors.html_llm.fetch_url")
    def test_pagination_follows_same_domain_next_pages_up_to_cap(
        self,
        mock_fetch,
        mock_extract,
    ) -> None:
        page1 = (
            "<html><body><main><a href='/evenement/show-1'>Show 1</a></main>"
            "<nav><a href='?paged=2'>Page suivante</a></nav></body></html>"
        )
        page2 = (
            "<html><body><main><a href='/evenement/show-2'>Show 2</a></main>"
            "<nav><a href='?paged=3'>Page suivante</a></nav></body></html>"
        )
        mock_fetch.side_effect = [
            FetchResult(
                url="https://pleyel.example.org/concerts/",
                content_type="text/html",
                content=page1.encode(),
                text=page1,
            ),
            FetchResult(
                url="https://pleyel.example.org/concerts/?paged=2",
                content_type="text/html",
                content=page2.encode(),
                text=page2,
            ),
        ]
        mock_extract.return_value = (
            HtmlExtractionSchema(
                events=[
                    ExtractedEventSchema(
                        title="Show 1",
                        artist_text="Artist 1",
                        venue="Salle Pleyel",
                        date_iso=self.future_date,
                        event_url="https://pleyel.example.org/evenement/show-1",
                        category="jazz_groove",
                    ),
                    ExtractedEventSchema(
                        title="Show 2",
                        artist_text="Artist 2",
                        venue="Salle Pleyel",
                        date_iso=self.future_date,
                        event_url="https://pleyel.example.org/evenement/show-2",
                        category="jazz_groove",
                    ),
                ]
            ),
            TokenUsage(prompt_tokens=100, output_tokens=40, thoughts_tokens=5),
        )

        pleyel = Source.objects.create(
            name="Salle Pleyel Test",
            url="https://pleyel.example.org/concerts/",
            source_type="html_llm",
            browseable=True,
        )
        result = get_collector("html_llm").collect(pleyel, [self.artist])

        # Stopped strictly at MAX_PAGES_PER_SOURCE=2 (never fetched ?paged=3)
        self.assertEqual(mock_fetch.call_count, 2)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.events), 2)
        self.assertIn("https://pleyel.example.org/evenement/show-1", result.valid_urls)
        self.assertIn("https://pleyel.example.org/evenement/show-2", result.valid_urls)

        # Combined SHA-256 short-circuits on second run (0 LLM calls)
        pleyel.last_content_hash = result.content_hash
        pleyel.save(update_fields=["last_content_hash"])
        mock_fetch.side_effect = [
            FetchResult(
                url="https://pleyel.example.org/concerts/",
                content_type="text/html",
                content=page1.encode(),
                text=page1,
            ),
            FetchResult(
                url="https://pleyel.example.org/concerts/?paged=2",
                content_type="text/html",
                content=page2.encode(),
                text=page2,
            ),
        ]
        second = get_collector("html_llm").collect(pleyel, [self.artist], force=False)
        self.assertEqual(second.status, "unchanged")
        self.assertEqual(mock_extract.call_count, 1)


class RssAndTicketmasterCollectorTests(TestCase):
    def setUp(self) -> None:
        self.artist = Artist.objects.create(
            raw_input="Vulfpeck",
            canonical_name="Vulfpeck",
            aliases=["Vulf"],
            disambiguation="funk",
        )
        self.future_date = (timezone.localdate() + datetime.timedelta(days=30)).isoformat()

    @patch("giggrep.services.collectors.rss.extract_events_from_rss_entries")
    @patch("giggrep.services.collectors.rss.fetch_url")
    def test_rss_auto_discovers_feed_and_counts_all_entries(
        self,
        mock_fetch,
        mock_extract_rss,
    ) -> None:
        html_page = (
            "<html><head>"
            '<link rel="alternate" type="application/rss+xml" href="/fr/agenda/rss.xml">'
            "</head><body>Agenda</body></html>"
        )
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>Agenda</title>
          <item>
            <title>Concert Vulfpeck</title>
            <link>https://figuier.example.org/events/1</link>
            <description>Le 15 mai à 20h30</description>
            <pubDate>Mon, 01 Jan 2026 10:00:00 +0000</pubDate>
          </item>
          <item>
            <title>Pièce de théâtre</title>
            <link>https://figuier.example.org/events/2</link>
            <description>Le 18 mai à 19h</description>
          </item>
        </channel></rss>"""

        mock_fetch.side_effect = [
            FetchResult(
                url="https://figuier.example.org/fr/agenda",
                content_type="text/html; charset=utf-8",
                content=html_page.encode(),
                text=html_page,
            ),
            FetchResult(
                url="https://figuier.example.org/fr/agenda/rss.xml",
                content_type="application/rss+xml",
                content=rss_xml.encode(),
                text=rss_xml,
            ),
        ]
        mock_extract_rss.return_value = (
            RssExtractionSchema(
                events=[
                    ExtractedEventSchema(
                        title="Concert Vulfpeck",
                        artist_text="Vulfpeck",
                        venue="Le Figuier Blanc",
                        date_iso=self.future_date,
                        time_str="20h30",
                        event_url="https://figuier.example.org/events/1",
                        category="jazz_groove",
                        matched_artist_ids=[self.artist.id],
                    )
                ]
            ),
            TokenUsage(prompt_tokens=60, output_tokens=20, thoughts_tokens=4),
        )

        rss_source = Source.objects.create(
            name="Le Figuier Blanc",
            url="https://figuier.example.org/fr/agenda",
            source_type="rss",
            browseable=True,
        )
        result = get_collector("rss").collect(rss_source, [self.artist])
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.total_items_found, 2)
        self.assertEqual(len(result.events), 1)
        self.assertEqual(mock_fetch.call_count, 2)

    def test_ticketmaster_skips_gracefully_without_api_key(self) -> None:
        tm_source = Source.objects.create(
            name="Ticketmaster Paris",
            url="https://app.ticketmaster.com/discovery/v2/events.json",
            source_type="ticketmaster",
            browseable=False,
        )
        with patch.dict(os.environ, {"TICKETMASTER_API_KEY": ""}, clear=False):
            result = get_collector("ticketmaster").collect(tm_source, [self.artist])
        self.assertEqual(result.status, "skipped")
        self.assertFalse(get_collector("ticketmaster").watchdog_drop_check)

    @patch("giggrep.services.collectors.ticketmaster.fetch_url")
    def test_ticketmaster_filters_tributes_and_keeps_valid_matches(self, mock_fetch) -> None:
        tm_source = Source.objects.create(
            name="Ticketmaster Paris",
            url="https://app.ticketmaster.com/discovery/v2/events.json",
            source_type="ticketmaster",
            browseable=False,
        )
        payload = {
            "_embedded": {
                "events": [
                    {
                        "id": "tm-1",
                        "name": "Vulfpeck - Paris Live",
                        "url": "https://www.ticketmaster.fr/event/tm-1",
                        "dates": {"start": {"localDate": self.future_date, "localTime": "20:00:00"}},
                        "classifications": [{"genre": {"name": "Funk"}}],
                        "_embedded": {
                            "venues": [{"name": "Olympia"}],
                            "attractions": [{"name": "Vulfpeck"}],
                        },
                    },
                    {
                        "id": "tm-2",
                        "name": "Vulfpeck Tribute Band",
                        "url": "https://www.ticketmaster.fr/event/tm-2",
                        "dates": {"start": {"localDate": self.future_date, "localTime": "21:00:00"}},
                        "_embedded": {
                            "venues": [{"name": "Club X"}],
                            "attractions": [{"name": "Vulfpeck Tribute Band"}],
                        },
                    },
                ]
            }
        }
        mock_fetch.return_value = FetchResult(
            url=tm_source.url,
            content_type="application/json",
            content=json.dumps(payload).encode(),
            text=json.dumps(payload),
        )
        with patch.dict(os.environ, {"TICKETMASTER_API_KEY": "fake-key"}, clear=False):
            collector = get_collector("ticketmaster")
            collector.request_delay_seconds = 0
            result = collector.collect(tm_source, [self.artist])

        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.events), 1)
        self.assertEqual(result.events[0].title, "Vulfpeck - Paris Live")
        self.assertEqual(result.events[0].category, "jazz_groove")
        self.assertEqual(Event.objects.count(), 0)
        self.assertEqual(ScrapeLog.objects.count(), 0)

    @patch("giggrep.services.collectors.opendata_paris.fetch_url")
    def test_opendata_paris_collector_parses_concerts_and_matches_artists(self, mock_fetch) -> None:
        od_source = Source.objects.create(
            name="Philharmonie de Paris",
            url="https://opendata.paris.fr/api/explore/v2.1/catalog/datasets/que-faire-a-paris-/records",
            source_type="opendata_paris",
            browseable=True,
            parser_hint="Philharmonie",
        )
        payload = {
            "results": [
                {
                    "title": "Vulfpeck à la Philharmonie",
                    "date_start": f"{self.future_date}T19:30:00+00:00",
                    "address_name": "Philharmonie de Paris",
                    "url": "https://www.paris.fr/evenements/vulfpeck-1",
                    "qfap_tags": "Concert;Jazz",
                    "lead_text": "Concert exceptionnel de funk et groove.",
                },
                {
                    "title": "Exposition Instruments Anciens",
                    "date_start": f"{self.future_date}T10:00:00+00:00",
                    "address_name": "Philharmonie de Paris",
                    "url": "https://www.paris.fr/evenements/expo-2",
                    "qfap_tags": "Expo",
                    "lead_text": "Exposition permanente.",
                },
            ]
        }
        mock_fetch.return_value = FetchResult(
            url=od_source.url,
            content_type="application/json",
            content=json.dumps(payload).encode(),
            text=json.dumps(payload),
        )
        collector = get_collector("opendata_paris")
        result = collector.collect(od_source, [self.artist])

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.total_items_found, 2)
        self.assertEqual(len(result.events), 2)
        self.assertEqual(result.events[0].category, Event.Category.JAZZ_GROOVE)
        self.assertEqual(result.events[0].matched_artist_ids, [self.artist.id])
        self.assertEqual(result.events[1].category, Event.Category.HORS_MUSIQUE)
        self.assertEqual(result.events[1].matched_artist_ids, [])

    @override_settings(MAX_PAGES_PER_SOURCE=2)
    @patch("giggrep.services.collectors.sunset_sunside.fetch_url")
    def test_sunset_sunside_collector_parses_multiple_months_and_ignores_crosssell(
        self,
        mock_fetch,
    ) -> None:
        today = timezone.localdate()
        next_month_year = today.year + (1 if today.month == 12 else 0)
        next_month = 1 if today.month == 12 else today.month + 1
        third_year = next_month_year + (1 if next_month == 12 else 0)
        third_month = 1 if next_month == 12 else next_month + 1

        month_names = ("", "Jan", "Fév", "Mar", "Avr", "Mai", "Juin", "Juil", "Aoû", "Sep", "Oct", "Nov", "Déc")
        cur_url = f"https://www.sunset-sunside.com/agenda/{today.year}/{today.month:02d}/"
        nxt_url = f"https://www.sunset-sunside.com/agenda/{next_month_year}/{next_month:02d}/"
        thd_url = f"https://www.sunset-sunside.com/agenda/{third_year}/{third_month:02d}/"

        cur_html = f"""
        <html><body>
          <ul>
            <li><a href="{cur_url}">Mois 1</a></li>
            <li><a href="{nxt_url}">Mois 2</a></li>
            <li><a href="{thd_url}">Mois 3</a></li>
          </ul>
          <a href="https://www.sunset-sunside.com/concert/vulfpeck-live/">
            <div class="top">
              <div>
                <p class="date"><span class="jour">15</span><span class="mois">{month_names[today.month]}</span></p>
                <div class="crosssell"><p class="date"><span class="jour">05</span><span class="mois">Oct</span></p></div>
              </div>
              <p class="horaire"><span class="lieu">Sunside</span><span class="heure">20h30</span></p>
            </div>
            <div class="bottom"><h3 class="titre-item">Vulfpeck Quartet</h3></div>
          </a>
        </body></html>
        """
        nxt_html = f"""
        <html><body>
          <a href="https://www.sunset-sunside.com/concert/hommage-vulfpeck/">
            <div class="top">
              <div><p class="date"><span class="jour">10</span><span class="mois">{month_names[next_month]}</span></p></div>
              <p class="horaire"><span class="lieu">Sunset</span><span class="heure">19h30</span><span class="heure">21h30</span></p>
            </div>
            <div class="bottom"><h3 class="titre-item">Hommage à Vulfpeck</h3></div>
          </a>
        </body></html>
        """

        mock_fetch.side_effect = [
            FetchResult(
                url="https://www.sunset-sunside.com/agenda/",
                content_type="text/html",
                content=cur_html.encode(),
                text=cur_html,
            ),
            FetchResult(
                url=nxt_url,
                content_type="text/html",
                content=nxt_html.encode(),
                text=nxt_html,
            ),
        ]

        ss_source = Source.objects.create(
            name="Sunset-Sunside",
            url="https://www.sunset-sunside.com/agenda/",
            source_type="sunset_sunside",
            browseable=True,
        )
        result = get_collector("sunset_sunside").collect(ss_source, [self.artist])

        # Strictly bounded to MAX_PAGES_PER_SOURCE=2 (never fetched month 3)
        self.assertEqual(mock_fetch.call_count, 2)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.events), 2)
        self.assertEqual(result.events[0].venue, "Sunset-Sunside (Sunside)")
        self.assertEqual(result.events[0].date_iso, datetime.date(today.year, today.month, 15).isoformat())
        self.assertEqual(result.events[0].matched_artist_ids, [self.artist.id])
        self.assertEqual(result.events[1].venue, "Sunset-Sunside (Sunset)")
        self.assertEqual(result.events[1].time_str, "19h30, 21h30")
        # Hommage excluded from artist matching
        self.assertEqual(result.events[1].matched_artist_ids, [])

    @patch("giggrep.services.collectors.paris_jazz_club.fetch_url")
    def test_paris_jazz_club_collector_searches_artists_and_excludes_tributes(
        self,
        mock_fetch,
    ) -> None:
        brad = Artist.objects.create(
            raw_input="Brad Mehldau",
            canonical_name="Brad Mehldau",
            aliases=[],
            disambiguation="pianiste jazz",
        )
        pjc_html = f"""
        <html><body>
          <article itemtype="http://schema.org/Event">
            <a href="/fr/112202/concert/{self.future_date.replace('-', '/')}/brad-mehldau-piano-solo">
              <span itemprop="name">Brad Mehldau Piano Solo</span>
              <time itemprop="startDate" content="{self.future_date}T20:00:00+01:00">20h00</time>
              <span itemprop="location">Salle Cortot Paris 17ème</span>
            </a>
          </article>
          <article itemtype="http://schema.org/Event">
            <a href="/fr/112203/concert/{self.future_date.replace('-', '/')}/hommage-brad-mehldau">
              <span itemprop="name">Hommage à Brad Mehldau</span>
              <time itemprop="startDate" content="{self.future_date}T21:00:00+01:00">21h00</time>
              <span itemprop="location">Club Jazz</span>
            </a>
          </article>
          <article itemtype="http://schema.org/Event">
            <a href="/fr/100001/concert/2020/01/01/brad-mehldau-past">
              <span itemprop="name">Brad Mehldau Past Show</span>
              <time itemprop="startDate" content="2020-01-01T20:00:00+01:00">20h00</time>
              <span itemprop="location">Salle Cortot</span>
            </a>
          </article>
        </body></html>
        """
        mock_fetch.return_value = FetchResult(
            url="https://www.parisjazzclub.net/fr/agenda?q=Brad+Mehldau",
            content_type="text/html; charset=utf-8",
            content=pjc_html.encode(),
            text=pjc_html,
        )
        pjc_source = Source.objects.create(
            name="Paris Jazz Club",
            url="https://www.parisjazzclub.net/fr/agenda",
            source_type="paris_jazz_club",
            browseable=False,
        )
        collector = get_collector("paris_jazz_club")
        collector.request_delay_seconds = 0
        self.assertFalse(collector.watchdog_drop_check)

        result = collector.collect(pjc_source, [brad])
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.events), 1)
        ev = result.events[0]
        self.assertEqual(ev.title, "Brad Mehldau Piano Solo")
        self.assertEqual(ev.venue, "Salle Cortot")
        self.assertEqual(ev.date_iso, self.future_date)
        self.assertEqual(ev.time_str, "20h00")
        self.assertEqual(ev.category, Event.Category.JAZZ_GROOVE)
        self.assertEqual(ev.matched_artist_ids, [brad.id])
        self.assertTrue(ev.event_url.startswith("https://www.parisjazzclub.net/fr/112202/"))

    @override_settings(MAX_PAGES_PER_SOURCE=2)
    @patch("giggrep.services.collectors.baiser_sale.fetch_url")
    def test_baiser_sale_collector_paginates_with_cap_and_sha256_short_circuit(
        self,
        mock_fetch,
    ) -> None:
        future_dt = timezone.localdate() + datetime.timedelta(days=20)
        fr_months = (
            "",
            "janvier",
            "février",
            "mars",
            "avril",
            "mai",
            "juin",
            "juillet",
            "août",
            "septembre",
            "octobre",
            "novembre",
            "décembre",
        )
        fr_date = f"{future_dt.day} {fr_months[future_dt.month]} {future_dt.year}"

        page1_html = f"""
        <html><body>
          <div class="agenda-list">
            <div class="agenda-line date-timeline">Jeudi {fr_date}</div>
            <div class="agenda-line">
              <div class="artist-wrapper">
                <h2 class="artist-name">Vulfpeck Quartet</h2>
                <h3 class="artist-title">Vulfpeck</h3>
                <div class="artist-date">20:30</div>
                <a class="link-concert" href="/fr/agenda/vulfpeck-1">Réserver</a>
              </div>
            </div>
          </div>
          <nav>
            <a href="/fr/agenda/page-2">2</a>
            <a href="/fr/agenda/page-3">3</a>
          </nav>
        </body></html>
        """
        page2_html = f"""
        <html><body>
          <div class="agenda-list">
            <div class="agenda-line date-timeline">Vendredi {fr_date}</div>
            <div class="agenda-line">
              <div class="artist-wrapper">
                <h2 class="artist-name">Jam Session</h2>
                <div class="artist-date">21h00</div>
                <a class="link-concert" href="/fr/agenda/jam-2">Réserver</a>
              </div>
            </div>
          </div>
        </body></html>
        """
        mock_fetch.side_effect = [
            FetchResult(
                url="https://www.lebaisersale.com/fr/agenda",
                content_type="text/html",
                content=page1_html.encode(),
                text=page1_html,
            ),
            FetchResult(
                url="https://www.lebaisersale.com/fr/agenda/page-2",
                content_type="text/html",
                content=page2_html.encode(),
                text=page2_html,
            ),
        ]

        bs_source = Source.objects.create(
            name="Le Baiser Salé",
            url="https://www.lebaisersale.com/fr/agenda",
            source_type="baiser_sale",
            browseable=True,
        )
        collector = get_collector("baiser_sale")
        result = collector.collect(bs_source, [self.artist])

        # Strictly bounded to MAX_PAGES_PER_SOURCE=2 (never fetched page-3)
        self.assertEqual(mock_fetch.call_count, 2)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.events), 2)
        self.assertEqual(result.events[0].date_iso, future_dt.isoformat())
        self.assertEqual(result.events[0].time_str, "20h30")
        self.assertEqual(result.events[0].matched_artist_ids, [self.artist.id])
        self.assertEqual(result.events[1].title, "Jam Session")
        self.assertEqual(result.events[1].time_str, "21h00")

        # SHA-256 unchanged short-circuit
        bs_source.last_content_hash = result.content_hash
        bs_source.save(update_fields=["last_content_hash"])
        mock_fetch.side_effect = [
            FetchResult(
                url="https://www.lebaisersale.com/fr/agenda",
                content_type="text/html",
                content=page1_html.encode(),
                text=page1_html,
            ),
            FetchResult(
                url="https://www.lebaisersale.com/fr/agenda/page-2",
                content_type="text/html",
                content=page2_html.encode(),
                text=page2_html,
            ),
        ]
        second = collector.collect(bs_source, [self.artist], force=False)
        self.assertEqual(second.status, "unchanged")

    @override_settings(MAX_PAGES_PER_SOURCE=3)
    @patch("giggrep.services.collectors.olympia.fetch_url")
    def test_olympia_collector_walks_backwards_from_last_page_and_classifies_genres(
        self,
        mock_fetch,
    ) -> None:
        page1_payload = {
            "nb_pages": 3,
            "items": [
                {
                    "ID": 10,
                    "post_title": "Ancien Concert",
                    "permalink": "https://www.olympiahall.com/evenements/ancien/",
                    "meta": {"begin_date_ymd": "2020-01-01", "begin_date": "2020-01-01 20:00:00"},
                    "terms": {},
                }
            ],
        }
        page3_payload = {
            "nb_pages": 3,
            "items": [
                {
                    "ID": 30,
                    "post_title": "Vulfpeck &amp; Friends",
                    "permalink": "https://www.olympiahall.com/evenements/vulfpeck/",
                    "meta": {
                        "begin_date_ymd": self.future_date,
                        "begin_date": f"{self.future_date} 20:00:00",
                    },
                    "terms": {"genre": [{"name": "Funk / Soul", "slug": "funk-soul"}]},
                }
            ],
        }
        page2_payload = {
            "nb_pages": 3,
            "items": [
                {
                    "ID": 20,
                    "post_title": "Spectacle Humour",
                    "permalink": "https://www.olympiahall.com/evenements/humour/",
                    "meta": {
                        "begin_date_ymd": self.future_date,
                        "begin_date": f"{self.future_date} 19:30:00",
                    },
                    "terms": {"categorie": [{"name": "Humour", "slug": "humour"}]},
                }
            ],
        }

        def fake_fetch(url, *, allowed_content_types=None, params=None):
            page = (params or {}).get("page", "1")
            data = {"1": page1_payload, "2": page2_payload, "3": page3_payload}[page]
            txt = json.dumps(data)
            return FetchResult(url=url, content_type="application/json", content=txt.encode(), text=txt)

        mock_fetch.side_effect = fake_fetch
        olympia = Source.objects.create(
            name="L'Olympia",
            url="https://www.olympiahall.com/wp-json/df-elastic-search/v1/search-evenements/",
            website_url="https://www.olympiahall.com/agenda/",
            source_type="olympia",
            browseable=True,
        )
        collector = get_collector("olympia")
        result = collector.collect(olympia, [self.artist])

        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.events), 2)
        self.assertEqual(result.fallback_url, "https://www.olympiahall.com/agenda/")
        by_title = {e.title: e for e in result.events}
        self.assertIn("Vulfpeck & Friends", by_title)
        self.assertEqual(by_title["Vulfpeck & Friends"].category, Event.Category.JAZZ_GROOVE)
        self.assertEqual(by_title["Vulfpeck & Friends"].time_str, "20h00")
        self.assertEqual(by_title["Vulfpeck & Friends"].matched_artist_ids, [self.artist.id])
        self.assertEqual(by_title["Spectacle Humour"].category, Event.Category.HORS_MUSIQUE)

        # SHA-256 unchanged short-circuit
        olympia.last_content_hash = result.content_hash
        olympia.save(update_fields=["last_content_hash"])
        second = collector.collect(olympia, [self.artist], force=False)
        self.assertEqual(second.status, "unchanged")

    @patch("giggrep.services.collectors.zenith_paris.fetch_url")
    def test_zenith_paris_collector_filters_drafts_and_past_shows(self, mock_fetch) -> None:
        payload = [
            {
                "id": "z-1",
                "showName": "Vulfpeck Live",
                "artistName": "Vulfpeck",
                "firstDateRaw": self.future_date,
                "slug": "vulfpeck-live",
                "notes": [],
            },
            {
                "id": "z-2",
                "showName": "Holiday on Ice",
                "artistName": "Holiday on Ice",
                "firstDateRaw": self.future_date,
                "slug": "holiday-on-ice",
                "notes": [],
            },
            {
                "id": "z-3",
                "showName": "Brouillon Non Publié",
                "artistName": "Draft Artist",
                "firstDateRaw": self.future_date,
                "slug": "draft-artist",
                "notes": ["Aucun événement publié"],
            },
            {
                "id": "z-4",
                "showName": "Ancien Concert",
                "artistName": "Old Band",
                "firstDateRaw": "2020-05-01",
                "slug": "old-band",
                "notes": [],
            },
        ]
        txt = json.dumps(payload)
        mock_fetch.return_value = FetchResult(
            url="https://le-zenith.com/json/open-agenda/shows",
            content_type="application/json",
            content=txt.encode(),
            text=txt,
        )
        zenith = Source.objects.create(
            name="Zénith Paris – La Villette",
            url="https://le-zenith.com/json/open-agenda/shows",
            website_url="https://le-zenith.com/program",
            source_type="zenith_paris",
            browseable=True,
        )
        collector = get_collector("zenith_paris")
        result = collector.collect(zenith, [self.artist])

        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.events), 2)
        self.assertEqual(result.fallback_url, "https://le-zenith.com/program")
        by_title = {e.title: e for e in result.events}
        self.assertEqual(by_title["Vulfpeck Live"].event_url, "https://le-zenith.com/shows/vulfpeck-live")
        self.assertEqual(by_title["Vulfpeck Live"].matched_artist_ids, [self.artist.id])
        self.assertEqual(by_title["Holiday on Ice"].category, Event.Category.HORS_MUSIQUE)

        # SHA-256 unchanged short-circuit
        zenith.last_content_hash = result.content_hash
        zenith.save(update_fields=["last_content_hash"])
        second = collector.collect(zenith, [self.artist], force=False)
        self.assertEqual(second.status, "unchanged")
