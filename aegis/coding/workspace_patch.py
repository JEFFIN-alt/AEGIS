from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

from aegis.coding.patches import MAX_NEW_BYTES, validate_relative_path
from aegis.verify import verify_file_exists, verify_file_sha256


def _fsync_parent(path: Path) -> None:
    """Best-effort directory durability, which is unsupported on some platforms."""
    try:
        descriptor = os.open(str(path), os.O_RDONLY)
    except (OSError, ValueError):
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def apply_workspace_patch(root: Path, relative: str, expected_old_sha256: str,
                          new_content: str, new_sha256: str) -> dict:
    if len(new_content.encode("utf-8")) > MAX_NEW_BYTES:
        raise ValueError("new_content exceeds bound")
    if hashlib.sha256(new_content.encode("utf-8")).hexdigest().lower() != new_sha256.lower():
        raise ValueError("new_sha256 mismatch")
    path = validate_relative_path(root, relative)
    if not path.is_file():
        raise ValueError("Target must be an existing regular file")
    current = path.read_bytes()
    current_hash = hashlib.sha256(current).hexdigest()
    new_bytes = new_content.encode("utf-8")
    new_hash = hashlib.sha256(new_bytes).hexdigest()
    if current_hash == new_hash:
        if not verify_file_exists(path).verified or not verify_file_sha256(path, new_hash).verified:
            raise ValueError("Idempotent write verification failed")
        return {
            "path": relative, "old_sha256": expected_old_sha256,
            "new_sha256": new_hash, "bytes": len(new_bytes),
            "already_applied": True,
        }
    if current_hash != expected_old_sha256.lower():
        raise ValueError("Old file sha256 mismatch")
    temp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    temp.write_bytes(new_bytes)
    try:
        with temp.open("r+b", buffering=0) as file:
            os.fsync(file.fileno())
        os.replace(temp, path)
        _fsync_parent(path.parent)
    finally:
        if temp.exists():
            temp.unlink()
    if not verify_file_exists(path).verified or not verify_file_sha256(path, new_hash).verified:
        raise ValueError("Post-write verification failed")
    written = path.read_bytes()
    if len(written) != len(new_bytes):
        raise ValueError("Post-write byte count mismatch")
    return {
        "path": relative, "old_sha256": expected_old_sha256.lower(),
        "new_sha256": new_hash, "bytes": len(written),
        "already_applied": False,
    }


def git_checkpoint(root: Path) -> dict:
    from aegis.commands import run_command

    head = run_command("git.head", root)
    status = run_command("git.status", root)
    is_repo = run_command("git.is_repo", root)
    if is_repo.returncode != 0:
        return {
            "is_repo": False,
            "warning": "Workspace is not a Git repository",
            "head": None,
            "status": None,
        }
    return {
        "is_repo": True,
        "warning": None,
        "head": {
            "returncode": head.returncode,
            "stdout_sha256": head.stdout_sha256,
            "stdout_bytes": head.stdout_bytes,
        },
        "status": {
            "returncode": status.returncode,
            "stdout_sha256": status.stdout_sha256,
            "stdout_bytes": status.stdout_bytes,
        },
    }
