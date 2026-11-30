"""Data models for GigGrep."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import models

_HTTP_URL_VALIDATOR = URLValidator(schemes=["http", "https"])


class Artist(models.Model):
    raw_input = models.CharField(max_length=255)
    canonical_name = models.CharField(max_length=255, unique=True)
    aliases = models.JSONField(default=list, blank=True)
    disambiguation = models.CharField(max_length=255, blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["canonical_name"]

    def __str__(self) -> str:
        return self.canonical_name


class Source(models.Model):
    class Zone(models.TextChoices):
        OUEST = "ouest", "Ouest parisien"
        PARIS_JAZZ = "paris_jazz", "Paris — Clubs Jazz"
        PARIS_SALLES = "paris_salles", "Paris — Salles de concerts"
        AGREGATEUR = "agregateur", "Agrégateurs"

    name = models.CharField(max_length=255, unique=True)
    url = models.URLField(max_length=500, validators=[_HTTP_URL_VALIDATOR])
    website_url = models.URLField(max_length=500, blank=True, validators=[_HTTP_URL_VALIDATOR])
    zone = models.CharField(
        max_length=30,
        choices=Zone.choices,
        default=Zone.PARIS_SALLES,
        blank=True,
    )
    address = models.CharField(max_length=255, blank=True)
    source_type = models.CharField(max_length=50)
    browseable = models.BooleanField(default=True)
    active = models.BooleanField(default=True)
    parser_hint = models.TextField(blank=True)
    last_content_hash = models.CharField(max_length=64, blank=True)
    last_event_count = models.IntegerField(default=0)
    last_changed_at = models.DateTimeField(null=True, blank=True)
    consecutive_errors = models.IntegerField(default=0)
    last_watchdog_alert_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]

    @property
    def public_program_url(self) -> str:
        """Official programming page URL (falls back to source.url when website_url is empty)."""
        return self.website_url or self.url

    def clean(self) -> None:
        super().clean()
        from giggrep.services.collectors import get_registered_source_types

        valid_types = get_registered_source_types()
        if self.source_type not in valid_types:
            allowed = ", ".join(sorted(valid_types))
            raise ValidationError(
                {
                    "source_type": (
                        f"Type de source inconnu : '{self.source_type}'. "
                        f"Valeurs autorisées : {allowed}."
                    )
                }
            )

    def __str__(self) -> str:
        return self.name


class Event(models.Model):
    class Category(models.TextChoices):
        JAZZ_GROOVE = "jazz_groove", "Jazz & Groove"
        AUTRE_MUSIQUE = "autre_musique", "Autre musique"
        HORS_MUSIQUE = "hors_musique", "Hors musique"

    source = models.ForeignKey(Source, on_delete=models.CASCADE, related_name="events")
    title = models.CharField(max_length=255)
    artist_text = models.CharField(max_length=255)
    venue = models.CharField(max_length=255)
    date = models.DateField(db_index=True)
    time_str = models.CharField(max_length=20, blank=True)
    event_url = models.URLField(max_length=500, validators=[_HTTP_URL_VALIDATOR])
    category = models.CharField(
        max_length=20,
        choices=Category.choices,
        default=Category.AUTRE_MUSIQUE,
    )
    matched_artists = models.ManyToManyField(Artist, blank=True, related_name="events")
    starred = models.BooleanField(default=False)
    unique_hash = models.CharField(max_length=64, unique=True)
    first_seen_at = models.DateTimeField(auto_now_add=True)
    notified_at = models.DateTimeField(null=True, blank=True)
    digest_sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["date", "time_str", "title"]

    def __str__(self) -> str:
        return f"{self.date} — {self.title} ({self.venue})"


class ScrapeLog(models.Model):
    class Status(models.TextChoices):
        OK = "ok", "OK"
        UNCHANGED = "unchanged", "Inchangé"
        WARNING = "warning", "Avertissement"
        ERROR = "error", "Erreur"

    source = models.ForeignKey(Source, on_delete=models.CASCADE, related_name="scrape_logs")
    ran_at = models.DateTimeField(auto_now_add=True, db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices)
    events_found = models.IntegerField(default=0)
    new_events = models.IntegerField(default=0)
    prompt_tokens = models.IntegerField(default=0)
    output_tokens = models.IntegerField(default=0)
    thoughts_tokens = models.IntegerField(default=0)
    message = models.TextField(blank=True)

    class Meta:
        ordering = ["-ran_at"]

    def __str__(self) -> str:
        return f"{self.source.name} [{self.status}] ({self.ran_at:%Y-%m-%d %H:%M})"
