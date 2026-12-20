from __future__ import annotations

import json
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from aegis.gateway.base import GatewayUnavailable
from aegis.gateway.default import get_default_router
from aegis.research import canonical_https_url, fetch_public_page
from aegis.research_store import canonical_source_db_path, open_source_db


MAX_URLS = 5


def store_path(workspace_id: str) -> Path:
    return canonical_source_db_path(workspace_id, create_dir=True)


def multi_report(workspace_id: str, urls: list[str], quote: str | None = None,
                 model_summary: bool = False) -> dict:
    if not isinstance(urls, list) or not 1 <= len(urls) <= MAX_URLS:
        raise ValueError("Provide 1-5 explicit URLs")
    sources = []
    failures = []
    _db, connection = open_source_db(workspace_id=workspace_id, create=True)
    assert connection is not None
    with closing(connection):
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
    if not sources:
        return {
            "status": "failed",
            "sources": [],
            "failures": failures,
            "error": "No supplied URLs produced a successful source; no report was created",
            "model_summary": "Model summary unavailable: no successful sources",
            "model_used": False,
            "providers": [],
            "warning": "No source evidence is available for a report.",
        }

    summary = "not requested"
    model_used = False
    providers = []
    if model_summary:
        payload = json.dumps([
            {
                "source_id": item["source_id"],
                "url": item["url"],
                "title": item["title"],
                "verified_excerpts": item["verified_excerpts"],
            }
            for item in sources
        ], sort_keys=True, ensure_ascii=False)[:4000]
        try:
            router = get_default_router()
            try:
                decision, provider = router.call(
                    "Summarize only these explicitly fetched public research sources. "
                    "Return exactly JSON {\"summary\":\"...\"}; do not invent facts.\n"
                    + payload,
                    schema={
                        "type": "object",
                        "required": ["summary"],
                        "properties": {"summary": {"type": "string", "maxLength": 1500}},
                        "additionalProperties": False,
                    },
                    data_class="public",
                )
            finally:
                owned = getattr(router, "_owned_store", None)
                if owned is not None:
                    owned.close()
            value = decision.get("summary") if isinstance(decision, dict) else None
            if (
                isinstance(decision, dict)
                and set(decision) == {"summary"}
                and isinstance(value, str)
                and value.strip()
                and value.isprintable()
                and len(value) <= 1500
            ):
                summary = "MODEL-GENERATED SUMMARY (UNVERIFIED): " + value
                model_used = True
                providers = [provider.id]
            else:
                summary = "Model summary unavailable: invalid model response"
        except GatewayUnavailable:
            summary = "Model summary unavailable: no eligible gateway provider"
        except Exception as exc:
            summary = f"Model summary unavailable: {type(exc).__name__}"
    return {
        "status": "partial" if failures else "complete",
        "sources": sources,
        "failures": failures,
        "model_summary": summary,
        "model_used": model_used,
        "providers": providers,
        "warning": "Verified text provenance only; claims require independent review.",
    }
