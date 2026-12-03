"""Web views for GigGrep."""

from __future__ import annotations

import datetime
import logging
import os
from collections.abc import Iterable
from urllib.parse import quote_plus

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import PasswordChangeView
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import connection
from django.db.models import Count, Q, Sum
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from giggrep.models import Artist, Event, ScrapeLog, Source
from giggrep.services.calendar import build_event_ics
from giggrep.services.llm import LLMError, normalize_artist_input
from giggrep.services.matcher import normalize_text, rematch_artist_on_future_events
from giggrep.services.notifier import send_test_email

logger = logging.getLogger(__name__)

MAX_NEW_ARTISTS_PER_SUBMIT = 50
MAX_ARTIST_LINE_LENGTH = 120

_FRENCH_MONTHS = (
    "",
    "Janvier",
    "Février",
    "Mars",
    "Avril",
    "Mai",
    "Juin",
    "Juillet",
    "Août",
    "Septembre",
    "Octobre",
    "Novembre",
    "Décembre",
)

_ZONE_ORDER = [
    (Source.Zone.OUEST, Source.Zone.OUEST.label),
    (Source.Zone.PARIS_JAZZ, Source.Zone.PARIS_JAZZ.label),
    (Source.Zone.PARIS_SALLES, Source.Zone.PARIS_SALLES.label),
    (Source.Zone.AGREGATEUR, Source.Zone.AGREGATEUR.label),
]


def _safe_next_url(request: HttpRequest, default: str) -> str:
    next_url = request.POST.get("next", "").strip()
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return next_url
    return default


def _group_rows_by_month(rows: Iterable[dict], date_getter) -> list[dict]:
    groups: list[dict] = []
    current_key: tuple[int, int] | None = None
    current_items: list[dict] = []

    for row in rows:
        ev_date: datetime.date = date_getter(row)
        key = (ev_date.year, ev_date.month)
        if key != current_key:
            if current_items and current_key is not None:
                groups.append(
                    {
                        "label": f"{_FRENCH_MONTHS[current_key[1]]} {current_key[0]}",
                        "rows": current_items,
                    }
                )
            current_key = key
            current_items = [row]
        else:
            current_items.append(row)

    if current_items and current_key is not None:
        groups.append(
            {
                "label": f"{_FRENCH_MONTHS[current_key[1]]} {current_key[0]}",
                "rows": current_items,
            }
        )
    return groups


def _parse_user_date(raw_value: str) -> datetime.date | None:
    """Parse a date from native <input type='date'> (YYYY-MM-DD) or French format (DD/MM/YYYY)."""
    cleaned = raw_value.strip()
    if not cleaned:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def _compute_period_bounds(
    period: str, today: datetime.date
) -> tuple[datetime.date, datetime.date | None]:
    if period == "week":
        return today, today + datetime.timedelta(days=7)
    if period == "month":
        return today, today + datetime.timedelta(days=30)
    if period == "weekend":
        # Upcoming Friday -> Sunday (or today -> Sunday if already Fri/Sat/Sun)
        weekday = today.weekday()  # Mon=0 .. Sun=6
        if weekday <= 4:
            start = today + datetime.timedelta(days=(4 - weekday))
            end = start + datetime.timedelta(days=2)
        else:
            start = today
            end = today + datetime.timedelta(days=(6 - weekday))
        return start, end
    return today, None


def healthz(request: HttpRequest) -> HttpResponse:
    """Unauthenticated healthcheck verifying SQLite connectivity."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        logger.exception("Healthcheck SQLite en échec.")
        return HttpResponse("DB ERROR", status=500, content_type="text/plain")
    return HttpResponse("OK", status=200, content_type="text/plain")


def favicon_view(request: HttpRequest) -> HttpResponse:
    """Redirect legacy /favicon.ico requests to the static favicon asset."""
    return redirect(static("giggrep/favicon.ico"))


@login_required
def concerts_view(request: HttpRequest) -> HttpResponse:
    """List upcoming concerts linked to active followed artists or starred by the user."""
    today = timezone.localdate()
    events = (
        Event.objects.filter(date__gte=today)
        .filter(Q(matched_artists__active=True) | Q(starred=True))
        .select_related("source")
        .prefetch_related("matched_artists")
        .distinct()
        .order_by("date", "time_str", "title")
    )
    rows = [
        {
            "event": event,
            "active_matched": [a for a in event.matched_artists.all() if a.active],
        }
        for event in events
    ]
    month_groups = _group_rows_by_month(rows, lambda r: r["event"].date)

    last_sync_at = ScrapeLog.objects.order_by("-ran_at").values_list("ran_at", flat=True).first()
    error_sources_count = Source.objects.filter(active=True, consecutive_errors__gt=0).count()
    return render(
        request,
        "giggrep/concerts.html",
        {
            "events": events,
            "month_groups": month_groups,
            "last_sync_at": last_sync_at,
            "error_sources_count": error_sources_count,
            "current_path": request.get_full_path(),
        },
    )


@login_required
def event_ics_view(request: HttpRequest, event_id: int) -> HttpResponse:
    """Download an RFC 5545 .ics calendar file for a single concert."""
    event = get_object_or_404(Event.objects.select_related("source"), pk=event_id)
    ics_payload = build_event_ics(event)
    response = HttpResponse(ics_payload, content_type="text/calendar; charset=utf-8")
    response["Content-Disposition"] = (
        f'attachment; filename="giggrep-{event.date:%Y%m%d}-{event.pk}.ics"'
    )
    return response


@login_required
def salles_view(request: HttpRequest) -> HttpResponse:
    """Inverted 'Par salle' view with multi-venue, zone, period, recent, category, and text filters."""
    today = timezone.localdate()
    now = timezone.now()
    browseable_sources = list(Source.objects.filter(browseable=True, active=True).order_by("name"))

    # Multi-venue selection (?source=1&source=4)
    selected_source_ids = [
        int(val) for val in request.GET.getlist("source") if val.strip().isdigit()
    ]
    selected_source_set = set(selected_source_ids)

    # Optional zone shortcut (?zone=ouest|paris_jazz|paris_salles)
    valid_zones = {z.value for z in Source.Zone}
    selected_zone = request.GET.get("zone", "").strip()
    if selected_zone not in valid_zones:
        selected_zone = ""

    # Category filter (backwards-compatible with ?hors_musique=1)
    category_filter = request.GET.get("category", "").strip()
    if not category_filter:
        category_filter = "all" if request.GET.get("hors_musique") == "1" else "music"
    if category_filter not in {"music", "jazz_groove", "all"}:
        category_filter = "music"

    if category_filter == "jazz_groove":
        allowed_categories = [Event.Category.JAZZ_GROOVE]
    elif category_filter == "all":
        allowed_categories = [
            Event.Category.JAZZ_GROOVE,
            Event.Category.AUTRE_MUSIQUE,
            Event.Category.HORS_MUSIQUE,
        ]
    else:
        allowed_categories = [Event.Category.JAZZ_GROOVE, Event.Category.AUTRE_MUSIQUE]

    # Period & custom calendar date range filters (date_from / date_to override period when provided)
    period_filter = request.GET.get("period", "all").strip()
    if period_filter not in {"all", "week", "weekend", "month"}:
        period_filter = "all"

    date_from = _parse_user_date(request.GET.get("date_from", ""))
    date_to = _parse_user_date(request.GET.get("date_to", ""))

    if date_from is not None or date_to is not None:
        start_date = date_from if date_from is not None else today
        end_date = date_to
    else:
        start_date, end_date = _compute_period_bounds(period_filter, today)

    # Recent filter (first seen within last 7 days) & text search
    recent_only = request.GET.get("recent") == "1"
    search_query = request.GET.get("q", "").strip()[:100]

    events_qs = (
        Event.objects.filter(
            date__gte=start_date,
            source__browseable=True,
            source__active=True,
            category__in=allowed_categories,
        )
        .select_related("source")
        .prefetch_related("matched_artists")
        .order_by("date", "time_str", "title")
    )

    if end_date is not None:
        events_qs = events_qs.filter(date__lte=end_date)
    if selected_source_ids:
        events_qs = events_qs.filter(source_id__in=selected_source_ids)
    elif selected_zone:
        events_qs = events_qs.filter(source__zone=selected_zone)
    if recent_only:
        events_qs = events_qs.filter(first_seen_at__gte=now - datetime.timedelta(days=7))
    if search_query:
        events_qs = events_qs.filter(
            Q(title__icontains=search_query)
            | Q(artist_text__icontains=search_query)
            | Q(venue__icontains=search_query)
        )

    event_rows = []
    for event in events_qs:
        query_term = (event.artist_text or event.title).strip()
        encoded_term = quote_plus(query_term)
        active_matched = [a for a in event.matched_artists.all() if a.active]
        event_rows.append(
            {
                "event": event,
                "active_matched": active_matched,
                "spotify_url": f"https://open.spotify.com/search/{encoded_term}",
                "youtube_url": f"https://www.youtube.com/results?search_query={encoded_term}",
            }
        )

    month_groups = _group_rows_by_month(event_rows, lambda r: r["event"].date)

    # Group browseable sources by zone for the multi-checkbox panel
    sources_by_zone = []
    for zone_code, zone_label in _ZONE_ORDER:
        zone_sources = [s for s in browseable_sources if s.zone == zone_code]
        if zone_sources:
            sources_by_zone.append({"code": zone_code, "label": zone_label, "sources": zone_sources})

    return render(
        request,
        "giggrep/salles.html",
        {
            "sources": browseable_sources,
            "sources_by_zone": sources_by_zone,
            "selected_source_set": selected_source_set,
            "selected_count": len(selected_source_set),
            "selected_zone": selected_zone,
            "category_filter": category_filter,
            "period_filter": period_filter,
            "date_from": date_from.isoformat() if date_from else "",
            "date_to": date_to.isoformat() if date_to else "",
            "recent_only": recent_only,
            "search_query": search_query,
            "event_rows": event_rows,
            "month_groups": month_groups,
            "total_events": len(event_rows),
            "current_path": request.get_full_path(),
        },
    )


@login_required
def lieux_view(request: HttpRequest) -> HttpResponse:
    """Directory of all monitored venues with addresses, map links, official URLs, health, and 30-day tokens."""
    today = timezone.localdate()
    now = timezone.now()
    thirty_days_ago = now - datetime.timedelta(days=30)

    sources = list(
        Source.objects.filter(active=True)
        .annotate(upcoming_count=Count("events", filter=Q(events__date__gte=today)))
        .order_by("name")
    )

    # Fetch latest ScrapeLog per source in one lightweight query
    latest_log_by_source: dict[int, ScrapeLog] = {}
    for log in ScrapeLog.objects.select_related("source").order_by("source_id", "-ran_at"):
        if log.source_id not in latest_log_by_source:
            latest_log_by_source[log.source_id] = log

    zone_groups = []
    for zone_code, zone_label in _ZONE_ORDER:
        items = []
        for source in sources:
            if source.zone != zone_code:
                continue
            encoded_addr = quote_plus(f"{source.name}, {source.address}") if source.address else ""
            items.append(
                {
                    "source": source,
                    "latest_log": latest_log_by_source.get(source.pk),
                    "gmaps_url": f"https://www.google.com/maps/search/?api=1&query={encoded_addr}" if encoded_addr else "",
                }
            )
        if items:
            zone_groups.append({"code": zone_code, "label": zone_label, "items": items})

    token_totals = ScrapeLog.objects.filter(ran_at__gte=thirty_days_ago).aggregate(
        prompt=Sum("prompt_tokens"),
        output=Sum("output_tokens"),
        thoughts=Sum("thoughts_tokens"),
    )
    tokens_30d = {
        "prompt": int(token_totals["prompt"] or 0),
        "output": int(token_totals["output"] or 0),
        "thoughts": int(token_totals["thoughts"] or 0),
    }
    tokens_30d["total"] = tokens_30d["prompt"] + tokens_30d["output"] + tokens_30d["thoughts"]

    return render(
        request,
        "giggrep/lieux.html",
        {
            "zone_groups": zone_groups,
            "total_sources": len(sources),
            "tokens_30d": tokens_30d,
        },
    )


@login_required
def source_logs_view(request: HttpRequest, source_id: int) -> HttpResponse:
    """Display the latest ScrapeLog entries and error details for a single source."""
    source = get_object_or_404(Source, pk=source_id)
    logs = list(ScrapeLog.objects.filter(source=source).order_by("-ran_at")[:30])
    return render(
        request,
        "giggrep/source_logs.html",
        {
            "source": source,
            "logs": logs,
        },
    )


def _find_existing_artist(raw_name: str) -> Artist | None:
    """Find an existing Artist (active or inactive) by exact/normalized canonical_name or raw_input."""
    cleaned = raw_name.strip()
    existing = Artist.objects.filter(canonical_name__iexact=cleaned).first()
    if existing:
        return existing
    existing = Artist.objects.filter(raw_input__iexact=cleaned).first()
    if existing:
        return existing

    target_norm = normalize_text(cleaned)
    if not target_norm:
        return None
    for artist in Artist.objects.all():
        if normalize_text(artist.canonical_name) == target_norm or normalize_text(artist.raw_input) == target_norm:
            return artist
    return None


def _get_or_create_normalized_artist(raw_name: str) -> tuple[Artist, str]:
    """Return (artist, action) where action is 'existing', 'reactivated', or 'created'."""
    existing = _find_existing_artist(raw_name)
    if existing is not None:
        if not existing.active:
            existing.active = True
            existing.save(update_fields=["active"])
            return existing, "reactivated"
        return existing, "existing"

    normalized, _ = normalize_artist_input(raw_name)
    canonical = normalized.canonical_name.strip()[:255] or raw_name.strip()[:255]
    aliases = [
        str(a).strip()
        for a in normalized.aliases
        if str(a).strip() and str(a).strip().lower() != canonical.lower()
    ]
    disambiguation = normalized.disambiguation.strip()[:255]

    # Guard against IntegrityError if Gemini normalizes to an already existing canonical_name
    existing_canonical = Artist.objects.filter(canonical_name__iexact=canonical).first()
    if existing_canonical is not None:
        if not existing_canonical.active:
            existing_canonical.active = True
            existing_canonical.save(update_fields=["active"])
            return existing_canonical, "reactivated"
        return existing_canonical, "existing"

    artist = Artist.objects.create(
        raw_input=raw_name.strip()[:255],
        canonical_name=canonical,
        aliases=aliases,
        disambiguation=disambiguation,
        active=True,
    )
    return artist, "created"


@login_required
@require_POST
def follow_event_artist(request: HttpRequest, event_id: int) -> HttpResponse:
    """Create/follow the artist of a browsed event, mark clicked event as seen, and rematch locally."""
    event = get_object_or_404(Event, pk=event_id)
    next_url = _safe_next_url(request, "/salles/")

    raw_name = (event.artist_text or event.title).strip()[:MAX_ARTIST_LINE_LENGTH]
    if not raw_name:
        messages.error(request, "Impossible d'identifier un nom d'artiste pour cet événement.")
        return redirect(next_url)

    try:
        artist, _ = _get_or_create_normalized_artist(raw_name)
    except LLMError as exc:
        messages.error(request, f"Erreur lors de la normalisation de l'artiste : {exc}")
        return redirect(next_url)

    event.matched_artists.add(artist)
    if event.notified_at is None:
        event.notified_at = timezone.now()
        event.save(update_fields=["notified_at"])

    extra_matches = rematch_artist_on_future_events(artist, exclude_event_id=event.pk)
    total_found = 1 + len(extra_matches)
    messages.success(
        request,
        f"Artiste « {artist.canonical_name} » suivi ({total_found} concert(s) à venir rattaché(s)).",
    )
    return redirect(next_url)


@login_required
@require_POST
def toggle_star_event(request: HttpRequest, event_id: int) -> HttpResponse:
    """Pin or unpin a one-off concert in 'Mes concerts' without permanently following the artist."""
    event = get_object_or_404(Event, pk=event_id)
    next_url = _safe_next_url(request, "/salles/")

    event.starred = not event.starred
    event.save(update_fields=["starred"])
    if event.starred:
        messages.success(request, f"Concert « {event.title} » épinglé dans Mes concerts.")
    else:
        messages.info(request, f"Concert « {event.title} » retiré des favoris.")
    return redirect(next_url)


@login_required
def artistes_view(request: HttpRequest) -> HttpResponse:
    """Display active artists and handle bulk <textarea> diff updates."""
    if request.method == "POST":
        raw_text = request.POST.get("artists_text", "")
        raw_lines = [line.strip() for line in raw_text.splitlines() if line.strip()]

        # Validate per-line length
        too_long = [line for line in raw_lines if len(line) > MAX_ARTIST_LINE_LENGTH]
        if too_long:
            messages.error(
                request,
                f"Une ou plusieurs lignes dépassent la limite de {MAX_ARTIST_LINE_LENGTH} caractères.",
            )
            return redirect("artistes")

        # Deduplicate submitted lines while preserving order
        seen_norms: set[str] = set()
        submitted_lines: list[str] = []
        for line in raw_lines:
            norm = normalize_text(line)
            if norm and norm not in seen_norms:
                seen_norms.add(norm)
                submitted_lines.append(line)

        all_artists = list(Artist.objects.all())
        existing_by_norm: dict[str, Artist] = {}
        for artist in all_artists:
            existing_by_norm[normalize_text(artist.canonical_name)] = artist
            raw_norm = normalize_text(artist.raw_input)
            if raw_norm and raw_norm not in existing_by_norm:
                existing_by_norm[raw_norm] = artist

        truly_new_lines = [
            line for line in submitted_lines if normalize_text(line) not in existing_by_norm
        ]
        if len(truly_new_lines) > MAX_NEW_ARTISTS_PER_SUBMIT:
            messages.error(
                request,
                f"Trop de nouveaux artistes d'un coup ({len(truly_new_lines)} > "
                f"{MAX_NEW_ARTISTS_PER_SUBMIT} maximum par soumission).",
            )
            return redirect("artistes")

        kept_ids: set[int] = set()
        created_count = 0
        reactivated_count = 0
        total_rematched = 0
        errors: list[str] = []

        for line in submitted_lines:
            norm = normalize_text(line)
            existing = existing_by_norm.get(norm)
            if existing is not None:
                kept_ids.add(existing.pk)
                if not existing.active:
                    existing.active = True
                    existing.save(update_fields=["active"])
                    reactivated_count += 1
                    total_rematched += len(rematch_artist_on_future_events(existing))
                continue

            try:
                artist, action = _get_or_create_normalized_artist(line)
            except LLMError as exc:
                errors.append(f"{line} ({exc})")
                continue

            kept_ids.add(artist.pk)
            existing_by_norm[normalize_text(artist.canonical_name)] = artist
            if action == "created":
                created_count += 1
            elif action == "reactivated":
                reactivated_count += 1
            total_rematched += len(rematch_artist_on_future_events(artist))

        # Deactivate removed active artists
        deactivated_count = (
            Artist.objects.filter(active=True).exclude(pk__in=kept_ids).update(active=False)
        )

        if errors:
            messages.warning(
                request,
                f"Certains artistes n'ont pas pu être normalisés : {', '.join(errors)}",
            )

        messages.success(
            request,
            f"Liste mise à jour : {created_count} ajouté(s), {reactivated_count} réactivé(s), "
            f"{deactivated_count} désactivé(s) — {total_rematched} concert(s) à venir rattaché(s) localement.",
        )
        return redirect("artistes")

    active_artists = list(Artist.objects.filter(active=True).order_by("canonical_name"))
    textarea_value = "\n".join(artist.canonical_name for artist in active_artists)
    return render(
        request,
        "giggrep/artistes.html",
        {
            "artists": active_artists,
            "textarea_value": textarea_value,
            "max_new_artists": MAX_NEW_ARTISTS_PER_SUBMIT,
            "max_line_length": MAX_ARTIST_LINE_LENGTH,
        },
    )


@login_required
def parametres_view(request: HttpRequest) -> HttpResponse:
    """Read-only configuration diagnostics (never exposing secrets) and test email form."""
    is_console_backend = "console" in str(settings.EMAIL_BACKEND).lower()
    alert_recipients = list(getattr(settings, "ALERT_EMAIL_TO", []))
    return render(
        request,
        "giggrep/parametres.html",
        {
            "email_backend_label": "Console (DEBUG)" if is_console_backend else "SMTP",
            "email_host": settings.EMAIL_HOST or "—",
            "email_port": settings.EMAIL_PORT,
            "email_use_tls": settings.EMAIL_USE_TLS,
            "email_user": settings.EMAIL_HOST_USER or "—",
            "email_password_configured": bool(settings.EMAIL_HOST_PASSWORD),
            "default_from_email": settings.DEFAULT_FROM_EMAIL,
            "alert_recipients": alert_recipients,
            "default_test_recipient": alert_recipients[0] if alert_recipients else "",
            "gemini_model": settings.GEMINI_MODEL,
            "gemini_thinking_level": settings.GEMINI_THINKING_LEVEL,
            "max_chunks_per_source": settings.MAX_CHUNKS_PER_SOURCE,
            "max_pages_per_source": settings.MAX_PAGES_PER_SOURCE,
            "gemini_key_configured": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
            "ticketmaster_key_configured": bool(
                os.environ.get("TICKETMASTER_API_KEY", "").strip()
            ),
        },
    )


@login_required
@require_POST
def send_test_email_view(request: HttpRequest) -> HttpResponse:
    """Trigger a test email to validate SMTP configuration."""
    recipient = request.POST.get("recipient", "").strip()
    if recipient:
        try:
            validate_email(recipient)
        except ValidationError:
            messages.error(request, f"Adresse e-mail invalide : {recipient}")
            return redirect("parametres")

    ok, detail = send_test_email(recipient=recipient or None)
    if ok:
        messages.success(request, detail)
    else:
        messages.error(request, detail)
    return redirect("parametres")


class GigGrepPasswordChangeView(LoginRequiredMixin, PasswordChangeView):
    template_name = "registration/password_change.html"
    success_url = reverse_lazy("parametres")

    def form_valid(self, form):
        messages.success(self.request, "Votre mot de passe a bien été mis à jour.")
        return super().form_valid(form)
