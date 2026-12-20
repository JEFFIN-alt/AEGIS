"""AEGIS Task Engine data models and deterministic state helpers."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

TaskStatus = Literal[
    "draft",
    "awaiting_approval",
    "running",
    "verifying",
    "completed",
    "partial",
    "failed",
    "cancelled",
    "paused",
    "paused_unknown",
]

StepStatus = Literal[
    "pending",
    "running",
    "executed",
    "verified",
    "unverified",
    "failed",
    "skipped",
    "unknown",
]

IntentOutcome = Literal["completed", "not_applied", "unknown"]

VALID_TASK_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"awaiting_approval", "running", "cancelled", "failed"},
    "awaiting_approval": {"running", "cancelled", "failed", "draft"},
    "running": {
        "verifying",
        "awaiting_approval",
        "failed",
        "cancelled",
        "paused",
        "paused_unknown",
    },
    "verifying": {
        "completed",
        "partial",
        "failed",
        "running",
        "paused",
        "paused_unknown",
        "cancelled",
    },
    "paused": {"running", "cancelled", "failed", "paused_unknown"},
    "paused_unknown": {
        "failed",
        "cancelled",
        "running",
        "paused",
    },
    "completed": set(),
    "partial": set(),
    "failed": set(),
    "cancelled": set(),
}

VALID_STEP_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"running", "skipped"},
    "running": {"executed", "failed", "unknown"},
    "executed": {"verified", "unverified", "failed"},
    "unknown": {"pending", "verified", "failed"},
    "verified": set(),
    "unverified": set(),
    "failed": set(),
    "skipped": set(),
}

TERMINAL_TASK_STATUSES = {"completed", "partial", "failed", "cancelled"}
TERMINAL_STEP_STATUSES = {"verified", "unverified", "failed", "skipped"}
ACTIVE_TASK_STATUSES = {
    "draft",
    "awaiting_approval",
    "running",
    "verifying",
    "paused",
    "paused_unknown",
}

MAX_INPUTS_BYTES = 65_536
MAX_ARGS_BYTES = 65_536
MAX_EVENT_PAYLOAD_BYTES = 65_536


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def is_terminal_step_status(status: str) -> bool:
    return status in TERMINAL_STEP_STATUSES


def validate_transition(current: str, new: str) -> None:
    if current not in VALID_TASK_TRANSITIONS:
        raise ValueError(f"Unknown task status: {current}")
    if new not in VALID_TASK_TRANSITIONS:
        raise ValueError(f"Unknown task status: {new}")
    if new not in VALID_TASK_TRANSITIONS[current]:
        raise ValueError(f"Invalid task transition: {current} -> {new}")


def validate_step_transition(current: str, new: str) -> None:
    if current not in VALID_STEP_TRANSITIONS:
        raise ValueError(f"Unknown step status: {current}")
    if new not in VALID_STEP_TRANSITIONS:
        raise ValueError(f"Unknown step status: {new}")
    if new not in VALID_STEP_TRANSITIONS[current]:
        raise ValueError(f"Invalid step transition: {current} -> {new}")


@dataclass(frozen=True)
class Task:
    id: str
    kind: str
    status: str
    workspace_id: str
    inputs: dict[str, Any]
    result: dict[str, Any] | None
    error_class: str | None
    error_summary: str | None
    created_at: str
    updated_at: str
    cancel_requested_at: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("task id must be non-empty")
        if not isinstance(self.kind, str) or not self.kind.strip():
            raise ValueError("task kind must be non-empty")
        if not isinstance(self.workspace_id, str) or not self.workspace_id.strip():
            raise ValueError("workspace_id must be non-empty")


@dataclass(frozen=True)
class TaskStep:
    task_id: str
    step_id: str
    order_index: int
    tool_name: str
    tool_version: str
    args: dict[str, Any]
    args_hash: str
    risk: str
    data_class: str
    status: str
    result_summary: dict[str, Any] | None
    verification: dict[str, Any] | None
    intent_id: str | None
    started_at: str | None
    finished_at: str | None

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("task_id must be non-empty")
        if not isinstance(self.step_id, str) or not self.step_id.strip():
            raise ValueError("step_id must be non-empty")
        if not isinstance(self.tool_name, str) or not self.tool_name.strip():
            raise ValueError("tool_name must be non-empty")


@dataclass(frozen=True)
class StepIntent:
    id: str
    task_id: str
    step_id: str
    action_hash: str
    idempotency_key: str | None
    retry_safe: bool
    idempotency: str
    created_at: str
    reconciled_at: str | None
    reconcile_outcome: str | None
    proposal_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("intent id must be non-empty")
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("task_id must be non-empty")
        if not isinstance(self.step_id, str) or not self.step_id.strip():
            raise ValueError("step_id must be non-empty")


@dataclass(frozen=True)
class TaskEvent:
    id: int
    task_id: str
    ts: str
    event_type: str
    step_id: str | None
    payload: dict[str, Any]
    prev_hash: str | None
    this_hash: str

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("task_id must be non-empty")


@dataclass(frozen=True)
class Proposal:
    id: str
    task_id: str
    step_id: str
    tool_name: str
    tool_version: str
    action_hash: str
    summary: str
    risk: str
    data_class: str
    workspace_id: str | None
    args: dict[str, Any]
    created_at: str
    expires_at: str
    approved_at: str | None
    consumed_at: str | None
    rejected_at: str | None
