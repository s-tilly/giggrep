"""Concert synchronization, Watchdog, alerting, and log maintenance command."""

from __future__ import annotations

import datetime
import fcntl
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db.models import Q
from django.utils import timezone

from giggrep.models import Artist, Event, ScrapeLog, Source
from giggrep.services.collectors import CollectionResult, get_collector
from giggrep.services.http import is_http_url, redact_secrets
from giggrep.services.matcher import (
    find_matching_artists,
    rematch_active_artists_on_future_events,
    upsert_event,
)
from giggrep.services.notifier import (
    WatchdogIssue,
    send_artist_alerts,
    send_local_digest,
    send_watchdog_alert,
)

logger = logging.getLogger(__name__)

STALE_DAYS = 90
LOG_RETENTION_DAYS = 90
WATCHDOG_COOLDOWN_DAYS = 7


def _get_lock_path() -> Path:
    db_path = Path(settings.DB_PATH)
    if str(db_path) == ":memory:":
        lock_dir = settings.BASE_DIR / "data"
    else:
        lock_dir = db_path.parent
    lock_dir.mkdir(parents=True, exist_ok=True)
    return lock_dir / "sync.lock"


@contextmanager
def _exclusive_sync_lock(lock_path: Path) -> Iterator[bool]:
    lock_file = lock_path.open("a+", encoding="utf-8")
    acquired = False
    try:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            acquired = False
        yield acquired
    finally:
        if acquired:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        lock_file.close()


def _should_alert_watchdog(source: Source, now: datetime.datetime) -> bool:
    if source.last_watchdog_alert_at is None:
        return True
    return (now - source.last_watchdog_alert_at) >= datetime.timedelta(days=WATCHDOG_COOLDOWN_DAYS)


def _parse_valid_future_date(date_iso: str, today: datetime.date) -> datetime.date | None:
    try:
        parsed = datetime.date.fromisoformat(date_iso.strip())
    except (ValueError, AttributeError):
        return None
    if parsed < today:
        return None
    return parsed


def _resolve_validated_url(
    raw_url: str,
    *,
    valid_urls: set[str] | None,
    fallback_url: str,
) -> str:
    candidate = raw_url.strip()
    if candidate and is_http_url(candidate):
        if valid_urls is None or candidate in valid_urls:
            return candidate
    return fallback_url


class Command(BaseCommand):
    help = "Synchronise les concerts des sources actives, exécute le Watchdog et envoie les alertes."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--force",
            action="store_true",
            help="Ignore le cache last_content_hash et force l'extraction.",
        )
        parser.add_argument(
            "--source",
            type=str,
            default=None,
            help="Synchronise uniquement la source désignée (ID ou nom).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Exécute la collecte sans envoyer d'e-mails.",
        )
        parser.add_argument(
            "--local-digest",
            action="store_true",
            help="Envoie en plus un récapitulatif des nouveaux concerts musique sur les sources browseable=True.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        force: bool = bool(options["force"])
        source_filter: str | None = options["source"]
        dry_run: bool = bool(options["dry_run"])
        local_digest: bool = bool(options["local_digest"])

        lock_path = _get_lock_path()
        with _exclusive_sync_lock(lock_path) as acquired:
            if not acquired:
                msg = f"Synchronisation déjà en cours (verrou actif : {lock_path}). Arrêt propre."
                logger.warning(msg)
                self.stderr.write(self.style.WARNING(msg))
                return

            sources = self._resolve_sources(source_filter)
            active_artists = list(Artist.objects.filter(active=True).order_by("id"))
            artists_by_id = {artist.id: artist for artist in active_artists}
            now = timezone.now()
            today = timezone.localdate()

            watchdog_issues: list[WatchdogIssue] = []

            for source in sources:
                self._sync_single_source(
                    source=source,
                    active_artists=active_artists,
                    artists_by_id=artists_by_id,
                    force=force,
                    now=now,
                    today=today,
                    watchdog_issues=watchdog_issues,
                )

            # Deterministic local safety net on future musical events (catches LLM omissions & unchanged caches)
            rematched_links = rematch_active_artists_on_future_events(
                active_artists,
                source_ids=[source.pk for source in sources] if source_filter else None,
            )
            if rematched_links:
                logger.info(
                    "Filet de sécurité local : %d rattachement(s) artiste/concert ajouté(s).",
                    rematched_links,
                )

            self._send_notifications(
                now=now,
                today=today,
                dry_run=dry_run,
                local_digest=local_digest,
                watchdog_issues=watchdog_issues,
            )

            self._purge_old_logs(now)

    def _resolve_sources(self, source_filter: str | None) -> list[Source]:
        if not source_filter:
            return list(Source.objects.filter(active=True).order_by("id"))

        query = Q(name__iexact=source_filter.strip())
        if source_filter.strip().isdigit():
            query |= Q(pk=int(source_filter.strip()))
        sources = list(Source.objects.filter(query))
        if not sources:
            raise CommandError(f"Aucune source trouvée pour '{source_filter}'.")
        return sources

    def _sync_single_source(
        self,
        *,
        source: Source,
        active_artists: list[Artist],
        artists_by_id: dict[int, Artist],
        force: bool,
        now: datetime.datetime,
        today: datetime.date,
        watchdog_issues: list[WatchdogIssue],
    ) -> None:
        try:
            collector = get_collector(source.source_type)
            result = collector.collect(source, active_artists, force=force)
            self._process_collection_result(
                source=source,
                collector_watchdog_drop_check=collector.watchdog_drop_check,
                result=result,
                artists_by_id=artists_by_id,
                now=now,
                today=today,
                watchdog_issues=watchdog_issues,
            )
        except Exception as exc:
            safe_error = redact_secrets(str(exc))
            logger.error("Erreur lors de la synchronisation de %s : %s", source.name, safe_error)
            source.consecutive_errors += 1
            source.save(update_fields=["consecutive_errors"])

            ScrapeLog.objects.create(
                source=source,
                status=ScrapeLog.Status.ERROR,
                message=safe_error,
            )
            if _should_alert_watchdog(source, now):
                watchdog_issues.append(
                    WatchdogIssue(
                        source=source,
                        severity=ScrapeLog.Status.ERROR,
                        message=safe_error,
                    )
                )

    def _process_collection_result(
        self,
        *,
        source: Source,
        collector_watchdog_drop_check: bool,
        result: CollectionResult,
        artists_by_id: dict[int, Artist],
        now: datetime.datetime,
        today: datetime.date,
        watchdog_issues: list[WatchdogIssue],
    ) -> None:
        if result.status == "skipped":
            logger.info("Source %s ignorée : %s", source.name, result.message)
            return

        stale_cutoff = now - datetime.timedelta(days=STALE_DAYS)

        if result.status == "unchanged":
            is_stale = bool(
                collector_watchdog_drop_check
                and source.last_changed_at is not None
                and source.last_changed_at < stale_cutoff
            )
            if is_stale:
                stale_msg = (
                    f"Contenu inchangé depuis plus de {STALE_DAYS} jours "
                    f"(dernier changement : {source.last_changed_at:%Y-%m-%d})."
                )
                ScrapeLog.objects.create(
                    source=source,
                    status=ScrapeLog.Status.WARNING,
                    events_found=result.total_items_found,
                    prompt_tokens=result.usage.prompt_tokens,
                    output_tokens=result.usage.output_tokens,
                    thoughts_tokens=result.usage.thoughts_tokens,
                    message=stale_msg,
                )
                if _should_alert_watchdog(source, now):
                    watchdog_issues.append(
                        WatchdogIssue(
                            source=source,
                            severity=ScrapeLog.Status.WARNING,
                            message=stale_msg,
                        )
                    )
            else:
                if source.consecutive_errors != 0 or source.last_watchdog_alert_at is not None:
                    source.consecutive_errors = 0
                    source.last_watchdog_alert_at = None
                    source.save(update_fields=["consecutive_errors", "last_watchdog_alert_at"])
                ScrapeLog.objects.create(
                    source=source,
                    status=ScrapeLog.Status.UNCHANGED,
                    events_found=result.total_items_found,
                    prompt_tokens=result.usage.prompt_tokens,
                    output_tokens=result.usage.output_tokens,
                    thoughts_tokens=result.usage.thoughts_tokens,
                    message=result.message or "Contenu identique (SHA-256 inchangé).",
                )
            return

        # status == "ok": validate candidate events and upsert
        fallback_url = result.fallback_url or source.url
        new_events_count = 0
        valid_events_count = 0

        for candidate in result.events:
            parsed_date = _parse_valid_future_date(candidate.date_iso, today)
            if parsed_date is None:
                continue
            if not candidate.title.strip():
                continue

            valid_events_count += 1
            validated_url = _resolve_validated_url(
                candidate.event_url,
                valid_urls=result.valid_urls,
                fallback_url=fallback_url,
            )
            # Combine LLM semantic matches with deterministic Python fallback matching
            matched_by_pk: dict[int, Artist] = {
                artist_id: artists_by_id[artist_id]
                for artist_id in candidate.matched_artist_ids
                if artist_id in artists_by_id
            }
            for artist in find_matching_artists(
                list(artists_by_id.values()),
                candidate.title,
                candidate.artist_text,
                candidate.category,
            ):
                matched_by_pk.setdefault(artist.pk, artist)

            _, created = upsert_event(
                source=source,
                title=candidate.title,
                artist_text=candidate.artist_text,
                venue=candidate.venue,
                event_date=parsed_date,
                time_str=candidate.time_str,
                event_url=validated_url,
                category=candidate.category,
                matched_artists=list(matched_by_pk.values()),
            )
            if created:
                new_events_count += 1

        events_found = result.total_items_found if result.total_items_found > 0 else valid_events_count
        critical_warnings: list[str] = []
        all_warnings = list(result.warnings)

        if collector_watchdog_drop_check:
            if events_found == 0 and source.last_event_count > 0:
                critical_warnings.append(
                    f"0 événement détecté alors que {source.last_event_count} "
                    "avaient été trouvés précédemment."
                )
            elif (
                source.last_event_count >= 5
                and events_found < (source.last_event_count * 0.3)
            ):
                drop_pct = round((1 - (events_found / source.last_event_count)) * 100)
                critical_warnings.append(
                    f"Chute brutale de {drop_pct} % des événements "
                    f"({events_found} vs {source.last_event_count} précédemment)."
                )

        hash_changed = bool(result.content_hash and result.content_hash != source.last_content_hash)
        if result.content_hash:
            source.last_content_hash = result.content_hash
        if hash_changed or (source.last_changed_at is None and events_found > 0):
            source.last_changed_at = now
        elif (
            collector_watchdog_drop_check
            and source.last_changed_at is not None
            and source.last_changed_at < stale_cutoff
        ):
            critical_warnings.append(
                f"Contenu inchangé depuis plus de {STALE_DAYS} jours "
                f"(dernier changement : {source.last_changed_at:%Y-%m-%d})."
            )

        # Preserve previous non-zero baseline if an anomalous 0-event scrape occurred
        if events_found > 0 or source.last_event_count == 0:
            source.last_event_count = events_found

        all_warnings.extend(critical_warnings)
        log_status = ScrapeLog.Status.WARNING if all_warnings else ScrapeLog.Status.OK

        if not critical_warnings:
            source.consecutive_errors = 0
            source.last_watchdog_alert_at = None

        source.save(
            update_fields=[
                "last_content_hash",
                "last_event_count",
                "last_changed_at",
                "consecutive_errors",
                "last_watchdog_alert_at",
            ]
        )

        ScrapeLog.objects.create(
            source=source,
            status=log_status,
            events_found=events_found,
            new_events=new_events_count,
            prompt_tokens=result.usage.prompt_tokens,
            output_tokens=result.usage.output_tokens,
            thoughts_tokens=result.usage.thoughts_tokens,
            message="\n".join(all_warnings) if all_warnings else result.message,
        )

        if critical_warnings and _should_alert_watchdog(source, now):
            watchdog_issues.append(
                WatchdogIssue(
                    source=source,
                    severity=ScrapeLog.Status.WARNING,
                    message=" | ".join(critical_warnings),
                )
            )

    def _send_notifications(
        self,
        *,
        now: datetime.datetime,
        today: datetime.date,
        dry_run: bool,
        local_digest: bool,
        watchdog_issues: list[WatchdogIssue],
    ) -> None:
        # 1. Artist concert alerts
        unnotified_events = list(
            Event.objects.filter(
                date__gte=today,
                notified_at__isnull=True,
                matched_artists__active=True,
            )
            .select_related("source")
            .prefetch_related("matched_artists")
            .distinct()
            .order_by("date", "time_str", "title")
        )
        if unnotified_events and send_artist_alerts(unnotified_events, dry_run=dry_run):
            Event.objects.filter(pk__in=[e.pk for e in unnotified_events]).update(notified_at=now)

        # 2. Watchdog alerts (with 7-day anti-spam cooldown)
        if watchdog_issues and send_watchdog_alert(watchdog_issues, dry_run=dry_run):
            alerted_source_ids = [issue.source.pk for issue in watchdog_issues]
            Source.objects.filter(pk__in=alerted_source_ids).update(last_watchdog_alert_at=now)

        # 3. Optional local musical digest (--local-digest)
        if local_digest:
            digest_events = list(
                Event.objects.filter(
                    date__gte=today,
                    source__browseable=True,
                    category__in=[Event.Category.JAZZ_GROOVE, Event.Category.AUTRE_MUSIQUE],
                    digest_sent_at__isnull=True,
                )
                .select_related("source")
                .order_by("date", "time_str", "title")
            )
            if digest_events and send_local_digest(digest_events, dry_run=dry_run):
                Event.objects.filter(pk__in=[e.pk for e in digest_events]).update(digest_sent_at=now)

    def _purge_old_logs(self, now: datetime.datetime) -> None:
        cutoff = now - datetime.timedelta(days=LOG_RETENTION_DAYS)
        deleted_count, _ = ScrapeLog.objects.filter(ran_at__lt=cutoff).delete()
        if deleted_count:
            logger.info("Purge maintenance : %d ScrapeLog(s) de plus de %d jours supprimé(s).", deleted_count, LOG_RETENTION_DAYS)
