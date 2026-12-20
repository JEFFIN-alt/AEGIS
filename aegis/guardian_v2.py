from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Callable

from .guardian import PermissionDenied, Policy
from .tasks.models import Proposal, StepIntent
from .tasks.store import TaskStore
from .tool_specs import (
    AuthorizationToken,
    ToolSpec,
    calculate_action_hash,
    deterministic_summary,
    validate_args,
)


class Decision(str, Enum):
    ALLOW = "ALLOW"
    REQUIRE_PROPOSAL = "REQUIRE_PROPOSAL"
    DENY = "DENY"


@dataclass(frozen=True)
class ExecutionContext:
    proposal: Proposal
    intent: StepIntent
    token: AuthorizationToken


class GuardianV2:
    def __init__(
        self,
        store: TaskStore,
        policy: Policy,
        workspace_resolver: Callable[[str], Path] | None = None,
    ) -> None:
        self.store = store
        self.policy = policy
        self.workspace_resolver = workspace_resolver

    def classify(self, spec: ToolSpec, args: dict, workspace_id: str | None) -> Decision:
        if spec.data_class == "secret" and spec.risk == "external":
            return Decision.DENY
        if spec.risk == "read":
            if spec.workspace_scope == "required" and not workspace_id:
                return Decision.DENY
            return Decision.ALLOW
        return Decision.REQUIRE_PROPOSAL

    @staticmethod
    def check_workspace(workspace_root: Path, rel_path: str) -> Path:
        if workspace_root.is_symlink():
            raise PermissionDenied("Workspace root symlinks are forbidden")
        if hasattr(os.path, "isjunction") and os.path.isjunction(str(workspace_root)):
            raise PermissionDenied("Workspace root junctions are forbidden")

        root = workspace_root.resolve(strict=False)
        if not isinstance(rel_path, str) or not rel_path:
            raise PermissionDenied("Workspace-relative path is required")
        if "\x00" in rel_path:
            raise PermissionDenied("Workspace-relative path contains NUL")
        if rel_path.strip() != rel_path:
            raise PermissionDenied("Workspace-relative path has unsupported whitespace")

        rel = Path(rel_path)
        if rel.is_absolute() or rel.anchor:
            raise PermissionDenied("Absolute workspace-relative path is forbidden")

        reserved = {
            "CON", "PRN", "AUX", "NUL",
            "COM1", "COM2", "COM3", "COM4",
            "LPT1", "LPT2", "LPT3", "LPT4",
        }

        current = root
        for part in rel.parts:
            if part in ("", ".", ".."):
                raise PermissionDenied("Path traversal components are forbidden")
            stem = part.split(".", 1)[0].upper()
            if stem in reserved:
                raise PermissionDenied("Reserved workspace name")
            current = current / part
            if current.is_symlink():
                raise PermissionDenied("Symlinks are forbidden")
            if hasattr(os.path, "isjunction") and os.path.isjunction(str(current)):
                raise PermissionDenied("Junctions are forbidden")

        candidate = current.resolve(strict=False)
        if not candidate.is_relative_to(root) or candidate == root:
            raise PermissionDenied("Path escapes workspace")
        return candidate

    def _workspace_root(self, workspace_id: str) -> Path:
        if self.workspace_resolver is None:
            raise PermissionDenied("Workspace resolver is unavailable")
        root = self.workspace_resolver(workspace_id)
        if not isinstance(root, Path):
            root = Path(root)
        return root

    def propose(
        self,
        task_id: str,
        step_id: str,
        workspace_id: str,
        spec: ToolSpec,
        args: dict,
        expires_at: str | None = None,
    ):
        validated = validate_args(spec, args)
        normalized = validated.model_dump()
        if spec.workspace_scope == "required":
            root = self._workspace_root(workspace_id)
            rel_path = normalized.get("path")
            if not isinstance(rel_path, str):
                raise PermissionDenied("Tool requires a workspace-relative path")
            self.check_workspace(root, rel_path)
        if self.classify(spec, normalized, workspace_id) == Decision.DENY:
            raise PermissionDenied("Guardian denied the action")
        action_hash = calculate_action_hash(
            spec.name,
            spec.version,
            normalized,
            workspace_id,
            spec.data_class,
            spec.risk,
        )
        summary = deterministic_summary(spec, validated)
        if expires_at is None:
            expires_at = (
                datetime.now(timezone.utc) + timedelta(minutes=15)
            ).isoformat()
        return self.store.create_proposal(
            task_id,
            step_id,
            spec.name,
            spec.version,
            action_hash,
            summary,
            spec.risk,
            spec.data_class,
            expires_at,
            workspace_id=workspace_id,
            args=normalized,
        )

    def approve(self, proposal_id: str, *, confirm_destructive: bool = False):
        return self.store.approve_proposal(
            proposal_id, confirm_destructive=confirm_destructive
        )

    def reject(self, proposal_id: str):
        return self.store.reject_proposal(proposal_id)

    def consume(
        self,
        proposal_id: str,
        presented_args: dict,
        workspace_id: str,
        spec: ToolSpec,
    ) -> AuthorizationToken:
        validated = validate_args(spec, presented_args)
        normalized = validated.model_dump()
        action_hash = calculate_action_hash(
            spec.name,
            spec.version,
            normalized,
            workspace_id,
            spec.data_class,
            spec.risk,
        )
        proposal = self.store.get_proposal(proposal_id)
        if proposal is None:
            raise PermissionDenied("Proposal not found")
        if proposal.workspace_id != workspace_id:
            raise PermissionDenied("Workspace mismatch")
        try:
            return self.store.consume_proposal(
                proposal_id,
                action_hash,
                spec.name,
                spec.version,
            )
        except Exception as exc:
            raise PermissionDenied(str(exc)) from exc

    def begin_execution(
        self,
        proposal_id: str,
        presented_args: dict,
        workspace_id: str,
        spec: ToolSpec,
    ) -> ExecutionContext:
        """Validate typed arguments then atomically begin one side effect.

        The store transaction performs proposal validation, task/step running
        transitions, intent creation, audit events, and single-use consumption.
        No handler may be invoked until this method returns.
        """
        validated = validate_args(spec, presented_args)
        normalized = validated.model_dump()
        action_hash = calculate_action_hash(
            spec.name,
            spec.version,
            normalized,
            workspace_id,
            spec.data_class,
            spec.risk,
        )
        idempotency_key = (
            proposal_id if spec.idempotency == "supported" else None
        )
        try:
            proposal, intent = self.store.begin_authorized_execution(
                proposal_id,
                action_hash,
                spec.name,
                spec.version,
                workspace_id,
                retry_safe=spec.retry_safe,
                idempotency=spec.idempotency,
                idempotency_key=idempotency_key,
                risk=spec.risk,
                data_class=spec.data_class,
            )
        except Exception as exc:
            raise PermissionDenied(str(exc)) from exc
        token = AuthorizationToken(
            proposal_id=proposal.id,
            tool_name=proposal.tool_name,
            tool_version=proposal.tool_version,
            action_hash=proposal.action_hash,
            risk=proposal.risk,
            data_class=proposal.data_class,
            workspace_id=workspace_id,
            issued_at=proposal.approved_at or proposal.created_at,
            expires_at=proposal.expires_at,
        )
        return ExecutionContext(proposal=proposal, intent=intent, token=token)
