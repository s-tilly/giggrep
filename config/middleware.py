"""Security middleware for GigGrep."""

from collections.abc import Callable

from django.conf import settings
from django.http import HttpRequest, HttpResponse

CSP_POLICY = "default-src 'self'; script-src 'self'; frame-ancestors 'none'"


class ContentSecurityPolicyMiddleware:
    """Apply a strict CSP (self-hosted assets only, no inline scripts) outside Django Admin."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        admin_prefix = "/" + settings.ADMIN_URL.lstrip("/")
        if not request.path.startswith(admin_prefix):
            response.setdefault("Content-Security-Policy", CSP_POLICY)
        return response
