from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

from .workspace_patch import _fsync_parent


def apply_patch_atomic(root: Path, relative: str, new_content: str,
                       expected_old_sha256: str) -> dict:
    from .patches import validate_relative_path
    path = validate_relative_path(root, relative)
    if not path.is_file():
        raise ValueError("Target must be an existing regular file")
    old = path.read_bytes()
    if hashlib.sha256(old).hexdigest().lower() != expected_old_sha256.lower():
        raise ValueError("Old file hash mismatch")
    encoded = new_content.encode("utf-8")
    temp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    temp.write_bytes(encoded)
    try:
        with temp.open("r+b", buffering=0) as file:
            os.fsync(file.fileno())
        os.replace(temp, path)
        _fsync_parent(path.parent)
    finally:
        if temp.exists():
            temp.unlink()
    written = path.read_bytes()
    return {
        "path": relative,
        "sha256": hashlib.sha256(written).hexdigest(),
        "bytes": len(written),
    }
