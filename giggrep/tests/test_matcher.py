"""Offline tests for deterministic local matching, deduplication, and browseable priority."""

from __future__ import annotations

import datetime

from django.test import TestCase
from django.utils import timezone

from giggrep.models import Artist, Event, Source
from giggrep.services.matcher import (
    artist_matches_text,
    find_matching_artists,
    rematch_active_artists_on_future_events,
    rematch_artist_on_future_events,
    upsert_event,
)


class MatcherTests(TestCase):
    def setUp(self) -> None:
        self.aggregator = Source.objects.create(
            name="Paris Jazz Club",
            url="https://www.parisjazzclub.net/agenda",
            source_type="html_llm",
            browseable=False,
        )
        self.venue_source = Source.objects.create(
            name="New Morning",
            url="https://www.newmorning.com/programmation",
            source_type="html_llm",
            browseable=True,
        )
        self.artist_a = Artist.objects.create(
            raw_input="Émile Parisien",
            canonical_name="Émile Parisien",
            aliases=["Emile Parisien"],
            disambiguation="saxophone jazz",
        )
        self.artist_b = Artist.objects.create(
            raw_input="Fœhn Trio",
            canonical_name="Fœhn Trio",
            aliases=["Foehn Trio"],
            disambiguation="jazz électro",
        )
        self.future_date = timezone.localdate() + datetime.timedelta(days=15)

    def test_browseable_source_takes_priority_over_aggregator_on_collision(self) -> None:
        # 1. Aggregator inserts event first
        ev1, created1 = upsert_event(
            source=self.aggregator,
            title="Émile Parisien Quartet",
            artist_text="Émile Parisien",
            venue="New Morning",
            event_date=self.future_date,
            time_str="20h30",
            event_url="https://www.parisjazzclub.net/event/123",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[self.artist_a],
        )
        self.assertTrue(created1)
        self.assertEqual(ev1.source, self.aggregator)

        # 2. Dedicated browseable venue scrapes same event -> upgrades source & URL
        ev2, created2 = upsert_event(
            source=self.venue_source,
            title="Emile Parisien Quartet",
            artist_text="Émile Parisien",
            venue="New Morning",
            event_date=self.future_date,
            time_str="20h30",
            event_url="https://www.newmorning.com/2026-emile-parisien",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )
        self.assertFalse(created2)
        self.assertEqual(ev1.pk, ev2.pk)
        ev2.refresh_from_db()
        self.assertEqual(ev2.source, self.venue_source)
        self.assertEqual(ev2.event_url, "https://www.newmorning.com/2026-emile-parisien")
        self.assertIn(self.artist_a, list(ev2.matched_artists.all()))

        # 3. Aggregator runs again -> must NOT overwrite browseable source or URL, only merge artists
        ev3, created3 = upsert_event(
            source=self.aggregator,
            title="Émile Parisien Quartet",
            artist_text="Émile Parisien",
            venue="New Morning",
            event_date=self.future_date,
            time_str="20h30",
            event_url="https://www.parisjazzclub.net/event/123",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[self.artist_b],
        )
        self.assertFalse(created3)
        ev3.refresh_from_db()
        self.assertEqual(ev3.source, self.venue_source)
        self.assertEqual(ev3.event_url, "https://www.newmorning.com/2026-emile-parisien")
        self.assertEqual(
            set(ev3.matched_artists.values_list("pk", flat=True)),
            {self.artist_a.pk, self.artist_b.pk},
        )

    def test_deterministic_local_rematch_rules(self) -> None:
        vulf = Artist.objects.create(
            raw_input="Vulfpeck",
            canonical_name="Vulfpeck",
            aliases=["Vulf"],
            disambiguation="funk",
        )
        # Word boundary prevents partial match on "Vulfish"
        self.assertFalse(artist_matches_text(vulf, "The Vulfish Band", "Vulfish"))
        # Alias & accent/ligature insensitive match
        self.assertTrue(artist_matches_text(self.artist_b, "Soirée Foehn Trio", "Foehn Trio"))
        # Excludes tribute / hommage / cover
        self.assertFalse(artist_matches_text(vulf, "Tribute to Vulfpeck", "Funk Band"))
        self.assertFalse(artist_matches_text(vulf, "Hommage à Vulfpeck", "Collectif"))
        self.assertFalse(artist_matches_text(vulf, "Vulfpeck Cover Night", "Cover"))

        # Future musical event matches, hors_musique and past events are skipped
        music_ev, _ = upsert_event(
            source=self.venue_source,
            title="Soirée Foehn Trio Live",
            artist_text="Foehn Trio",
            venue="New Morning",
            event_date=self.future_date,
            time_str="21h",
            event_url="https://www.newmorning.com/foehn",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )
        hors_ev, _ = upsert_event(
            source=self.venue_source,
            title="Conférence Foehn Trio",
            artist_text="Foehn Trio",
            venue="New Morning",
            event_date=self.future_date,
            time_str="18h",
            event_url="https://www.newmorning.com/conf",
            category=Event.Category.HORS_MUSIQUE,
            matched_artists=[],
        )
        past_ev, _ = upsert_event(
            source=self.venue_source,
            title="Ancien concert Foehn Trio",
            artist_text="Foehn Trio",
            venue="New Morning",
            event_date=timezone.localdate() - datetime.timedelta(days=5),
            time_str="20h",
            event_url="https://www.newmorning.com/past",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )

        matched = rematch_artist_on_future_events(self.artist_b)
        self.assertEqual([e.pk for e in matched], [music_ev.pk])
        self.assertFalse(hors_ev.matched_artists.exists())
        self.assertFalse(past_ev.matched_artists.exists())

    def test_find_matching_artists_and_bulk_future_rematch_with_source_scoping(self) -> None:
        chlorine = Artist.objects.create(
            raw_input="Chlorine Free",
            canonical_name="Chlorine Free",
            aliases=["Chlorine Free!"],
            disambiguation="jazz funk hip-hop français",
        )
        # find_matching_artists matches musical events and skips hors_musique / tributes
        self.assertEqual(
            find_matching_artists([chlorine], "Chlorine Free", "Chlorine Free", Event.Category.JAZZ_GROOVE),
            [chlorine],
        )
        self.assertEqual(
            find_matching_artists([chlorine], "Chlorine Free", "Chlorine Free", Event.Category.HORS_MUSIQUE),
            [],
        )
        self.assertEqual(
            find_matching_artists([chlorine], "Tribute to Chlorine Free", "Cover Band", Event.Category.JAZZ_GROOVE),
            [],
        )

        ev_venue, _ = upsert_event(
            source=self.venue_source,
            title="Chlorine Free",
            artist_text="Chlorine Free",
            venue="New Morning",
            event_date=self.future_date,
            time_str="20h30",
            event_url="https://www.newmorning.com/chlorine-free",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )
        ev_agg, _ = upsert_event(
            source=self.aggregator,
            title="Chlorine Free Release Party",
            artist_text="Chlorine Free",
            venue="Studio de l'Ermitage",
            event_date=self.future_date + datetime.timedelta(days=2),
            time_str="21h",
            event_url="https://www.parisjazzclub.net/chlorine-free",
            category=Event.Category.JAZZ_GROOVE,
            matched_artists=[],
        )

        # Scoped to venue_source only -> attaches ev_venue, leaves ev_agg untouched
        links = rematch_active_artists_on_future_events([chlorine], source_ids=[self.venue_source.pk])
        self.assertEqual(links, 1)
        self.assertIn(chlorine, list(ev_venue.matched_artists.all()))
        self.assertFalse(ev_agg.matched_artists.exists())

        # Unscoped -> attaches remaining ev_agg
        links_all = rematch_active_artists_on_future_events([chlorine])
        self.assertEqual(links_all, 1)
        self.assertIn(chlorine, list(ev_agg.matched_artists.all()))
