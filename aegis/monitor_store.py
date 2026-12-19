from __future__ import annotations

import sqlite3
import threading
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS monitor_state (
  monitor_id TEXT NOT NULL,
  repo TEXT NOT NULL,
  event_type TEXT NOT NULL,
  last_seen_id INTEGER,
  last_etag TEXT,
  last_modified TEXT,
  last_run_at TEXT,
  last_status TEXT,
  last_error TEXT,
  last_digest_path TEXT,
  PRIMARY KEY (monitor_id,event_type)
);

CREATE TABLE IF NOT EXISTS monitor_pending_digest (
  monitor_id TEXT NOT NULL,
  repo TEXT NOT NULL,
  event_type TEXT NOT NULL,
  stamp TEXT NOT NULL,
  next_seen_id INTEGER NOT NULL,
  items_json TEXT NOT NULL,
  txt_sha256 TEXT NOT NULL,
  json_sha256 TEXT NOT NULL,
  digest_path TEXT NOT NULL,
  etag TEXT,
  last_modified TEXT,
  PRIMARY KEY (monitor_id,event_type)
);
"""


class MonitorStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = str(db_path)
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def create_pending(self, monitor_id: str, repo: str, event_type: str,
                       stamp: str, next_seen_id: int, items_json: str,
                       txt_sha256: str, json_sha256: str, digest_path: str,
                       etag: str | None, last_modified: str | None) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO monitor_pending_digest "
                "(monitor_id,repo,event_type,stamp,next_seen_id,items_json,"
                "txt_sha256,json_sha256,digest_path,etag,last_modified) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(monitor_id,event_type) DO UPDATE SET "
                "repo=excluded.repo,stamp=excluded.stamp,next_seen_id=excluded.next_seen_id,"
                "items_json=excluded.items_json,txt_sha256=excluded.txt_sha256,"
                "json_sha256=excluded.json_sha256,digest_path=excluded.digest_path,"
                "etag=excluded.etag,last_modified=excluded.last_modified",
                (monitor_id, repo, event_type, stamp, next_seen_id, items_json,
                 txt_sha256, json_sha256, digest_path, etag, last_modified),
            )
            self._conn.commit()

    def get_pending(self, monitor_id: str, event_type: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM monitor_pending_digest WHERE monitor_id=? AND event_type=?",
                (monitor_id, event_type),
            ).fetchone()
        return dict(row) if row else None

    def finalize_pending(self, monitor_id: str, event_type: str,
                         now: str) -> bool:
        pending = self.get_pending(monitor_id, event_type)
        if not pending:
            return False
        with self._lock:
            self._conn.execute(
                "UPDATE monitor_state SET last_seen_id=?,last_etag=?,last_modified=?,"
                "last_run_at=?,last_status=?,last_error=NULL,last_digest_path=? "
                "WHERE monitor_id=? AND event_type=?",
                (pending["next_seen_id"], pending["etag"], pending["last_modified"],
                 now, "digest", pending["digest_path"], monitor_id, event_type),
            )
            self._conn.execute(
                "DELETE FROM monitor_pending_digest WHERE monitor_id=? AND event_type=?",
                (monitor_id, event_type),
            )
            self._conn.commit()
        return True

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def get(self, monitor_id: str, event_type: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM monitor_state WHERE monitor_id=? AND event_type=?",
                (monitor_id, event_type),
            ).fetchone()
        return dict(row) if row else None

    def update(self, monitor_id: str, repo: str, event_type: str, **fields) -> None:
        allowed = {
            "last_seen_id", "last_etag", "last_modified", "last_run_at",
            "last_status", "last_error", "last_digest_path",
        }
        if not set(fields) <= allowed:
            raise ValueError("Invalid monitor state field")
        existing = self.get(monitor_id, event_type)
        placeholders = []
        values = []
        for key, value in fields.items():
            placeholders.append(f"{key}=?")
            values.append(value)
        with self._lock:
            if existing:
                self._conn.execute(
                    f"UPDATE monitor_state SET {','.join(placeholders)} "
                    "WHERE monitor_id=? AND event_type=?",
                    (*values, monitor_id, event_type),
                )
            else:
                cols = ["monitor_id", "repo", "event_type"] + list(fields)
                sql_values = [monitor_id, repo, event_type] + list(fields.values())
                marks = ",".join("?" for _ in sql_values)
                self._conn.execute(
                    f"INSERT INTO monitor_state ({','.join(cols)}) VALUES ({marks})",
                    sql_values,
                )
            self._conn.commit()
