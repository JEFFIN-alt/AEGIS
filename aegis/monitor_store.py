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
