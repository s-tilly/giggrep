"""Idempotent seed loader for sources and initial artists."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

from giggrep.models import Artist, Source

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Charge de manière idempotente les salles (update_or_create) et artistes initiaux (get_or_create) depuis seed.json."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "seed_path",
            nargs="?",
            default=str(settings.BASE_DIR / "seed.json"),
            help="Chemin vers le fichier JSON de seed (défaut : BASE_DIR/seed.json).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        path = Path(options["seed_path"])
        if not path.is_file():
            raise CommandError(f"Fichier seed introuvable : {path}")

        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CommandError(f"JSON invalide dans {path} : {exc}") from exc

        sources_created = 0
        sources_updated = 0
        for item in payload.get("sources", []):
            name = str(item["name"]).strip()
            browseable = bool(item.get("browseable", True))
            default_zone = Source.Zone.PARIS_SALLES if browseable else Source.Zone.AGREGATEUR
            defaults = {
                "url": str(item["url"]).strip(),
                "website_url": str(item.get("website_url", "")).strip(),
                "zone": str(item.get("zone") or default_zone).strip(),
                "address": str(item.get("address", "")).strip(),
                "source_type": str(item["source_type"]).strip(),
                "browseable": browseable,
                "parser_hint": str(item.get("parser_hint", "")),
                "active": bool(item.get("active", True)),
            }
            # Validate source_type against COLLECTORS before persisting
            candidate = Source(name=name, **defaults)
            candidate.clean()

            _, created = Source.objects.update_or_create(name=name, defaults=defaults)
            if created:
                sources_created += 1
            else:
                sources_updated += 1

        artists_created = 0
        artists_skipped = 0
        for item in payload.get("artists", []):
            canonical_name = str(item["canonical_name"]).strip()
            raw_input = str(item.get("raw_input") or canonical_name).strip()
            defaults = {
                "raw_input": raw_input,
                "aliases": list(item.get("aliases", [])),
                "disambiguation": str(item.get("disambiguation", "")).strip(),
                "active": bool(item.get("active", True)),
            }
            _, created = Artist.objects.get_or_create(
                canonical_name=canonical_name,
                defaults=defaults,
            )
            if created:
                artists_created += 1
            else:
                artists_skipped += 1

        summary = (
            f"load_seed terminé : {sources_created} source(s) créée(s), "
            f"{sources_updated} mise(s) à jour ; "
            f"{artists_created} artiste(s) créé(s), {artists_skipped} déjà présent(s)."
        )
        logger.info(summary)
        self.stdout.write(self.style.SUCCESS(summary))
