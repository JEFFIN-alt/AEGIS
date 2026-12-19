from __future__ import annotations

import hashlib
from pathlib import Path
from docx import Document

from .base import DocumentResult, MAX_TEXT


def read_docx(path: Path, rel: str) -> DocumentResult:
    data = path.read_bytes()
    try:
        document = Document(path)
        text = "\n".join(p.text for p in document.paragraphs)[:MAX_TEXT]
    except Exception as exc:
        raise ValueError("Malformed or unsupported DOCX") from exc
    return DocumentResult("docx", rel, len(data), text, len(text),
                          hashlib.sha256(text.encode("utf-8")).hexdigest(),
                          None, [], "text", None)
