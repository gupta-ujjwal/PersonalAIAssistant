"""Document and image processing for the Telegram AI assistant."""

import logging
from io import BytesIO

logger = logging.getLogger(__name__)


async def extract_pdf_text(data: bytes) -> str:
    """Extract text from a PDF file."""
    from pypdf import PdfReader

    reader = PdfReader(BytesIO(data))
    pages = []
    for i, page in enumerate(reader.pages):
        text = page.extract_text() or ""
        if text.strip():
            pages.append(f"[Page {i + 1}]\n{text.strip()}")
    return "\n\n".join(pages) if pages else ""


async def extract_docx_text(data: bytes) -> str:
    """Extract text from a DOCX file."""
    from docx import Document

    doc = Document(BytesIO(data))
    paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
    return "\n\n".join(paragraphs)


async def extract_text_from_file(data: bytes, filename: str) -> str:
    """Extract text from a document based on its filename extension.

    Returns extracted text, or empty string if unsupported/empty.
    """
    lower = filename.lower()
    try:
        if lower.endswith(".pdf"):
            return await extract_pdf_text(data)
        elif lower.endswith(".docx"):
            return await extract_docx_text(data)
        elif lower.endswith(".txt") or lower.endswith(".md") or lower.endswith(".csv"):
            return data.decode("utf-8", errors="replace")
        else:
            return ""
    except Exception:
        logger.exception("Failed to extract text from %s", filename)
        return ""
