from __future__ import annotations

import difflib
import hashlib
import re
from pathlib import Path


MAX_NEW_BYTES = 1024 * 1024
MAX_DIFF_BYTES = 64 * 1024
DENY_NAMES = re.compile(r"(^\.env$|\.pem$|\.key$|^id_rsa|^credentials|^secrets$|\.sqlite$|\.db$)", re.I)


def validate_relative_path(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or relative != relative.strip():
        raise ValueError("Invalid relative path")
    if Path(relative).is_absolute() or ".." in Path(relative).parts:
        raise ValueError("Path traversal prohibited")
    if DENY_NAMES.search(Path(relative).name) or any(
        part.lower() == "secrets" for part in Path(relative).parts
    ):
        raise ValueError("Deny-listed path")
    root = root.resolve(strict=True)
    candidate = (root / relative).resolve(strict=False)
    if not candidate.is_relative_to(root) or candidate == root:
        raise ValueError("Path escapes workspace")
    if candidate.exists() and candidate.is_symlink():
        raise ValueError("Symlinks prohibited")
    return candidate


def build_patch(root: Path, relative: str, new_content: str) -> dict:
    if not isinstance(new_content, str):
        raise ValueError("new_content must be text")
    encoded = new_content.encode("utf-8")
    if len(encoded) > MAX_NEW_BYTES:
        raise ValueError("new_content exceeds bound")
    path = validate_relative_path(root, relative)
    if not path.is_file():
        raise ValueError("Target must be an existing regular file")
    old = path.read_bytes()
    try:
        old_text = old.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Target is not UTF-8 text") from exc
    diff = "".join(difflib.unified_diff(
        old_text.splitlines(True),
        new_content.splitlines(True),
        fromfile="a/" + relative,
        tofile="b/" + relative,
    ))
    if len(diff.encode("utf-8")) > MAX_DIFF_BYTES:
        raise ValueError("Diff exceeds bound")
    return {
        "path": relative,
        "diff": diff,
        "old_sha256": hashlib.sha256(old).hexdigest(),
        "new_sha256": hashlib.sha256(encoded).hexdigest(),
        "new_bytes": len(encoded),
    }
