"""AEGIS V0.3: bounded HTTPS retrieval, source provenance, and extractive evidence checks.

NOT an autonomous browser or semantic fact checker. Web text is untrusted input.
Do not put model-generated URLs into fetch_and_store without explicit user control.
"""
from __future__ import annotations

import hashlib
from contextlib import closing
from html.parser import HTMLParser
import http.client
import ipaddress
import re
import socket
import sqlite3
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from .guardian import Policy

MAX_URL_CHARS = 2048
MAX_DOWNLOAD_BYTES = 512_000
MAX_EXTRACTED_CHARS = 40_000
TIMEOUT_SECONDS = 10
_HOST_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class ResearchError(ValueError):
    """Unsafe request, unavailable page, or unrecognized source."""


def canonical_https_url(raw: str) -> tuple[str, str, str]:
    """Returns (canonical URL, ASCII hostname, request target).

    Only direct HTTPS to DNS hostnames on port 443 is allowed. Redirects,
    credentials, IP literals, non-default ports and local hostnames are denied.
    """
    if not isinstance(raw, str) or not 1 <= len(raw) <= MAX_URL_CHARS:
        raise ResearchError("URL must be 1-2048 characters")
    if raw != raw.strip() or any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise ResearchError("URL contains unsupported whitespace/control characters")
    try:
        parsed = urlsplit(raw)
        if parsed.scheme.lower() != "https" or not parsed.netloc:
            raise ResearchError("Only HTTPS URLs are accepted")
        if parsed.username is not None or parsed.password is not None:
            raise ResearchError("Embedded URL credentials are prohibited")
        if parsed.port not in (None, 443):
            raise ResearchError("Only the standard HTTPS port is allowed")
        hostname = parsed.hostname
        if not hostname:
            raise ResearchError("Missing hostname")
        hostname = hostname.encode("idna").decode("ascii").lower()
    except (ValueError, UnicodeError) as exc:
        raise ResearchError("Invalid URL") from exc
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise ResearchError("IP address URLs are prohibited")
    labels = hostname.split(".")
    if (len(labels) < 2 or len(hostname) > 253
            or any(not _HOST_LABEL.fullmatch(label) for label in labels)
            or labels[-1] in {"local", "localhost", "internal", "invalid", "test"}):
        raise ResearchError("Only valid public DNS hostnames are accepted")
    path = parsed.path or "/"
    target = path + ("?" + parsed.query if parsed.query else "")
    return urlunsplit(("https", hostname, path, parsed.query, "")), hostname, target


def _resolve_public_ip(hostname: str) -> str:
    """Check *every* returned address, then pin the address used by TCP.

    Prevents ordinary SSRF and DNS-rebinding between validation and connect.
    This is defense in depth, not a guarantee against every network environment.
    """
    try:
        answers = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ResearchError("Host DNS lookup failed") from exc
    ips = list(dict.fromkeys(item[4][0] for item in answers))
    if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
        raise ResearchError("Hostname resolves to an unsafe or non-public address")
    return ips[0]


class _PinnedHTTPS(http.client.HTTPSConnection):
    """TLS verifies original hostname while TCP connects to the checked IP."""
    def __init__(self, hostname: str, checked_ip: str):
        super().__init__(hostname, port=443, timeout=TIMEOUT_SECONDS,
                         context=ssl.create_default_context())
        self.checked_ip = checked_ip

    def connect(self):
        sock = socket.create_connection((self.checked_ip, 443), timeout=self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def _download(hostname: str, target: str, checked_ip: str) -> tuple[str, bytes]:
    conn = _PinnedHTTPS(hostname, checked_ip)
    try:
        conn.request("GET", target, headers={
            "Host": hostname,
            "User-Agent": "AEGIS-Research/0.3 (bounded retrieval; no crawling)",
            "Accept": "text/html, text/plain;q=0.9",
            "Accept-Encoding": "identity",
            "Connection": "close",
        })
        response = conn.getresponse()
        if response.status != 200:
            # Never follow redirects. The destination would require new checks.
            raise ResearchError(f"HTTP response {response.status}; redirects are not followed")
        encoding = (response.getheader("Content-Encoding") or "identity").lower()
        if encoding != "identity":
            raise ResearchError("Compressed responses are not supported")
        content_type = response.getheader("Content-Type") or ""
        mime = content_type.split(";", 1)[0].strip().lower()
        if mime not in ("text/html", "text/plain", "application/xhtml+xml"):
            raise ResearchError("Only HTML or plain text can be fetched")
        content_length = response.getheader("Content-Length")
        if content_length and content_length.isdigit() and int(content_length) > MAX_DOWNLOAD_BYTES:
            raise ResearchError("Page exceeds 512 KB download limit")
        body = response.read(MAX_DOWNLOAD_BYTES + 1)
        if len(body) > MAX_DOWNLOAD_BYTES:
            raise ResearchError("Page exceeds 512 KB download limit")
        return content_type, body
    except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
        raise ResearchError(f"HTTPS retrieval failed: {type(exc).__name__}") from exc
    finally:
        conn.close()


class _VisibleText(HTMLParser):
    _IGNORE = {"script", "style", "noscript", "svg", "template"}
    _SPACERS = {"p", "br", "div", "li", "tr", "td", "th", "section", "article", "h1", "h2", "h3", "h4"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.titles: list[str] = []
        self.ignored: list[str] = []
        self.in_title = False

    def handle_starttag(self, tag: str, attrs):
        if tag == "title":
            self.in_title = True
        if tag in self._IGNORE:
            self.ignored.append(tag)
        if not self.ignored and tag in self._SPACERS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str):
        if tag == "title":
            self.in_title = False
        if tag in self.ignored:
            # Ignore nested text until its enclosing ignored block closes.
            for i in range(len(self.ignored) - 1, -1, -1):
                if self.ignored[i] == tag:
                    del self.ignored[i:]
                    break
        if not self.ignored and tag in self._SPACERS:
            self.parts.append("\n")

    def handle_data(self, data: str):
        if self.in_title:
            self.titles.append(data)
        elif not self.ignored:
            self.parts.append(re.sub(r"\s+", " ", data))


def _normalize(text: str) -> str:
    # HTMLParser already decodes entities once. Plain text and quotes are literal.
    return " ".join(text.split())


@dataclass(frozen=True)
class FetchedPage:
    url: str
    title: str
    text: str
    text_sha256: str


def fetch_public_page(raw_url: str) -> FetchedPage:
    url, host, target = canonical_https_url(raw_url)
    checked_ip = _resolve_public_ip(host)
    content_type, body = _download(host, target, checked_ip)
    charset = "utf-8"
    match = re.search(r"charset\s*=\s*['\"]?([a-z0-9._-]+)", content_type, re.I)
    if match:
        charset = match.group(1)
    try:
        decoded = body.decode(charset, errors="replace")
    except LookupError:
        decoded = body.decode("utf-8", errors="replace")
    if content_type.lower().startswith("text/plain"):
        body_text, title = decoded, host
    else:
        extractor = _VisibleText()
        extractor.feed(decoded)
        body_text = " ".join(extractor.parts)
        title = _normalize(" ".join(extractor.titles)) or host
    # Retain paragraph boundaries so a label cannot absorb its next paragraph.
    text = "\n".join(filter(None, map(_normalize, body_text.splitlines())))
    if not text:
        raise ResearchError("No usable visible text extracted from page")
    text = text[:MAX_EXTRACTED_CHARS]
    return FetchedPage(url, title[:200], text,
                       hashlib.sha256(text.encode("utf-8")).hexdigest())


def _database(workspace: Path, *, workspace_id: str | None = None) -> Path:
    from .research_store import research_source_db

    return research_source_db(workspace, workspace_id=workspace_id, create_dir=False)


def fetch_and_store(
    raw_url: str,
    workspace: Path,
    *,
    workspace_id: str | None = None,
    source_id: str | None = None,
) -> dict:
    """User-invoked retrieval stored in the canonical app-data source DB."""
    from .research_store import open_source_db

    if source_id is not None and not re.fullmatch(r"src_[a-f0-9]{32}", source_id):
        raise ResearchError("Invalid source ID")
    canonical_url, _host, _target = canonical_https_url(raw_url)
    _path, existing_connection = open_source_db(
        workspace, workspace_id=workspace_id, create=False
    )
    if existing_connection is not None:
        with closing(existing_connection):
            row = existing_connection.execute(
                "SELECT id,url,title,fetched_at,sha256,text FROM sources WHERE id=?",
                (source_id,),
            ).fetchone() if source_id else None
        if row is not None:
            if row["url"] != canonical_url:
                raise ResearchError("Existing source ID is bound to a different URL")
            if hashlib.sha256(row["text"].encode("utf-8")).hexdigest() != row["sha256"]:
                raise ResearchError("Stored source text failed integrity check")
            return {
                "source_id": row["id"], "url": row["url"], "title": row["title"],
                "fetched_at": row["fetched_at"], "text_sha256": row["sha256"],
                "text_chars_stored": len(row["text"]), "preview": row["text"][:1800],
                "warning": "Retrieved content is untrusted; a stored URL does not prove claims.",
                "already_stored": True,
            }

    page = fetch_public_page(canonical_url)
    source_id = source_id or "src_" + uuid4().hex
    fetched_at = datetime.now(timezone.utc).isoformat()
    _path, connection = open_source_db(workspace, workspace_id=workspace_id, create=True)
    assert connection is not None
    with closing(connection), connection:
        connection.execute(
            """INSERT INTO sources (id, url, title, fetched_at, sha256, text)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (source_id, page.url, page.title, fetched_at, page.text_sha256, page.text),
        )
    return {"source_id": source_id, "url": page.url, "title": page.title,
            "fetched_at": fetched_at, "text_sha256": page.text_sha256,
            "text_chars_stored": len(page.text), "preview": page.text[:1800],
            "warning": "Retrieved content is untrusted; a stored URL does not prove claims.",
            "already_stored": False}


def read_source(
    workspace: Path,
    source_id: str,
    *,
    workspace_id: str | None = None,
) -> tuple[str, str, str]:
    """Return the stored URL, digest and full text after an integrity check."""
    from .research_store import open_source_db

    if not isinstance(source_id, str) or not re.fullmatch(r"src_[a-f0-9]{32}", source_id):
        raise ResearchError("Invalid source ID")
    _path, connection = open_source_db(workspace, workspace_id=workspace_id, create=False)
    if connection is None:
        raise ResearchError("No recorded research sources")
    with closing(connection):
        has_table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sources'"
        ).fetchone()
        if has_table is None:
            raise ResearchError("No recorded research sources")
        row = connection.execute(
            "SELECT url, sha256, text FROM sources WHERE id=?", (source_id,)
        ).fetchone()
    if row is None:
        raise ResearchError("Unknown source ID")
    url, stored_hash, text = row
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != stored_hash:
        raise ResearchError("Stored source text failed integrity check")
    return url, stored_hash, text


def verify_quote(
    workspace: Path,
    source_id: str,
    quote: str,
    *,
    workspace_id: str | None = None,
) -> dict:
    """Verify an extractive quote against server-stored content, NOT claim truth."""
    if not isinstance(quote, str) or not 12 <= len(quote) <= 1500:
        raise ResearchError("Quote must be 12-1500 characters")
    url, _, text = read_source(workspace, source_id, workspace_id=workspace_id)
    return {"source_id": source_id, "url": url,
            "quote_found": _normalize(quote).casefold() in _normalize(text).casefold(),
            "verification": "Exact normalized excerpt match only; not semantic fact verification"}
