"""Task engine: state transitions, caps, workspace serialization, recovery."""
from __future__ import annotations

from typing import Callable, Literal

from .models import StepIntent, Task, utc_now_iso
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
                and other.status in {"running", "verifying"}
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
        now = utc_now_iso()
        self.store.update_step(
            task_id,
            step_id,
            status="running",
            started_at=now,
            intent_id=intent_id,
        )
        self.store.append_event(
            task_id,
            "step_started",
            {
                "tool_name": step.tool_name,
                "args_hash": step.args_hash,
                "risk": step.risk,
                "data_class": step.data_class,
                "intent_id": intent_id,
            },
            step_id=step_id,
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
        if self.store.get_step(task_id, step_id) is None:
            raise TaskNotFoundError(f"Step not found: {task_id}/{step_id}")
        now = utc_now_iso()
        self.store.update_step(
            task_id,
            step_id,
            status=status,
            finished_at=now,
            result_summary=result_summary,
            verification=verification,
        )
        self.store.append_event(
            task_id,
            "step_completed",
            {"status": status, "verification": verification},
            step_id=step_id,
        )
        return self.store.get_step(task_id, step_id)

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
                self.store.update_step(
                    intent.task_id,
                    intent.step_id,
                    status="verified",
                    finished_at=utc_now_iso(),
                    verification={"reconciled": "completed"},
                )
                self.store.append_event(
                    intent.task_id,
                    "step_verified",
                    {"reconciled": "completed"},
                    step_id=intent.step_id,
                )
            elif outcome == "not_applied":
                self.store.update_step(
                    intent.task_id,
                    intent.step_id,
                    status="pending",
                    started_at=None,
                    finished_at=None,
                )
                self.store.append_event(
                    intent.task_id,
                    "step_reset",
                    {"reason": "reconciled_not_applied"},
                    step_id=intent.step_id,
                )
            else:
                self.store.update_step(
                    intent.task_id, intent.step_id, status="unknown"
                )
                self.store.append_event(
                    intent.task_id,
                    "step_unknown",
                    {"reason": "reconcile_unknown"},
                    step_id=intent.step_id,
                )
            affected.add(intent.task_id)

        for tid in affected:
            task = self.store.get_task(tid)
            if task is None:
                continue
            steps = self.store.get_steps(tid)
            if any(s.status == "unknown" for s in steps):
                if task.status in {"running", "verifying"}:
                    self.store.transition_task(tid, "paused_unknown")
            else:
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
        self, task_id: str, assumed: Literal["completed", "not_applied"]
    ) -> Task:
        if assumed not in {"completed", "not_applied"}:
            raise ValueError("assumed must be completed or not_applied")
        task = self.store.get_task(task_id)
        if task is None:
            raise TaskNotFoundError(f"Task not found: {task_id}")
        if task.status != "paused_unknown":
            raise InvalidTransitionError("task is not paused_unknown")

        for step in self.store.get_steps(task_id):
            if step.status == "unknown":
                if assumed == "completed":
                    self.store.update_step(
                        task_id,
                        step.step_id,
                        status="verified",
                        finished_at=utc_now_iso(),
                        verification={"user_resolved": "completed"},
                    )
                else:
                    self.store.update_step(
                        task_id,
                        step.step_id,
                        status="pending",
                        started_at=None,
                        finished_at=None,
                    )

        self.store.append_event(
            task_id, "unknown_resolved", {"assumed": assumed}
        )
        return self.store.transition_task(task_id, "paused")