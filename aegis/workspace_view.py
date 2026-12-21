"""Read-only workspace overview, report loading, and patch preview helpers.

All helpers strictly enforce confinement to configured workspaces or the
app-data reports directory. None perform writes, approvals, or tool execution.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from aegis.appdata import reports_dir
from aegis.coding.patches import (
    DENY_NAMES as PATCH_DENY_NAMES,
    MAX_DIFF_BYTES,
    validate_relative_path,
)
from aegis.commands import run_command_output
from aegis.tasks.store import TaskStore
from aegis.workflows.project_health import (
    DENY_NAMES as HEALTH_DENY_NAMES,
    MAX_REPORT_BYTES,
    SKIP_DIRS,
    _is_link_or_junction,
    _open_regular_file,
)

_REPORT_JSON_RE = re.compile(r"^health-[0-9]{8}T[0-9]{6}Z\.json$")
_REPORT_TXT_RE = re.compile(r"^health-[0-9]{8}T[0-9]{6}Z\.txt$")
_OVERALL_PRIORITY = ("error", "warning", "missing", "info", "ok")
MAX_DIR_ENTRIES = 200
MAX_VIEW_BYTES = 256 * 1024
MAX_STATUS_ITEMS = 200


def _is_denied_name(name: str) -> bool:
    return bool(HEALTH_DENY_NAMES.search(name) or PATCH_DENY_NAMES.search(name))


def _resolve_confined(root: Path, relative: str, *, allow_root: bool = False) -> Path:
    """Resolve a user-supplied relative path strictly inside root."""
    if not isinstance(relative, str):
        raise ValueError("Path must be a string")
    cleaned = relative.strip().replace("\\", "/")
    if cleaned in {"", "."}:
        if allow_root:
            return root.resolve(strict=True)
        raise ValueError("File path is required")
    if relative != relative.strip():
        raise ValueError("Invalid relative path")
    parts = [p for p in cleaned.split("/") if p]
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned) or ".." in parts:
        raise ValueError("Path traversal prohibited")
    for part in parts:
        if _is_denied_name(part):
            raise ValueError("Access to sensitive path is denied")
    root_resolved = root.resolve(strict=True)
    current = root_resolved
    for part in parts:
        current = current / part
        if current.exists() and _is_link_or_junction(current):
            raise ValueError("Symlinks and junctions are prohibited")
    candidate = (root_resolved / cleaned).resolve(strict=False)
    if not candidate.is_relative_to(root_resolved):
        raise ValueError("Path escapes workspace")
    if candidate == root_resolved and not allow_root:
        raise ValueError("File path is required")
    return candidate


def list_workspace_dir(root: Path, relative: str = "") -> dict[str, Any]:
    """Return a bounded, link-aware listing of a single workspace directory."""
    root_resolved = root.resolve(strict=True)
    target = _resolve_confined(root_resolved, relative, allow_root=True)
    if not target.is_dir():
        raise ValueError("Directory does not exist")
    rel_dir = "" if target == root_resolved else target.relative_to(root_resolved).as_posix()
    parent = (
        ""
        if not rel_dir
        else ("/".join(rel_dir.split("/")[:-1]))
    )
    entries: list[dict[str, Any]] = []
    excluded_count = 0
    truncated = False
    try:
        raw_children = sorted(
            target.iterdir(),
            key=lambda p: (0 if p.is_dir() else 1, p.name.lower()),
        )
    except OSError as exc:
        raise ValueError(f"Could not list directory: {exc}") from exc

    for child in raw_children:
        name = child.name
        if name in SKIP_DIRS:
            continue
        if _is_denied_name(name):
            excluded_count += 1
            continue
        try:
            if _is_link_or_junction(child):
                excluded_count += 1
                continue
            resolved = child.resolve(strict=False)
            if not resolved.is_relative_to(root_resolved):
                excluded_count += 1
                continue
        except (OSError, RuntimeError):
            excluded_count += 1
            continue
        if len(entries) >= MAX_DIR_ENTRIES:
            truncated = True
            break
        rel_child = child.relative_to(root_resolved).as_posix()
        if child.is_dir():
            entries.append({
                "name": name,
                "path": rel_child,
                "kind": "dir",
                "bytes": None,
            })
        elif child.is_file():
            try:
                size = child.stat().st_size
            except OSError:
                continue
            entries.append({
                "name": name,
                "path": rel_child,
                "kind": "file",
                "bytes": size,
            })
    return {
        "path": rel_dir,
        "parent": parent if rel_dir else None,
        "entries": entries,
        "excluded_count": excluded_count,
        "truncated": truncated,
    }


def read_workspace_file(
    root: Path,
    relative: str,
    max_bytes: int = MAX_VIEW_BYTES,
) -> dict[str, Any]:
    """Read a bounded UTF-8 regular file strictly inside the workspace."""
    root_resolved = root.resolve(strict=True)
    target = _resolve_confined(root_resolved, relative, allow_root=False)
    if not target.is_file():
        raise ValueError("File does not exist")
    limit = max(1, min(int(max_bytes), MAX_VIEW_BYTES))
    with _open_regular_file(target) as stream:
        raw = stream.read(limit + 1)
    truncated = len(raw) > limit
    data = raw[:limit]
    if b"\x00" in data[:4096]:
        raise ValueError("Binary files cannot be displayed")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        if truncated:
            # Trim incomplete trailing UTF-8 sequence when truncated at limit.
            content = data.decode("utf-8", errors="ignore")
        else:
            raise ValueError("File is not valid UTF-8 text") from exc
    full_sha256: str | None = None
    total_bytes = len(data)
    try:
        if not truncated:
            full_sha256 = hashlib.sha256(data).hexdigest()
        else:
            total_bytes = target.stat().st_size
            if total_bytes <= 1024 * 1024:
                with _open_regular_file(target) as stream:
                    full_sha256 = hashlib.sha256(stream.read(1024 * 1024 + 1)).hexdigest()
    except OSError:
        full_sha256 = None
    rel_path = target.relative_to(root_resolved).as_posix()
    return {
        "path": rel_path,
        "bytes": total_bytes,
        "viewed_bytes": len(data),
        "truncated": truncated,
        "sha256": full_sha256,
        "lines": content.count("\n") + (1 if content else 0),
        "content": content,
    }


def get_repo_overview(root: Path, workspace_id: str) -> dict[str, Any]:
    """Return read-only Git metadata using allowlisted commands only."""
    root_resolved = root.resolve(strict=True)
    is_repo_res, is_repo_out = run_command_output("git.is_repo", root_resolved)
    is_repo = (
        is_repo_res.returncode == 0
        and is_repo_res.error is None
        and (is_repo_out or "").strip().lower() == "true"
    )
    if not is_repo:
        return {
            "workspace_id": workspace_id,
            "path": str(root_resolved),
            "is_repo": False,
            "branch": None,
            "head": None,
            "dirty": False,
            "staged": [],
            "modified": [],
            "untracked": [],
            "other": [],
            "log5": [],
            "warning": "Workspace is not a Git repository",
        }

    branch_res, branch_out = run_command_output("git.branch", root_resolved)
    head_res, head_out = run_command_output("git.head", root_resolved)
    status_res, status_out = run_command_output("git.status", root_resolved)
    log_res, log_out = run_command_output("git.log5", root_resolved)

    staged: list[str] = []
    modified: list[str] = []
    untracked: list[str] = []
    other: list[str] = []
    status_truncated = bool(status_res.stdout_truncated)

    if status_res.returncode == 0 and status_out:
        for line in status_out.splitlines():
            if len(line) < 4:
                continue
            code = line[:2]
            entry = line[3:].strip()
            if code == "??":
                if len(untracked) < MAX_STATUS_ITEMS:
                    untracked.append(entry)
                else:
                    status_truncated = True
            else:
                if code[0] != " " and len(staged) < MAX_STATUS_ITEMS:
                    staged.append(entry)
                if code[1] != " " and len(modified) < MAX_STATUS_ITEMS:
                    modified.append(entry)
                if code[0] == " " and code[1] == " " and len(other) < MAX_STATUS_ITEMS:
                    other.append(entry)

    commits = []
    if log_res.returncode == 0 and log_out:
        commits = [line.strip() for line in log_out.splitlines() if line.strip()][:5]

    return {
        "workspace_id": workspace_id,
        "path": str(root_resolved),
        "is_repo": True,
        "branch": (branch_out or "").strip() if branch_res.returncode == 0 else None,
        "head": (head_out or "").strip() if head_res.returncode == 0 else None,
        "dirty": bool(staged or modified or untracked or other),
        "staged": staged,
        "modified": modified,
        "untracked": untracked,
        "other": other,
        "status_truncated": status_truncated,
        "log5": commits,
        "warning": None,
    }


def proposal_status(proposal: Any) -> str:
    if proposal.rejected_at:
        return "rejected"
    if proposal.consumed_at:
        return "consumed"
    if proposal.approved_at:
        return "approved"
    return "pending"


def _compute_overall_status(findings: list[dict[str, Any]]) -> str:
    statuses = {str(item.get("status", "")).lower() for item in findings if isinstance(item, dict)}
    for level in _OVERALL_PRIORITY:
        if level in statuses:
            return level
    return "unknown"


def _extract_receipt_files(task: Any, store: TaskStore) -> tuple[list[str], list[str]]:
    receipt = {}
    if isinstance(getattr(task, "result", None), dict):
        maybe = task.result.get("run_receipt")
        if isinstance(maybe, dict):
            receipt.update(maybe)
    if not receipt.get("files"):
        built = store.build_run_receipt(task.id)
        if isinstance(built, dict):
            receipt.update(built)
    files = receipt.get("files") if isinstance(receipt.get("files"), list) else []
    hashes = receipt.get("sha256") if isinstance(receipt.get("sha256"), list) else []
    return (
        [str(f) for f in files if isinstance(f, str)],
        [str(h) for h in hashes if isinstance(h, str)],
    )


def read_verified_task_report(task: Any, store: TaskStore) -> dict[str, Any] | None:
    """Load and SHA-256 verify a task's persisted JSON report from app data."""
    workspace_id = task.workspace_id or "default"
    expected_dir = reports_dir(workspace_id, task.id).resolve()
    files, hashes = _extract_receipt_files(task, store)

    json_path: Path | None = None
    expected_sha256: str | None = None
    txt_available = False

    for index, raw_path in enumerate(files):
        candidate = Path(raw_path)
        name = candidate.name
        if _REPORT_TXT_RE.fullmatch(name):
            try:
                resolved_txt = candidate.resolve(strict=False)
                if resolved_txt.is_relative_to(expected_dir) and resolved_txt.is_file() and not candidate.is_symlink():
                    txt_available = True
            except (OSError, RuntimeError):
                pass
        if _REPORT_JSON_RE.fullmatch(name) and json_path is None:
            json_path = candidate
            if index < len(hashes):
                expected_sha256 = hashes[index].lower()

    if json_path is None:
        return None
    if json_path.is_symlink():
        raise ValueError("Report file must not be symlinked")
    resolved = json_path.resolve(strict=False)
    if resolved.parent != expected_dir or not resolved.is_relative_to(expected_dir):
        raise ValueError("Report path escapes app-data reports directory")
    if not resolved.is_file():
        return None
    raw = resolved.read_bytes()
    if len(raw) > MAX_REPORT_BYTES + 1024:
        raise ValueError("Report file exceeds maximum size")
    actual_sha256 = hashlib.sha256(raw).hexdigest().lower()
    if expected_sha256 and actual_sha256 != expected_sha256:
        raise ValueError("Report SHA-256 verification failed")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Report JSON could not be decoded") from exc
    if not isinstance(parsed, dict):
        raise ValueError("Report JSON root must be an object")
    findings = parsed.get("findings") if isinstance(parsed.get("findings"), list) else []
    return {
        "task_id": task.id,
        "workspace_id": workspace_id,
        "filename": resolved.name,
        "sha256": actual_sha256,
        "verified": bool(expected_sha256 and actual_sha256 == expected_sha256),
        "hash_recorded": bool(expected_sha256),
        "overall_status": _compute_overall_status(findings),
        "text_available": txt_available,
        "report": parsed,
    }


def build_proposal_patch_preview(proposal: Any, root: Path | None = None) -> dict[str, Any] | None:
    """Build a read-only diff preview for a workspace.apply_patch proposal."""
    if getattr(proposal, "tool_name", None) != "workspace.apply_patch":
        return None
    args = proposal.args if isinstance(proposal.args, dict) else {}
    relative = args.get("path")
    new_content = args.get("new_content")
    expected_old = args.get("expected_old_sha256")
    new_sha256 = args.get("new_sha256")
    if not isinstance(relative, str) or not isinstance(new_content, str):
        return None

    diff_text: str | None = None
    old_matches: bool | None = None
    current_sha256: str | None = None
    if root is not None:
        try:
            target = validate_relative_path(root, relative)
            if target.is_file():
                old_bytes = target.read_bytes()
                current_sha256 = hashlib.sha256(old_bytes).hexdigest()
                if isinstance(expected_old, str):
                    old_matches = current_sha256.lower() == expected_old.lower()
                old_text = old_bytes.decode("utf-8", errors="replace")
                diff = "".join(difflib.unified_diff(
                    old_text.splitlines(True),
                    new_content.splitlines(True),
                    fromfile="a/" + relative,
                    tofile="b/" + relative,
                ))
                diff_text = diff[:MAX_DIFF_BYTES]
        except (ValueError, OSError):
            diff_text = None
            old_matches = None

    return {
        "path": relative,
        "expected_old_sha256": expected_old,
        "current_sha256": current_sha256,
        "old_sha256_matches": old_matches,
        "new_sha256": new_sha256,
        "old_bytes": args.get("old_bytes"),
        "new_bytes": args.get("new_bytes"),
        "diff": diff_text,
        "new_content": new_content[:MAX_DIFF_BYTES],
        "new_content_truncated": len(new_content) > MAX_DIFF_BYTES,
    }


def serialize_proposal(proposal: Any, workspace_resolver=None) -> dict[str, Any]:
    root: Path | None = None
    if proposal.tool_name == "workspace.apply_patch" and workspace_resolver is not None:
        try:
            root = workspace_resolver(proposal.workspace_id or "default")
        except (KeyError, ValueError, OSError):
            root = None
    data = {
        "id": proposal.id,
        "task_id": proposal.task_id,
        "step_id": proposal.step_id,
        "tool_name": proposal.tool_name,
        "workspace_id": proposal.workspace_id,
        "action_hash": proposal.action_hash,
        "summary": proposal.summary,
        "expires_at": proposal.expires_at,
        "risk": proposal.risk,
        "data_class": proposal.data_class,
        "status": proposal_status(proposal),
    }
    preview = build_proposal_patch_preview(proposal, root)
    if preview is not None:
        data["patch_preview"] = preview
    return data


def build_workspace_overview(
    workspace_id: str,
    description: str,
    store: TaskStore,
) -> dict[str, Any]:
    """Summarize real task, approval, and Project Health state for one workspace."""
    all_tasks = [t for t in store.list_tasks() if (t.workspace_id or "default") == workspace_id]
    all_tasks.sort(key=lambda t: (t.updated_at or t.created_at or "", t.id), reverse=True)

    counts = {
        "total": len(all_tasks),
        "awaiting_approval": 0,
        "completed": 0,
        "failed": 0,
        "running": 0,
        "other": 0,
    }
    pending_approvals: list[dict[str, Any]] = []

    for task in all_tasks:
        st = task.status
        if st in counts:
            counts[st] += 1
        else:
            counts["other"] += 1
        if st == "awaiting_approval" and len(pending_approvals) < 50:
            for proposal in store.list_proposals(task.id):
                p_status = proposal_status(proposal)
                if p_status in {"pending", "approved"}:
                    pending_approvals.append({
                        "task_id": task.id,
                        "task_kind": task.kind,
                        "proposal_id": proposal.id,
                        "tool_name": proposal.tool_name,
                        "summary": proposal.summary,
                        "risk": proposal.risk,
                        "data_class": proposal.data_class,
                        "status": p_status,
                        "expires_at": proposal.expires_at,
                    })

    latest_health: dict[str, Any] | None = None
    for task in all_tasks:
        if task.kind == "project_health":
            report_info = None
            report_error = None
            try:
                report_info = read_verified_task_report(task, store)
            except (ValueError, OSError) as exc:
                report_error = str(exc)
            latest_health = {
                "task_id": task.id,
                "status": task.status,
                "created_at": task.created_at,
                "updated_at": task.updated_at,
                "has_report": report_info is not None,
                "overall_status": report_info["overall_status"] if report_info else None,
                "filename": report_info["filename"] if report_info else None,
                "verified": report_info["verified"] if report_info else False,
                "model_used": bool(report_info["report"].get("model_used")) if report_info else False,
                "tests_executed": bool(report_info["report"].get("tests_executed")) if report_info else False,
                "generated_at": report_info["report"].get("generated_at") if report_info else None,
                "report_error": report_error,
            }
            break

    recent_tasks = [
        {
            "id": task.id,
            "kind": task.kind,
            "status": task.status,
            "workspace_id": task.workspace_id,
            "created_at": task.created_at,
            "updated_at": task.updated_at,
        }
        for task in all_tasks[:15]
    ]
    last_activity_at = all_tasks[0].updated_at or all_tasks[0].created_at if all_tasks else None
    return {
        "workspace_id": workspace_id,
        "description": description,
        "task_counts": counts,
        "pending_approvals": pending_approvals,
        "pending_approval_count": len(pending_approvals),
        "latest_project_health": latest_health,
        "recent_tasks": recent_tasks,
        "last_activity_at": last_activity_at,
    }
