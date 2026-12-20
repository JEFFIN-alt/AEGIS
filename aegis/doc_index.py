from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path

from aegis.appdata import get_app_data_dir
from aegis.readers.base import DENY_RE, SKIP_DIRS, deny_listed
from aegis.readers import read_document


MAX_FILES = 500
MAX_DEPTH = 10
MAX_TOTAL_CHARS = 5_000_000


def index_db_path(workspace_id: str, *, create_dir: bool = False) -> Path:
    path = get_app_data_dir() / "workspaces" / workspace_id
    if create_dir:
        path.mkdir(parents=True, exist_ok=True)
    return path / "documents.sqlite3"


def index_db(workspace_id: str) -> Path:
    return index_db_path(workspace_id, create_dir=True)


def _fts_available(connection: sqlite3.Connection) -> bool:
    try:
        connection.execute("CREATE VIRTUAL TABLE IF NOT EXISTS _fts_probe USING fts5(value)")
        connection.execute("DROP TABLE _fts_probe")
        return True
    except sqlite3.Error:
        return False


class DocumentIndex:
    def __init__(self, workspace_id: str, *, read_only: bool = False) -> None:
        self.workspace_id = workspace_id
        self.read_only = read_only
        self._workspace_root: Path | None = None
        if read_only:
            self.path = index_db_path(workspace_id, create_dir=False)
            if not self.path.is_file():
                raise FileNotFoundError("Document index not found")
            self.connection = sqlite3.connect(
                self.path.resolve().as_uri() + "?mode=ro", uri=True
            )
            self.connection.row_factory = sqlite3.Row
            row = self.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_fts'"
            ).fetchone()
            self.fts = row is not None
            return
        self.path = index_db(workspace_id)
        self.connection = sqlite3.connect(self.path)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript("""
        CREATE TABLE IF NOT EXISTS documents (
          id INTEGER PRIMARY KEY,
          path TEXT UNIQUE NOT NULL,
          kind TEXT NOT NULL,
          size_bytes INTEGER NOT NULL,
          pages INTEGER,
          chars INTEGER NOT NULL,
          sha256 TEXT NOT NULL,
          indexed_at TEXT NOT NULL,
          status TEXT NOT NULL,
          warnings TEXT
        );
        CREATE TABLE IF NOT EXISTS chunks (
          id INTEGER PRIMARY KEY,
          document_id INTEGER NOT NULL,
          chunk_no INTEGER NOT NULL,
          text TEXT NOT NULL,
          sha256 TEXT NOT NULL,
          UNIQUE(document_id,chunk_no)
        );
        """)
        self.fts = _fts_available(self.connection)
        if self.fts:
            self.connection.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS document_fts "
                "USING fts5(path, text, content='')"
            )
        self.connection.commit()

    @classmethod
    def open_readonly(cls, workspace_id: str) -> "DocumentIndex | None":
        path = index_db_path(workspace_id, create_dir=False)
        if not path.is_file():
            return None
        return cls(workspace_id, read_only=True)

    def close(self) -> None:
        self.connection.close()

    def index_workspace(self, workspace: Path) -> dict:
        root = workspace.resolve(strict=True)
        self._workspace_root = root
        files = []
        for current, dirs, names in os.walk(root, followlinks=False):
            current_path = Path(current)
            try:
                depth = len(current_path.relative_to(root).parts)
            except ValueError:
                dirs[:] = []
                continue
            if depth >= MAX_DEPTH:
                dirs[:] = []
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not (current_path/d).is_symlink()]
            for name in names:
                path = current_path / name
                if path.suffix.lower() not in {".pdf", ".docx", ".txt", ".md"}:
                    continue
                if path.is_symlink() or deny_listed(path.relative_to(root)):
                    continue
                files.append(path)
                if len(files) >= MAX_FILES:
                    break
            if len(files) >= MAX_FILES:
                break
        total_chars = 0
        indexed = 0
        for path in files:
            try:
                result = read_document(root, path)
            except (ValueError, PermissionError, OSError):
                continue
            if total_chars + result.text_chars > MAX_TOTAL_CHARS:
                break
            total_chars += result.text_chars
            from datetime import datetime, timezone
            rel = result.relative_path
            self.connection.execute(
                "INSERT INTO documents(path,kind,size_bytes,pages,chars,sha256,indexed_at,status,warnings) "
                "VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(path) DO UPDATE SET kind=excluded.kind,size_bytes=excluded.size_bytes,"
                "pages=excluded.pages,chars=excluded.chars,sha256=excluded.sha256,"
                "indexed_at=excluded.indexed_at,status=excluded.status,warnings=excluded.warnings",
                (rel, result.kind, result.size_bytes, result.pages, result.text_chars,
                 result.text_sha256, datetime.now(timezone.utc).isoformat(),
                 result.status, result.warning),
            )
            row = self.connection.execute("SELECT id FROM documents WHERE path=?", (rel,)).fetchone()
            document_id = row["id"]
            self.connection.execute("DELETE FROM chunks WHERE document_id=?", (document_id,))
            if self.fts:
                try:
                    self.connection.execute("DELETE FROM document_fts WHERE path=?", (rel,))
                except sqlite3.Error:
                    pass
            chunk = result.text[:4000]
            self.connection.execute(
                "INSERT INTO chunks(document_id,chunk_no,text,sha256) VALUES (?,?,?,?)",
                (document_id, 0, chunk, hashlib.sha256(chunk.encode()).hexdigest()),
            )
            if self.fts:
                self.connection.execute(
                    "INSERT INTO document_fts(path,text) VALUES (?,?)",
                    (rel, chunk),
                )
            indexed += 1
        self.connection.commit()
        return {"indexed": indexed, "files_seen": len(files), "total_chars": total_chars, "fts": self.fts}

    def search(self, query: str, limit: int = 20) -> list[dict]:
        if not 1 <= len(query) <= 500:
            raise ValueError("Invalid query")
        limit = min(max(limit, 1), 100)
        if self.fts:
            try:
                rows = self.connection.execute(
                    "SELECT d.path,d.kind,d.sha256,c.text FROM document_fts f "
                    "JOIN documents d ON d.path=f.path "
                    "JOIN chunks c ON c.document_id=d.id "
                    "WHERE document_fts MATCH ? LIMIT ?", (query, limit)
                ).fetchall()
            except sqlite3.Error:
                rows = []
            else:
                if rows:
                    return [{"path": r["path"], "kind": r["kind"], "text_sha256": r["sha256"],
                             "snippet": r["text"][:300]} for r in rows]

        rows = self.connection.execute(
            "SELECT d.path,d.kind,d.sha256,c.text FROM chunks c "
            "JOIN documents d ON d.id=c.document_id "
            "WHERE c.text LIKE ? LIMIT ?", (f"%{query}%", limit)
        ).fetchall()
        return [{"path": r["path"], "kind": r["kind"], "text_sha256": r["sha256"],
                 "snippet": r["text"][:300]} for r in rows]

    def status(self, workspace: Path) -> dict:
        root = workspace.resolve(strict=True)
        stale = []
        for row in self.connection.execute("SELECT path,size_bytes,sha256 FROM documents"):
            path = root / row["path"]
            if not path.is_file():
                stale.append(row["path"])
                continue
            try:
                if path.stat().st_size != row["size_bytes"]:
                    stale.append(row["path"])
            except OSError:
                stale.append(row["path"])
        return {
            "status": "stale" if stale else "current",
            "stale_paths": stale[:100],
            "warning": "Index contains missing or changed files; re-index recommended"
            if stale else None,
        }

    def get_document_evidence(
        self,
        document_id: int,
        excerpt: str,
        workspace: Path | None = None,
    ) -> dict:
        row = self.connection.execute(
            "SELECT * FROM documents WHERE id=?", (document_id,)
        ).fetchone()
        if not row:
            raise ValueError("Unknown document")
        root = workspace.resolve(strict=True) if workspace is not None else self._workspace_root
        normalized = " ".join(excerpt.split())
        result = {
            "document_id": document_id,
            "path": row["path"],
            "sha256": row["sha256"],
            "excerpt": excerpt[:1500],
            "quote_found": False,
            "verified": False,
            "verification": "Current source hash and normalized excerpt required",
        }
        if root is None:
            result["error"] = "Workspace root is required for evidence verification"
            return result
        try:
            current = read_document(root, root / row["path"])
        except (OSError, PermissionError, ValueError) as exc:
            result["error"] = type(exc).__name__
            return result
        result["current_sha256"] = current.text_sha256
        if current.text_sha256.lower() != str(row["sha256"]).lower():
            result["error"] = "Indexed document hash is stale"
            return result
        found = normalized in " ".join(current.text.split())
        result["quote_found"] = found
        result["verified"] = found
        if not found:
            result["error"] = "Excerpt does not match current document text"
        return result
