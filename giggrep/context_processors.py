"""Template context processors for GigGrep."""

from django.conf import settings
from django.http import HttpRequest


def app_settings(request: HttpRequest) -> dict[str, str]:
    return {
        "ADMIN_URL": "/" + settings.ADMIN_URL.lstrip("/"),
    }
