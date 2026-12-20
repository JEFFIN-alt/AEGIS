"""Tool-specific reconciliation contracts for durable execution intents."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Callable

from aegis.appdata import get_app_data_dir
from aegis.guardian_v2 import GuardianV2
from aegis.research_store import open_source_db, validate_workspace_id

from .models import StepIntent
from .store import TaskStore


def _proposal(store: TaskStore, intent: StepIntent):
    if not intent.proposal_id:
        return None
    return store.get_proposal(intent.proposal_id)


def reconcile_report_write(store: TaskStore, intent: StepIntent) -> str:
    proposal = _proposal(store, intent)
    if proposal is None:
        return "unknown"
    args = proposal.args
    try:
        root = (
            get_app_data_dir()
            / "reports"
            / str(args["workspace_id"])
            / str(args["task_id"])
        ).resolve()
        paths = [root / str(args["filename_txt"]), root / str(args["filename_json"])]
        expected = [str(args["txt_sha256"]).lower(), str(args["json_sha256"]).lower()]
    except (KeyError, TypeError, ValueError, OSError):
        return "unknown"
    present = [path.is_file() for path in paths]
    if not any(present):
        return "not_applied"
    if not all(present):
        return "unknown"
    try:
        actual = [hashlib.sha256(path.read_bytes()).hexdigest().lower() for path in paths]
    except OSError:
        return "unknown"
    if actual == expected:
        return "completed"
    return "unknown"


def reconcile_workspace_patch(
    store: TaskStore,
    intent: StepIntent,
    workspace_resolver: Callable[[str], Path] | None,
) -> str:
    proposal = _proposal(store, intent)
    if proposal is None or workspace_resolver is None:
        return "unknown"
    args = proposal.args
    try:
        root = Path(workspace_resolver(str(proposal.workspace_id)))
        path = GuardianV2.check_workspace(root, str(args["path"]))
        expected_old = str(args["expected_old_sha256"]).lower()
        expected_new = str(args["new_sha256"]).lower()
    except (KeyError, TypeError, ValueError, OSError):
        return "unknown"
    if not path.is_file():
        return "unknown"
    try:
        actual = hashlib.sha256(path.read_bytes()).hexdigest().lower()
    except OSError:
        return "unknown"
    if actual == expected_new:
        return "completed"
    if actual == expected_old:
        return "not_applied"
    return "unknown"


def reconcile_research_fetch(store: TaskStore, intent: StepIntent) -> str:
    proposal = _proposal(store, intent)
    if proposal is None:
        return "unknown"
    args = proposal.args
    source_id = args.get("source_id") or intent.idempotency_key
    if not isinstance(source_id, str):
        return "unknown"
    try:
        workspace_id = validate_workspace_id(str(proposal.workspace_id or "default"))
        _path, connection = open_source_db(
            workspace_id=workspace_id,
            create=False,
        )
        if connection is None:
            return "not_applied"
        try:
            row = connection.execute(
                "SELECT id, sha256, text FROM sources WHERE id=?", (source_id,)
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            return "not_applied"
        if hashlib.sha256(row[2].encode("utf-8")).hexdigest() != row[1]:
            return "unknown"
        return "completed"
    except Exception:
        return "unknown"


def default_reconcile_hooks(
    store: TaskStore,
    workspace_resolver: Callable[[str], Path] | None = None,
) -> dict[str, Callable[[StepIntent], str]]:
    return {
        "report.write": lambda intent: reconcile_report_write(store, intent),
        "workspace.apply_patch": lambda intent: reconcile_workspace_patch(
            store, intent, workspace_resolver
        ),
        "fetch_user_url": lambda intent: reconcile_research_fetch(store, intent),
    }

