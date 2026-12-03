"""Decide how to read an uploaded file: Factur-X, text PDF or scan."""

import io

import pdfplumber

from app.ingestion.facturx import FACTURX_FILENAME
from app.schemas import SourceType

PDF_MAGIC = b"%PDF-"
IMAGE_TYPES = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png"}
# Below this many characters, a PDF is treated as a scan (no usable text layer).
MIN_TEXT_CHARS = 50
# Limits for hostile files (CLAUDE.md section 12). An invoice has a few pages; an A4 page
# scanned at 600 dpi is about 35 million pixels.
MAX_PDF_PAGES = 20
MAX_IMAGE_PIXELS = 40_000_000


class UnsupportedFileError(ValueError):
    pass


def mime_type_of(data: bytes) -> str:
    if data.startswith(PDF_MAGIC):
        return "application/pdf"
    for magic, mime in IMAGE_TYPES.items():
        if data.startswith(magic):
            return mime
    raise UnsupportedFileError("only PDF, JPEG and PNG files are accepted")


def check_readable(data: bytes) -> str:
    """Open the file before anything else uses it: a broken or oversized document is
    refused with a clear message instead of failing later. Returns the MIME type."""
    mime = mime_type_of(data)
    if mime == "application/pdf":
        try:
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                pages = len(pdf.pages)
        except Exception as exc:  # pdfminer raises many types for broken files
            raise UnsupportedFileError("the PDF file is damaged or unreadable") from exc
        if pages == 0:
            raise UnsupportedFileError("the PDF file has no pages")
        if pages > MAX_PDF_PAGES:
            raise UnsupportedFileError(f"the PDF has {pages} pages (at most {MAX_PDF_PAGES})")
        return mime
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as image:  # reads the header, not the pixels
            width, height = image.size
            if width * height > MAX_IMAGE_PIXELS:
                raise UnsupportedFileError(f"the image is too large ({width} x {height} pixels)")
            image.verify()
    except UnsupportedFileError:
        raise
    except Image.DecompressionBombError as exc:  # Pillow's own guard, above our limit
        raise UnsupportedFileError("the image is too large") from exc
    except Exception as exc:
        raise UnsupportedFileError("the image file is damaged or unreadable") from exc
    return mime


def pdf_text(data: bytes) -> str:
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return "\n".join(page.extract_text() or "" for page in pdf.pages)


def has_facturx_attachment(data: bytes) -> bool:
    from pypdf import PdfReader

    try:
        return FACTURX_FILENAME in PdfReader(io.BytesIO(data)).attachments
    except Exception:
        return False


def detect_source_type(data: bytes) -> SourceType:
    """Check the file's content, never its name or declared type."""
    mime = mime_type_of(data)
    if mime != "application/pdf":
        return SourceType.SCAN
    if has_facturx_attachment(data):
        return SourceType.FACTURX
    if len(pdf_text(data).strip()) >= MIN_TEXT_CHARS:
        return SourceType.TEXT_PDF
    return SourceType.SCAN
