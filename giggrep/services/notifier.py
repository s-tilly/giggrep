"""Email alert construction and delivery for GigGrep."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from django.conf import settings
from django.core.mail import send_mail

from giggrep.models import Event, Source
from giggrep.services.http import redact_secrets

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WatchdogIssue:
    source: Source
    severity: str
    message: str


def sanitize_email_subject(subject: str) -> str:
    """Remove CR/LF characters to prevent SMTP header injection or BadHeaderError."""
    return " ".join(subject.replace("\r", " ").replace("\n", " ").split())


def _get_recipients() -> list[str]:
    recipients = getattr(settings, "ALERT_EMAIL_TO", [])
    if isinstance(recipients, str):
        return [item.strip() for item in recipients.split(",") if item.strip()]
    return [item.strip() for item in recipients if item.strip()]


def _send_email(subject: str, body: str, *, dry_run: bool = False) -> bool:
    clean_subject = sanitize_email_subject(subject)
    recipients = _get_recipients()
    if not recipients:
        logger.warning("ALERT_EMAIL_TO vide : e-mail '%s' ignoré.", clean_subject)
        return False
    if dry_run:
        logger.info("[dry-run] E-mail non envoyé : %s -> %s", clean_subject, recipients)
        return False

    send_mail(
        subject=clean_subject,
        message=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=recipients,
        fail_silently=False,
    )
    logger.info("E-mail envoyé : %s (%d destinataire(s))", clean_subject, len(recipients))
    return True


def send_artist_alerts(events: Sequence[Event], *, dry_run: bool = False) -> bool:
    """Send a grouped email alert for newly matched concerts."""
    if not events:
        return False

    lines = ["Nouveaux concerts détectés pour vos artistes suivis :\n"]
    for event in events:
        artists_label = ", ".join(a.canonical_name for a in event.matched_artists.all())
        time_part = f" ({event.time_str})" if event.time_str else ""
        lines.append(
            f"- {event.date:%d/%m/%Y}{time_part} — {artists_label} : {event.title}\n"
            f"  Salle : {event.venue} ({event.source.name})\n"
            f"  Lien : {event.event_url}\n"
        )

    subject = f"[GigGrep] {len(events)} nouveau(x) concert(s) suivi(s)"
    return _send_email(subject, "\n".join(lines), dry_run=dry_run)


def send_watchdog_alert(issues: Sequence[WatchdogIssue], *, dry_run: bool = False) -> bool:
    """Send a separate technical report for Watchdog warnings and errors."""
    if not issues:
        return False

    lines = ["Rapport Watchdog GigGrep — anomalies détectées :\n"]
    for issue in issues:
        safe_msg = redact_secrets(issue.message)
        lines.append(
            f"- [{issue.severity.upper()}] {issue.source.name} "
            f"(erreurs consécutives : {issue.source.consecutive_errors})\n"
            f"  Détail : {safe_msg}\n"
            f"  URL : {issue.source.url}\n"
        )

    subject = f"[GigGrep Watchdog] {len(issues)} source(s) en anomalie"
    return _send_email(subject, "\n".join(lines), dry_run=dry_run)


def send_local_digest(events: Sequence[Event], *, dry_run: bool = False) -> bool:
    """Send a digest of newly discovered local concerts on browseable venues."""
    if not events:
        return False

    lines = ["Nouveaux concerts musique découverts dans vos salles locales :\n"]
    for event in events:
        time_part = f" ({event.time_str})" if event.time_str else ""
        lines.append(
            f"- {event.date:%d/%m/%Y}{time_part} — {event.artist_text or event.title} "
            f"[{event.get_category_display()}]\n"
            f"  Spectacle : {event.title} — {event.venue} ({event.source.name})\n"
            f"  Lien : {event.event_url}\n"
        )

    subject = f"[GigGrep Digest] {len(events)} nouveau(x) concert(s) locaux"
    return _send_email(subject, "\n".join(lines), dry_run=dry_run)


def send_test_email(recipient: str | None = None) -> tuple[bool, str]:
    """Send a diagnostic test email and return (ok, message) with redacted errors."""
    targets = [recipient.strip()] if (recipient and recipient.strip()) else _get_recipients()
    if not targets:
        return False, "Aucune adresse e-mail destinataire configurée (ALERT_EMAIL_TO vide)."

    subject = sanitize_email_subject("[GigGrep] E-mail de test")
    body = (
        "Ceci est un e-mail de test envoyé depuis GigGrep.\n\n"
        f"Expéditeur : {settings.DEFAULT_FROM_EMAIL}\n"
        f"Serveur SMTP : {settings.EMAIL_HOST or '(backend console)'}:{settings.EMAIL_PORT}\n"
        "Si vous recevez ce message, la configuration e-mail fonctionne correctement."
    )
    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=targets,
            fail_silently=False,
        )
    except Exception as exc:
        raw_err = str(exc)
        if settings.EMAIL_HOST_PASSWORD:
            raw_err = raw_err.replace(settings.EMAIL_HOST_PASSWORD, "***REDACTED***")
        safe_err = redact_secrets(raw_err)
        logger.error("Échec de l'envoi de l'e-mail de test : %s", safe_err)
        return False, f"Échec de l'envoi : {safe_err}"

    logger.info("E-mail de test envoyé vers %s", targets)
    return True, f"E-mail de test envoyé avec succès à {', '.join(targets)}."
