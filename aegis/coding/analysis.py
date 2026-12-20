from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

from aegis.coding.repo_scan import scan_repo
from aegis.coding.stacktrace import parse_stacktrace


def analyze_workspace(root: Path, prompt: str = "", path_filter: str | None = None,
                      stacktrace: str | None = None) -> dict:
    root = root.resolve(strict=True)
    scan = scan_repo(root, path_filter)
    parsed_trace = parse_stacktrace(stacktrace) if stacktrace else None
    findings = {
        "syntax_errors": scan["syntax_errors"],
        "todo_count": scan["todo_count"],
        "suspicious": scan["suspicious"],
        "files": scan["files"][:500],
        "stacktrace": parsed_trace,
    }
    request_text = str(findings)
    findings["request_hash"] = hashlib.sha256(request_text.encode()).hexdigest()
    return findings
