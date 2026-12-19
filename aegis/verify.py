from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .commands import CommandResult, run_command_output
from .research import ResearchError, verify_quote as research_verify_quote


@dataclass(frozen=True)
class VerifyResult:
    verified: bool
    evidence: dict[str, Any]
    reason: str | None = None


def _path(path: Path) -> Path:
    if not isinstance(path, (str, Path)):
        raise ValueError("path must be a filesystem path")
    return Path(path)


def verify_file_exists(path: Path) -> VerifyResult:
    path = _path(path)
    try:
        exists = path.exists()
        is_file = path.is_file()
        bytes_count = path.stat().st_size if is_file else None
    except OSError as exc:
        return VerifyResult(False, {"path": str(path), "exists": False}, str(exc))
    if not exists or not is_file:
        return VerifyResult(
            False,
            {"path": str(path), "exists": exists, "is_file": is_file},
            "Path is missing or not a regular file",
        )
    return VerifyResult(True, {
        "path": str(path),
        "exists": True,
        "is_file": True,
        "bytes": bytes_count,
    })


def verify_file_sha256(path: Path, expected_sha256: str) -> VerifyResult:
    path = _path(path)
    if not isinstance(expected_sha256, str):
        raise ValueError("expected_sha256 must be text")
    expected = expected_sha256.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("expected_sha256 must be 64 hexadecimal characters")
    file_check = verify_file_exists(path)
    if not file_check.verified:
        return VerifyResult(False, {
            "path": str(path),
            "expected": expected,
            "actual": None,
            "bytes": None,
        }, file_check.reason)
    try:
        data = path.read_bytes()
    except OSError as exc:
        return VerifyResult(False, {
            "path": str(path),
            "expected": expected,
            "actual": None,
            "bytes": None,
        }, str(exc))
    actual = hashlib.sha256(data).hexdigest()
    return VerifyResult(actual == expected, {
        "path": str(path),
        "expected": expected,
        "actual": actual,
        "bytes": len(data),
    }, None if actual == expected else "SHA-256 mismatch")


def verify_text_contains(
    path: Path, needle: str, *, max_bytes: int = 65536
) -> VerifyResult:
    path = _path(path)
    if not isinstance(needle, str) or not needle:
        raise ValueError("needle must be non-empty text")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        raise ValueError("max_bytes must be a positive integer")
    file_check = verify_file_exists(path)
    if not file_check.verified:
        return VerifyResult(False, {"path": str(path), "matched": False, "bytes": None}, file_check.reason)
    size = path.stat().st_size
    if size > max_bytes:
        return VerifyResult(False, {
            "path": str(path),
            "matched": False,
            "bytes": size,
            "limit": max_bytes,
            "truncated": True,
        }, "File exceeds verification read bound")
    try:
        data = path.read_bytes()
    except OSError as exc:
        return VerifyResult(False, {"path": str(path), "matched": False, "bytes": None}, str(exc))
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        return VerifyResult(False, {"path": str(path), "matched": False, "bytes": len(data)}, str(exc))
    matched = needle in text
    return VerifyResult(matched, {
        "path": str(path),
        "matched": matched,
        "bytes": len(data),
        "truncated": False,
    }, None if matched else "Text needle not found")


def verify_quote(source_workspace: Path, source_id: str, quote: str) -> VerifyResult:
    source_workspace = _path(source_workspace)
    try:
        result = research_verify_quote(source_workspace, source_id, quote)
        found = bool(result.get("quote_found"))
        return VerifyResult(found, {
            "source_id": source_id,
            "quote_found": found,
        }, None if found else "Quote not found")
    except ResearchError as exc:
        return VerifyResult(False, {
            "source_id": source_id,
            "quote_found": False,
        }, str(exc))


def verify_git_commit(workspace: Path, expected_sha: str) -> VerifyResult:
    workspace = _path(workspace)
    if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9A-Fa-f]{4,64}", expected_sha):
        raise ValueError("expected SHA must be a 4-64 character hexadecimal string")
    result, output = run_command_output("git.head", workspace)
    if result.timed_out:
        return VerifyResult(False, {
            "actual": None,
            "expected": expected_sha.lower(),
        }, "git.head timed out")
    if result.returncode != 0:
        return VerifyResult(False, {
            "actual": None,
            "expected": expected_sha.lower(),
        }, result.error or f"git.head failed with return code {result.returncode}")
    actual = (output or "").strip().lower()
    expected = expected_sha.lower()
    matched = actual == expected or actual.startswith(expected)
    return VerifyResult(matched, {
        "actual": actual,
        "expected": expected,
    }, None if matched else "Git commit SHA mismatch")


def verify_subprocess_exit(
    result: CommandResult, expected_returncode: int = 0
) -> VerifyResult:
    if not isinstance(result, CommandResult):
        raise ValueError("result must be CommandResult")
    if isinstance(expected_returncode, bool) or not isinstance(expected_returncode, int):
        raise ValueError("expected_returncode must be an integer")
    matched = not result.timed_out and result.returncode == expected_returncode
    evidence = {
        "returncode": result.returncode,
        "expected": expected_returncode,
        "timed_out": result.timed_out,
    }
    reason = "Command timed out" if result.timed_out else (
        None if matched else "Return code mismatch"
    )
    return VerifyResult(matched, evidence, reason)
