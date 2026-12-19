"""AEGIS persistent task engine package."""

from .models import (
    Task,
    TaskStep,
    StepIntent,
    TaskEvent,
    TaskStatus,
    StepStatus,
    IntentOutcome,
    canonical_json,
    canonical_sha256,
    utc_now_iso,
    validate_transition,
    VALID_TASK_TRANSITIONS,
)
from .store import (
    TaskStore,
    TaskStoreError,
    TaskNotFoundError,
    InvalidTransitionError,
)
from .engine import (
    TaskEngine,
    TaskEngineError,
    TaskConflictError,
    TaskCapExceededError,
    MAX_STEPS_PER_TASK,
)

__all__ = [
    "Task",
    "TaskStep",
    "StepIntent",
    "TaskEvent",
    "TaskStatus",
    "StepStatus",
    "IntentOutcome",
    "canonical_json",
    "canonical_sha256",
    "utc_now_iso",
    "validate_transition",
    "VALID_TASK_TRANSITIONS",
    "TaskStore",
    "TaskStoreError",
    "TaskNotFoundError",
    "InvalidTransitionError",
    "TaskEngine",
    "TaskEngineError",
    "TaskConflictError",
    "TaskCapExceededError",
    "MAX_STEPS_PER_TASK",
]