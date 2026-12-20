"""Task engine: state transitions, caps, workspace serialization, recovery."""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Literal

from .models import (
    ACTIVE_TASK_STATUSES,
    TERMINAL_TASK_STATUSES,
    VALID_STEP_TRANSITIONS,
    StepIntent,
    Task,
    utc_now_iso,
    validate_step_transition,
)
from .store import (
    InvalidStepTransitionError,
    InvalidTransitionError,
    TaskNotFoundError,
    TaskStore,
    TaskStoreError,
)

MAX_STEPS_PER_TASK = 50

TERMINAL_STATUSES = {"completed", "partial", "failed", "cancelled"}


class TaskEngineError(Exception):
    """Base error for task engine operations."""


class TaskConflictError(TaskEngineError):
    """Another active task exists for the same workspace."""


class TaskCapExceededError(TaskEngineError):
    """Task exceeded configured caps."""


class TaskEngine:
    def __init__(
        self,
        store: TaskStore,
        workspace_resolver: Callable[[str], Path] | None = None,
    ) -> None:
        self.store = store
        self.workspace_resolver = workspace_resolver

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

    def transition_step(
        self,
        task_id: str,
        step_id: str,
        status: str,
        *,
        result_summary: dict | None = None,
        verification: dict | None = None,
        event_type: str | None = None,
        event_payload: dict | None = None,
    ):
        """Transition a step through VALID_STEP_TRANSITIONS at the store boundary."""
        return self.store.transition_step(
            task_id,
            step_id,
            status,
            result_summary=result_summary,
            verification=verification,
            event_type=event_type,
            event_payload=event_payload,
        )

    def complete_step(
        self,
        task_id: str,
        step_id: str,
        status: str = "executed",
        *,
        result_summary: dict | None = None,
        verification: dict | None = None,
    ):
        """Complete a running step to a status allowed from running.

        Only transitions permitted by VALID_STEP_TRANSITIONS["running"]
        (executed, failed, unknown) are allowed here. Subsequent verification
        transitions (e.g., executed -> verified) must use transition_step().
        """
        step = self.store.get_step(task_id, step_id)
        if step is None:
            raise TaskNotFoundError(f"Step not found: {task_id}/{step_id}")
        if step.status != "running":
            raise TaskEngineError(
                f"complete_step requires step status running, got {step.status}"
            )
        if status not in VALID_STEP_TRANSITIONS["running"]:
            raise TaskEngineError(
                f"Invalid step transition from running: running -> {status}"
            )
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
        proposal_id: str | None = None,
    ) -> StepIntent:
        """Create or atomically reuse a step intent under idempotency rules.

        - idempotency="supported": requires a non-empty idempotency_key. If an
          intent for (task_id, step_id, idempotency_key) already exists and is
          open or reconciled "completed", that existing intent is returned.
        - idempotency="unsupported": rejects any idempotency_key.
        - A second open intent for the same (task_id, step_id) is rejected.
        """
        try:
            return self.store.create_intent(
                task_id,
                step_id,
                action_hash,
                idempotency_key=idempotency_key,
                retry_safe=retry_safe,
                idempotency=idempotency,
                proposal_id=proposal_id,
            )
        except TaskNotFoundError:
            raise
        except (TaskStoreError, ValueError) as exc:
            raise TaskEngineError(str(exc)) from exc

    def begin_authorized_execution(
        self,
        guardian,
        proposal_id: str,
        presented_args: dict,
        workspace_id: str,
        spec,
    ):
        """Delegate the atomic proposal/intent/running transition to Guardian."""
        try:
            return guardian.begin_execution(
                proposal_id, presented_args, workspace_id, spec
            )
        except TaskStoreError as exc:
            raise TaskEngineError(str(exc)) from exc

    def finalize_authorized_execution(
        self,
        task_id: str,
        step_id: str,
        intent_id: str,
        outcome: str,
        *,
        result_summary: dict | None = None,
        verification: dict | None = None,
        task_result: dict | None = None,
        final_status: str = "completed",
        error_class: str | None = None,
        error_summary: str | None = None,
    ) -> Task:
        return self.store.finalize_authorized_execution(
            task_id,
            step_id,
            intent_id,
            outcome,
            result_summary=result_summary,
            verification=verification,
            task_result=task_result,
            final_status=final_status,
            error_class=error_class,
            error_summary=error_summary,
        )

    # ---------------- recovery / reconciliation ----------------

    def recover(
        self,
        reconcile_hooks: dict[str, Callable[[StepIntent], str]] | None = None,
    ) -> list[Task]:
        if reconcile_hooks is None:
            from .reconcile import default_reconcile_hooks

            hooks = default_reconcile_hooks(self.store, self.workspace_resolver)
        else:
            hooks = reconcile_hooks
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

            # Recovery uses the same atomic finalization boundary as normal
            # execution.  A process crash cannot leave a reconciled intent and
            # an unrelated step status in two different transactions.
            try:
                self.store.finalize_authorized_execution(
                    intent.task_id,
                    intent.step_id,
                    intent.id,
                    outcome,
                    verification={"reconciled": outcome},
                )
            except (InvalidStepTransitionError, InvalidTransitionError) as exc:
                raise TaskEngineError(str(exc)) from exc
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
                if steps and all(
                    step.status in {"verified", "unverified", "failed", "skipped"}
                    for step in steps
                ):
                    if task.status == "running":
                        self.store.transition_task(tid, "verifying")
                    final_status = (
                        "partial"
                        if any(step.status in {"unverified", "failed"} for step in steps)
                        else "completed"
                    )
                    self.store.transition_task(tid, final_status)
                else:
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
        target_status = "verified" if assumed == "completed" else "pending"
        try:
            validate_step_transition("unknown", target_status)
        except ValueError as exc:
            raise TaskEngineError(str(exc)) from exc

        if assumed == "completed":
            self.store.transition_step(
                task_id,
                step_id,
                "verified",
                finished_at=utc_now_iso(),
                verification={"user_resolved": "completed"},
                event_type="unknown_resolved",
                event_payload={"step_id": step_id, "assumed": assumed},
            )
        else:
            self.store.transition_step(
                task_id,
                step_id,
                "pending",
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
