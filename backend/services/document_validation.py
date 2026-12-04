"""Validation, signature inspection, and filename sanitization for uploaded documents."""

from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

from PIL import Image, UnidentifiedImageError

from backend.core.errors import BadRequestError

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB
MAX_IMAGE_PIXELS = 25_000_000
MAX_FILENAME_LENGTH = 120

_PDF_HEADER_RE = re.compile(rb"^%PDF-[12]\.\d(?:[\r\n\t \x00]|$)")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_DISALLOWED_ASCII_RE = re.compile(r"[^A-Za-z0-9._-]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")
_MULTI_DOT_RE = re.compile(r"\.{2,}")


class DocumentFormat(StrEnum):
    """Supported document binary formats accepted at upload time."""

    pdf = "pdf"
    jpeg = "jpeg"
    png = "png"
    webp = "webp"


_FORMAT_RULES: dict[DocumentFormat, tuple[frozenset[str], str]] = {
    DocumentFormat.pdf: (frozenset({".pdf"}), "application/pdf"),
    DocumentFormat.jpeg: (frozenset({".jpg", ".jpeg"}), "image/jpeg"),
    DocumentFormat.png: (frozenset({".png"}), "image/png"),
    DocumentFormat.webp: (frozenset({".webp"}), "image/webp"),
}

_PILLOW_TO_FORMAT: dict[str, DocumentFormat] = {
    "JPEG": DocumentFormat.jpeg,
    "PNG": DocumentFormat.png,
    "WEBP": DocumentFormat.webp,
}


class DocumentValidationError(BadRequestError):
    """Raised when an uploaded document fails size, filename, MIME, or signature checks."""


class DocumentTooLargeError(DocumentValidationError):
    """Raised when an uploaded document exceeds MAX_UPLOAD_BYTES."""


@dataclass(frozen=True)
class ValidatedDocument:
    """Validated upload metadata and bytes ready for storage and repository persistence."""

    format: DocumentFormat
    content_type: str
    extension: str
    sanitized_filename: str
    size_bytes: int
    content: bytes


def sanitize_filename(filename: str | None) -> str:
    """Return a safe ASCII basename with traversal, directory, and control chars removed."""
    if not isinstance(filename, str) or not filename.strip():
        return "upload.bin"

    # Extract final path segment across both Windows and Unix path separators.
    raw_segments = [seg for seg in re.split(r"[/\\]+", filename) if seg]
    if not raw_segments:
        return "upload.bin"

    basename = _CONTROL_CHARS_RE.sub("", raw_segments[-1]).strip()
    if not basename or basename in (".", ".."):
        return "upload.bin"

    basename = _DRIVE_PREFIX_RE.sub("", basename)
    normalized = unicodedata.normalize("NFKD", basename)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    cleaned = _DISALLOWED_ASCII_RE.sub("_", ascii_only)
    cleaned = _MULTI_UNDERSCORE_RE.sub("_", cleaned)
    cleaned = _MULTI_DOT_RE.sub(".", cleaned)
    cleaned = cleaned.strip("._-")

    if not cleaned:
        return "upload.bin"

    if "." in cleaned:
        raw_stem, raw_ext = cleaned.rsplit(".", 1)
        stem = raw_stem.strip("._-") or "upload"
        ext_chars = re.sub(r"[^A-Za-z0-9]", "", raw_ext).lower()
        ext = f".{ext_chars}" if ext_chars else ""
    else:
        stem = cleaned
        ext = ""

    max_stem_len = MAX_FILENAME_LENGTH - len(ext)
    if max_stem_len <= 0:
        return "upload.bin"

    if len(stem) > max_stem_len:
        stem = stem[:max_stem_len].rstrip("._-") or "upload"

    return f"{stem}{ext}"


def _extract_extension(sanitized_filename: str) -> str:
    if "." not in sanitized_filename:
        return ""
    return f".{sanitized_filename.rsplit('.', 1)[1].lower()}"


def _normalize_content_type(content_type: str | None) -> str:
    if not isinstance(content_type, str):
        return ""
    return content_type.split(";", 1)[0].strip().lower()


def _detect_signature(content: bytes) -> DocumentFormat:
    """Detect format strictly from leading binary signature and validate payload structure."""
    if _PDF_HEADER_RE.match(content[:16]):
        return DocumentFormat.pdf

    if content.startswith(b"\xff\xd8\xff"):
        expected_format = DocumentFormat.jpeg
    elif content.startswith(b"\x89PNG\r\n\x1a\n"):
        expected_format = DocumentFormat.png
    elif len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        expected_format = DocumentFormat.webp
    else:
        raise DocumentValidationError("Unsupported or unrecognized file signature.")

    return _verify_image_payload(content, expected_format)


def _verify_image_payload(content: bytes, expected_format: DocumentFormat) -> DocumentFormat:
    try:
        with Image.open(io.BytesIO(content)) as img:
            width, height = img.size
            if width <= 0 or height <= 0 or (width * height) > MAX_IMAGE_PIXELS:
                raise DocumentValidationError("Uploaded image dimensions exceed permitted limits.")
            detected = _PILLOW_TO_FORMAT.get(img.format or "")
            if detected != expected_format:
                raise DocumentValidationError(
                    "Uploaded image contents do not match its file signature."
                )
            img.verify()
    except DocumentValidationError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        raise DocumentValidationError(
            "Uploaded file could not be verified as a valid image."
        ) from None

    return expected_format


def validate_document_upload(
    *,
    filename: str | None,
    content_type: str | None,
    content: bytes,
) -> ValidatedDocument:
    """Validate uploaded bytes, signature, declared MIME type, extension, and filename."""
    if not isinstance(content, bytes):
        raise DocumentValidationError("Uploaded content must be bytes.")

    size_bytes = len(content)
    if size_bytes == 0:
        raise DocumentValidationError("Uploaded file must not be empty.")
    if size_bytes > MAX_UPLOAD_BYTES:
        raise DocumentTooLargeError(
            f"Uploaded file exceeds maximum allowed size of {MAX_UPLOAD_BYTES} bytes.",
            details={"max_bytes": MAX_UPLOAD_BYTES, "size_bytes": size_bytes},
        )

    detected_format = _detect_signature(content)
    allowed_extensions, expected_mime = _FORMAT_RULES[detected_format]

    safe_filename = sanitize_filename(filename)
    extension = _extract_extension(safe_filename)
    if extension not in allowed_extensions:
        raise DocumentValidationError(
            f"Filename extension '{extension or '(none)'}' does not match detected format "
            f"'{detected_format.value}'."
        )

    normalized_ct = _normalize_content_type(content_type)
    if normalized_ct != expected_mime:
        raise DocumentValidationError(
            f"Declared Content-Type '{normalized_ct or '(none)'}' does not match detected format "
            f"'{detected_format.value}' (expected '{expected_mime}')."
        )

    return ValidatedDocument(
        format=detected_format,
        content_type=expected_mime,
        extension=extension,
        sanitized_filename=safe_filename,
        size_bytes=size_bytes,
        content=content,
    )
