"""Tests for bounded digital PDF text extraction and scanned PDF/image OCR preprocessing."""

from __future__ import annotations

import io
import time

import pypdf
import pytest
from PIL import Image

from backend.schemas.bookkeeping import ExtractionMethod
from backend.services.document_parsing import (
    DocumentParsingTimeoutError,
    UnreadableDocumentError,
    compute_sha256,
    mask_sensitive_numeric_sequences,
    parse_document_bytes,
    sanitize_extracted_text,
)
from backend.services.document_validation import MAX_UPLOAD_BYTES, DocumentFormat


def _escape_pdf_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_pdf_from_page_texts(
    page_texts: list[str | None],
    *,
    media_box: tuple[int, int] = (612, 792),
) -> bytes:
    """Construct a valid minimal PDF with Helvetica text streams and/or vector-only blank pages."""
    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog_id = add_obj(b"")
    pages_id = add_obj(b"")
    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    page_ids: list[int] = []
    for text in page_texts:
        if text is not None:
            escaped = _escape_pdf_text(text)
            stream_data = f"BT\n/F1 12 Tf\n72 720 Td\n({escaped}) Tj\nET\n".encode("latin-1")
        else:
            # Vector graphic only (no text operators) so pypdf extracts no text and PDFium renders.
            stream_data = b"0.2 0.3 0.4 rg\n72 680 200 40 re f\n"
        content_id = add_obj(
            f"<< /Length {len(stream_data)} >>\nstream\n".encode("ascii")
            + stream_data
            + b"\nendstream"
        )
        page_id = add_obj(
            (
                f"<< /Type /Page /Parent {pages_id} 0 R "
                f"/MediaBox [0 0 {media_box[0]} {media_box[1]}] "
                f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
                f"/Contents {content_id} 0 R >>"
            ).encode("ascii")
        )
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii")
    objects[pages_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode(
        "ascii"
    )

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{index} 0 obj\n".encode("ascii"))
        out.extend(obj)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for offset in offsets:
        out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    out.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


def _make_image_bytes(
    fmt: str,
    *,
    size: tuple[int, int] = (320, 180),
    exif_orientation: int | None = None,
) -> bytes:
    img = Image.new("RGB", size, color=(240, 245, 250))
    buf = io.BytesIO()
    if exif_orientation is not None:
        exif = Image.Exif()
        exif[274] = exif_orientation
        img.save(buf, format=fmt, exif=exif.tobytes())
    else:
        img.save(buf, format=fmt)
    return buf.getvalue()


async def test_parse_digital_pdf_extracts_text_without_ocr() -> None:
    pdf_bytes = _build_pdf_from_page_texts(
        [
            "TAX INVOICE INV-2026-001 GSTIN 29AABCS1429B1ZQ Taxable 1000.00 CGST 90.00 SGST 90.00",
            "Continuation Page 2 Supplier Apex Components Pvt Ltd Total Invoice Value INR 1180.00",
        ]
    )
    parsed = await parse_document_bytes(pdf_bytes, expected_content_type="application/pdf")

    assert parsed.format == DocumentFormat.pdf
    assert parsed.page_count == 2
    assert parsed.extraction_method == ExtractionMethod.pdf_text
    assert parsed.ocr_used is False
    assert parsed.content_sha256 == compute_sha256(pdf_bytes)
    assert all(p.source_method == "pdf_text" and p.image_png_bytes is None for p in parsed.pages)
    assert "INV-2026-001" in (parsed.pages[0].text or "")
    assert "Apex Components" in (parsed.pages[1].text or "")


async def test_parse_scanned_pdf_renders_clean_png_pages() -> None:
    pdf_bytes = _build_pdf_from_page_texts([None, None])
    parsed = await parse_document_bytes(pdf_bytes, expected_content_type="application/pdf")

    assert parsed.format == DocumentFormat.pdf
    assert parsed.page_count == 2
    assert parsed.extraction_method == ExtractionMethod.ocr_vision
    assert parsed.ocr_used is True
    for idx, page in enumerate(parsed.pages, start=1):
        assert page.page_number == idx
        assert page.source_method == "ocr_vision"
        assert page.text is None
        assert page.image_png_bytes is not None
        assert page.image_png_bytes.startswith(b"\x89PNG\r\n\x1a\n")


async def test_parse_hybrid_pdf_combines_digital_text_and_rendered_ocr_page() -> None:
    pdf_bytes = _build_pdf_from_page_texts(
        [
            (
                "MONTHLY BANK STATEMENT Period 2026-11 "
                "Opening Balance 100000.00 Closing Balance 112000.00"
            ),
            None,
        ]
    )
    parsed = await parse_document_bytes(pdf_bytes, expected_content_type="application/pdf")

    assert parsed.extraction_method == ExtractionMethod.hybrid
    assert parsed.ocr_used is True
    assert parsed.page_count == 2
    assert parsed.pages[0].source_method == "pdf_text"
    assert parsed.pages[0].text is not None
    assert parsed.pages[0].image_png_bytes is None
    assert parsed.pages[1].source_method == "ocr_vision"
    assert parsed.pages[1].text is None
    assert parsed.pages[1].image_png_bytes is not None


async def test_parse_images_applies_exif_clamps_dimensions_and_strips_metadata() -> None:
    jpeg_bytes = _make_image_bytes("JPEG", size=(3000, 1200), exif_orientation=6)
    parsed_jpeg = await parse_document_bytes(jpeg_bytes, expected_content_type="image/jpeg")

    assert parsed_jpeg.format == DocumentFormat.jpeg
    assert parsed_jpeg.page_count == 1
    assert parsed_jpeg.extraction_method == ExtractionMethod.ocr_vision
    assert parsed_jpeg.ocr_used is True
    clean_png = parsed_jpeg.pages[0].image_png_bytes
    assert clean_png is not None
    with Image.open(io.BytesIO(clean_png)) as decoded:
        assert decoded.format == "PNG"
        # Orientation=6 rotates 3000x1200 -> 1200x3000, then clamped to max 2048.
        assert decoded.height == 2048
        assert decoded.width < decoded.height
        assert "exif" not in decoded.info

    png_parsed = await parse_document_bytes(
        _make_image_bytes("PNG"),
        expected_content_type="image/png",
    )
    assert png_parsed.format == DocumentFormat.png

    webp_parsed = await parse_document_bytes(
        _make_image_bytes("WEBP"),
        expected_content_type="image/webp",
    )
    assert webp_parsed.format == DocumentFormat.webp


async def test_parse_rejects_encrypted_corrupt_empty_zero_page_and_over_limit_pdfs() -> None:
    with pytest.raises(UnreadableDocumentError, match="empty"):
        await parse_document_bytes(b"")

    with pytest.raises(UnreadableDocumentError, match="maximum size"):
        await parse_document_bytes(b"%PDF-" + b"0" * MAX_UPLOAD_BYTES)

    # Corrupt PDF
    with pytest.raises(UnreadableDocumentError, match="corrupt|read|page"):
        await parse_document_bytes(b"%PDF-1.4\nnot-a-valid-pdf-body")

    # Encrypted PDF
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.encrypt("secret-password")
    enc_buf = io.BytesIO()
    writer.write(enc_buf)
    with pytest.raises(UnreadableDocumentError, match="Encrypted"):
        await parse_document_bytes(enc_buf.getvalue(), expected_content_type="application/pdf")

    # Zero-page PDF
    empty_writer = pypdf.PdfWriter()
    empty_buf = io.BytesIO()
    empty_writer.write(empty_buf)
    with pytest.raises(UnreadableDocumentError, match="no pages"):
        await parse_document_bytes(empty_buf.getvalue(), expected_content_type="application/pdf")

    # Over page cap
    three_page_pdf = _build_pdf_from_page_texts(
        [
            "Page 1 invoice text sufficiently long for digital PDF detection GSTIN 29AABCS1429B1ZQ",
            "Page 2 invoice text sufficiently long for digital PDF detection GSTIN 29AABCS1429B1ZQ",
            "Page 3 invoice text sufficiently long for digital PDF detection GSTIN 29AABCS1429B1ZQ",
        ]
    )
    with pytest.raises(UnreadableDocumentError, match="exceeding the limit"):
        await parse_document_bytes(three_page_pdf, max_pages=2)

    # Stored content_type mismatch
    with pytest.raises(UnreadableDocumentError, match="Content-Type"):
        await parse_document_bytes(three_page_pdf, expected_content_type="image/png")


async def test_parse_rejects_oversized_image_pixels_and_enforces_timeout(monkeypatch) -> None:
    png_bytes = _make_image_bytes("PNG", size=(200, 200))
    monkeypatch.setattr("backend.services.document_parsing.MAX_IMAGE_PIXELS", 10_000)
    with pytest.raises(UnreadableDocumentError, match="pixel limits"):
        await parse_document_bytes(png_bytes, expected_content_type="image/png")

    monkeypatch.setattr("backend.services.document_parsing.MAX_IMAGE_PIXELS", 25_000_000)

    class _SlowPage:
        def extract_text(self) -> str:
            time.sleep(0.05)
            return "Slow page text"

    class _SlowReader:
        is_encrypted = False
        pages = [_SlowPage(), _SlowPage()]

    slow_pdf = _build_pdf_from_page_texts(["Page 1 text", "Page 2 text"])
    monkeypatch.setattr(
        "backend.services.document_parsing.pypdf.PdfReader",
        lambda *args, **kwargs: _SlowReader(),
    )
    with pytest.raises(DocumentParsingTimeoutError):
        await parse_document_bytes(
            slow_pdf,
            expected_content_type="application/pdf",
            timeout_seconds=0.01,
        )


def test_text_sanitization_and_sensitive_numeric_masking() -> None:
    dirty = "Line\x00 One\r\n\r\n\r\n\r\nLine\x07 Two   \nEnd"
    cleaned = sanitize_extracted_text(dirty, max_chars=25)
    assert "\x00" not in cleaned
    assert "\x07" not in cleaned
    assert cleaned == "Line One\n\nLine Two\nEnd"

    bounded = sanitize_extracted_text("A" * 50, max_chars=12)
    assert len(bounded) == 12

    masked = mask_sensitive_numeric_sequences(
        "Acct 123456789012 Card 4111222233334444 Invoice INV-2026-001 Total 1180.00"
    )
    assert "123456789012" not in masked
    assert "4111222233334444" not in masked
    assert "****9012" in masked
    assert "****4444" in masked
    assert "INV-2026-001" in masked
    assert "1180.00" in masked


async def test_parse_huge_pdf_mediabox_and_oversized_image_before_exif_decode(
    monkeypatch,
) -> None:
    import pypdfium2 as pdfium
    from PIL import ImageOps

    render_calls = 0
    real_render = pdfium.PdfPage.render

    def _spied_render(self, *args, **kwargs):
        nonlocal render_calls
        render_calls += 1
        return real_render(self, *args, **kwargs)

    monkeypatch.setattr(pdfium.PdfPage, "render", _spied_render)

    # Pathological 100k x 100k pt PDF must fail geometry validation BEFORE PDFium allocates pixels.
    absurd_pdf = _build_pdf_from_page_texts([None], media_box=(100_000, 100_000))
    with pytest.raises(UnreadableDocumentError, match="dimensions"):
        await parse_document_bytes(absurd_pdf, expected_content_type="application/pdf")
    assert render_calls == 0

    # Moderate oversized MediaBox (8000 x 8000 pt) scales BELOW 0.25 to <= 2048px cleanly.
    moderate_pdf = _build_pdf_from_page_texts([None], media_box=(8000, 8000))
    parsed_mod = await parse_document_bytes(moderate_pdf, expected_content_type="application/pdf")
    assert parsed_mod.pages[0].image_png_bytes is not None
    with Image.open(io.BytesIO(parsed_mod.pages[0].image_png_bytes)) as img_out:
        assert max(img_out.size) <= 2048

    # Image exceeding MAX_IMAGE_PIXELS must fail BEFORE calling ImageOps.exif_transpose.
    exif_calls = 0
    real_transpose = ImageOps.exif_transpose

    def _spied_transpose(im):
        nonlocal exif_calls
        exif_calls += 1
        return real_transpose(im)

    monkeypatch.setattr(ImageOps, "exif_transpose", _spied_transpose)
    monkeypatch.setattr("backend.services.document_parsing.MAX_IMAGE_PIXELS", 10_000)
    png_bytes = _make_image_bytes("PNG", size=(200, 200))
    with pytest.raises(UnreadableDocumentError, match="pixel limits"):
        await parse_document_bytes(png_bytes, expected_content_type="image/png")
    assert exif_calls == 0


async def test_parse_tracks_digital_text_truncation_without_silent_empty_pages(
    monkeypatch,
) -> None:
    monkeypatch.setattr("backend.services.document_parsing.MAX_TEXT_CHARS_PER_PAGE", 80)
    monkeypatch.setattr("backend.services.document_parsing.MAX_TOTAL_TEXT_CHARS", 100)
    long_line = "TAX INVOICE LINE ITEM DESCRIPTION " + ("X" * 70)
    pdf_bytes = _build_pdf_from_page_texts([long_line, long_line])

    parsed = await parse_document_bytes(pdf_bytes, expected_content_type="application/pdf")
    assert parsed.text_truncated is True
    assert parsed.truncated_page_numbers == (1, 2)
    assert len(parsed.pages[0].text or "") == 80
    assert len(parsed.pages[1].text or "") <= 20
