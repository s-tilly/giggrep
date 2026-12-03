"""HTTP fetching, SSRF protection, secret redaction, and HTML-to-Markdown conversion."""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from django.conf import settings
from markdownify import markdownify

logger = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 5 * 1024 * 1024  # 5 MB
HTTP_TIMEOUT_SECONDS = 30.0
MAX_REDIRECTS = 5
MAX_RETRIES = 3
DEFAULT_CHUNK_CHARS = 30_000

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

HTML_CONTENT_TYPES = ("text/html", "application/xhtml+xml")
FEED_CONTENT_TYPES = (
    "application/rss+xml",
    "application/atom+xml",
    "application/xml",
    "text/xml",
    "text/html",
    "application/xhtml+xml",
)
JSON_CONTENT_TYPES = ("application/json",)

_SECRET_QUERY_RE = re.compile(
    r"((?:[?&\s]|^)(?:apikey|api_key|key|token|access_token|password)=)([^&\s'\"]+)",
    re.IGNORECASE,
)
_SECRET_HEADER_RE = re.compile(
    r"((?:authorization|x-goog-api-key)\s*[:=]\s*(?:bearer\s+)?)([^\s'\",;]+)",
    re.IGNORECASE,
)
_STRIP_TAGS = ("script", "style", "nav", "footer", "header", "svg")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


class HttpFetchError(Exception):
    """Raised when an HTTP fetch fails or violates safety constraints."""


class SSRFBlockedError(HttpFetchError):
    """Raised when a URL targets a private, loopback, or otherwise forbidden host."""


@dataclass(frozen=True)
class FetchResult:
    url: str
    content_type: str
    content: bytes
    text: str


@dataclass(frozen=True)
class HtmlConversionResult:
    markdown: str
    valid_urls: set[str]
    rss_url: str | None
    next_page_url: str | None = None


def redact_secrets(text: str) -> str:
    """Mask sensitive query parameters (e.g. Ticketmaster apikey) and auth headers."""
    cleaned = _SECRET_QUERY_RE.sub(r"\1***REDACTED***", text)
    cleaned = _SECRET_HEADER_RE.sub(r"\1***REDACTED***", cleaned)
    return cleaned


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def is_http_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def validate_public_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate that a URL uses http(s) and does not point to private/loopback networks."""
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise SSRFBlockedError(f"Schéma d'URL interdit : {scheme or '(vide)'}")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise SSRFBlockedError("Hôte manquant dans l'URL.")

    if hostname == "localhost" or hostname.endswith(".localhost") or hostname.endswith(".local"):
        raise SSRFBlockedError(f"Hôte interne interdit : {hostname}")

    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if _is_forbidden_ip(ip_obj):
            raise SSRFBlockedError(f"Adresse IP privée/interne interdite : {hostname}")
        return url.strip()

    if resolve_dns:
        try:
            addr_infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
        except socket.gaierror:
            addr_infos = []
        for info in addr_infos:
            raw_ip = str(info[4][0]).split("%", 1)[0]
            try:
                resolved_ip = ipaddress.ip_address(raw_ip)
            except ValueError:
                continue
            if _is_forbidden_ip(resolved_ip):
                raise SSRFBlockedError(
                    f"Hôte résolu vers une IP privée/interne interdite : {hostname}"
                )

    return url.strip()


def _content_type_matches(content_type: str, allowed_types: tuple[str, ...]) -> bool:
    mime = content_type.split(";", 1)[0].strip().lower()
    return any(mime == allowed or mime.endswith(f"+{allowed.split('/')[-1]}") and allowed.endswith("/xml") for allowed in allowed_types)


def _fetch_once_with_redirects(
    client: httpx.Client,
    url: str,
    *,
    allowed_content_types: tuple[str, ...],
    params: dict[str, Any] | None = None,
) -> FetchResult:
    current_url = validate_public_url(url)
    current_params = params

    for _ in range(MAX_REDIRECTS + 1):
        with client.stream(
            "GET",
            current_url,
            params=current_params,
            follow_redirects=False,
        ) as response:
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise HttpFetchError("Redirection HTTP sans en-tête Location.")
                current_url = validate_public_url(urljoin(str(response.url), location))
                current_params = None
                continue

            if response.status_code == 429 or response.status_code >= 500:
                raise httpx.HTTPStatusError(
                    redact_secrets(f"HTTP {response.status_code} pour {response.url}"),
                    request=response.request,
                    response=response,
                )
            if response.status_code >= 400:
                raise HttpFetchError(
                    redact_secrets(f"Erreur HTTP {response.status_code} pour {response.url}")
                )

            content_type = response.headers.get("content-type", "")
            if not _content_type_matches(content_type, allowed_content_types):
                raise HttpFetchError(
                    f"Content-Type invalide : '{content_type}' "
                    f"(attendu : {', '.join(allowed_content_types)})"
                )

            content_length_hdr = response.headers.get("content-length")
            if content_length_hdr:
                try:
                    if int(content_length_hdr) > MAX_RESPONSE_BYTES:
                        raise HttpFetchError(
                            f"Réponse trop volumineuse ({content_length_hdr} octets > {MAX_RESPONSE_BYTES})."
                        )
                except ValueError:
                    pass

            chunks: list[bytes] = []
            total_bytes = 0
            for chunk in response.iter_bytes():
                total_bytes += len(chunk)
                if total_bytes > MAX_RESPONSE_BYTES:
                    raise HttpFetchError(
                        f"Réponse dépassant la limite de {MAX_RESPONSE_BYTES} octets."
                    )
                chunks.append(chunk)

            raw_bytes = b"".join(chunks)
            encoding = response.encoding or "utf-8"
            try:
                decoded = raw_bytes.decode(encoding, errors="replace")
            except LookupError:
                decoded = raw_bytes.decode("utf-8", errors="replace")

            return FetchResult(
                url=redact_secrets(str(response.url)),
                content_type=content_type,
                content=raw_bytes,
                text=decoded,
            )

    raise HttpFetchError(f"Trop de redirections (>{MAX_REDIRECTS}).")


def fetch_url(
    url: str,
    *,
    allowed_content_types: tuple[str, ...],
    params: dict[str, Any] | None = None,
    client: httpx.Client | None = None,
    retry_base_delay: float = 1.0,
) -> FetchResult:
    """Fetch a public HTTP(S) URL with SSRF protection, Content-Type/size guards, and retries."""
    owns_client = client is None
    http_client = client or httpx.Client(
        headers={"User-Agent": DEFAULT_USER_AGENT},
        timeout=HTTP_TIMEOUT_SECONDS,
        follow_redirects=False,
    )

    try:
        last_error: Exception | None = None
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                return _fetch_once_with_redirects(
                    http_client,
                    url,
                    allowed_content_types=allowed_content_types,
                    params=params,
                )
            except (SSRFBlockedError, HttpFetchError):
                raise
            except (httpx.HTTPStatusError, httpx.TransportError) as exc:
                last_error = exc
                if attempt < MAX_RETRIES:
                    delay = retry_base_delay * (2 ** (attempt - 1))
                    logger.warning(
                        "Échec HTTP transitoire (essai %s/%s) : %s",
                        attempt,
                        MAX_RETRIES,
                        redact_secrets(str(exc)),
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                raise HttpFetchError(redact_secrets(str(exc))) from exc

        raise HttpFetchError(redact_secrets(str(last_error or "Erreur HTTP inconnue")))
    finally:
        if owns_client:
            http_client.close()


def _detect_next_page_url(soup: BeautifulSoup, base_url: str) -> str | None:
    """Detect pagination next-page URL before <nav> elements are stripped."""
    for tag in soup.find_all(["link", "a"], href=True):
        rels = [str(r).lower() for r in (tag.get("rel") or [])]
        if "next" in rels:
            candidate = urljoin(base_url, str(tag["href"]).strip())
            if is_http_url(candidate) and candidate != base_url:
                return candidate

    for anchor in soup.find_all("a", href=True):
        label = " ".join(
            [
                anchor.get_text(" ", strip=True),
                str(anchor.get("aria-label") or ""),
                str(anchor.get("title") or ""),
            ]
        ).lower()
        if any(phrase in label for phrase in ("page suivante", "next page")):
            candidate = urljoin(base_url, str(anchor["href"]).strip())
            if is_http_url(candidate) and candidate != base_url:
                return candidate
    return None


def html_to_markdown(html: str, base_url: str) -> HtmlConversionResult:
    """Clean HTML, resolve relative links to absolute http(s) URLs, and convert to Markdown."""
    soup = BeautifulSoup(html, "html.parser")

    # Detect native RSS/Atom alternate link and pagination next-page link before stripping head/nav
    rss_url: str | None = None
    for link_tag in soup.find_all("link"):
        rel = [r.lower() for r in (link_tag.get("rel") or [])]
        link_type = str(link_tag.get("type") or "").lower()
        href = str(link_tag.get("href") or "").strip()
        if (
            "alternate" in rel
            and href
            and any(t in link_type for t in ("application/rss+xml", "application/atom+xml"))
        ):
            candidate = urljoin(base_url, href)
            if is_http_url(candidate):
                rss_url = candidate
                break

    next_page_url = _detect_next_page_url(soup, base_url)

    mains = soup.find_all("main")
    if mains:
        container = max(mains, key=lambda tag: len(tag.get_text(" ", strip=True)))
    else:
        container = soup.find("body") or soup

    for tag in container.find_all(_STRIP_TAGS):
        tag.decompose()

    valid_urls: set[str] = set()
    for anchor in container.find_all("a"):
        raw_href = anchor.get("href")
        if not raw_href:
            continue
        href_str = str(raw_href).strip()
        if not href_str or href_str.startswith("#"):
            del anchor["href"]
            continue
        absolute_url = urljoin(base_url, href_str)
        if is_http_url(absolute_url):
            anchor["href"] = absolute_url
            valid_urls.add(absolute_url)
        else:
            del anchor["href"]

    raw_markdown = markdownify(
        str(container),
        heading_style="ATX",
        strip=["img", "picture", "source", "iframe", "form", "input", "button"],
    )
    cleaned_lines = [line.rstrip() for line in raw_markdown.splitlines()]
    markdown = _MULTI_NEWLINE_RE.sub("\n\n", "\n".join(cleaned_lines)).strip()

    return HtmlConversionResult(
        markdown=markdown,
        valid_urls=valid_urls,
        rss_url=rss_url,
        next_page_url=next_page_url,
    )


def chunk_markdown(
    markdown: str,
    *,
    max_chunk_chars: int = DEFAULT_CHUNK_CHARS,
    max_chunks: int | None = None,
) -> tuple[list[str], bool]:
    """Split Markdown cleanly by paragraphs/lines with a strict chunk cap."""
    limit = settings.MAX_CHUNKS_PER_SOURCE if max_chunks is None else max_chunks
    if not markdown:
        return [], False

    if len(markdown) <= max_chunk_chars:
        return [markdown], False

    paragraphs = markdown.split("\n\n")
    chunks: list[str] = []
    current_parts: list[str] = []
    current_len = 0
    truncated = False

    def flush() -> None:
        nonlocal current_parts, current_len
        if current_parts:
            chunks.append("\n\n".join(current_parts))
            current_parts = []
            current_len = 0

    for para in paragraphs:
        pieces = [para] if len(para) <= max_chunk_chars else _split_long_paragraph(para, max_chunk_chars)
        for piece in pieces:
            added_len = len(piece) + (2 if current_parts else 0)
            if current_parts and current_len + added_len > max_chunk_chars:
                flush()
                if len(chunks) >= limit:
                    truncated = True
                    return chunks, truncated
            current_parts.append(piece)
            current_len += added_len

    flush()
    if len(chunks) > limit:
        return chunks[:limit], True
    return chunks, truncated


def _split_long_paragraph(paragraph: str, max_chars: int) -> list[str]:
    lines = paragraph.splitlines()
    parts: list[str] = []
    buf: list[str] = []
    buf_len = 0

    for line in lines:
        if len(line) > max_chars:
            if buf:
                parts.append("\n".join(buf))
                buf = []
                buf_len = 0
            for start in range(0, len(line), max_chars):
                parts.append(line[start : start + max_chars])
            continue

        added = len(line) + (1 if buf else 0)
        if buf and buf_len + added > max_chars:
            parts.append("\n".join(buf))
            buf = [line]
            buf_len = len(line)
        else:
            buf.append(line)
            buf_len += added

    if buf:
        parts.append("\n".join(buf))
    return parts
