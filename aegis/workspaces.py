from __future__ import annotations

import os
import re
import stat
import tomllib
import uuid
from pathlib import Path

from .appdata import get_app_data_dir


_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_RESERVED_IDS = frozenset({"default"})


def _is_link_or_reparse(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    if hasattr(path, "is_junction"):
        try:
            if path.is_junction():
                return True
        except OSError:
            return True
    elif os.name == "nt":
        try:
            attrs = getattr(os.lstat(path), "st_file_attributes", 0)
            reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            if attrs & reparse_flag:
                return True
        except OSError:
            return True
    return False


def _toml_escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )


def _validate_no_symlink_components(candidate: Path) -> Path:
    if not candidate.exists():
        raise ValueError("Workspace path does not exist")
    # Walk from filesystem root downward checking every component before resolve().
    abs_path = Path(os.path.abspath(str(candidate)))
    current = Path(abs_path.anchor) if abs_path.anchor else Path(".")
    for part in abs_path.parts[1:] if abs_path.anchor else abs_path.parts:
        current = current / part
        if _is_link_or_reparse(current):
            raise ValueError("Workspace path must not be or traverse a symlink")
    if _is_link_or_reparse(candidate):
        raise ValueError("Workspace path must not be symlinked")
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("Workspace path could not be resolved") from exc
    if not resolved.is_dir():
        raise ValueError("Workspace is not a directory")
    return resolved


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


def add_workspace(workspace_id: str, raw_path: str, description: str = "") -> dict[str, object]:
    """Validate and atomically append a new [[workspaces]] entry."""
    if not isinstance(workspace_id, str) or not _ID.fullmatch(workspace_id):
        raise ValueError("Invalid workspace id; use 1-64 characters: letters, numbers, . _ -")
    if workspace_id in _RESERVED_IDS:
        raise ValueError("Workspace id 'default' is reserved")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("Workspace path is required")
    if "\x00" in raw_path or "\n" in raw_path or "\r" in raw_path:
        raise ValueError("Invalid workspace path")
    if not isinstance(description, str) or len(description) > 200:
        raise ValueError("Description must be 200 characters or fewer")

    candidate = Path(raw_path.strip()).expanduser()
    if not candidate.is_absolute():
        raise ValueError("Workspace path must be an absolute directory path")
    resolved = _validate_no_symlink_components(candidate)

    config_path = workspaces_file()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    existing_text = ""
    if config_path.is_file():
        existing_bytes = config_path.read_bytes()
        existing_text = existing_bytes.decode("utf-8")
        data = tomllib.loads(existing_text)
        for item in data.get("workspaces", []):
            if item.get("id") == workspace_id:
                raise FileExistsError(f"Workspace id '{workspace_id}' already exists")

    clean_desc = description.strip()
    posix_path = resolved.as_posix()
    entry_lines = [
        "[[workspaces]]",
        f'id = "{_toml_escape(workspace_id)}"',
        f'path = "{_toml_escape(posix_path)}"',
    ]
    if clean_desc:
        entry_lines.append(f'description = "{_toml_escape(clean_desc)}"')
    block = "\n".join(entry_lines) + "\n"

    if existing_text and not existing_text.endswith("\n"):
        new_text = existing_text + "\n\n" + block
    elif existing_text:
        new_text = existing_text + "\n" + block
    else:
        new_text = block

    # Verify the resulting TOML parses cleanly before committing to disk.
    tomllib.loads(new_text)

    temp = config_path.parent / f".{config_path.name}.{uuid.uuid4().hex}.tmp"
    encoded = new_text.encode("utf-8")
    try:
        temp.write_bytes(encoded)
        with temp.open("r+b", buffering=0) as handle:
            os.fsync(handle.fileno())
        os.replace(temp, config_path)
    finally:
        if temp.exists():
            temp.unlink()

    return {
        "id": workspace_id,
        "description": clean_desc,
        "created": True,
    }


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
