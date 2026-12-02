"""Offline tests for HTTP guards, SSRF protection, secret redaction, and HTML->Markdown."""

from __future__ import annotations

import httpx
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from config.settings import validate_secret_key
from giggrep.services.http import (
    HTML_CONTENT_TYPES,
    MAX_RESPONSE_BYTES,
    HttpFetchError,
    SSRFBlockedError,
    chunk_markdown,
    fetch_url,
    html_to_markdown,
    redact_secrets,
    validate_public_url,
)


class HtmlToMarkdownTests(SimpleTestCase):
    def test_resolves_relative_urls_and_rejects_non_http_schemes(self) -> None:
        html = """
        <html>
          <head>
            <link rel="alternate" type="application/rss+xml" href="/fr/agenda/rss.xml">
            <style>body { color: red; }</style>
          </head>
          <body>
            <header><a href="/home">Nav Header</a></header>
            <nav><a href="/menu">Menu</a></nav>
            <main>
              <h1>Programmation</h1>
              <script>alert('xss')</script>
              <a href="/concert/snarky-puppy">Snarky Puppy</a>
              <a href="javascript:alert(1)">Bad JS Link</a>
              <a href="mailto:test@example.com">Mail Link</a>
              <svg><circle cx="10" cy="10" r="5"/></svg>
            </main>
            <footer><a href="/legal">Mentions</a></footer>
          </body>
        </html>
        """
        result = html_to_markdown(html, "https://venue.example.org/programmation")

        self.assertEqual(result.rss_url, "https://venue.example.org/fr/agenda/rss.xml")
        self.assertIn("https://venue.example.org/concert/snarky-puppy", result.valid_urls)
        self.assertEqual(len(result.valid_urls), 1)
        self.assertIn("[Snarky Puppy](https://venue.example.org/concert/snarky-puppy)", result.markdown)
        self.assertNotIn("javascript:", result.markdown)
        self.assertNotIn("alert(", result.markdown)
        self.assertNotIn("Nav Header", result.markdown)
        self.assertNotIn("Mentions", result.markdown)

    def test_selects_largest_main_when_multiple_main_tags_exist(self) -> None:
        html = """
        <html><body>
          <main><p>Inscription newsletter</p></main>
          <main>
            <h1>Programmation Bataclan</h1>
            <a href="/evenement/snarky-puppy">Snarky Puppy — 12 décembre 2026 à 20h00</a>
          </main>
        </body></html>
        """
        result = html_to_markdown(html, "https://www.bataclan.fr/programmation/")
        self.assertIn("Snarky Puppy", result.markdown)
        self.assertIn("https://www.bataclan.fr/evenement/snarky-puppy", result.valid_urls)

    def test_detects_pagination_next_page_before_stripping_nav(self) -> None:
        html_pleyel = """
        <html><body>
          <main><h1>Concerts</h1><a href="/evenement/a">Concert A</a></main>
          <nav class="pagination">
            <a href="/concerts-spectacles/?paged=2">Page suivante</a>
          </nav>
        </body></html>
        """
        res1 = html_to_markdown(html_pleyel, "https://www.sallepleyel.com/concerts-spectacles/")
        self.assertEqual(
            res1.next_page_url,
            "https://www.sallepleyel.com/concerts-spectacles/?paged=2",
        )

        html_rel_next = """
        <html><body>
          <main><h1>Trianon</h1></main>
          <nav><a rel="next" href="/fr/programmation/page/2/">2</a></nav>
        </body></html>
        """
        res2 = html_to_markdown(html_rel_next, "https://www.letrianon.fr/fr/programmation/")
        self.assertEqual(
            res2.next_page_url,
            "https://www.letrianon.fr/fr/programmation/page/2/",
        )


class HttpGuardsTests(SimpleTestCase):
    def test_rejects_invalid_content_type(self) -> None:
        transport = httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                headers={"Content-Type": "application/pdf"},
                content=b"%PDF-1.4",
            )
        )
        with httpx.Client(transport=transport) as client:
            with self.assertRaises(HttpFetchError) as ctx:
                fetch_url(
                    "https://venue.example.org/agenda",
                    allowed_content_types=HTML_CONTENT_TYPES,
                    client=client,
                    retry_base_delay=0,
                )
        self.assertIn("Content-Type invalide", str(ctx.exception))

    def test_rejects_response_exceeding_5mb(self) -> None:
        oversized = b"a" * (MAX_RESPONSE_BYTES + 1024)
        transport = httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                content=oversized,
            )
        )
        with httpx.Client(transport=transport) as client:
            with self.assertRaises(HttpFetchError) as ctx:
                fetch_url(
                    "https://venue.example.org/huge",
                    allowed_content_types=HTML_CONTENT_TYPES,
                    client=client,
                    retry_base_delay=0,
                )
        self.assertIn("5242880", str(ctx.exception))

    def test_ssrf_blocks_loopback_and_private_ips(self) -> None:
        forbidden = [
            "http://localhost/admin",
            "http://127.0.0.1:8085/healthz",
            "http://10.0.0.1/internal",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/",
            "file:///etc/passwd",
        ]
        for bad_url in forbidden:
            with self.subTest(url=bad_url):
                with self.assertRaises(SSRFBlockedError):
                    validate_public_url(bad_url, resolve_dns=False)

    def test_ssrf_blocks_redirect_to_loopback(self) -> None:
        transport = httpx.MockTransport(
            lambda request: httpx.Response(
                302,
                headers={"Location": "http://127.0.0.1:8085/healthz"},
            )
        )
        with httpx.Client(transport=transport) as client:
            with self.assertRaises(SSRFBlockedError):
                fetch_url(
                    "https://venue.example.org/redirect",
                    allowed_content_types=HTML_CONTENT_TYPES,
                    client=client,
                    retry_base_delay=0,
                )

    def test_redacts_apikey_in_errors_and_strings(self) -> None:
        secret = "SUPER_SECRET_TM_KEY_999"
        redacted = redact_secrets(
            f"HTTP 401 pour https://app.ticketmaster.com/discovery/v2/events.json?apikey={secret}&city=Paris"
        )
        self.assertNotIn(secret, redacted)
        self.assertIn("apikey=***REDACTED***", redacted)

        transport = httpx.MockTransport(
            lambda request: httpx.Response(403, text="Forbidden")
        )
        with httpx.Client(transport=transport) as client:
            with self.assertRaises(HttpFetchError) as ctx:
                fetch_url(
                    "https://app.ticketmaster.com/discovery/v2/events.json",
                    allowed_content_types=("application/json",),
                    params={"apikey": secret, "keyword": "Vulfpeck"},
                    client=client,
                    retry_base_delay=0,
                )
        self.assertNotIn(secret, str(ctx.exception))
        self.assertIn("apikey=***REDACTED***", str(ctx.exception))

    def test_chunk_markdown_respects_max_chunks_cap(self) -> None:
        paragraph = "Ligne de concert " * 50  # ~850 chars
        huge_markdown = "\n\n".join(paragraph for _ in range(30))
        chunks, truncated = chunk_markdown(huge_markdown, max_chunk_chars=2000, max_chunks=5)
        self.assertEqual(len(chunks), 5)
        self.assertTrue(truncated)


class SecretKeyValidationTests(SimpleTestCase):
    def test_production_rejects_placeholder_and_short_secret_key(self) -> None:
        for bad in ("", "short", "build-placeholder", "test-only"):
            with self.assertRaises(ImproperlyConfigured):
                validate_secret_key(bad, debug=False, allow_placeholder=False)

    def test_production_accepts_strong_key(self) -> None:
        strong = "a" * 40
        self.assertEqual(validate_secret_key(strong, debug=False), strong)
