from __future__ import annotations

import os
import re
from pathlib import Path
import tomllib

from .appdata import get_app_data_dir


_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def workspaces_file() -> Path:
    override = os.getenv("AEGIS_WORKSPACES_FILE")
    if override:
        return Path(override).expanduser()
    return get_app_data_dir() / "workspaces.toml"


def list_workspaces() -> list[dict[str, str]]:
    path = workspaces_file()
    if not path.is_file():
        return []
    with path.open("rb") as file:
        data = tomllib.load(file)
    result = []
    for item in data.get("workspaces", []):
        workspace_id = item.get("id")
        if isinstance(workspace_id, str) and _ID.fullmatch(workspace_id):
            result.append({
                "id": workspace_id,
                "description": str(item.get("description", "")),
            })
    return result


def resolve_workspace(workspace_id: str) -> Path:
    if not isinstance(workspace_id, str) or not _ID.fullmatch(workspace_id):
        raise ValueError("Invalid workspace_id")
    path = workspaces_file()
    if not path.is_file():
        raise KeyError("Workspace configuration not found")
    with path.open("rb") as file:
        data = tomllib.load(file)
    configured = None
    for item in data.get("workspaces", []):
        if item.get("id") == workspace_id:
            configured = item.get("path")
            break
    if not isinstance(configured, str):
        raise KeyError("Unknown workspace_id")
    candidate = Path(configured).expanduser()
    if candidate.is_symlink():
        raise ValueError("Workspace path must not be symlinked")
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("Workspace path could not be resolved") from exc
    if not resolved.is_dir():
        raise ValueError("Workspace is not a directory")
    return resolved
