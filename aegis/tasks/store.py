"""SQLite-backed persistent task store with hash-chained audit events."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any

from .models import (
    StepIntent,
    Task,
    TaskEvent,
    TaskStep,
    canonical_json,
    canonical_sha256,
    utc_now_iso,
    validate_transition,
)


class TaskStoreError(Exception):
    """Base error for task store operations."""


class TaskNotFoundError(TaskStoreError):
    """Task or step was not found."""


class InvalidTransitionError(TaskStoreError):
    """Requested task state transition is not allowed."""


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  status TEXT NOT NULL,
  workspace_id TEXT NOT NULL,
  inputs_json TEXT NOT NULL,
  result_json TEXT,
  error_class TEXT,
  error_summary TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_steps (
  task_id TEXT NOT NULL,
  step_id TEXT NOT NULL,
  order_index INTEGER NOT NULL,
  tool_name TEXT NOT NULL,
  tool_version TEXT NOT NULL,
  args_json TEXT NOT NULL,
  args_hash TEXT NOT NULL,
  risk TEXT NOT NULL,
  data_class TEXT NOT NULL,
  status TEXT NOT NULL,
  result_summary_json TEXT,
  verification_json TEXT,
  intent_id TEXT,
  started_at TEXT,
  finished_at TEXT,
  PRIMARY KEY (task_id, step_id),
  FOREIGN KEY (task_id) REFERENCES tasks(id)
);

CREATE TABLE IF NOT EXISTS step_intents (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  step_id TEXT NOT NULL,
  action_hash TEXT NOT NULL,
  idempotency_key TEXT,
  retry_safe INTEGER NOT NULL,
  idempotency TEXT NOT NULL,
  created_at TEXT NOT NULL,
  reconciled_at TEXT,
  reconcile_outcome TEXT
);

CREATE TABLE IF NOT EXISTS proposals (
  id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  step_id TEXT NOT NULL,
  tool_name TEXT NOT NULL,
  tool_version TEXT NOT NULL,
  action_hash TEXT NOT NULL,
  summary TEXT NOT NULL,
  risk TEXT NOT NULL,
  data_class TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  approved_at TEXT,
  consumed_at TEXT,
  rejected_at TEXT
);

CREATE TABLE IF NOT EXISTS task_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT NOT NULL,
  ts TEXT NOT NULL,
  event_type TEXT NOT NULL,
  step_id TEXT,
  payload_json TEXT NOT NULL,
  prev_hash TEXT,
  this_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS provider_usage (
  provider_id TEXT NOT NULL,
  day TEXT NOT NULL,
  requests INTEGER NOT NULL DEFAULT 0,
  est_cost_usd REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (provider_id, day)
);

CREATE TABLE IF NOT EXISTS consents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  provider_id TEXT NOT NULL,
  data_class TEXT NOT NULL,
  granted INTEGER NOT NULL,
  granted_at TEXT NOT NULL,
  terms_reviewed_at TEXT NOT NULL,
  terms_version TEXT
);
"""


class TaskStore:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------------- row mappers ----------------

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> Task:
        return Task(
            id=row["id"],
            kind=row["kind"],
            status=row["status"],
            workspace_id=row["workspace_id"],
            inputs=json.loads(row["inputs_json"]),
            result=json.loads(row["result_json"]) if row["result_json"] else None,
            error_class=row["error_class"],
            error_summary=row["error_summary"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_step(row: sqlite3.Row) -> TaskStep:
        return TaskStep(
            task_id=row["task_id"],
            step_id=row["step_id"],
            order_index=row["order_index"],
            tool_name=row["tool_name"],
            tool_version=row["tool_version"],
            args=json.loads(row["args_json"]),
            args_hash=row["args_hash"],
            risk=row["risk"],
            data_class=row["data_class"],
            status=row["status"],
            result_summary=(
                json.loads(row["result_summary_json"])
                if row["result_summary_json"]
                else None
            ),
            verification=(
                json.loads(row["verification_json"])
                if row["verification_json"]
                else None
            ),
            intent_id=row["intent_id"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    @staticmethod
    def _row_to_intent(row: sqlite3.Row) -> StepIntent:
        return StepIntent(
            id=row["id"],
            task_id=row["task_id"],
            step_id=row["step_id"],
            action_hash=row["action_hash"],
            idempotency_key=row["idempotency_key"],
            retry_safe=bool(row["retry_safe"]),
            idempotency=row["idempotency"],
            created_at=row["created_at"],
            reconciled_at=row["reconciled_at"],
            reconcile_outcome=row["reconcile_outcome"],
        )

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> TaskEvent:
        return TaskEvent(
            id=row["id"],
            task_id=row["task_id"],
            ts=row["ts"],
            event_type=row["event_type"],
            step_id=row["step_id"],
            payload=json.loads(row["payload_json"]),
            prev_hash=row["prev_hash"],
            this_hash=row["this_hash"],
        )

    # ---------------- tasks ----------------

    def create_task(
        self,
        kind: str,
        workspace_id: str,
        inputs: dict[str, Any],
        task_id: str | None = None,
    ) -> Task:
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError("kind must be a non-empty string")
        if not isinstance(workspace_id, str) or not workspace_id.strip():
            raise ValueError("workspace_id must be a non-empty string")
        if not isinstance(inputs, dict):
            raise ValueError("inputs must be a dict")

        tid = task_id or uuid.uuid4().hex
        now = utc_now_iso()
        inputs_json = canonical_json(inputs)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO tasks
                (id, kind, status, workspace_id, inputs_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (tid, kind, "draft", workspace_id, inputs_json, now, now),
            )
        self.append_event(
            tid,
            "created",
            {
                "kind": kind,
                "workspace_id": workspace_id,
                "inputs_hash": canonical_sha256(inputs),
            },
        )
        return self.get_task(tid)  # type: ignore[return-value]

    def get_task(self, task_id: str) -> Task | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return self._row_to_task(row) if row else None

    def list_tasks(self, status: str | None = None) -> list[Task]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM tasks WHERE status = ? ORDER BY rowid",
                    (status,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM tasks ORDER BY rowid"
                ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def transition_task(
        self,
        task_id: str,
        new_status: str,
        *,
        result: dict[str, Any] | None = None,
        error_class: str | None = None,
        error_summary: str | None = None,
    ) -> Task:
        task = self.get_task(task_id)
        if task is None:
            raise TaskNotFoundError(f"Task not found: {task_id}")
        try:
            validate_transition(task.status, new_status)
        except ValueError as exc:
            raise InvalidTransitionError(str(exc)) from exc

        now = utc_now_iso()
        result_json = canonical_json(result) if result is not None else None
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE tasks
                SET status = ?,
                    updated_at = ?,
                    result_json = COALESCE(?, result_json),
                    error_class = COALESCE(?, error_class),
                    error_summary = COALESCE(?, error_summary)
                WHERE id = ?
                """,
                (new_status, now, result_json, error_class, error_summary, task_id),
            )
        self.append_event(
            task_id,
            "status_changed",
            {
                "from": task.status,
                "to": new_status,
                "error_class": error_class,
            },
        )
        return self.get_task(task_id)  # type: ignore[return-value]

    # ---------------- steps ----------------

    def add_step(
        self,
        task_id: str,
        step_id: str,
        order_index: int,
        tool_name: str,
        tool_version: str,
        args: dict[str, Any],
        risk: str,
        data_class: str,
    ) -> TaskStep:
        if self.get_task(task_id) is None:
            raise TaskNotFoundError(f"Task not found: {task_id}")
        if not isinstance(args, dict):
            raise ValueError("args must be a dict")
        args_hash = canonical_sha256(args)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO task_steps
                (task_id, step_id, order_index, tool_name, tool_version,
                 args_json, args_hash, risk, data_class, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    step_id,
                    order_index,
                    tool_name,
                    tool_version,
                    canonical_json(args),
                    args_hash,
                    risk,
                    data_class,
                    "pending",
                ),
            )
        self.append_event(
            task_id,
            "step_added",
            {
                "step_id": step_id,
                "tool_name": tool_name,
                "tool_version": tool_version,
                "args_hash": args_hash,
                "risk": risk,
                "data_class": data_class,
            },
            step_id=step_id,
        )
        return self.get_step(task_id, step_id)  # type: ignore[return-value]

    def get_step(self, task_id: str, step_id: str) -> TaskStep | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM task_steps WHERE task_id = ? AND step_id = ?",
                (task_id, step_id),
            ).fetchone()
        return self._row_to_step(row) if row else None

    def get_steps(self, task_id: str) -> list[TaskStep]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM task_steps WHERE task_id = ? ORDER BY order_index",
                (task_id,),
            ).fetchall()
        return [self._row_to_step(r) for r in rows]

    def count_steps(self, task_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM task_steps WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        return int(row["n"])

    def update_step(
        self,
        task_id: str,
        step_id: str,
        *,
        status: str | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
        result_summary: dict[str, Any] | None = None,
        verification: dict[str, Any] | None = None,
        intent_id: str | None = None,
    ) -> TaskStep:
        step = self.get_step(task_id, step_id)
        if step is None:
            raise TaskNotFoundError(f"Step not found: {task_id}/{step_id}")

        fields: list[str] = []
        params: list[Any] = []
        if status is not None:
            fields.append("status = ?")
            params.append(status)
        if started_at is not None:
            fields.append("started_at = ?")
            params.append(started_at)
        if finished_at is not None:
            fields.append("finished_at = ?")
            params.append(finished_at)
        if result_summary is not None:
            fields.append("result_summary_json = ?")
            params.append(canonical_json(result_summary))
        if verification is not None:
            fields.append("verification_json = ?")
            params.append(canonical_json(verification))
        if intent_id is not None:
            fields.append("intent_id = ?")
            params.append(intent_id)

        if not fields:
            return step

        params.extend([task_id, step_id])
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE task_steps SET {', '.join(fields)} "
                "WHERE task_id = ? AND step_id = ?",
                params,
            )
        return self.get_step(task_id, step_id)  # type: ignore[return-value]

    # ---------------- intents ----------------

    def create_intent(
        self,
        task_id: str,
        step_id: str,
        action_hash: str,
        *,
        idempotency_key: str | None = None,
        retry_safe: bool = False,
        idempotency: str = "unsupported",
    ) -> StepIntent:
        intent_id = uuid.uuid4().hex
        now = utc_now_iso()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO step_intents
                (id, task_id, step_id, action_hash, idempotency_key,
                 retry_safe, idempotency, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    intent_id,
                    task_id,
                    step_id,
                    action_hash,
                    idempotency_key,
                    int(retry_safe),
                    idempotency,
                    now,
                ),
            )
            self._conn.execute(
                "UPDATE task_steps SET intent_id = ? "
                "WHERE task_id = ? AND step_id = ?",
                (intent_id, task_id, step_id),
            )
        self.append_event(
            task_id,
            "intent_created",
            {
                "intent_id": intent_id,
                "step_id": step_id,
                "action_hash": action_hash,
                "idempotency": idempotency,
            },
            step_id=step_id,
        )
        return self.get_intent(intent_id)  # type: ignore[return-value]

    def get_intent(self, intent_id: str) -> StepIntent | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM step_intents WHERE id = ?", (intent_id,)
            ).fetchone()
        return self._row_to_intent(row) if row else None

    def get_open_intents(self, task_id: str | None = None) -> list[StepIntent]:
        with self._lock:
            if task_id:
                rows = self._conn.execute(
                    "SELECT * FROM step_intents "
                    "WHERE reconciled_at IS NULL AND task_id = ?",
                    (task_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM step_intents WHERE reconciled_at IS NULL"
                ).fetchall()
        return [self._row_to_intent(r) for r in rows]

    def reconcile_intent(self, intent_id: str, outcome: str) -> StepIntent:
        if outcome not in {"completed", "not_applied", "unknown"}:
            raise ValueError("invalid reconcile outcome")
        intent = self.get_intent(intent_id)
        if intent is None:
            raise TaskNotFoundError(f"Intent not found: {intent_id}")
        now = utc_now_iso()
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE step_intents "
                "SET reconciled_at = ?, reconcile_outcome = ? WHERE id = ?",
                (now, outcome, intent_id),
            )
        self.append_event(
            intent.task_id,
            "intent_reconciled",
            {"intent_id": intent_id, "outcome": outcome},
            step_id=intent.step_id,
        )
        return self.get_intent(intent_id)  # type: ignore[return-value]

    # ---------------- events ----------------

    def append_event(
        self,
        task_id: str,
        event_type: str,
        payload: dict[str, Any],
        step_id: str | None = None,
    ) -> TaskEvent:
        ts = utc_now_iso()
        payload_json = canonical_json(payload)
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT this_hash FROM task_events "
                "WHERE task_id = ? ORDER BY id DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            prev_hash = row["this_hash"] if row else None
            hash_input = {
                "task_id": task_id,
                "ts": ts,
                "event_type": event_type,
                "step_id": step_id,
                "payload_json": payload_json,
            }
            this_hash = hashlib.sha256(
                ((prev_hash or "") + canonical_json(hash_input)).encode("utf-8")
            ).hexdigest()
            cur = self._conn.execute(
                """
                INSERT INTO task_events
                (task_id, ts, event_type, step_id, payload_json, prev_hash, this_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (task_id, ts, event_type, step_id, payload_json, prev_hash, this_hash),
            )
            event_id = int(cur.lastrowid)
        return TaskEvent(
            id=event_id,
            task_id=task_id,
            ts=ts,
            event_type=event_type,
            step_id=step_id,
            payload=payload,
            prev_hash=prev_hash,
            this_hash=this_hash,
        )

    def get_events(self, task_id: str) -> list[TaskEvent]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM task_events WHERE task_id = ? ORDER BY id ASC",
                (task_id,),
            ).fetchall()
        return [self._row_to_event(r) for r in rows]

    def verify_chain(self, task_id: str) -> bool:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM task_events WHERE task_id = ? ORDER BY id ASC",
                (task_id,),
            ).fetchall()
        prev = None
        for r in rows:
            hash_input = {
                "task_id": r["task_id"],
                "ts": r["ts"],
                "event_type": r["event_type"],
                "step_id": r["step_id"],
                "payload_json": r["payload_json"],
            }
            expected = hashlib.sha256(
                ((prev or "") + canonical_json(hash_input)).encode("utf-8")
            ).hexdigest()
            if r["prev_hash"] != prev or r["this_hash"] != expected:
                return False
            prev = r["this_hash"]
        return True