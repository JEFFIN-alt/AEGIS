from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path
from pypdf import PdfReader

from .base import DocumentResult, MAX_TEXT


def read_pdf(path: Path, rel: str) -> DocumentResult:
    data = path.read_bytes()
    try:
        pdf = PdfReader(BytesIO(data))
        if pdf.is_encrypted:
            raise ValueError("Encrypted PDFs are unsupported")
        if not 1 <= len(pdf.pages) <= 40:
            raise ValueError("PDF must contain 1 to 40 pages")
        parts = []
        empty = []
        for number, page in enumerate(pdf.pages, 1):
            text = (page.extract_text() or "").strip()
            if not text:
                empty.append(number)
            parts.append(text)
        text = "\n\n".join(parts)[:MAX_TEXT]
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Malformed or unsupported PDF") from exc
    return DocumentResult("pdf", rel, len(data), text, len(text),
                          hashlib.sha256(text.encode("utf-8")).hexdigest(),
                          len(pdf.pages), empty, "text", None)
