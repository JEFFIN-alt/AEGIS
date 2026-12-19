from __future__ import annotations

import re
from pathlib import Path


MAX_CHARS = 20_000
FRAME = re.compile(r'^\s*File "([^"]+)", line (\d+), in (.+)$')
EXCEPTION = re.compile(r'^([A-Za-z_][\w.]*(?:Error|Exception))(?:: (.*))?$')


def parse_stacktrace(text: str, workspace: Path | None = None) -> dict:
    if not isinstance(text, str):
        raise ValueError("stacktrace must be text")
    text = text[:MAX_CHARS]
    frames = []
    exception = None
    for line in text.splitlines():
        match = FRAME.match(line)
        if match:
            file_name, line_no, function = match.groups()
            frames.append({
                "file": file_name[:500],
                "line": int(line_no),
                "function": function[:200],
            })
        match = EXCEPTION.match(line.strip())
        if match:
            exception = {
                "type": match.group(1)[:200],
                "message": (match.group(2) or "")[:500],
            }
    return {"frames": frames[:100], "exception": exception,
            "truncated": len(text) >= MAX_CHARS}
