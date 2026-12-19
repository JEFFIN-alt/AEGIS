from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from aegis.appdata import get_app_data_dir
from aegis.github import (
    GitHubClient,
    GitHubClientError,
    GitHubRateLimited,
    GitHubTimeout,
)
from aegis.monitor_store import MonitorStore
from aegis.monitors import load_monitors


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def bounded_title(value: object, limit: int = 200) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def normalize_items(event_type: str, data: list[dict]) -> list[dict]:
    items = []
    for item in data:
        if event_type == "issues" and "pull_request" in item:
            continue
        normalized = {
            "id": int(item.get("id", 0)),
            "number": int(item.get("number", 0)) if item.get("number") is not None else None,
            "title": bounded_title(item.get("title") or item.get("name")),
            "url": str(item.get("html_url", ""))[:500],
            "timestamp": item.get("created_at") or item.get("published_at"),
        }
        if event_type == "issues":
            normalized["state"] = item.get("state")
        else:
            normalized["tag_name"] = bounded_title(item.get("tag_name"), 100)
            normalized["draft"] = bool(item.get("draft"))
            normalized["prerelease"] = bool(item.get("prerelease"))
        items.append(normalized)
    return items


def write_digest(monitor_id: str, repo: str, event_type: str,
                 items: list[dict], stamp: str) -> Path:
    base = get_app_data_dir() / "monitors" / monitor_id / stamp
    base.mkdir(parents=True, exist_ok=True)
    text_lines = [
        "AEGIS GitHub Monitor Digest",
        f"Monitor: {monitor_id}",
        f"Repository: {repo}",
        f"Event: {event_type}",
        f"Generated UTC: {stamp}",
        f"New items: {len(items)}",
        "Metadata only; no repository modification.",
        "",
    ]
    for item in items:
        text_lines.append(
            f"- [{item.get('number')}] {item.get('title')} "
            f"{item.get('url')} (id={item.get('id')}, {item.get('timestamp')})"
        )
    text = "\n".join(text_lines) + "\n"
    manifest = {
        "monitor_id": monitor_id,
        "repo": repo,
        "event_type": event_type,
        "generated_at": stamp,
        "count": len(items),
        "items": items,
        "metadata_only": True,
    }
    js = json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False)
    txt_path = base / "digest.txt"
    json_path = base / "digest.json"
    txt_temp = base / f".digest.txt.{uuid.uuid4().hex}.tmp"
    json_temp = base / f".digest.json.{uuid.uuid4().hex}.tmp"
    txt_temp.write_bytes(text.encode("utf-8"))
    json_temp.write_bytes(js.encode("utf-8"))
    os.replace(txt_temp, txt_path)
    os.replace(json_temp, json_path)
    return base


def digest_content(monitor_id: str, repo: str, event_type: str,
                   items: list[dict], stamp: str) -> tuple[str, str]:
    text_lines = [
        "AEGIS GitHub Monitor Digest",
        f"Monitor: {monitor_id}",
        f"Repository: {repo}",
        f"Event: {event_type}",
        f"Generated UTC: {stamp}",
        f"New items: {len(items)}",
        "Metadata only; no repository modification.",
        "",
    ]
    for item in items:
        text_lines.append(
            f"- [{item.get('number')}] {item.get('title')} "
            f"{item.get('url')} (id={item.get('id')}, {item.get('timestamp')})"
        )
    text = "\n".join(text_lines) + "\n"
    manifest = {
        "monitor_id": monitor_id, "repo": repo, "event_type": event_type,
        "generated_at": stamp, "count": len(items), "items": items,
        "metadata_only": True,
    }
    return text, json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False)


def reconcile_pending(store: MonitorStore, monitor_id: str, event_type: str) -> bool:
    pending = store.get_pending(monitor_id, event_type)
    if not pending:
        return True
    base = Path(pending["digest_path"])
    txt_path = base / "digest.txt"
    json_path = base / "digest.json"
    if not txt_path.is_file() or not json_path.is_file():
        items = json.loads(pending["items_json"])
        text, js = digest_content(monitor_id, pending["repo"], event_type,
                                  items, pending["stamp"])
        base.mkdir(parents=True, exist_ok=True)
        txt_temp = base / f".digest.txt.{uuid.uuid4().hex}.tmp"
        json_temp = base / f".digest.json.{uuid.uuid4().hex}.tmp"
        txt_temp.write_bytes(text.encode("utf-8"))
        json_temp.write_bytes(js.encode("utf-8"))
        os.replace(txt_temp, txt_path)
        os.replace(json_temp, json_path)
    if hashlib.sha256(txt_path.read_bytes()).hexdigest() != pending["txt_sha256"]:
        return False
    if hashlib.sha256(json_path.read_bytes()).hexdigest() != pending["json_sha256"]:
        return False
    if store.get(monitor_id, event_type) is None:
        store.update(monitor_id, pending["repo"], event_type)
    store.finalize_pending(monitor_id, event_type,
                           datetime.now(timezone.utc).isoformat())
    return True


def run_once(client: GitHubClient, store: MonitorStore,
             monitor, event_type: str) -> dict:
    if not reconcile_pending(store, monitor.id, event_type):
        return {"monitor": monitor.id, "event": event_type,
                "status": "error", "error": "pending digest mismatch"}
    state = store.get(monitor.id, event_type)
    etag = state.get("last_etag") if state else None
    modified = state.get("last_modified") if state else None
    owner, repo_name = monitor.repo.split("/", 1)
    now = datetime.now(timezone.utc).isoformat()
    try:
        response = (
            client.issues(owner, repo_name, etag, modified)
            if event_type == "issues"
            else client.releases(owner, repo_name, etag, modified)
        )
    except GitHubRateLimited as exc:
        store.update(monitor.id, monitor.repo, event_type,
                     last_run_at=now, last_status="rate_limited",
                     last_error=str(exc)[:200])
        return {"monitor": monitor.id, "event": event_type, "status": "rate_limited"}
    except (GitHubTimeout, GitHubClientError) as exc:
        store.update(monitor.id, monitor.repo, event_type,
                     last_run_at=now, last_status="error",
                     last_error=str(exc)[:200])
        return {"monitor": monitor.id, "event": event_type, "status": "error",
                "error": str(exc)}
    if response.status == 304:
        store.update(monitor.id, monitor.repo, event_type,
                     last_run_at=now, last_status="unchanged")
        return {"monitor": monitor.id, "event": event_type, "status": "unchanged"}

    items = normalize_items(event_type, response.data)
    last_seen = state.get("last_seen_id") if state else None
    if last_seen is None:
        max_id = max((item["id"] for item in items), default=0)
        store.update(
            monitor.id, monitor.repo, event_type,
            last_seen_id=max_id,
            last_etag=response.headers.get("etag"),
            last_modified=response.headers.get("last-modified"),
            last_run_at=now,
            last_status="baseline",
        )
        return {"monitor": monitor.id, "event": event_type, "status": "baseline",
                "count": len(items)}
    new_items = [item for item in items if item["id"] > int(last_seen)]
    if not new_items:
        store.update(
            monitor.id, monitor.repo, event_type,
            last_etag=response.headers.get("etag"),
            last_modified=response.headers.get("last-modified"),
            last_run_at=now,
            last_status="unchanged",
        )
        return {"monitor": monitor.id, "event": event_type, "status": "unchanged"}
    max_id = max(item["id"] for item in new_items)
    stamp = utc_stamp()
    base = get_app_data_dir() / "monitors" / monitor.id / stamp
    text, js = digest_content(monitor.id, monitor.repo, event_type, new_items, stamp)
    store.create_pending(
        monitor.id, monitor.repo, event_type, stamp, max_id,
        json.dumps(new_items, sort_keys=True),
        hashlib.sha256(text.encode("utf-8")).hexdigest(),
        hashlib.sha256(js.encode("utf-8")).hexdigest(),
        str(base),
        response.headers.get("etag"),
        response.headers.get("last-modified"),
    )
    if not reconcile_pending(store, monitor.id, event_type):
        return {"monitor": monitor.id, "event": event_type,
                "status": "error", "error": "digest verification failed"}
    return {"monitor": monitor.id, "event": event_type, "status": "digest",
            "count": len(new_items)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--monitor")
    args = parser.parse_args(argv)
    try:
        monitors = load_monitors()
    except ValueError as exc:
        print(f"config error: {exc}")
        return 2
    if not monitors:
        print("no monitors configured")
        return 0
    store = MonitorStore(get_app_data_dir() / "monitors.sqlite3")
    client = GitHubClient()
    try:
        fatal = False
        for monitor in monitors:
            if not monitor.enabled or (args.monitor and args.monitor != monitor.id):
                continue
            for event in monitor.events:
                try:
                    result = run_once(client, store, monitor, event)
                    print(f"{monitor.id} {event}: {result['status']}")
                except Exception as exc:
                    print(f"{monitor.id} {event}: error")
        return 1 if fatal else 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
