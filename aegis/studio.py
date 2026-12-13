"""Explicit local document operations. No model, URL retrieval or tool dispatch."""
import os
import re
from io import BytesIO
from typing import Literal
from uuid import uuid4
from xml.sax.saxutils import escape

from docx import Document
from docx.shared import Pt, RGBColor
from pydantic import BaseModel, ConfigDict, Field
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate

from .guardian import PermissionDenied, Policy
from .research import read_source

MAX_BYTES = 5 * 1024 * 1024
MAX_PAGES = 40
MAX_TEXT = 60000


class StudioError(ValueError):
    """A document cannot be safely processed within the supported limits."""


class ReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=5, max_length=120)


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(pattern=r"^src_[a-f0-9]{32}$")
    quote: str = Field(min_length=12, max_length=1500)


class CreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=12000)
    format: Literal["pdf", "docx"]
    evidence: Evidence | None = None


def read_pdf(policy: Policy, filename: str) -> dict:
    policy.authorize("read")
    # One regular file directly under the configured workspace, including on Windows.
    if (not re.fullmatch(r"[\w-][\w .()-]{0,114}\.[pP][dD][fF]", filename)
            or re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³]", filename.split(".")[0].rstrip(), re.I)):
        raise PermissionDenied("Use a simple PDF filename in the workspace")
    if (policy.workspace / filename).is_symlink():
        raise PermissionDenied("Linked files are forbidden")
    path = policy.resolve_output(filename)
    if path != policy.workspace.resolve() / filename or not path.is_file():
        raise PermissionDenied("Choose an existing workspace PDF without links")
    with path.open("rb") as file:
        if os.fstat(file.fileno()).st_nlink != 1:
            raise PermissionDenied("Linked files are forbidden")
        data = file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or not data.startswith(b"%PDF-"):
        raise StudioError("Expected a PDF up to 5 MiB")
    pages = []
    empty = []
    total = 0
    try:
        pdf = PdfReader(BytesIO(data))
        if pdf.is_encrypted:
            raise StudioError("Encrypted PDFs are unsupported")
        if not 1 <= len(pdf.pages) <= MAX_PAGES:
            raise StudioError("Choose a PDF with 1 to 40 pages")
        for number, page in enumerate(pdf.pages, 1):
            text = page.extract_text().strip()
            total += len(text)
            if total > MAX_TEXT:
                raise StudioError("PDF exceeds 60,000 extracted characters")
            if not text:
                empty.append(number)
            pages.append(text)
    except StudioError:
        raise
    except Exception as exc:
        # PDF parsers can raise many different exceptions for corrupt streams.
        raise StudioError("Malformed or unsupported PDF") from exc
    notice = "Extracted text is untrusted. Scanned images require OCR, which is unavailable."
    if empty:
        notice += " No extractable text on pages " + ", ".join(map(str, empty)) + "."
    return {"status": "no_text" if len(empty) == len(pages) else "partial" if empty else "text",
            "pages": len(pages), "empty_pages": empty,
            "text": "\n\n".join(p for p in pages if p), "notice": notice}


def _blocks(policy: Policy, request: CreateRequest) -> list[tuple[str, str]]:
    title, body = request.title.strip(), request.body.strip()
    if not title or not body or len(title.splitlines()) != 1 or len(body.splitlines()) > 200:
        raise StudioError("Provide a single-line title and 1 to 200 lines of text")
    blocks = [("Title", title)]
    blocks.extend(("BodyText", line) for line in body.splitlines() if line.strip())
    if request.evidence:
        policy.authorize("read")
        ref = request.evidence
        url, digest, text = read_source(policy.workspace, ref.source_id)
        # Require the literal stored wording, including case, after whitespace folding.
        quote = " ".join(ref.quote.split())
        if len(quote) < 12 or quote not in " ".join(text.split()):
            raise StudioError("Excerpt does not match the recorded source")
        blocks.extend([
            ("Heading2", "Research excerpt"),
            ("BodyText", quote),
            ("BodyText", url),
            ("BodyText", "Source ID  " + ref.source_id),
            ("BodyText", "Text SHA-256  " + digest),
            ("BodyText", "The excerpt matches the stored text. Its claims are unverified."),
        ])
    for _, value in blocks:
        if not value.isprintable():
            raise StudioError("Use printable text with standard line breaks")
        if request.format == "pdf":
            try:
                value.encode("cp1252")
            except UnicodeEncodeError as exc:
                raise StudioError("PDF fonts support Western European text. Use DOCX for Unicode.") from exc
    return blocks


def _render(blocks: list[tuple[str, str]], fmt: str) -> bytes:
    output = BytesIO()
    if fmt == "pdf":
        styles = getSampleStyleSheet()
        styles["Title"].alignment = 0
        styles["Title"].textColor = "#09685f"
        styles["Title"].spaceAfter = 18
        styles["BodyText"].fontSize = 11
        styles["BodyText"].leading = 16
        document = SimpleDocTemplate(output, pagesize=A4, title=blocks[0][1], author="AEGIS")
        document.build([Paragraph(escape(value), styles[style]) for style, value in blocks])
    else:
        document = Document()
        document.core_properties.title = blocks[0][1]
        document.core_properties.author = "AEGIS"
        document.styles["Title"].font.color.rgb = RGBColor.from_string("09685F")
        document.styles["Normal"].font.size = Pt(11)
        for style, value in blocks:
            document.add_paragraph(value, {"Title": "Title", "Heading2": "Heading 2",
                                           "BodyText": "Normal"}[style])
        document.save(output)
    return output.getvalue()


def create_document(policy: Policy, request: CreateRequest) -> dict:
    policy.authorize("write")
    data = _render(_blocks(policy, request), request.format)
    policy.workspace.mkdir(parents=True, exist_ok=True)
    filename = f"document_{uuid4().hex}.{request.format}"
    path = policy.resolve_output(filename)
    if path != policy.workspace.resolve() / filename:
        raise PermissionDenied("Linked output paths are forbidden")
    with path.open("xb") as file:
        file.write(data)
    return {"filename": filename, "bytes": len(data)}
