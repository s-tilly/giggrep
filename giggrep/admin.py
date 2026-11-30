"""Django Admin configuration for GigGrep."""

from __future__ import annotations

from typing import Any

from django import forms
from django.contrib import admin

from giggrep.models import Artist, Event, ScrapeLog, Source
from giggrep.services.collectors import get_registered_source_types


class SourceAdminForm(forms.ModelForm):
    source_type = forms.ChoiceField(label="Type de source")

    class Meta:
        model = Source
        fields = "__all__"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        choices = [(key, key) for key in sorted(get_registered_source_types())]
        current = self.instance.source_type if self.instance and self.instance.pk else None
        if current and current not in dict(choices):
            choices.append((current, f"{current} (non enregistré)"))
        self.fields["source_type"].choices = choices


@admin.register(Artist)
class ArtistAdmin(admin.ModelAdmin):
    list_display = ("canonical_name", "disambiguation", "aliases_summary", "active", "created_at")
    list_filter = ("active",)
    search_fields = ("canonical_name", "raw_input", "disambiguation")
    ordering = ("canonical_name",)

    @admin.display(description="Alias")
    def aliases_summary(self, obj: Artist) -> str:
        return ", ".join(obj.aliases) if obj.aliases else "—"


@admin.register(Source)
class SourceAdmin(admin.ModelAdmin):
    form = SourceAdminForm
    list_display = (
        "name",
        "zone",
        "source_type",
        "browseable",
        "active",
        "last_event_count",
        "consecutive_errors",
        "last_changed_at",
        "last_watchdog_alert_at",
    )
    list_filter = ("zone", "source_type", "browseable", "active")
    search_fields = ("name", "address", "url", "parser_hint")
    readonly_fields = (
        "last_content_hash",
        "last_event_count",
        "last_changed_at",
        "consecutive_errors",
        "last_watchdog_alert_at",
    )


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = (
        "date",
        "time_str",
        "title",
        "artist_text",
        "venue",
        "source",
        "category",
        "starred",
        "notified_at",
        "digest_sent_at",
    )
    list_filter = ("category", "starred", "source", "date")
    search_fields = ("title", "artist_text", "venue")
    filter_horizontal = ("matched_artists",)
    date_hierarchy = "date"
    readonly_fields = ("unique_hash", "first_seen_at")


@admin.register(ScrapeLog)
class ScrapeLogAdmin(admin.ModelAdmin):
    list_display = (
        "ran_at",
        "source",
        "status",
        "events_found",
        "new_events",
        "prompt_tokens",
        "output_tokens",
        "thoughts_tokens",
    )
    list_filter = ("status", "source", "ran_at")
    search_fields = ("source__name", "message")
    date_hierarchy = "ran_at"
    readonly_fields = (
        "source",
        "ran_at",
        "status",
        "events_found",
        "new_events",
        "prompt_tokens",
        "output_tokens",
        "thoughts_tokens",
        "message",
    )
