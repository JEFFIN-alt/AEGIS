from __future__ import annotations

import hashlib
from pathlib import Path

from .base import DocumentResult, MAX_TEXT


def read_text(path: Path, rel: str) -> DocumentResult:
    data = path.read_bytes()
    text = data.decode("utf-8", errors="replace")[:MAX_TEXT]
    kind = "md" if path.suffix.lower() == ".md" else "txt"
    return DocumentResult(kind, rel, len(data), text, len(text),
                          hashlib.sha256(text.encode("utf-8")).hexdigest(),
                          None, [], "text", None)
