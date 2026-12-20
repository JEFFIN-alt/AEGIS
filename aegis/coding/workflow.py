from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone

from aegis.appdata import get_app_data_dir
from aegis.coding.patches import build_patch
from aegis.coding.workspace_patch import apply_workspace_patch
from aegis.tasks.engine import TaskEngine
from aegis.tool_specs import StrictModel, ToolSpec


class WorkspacePatchArgs(StrictModel):
    workspace_id: str
    task_id: str
    path: str
    expected_old_sha256: str
    new_content: str
    new_sha256: str
    old_bytes: int
    new_bytes: int


WORKSPACE_APPLY_PATCH_SPEC = ToolSpec(
    name="workspace.apply_patch",
    version="1",
    args_model=WorkspacePatchArgs,
    risk="write",
    data_class="project",
    workspace_scope="required",
    retry_safe=True,
    idempotency="supported",
    summary=lambda args: (
        f"Apply patch to {args.path} in workspace {args.workspace_id} "
        f"(task {args.task_id})"
    ),
)


def start_coding_patch(engine: TaskEngine, store, guardian,
                       workspace_id: str, workspace_path,
                       relative: str, new_content: str,
                       reason: str = "",
                       expected_old_sha256: str | None = None) -> dict:
    from aegis.coding.patches import validate_relative_path

    if relative.endswith(".py"):
        import ast
        try:
            ast.parse(new_content)
        except SyntaxError as exc:
            raise ValueError(f"Invalid Python syntax: {exc.msg}") from exc
    path = validate_relative_path(workspace_path, relative)
    patch = build_patch(workspace_path, relative, new_content)
    if expected_old_sha256 is not None:
        if (
            not isinstance(expected_old_sha256, str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_old_sha256)
        ):
            raise ValueError("expected_old_sha256 must be a SHA-256 hex digest")
        if expected_old_sha256.lower() != patch["old_sha256"].lower():
            raise ValueError("expected_old_sha256 does not match current file")
    expected_old_sha256 = (expected_old_sha256 or patch["old_sha256"]).lower()
    task = engine.create_task(
        "coding_patch", workspace_id,
        {"path": relative, "reason": reason[:500]},
    )
    engine.add_step(task.id, "validate_target", 0, "coding.validate",
                    "1", {"path": relative}, "read", "project")
    engine.add_step(task.id, "apply_patch", 1, "workspace.apply_patch",
                    "1", {}, "write", "project")
    engine.start_task(task.id)
    engine.mark_step_running(task.id, "validate_target")
    engine.complete_step(task.id, "validate_target", "executed",
                         verification={"old_sha256": patch["old_sha256"]})
    engine.transition_step(task.id, "validate_target", "verified",
                           verification={"old_sha256": patch["old_sha256"]})

    args = {
        "workspace_id": workspace_id,
        "task_id": task.id,
        "path": relative,
        "expected_old_sha256": expected_old_sha256,
        "new_content": new_content,
        "new_sha256": patch["new_sha256"],
        "old_bytes": path.stat().st_size,
        "new_bytes": patch["new_bytes"],
    }
    proposal = guardian.propose(
        task.id, "apply_patch", workspace_id,
        WORKSPACE_APPLY_PATCH_SPEC, args,
    )
    staging = get_app_data_dir() / "staging" / workspace_id / task.id
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "patch.json").write_text(__import__("json").dumps(args, sort_keys=True),
                                        encoding="utf-8")
    engine.store.transition_task(task.id, "awaiting_approval")
    return {"task": engine.store.get_task(task.id), "proposal": proposal,
            "patch": patch}
