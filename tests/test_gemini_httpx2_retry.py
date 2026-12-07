"""Regression tests for Gemini httpx2 timeout/transport classification and bounded retries."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import httpx2
import pytest

import backend.core.llm as llm_mod
from backend.core.config import Settings
from backend.core.llm import (
    classify_gemini_error,
    execute_with_bounded_retries,
)
from backend.schemas.shared.documents import DocumentOut
from backend.schemas.shared.enums import DocumentKind, DocumentStatus
from backend.services.document_extractors import (
    DEFAULT_GEMINI_MAX_BACKOFF_SECONDS,
    DEFAULT_GEMINI_MAX_RETRIES,
    DEFAULT_GEMINI_MAX_TOTAL_SECONDS,
    DEFAULT_GEMINI_RETRY_JITTER_RATIO,
    DEFAULT_GEMINI_TIMEOUT_SECONDS,
    DEFAULT_RETRY_BACKOFF_SECONDS,
    ExtractionProviderError,
    GeminiDocumentExtractor,
)
from backend.services.document_parsing import ParsedDocument, ParsedPage


def _sample_doc_and_parsed() -> tuple[DocumentOut, ParsedDocument]:
    now = datetime(2026, 12, 6, 17, 0, tzinfo=UTC)
    org_id = uuid4()
    doc_id = uuid4()
    doc = DocumentOut(
        id=doc_id,
        client_id=org_id,
        organization_id=org_id,
        kind=DocumentKind.invoice,
        filename="sample_invoice.pdf",
        content_type="application/pdf",
        size_bytes=1024,
        storage_path=f"relay_dev/{org_id}/{doc_id}/sample_invoice.pdf",
        status=DocumentStatus.uploaded,
        uploaded_at=now,
    )
    parsed = ParsedDocument(
        format="pdf",
        page_count=1,
        extraction_method="pdf_text",
        ocr_used=False,
        content_sha256="a" * 64,
        pages=(
            ParsedPage(
                page_number=1,
                source_method="pdf_text",
                text="Invoice #INV-1 Total 1180.00 INR",
                image_png_bytes=None,
            ),
        ),
        text_truncated=False,
        truncated_page_numbers=(),
    )
    return doc, parsed


def test_classify_gemini_error_handles_httpx2_and_httpx_and_non_retryable() -> None:
    cls_h2_read = classify_gemini_error(httpx2.ReadTimeout("timed out"))
    assert cls_h2_read.category == "timeout"
    assert cls_h2_read.retryable is True
    assert cls_h2_read.http_status is None

    cls_h2_conn = classify_gemini_error(httpx2.ConnectError("connection refused"))
    assert cls_h2_conn.category == "transport_error"
    assert cls_h2_conn.retryable is True
    assert cls_h2_conn.http_status is None

    cls_hx_read = classify_gemini_error(httpx.ReadTimeout("timed out"))
    assert cls_hx_read.category == "timeout"
    assert cls_hx_read.retryable is True

    cls_hx_conn = classify_gemini_error(httpx.ConnectError("connection reset"))
    assert cls_hx_conn.category == "transport_error"
    assert cls_hx_conn.retryable is True

    cls_non_retryable = classify_gemini_error(ValueError("bad input"))
    assert cls_non_retryable.category == "provider_error"
    assert cls_non_retryable.retryable is False


@pytest.mark.asyncio
async def test_gemini_extractor_retries_httpx2_read_timeout_and_succeeds() -> None:
    doc, parsed = _sample_doc_and_parsed()
    calls = 0
    sleeps: list[float] = []

    valid_payload = {
        "doc_type": "purchase_invoice",
        "classification_confidence": 0.96,
        "invoice": {
            "direction": "purchase",
            "invoice_number": "INV-1",
            "invoice_date": "2026-12-06",
            "supplier": {"name": "Vendor Co", "state_code": "29"},
            "buyer": {"name": "Relay Demo", "state_code": "36"},
            "place_of_supply": "36",
            "lines": [
                {
                    "description": "Paper",
                    "quantity": "1",
                    "unit_price": "1000.00",
                    "taxable_value": "1000.00",
                    "gst_rate": "18.00",
                    "cgst": "90.00",
                    "sgst": "90.00",
                    "igst": "0.00",
                }
            ],
            "taxable_total": "1000.00",
            "cgst_total": "90.00",
            "sgst_total": "90.00",
            "igst_total": "0.00",
            "grand_total": "1180.00",
        },
        "field_traces": [
            {
                "field_path": "invoice_number",
                "confidence": 0.96,
                "source_page": 1,
                "source_method": "pdf_text",
                "source_excerpt": "INV-1",
            }
        ],
    }

    class _FakeModels:
        async def generate_content(self, **_kwargs: object) -> object:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise httpx2.ReadTimeout("ReadTimeout")
            return SimpleNamespace(text=json.dumps(valid_payload), usage_metadata=None)

    class _FakeClient:
        def __init__(self) -> None:
            self.aio = SimpleNamespace(models=_FakeModels(), aclose=self._aclose)

        async def _aclose(self) -> None:
            return None

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="gemini",
        GEMINI_API_KEY="test-fake-key",
        GEMINI_MODEL="gemini-4-hydrogen",
        _env_file=None,
    )
    extractor = GeminiDocumentExtractor(
        cfg,
        client_factory=lambda _k: _FakeClient(),
        jitter_fn=lambda low, _high: low,
        sleep_fn=_fake_sleep,
    )
    result = await extractor.extract(parsed, document=doc)
    assert calls == 2
    assert len(sleeps) == 1
    assert 0.0 < sleeps[0] <= DEFAULT_GEMINI_MAX_BACKOFF_SECONDS
    assert result.model_id == "gemini-4-hydrogen"
    assert result.output.invoice is not None
    assert result.output.invoice.invoice_number == "INV-1"


@pytest.mark.asyncio
async def test_execute_with_bounded_retries_enforces_max_attempts_and_total_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert DEFAULT_GEMINI_TIMEOUT_SECONDS == 45.0
    assert DEFAULT_GEMINI_MAX_RETRIES == 2
    assert DEFAULT_RETRY_BACKOFF_SECONDS == 0.5
    assert DEFAULT_GEMINI_MAX_BACKOFF_SECONDS == 8.0
    assert DEFAULT_GEMINI_MAX_TOTAL_SECONDS == 90.0
    assert DEFAULT_GEMINI_RETRY_JITTER_RATIO == 0.25

    # Case 1: max_attempts (3) is respected when timeouts fit within total budget
    attempts_max = 0
    sleeps_max: list[float] = []

    async def _always_timeout(_attempt: int) -> object:
        nonlocal attempts_max
        attempts_max += 1
        raise httpx2.ReadTimeout("ReadTimeout")

    async def _record_sleep(delay: float) -> None:
        sleeps_max.append(delay)

    with pytest.raises(ExtractionProviderError, match=r"\[timeout\]"):
        await execute_with_bounded_retries(
            _always_timeout,
            provider="gemini",
            component="gemini_extractor",
            model_id="gemini-4-hydrogen",
            classify_error=classify_gemini_error,
            build_failure=lambda _e, cls, msg: ExtractionProviderError(
                f"Gemini extraction failed [{cls.category}] ({msg}).",
                retryable=cls.retryable,
                error_category=cls.category,
            ),
            timeout_seconds=DEFAULT_GEMINI_TIMEOUT_SECONDS,
            max_retries=DEFAULT_GEMINI_MAX_RETRIES,
            retry_backoff_seconds=DEFAULT_RETRY_BACKOFF_SECONDS,
            max_backoff_seconds=DEFAULT_GEMINI_MAX_BACKOFF_SECONDS,
            max_total_duration_seconds=DEFAULT_GEMINI_MAX_TOTAL_SECONDS,
            retry_jitter_ratio=DEFAULT_GEMINI_RETRY_JITTER_RATIO,
            jitter_fn=lambda low, _high: low,
            sleep_fn=_record_sleep,
        )
    assert attempts_max == 3
    assert len(sleeps_max) == 2

    # Case 2: total-duration budget stops retries when elapsed >= 90s
    fake_clock = [1000.0]
    monkeypatch.setattr(llm_mod.time, "monotonic", lambda: fake_clock[0])

    attempts_budget = 0

    async def _slow_timeout(_attempt: int) -> object:
        nonlocal attempts_budget
        attempts_budget += 1
        fake_clock[0] += 45.3
        raise httpx2.ReadTimeout("ReadTimeout")

    with pytest.raises(ExtractionProviderError, match=r"\[timeout\]"):
        await execute_with_bounded_retries(
            _slow_timeout,
            provider="gemini",
            component="gemini_extractor",
            model_id="gemini-4-hydrogen",
            classify_error=classify_gemini_error,
            build_failure=lambda _e, cls, msg: ExtractionProviderError(
                f"Gemini extraction failed [{cls.category}] ({msg}).",
                retryable=cls.retryable,
                error_category=cls.category,
            ),
            timeout_seconds=DEFAULT_GEMINI_TIMEOUT_SECONDS,
            max_retries=DEFAULT_GEMINI_MAX_RETRIES,
            retry_backoff_seconds=DEFAULT_RETRY_BACKOFF_SECONDS,
            max_backoff_seconds=DEFAULT_GEMINI_MAX_BACKOFF_SECONDS,
            max_total_duration_seconds=DEFAULT_GEMINI_MAX_TOTAL_SECONDS,
            retry_jitter_ratio=DEFAULT_GEMINI_RETRY_JITTER_RATIO,
            jitter_fn=lambda low, _high: low,
            sleep_fn=_record_sleep,
        )
    assert attempts_budget == 2  # Stopped before attempt 3 because 90.6s > 90.0s budget
