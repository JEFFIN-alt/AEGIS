from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path


MAX_BYTES = 5 * 1024 * 1024
MAX_TEXT = 60_000
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "dist", "build", "__pycache__", ".pytest_cache", ".mypy_cache"}
DENY_RE = ("\\.env$", "\\.pem$", "\\.key$", "^id_rsa", "^credentials", "^secrets$", "\\.sqlite$", "\\.db$")


@dataclass(frozen=True)
class DocumentResult:
    kind: str
    relative_path: str
    size_bytes: int
    text: str
    text_chars: int
    text_sha256: str
    pages: int | None
    empty_pages: list[int]
    status: str
    warning: str | None = None


def deny_listed(path: Path) -> bool:
    import re
    name = path.name
    if any(re.search(pattern, name, re.I) for pattern in DENY_RE):
        return True
    try:
        return "secrets" in path.parts
    except Exception:
        return False


def read_document(workspace: Path, path: Path) -> DocumentResult:
    root = Path(workspace).resolve(strict=True)
    try:
        resolved = Path(path).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("Document does not exist") from exc
    if resolved.is_symlink() or not resolved.is_relative_to(root):
        raise PermissionError("Document escapes workspace or is linked")
    if deny_listed(resolved.relative_to(root)):
        raise PermissionError("Document is deny-listed")
    suffix = resolved.suffix.lower()
    if suffix not in {".pdf", ".docx", ".txt", ".md"}:
        raise ValueError("Unsupported document type")
    if resolved.stat().st_size > MAX_BYTES:
        raise ValueError("Document exceeds size limit")
    rel = resolved.relative_to(root).as_posix()
    if suffix == ".pdf":
        from .pdf import read_pdf
        return read_pdf(resolved, rel)
    if suffix == ".docx":
        from .docx import read_docx
        return read_docx(resolved, rel)
    from .text import read_text
    return read_text(resolved, rel)
