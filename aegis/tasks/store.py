"""SQLite-backed persistent Task Engine store."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .migrations import migrate
from .models import (
    MAX_ARGS_BYTES,
    MAX_EVENT_PAYLOAD_BYTES,
    MAX_INPUTS_BYTES,
    Proposal,
    StepIntent,
    Task,
    TaskEvent,
    TaskStep,
    canonical_json,
    canonical_sha256,
    is_terminal_step_status,
    utc_now_iso,
    validate_step_transition,
    validate_transition,
)


class TaskStoreError(Exception):
    pass


class TaskNotFoundError(TaskStoreError):
    pass


class InvalidTransitionError(TaskStoreError):
    pass


class InvalidStepTransitionError(InvalidTransitionError):
    pass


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
  cancel_requested_at TEXT,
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
  rejected_at TEXT,
  workspace_id TEXT,
  args_json TEXT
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


_UNSET = object()


def _json_bytes(value: Any) -> int:
    return len(canonical_json(value).encode("utf-8"))


class TaskStore:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(
            self.db_path,
            check_same_thread=False,
            timeout=5.0,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(SCHEMA_SQL)
            migrate(self._conn)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True

    def __enter__(self) -> "TaskStore":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise TaskStoreError("TaskStore is closed")

    @contextmanager
    def _write_transaction(self) -> Iterator[sqlite3.Connection]:
        self._ensure_open()
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                yield self._conn
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise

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
            cancel_requested_at=row["cancel_requested_at"] if "cancel_requested_at" in row.keys() else None,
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
            result_summary=json.loads(row["result_summary_json"]) if row["result_summary_json"] else None,
            verification=json.loads(row["verification_json"]) if row["verification_json"] else None,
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
            proposal_id=row["proposal_id"] if "proposal_id" in row.keys() else None,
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

    def _append_event_in_tx(
        self,
        connection: sqlite3.Connection,
        task_id: str,
        event_type: str,
        payload: dict[str, Any],
        step_id: str | None = None,
    ) -> TaskEvent:
        payload_json = canonical_json(payload)
        if len(payload_json.encode("utf-8")) > MAX_EVENT_PAYLOAD_BYTES:
            raise ValueError("event payload exceeds bound")
        ts = utc_now_iso()
        row = connection.execute(
            "SELECT this_hash FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT 1",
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
        cur = connection.execute(
            "INSERT INTO task_events "
            "(task_id,ts,event_type,step_id,payload_json,prev_hash,this_hash) "
            "VALUES (?,?,?,?,?,?,?)",
            (task_id, ts, event_type, step_id, payload_json, prev_hash, this_hash),
        )
        return TaskEvent(
            id=int(cur.lastrowid),
            task_id=task_id,
            ts=ts,
            event_type=event_type,
            step_id=step_id,
            payload=payload,
            prev_hash=prev_hash,
            this_hash=this_hash,
        )

    def append_event(
        self,
        task_id: str,
        event_type: str,
        payload: dict[str, Any],
        step_id: str | None = None,
    ) -> TaskEvent:
        with self._write_transaction() as connection:
            return self._append_event_in_tx(connection, task_id, event_type, payload, step_id)

    def request_cancellation(self, task_id: str) -> Task:
        now = utc_now_iso()
        with self._write_transaction() as connection:
            row = connection.execute(
                "SELECT * FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            if row is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            connection.execute(
                "UPDATE tasks SET cancel_requested_at=?, updated_at=? WHERE id=?",
                (now, now, task_id),
            )
            self._append_event_in_tx(
                connection,
                task_id,
                "cancel_requested",
                {"reason": "open_side_effect"},
            )
        return self.get_task(task_id)  # type: ignore[return-value]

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
        if _json_bytes(inputs) > MAX_INPUTS_BYTES:
            raise ValueError("inputs exceed bound")
        tid = task_id or uuid.uuid4().hex
        if not isinstance(tid, str) or not tid.strip():
            raise ValueError("task id must be non-empty")
        now = utc_now_iso()
        with self._write_transaction() as connection:
            connection.execute(
                "INSERT INTO tasks "
                "(id,kind,status,workspace_id,inputs_json,result_json,error_class,error_summary,cancel_requested_at,created_at,updated_at) "
                "VALUES (?, ?, 'draft', ?, ?, NULL, NULL, NULL, NULL, ?, ?)",
                (tid, kind, workspace_id, canonical_json(inputs), now, now),
            )
            self._append_event_in_tx(
                connection,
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
            row = self._conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return self._row_to_task(row) if row else None

    def list_tasks(self, status: str | None = None) -> list[Task]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM tasks WHERE status=? ORDER BY rowid", (status,)
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM tasks ORDER BY rowid").fetchall()
        return [self._row_to_task(row) for row in rows]

    def transition_task(
        self,
        task_id: str,
        new_status: str,
        *,
        result: dict[str, Any] | None = None,
        error_class: str | None = None,
        error_summary: str | None = None,
    ) -> Task:
        if result is not None and _json_bytes(result) > MAX_EVENT_PAYLOAD_BYTES:
            raise ValueError("result exceeds bound")
        with self._write_transaction() as connection:
            row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            task = self._row_to_task(row)
            try:
                validate_transition(task.status, new_status)
            except ValueError as exc:
                raise InvalidTransitionError(str(exc)) from exc
            now = utc_now_iso()
            result_json = canonical_json(result) if result is not None else None
            connection.execute(
                "UPDATE tasks SET status=?, updated_at=?, "
                "result_json=COALESCE(?, result_json), "
                "error_class=COALESCE(?, error_class), "
                "error_summary=COALESCE(?, error_summary) WHERE id=?",
                (new_status, now, result_json, error_class, error_summary, task_id),
            )
            self._append_event_in_tx(
                connection,
                task_id,
                "status_changed",
                {"from": task.status, "to": new_status, "error_class": error_class},
            )
        return self.get_task(task_id)  # type: ignore[return-value]

    def begin_authorized_execution(
        self,
        proposal_id: str,
        presented_action_hash: str,
        tool_name: str,
        tool_version: str,
        workspace_id: str,
        *,
        retry_safe: bool,
        idempotency: str,
        idempotency_key: str | None,
        risk: str | None = None,
        data_class: str | None = None,
    ) -> tuple[Proposal, StepIntent]:
        """Atomically prepare one approved side effect for execution.

        The transaction binds the proposal to its task and step, moves the
        task/step into ``running``, persists the durable intent, and consumes
        the single-use proposal before returning.  Callers must perform the
        effect only after this method returns successfully.
        """
        if idempotency == "supported" and not idempotency_key:
            raise TaskStoreError("supported idempotency requires an idempotency_key")
        if idempotency == "unsupported" and idempotency_key is not None:
            raise TaskStoreError("unsupported idempotency does not accept an idempotency_key")
        if idempotency not in {"supported", "unsupported"}:
            raise TaskStoreError("invalid idempotency mode")

        with self._write_transaction() as connection:
            proposal_row = connection.execute(
                "SELECT * FROM proposals WHERE id=?", (proposal_id,)
            ).fetchone()
            if proposal_row is None:
                raise TaskNotFoundError("Proposal not found")
            proposal = self._row_to_proposal(proposal_row)
            if proposal.rejected_at is not None:
                raise TaskStoreError("Proposal is rejected")
            if proposal.consumed_at is not None:
                raise TaskStoreError("Proposal is already consumed")
            if proposal.approved_at is None:
                raise TaskStoreError("Proposal is not approved")
            if self._is_expired(proposal.expires_at):
                raise TaskStoreError("Proposal is expired")
            if proposal.action_hash != presented_action_hash:
                raise TaskStoreError("Action hash mismatch")
            if proposal.tool_name != tool_name or proposal.tool_version != tool_version:
                raise TaskStoreError("Tool identity mismatch")
            if proposal.workspace_id != workspace_id:
                raise TaskStoreError("Workspace mismatch")
            proposal_task_arg = proposal.args.get("task_id")
            if proposal_task_arg is not None and proposal_task_arg != proposal.task_id:
                raise TaskStoreError("Proposal task argument binding is invalid")
            proposal_workspace_arg = proposal.args.get("workspace_id")
            if proposal_workspace_arg is not None and proposal_workspace_arg != workspace_id:
                raise TaskStoreError("Proposal workspace argument binding is invalid")

            task_row = connection.execute(
                "SELECT * FROM tasks WHERE id=?", (proposal.task_id,)
            ).fetchone()
            step_row = connection.execute(
                "SELECT * FROM task_steps WHERE task_id=? AND step_id=?",
                (proposal.task_id, proposal.step_id),
            ).fetchone()
            if task_row is None or step_row is None:
                raise TaskStoreError("Proposal task or step binding is invalid")
            if task_row["status"] != "awaiting_approval":
                raise InvalidTransitionError(
                    f"Execution requires task status awaiting_approval, got {task_row['status']}"
                )
            if step_row["tool_name"] != tool_name or step_row["tool_version"] != tool_version:
                raise TaskStoreError("Proposal step tool binding is invalid")
            if risk is not None and step_row["risk"] != risk:
                raise TaskStoreError("Proposal step risk binding is invalid")
            if data_class is not None and step_row["data_class"] != data_class:
                raise TaskStoreError("Proposal step data-class binding is invalid")
            if step_row["status"] != "pending":
                raise InvalidStepTransitionError(
                    f"Execution requires step status pending, got {step_row['status']}"
                )
            try:
                validate_transition(task_row["status"], "running")
                validate_step_transition(step_row["status"], "running")
            except ValueError as exc:
                raise InvalidTransitionError(str(exc)) from exc

            if idempotency_key is not None:
                existing = connection.execute(
                    "SELECT id FROM step_intents "
                    "WHERE task_id=? AND step_id=? AND idempotency_key=?",
                    (proposal.task_id, proposal.step_id, idempotency_key),
                ).fetchone()
                if existing is not None:
                    raise TaskStoreError("idempotency key is already in use")
            open_intent = connection.execute(
                "SELECT id FROM step_intents "
                "WHERE task_id=? AND step_id=? AND reconciled_at IS NULL",
                (proposal.task_id, proposal.step_id),
            ).fetchone()
            if open_intent is not None:
                raise TaskStoreError("an open intent already exists for this step")

            now = utc_now_iso()
            connection.execute(
                "UPDATE tasks SET status='running', updated_at=? WHERE id=?",
                (now, proposal.task_id),
            )
            self._append_event_in_tx(
                connection,
                proposal.task_id,
                "status_changed",
                {"from": "awaiting_approval", "to": "running"},
            )

            intent_id = uuid.uuid4().hex
            connection.execute(
                "INSERT INTO step_intents "
                "(id,task_id,step_id,action_hash,idempotency_key,retry_safe,idempotency,created_at,proposal_id) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    intent_id,
                    proposal.task_id,
                    proposal.step_id,
                    proposal.action_hash,
                    idempotency_key,
                    int(retry_safe),
                    idempotency,
                    now,
                    proposal.id,
                ),
            )
            connection.execute(
                "UPDATE task_steps SET status='running', started_at=?, intent_id=? "
                "WHERE task_id=? AND step_id=?",
                (now, intent_id, proposal.task_id, proposal.step_id),
            )
            self._append_event_in_tx(
                connection,
                proposal.task_id,
                "intent_created",
                {
                    "intent_id": intent_id,
                    "proposal_id": proposal.id,
                    "step_id": proposal.step_id,
                    "action_hash": proposal.action_hash,
                    "idempotency": idempotency,
                    "idempotency_key": idempotency_key,
                    "retry_safe": bool(retry_safe),
                },
                proposal.step_id,
            )
            self._append_event_in_tx(
                connection,
                proposal.task_id,
                "step_started",
                {
                    "tool_name": tool_name,
                    "tool_version": tool_version,
                    "args_hash": step_row["args_hash"],
                    "risk": step_row["risk"],
                    "data_class": step_row["data_class"],
                    "intent_id": intent_id,
                },
                proposal.step_id,
            )
            connection.execute(
                "UPDATE proposals SET consumed_at=? WHERE id=?",
                (now, proposal.id),
            )
            self._append_event_in_tx(
                connection,
                proposal.task_id,
                "proposal_consumed",
                {"proposal_id": proposal.id, "intent_id": intent_id},
                proposal.step_id,
            )

        stored_proposal = self.get_proposal(proposal_id)
        stored_intent = self.get_intent(intent_id)
        if stored_proposal is None or stored_intent is None:
            raise TaskStoreError("Authorized execution persistence failed")
        return stored_proposal, stored_intent

    def finalize_authorized_execution(
        self,
        task_id: str,
        step_id: str,
        intent_id: str,
        outcome: str,
        *,
        result_summary: dict[str, Any] | None = None,
        verification: dict[str, Any] | None = None,
        task_result: dict[str, Any] | None = None,
        final_status: str = "completed",
        error_class: str | None = None,
        error_summary: str | None = None,
    ) -> Task:
        """Atomically record a side-effect outcome and advance task state."""
        if outcome not in {"completed", "not_applied", "unknown"}:
            raise ValueError("invalid execution outcome")
        if final_status not in {"completed", "partial", "failed"}:
            raise ValueError("invalid final task status")
        if result_summary is not None and _json_bytes(result_summary) > MAX_EVENT_PAYLOAD_BYTES:
            raise ValueError("result_summary exceeds bound")
        if verification is not None and _json_bytes(verification) > MAX_EVENT_PAYLOAD_BYTES:
            raise ValueError("verification exceeds bound")
        if task_result is not None and _json_bytes(task_result) > MAX_EVENT_PAYLOAD_BYTES:
            raise ValueError("task_result exceeds bound")

        with self._write_transaction() as connection:
            intent_row = connection.execute(
                "SELECT * FROM step_intents WHERE id=?", (intent_id,)
            ).fetchone()
            if intent_row is None:
                raise TaskNotFoundError(f"Intent not found: {intent_id}")
            intent = self._row_to_intent(intent_row)
            if intent.task_id != task_id or intent.step_id != step_id:
                raise TaskStoreError("Intent task or step binding is invalid")
            if intent.reconciled_at is not None:
                if intent.reconcile_outcome == outcome:
                    row = connection.execute(
                        "SELECT * FROM tasks WHERE id=?", (task_id,)
                    ).fetchone()
                    if row is None:
                        raise TaskNotFoundError(f"Task not found: {task_id}")
                    return self._row_to_task(row)
                raise TaskStoreError("Intent is already reconciled")
            task_row = connection.execute(
                "SELECT * FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            step_row = connection.execute(
                "SELECT * FROM task_steps WHERE task_id=? AND step_id=?",
                (task_id, step_id),
            ).fetchone()
            if task_row is None or step_row is None:
                raise TaskNotFoundError("Task or step not found")
            if step_row["status"] != "running":
                raise InvalidStepTransitionError(
                    f"Finalization requires step status running, got {step_row['status']}"
                )
            now = utc_now_iso()

            def step_transition(current: str, new: str, payload: dict[str, Any]) -> None:
                try:
                    validate_step_transition(current, new)
                except ValueError as exc:
                    raise InvalidStepTransitionError(str(exc)) from exc
                fields = ["status=?", "finished_at=?"] if is_terminal_step_status(new) else ["status=?"]
                params: list[Any] = [new]
                if is_terminal_step_status(new):
                    params.append(now)
                elif new == "pending":
                    fields.extend(["started_at=?", "finished_at=?"])
                    params.extend([None, None])
                if result_summary is not None:
                    fields.append("result_summary_json=?")
                    params.append(canonical_json(result_summary))
                if verification is not None:
                    fields.append("verification_json=?")
                    params.append(canonical_json(verification))
                params.extend([task_id, step_id])
                connection.execute(
                    f"UPDATE task_steps SET {', '.join(fields)} WHERE task_id=? AND step_id=?",
                    params,
                )
                self._append_event_in_tx(
                    connection,
                    task_id,
                    "step_completed" if new == "executed" else "step_status_changed",
                    {"from": current, "to": new, **payload},
                    step_id,
                )

            if outcome == "completed":
                step_transition("running", "executed", {"verification": verification})
                step_transition("executed", "verified", {"verification": verification})
                connection.execute(
                    "UPDATE step_intents SET reconciled_at=?, reconcile_outcome=? WHERE id=?",
                    (now, "completed", intent_id),
                )
                self._append_event_in_tx(
                    connection,
                    task_id,
                    "intent_reconciled",
                    {"intent_id": intent_id, "outcome": "completed"},
                    step_id,
                )
                current_task = task_row["status"]
                all_steps = connection.execute(
                    "SELECT status FROM task_steps WHERE task_id=?", (task_id,)
                ).fetchall()
                all_terminal = bool(all_steps) and all(
                    is_terminal_step_status(row["status"]) for row in all_steps
                )
                if current_task in {"running", "verifying"} and all_terminal:
                    if current_task == "running":
                        connection.execute(
                            "UPDATE tasks SET status='verifying', updated_at=? WHERE id=?",
                            (now, task_id),
                        )
                        self._append_event_in_tx(
                            connection, task_id, "status_changed",
                            {"from": "running", "to": "verifying"},
                        )
                    if final_status == "completed" and any(
                        row["status"] in {"unverified", "failed"} for row in all_steps
                    ):
                        final_status = "partial"
                    connection.execute(
                        "UPDATE tasks SET status=?, updated_at=?, "
                        "result_json=COALESCE(?, result_json), "
                        "error_class=COALESCE(?, error_class), "
                        "error_summary=COALESCE(?, error_summary) WHERE id=?",
                        (
                            final_status,
                            now,
                            canonical_json(task_result) if task_result is not None else None,
                            error_class,
                            error_summary,
                            task_id,
                        ),
                    )
                    self._append_event_in_tx(
                        connection, task_id, "status_changed",
                        {"from": "verifying", "to": final_status, "error_class": error_class},
                    )
                    if task_result is not None and "run_receipt" in task_result:
                        self._append_event_in_tx(
                            connection, task_id, "run_receipt",
                            task_result["run_receipt"],
                        )
            else:
                step_transition(
                    "running",
                    "unknown",
                    {"reason": "reconciled_" + outcome, "verification": verification},
                )
                connection.execute(
                    "UPDATE step_intents SET reconciled_at=?, reconcile_outcome=? WHERE id=?",
                    (now, outcome, intent_id),
                )
                self._append_event_in_tx(
                    connection,
                    task_id,
                    "intent_reconciled",
                    {"intent_id": intent_id, "outcome": outcome},
                    step_id,
                )
                if outcome == "not_applied" and intent.retry_safe:
                    step_transition("unknown", "pending", {"reason": "retry_safe_not_applied"})
                    target_task = "paused"
                    self._append_event_in_tx(
                        connection,
                        task_id,
                        "retry_pending",
                        {"intent_id": intent_id, "reason": "retry_safe_not_applied"},
                        step_id,
                    )
                else:
                    target_task = "paused_unknown"
                    if outcome == "not_applied":
                        self._append_event_in_tx(
                            connection,
                            task_id,
                            "retry_blocked",
                            {"intent_id": intent_id, "reason": "retry_safe_false"},
                            step_id,
                        )
                if task_row["status"] in {"running", "verifying"}:
                    connection.execute(
                        "UPDATE tasks SET status=?, updated_at=? WHERE id=?",
                        (target_task, now, task_id),
                    )
                    self._append_event_in_tx(
                        connection, task_id, "status_changed",
                        {"from": task_row["status"], "to": target_task},
                    )

            final_row = connection.execute(
                "SELECT * FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            if final_row is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
        return self._row_to_task(final_row)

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
        if not isinstance(args, dict):
            raise ValueError("args must be a dict")
        if _json_bytes(args) > MAX_ARGS_BYTES:
            raise ValueError("args exceed bound")
        with self._write_transaction() as connection:
            if connection.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone() is None:
                raise TaskNotFoundError(f"Task not found: {task_id}")
            args_hash = canonical_sha256(args)
            connection.execute(
                "INSERT INTO task_steps "
                "(task_id,step_id,order_index,tool_name,tool_version,args_json,args_hash,risk,data_class,status) "
                "VALUES (?,?,?,?,?,?,?,?,?, 'pending')",
                (task_id, step_id, order_index, tool_name, tool_version, canonical_json(args), args_hash, risk, data_class),
            )
            self._append_event_in_tx(
                connection,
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
                step_id,
            )
        return self.get_step(task_id, step_id)  # type: ignore[return-value]

    def get_step(self, task_id: str, step_id: str) -> TaskStep | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM task_steps WHERE task_id=? AND step_id=?", (task_id, step_id)
            ).fetchone()
        return self._row_to_step(row) if row else None

    def get_steps(self, task_id: str) -> list[TaskStep]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM task_steps WHERE task_id=? ORDER BY order_index", (task_id,)
            ).fetchall()
        return [self._row_to_step(row) for row in rows]

    def count_steps(self, task_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM task_steps WHERE task_id=?", (task_id,)
            ).fetchone()
        return int(row["n"])

    def transition_step(
        self,
        task_id: str,
        step_id: str,
        new_status: str,
        *,
        started_at: Any = _UNSET,
        finished_at: Any = _UNSET,
        result_summary: dict[str, Any] | None = None,
        verification: dict[str, Any] | None = None,
        intent_id: str | None = None,
        event_type: str | None = None,
        event_payload: dict[str, Any] | None = None,
    ) -> TaskStep:
        if result_summary is not None and _json_bytes(result_summary) > MAX_EVENT_PAYLOAD_BYTES:
            raise ValueError("result_summary exceeds bound")
        if verification is not None and _json_bytes(verification) > MAX_EVENT_PAYLOAD_BYTES:
            raise ValueError("verification exceeds bound")
        with self._write_transaction() as connection:
            row = connection.execute(
                "SELECT * FROM task_steps WHERE task_id=? AND step_id=?", (task_id, step_id)
            ).fetchone()
            if row is None:
                raise TaskNotFoundError(f"Step not found: {task_id}/{step_id}")
            current_status = row["status"]
            try:
                validate_step_transition(current_status, new_status)
            except ValueError as exc:
                raise InvalidStepTransitionError(str(exc)) from exc
            now = utc_now_iso()
            fields: list[str] = ["status=?"]
            params: list[Any] = [new_status]
            if started_at is not _UNSET:
                fields.append("started_at=?")
                params.append(started_at)
            if finished_at is not _UNSET:
                fields.append("finished_at=?")
                params.append(finished_at)
            elif is_terminal_step_status(new_status):
                fields.append("finished_at=?")
                params.append(now)
            if result_summary is not None:
                fields.append("result_summary_json=?")
                params.append(canonical_json(result_summary))
            if verification is not None:
                fields.append("verification_json=?")
                params.append(canonical_json(verification))
            if intent_id is not None:
                fields.append("intent_id=?")
                params.append(intent_id)
            params.extend([task_id, step_id])
            connection.execute(
                f"UPDATE task_steps SET {', '.join(fields)} WHERE task_id=? AND step_id=?",
                params,
            )
            if new_status in {"executed", "verified"}:
                intents = connection.execute(
                    "SELECT * FROM step_intents "
                    "WHERE task_id=? AND step_id=? AND reconciled_at IS NULL",
                    (task_id, step_id),
                ).fetchall()
                for intent_row in intents:
                    intent = self._row_to_intent(intent_row)
                    connection.execute(
                        "UPDATE step_intents SET reconciled_at=?, reconcile_outcome=? WHERE id=?",
                        (now, "completed", intent.id),
                    )
                    self._append_event_in_tx(
                        connection,
                        task_id,
                        "intent_reconciled",
                        {"intent_id": intent.id, "outcome": "completed"},
                        step_id,
                    )
            payload = {"from": current_status, "to": new_status}
            if event_payload:
                payload.update(event_payload)
            self._append_event_in_tx(
                connection,
                task_id,
                event_type or "step_status_changed",
                payload,
                step_id,
            )
        return self.get_step(task_id, step_id)  # type: ignore[return-value]

    def update_step(
        self,
        task_id: str,
        step_id: str,
        *,
        status: str | None = None,
        started_at: Any = _UNSET,
        finished_at: Any = _UNSET,
        result_summary: dict[str, Any] | None = None,
        verification: dict[str, Any] | None = None,
        intent_id: str | None = None,
        event_type: str | None = None,
        event_payload: dict[str, Any] | None = None,
    ) -> TaskStep:
        with self._write_transaction() as connection:
            row = connection.execute(
                "SELECT * FROM task_steps WHERE task_id=? AND step_id=?", (task_id, step_id)
            ).fetchone()
            if row is None:
                raise TaskNotFoundError(f"Step not found: {task_id}/{step_id}")
            fields: list[str] = []
            params: list[Any] = []
            if status is not None:
                try:
                    validate_step_transition(row["status"], status)
                except ValueError as exc:
                    raise InvalidStepTransitionError(str(exc)) from exc
                fields.append("status=?")
                params.append(status)
            if started_at is not _UNSET:
                fields.append("started_at=?")
                params.append(started_at)
            if finished_at is not _UNSET:
                fields.append("finished_at=?")
                params.append(finished_at)
            if result_summary is not None:
                if _json_bytes(result_summary) > MAX_EVENT_PAYLOAD_BYTES:
                    raise ValueError("result_summary exceeds bound")
                fields.append("result_summary_json=?")
                params.append(canonical_json(result_summary))
            if verification is not None:
                if _json_bytes(verification) > MAX_EVENT_PAYLOAD_BYTES:
                    raise ValueError("verification exceeds bound")
                fields.append("verification_json=?")
                params.append(canonical_json(verification))
            if intent_id is not None:
                fields.append("intent_id=?")
                params.append(intent_id)
            if fields:
                params.extend([task_id, step_id])
                connection.execute(
                    f"UPDATE task_steps SET {', '.join(fields)} WHERE task_id=? AND step_id=?",
                    params,
                )
            if event_type:
                self._append_event_in_tx(
                    connection,
                    task_id,
                    event_type,
                    event_payload or {},
                    step_id,
                )
        return self.get_step(task_id, step_id)  # type: ignore[return-value]

    def create_intent(
        self,
        task_id: str,
        step_id: str,
        action_hash: str,
        *,
        idempotency_key: str | None = None,
        retry_safe: bool = False,
        idempotency: str = "unsupported",
        proposal_id: str | None = None,
    ) -> StepIntent:
        if idempotency == "supported":
            if not idempotency_key:
                raise ValueError("supported idempotency requires an idempotency_key")
        elif idempotency == "unsupported":
            if idempotency_key is not None:
                raise ValueError(
                    "unsupported idempotency does not accept an idempotency_key"
                )
        else:
            raise ValueError("invalid idempotency mode")

        intent_id = uuid.uuid4().hex
        now = utc_now_iso()
        with self._write_transaction() as connection:
            if (
                connection.execute(
                    "SELECT 1 FROM task_steps WHERE task_id=? AND step_id=?",
                    (task_id, step_id),
                ).fetchone()
                is None
            ):
                raise TaskNotFoundError(f"Step not found: {task_id}/{step_id}")

            if idempotency == "supported":
                existing_row = connection.execute(
                    "SELECT * FROM step_intents "
                    "WHERE task_id=? AND step_id=? AND idempotency_key=? "
                    "ORDER BY created_at DESC LIMIT 1",
                    (task_id, step_id, idempotency_key),
                ).fetchone()
                if existing_row is not None:
                    existing = self._row_to_intent(existing_row)
                    if (
                        existing.reconciled_at is None
                        or existing.reconcile_outcome == "completed"
                    ):
                        return existing
                    raise TaskStoreError(
                        f"idempotency_key {idempotency_key!r} already exists with "
                        f"outcome {existing.reconcile_outcome!r}"
                    )

            open_row = connection.execute(
                "SELECT id FROM step_intents "
                "WHERE task_id=? AND step_id=? AND reconciled_at IS NULL LIMIT 1",
                (task_id, step_id),
            ).fetchone()
            if open_row is not None:
                raise TaskStoreError("an open intent already exists for this step")

            connection.execute(
                "INSERT INTO step_intents "
                "(id,task_id,step_id,action_hash,idempotency_key,retry_safe,idempotency,created_at,proposal_id) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (intent_id, task_id, step_id, action_hash, idempotency_key, int(retry_safe), idempotency, now, proposal_id),
            )
            connection.execute(
                "UPDATE task_steps SET intent_id=? WHERE task_id=? AND step_id=?",
                (intent_id, task_id, step_id),
            )
            self._append_event_in_tx(
                connection,
                task_id,
                "intent_created",
                {
                    "intent_id": intent_id,
                    "step_id": step_id,
                    "action_hash": action_hash,
                    "idempotency": idempotency,
                },
                step_id,
            )
        return self.get_intent(intent_id)  # type: ignore[return-value]

    def get_intent(self, intent_id: str) -> StepIntent | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM step_intents WHERE id=?", (intent_id,)).fetchone()
        return self._row_to_intent(row) if row else None

    def find_intent_by_idempotency(
        self, task_id: str, step_id: str, key: str
    ) -> StepIntent | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM step_intents "
                "WHERE task_id=? AND step_id=? AND idempotency_key=? "
                "ORDER BY created_at DESC LIMIT 1",
                (task_id, step_id, key),
            ).fetchone()
        return self._row_to_intent(row) if row else None

    def count_open_intents(self, task_id: str, step_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM step_intents "
                "WHERE task_id=? AND step_id=? AND reconciled_at IS NULL",
                (task_id, step_id),
            ).fetchone()
        return int(row["n"])

    def get_open_intents(self, task_id: str | None = None) -> list[StepIntent]:
        with self._lock:
            if task_id:
                rows = self._conn.execute(
                    "SELECT * FROM step_intents WHERE reconciled_at IS NULL AND task_id=?",
                    (task_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM step_intents WHERE reconciled_at IS NULL"
                ).fetchall()
        return [self._row_to_intent(row) for row in rows]

    def reconcile_intent(self, intent_id: str, outcome: str) -> StepIntent:
        if outcome not in {"completed", "not_applied", "unknown"}:
            raise ValueError("invalid reconcile outcome")
        with self._write_transaction() as connection:
            row = connection.execute("SELECT * FROM step_intents WHERE id=?", (intent_id,)).fetchone()
            if row is None:
                raise TaskNotFoundError(f"Intent not found: {intent_id}")
            intent = self._row_to_intent(row)
            now = utc_now_iso()
            connection.execute(
                "UPDATE step_intents SET reconciled_at=?, reconcile_outcome=? WHERE id=?",
                (now, outcome, intent_id),
            )
            self._append_event_in_tx(
                connection,
                intent.task_id,
                "intent_reconciled",
                {"intent_id": intent_id, "outcome": outcome},
                intent.step_id,
            )
        return self.get_intent(intent_id)  # type: ignore[return-value]

    def complete_step(
        self,
        task_id: str,
        step_id: str,
        status: str,
        *,
        result_summary: dict[str, Any] | None = None,
        verification: dict[str, Any] | None = None,
    ) -> TaskStep:
        if result_summary is not None and _json_bytes(result_summary) > MAX_EVENT_PAYLOAD_BYTES:
            raise ValueError("result_summary exceeds bound")
        if verification is not None and _json_bytes(verification) > MAX_EVENT_PAYLOAD_BYTES:
            raise ValueError("verification exceeds bound")
        with self._write_transaction() as connection:
            row = connection.execute(
                "SELECT * FROM task_steps WHERE task_id=? AND step_id=?", (task_id, step_id)
            ).fetchone()
            if row is None:
                raise TaskNotFoundError(f"Step not found: {task_id}/{step_id}")
            try:
                validate_step_transition(row["status"], status)
            except ValueError as exc:
                raise InvalidStepTransitionError(str(exc)) from exc
            now = utc_now_iso()
            connection.execute(
                "UPDATE task_steps SET status=?, finished_at=?, "
                "result_summary_json=?, verification_json=? "
                "WHERE task_id=? AND step_id=?",
                (
                    status,
                    now,
                    canonical_json(result_summary) if result_summary is not None else None,
                    canonical_json(verification) if verification is not None else None,
                    task_id,
                    step_id,
                ),
            )
            if status in {"executed", "verified"}:
                intents = connection.execute(
                    "SELECT * FROM step_intents "
                    "WHERE task_id=? AND step_id=? AND reconciled_at IS NULL",
                    (task_id, step_id),
                ).fetchall()
                for intent_row in intents:
                    intent = self._row_to_intent(intent_row)
                    connection.execute(
                        "UPDATE step_intents SET reconciled_at=?, reconcile_outcome=? WHERE id=?",
                        (now, "completed", intent.id),
                    )
                    self._append_event_in_tx(
                        connection,
                        task_id,
                        "intent_reconciled",
                        {"intent_id": intent.id, "outcome": "completed"},
                        step_id,
                    )
            self._append_event_in_tx(
                connection,
                task_id,
                "step_completed",
                {"status": status, "verification": verification},
                step_id,
            )
        return self.get_step(task_id, step_id)  # type: ignore[return-value]

    def get_events(self, task_id: str, limit: int | None = None) -> list[TaskEvent]:
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                raise ValueError("limit must be a positive integer")
            with self._lock:
                rows = self._conn.execute(
                    "SELECT * FROM (SELECT * FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT ?) "
                    "ORDER BY id ASC",
                    (task_id, limit),
                ).fetchall()
        else:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT * FROM task_events WHERE task_id=? ORDER BY id ASC", (task_id,)
                ).fetchall()
        return [self._row_to_event(row) for row in rows]

    def build_run_receipt(self, task_id: str) -> dict[str, Any]:
        """Derive execution/model facts from the persisted event stream."""
        events = self.get_events(task_id)
        metadata: dict[str, Any] = {}
        providers: list[str] = []
        model_calls: list[dict[str, Any]] = []
        fallbacks: list[dict[str, Any]] = []
        approvals = 0
        for event in events:
            payload = event.payload if isinstance(event.payload, dict) else {}
            if event.event_type == "run_receipt":
                metadata.update(payload)
            elif event.event_type == "proposal_approved":
                approvals += 1
            elif event.event_type == "model_call":
                provider_id = payload.get("provider_id")
                model_id = payload.get("model_id")
                outcome = payload.get("outcome", "unknown")
                call = {
                    "provider_id": provider_id,
                    "model_id": model_id,
                    "outcome": outcome,
                }
                if payload.get("request_hash") is not None:
                    call["request_hash"] = payload["request_hash"]
                model_calls.append(call)
                if outcome == "succeeded" and isinstance(provider_id, str):
                    if provider_id not in providers:
                        providers.append(provider_id)
                elif outcome != "succeeded":
                    fallbacks.append({
                        "outcome": outcome,
                        "reason": payload.get("reason") or payload.get("error_class"),
                    })
        metadata.update({
            "model_used": bool(providers),
            "providers": providers,
            "model_calls": model_calls,
            "approvals": approvals,
        })
        if fallbacks:
            metadata["model_fallbacks"] = fallbacks
        return metadata

    def verify_chain(self, task_id: str) -> bool:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM task_events WHERE task_id=? ORDER BY id ASC", (task_id,)
            ).fetchall()
        prev = None
        for row in rows:
            hash_input = {
                "task_id": row["task_id"],
                "ts": row["ts"],
                "event_type": row["event_type"],
                "step_id": row["step_id"],
                "payload_json": row["payload_json"],
            }
            expected = hashlib.sha256(
                ((prev or "") + canonical_json(hash_input)).encode("utf-8")
            ).hexdigest()
            if row["prev_hash"] != prev or row["this_hash"] != expected:
                return False
            prev = row["this_hash"]
        return True

    def increment_provider_usage(
        self,
        provider_id: str,
        day: str | None = None,
        requests: int = 1,
        est_cost_usd: float = 0.0,
    ) -> tuple[int, float]:
        if day is None:
            day = datetime.now(timezone.utc).date().isoformat()
        with self._write_transaction() as connection:
            connection.execute(
                "INSERT INTO provider_usage(provider_id,day,requests,est_cost_usd) "
                "VALUES (?,?,?,?) "
                "ON CONFLICT(provider_id,day) DO UPDATE SET "
                "requests=provider_usage.requests+excluded.requests,"
                "est_cost_usd=provider_usage.est_cost_usd+excluded.est_cost_usd",
                (provider_id, day, requests, est_cost_usd),
            )
        return self.get_provider_usage(provider_id, day)

    def reserve_provider_usage(
        self,
        provider_id: str,
        day: str | None,
        limit: int,
        cost: float = 0.0,
    ) -> bool:
        """Atomically reserve one provider attempt under its daily limit."""
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise ValueError("provider_id must be non-empty")
        if day is None:
            day = datetime.now(timezone.utc).date().isoformat()
        if not isinstance(day, str) or not day.strip():
            raise ValueError("day must be non-empty")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        if isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost < 0:
            raise ValueError("cost must be a non-negative number")
        with self._write_transaction() as connection:
            row = connection.execute(
                "SELECT requests FROM provider_usage WHERE provider_id=? AND day=?",
                (provider_id, day),
            ).fetchone()
            current = int(row["requests"]) if row else 0
            if current >= limit:
                return False
            if row is None:
                connection.execute(
                    "INSERT INTO provider_usage(provider_id,day,requests,est_cost_usd) "
                    "VALUES (?,?,1,?)",
                    (provider_id, day, float(cost)),
                )
            else:
                connection.execute(
                    "UPDATE provider_usage SET requests=requests+1, "
                    "est_cost_usd=est_cost_usd+? WHERE provider_id=? AND day=?",
                    (float(cost), provider_id, day),
                )
            return True

    def get_provider_usage(
        self, provider_id: str, day: str | None = None
    ) -> tuple[int, float]:
        if day is None:
            day = datetime.now(timezone.utc).date().isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT requests,est_cost_usd FROM provider_usage "
                "WHERE provider_id=? AND day=?",
                (provider_id, day),
            ).fetchone()
        return (int(row["requests"]), float(row["est_cost_usd"])) if row else (0, 0.0)

    def record_consent(
        self,
        provider_id: str,
        data_class: str,
        granted: bool,
        terms_reviewed_at: str | None = None,
        terms_version: str | None = None,
    ):
        if data_class not in {"public", "project", "personal", "secret"}:
            raise ValueError("invalid data_class")
        if data_class == "secret":
            raise ValueError("secret consent is not permitted")
        now = utc_now_iso()
        if terms_reviewed_at is None:
            terms_reviewed_at = now
        if not isinstance(terms_reviewed_at, str) or not terms_reviewed_at.strip():
            raise ValueError("terms_reviewed_at is required")
        granted_at = now
        with self._write_transaction() as connection:
            connection.execute(
                "INSERT INTO consents "
                "(provider_id,data_class,granted,granted_at,terms_reviewed_at,terms_version) "
                "VALUES (?,?,?,?,?,?)",
                (provider_id, data_class, int(granted), granted_at, terms_reviewed_at, terms_version),
            )
            row = connection.execute(
                "SELECT id,provider_id,data_class,granted,granted_at,terms_reviewed_at,terms_version "
                "FROM consents WHERE id=last_insert_rowid()"
            ).fetchone()
        return dict(row) if row else None

    def get_consent(self, provider_id: str, data_class: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT granted FROM consents WHERE provider_id=? AND data_class=? "
                "ORDER BY id DESC LIMIT 1",
                (provider_id, data_class),
            ).fetchone()
        return bool(row and row["granted"])

    def list_consents(self, provider_id: str | None = None) -> list[dict]:
        with self._lock:
            if provider_id:
                rows = self._conn.execute(
                    "SELECT provider_id,data_class,granted,granted_at,terms_reviewed_at,terms_version "
                    "FROM consents WHERE provider_id=? ORDER BY id DESC LIMIT 200",
                    (provider_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT provider_id,data_class,granted,granted_at,terms_reviewed_at,terms_version "
                    "FROM consents ORDER BY id DESC LIMIT 200"
                ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _row_to_proposal(row: sqlite3.Row) -> Proposal:
        keys = row.keys()
        workspace_id = row["workspace_id"] if "workspace_id" in keys else None
        args = json.loads(row["args_json"]) if "args_json" in keys and row["args_json"] else {}
        return Proposal(
            id=row["id"],
            task_id=row["task_id"],
            step_id=row["step_id"],
            tool_name=row["tool_name"],
            tool_version=row["tool_version"],
            action_hash=row["action_hash"],
            summary=row["summary"],
            risk=row["risk"],
            data_class=row["data_class"],
            workspace_id=workspace_id,
            args=args,
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            approved_at=row["approved_at"],
            consumed_at=row["consumed_at"],
            rejected_at=row["rejected_at"],
        )

    def create_proposal(
        self,
        task_id: str,
        step_id: str,
        tool_name: str,
        tool_version: str,
        action_hash: str,
        summary: str,
        risk: str,
        data_class: str,
        expires_at: str,
        *,
        workspace_id: str | None = None,
        args: dict[str, Any] | None = None,
    ) -> Proposal:
        with self._write_transaction() as connection:
            task = connection.execute(
                "SELECT 1 FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            step = connection.execute(
                "SELECT 1 FROM task_steps WHERE task_id=? AND step_id=?",
                (task_id, step_id),
            ).fetchone()
            if task is None or step is None:
                raise TaskNotFoundError("Task or step not found")
            proposal_id = uuid.uuid4().hex
            now = utc_now_iso()
            args_json = canonical_json(args or {})
            connection.execute(
                "INSERT INTO proposals "
                "(id,task_id,step_id,tool_name,tool_version,action_hash,summary,risk,data_class,"
                "created_at,expires_at,approved_at,consumed_at,rejected_at,workspace_id,args_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    proposal_id,
                    task_id,
                    step_id,
                    tool_name,
                    tool_version,
                    action_hash,
                    summary,
                    risk,
                    data_class,
                    now,
                    expires_at,
                    None,
                    None,
                    None,
                    workspace_id,
                    args_json,
                ),
            )
            self._append_event_in_tx(
                connection,
                task_id,
                "proposal_created",
                {
                    "proposal_id": proposal_id,
                    "tool_name": tool_name,
                    "tool_version": tool_version,
                    "action_hash": action_hash,
                },
                step_id,
            )
        proposal = self.get_proposal(proposal_id)
        if proposal is None:
            raise TaskStoreError("Proposal creation failed")
        return proposal

    def get_proposal(self, proposal_id: str) -> Proposal | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM proposals WHERE id=?", (proposal_id,)
            ).fetchone()
        return self._row_to_proposal(row) if row else None

    def list_proposals(self, task_id: str | None = None) -> list[Proposal]:
        with self._lock:
            if task_id:
                rows = self._conn.execute(
                    "SELECT * FROM proposals WHERE task_id=? ORDER BY created_at",
                    (task_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM proposals ORDER BY created_at"
                ).fetchall()
        return [self._row_to_proposal(row) for row in rows]

    @staticmethod
    def _is_expired(expires_at: str) -> bool:
        try:
            expires = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            return expires <= now
        except (TypeError, ValueError):
            return True

    def approve_proposal(
        self, proposal_id: str, *, confirm_destructive: bool = False
    ) -> Proposal:
        with self._write_transaction() as connection:
            row = connection.execute(
                "SELECT * FROM proposals WHERE id=?", (proposal_id,)
            ).fetchone()
            if row is None:
                raise TaskNotFoundError("Proposal not found")
            proposal = self._row_to_proposal(row)
            if proposal.rejected_at is not None:
                raise TaskStoreError("Proposal is rejected")
            if proposal.consumed_at is not None:
                raise TaskStoreError("Proposal is consumed")
            if self._is_expired(proposal.expires_at):
                raise TaskStoreError("Proposal is expired")
            if proposal.risk == "destructive" and confirm_destructive is not True:
                raise TaskStoreError("Destructive approval requires confirmation")
            if proposal.approved_at is None:
                now = utc_now_iso()
                connection.execute(
                    "UPDATE proposals SET approved_at=? WHERE id=?",
                    (now, proposal_id),
                )
                self._append_event_in_tx(
                    connection,
                    proposal.task_id,
                    "proposal_approved",
                    {"proposal_id": proposal_id},
                    proposal.step_id,
                )
        approved = self.get_proposal(proposal_id)
        if approved is None:
            raise TaskStoreError("Proposal lookup failed")
        return approved

    def reject_proposal(self, proposal_id: str) -> Proposal:
        with self._write_transaction() as connection:
            row = connection.execute(
                "SELECT * FROM proposals WHERE id=?", (proposal_id,)
            ).fetchone()
            if row is None:
                raise TaskNotFoundError("Proposal not found")
            proposal = self._row_to_proposal(row)
            if proposal.approved_at is not None or proposal.consumed_at is not None:
                raise TaskStoreError("Approved or consumed proposal cannot be rejected")
            if proposal.rejected_at is not None:
                return proposal
            now = utc_now_iso()
            connection.execute(
                "UPDATE proposals SET rejected_at=? WHERE id=?",
                (now, proposal_id),
            )
            self._append_event_in_tx(
                connection,
                proposal.task_id,
                "proposal_rejected",
                {"proposal_id": proposal_id},
                proposal.step_id,
            )
        rejected = self.get_proposal(proposal_id)
        if rejected is None:
            raise TaskStoreError("Proposal lookup failed")
        return rejected

    def verify_proposal_hash(self, proposal_id: str, action_hash: str) -> bool:
        proposal = self.get_proposal(proposal_id)
        return proposal is not None and proposal.action_hash == action_hash

    def consume_proposal(
        self,
        proposal_id: str,
        presented_action_hash: str,
        tool_name: str,
        tool_version: str,
    ):
        with self._write_transaction() as connection:
            row = connection.execute(
                "SELECT * FROM proposals WHERE id=?", (proposal_id,)
            ).fetchone()
            if row is None:
                raise TaskNotFoundError("Proposal not found")
            proposal = self._row_to_proposal(row)
            if proposal.rejected_at is not None:
                raise TaskStoreError("Proposal is rejected")
            if proposal.consumed_at is not None:
                raise TaskStoreError("Proposal is already consumed")
            if proposal.approved_at is None:
                raise TaskStoreError("Proposal is not approved")
            if self._is_expired(proposal.expires_at):
                raise TaskStoreError("Proposal is expired")
            if presented_action_hash != proposal.action_hash:
                raise TaskStoreError("Action hash mismatch")
            if tool_name != proposal.tool_name or tool_version != proposal.tool_version:
                raise TaskStoreError("Tool identity mismatch")
            now = utc_now_iso()
            connection.execute(
                "UPDATE proposals SET consumed_at=? WHERE id=?",
                (now, proposal_id),
            )
            self._append_event_in_tx(
                connection,
                proposal.task_id,
                "proposal_consumed",
                {"proposal_id": proposal_id},
                proposal.step_id,
            )
        if proposal.workspace_id is None:
            raise TaskStoreError("Proposal workspace is missing")
        from aegis.tool_specs import AuthorizationToken
        return AuthorizationToken(
            proposal_id=proposal.id,
            tool_name=proposal.tool_name,
            tool_version=proposal.tool_version,
            action_hash=proposal.action_hash,
            risk=proposal.risk,
            data_class=proposal.data_class,
            workspace_id=proposal.workspace_id,
            issued_at=proposal.approved_at or utc_now_iso(),
            expires_at=proposal.expires_at,
        )
