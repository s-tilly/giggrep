# Generated for GigGrep initial schema

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="Artist",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("raw_input", models.CharField(max_length=255)),
                ("canonical_name", models.CharField(max_length=255, unique=True)),
                ("aliases", models.JSONField(blank=True, default=list)),
                ("disambiguation", models.CharField(blank=True, max_length=255)),
                ("active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "ordering": ["canonical_name"],
            },
        ),
        migrations.CreateModel(
            name="Source",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("name", models.CharField(max_length=255, unique=True)),
                (
                    "url",
                    models.URLField(
                        max_length=500,
                        validators=[django.core.validators.URLValidator(schemes=["http", "https"])],
                    ),
                ),
                ("source_type", models.CharField(max_length=50)),
                ("browseable", models.BooleanField(default=True)),
                ("active", models.BooleanField(default=True)),
                ("parser_hint", models.TextField(blank=True)),
                ("last_content_hash", models.CharField(blank=True, max_length=64)),
                ("last_event_count", models.IntegerField(default=0)),
                ("last_changed_at", models.DateTimeField(blank=True, null=True)),
                ("consecutive_errors", models.IntegerField(default=0)),
                ("last_watchdog_alert_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={
                "ordering": ["name"],
            },
        ),
        migrations.CreateModel(
            name="Event",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("title", models.CharField(max_length=255)),
                ("artist_text", models.CharField(max_length=255)),
                ("venue", models.CharField(max_length=255)),
                ("date", models.DateField(db_index=True)),
                ("time_str", models.CharField(blank=True, max_length=20)),
                (
                    "event_url",
                    models.URLField(
                        max_length=500,
                        validators=[django.core.validators.URLValidator(schemes=["http", "https"])],
                    ),
                ),
                (
                    "category",
                    models.CharField(
                        choices=[
                            ("jazz_groove", "Jazz & Groove"),
                            ("autre_musique", "Autre musique"),
                            ("hors_musique", "Hors musique"),
                        ],
                        default="autre_musique",
                        max_length=20,
                    ),
                ),
                ("unique_hash", models.CharField(max_length=64, unique=True)),
                ("first_seen_at", models.DateTimeField(auto_now_add=True)),
                ("notified_at", models.DateTimeField(blank=True, null=True)),
                ("digest_sent_at", models.DateTimeField(blank=True, null=True)),
                (
                    "matched_artists",
                    models.ManyToManyField(blank=True, related_name="events", to="giggrep.artist"),
                ),
                (
                    "source",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="events",
                        to="giggrep.source",
                    ),
                ),
            ],
            options={
                "ordering": ["date", "time_str", "title"],
            },
        ),
        migrations.CreateModel(
            name="ScrapeLog",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("ran_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("ok", "OK"),
                            ("unchanged", "Inchangé"),
                            ("warning", "Avertissement"),
                            ("error", "Erreur"),
                        ],
                        max_length=20,
                    ),
                ),
                ("events_found", models.IntegerField(default=0)),
                ("new_events", models.IntegerField(default=0)),
                ("prompt_tokens", models.IntegerField(default=0)),
                ("output_tokens", models.IntegerField(default=0)),
                ("thoughts_tokens", models.IntegerField(default=0)),
                ("message", models.TextField(blank=True)),
                (
                    "source",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="scrape_logs",
                        to="giggrep.source",
                    ),
                ),
            ],
            options={
                "ordering": ["-ran_at"],
            },
        ),
    ]
