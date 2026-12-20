"""Canonical app-data storage for retrieved research sources."""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .appdata import get_app_data_dir
from .guardian import PermissionDenied, Policy
from .workspaces import list_workspaces, resolve_workspace


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    text TEXT NOT NULL
)
"""

_WORKSPACE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def validate_workspace_id(workspace_id: str) -> str:
    if not isinstance(workspace_id, str):
        raise ValueError("workspace_id must be a string")
    ws_id = workspace_id.strip()
    if not ws_id or ws_id in {".", ".."} or not _WORKSPACE_ID_RE.fullmatch(ws_id):
        raise ValueError("Invalid workspace_id")
    return ws_id


def resolve_workspace_id(
    workspace: Path | None = None,
    workspace_id: str | None = None,
) -> str:
    """Resolve a canonical workspace_id from an explicit id or workspace path.

    If workspace_id is supplied it is validated and returned directly.
    Otherwise, if workspace matches a configured workspace in workspaces.toml,
    that workspace id is returned. Unconfigured/ad-hoc paths map to "default".
    """
    if workspace_id is not None:
        return validate_workspace_id(workspace_id)
    if workspace is not None:
        try:
            target = workspace.resolve()
        except OSError:
            target = workspace
        try:
            for item in list_workspaces():
                ws_id = item.get("id")
                if not ws_id:
                    continue
                try:
                    if resolve_workspace(ws_id) == target:
                        return validate_workspace_id(ws_id)
                except (KeyError, ValueError, OSError):
                    continue
        except Exception:
            pass
    return "default"


def canonical_source_db_path(
    workspace_id: str = "default",
    *,
    create_dir: bool = False,
) -> Path:
    """Return <app_data>/workspaces/<workspace_id>/research_sources.sqlite3."""
    ws_id = validate_workspace_id(workspace_id)
    directory = get_app_data_dir() / "workspaces" / ws_id
    if create_dir:
        directory.mkdir(parents=True, exist_ok=True)
    return directory / "research_sources.sqlite3"


def research_source_db(
    workspace: Path | None = None,
    *,
    workspace_id: str | None = None,
    create_dir: bool = False,
) -> Path:
    """Return the canonical source DB path for a workspace path or id."""
    ws_id = resolve_workspace_id(workspace, workspace_id)
    return canonical_source_db_path(ws_id, create_dir=create_dir)


def _read_legacy_rows(legacy_path: Path) -> list[tuple]:
    uri = legacy_path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as legacy:
        has_table = legacy.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sources'"
        ).fetchone()
        if has_table is None:
            return []
        return legacy.execute(
            "SELECT id, url, title, fetched_at, sha256, text FROM sources"
        ).fetchall()


def migrate_legacy_sources(
    workspace: Path | None = None,
    *,
    workspace_id: str | None = None,
) -> int:
    """Idempotently migrate legacy source DB rows into the canonical store.

    Checks:
    - <workspace>/research_sources.sqlite3 (legacy single-source workspace DB)
    - <app_data>/workspaces/<workspace_id>/research.sqlite3 (legacy multi-source DB)

    Uses INSERT OR IGNORE so existing canonical rows are never overwritten.
    """
    ws_id = resolve_workspace_id(workspace, workspace_id)
    target = canonical_source_db_path(ws_id, create_dir=False)
    candidates: list[Path] = []

    if workspace is not None:
        raw_legacy = workspace / "research_sources.sqlite3"
        try:
            if not raw_legacy.is_symlink():
                legacy_ws = Policy(workspace).resolve_output("research_sources.sqlite3")
                if legacy_ws.is_file() and not legacy_ws.is_symlink():
                    candidates.append(legacy_ws)
        except (PermissionDenied, ValueError, OSError):
            pass

    legacy_multi = get_app_data_dir() / "workspaces" / ws_id / "research.sqlite3"
    if legacy_multi.is_file() and not legacy_multi.is_symlink():
        candidates.append(legacy_multi)

    rows_to_insert: list[tuple] = []
    for candidate in candidates:
        try:
            if candidate.resolve() == target.resolve():
                continue
            rows_to_insert.extend(_read_legacy_rows(candidate))
        except (sqlite3.Error, OSError):
            continue

    if not rows_to_insert:
        return 0

    target = canonical_source_db_path(ws_id, create_dir=True)
    with closing(sqlite3.connect(target)) as conn, conn:
        conn.execute(SCHEMA_SQL)
        before = conn.total_changes
        conn.executemany(
            "INSERT OR IGNORE INTO sources (id, url, title, fetched_at, sha256, text) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            rows_to_insert,
        )
        return conn.total_changes - before


def open_source_db(
    workspace: Path | None = None,
    *,
    workspace_id: str | None = None,
    create: bool = True,
) -> tuple[Path, sqlite3.Connection] | tuple[None, None]:
    """Open the canonical research source DB, migrating legacy rows first.

    When create=False, returns (None, None) if neither the canonical DB nor any
    migratable legacy rows exist, avoiding creation of an empty SQLite file.
    """
    ws_id = resolve_workspace_id(workspace, workspace_id)
    migrate_legacy_sources(workspace, workspace_id=ws_id)
    path = canonical_source_db_path(ws_id, create_dir=create)
    if not create and not path.is_file():
        return None, None
    if create:
        conn = sqlite3.connect(path)
        conn.execute(SCHEMA_SQL)
        conn.commit()
    else:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    return path, conn
