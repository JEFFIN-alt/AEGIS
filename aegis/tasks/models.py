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
        "completed",
        "partial",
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
        "completed",
        "partial",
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


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def validate_transition(current: str, new: str) -> None:
    if new not in VALID_TASK_TRANSITIONS.get(current, set()):
        raise ValueError(f"Invalid task transition: {current} -> {new}")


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