"""Offline tests for load_seed idempotence and collector registry validation."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from giggrep.models import Artist, Source


class LoadSeedAndRegistryTests(TestCase):
    def test_load_seed_idempotence_preserves_runtime_and_inactive_artists(self) -> None:
        # First load from repo seed.json
        call_command("load_seed")
        initial_source_count = Source.objects.count()
        initial_artist_count = Artist.objects.count()
        self.assertEqual(initial_source_count, 34)
        self.assertEqual(initial_artist_count, 17)

        # Simulate runtime state on a source & deactivate an artist via UI
        nm = Source.objects.get(name="New Morning")
        self.assertEqual(nm.zone, Source.Zone.PARIS_JAZZ)
        self.assertIn("Petites Écuries", nm.address)
        phil = Source.objects.get(name="Philharmonie de Paris")
        self.assertEqual(phil.public_program_url, "https://philharmoniedeparis.fr/fr/agenda")
        olympia = Source.objects.get(name="L'Olympia")
        self.assertEqual(olympia.source_type, "olympia")
        self.assertEqual(olympia.public_program_url, "https://www.olympiahall.com/agenda/")
        zenith = Source.objects.get(name="Zénith Paris – La Villette")
        self.assertEqual(zenith.source_type, "zenith_paris")
        self.assertEqual(zenith.public_program_url, "https://le-zenith.com/program")
        self.assertEqual(Source.objects.get(name="Le Baiser Salé").source_type, "baiser_sale")
        self.assertEqual(Source.objects.get(name="Paris Jazz Club").source_type, "paris_jazz_club")
        self.assertIn("view=calendar", Source.objects.get(name="Accor Arena (Bercy)").url)
        changed_at = timezone.now()
        alerted_at = timezone.now()
        nm.last_content_hash = "deadbeef"
        nm.last_event_count = 42
        nm.last_changed_at = changed_at
        nm.consecutive_errors = 2
        nm.last_watchdog_alert_at = alerted_at
        nm.save()

        vulf = Artist.objects.get(canonical_name="Vulfpeck")
        self.assertEqual(vulf.raw_input, "Vulfpeck")
        vulf.active = False
        vulf.save(update_fields=["active"])

        # Second load with modified URL/parser_hint for New Morning
        with tempfile.TemporaryDirectory() as tmpdir:
            custom_seed = Path(tmpdir) / "seed.json"
            custom_seed.write_text(
                json.dumps(
                    {
                        "artists": [
                            {
                                "canonical_name": "Vulfpeck",
                                "aliases": ["Vulf"],
                                "disambiguation": "changed should not apply",
                            }
                        ],
                        "sources": [
                            {
                                "name": "New Morning",
                                "url": "https://www.newmorning.com/agenda-new",
                                "source_type": "html_llm",
                                "browseable": True,
                                "parser_hint": "Nouvelle consigne",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            call_command("load_seed", str(custom_seed))

        nm.refresh_from_db()
        self.assertEqual(nm.url, "https://www.newmorning.com/agenda-new")
        self.assertEqual(nm.parser_hint, "Nouvelle consigne")
        # Runtime fields must NEVER be overwritten
        self.assertEqual(nm.last_content_hash, "deadbeef")
        self.assertEqual(nm.last_event_count, 42)
        self.assertEqual(nm.last_changed_at, changed_at)
        self.assertEqual(nm.consecutive_errors, 2)
        self.assertEqual(nm.last_watchdog_alert_at, alerted_at)

        # Inactive artist must NOT be reactivated or modified
        vulf.refresh_from_db()
        self.assertFalse(vulf.active)
        self.assertEqual(vulf.disambiguation, "funk")

    def test_source_clean_rejects_unknown_source_type(self) -> None:
        bad_source = Source(
            name="Unknown Venue",
            url="https://example.org",
            source_type="does_not_exist",
        )
        with self.assertRaises(ValidationError) as ctx:
            bad_source.clean()
        self.assertIn("source_type", ctx.exception.message_dict)
