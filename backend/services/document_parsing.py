"""Hybrid digital PDF text and bounded image/scan preprocessor for document intelligence."""

from __future__ import annotations

import asyncio
import hashlib
import io
import re
import time
from dataclasses import dataclass
from typing import Literal

import pypdf
import pypdfium2 as pdfium
from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf.errors import PdfReadError

from backend.core.errors import BadRequestError, ServiceUnavailableError
from backend.schemas.bookkeeping import ExtractionMethod
from backend.services.document_validation import (
    MAX_IMAGE_PIXELS,
    MAX_UPLOAD_BYTES,
    DocumentFormat,
    _detect_signature,
)

MAX_PDF_PAGES = 25
MAX_PDF_PAGE_DIMENSION_PT = 20_000.0
MIN_RENDERED_DIMENSION_PX = 16.0
MIN_DIGITAL_CHARS_PER_PAGE = 40
MAX_TEXT_CHARS_PER_PAGE = 20_000
MAX_TOTAL_TEXT_CHARS = 120_000
MAX_RENDER_DIMENSION_PX = 2048
PDF_RENDER_DPI = 150
PARSING_TIMEOUT_SECONDS = 20.0

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MULTI_BLANK_LINES_RE = re.compile(r"\n{3,}")
_LONG_DIGIT_SEQ_RE = re.compile(r"\b\d{9,18}\b")
_GROUPED_DIGIT_SEQ_RE = re.compile(r"\b(?:\d{4}[-\s]){2,3}\d{4}\b")
_STANDALONE_PAN_RE = re.compile(r"(?<![0-9A-Z])[A-Z]{5}[0-9]{4}[A-Z](?![0-9A-Z])")


class UnreadableDocumentError(BadRequestError):
    """Raised when an uploaded PDF or image is encrypted, corrupt, empty, or over limits."""


class DocumentParsingTimeoutError(ServiceUnavailableError):
    """Raised when document parsing exceeds the bounded processing timeout."""


@dataclass(frozen=True)
class ParsedPage:
    """Normalized page representation ready for extraction without exposing raw PDFs."""

    page_number: int
    source_method: Literal["pdf_text", "ocr_vision"]
    text: str | None
    image_png_bytes: bytes | None


@dataclass(frozen=True)
class ParsedDocument:
    """Validated and bounded document bundle produced from raw Storage bytes."""

    format: DocumentFormat
    page_count: int
    extraction_method: ExtractionMethod
    ocr_used: bool
    content_sha256: str
    pages: tuple[ParsedPage, ...]
    text_truncated: bool = False
    truncated_page_numbers: tuple[int, ...] = ()


def compute_sha256(content: bytes) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of raw bytes."""
    return hashlib.sha256(content).hexdigest()


def sanitize_extracted_text(raw_text: str, *, max_chars: int = MAX_TEXT_CHARS_PER_PAGE) -> str:
    """Scrub control characters, normalize whitespace, and bound length of untrusted text."""
    cleaned = _CONTROL_CHAR_RE.sub("", raw_text or "")
    raw_lines = cleaned.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines = [line.rstrip() for line in raw_lines]
    normalized = _MULTI_BLANK_LINES_RE.sub("\n\n", "\n".join(lines)).strip()
    if len(normalized) > max_chars:
        return normalized[:max_chars]
    return normalized


def mask_sensitive_numeric_sequences(text: str) -> str:
    """Mask bank/card digit runs (9-18 digits or 4-digit groups) and standalone PANs."""
    masked = _LONG_DIGIT_SEQ_RE.sub(lambda match: f"****{match.group(0)[-4:]}", text)
    masked = _GROUPED_DIGIT_SEQ_RE.sub(lambda match: f"****{match.group(0)[-4:]}", masked)
    masked = _STANDALONE_PAN_RE.sub(lambda match: f"******{match.group(0)[-4:]}", masked)
    return masked


def _is_usable_digital_text(text: str) -> bool:
    """Determine whether extracted PDF page text is dense and readable enough to skip OCR."""
    compact = "".join(ch for ch in text if not ch.isspace())
    if len(compact) < MIN_DIGITAL_CHARS_PER_PAGE:
        return False
    replacement_count = compact.count("\ufffd")
    if replacement_count / len(compact) > 0.10:
        return False
    readable_count = sum(1 for ch in compact if ch.isalnum() or ch in "₹$%.,:/-()@#&+")
    return (readable_count / len(compact)) >= 0.45


def _normalize_image_to_clean_png(
    img: Image.Image,
    *,
    max_dimension: int | None = None,
    max_pixels: int | None = None,
) -> bytes:
    """Validate dimensions before decode, apply EXIF orientation, strip metadata, encode PNG."""
    effective_max_dim = MAX_RENDER_DIMENSION_PX if max_dimension is None else max_dimension
    effective_max_pixels = MAX_IMAGE_PIXELS if max_pixels is None else max_pixels
    raw_width, raw_height = img.size
    if raw_width <= 0 or raw_height <= 0 or (raw_width * raw_height) > effective_max_pixels:
        raise UnreadableDocumentError("Image dimensions exceed maximum permitted pixel limits.")

    oriented = ImageOps.exif_transpose(img)
    width, height = oriented.size
    if width <= 0 or height <= 0 or (width * height) > effective_max_pixels:
        raise UnreadableDocumentError("Image dimensions exceed maximum permitted pixel limits.")

    rgb = oriented.convert("RGB")
    if max(width, height) > effective_max_dim:
        rgb.thumbnail((effective_max_dim, effective_max_dim), Image.Resampling.LANCZOS)

    out = io.BytesIO()
    rgb.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _parse_image_bytes(content: bytes, *, fmt: DocumentFormat, sha256_hex: str) -> ParsedDocument:
    try:
        with Image.open(io.BytesIO(content)) as img:
            clean_png = _normalize_image_to_clean_png(img)
    except UnreadableDocumentError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        raise UnreadableDocumentError("Uploaded image could not be decoded safely.") from None

    return ParsedDocument(
        format=fmt,
        page_count=1,
        extraction_method=ExtractionMethod.ocr_vision,
        ocr_used=True,
        content_sha256=sha256_hex,
        pages=(
            ParsedPage(
                page_number=1,
                source_method="ocr_vision",
                text=None,
                image_png_bytes=clean_png,
            ),
        ),
    )


def _compute_render_scale(page: pdfium.PdfPage) -> float:
    width_pt, height_pt = page.get_size()
    if (
        width_pt <= 0
        or height_pt <= 0
        or width_pt > MAX_PDF_PAGE_DIMENSION_PT
        or height_pt > MAX_PDF_PAGE_DIMENSION_PT
    ):
        raise UnreadableDocumentError(
            "PDF page dimensions are invalid or exceed maximum permitted geometry."
        )
    base_scale = PDF_RENDER_DPI / 72.0
    max_dim_scale = MAX_RENDER_DIMENSION_PX / max(width_pt, height_pt)
    max_pixel_scale = (MAX_IMAGE_PIXELS / (width_pt * height_pt)) ** 0.5
    scale = min(base_scale, max_dim_scale, max_pixel_scale)
    est_width = width_pt * scale
    est_height = height_pt * scale
    if (
        scale <= 0
        or est_width < MIN_RENDERED_DIMENSION_PX
        or est_height < MIN_RENDERED_DIMENSION_PX
        or est_width * est_height > MAX_IMAGE_PIXELS
    ):
        raise UnreadableDocumentError(
            "PDF page dimensions cannot be rendered safely within pixel limits."
        )
    return scale


def _render_pdf_pages(
    content: bytes,
    page_indices: list[int],
    *,
    deadline: float,
) -> dict[int, bytes]:
    rendered: dict[int, bytes] = {}
    pdf_doc = pdfium.PdfDocument(content)
    try:
        for idx in page_indices:
            if time.monotonic() > deadline:
                raise DocumentParsingTimeoutError(
                    "PDF page rendering exceeded the configured time limit."
                )
            page = pdf_doc[idx]
            try:
                scale = _compute_render_scale(page)
                bitmap = page.render(scale=scale)
                try:
                    pil_img = bitmap.to_pil()
                    try:
                        rendered[idx] = _normalize_image_to_clean_png(pil_img)
                    finally:
                        pil_img.close()
                finally:
                    bitmap.close()
            finally:
                page.close()
    except (UnreadableDocumentError, DocumentParsingTimeoutError):
        raise
    except Exception:
        raise UnreadableDocumentError("Failed to render scanned PDF page cleanly.") from None
    finally:
        pdf_doc.close()
    return rendered


def _parse_pdf_bytes(
    content: bytes,
    *,
    sha256_hex: str,
    max_pages: int,
    timeout_seconds: float,
) -> ParsedDocument:
    deadline = time.monotonic() + timeout_seconds
    try:
        reader = pypdf.PdfReader(io.BytesIO(content), strict=False)
    except PdfReadError:
        raise UnreadableDocumentError("Uploaded PDF structure is corrupt or unreadable.") from None
    except Exception:
        raise UnreadableDocumentError("Failed to read uploaded PDF.") from None

    if reader.is_encrypted:
        raise UnreadableDocumentError("Encrypted or password-protected PDFs are not supported.")

    try:
        page_count = len(reader.pages)
    except Exception:
        raise UnreadableDocumentError("PDF page tree could not be inspected.") from None

    if page_count == 0:
        raise UnreadableDocumentError("Uploaded PDF contains no pages.")
    if page_count > max_pages:
        raise UnreadableDocumentError(
            f"Uploaded PDF has {page_count} pages, exceeding the limit of {max_pages} pages."
        )

    extracted_texts: dict[int, str] = {}
    ocr_needed_indices: list[int] = []
    truncated_pages: list[int] = []
    total_text_chars = 0

    for idx in range(page_count):
        if time.monotonic() > deadline:
            raise DocumentParsingTimeoutError(
                "PDF text extraction exceeded the processing time limit."
            )
        try:
            raw_page_text = reader.pages[idx].extract_text() or ""
        except Exception:
            raw_page_text = ""

        # Track per-page truncation before clamping to MAX_TEXT_CHARS_PER_PAGE.
        full_cleaned = sanitize_extracted_text(raw_page_text, max_chars=len(raw_page_text) + 1)
        page_was_truncated = len(full_cleaned) > MAX_TEXT_CHARS_PER_PAGE
        cleaned = full_cleaned[:MAX_TEXT_CHARS_PER_PAGE]
        if _is_usable_digital_text(cleaned):
            remaining_budget = max(0, MAX_TOTAL_TEXT_CHARS - total_text_chars)
            bounded = cleaned[:remaining_budget]
            if len(bounded) < len(cleaned) or page_was_truncated:
                truncated_pages.append(idx + 1)
            if remaining_budget == 0 and cleaned:
                extracted_texts[idx] = "[Digital page text omitted after 120,000-character limit.]"
            else:
                extracted_texts[idx] = bounded
                total_text_chars += len(bounded)
        else:
            ocr_needed_indices.append(idx)

    rendered_pages: dict[int, bytes] = {}
    if ocr_needed_indices:
        rendered_pages = _render_pdf_pages(content, ocr_needed_indices, deadline=deadline)

    pages: list[ParsedPage] = []
    for idx in range(page_count):
        if idx in extracted_texts:
            pages.append(
                ParsedPage(
                    page_number=idx + 1,
                    source_method="pdf_text",
                    text=extracted_texts[idx],
                    image_png_bytes=None,
                )
            )
        else:
            pages.append(
                ParsedPage(
                    page_number=idx + 1,
                    source_method="ocr_vision",
                    text=None,
                    image_png_bytes=rendered_pages[idx],
                )
            )

    if not ocr_needed_indices:
        method = ExtractionMethod.pdf_text
        ocr_used = False
    elif not extracted_texts:
        method = ExtractionMethod.ocr_vision
        ocr_used = True
    else:
        method = ExtractionMethod.hybrid
        ocr_used = True

    return ParsedDocument(
        format=DocumentFormat.pdf,
        page_count=page_count,
        extraction_method=method,
        ocr_used=ocr_used,
        content_sha256=sha256_hex,
        pages=tuple(pages),
        text_truncated=bool(truncated_pages),
        truncated_page_numbers=tuple(truncated_pages),
    )


def _parse_document_sync(
    content: bytes,
    *,
    expected_content_type: str | None,
    max_pages: int,
    timeout_seconds: float,
) -> ParsedDocument:
    if not isinstance(content, bytes) or not content:
        raise UnreadableDocumentError("Document content is empty.")
    if len(content) > MAX_UPLOAD_BYTES:
        raise UnreadableDocumentError(
            f"Document content exceeds maximum size of {MAX_UPLOAD_BYTES} bytes."
        )

    try:
        detected_format = _detect_signature(content)
    except BadRequestError as exc:
        raise UnreadableDocumentError(exc.message) from None

    expected_ct_by_format = {
        DocumentFormat.pdf: "application/pdf",
        DocumentFormat.jpeg: "image/jpeg",
        DocumentFormat.png: "image/png",
        DocumentFormat.webp: "image/webp",
    }
    if expected_content_type is not None:
        normalized_ct = expected_content_type.split(";", 1)[0].strip().lower()
        if normalized_ct and normalized_ct != expected_ct_by_format[detected_format]:
            raise UnreadableDocumentError(
                f"Stored Content-Type '{normalized_ct}' does not match detected document signature."
            )

    sha256_hex = compute_sha256(content)
    if detected_format == DocumentFormat.pdf:
        return _parse_pdf_bytes(
            content,
            sha256_hex=sha256_hex,
            max_pages=max_pages,
            timeout_seconds=timeout_seconds,
        )
    return _parse_image_bytes(content, fmt=detected_format, sha256_hex=sha256_hex)


async def parse_document_bytes(
    content: bytes,
    *,
    expected_content_type: str | None = None,
    max_pages: int = MAX_PDF_PAGES,
    timeout_seconds: float = PARSING_TIMEOUT_SECONDS,
) -> ParsedDocument:
    """Safely parse digital/scanned PDF or image bytes within strict size, page, and time caps.

    Note: ``asyncio.wait_for(asyncio.to_thread(...))`` guarantees caller-facing timeout
    enforcement via ``DocumentParsingTimeoutError``, though Python cannot forcibly terminate an
    in-flight native C extension call (e.g., inside ``pypdfium2``/``Pillow``) until it yields.
    """
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(
                _parse_document_sync,
                content,
                expected_content_type=expected_content_type,
                max_pages=max_pages,
                timeout_seconds=timeout_seconds,
            ),
            timeout=timeout_seconds + 1.0,
        )
    except TimeoutError:
        raise DocumentParsingTimeoutError(
            "Document parsing exceeded the maximum permitted processing duration."
        ) from None
