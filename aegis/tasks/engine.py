"""Task engine: state transitions, caps, workspace serialization, recovery."""
from __future__ import annotations

from typing import Callable, Literal

from .models import (
    ACTIVE_TASK_STATUSES,
    TERMINAL_TASK_STATUSES,
    StepIntent,
    Task,
    utc_now_iso,
    validate_step_transition,
)
from .store import TaskNotFoundError, TaskStore, InvalidTransitionError

MAX_STEPS_PER_TASK = 50

TERMINAL_STATUSES = {"completed", "partial", "failed", "cancelled"}


class TaskEngineError(Exception):
    """Base error for task engine operations."""


class TaskConflictError(TaskEngineError):
    """Another active task exists for the same workspace."""


class TaskCapExceededError(TaskEngineError):
    """Task exceeded configured caps."""


class TaskEngine:
    def __init__(self, store: TaskStore) -> None:
        self.store = store

    # ---------------- task creation / steps ----------------

    def create_task(self, kind: str, workspace_id: str, inputs: dict) -> Task:
        return self.store.create_task(kind, workspace_id, inputs)

    def add_step(
        self,
        task_id: str,
        step_id: str,
        order_index: int,
        tool_name: str,
        tool_version: str,
        args: dict,
        risk: str,
        data_class: str,
    ):
        if self.store.count_steps(task_id) >= MAX_STEPS_PER_TASK:
            raise TaskCapExceededError(
                f"Task {task_id} already has {MAX_STEPS_PER_TASK} steps"
            )
        return self.store.add_step(
            task_id,
            step_id,
            order_index,
            tool_name,
            tool_version,
            args,
            risk,
            data_class,
        )

    # ---------------- state transitions ----------------

    def start_task(self, task_id: str) -> Task:
        task = self.store.get_task(task_id)
        if task is None:
            raise TaskNotFoundError(f"Task not found: {task_id}")

        for other in self.store.list_tasks():
            if (
                other.id != task_id
                and other.workspace_id == task.workspace_id
                and other.status in {
                    "awaiting_approval",
                    "running",
                    "verifying",
                    "paused",
                    "paused_unknown",
                }
            ):
                raise TaskConflictError(
                    f"Workspace {task.workspace_id} already has active task {other.id}"
                )

        return self.store.transition_task(task_id, "running")

    def finish_task(
        self,
        task_id: str,
        final_status: Literal["completed", "partial", "failed"],
        *,
        result: dict | None = None,
        error_class: str | None = None,
        error_summary: str | None = None,
    ) -> Task:
        if final_status not in {"completed", "partial", "failed"}:
            raise ValueError("final_status must be completed, partial, or failed")
        task = self.store.get_task(task_id)
        if task is None:
            raise TaskNotFoundError(f"Task not found: {task_id}")
        if final_status in {"completed", "partial"} and task.status != "verifying":
            raise InvalidTransitionError(
                f"{final_status} requires task status verifying"
            )
        if final_status == "failed" and task.status not in ACTIVE_TASK_STATUSES:
            raise InvalidTransitionError("failed requires an active task")
        return self.store.transition_task(
            task_id,
            final_status,
            result=result,
            error_class=error_class,
            error_summary=error_summary,
        )

    def cancel_task(self, task_id: str) -> Task:
        task = self.store.get_task(task_id)
        if task is None:
            raise TaskNotFoundError(f"Task not found: {task_id}")
        if task.status in TERMINAL_STATUSES:
            raise InvalidTransitionError(
                f"Task {task_id} is already terminal ({task.status})"
            )
        open_intents = [
            intent for intent in self.store.get_open_intents(task_id)
        ]
        running_side_effect = any(
            step.status == "running"
            and step.risk in {"write", "external", "destructive"}
            for step in self.store.get_steps(task_id)
        )
        if open_intents or running_side_effect:
            return self.store.request_cancellation(task_id)
        return self.store.transition_task(task_id, "cancelled")

    # ---------------- step lifecycle ----------------

    def mark_step_running(
        self, task_id: str, step_id: str, intent_id: str | None = None
    ):
        task = self.store.get_task(task_id)
        if task is None or task.status != "running":
            raise TaskEngineError("task must exist and be running")
        step = self.store.get_step(task_id, step_id)
        if step is None:
            raise TaskNotFoundError(f"Step not found: {task_id}/{step_id}")
        if step.status != "pending":
            raise TaskEngineError("step must be pending")
        try:
            validate_step_transition(step.status, "running")
        except ValueError as exc:
            raise TaskEngineError(str(exc)) from exc
        now = utc_now_iso()
        self.store.update_step(
            task_id,
            step_id,
            status="running",
            started_at=now,
            intent_id=intent_id,
            event_type="step_started",
            event_payload={
                "tool_name": step.tool_name,
                "args_hash": step.args_hash,
                "risk": step.risk,
                "data_class": step.data_class,
                "intent_id": intent_id,
            },
        )
        return self.store.get_step(task_id, step_id)

    def complete_step(
        self,
        task_id: str,
        step_id: str,
        status: str = "verified",
        *,
        result_summary: dict | None = None,
        verification: dict | None = None,
    ):
        if status not in {"executed", "verified", "unverified", "failed", "skipped"}:
            raise ValueError("invalid step completion status")
        step = self.store.get_step(task_id, step_id)
        if step is None:
            raise TaskNotFoundError(f"Step not found: {task_id}/{step_id}")
        try:
            validate_step_transition(step.status, status)
        except ValueError as exc:
            raise TaskEngineError(str(exc)) from exc
        return self.store.complete_step(
            task_id,
            step_id,
            status,
            result_summary=result_summary,
            verification=verification,
        )

    def create_step_intent(
        self,
        task_id: str,
        step_id: str,
        action_hash: str,
        *,
        idempotency_key: str | None = None,
        retry_safe: bool = False,
        idempotency: str = "unsupported",
    ) -> StepIntent:
        if self.store.get_step(task_id, step_id) is None:
            raise TaskNotFoundError(f"Step not found: {task_id}/{step_id}")
        if idempotency == "supported":
            if not idempotency_key:
                raise TaskEngineError(
                    "supported idempotency requires an idempotency_key"
                )
            existing = self.store.find_intent_by_idempotency(
                task_id, step_id, idempotency_key
            )
            if existing is not None:
                if existing.reconciled_at is None or existing.reconcile_outcome == "completed":
                    return existing
        elif idempotency != "unsupported":
            raise TaskEngineError("invalid idempotency mode")
        if idempotency_key is not None and idempotency == "unsupported":
            raise TaskEngineError(
                "unsupported idempotency does not accept an idempotency_key"
            )
        if self.store.count_open_intents(task_id, step_id):
            raise TaskEngineError("an open intent already exists for this step")
        return self.store.create_intent(
            task_id,
            step_id,
            action_hash,
            idempotency_key=idempotency_key,
            retry_safe=retry_safe,
            idempotency=idempotency,
        )

    # ---------------- recovery / reconciliation ----------------

    def recover(
        self,
        reconcile_hooks: dict[str, Callable[[StepIntent], str]] | None = None,
    ) -> list[Task]:
        hooks = reconcile_hooks or {}
        open_intents = self.store.get_open_intents()
        affected: set[str] = set()

        for intent in open_intents:
            task = self.store.get_task(intent.task_id)
            if task is None or task.status in TERMINAL_STATUSES:
                continue
            step = self.store.get_step(intent.task_id, intent.step_id)
            tool_name = step.tool_name if step else ""
            hook = hooks.get(tool_name)
            if hook is not None:
                outcome = hook(intent)
            else:
                outcome = "unknown"
            if outcome not in {"completed", "not_applied", "unknown"}:
                outcome = "unknown"

            self.store.reconcile_intent(intent.id, outcome)

            if outcome == "completed":
                if step is not None and step.status == "running":
                    self.store.complete_step(
                        intent.task_id,
                        intent.step_id,
                        "executed",
                        verification={"reconciled": "completed"},
                    )
                reconciled_step = self.store.get_step(
                    intent.task_id, intent.step_id
                )
                if reconciled_step is not None:
                    try:
                        validate_step_transition(
                            reconciled_step.status, "verified"
                        )
                    except ValueError as exc:
                        raise TaskEngineError(str(exc)) from exc
                    self.store.update_step(
                        intent.task_id,
                        intent.step_id,
                        status="verified",
                        finished_at=utc_now_iso(),
                        verification={"reconciled": "completed"},
                        event_type="step_verified",
                        event_payload={"reconciled": "completed"},
                    )
            elif outcome == "not_applied":
                if step is not None and step.status == "running":
                    try:
                        validate_step_transition(step.status, "unknown")
                    except ValueError as exc:
                        raise TaskEngineError(str(exc)) from exc
                    self.store.update_step(
                        intent.task_id,
                        intent.step_id,
                        status="unknown",
                        event_type="step_unknown",
                        event_payload={"reason": "reconciled_not_applied"},
                    )
                current = self.store.get_step(intent.task_id, intent.step_id)
                if current is not None:
                    try:
                        validate_step_transition(current.status, "pending")
                    except ValueError as exc:
                        raise TaskEngineError(str(exc)) from exc
                if intent.retry_safe:
                    self.store.update_step(
                        intent.task_id,
                        intent.step_id,
                        status="pending",
                        started_at=None,
                        finished_at=None,
                        event_type="step_reset",
                        event_payload={"reason": "reconciled_not_applied"},
                    )
                else:
                    if step is not None:
                        try:
                            validate_step_transition(step.status, "unknown")
                        except ValueError as exc:
                            raise TaskEngineError(str(exc)) from exc
                    self.store.update_step(
                        intent.task_id,
                        intent.step_id,
                        status="pending",
                        started_at=None,
                        finished_at=None,
                        event_type="retry_blocked",
                        event_payload={"reason": "retry_safe_false"},
                    )
                    task = self.store.get_task(intent.task_id)
                    if task is not None and task.status in {"running", "verifying"}:
                        self.store.transition_task(intent.task_id, "paused")
            else:
                self.store.update_step(
                    intent.task_id,
                    intent.step_id,
                    status="unknown",
                    event_type="step_unknown",
                    event_payload={"reason": "reconcile_unknown"},
                )
            affected.add(intent.task_id)

        for tid in affected:
            task = self.store.get_task(tid)
            if task is None:
                continue
            steps = self.store.get_steps(tid)
            if task.cancel_requested_at and not self.store.get_open_intents(tid):
                if task.status not in TERMINAL_STATUSES:
                    self.store.transition_task(tid, "cancelled")
                continue
            if any(s.status == "unknown" for s in steps):
                if task.status in {"running", "verifying"}:
                    self.store.transition_task(tid, "paused_unknown")
            elif task.status in {"running", "verifying"}:
                if task.status in {"running", "verifying"}:
                    self.store.transition_task(tid, "paused")

        # Any running/verifying task without an open intent: pause for user resume
        for task in self.store.list_tasks():
            if (
                task.status in {"running", "verifying"}
                and task.id not in affected
            ):
                self.store.transition_task(task.id, "paused")

        return [self.store.get_task(tid) for tid in affected]  # type: ignore[misc]

    def resolve_paused_unknown(
        self,
        task_id: str,
        assumed: Literal["completed", "not_applied"],
        step_id: str | None = None,
    ) -> Task:
        if assumed not in {"completed", "not_applied"}:
            raise ValueError("assumed must be completed or not_applied")
        task = self.store.get_task(task_id)
        if task is None:
            raise TaskNotFoundError(f"Task not found: {task_id}")
        if task.status != "paused_unknown":
            raise InvalidTransitionError("task is not paused_unknown")

        unknown_steps = [
            step for step in self.store.get_steps(task_id) if step.status == "unknown"
        ]
        if step_id is None:
            if len(unknown_steps) != 1:
                raise TaskEngineError(
                    "step_id is required when multiple unknown steps exist"
                )
            step_id = unknown_steps[0].step_id
        if not any(step.step_id == step_id for step in unknown_steps):
            raise TaskEngineError("step is not unknown")
        try:
            validate_step_transition(
                "unknown", "verified" if assumed == "completed" else "pending"
            )
        except ValueError as exc:
            raise TaskEngineError(str(exc)) from exc

        if assumed == "completed":
            self.store.update_step(
                task_id,
                step_id,
                status="verified",
                finished_at=utc_now_iso(),
                verification={"user_resolved": "completed"},
                event_type="unknown_resolved",
                event_payload={"step_id": step_id, "assumed": assumed},
            )
        else:
            self.store.update_step(
                task_id,
                step_id,
                status="pending",
                started_at=None,
                finished_at=None,
                event_type="unknown_resolved",
                event_payload={"step_id": step_id, "assumed": assumed},
            )

        remaining = [
            step for step in self.store.get_steps(task_id) if step.status == "unknown"
        ]
        if remaining:
            return self.store.get_task(task_id)  # type: ignore[return-value]
        return self.store.transition_task(task_id, "paused")