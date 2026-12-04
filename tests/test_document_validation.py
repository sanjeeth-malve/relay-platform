"""Offline tests for document binary signatures, MIME/extension alignment, and sanitization."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from backend.services.document_validation import (
    MAX_FILENAME_LENGTH,
    MAX_UPLOAD_BYTES,
    DocumentFormat,
    DocumentTooLargeError,
    DocumentValidationError,
    sanitize_filename,
    validate_document_upload,
)


def _make_image_bytes(fmt: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color=(12, 34, 56)).save(buf, format=fmt)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("filename", "content_type", "payload", "expected_format", "expected_mime", "expected_ext"),
    [
        (
            "invoice-2026.PDF",
            "application/pdf; charset=binary",
            b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n",
            DocumentFormat.pdf,
            "application/pdf",
            ".pdf",
        ),
        (
            "receipt.jpg",
            "image/jpeg",
            _make_image_bytes("JPEG"),
            DocumentFormat.jpeg,
            "image/jpeg",
            ".jpg",
        ),
        (
            "receipt.JPEG",
            "IMAGE/JPEG",
            _make_image_bytes("JPEG"),
            DocumentFormat.jpeg,
            "image/jpeg",
            ".jpeg",
        ),
        (
            "scan.png",
            "image/png",
            _make_image_bytes("PNG"),
            DocumentFormat.png,
            "image/png",
            ".png",
        ),
        (
            "photo.webp",
            "image/webp",
            _make_image_bytes("WEBP"),
            DocumentFormat.webp,
            "image/webp",
            ".webp",
        ),
    ],
)
def test_valid_signatures_and_strict_agreement(
    filename: str,
    content_type: str,
    payload: bytes,
    expected_format: DocumentFormat,
    expected_mime: str,
    expected_ext: str,
) -> None:
    validated = validate_document_upload(
        filename=filename,
        content_type=content_type,
        content=payload,
    )
    assert validated.format == expected_format
    assert validated.content_type == expected_mime
    assert validated.extension == expected_ext
    assert validated.size_bytes == len(payload)
    assert validated.content == payload


def test_empty_and_oversized_files_rejected() -> None:
    with pytest.raises(DocumentValidationError, match="empty"):
        validate_document_upload(filename="empty.pdf", content_type="application/pdf", content=b"")

    max_pdf = b"%PDF-1.4\n" + (b"0" * (MAX_UPLOAD_BYTES - 9))
    assert len(max_pdf) == MAX_UPLOAD_BYTES
    ok = validate_document_upload(
        filename="max.pdf", content_type="application/pdf", content=max_pdf
    )
    assert ok.size_bytes == MAX_UPLOAD_BYTES

    too_big = max_pdf + b"x"
    with pytest.raises(DocumentTooLargeError) as exc_info:
        validate_document_upload(
            filename="huge.pdf",
            content_type="application/pdf",
            content=too_big,
        )
    assert exc_info.value.details["max_bytes"] == MAX_UPLOAD_BYTES
    assert exc_info.value.details["size_bytes"] == MAX_UPLOAD_BYTES + 1


@pytest.mark.parametrize(
    ("filename", "content_type", "payload"),
    [
        ("vector.svg", "image/svg+xml", b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'),
        ("page.html", "text/html", b"<!DOCTYPE html><html><script>alert(1)</script></html>"),
        ("payload.exe", "application/octet-stream", b"MZ\x90\x00\x03\x00\x00\x00"),
        ("binary.bin", "application/octet-stream", b"\x7fELF\x02\x01\x01\x00"),
        ("data.csv", "text/csv", b"date,amount\n2026-11-01,100.00\n"),
        ("random.pdf", "application/pdf", b"NOT_A_PDF_HEADER"),
        ("fake.jpg", "image/jpeg", b"\xff\xd8\xffcorrupted-not-real-jpeg"),
        ("fake.png", "image/png", b"\x89PNG\r\n\x1a\ncorrupted-not-real-png"),
        ("fake.webp", "image/webp", b"RIFF\x00\x00\x00\x00WEBPcorrupt"),
    ],
)
def test_dangerous_unknown_and_corrupt_signatures_rejected(
    filename: str,
    content_type: str,
    payload: bytes,
) -> None:
    with pytest.raises(DocumentValidationError):
        validate_document_upload(
            filename=filename,
            content_type=content_type,
            content=payload,
        )


def test_mime_and_extension_must_match_detected_signature() -> None:
    png_bytes = _make_image_bytes("PNG")
    pdf_bytes = b"%PDF-1.4\n%%EOF\n"
    jpg_bytes = _make_image_bytes("JPEG")

    # PNG bytes pretending to be JPEG via extension
    with pytest.raises(DocumentValidationError, match="extension"):
        validate_document_upload(filename="spoof.jpg", content_type="image/png", content=png_bytes)

    # PNG bytes with PNG extension but wrong Content-Type
    with pytest.raises(DocumentValidationError, match="Content-Type"):
        validate_document_upload(filename="ok.png", content_type="image/jpeg", content=png_bytes)

    # Missing Content-Type
    with pytest.raises(DocumentValidationError, match="Content-Type"):
        validate_document_upload(filename="ok.pdf", content_type=None, content=pdf_bytes)

    # Missing extension
    with pytest.raises(DocumentValidationError, match="extension"):
        validate_document_upload(filename="noext", content_type="image/jpeg", content=jpg_bytes)


def test_filename_sanitization_unix_windows_unicode_control_and_length() -> None:
    assert sanitize_filename(None) == "upload.bin"
    assert sanitize_filename("") == "upload.bin"
    assert sanitize_filename(".") == "upload.bin"
    assert sanitize_filename("..") == "upload.bin"
    assert sanitize_filename("folder/..") == "upload.bin"
    assert sanitize_filename("C:\\") == "upload.bin"
    assert sanitize_filename("../../../etc/inv\x00oice.pdf") == "invoice.pdf"
    assert (
        sanitize_filename(r"C:\Users\Sanjeet\..\..\Docs\Tax Invoice #1 (Final).PDF")
        == "Tax_Invoice_1_Final.pdf"
    )
    assert sanitize_filename("r\u00e9sum\u00e9 \u202e(final)\u0007.pdf") == "resume_final.pdf"
    assert sanitize_filename(".hidden..file..png") == "hidden.file.png"
    assert ".." not in sanitize_filename("a....b.jpeg")

    long_name = ("a" * 200) + ".webp"
    sanitized_long = sanitize_filename(long_name)
    assert len(sanitized_long) <= MAX_FILENAME_LENGTH
    assert sanitized_long.endswith(".webp")
    assert sanitized_long.isascii()
