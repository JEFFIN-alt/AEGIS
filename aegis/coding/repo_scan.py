from __future__ import annotations

import ast
import hashlib
import os
import re
from pathlib import Path

from .patches import validate_relative_path


SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "dist", "build", "__pycache__", ".pytest_cache", ".mypy_cache"}
DENY_NAMES = (".env", ".pem", ".key", "id_rsa", "credentials", "secrets")
MAX_FILES = 500
MAX_DEPTH = 10
MAX_FILE_BYTES = 1024 * 1024


def _deny(relative: Path) -> bool:
    name = relative.name.lower()
    if name in {".env"} or name.endswith((".pem", ".key", ".sqlite", ".db")):
        return True
    if name.startswith(("id_rsa", "credentials")) or "secrets" in relative.parts:
        return True
    return False


def scan_repo(root: Path, path_filter: str | None = None) -> dict:
    root = root.resolve(strict=True)
    target = root
    if path_filter is not None:
        target = validate_relative_path(root, path_filter)
        if not target.exists() or not (target.is_file() or target.is_dir()):
            raise ValueError("Analysis path does not exist")
    files = []
    syntax_errors = []
    todo_count = 0
    suspicious = []
    for current, dirs, names in os.walk(target if target.is_dir() else target.parent,
                                       followlinks=False):
        current_path = Path(current)
        if target.is_file():
            names = [target.name] if current_path == target.parent else []
            dirs[:] = []
        try:
            depth = len(current_path.relative_to(root).parts)
        except ValueError:
            dirs[:] = []
            continue
        if depth >= MAX_DEPTH:
            dirs[:] = []
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not (current_path / d).is_symlink()]
        for name in names:
            path = current_path / name
            rel = path.relative_to(root)
            if path.is_symlink() or _deny(rel) or path.suffix.lower() not in {
                ".py", ".txt", ".md", ".json", ".toml", ".yml", ".yaml"
            }:
                continue
            if len(files) >= MAX_FILES:
                break
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size > MAX_FILE_BYTES:
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            digest = hashlib.sha256(data).hexdigest()
            files.append({"path": rel.as_posix(), "bytes": size, "sha256": digest})
            if path.suffix.lower() == ".py":
                text = data.decode("utf-8", errors="replace")
                todo_count += len(re.findall(r"\bTODO\b|\bFIXME\b", text))
                if re.search(r"\b(eval|exec)\s*\(", text):
                    suspicious.append({"path": rel.as_posix(), "pattern": "eval_or_exec"})
                try:
                    ast.parse(text, filename=str(rel))
                except SyntaxError as exc:
                    syntax_errors.append({
                        "path": rel.as_posix(), "line": exc.lineno,
                        "text": (exc.msg or "")[:200],
                    })
    return {
        "files": files,
        "syntax_errors": syntax_errors,
        "todo_count": todo_count,
        "suspicious": suspicious[:100],
    }
