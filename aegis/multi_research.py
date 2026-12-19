from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from aegis.appdata import get_app_data_dir
from aegis.research import canonical_https_url, fetch_public_page


MAX_URLS = 5


def store_path(workspace_id: str) -> Path:
    path = get_app_data_dir() / "workspaces" / workspace_id
    path.mkdir(parents=True, exist_ok=True)
    return path / "research.sqlite3"


def multi_report(workspace_id: str, urls: list[str], quote: str | None = None,
                 model_summary: bool = False) -> dict:
    if not isinstance(urls, list) or not 1 <= len(urls) <= MAX_URLS:
        raise ValueError("Provide 1-5 explicit URLs")
    sources = []
    failures = []
    db = store_path(workspace_id)
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("""
        CREATE TABLE IF NOT EXISTS sources (
          id TEXT PRIMARY KEY,url TEXT,title TEXT,fetched_at TEXT,
          sha256 TEXT,text TEXT
        )""")
        for raw_url in urls:
            try:
                canonical, _host, _target = canonical_https_url(raw_url)
                page = fetch_public_page(canonical)
                source_id = "src_" + uuid4().hex
                fetched_at = datetime.now(timezone.utc).isoformat()
                connection.execute(
                    "INSERT INTO sources VALUES (?,?,?,?,?,?)",
                    (source_id, page.url, page.title, fetched_at,
                     page.text_sha256, page.text),
                )
                quote_found = bool(quote and " ".join(quote.split()).casefold()
                                   in " ".join(page.text.split()).casefold())
                sources.append({
                    "source_id": source_id, "url": page.url, "title": page.title,
                    "fetched_at": fetched_at, "text_sha256": page.text_sha256,
                    "verified_excerpts": [quote] if quote and quote_found else [],
                })
            except Exception as exc:
                failures.append({"url": raw_url, "error": type(exc).__name__})
        connection.commit()
    return {
        "status": "partial" if failures else "complete",
        "sources": sources,
        "failures": failures,
        "model_summary": "not requested" if not model_summary
                          else "Model summary unavailable: integration pending",
        "warning": "Verified text provenance only; claims require independent review.",
    }
