"""WP-11A offline test suite: Gemini client reliability, security, schemas & wiring."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import pathlib
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import sqlalchemy as sa
from google import genai
from google.genai import _transformers as genai_tr
from google.genai import errors as genai_errors
from google.genai import models as genai_models
from google.genai import types as genai_types
from PIL import Image, ImageDraw
from pydantic import SecretStr

from backend.agents.bookkeeping import AGENT as BOOKKEEPING_AGENT
from backend.agents.bookkeeping import BOOKKEEPING_ALLOWED_TOOL_NAMES
from backend.agents.framework import run_agent
from backend.agents.framework.models import AgentFinalDecision
from backend.auth.dependencies import (
    DEV_ADMIN_USER_ID,
    DEV_CLIENT_USER_ID,
    DEV_ORGANIZATION_ID,
    DEV_REVIEWER_USER_ID,
)
from backend.core.config import Settings
from backend.core.llm import (
    GeminiAgentModelClient,
    LLMConfigurationError,
    LLMInvocationError,
    LLMMessage,
    LLMToolDeclaration,
    adapt_response_schema_for_gemini,
    adapt_tool_declaration_for_gemini,
    build_gemini_http_options,
    classify_gemini_error,
    compute_retry_delay_seconds,
)
from backend.db.bookkeeping.accounting import list_accounting_invoices
from backend.db.bookkeeping.masters import create_financial_period, seed_default_chart_of_accounts
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.db.runtime.tables import review_items_table, task_events_table, tasks_table
from backend.db.runtime.tasks import create_or_get_task
from backend.integrations.supabase_storage import DownloadedObject
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import FinancialPeriodCreate
from backend.schemas.bookkeeping import Client, ExtractionMethod, GeminiExtractionOutput
from backend.schemas.shared.enums import AgentResultStatus, DocumentKind, Role, TaskStatus, TaskType
from backend.schemas.shared.tasks import TaskCreate
from backend.services.document_extractors import (
    ExtractionInputValidationError,
    GeminiDocumentExtractor,
    _build_gemini_contents,
)
from backend.services.document_parsing import (
    ParsedDocument,
    ParsedPage,
    mask_sensitive_numeric_sequences,
)
from backend.services.document_validation import DocumentFormat
from backend.tools.framework.models import ExecutionContext
from backend.tools.framework.registry import discover_tools
from backend.workers import WorkerConfig, run_worker_once
from backend.workflows.execute_task import execute_task
from scripts import check_gemini
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite

ORG_A = DEV_ORGANIZATION_ID
CLIENT_A = DEV_CLIENT_USER_ID
REV_1 = DEV_REVIEWER_USER_ID
ADM_1 = DEV_ADMIN_USER_ID
FAKE_KEY = "AIzaFakeUnitTestSecretKeyNeverLog999"


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _real_cfg() -> Settings:
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE="real",
        GEMINI_API_KEY=SecretStr(FAKE_KEY),
        GEMINI_MODEL="gemini-3.8-flash",
        DATABASE_URL=SecretStr("postgresql+asyncpg://user:SuperSecretDbPass@localhost/db"),
        _env_file=None,
    )


def _fake_cfg() -> Settings:
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        GEMINI_MODEL="gemini-3.8-flash",
        _env_file=None,
    )


def _sample_png(label: str = "SYNTHETIC TAX INVOICE PUR-104") -> bytes:
    img = Image.new("RGB", (320, 120), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((12, 24), label, fill=(10, 10, 10))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeStorage:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self._objects = objects

    async def download_object(self, storage_path: str, **_kwargs: Any) -> DownloadedObject:
        content = self._objects[storage_path]
        return DownloadedObject(
            bucket="documents",
            path=storage_path,
            content_type="image/png",
            size_bytes=len(content),
            content=content,
        )


def _session_factory(session: SqliteAsyncSession):
    @asynccontextmanager
    async def _ctx():
        yield session

    return _ctx


async def _seed_org_and_actors(session: SqliteAsyncSession) -> None:
    await session.execute(
        clients_table.insert().values(
            id=ORG_A,
            name="Synthetic Retail Pvt Ltd",
            gstin=_gstin("29AABCS1429B1Z"),
            state_code="29",
            business_type="retail",
            filing_frequency="monthly",
            is_active=True,
        )
    )
    await session.execute(
        user_profiles_table.insert().values(
            [
                {
                    "id": CLIENT_A,
                    "organization_id": ORG_A,
                    "role": Role.client.value,
                    "display_name": "Synthetic Client",
                    "is_active": True,
                },
                {
                    "id": REV_1,
                    "organization_id": None,
                    "role": Role.reviewer.value,
                    "display_name": "Synthetic Reviewer",
                    "is_active": True,
                },
                {
                    "id": ADM_1,
                    "organization_id": None,
                    "role": Role.admin.value,
                    "display_name": "Synthetic Admin",
                    "is_active": True,
                },
            ]
        )
    )
    await seed_default_chart_of_accounts(session, organization_id=ORG_A)
    await create_financial_period(
        session,
        organization_id=ORG_A,
        payload=FinancialPeriodCreate(
            period_code="2026-11",
            start_date=date(2026, 11, 1),
            end_date=date(2026, 11, 30),
        ),
        actor_user_id=ADM_1,
        actor_role="admin",
    )


async def _insert_doc(
    session: SqliteAsyncSession,
    *,
    doc_id: UUID | None = None,
    filename: str = "pur-inv-104.png",
) -> tuple[UUID, str]:
    did = doc_id or uuid4()
    path = f"relay_dev/{ORG_A}/{did}/{filename}"
    await session.execute(
        documents_table.insert().values(
            id=did,
            organization_id=ORG_A,
            client_uploaded_by=CLIENT_A,
            client_uploader_role=Role.client.value,
            kind=DocumentKind.invoice.value,
            storage_path=path,
            status="uploaded",
            original_filename=filename,
            content_type="image/png",
            size_bytes=128,
        )
    )
    return did, path


# ---------------------------------------------------------------------------
# 1. Client Reliability: HttpOptions, Retry Policy, Jitter, Retry-After, Budget
# ---------------------------------------------------------------------------


def test_http_options_and_error_classification() -> None:
    opts = build_gemini_http_options(25.5)
    assert opts.timeout == 25500
    assert opts.retry_options is not None
    assert opts.retry_options.attempts == 1  # Prevents SDK retry multiplication

    assert classify_gemini_error(TimeoutError("timed out")).retryable is True
    assert classify_gemini_error(httpx.ConnectError("reset")).retryable is True

    err_503 = genai_errors.APIError(
        503,
        {"error": {"message": "high demand", "status": "UNAVAILABLE"}},
        SimpleNamespace(headers={"Retry-After": "3"}),
    )
    cls_503 = classify_gemini_error(err_503)
    assert cls_503.retryable is True
    assert cls_503.category == "unavailable"
    assert cls_503.http_status == 503
    assert cls_503.retry_after_seconds == 3.0

    for code, expected_cat in (
        (401, "invalid_credentials"),
        (403, "permission_denied"),
        (404, "model_not_found"),
        (400, "invalid_request"),
    ):
        err = genai_errors.APIError(code, {"error": {"message": "bad"}}, None)
        c = classify_gemini_error(err)
        assert c.retryable is False
        assert c.category == expected_cat


def test_retry_delay_jitter_retry_after_and_budget() -> None:
    # Jitter bounded cleanly + Retry-After respected + remaining budget capped
    delay = compute_retry_delay_seconds(
        0,
        base_backoff_seconds=1.0,
        max_backoff_seconds=8.0,
        jitter_ratio=0.25,
        jitter_fn=lambda lo, hi: (assert_bounds(lo, hi, 0.75, 1.25), hi)[1],
    )
    assert delay == 1.25

    delay_ra = compute_retry_delay_seconds(
        0,
        base_backoff_seconds=0.5,
        max_backoff_seconds=8.0,
        jitter_ratio=0.0,
        retry_after_seconds=4.0,
        remaining_budget_seconds=2.5,
    )
    assert delay_ra == 2.5


def assert_bounds(lo: float, hi: float, exp_lo: float, exp_hi: float) -> None:
    assert abs(lo - exp_lo) < 1e-9
    assert abs(hi - exp_hi) < 1e-9


async def test_gemini_client_no_retry_on_non_retryable_and_no_runner_multiplication() -> None:
    calls = 0
    sleeps: list[float] = []

    class _FakeModels401:
        async def generate_content(self, **_kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            raise genai_errors.APIError(
                401,
                {"error": {"message": f"API_KEY_INVALID key={FAKE_KEY}"}},
                None,
            )

    class _FakeClient:
        def __init__(self, models: Any) -> None:
            self.aio = SimpleNamespace(models=models)

        def close(self) -> None:
            pass

    async def _sleep(secs: float) -> None:
        sleeps.append(secs)

    client = GeminiAgentModelClient(
        _real_cfg(),
        client_factory=lambda _k: _FakeClient(_FakeModels401()),
        max_retries=2,
        sleep_fn=_sleep,
    )
    with pytest.raises(LLMInvocationError) as err_info:
        await client.generate(
            system_instruction="sys",
            messages=[LLMMessage(role="user", text="hello")],
            tools=[],
        )
    assert calls == 1  # Never retries 401
    assert sleeps == []
    assert err_info.value.retryable is False
    assert FAKE_KEY not in str(err_info.value)

    # Non-multiply check: 503 runs max_retries+1 in GeminiAgentModelClient without runner loops
    calls_503 = 0

    class _FakeModels503:
        async def generate_content(self, **_kwargs: Any) -> Any:
            nonlocal calls_503
            calls_503 += 1
            raise genai_errors.APIError(503, {"error": {"message": "high demand"}}, None)

    agent_client_503 = GeminiAgentModelClient(
        _real_cfg(),
        client_factory=lambda _k: _FakeClient(_FakeModels503()),
        max_retries=2,
        retry_backoff_seconds=0.1,
        jitter_fn=lambda lo, _hi: lo,
        sleep_fn=_sleep,
    )
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_org_and_actors(session)
        ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=REV_1,
            role=Role.reviewer,
            agent_name="bookkeeping",
            allowed_tools=BOOKKEEPING_ALLOWED_TOOL_NAMES,
        )
        res = await run_agent(
            BOOKKEEPING_AGENT,
            {"message": "check"},
            ctx,
            session=session,
            model_client=agent_client_503,
            settings=_real_cfg(),
            sleep_fn=_sleep,
        )
        assert res.status == AgentResultStatus.failed
        assert res.data["retryable"] is True
        assert calls_503 == 3  # Strictly 3 attempts (1 + max_retries=2), never 3x3=9
    finally:
        await session.close()


async def test_gemini_client_total_duration_budget_and_cancellation() -> None:
    calls = 0

    class _FakeModels504:
        async def generate_content(self, **_kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise TimeoutError("simulated timeout")
            raise asyncio.CancelledError()

    class _FakeClient:
        def __init__(self, models: Any) -> None:
            self.aio = SimpleNamespace(models=models)

        def close(self) -> None:
            pass

    # Budget=0 forces stop after first attempt without sleeping
    budget_client = GeminiAgentModelClient(
        _real_cfg(),
        client_factory=lambda _k: _FakeClient(_FakeModels504()),
        max_retries=5,
        max_total_duration_seconds=0.0,
        timeout_seconds=0.01,
    )
    with pytest.raises(LLMInvocationError) as exc_info:
        await budget_client.generate(
            system_instruction="sys",
            messages=[LLMMessage(role="user", text="hi")],
            tools=[],
        )
    assert calls == 1
    assert exc_info.value.retryable is True

    # Cancellation propagates immediately
    with pytest.raises(asyncio.CancelledError):
        await budget_client.generate(
            system_instruction="sys",
            messages=[LLMMessage(role="user", text="hi")],
            tools=[],
        )


# ---------------------------------------------------------------------------
# 2. Security: Validation Error Input Redaction, Safe Logs & Untrusted Data
# ---------------------------------------------------------------------------


async def test_validation_error_redacts_sensitive_inputs_and_logs(caplog: Any) -> None:
    caplog.set_level(logging.INFO)
    sensitive_text = "SECRET_VENDOR_PAN_ABCDE1234F_RAW_INPUT"
    bad_payload = json.dumps(
        {"status": "not_a_valid_status", "summary": sensitive_text, "confidence": 99.9}
    )

    class _FakeModelsBadSchema:
        async def generate_content(self, **_kwargs: Any) -> Any:
            return SimpleNamespace(
                function_calls=[],
                text=bad_payload,
                usage_metadata=None,
            )

    class _FakeClient:
        def __init__(self) -> None:
            self.aio = SimpleNamespace(models=_FakeModelsBadSchema())

        def close(self) -> None:
            pass

    client = GeminiAgentModelClient(
        _real_cfg(),
        client_factory=lambda _k: _FakeClient(),
        correlation_id="corr-sec-test-1",
    )
    with pytest.raises(LLMInvocationError) as err_info:
        await client.generate(
            system_instruction="sys",
            messages=[LLMMessage(role="user", text="SECRET_PROMPT_BODY_999")],
            tools=[],
            response_schema=AgentFinalDecision,
        )
    err_msg = str(err_info.value)
    assert sensitive_text not in err_msg
    assert "not_a_valid_status" not in err_msg
    assert "input_value" not in err_msg
    assert "99.9" not in err_msg
    assert FAKE_KEY not in caplog.text
    assert sensitive_text not in caplog.text
    assert "SECRET_PROMPT_BODY_999" not in caplog.text
    assert "corr-sec-test-1" in caplog.text

    # run_agent input validation must also exclude sensitive raw input from errors
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_org_and_actors(session)
        ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=REV_1,
            role=Role.reviewer,
            agent_name="bookkeeping",
            allowed_tools=BOOKKEEPING_ALLOWED_TOOL_NAMES,
        )
        res = await run_agent(
            BOOKKEEPING_AGENT,
            {"message": "", "secret_field": sensitive_text},
            ctx,
            session=session,
            settings=_fake_cfg(),
        )
        assert res.status == AgentResultStatus.failed
        assert sensitive_text not in " ".join(res.errors)
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# 3. Schema Compatibility Audit: All 29 Tools, AgentFinalDecision & Extraction
# ---------------------------------------------------------------------------


def test_all_registered_tools_and_schemas_adapt_for_gemini_developer_api() -> None:
    registry = discover_tools()
    all_tools = registry.list_tools()
    assert len(all_tools) >= 29

    fake_api_client = genai.Client(api_key=FAKE_KEY)._api_client
    declarations = registry.to_llm_declarations(all_tools)
    adapted_fds = [adapt_tool_declaration_for_gemini(decl) for decl in declarations]
    assert len(adapted_fds) == len(all_tools)

    # Zero-arg tool must omit parameters_json_schema cleanly
    periods_fd = next(fd for fd in adapted_fds if fd.name == "bookkeeping.list_financial_periods")
    assert periods_fd.parameters_json_schema is None

    # Serialize full tools payload through google-genai Developer API wire serializer
    cfg = genai_types.GenerateContentConfig(
        tools=[genai_types.Tool(function_declarations=adapted_fds)],
        temperature=0.0,
    )
    body = genai_models._GenerateContentParameters_to_mldev(
        fake_api_client,
        {"model": "gemini-3.8-flash", "contents": "hi", "config": cfg},
    )
    assert len(body["tools"][0]["functionDeclarations"]) == len(all_tools)

    # Response schema adapter fixes AgentFinalDecision additionalProperties & round-trips
    adapted_cls, decoder = adapt_response_schema_for_gemini(AgentFinalDecision)
    assert decoder is not None
    serialized_schema = genai_tr.t_schema(fake_api_client, adapted_cls)
    assert serialized_schema is not None
    decoded = decoder(
        {
            "status": "completed",
            "summary": "Balanced close ready",
            "confidence": 0.94,
            "data_entries": [{"key": "period", "value_json": '"2026-11"'}],
            "evidence_notes": ["Invoice PUR-104 validated"],
        }
    )
    validated = AgentFinalDecision.model_validate(decoded)
    assert validated.data == {"period": "2026-11"}
    assert validated.evidence == ["Invoice PUR-104 validated"]

    # Unknown tool with unsafe empty object schema fails closed
    unsafe_decl = LLMToolDeclaration(
        name="custom.unsafe_tool",
        description="Dynamic bag",
        parameters_json_schema={"type": "object", "properties": {"bag": {"type": "object"}}},
    )
    with pytest.raises(LLMConfigurationError):
        adapt_tool_declaration_for_gemini(unsafe_decl)

    # Extraction response schema serializes cleanly on non-Vertex Developer API client
    assert genai_tr.t_schema(fake_api_client, GeminiExtractionOutput) is not None


# ---------------------------------------------------------------------------
# 4. Extraction Security, MIME Validation & Minimized Context
# ---------------------------------------------------------------------------


async def test_extraction_mime_validation_and_sensitive_data_minimization() -> None:
    called = 0

    class _NoCallClient:
        def __init__(self) -> None:
            self.aio = SimpleNamespace(models=SimpleNamespace(generate_content=self._boom))

        async def _boom(self, **_kwargs: Any) -> Any:
            nonlocal called
            called += 1
            raise AssertionError("Gemini API must not be called on invalid inputs")

        def close(self) -> None:
            pass

    extractor = GeminiDocumentExtractor(
        _real_cfg(),
        client_factory=lambda _k: _NoCallClient(),
    )
    bad_mime_doc = SimpleNamespace(
        id=uuid4(),
        kind=DocumentKind.invoice,
        content_type="text/html",
        original_filename="evil.html",
    )
    parsed_ok = ParsedDocument(
        format=DocumentFormat.png,
        page_count=1,
        extraction_method=ExtractionMethod.ocr_vision,
        ocr_used=True,
        content_sha256="a" * 64,
        pages=(ParsedPage(1, "ocr_vision", None, _sample_png()),),
    )
    with pytest.raises(ExtractionInputValidationError):
        await extractor.extract(parsed_ok, document=bad_mime_doc)  # type: ignore[arg-type]
    assert called == 0

    # PAN masked, bank account masked, GSTIN preserved, client GSTIN omitted from prompt
    masked = mask_sensitive_numeric_sequences(
        "Supplier GSTIN 29AAACV1234F1ZQ PAN ABCDE1234F Acct 123456789012 Card 1111 2222 3333 4444"
    )
    assert "29AAACV1234F1ZQ" in masked
    assert "ABCDE1234F" not in masked
    assert "123456789012" not in masked
    assert "1111 2222 3333 4444" not in masked

    client_gstin = _gstin("29AABCS1429B1Z")
    client_ctx = Client(
        id=ORG_A,
        name="Synthetic Co Acct 987654321098",
        gstin=client_gstin,
        state_code="29",
        business_type="retail",
        filing_frequency="monthly",
    )
    contents = _build_gemini_contents(
        ParsedDocument(
            format=DocumentFormat.pdf,
            page_count=1,
            extraction_method=ExtractionMethod.pdf_text,
            ocr_used=False,
            content_sha256="b" * 64,
            pages=(ParsedPage(1, "pdf_text", "PAN ABCDE1234F Invoice INV-1 Total 1180.00", None),),
        ),
        document=SimpleNamespace(kind=DocumentKind.invoice, original_filename=None),  # type: ignore[arg-type]
        client_context=client_ctx,
    )
    joined = "\n".join(str(p) for p in contents)
    assert client_gstin not in joined
    assert "987654321098" not in joined
    assert "ABCDE1234F" not in joined


# ---------------------------------------------------------------------------
# 5. Agent Workflow Wiring: Fake Mode Intact, Real Mode Injected & Fail-Closed
# ---------------------------------------------------------------------------


async def test_execute_task_and_worker_provider_injection_and_fail_closed() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_org_and_actors(session)
        doc_id, path = await _insert_doc(session)
        storage = _FakeStorage({path: _sample_png()})
        factory = _session_factory(session)

        # Create real-mode task with mocked Gemini extractor + Gemini agent client via worker
        async with session.begin():
            t1, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    message="Close 2026-11",
                    document_ids=[doc_id],
                    idempotency_key="wp11a-worker-real-1",
                ),
            )

        # 5a. Transient Gemini outage during agent step -> worker requeues cleanly (NOT completed)
        transient_sdk_calls = 0

        class _TransientAgentSDK:
            def __init__(self) -> None:
                async def _aclose() -> None:
                    pass

                self.aio = SimpleNamespace(models=self, aclose=_aclose)

            async def generate_content(self, **_kwargs: Any) -> Any:
                nonlocal transient_sdk_calls
                transient_sdk_calls += 1
                raise genai_errors.APIError(503, {"error": {"message": "high demand"}}, None)

            def close(self) -> None:
                pass

        valid_ext_json = json.dumps(
            {
                "doc_type": "purchase_invoice",
                "classification_confidence": 0.96,
                "invoice": {
                    "direction": "purchase",
                    "invoice_number": "GEM-WP11A-1",
                    "invoice_date": "2026-11-18",
                    "period": "2026-11",
                    "supplier": {
                        "name": "Synthetic Supplier LLP",
                        "gstin": _gstin("29AAACV1234F1Z"),
                        "state_code": "29",
                    },
                    "buyer": {
                        "name": "Synthetic Retail Pvt Ltd",
                        "gstin": _gstin("29AABCS1429B1Z"),
                        "state_code": "29",
                    },
                    "place_of_supply": "29",
                    "lines": [
                        {
                            "description": "Synthetic Paper",
                            "hsn_code": "4802",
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
                        "field_path": "grand_total",
                        "confidence": 0.96,
                        "source_page": 1,
                        "source_method": "ocr_vision",
                        "source_excerpt": "Total 1180.00",
                    }
                ],
            }
        )

        class _GoodExtClient:
            def __init__(self) -> None:
                self.aio = SimpleNamespace(models=self)

            async def generate_content(self, **_kwargs: Any) -> Any:
                return SimpleNamespace(text=valid_ext_json, usage_metadata=None)

            def close(self) -> None:
                pass

        ext_mock = GeminiDocumentExtractor(
            _real_cfg(),
            client_factory=lambda _k: _GoodExtClient(),
        )
        transient_agent_client = GeminiAgentModelClient(
            _real_cfg(),
            client_factory=lambda _k: _TransientAgentSDK(),
            max_retries=0,
        )

        did_work = await run_worker_once(
            factory,
            config=WorkerConfig(worker_id="w-11a", heartbeat_interval_seconds=60.0),
            settings=_real_cfg(),
            storage_client=storage,
            model_client=transient_agent_client,
            extractor=ext_mock,
        )
        assert did_work is True
        assert transient_sdk_calls == 1
        row_after_fail = (
            (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == t1.id)))
            .mappings()
            .one()
        )
        assert row_after_fail["status"] == TaskStatus.queued.value  # Requeued, NEVER completed
        assert row_after_fail["error_code"] == "TRANSIENT_RETRY"

        # Replay due task cleanly with Gemini mock calling prepare + attempting blocked post tool
        await session.execute(
            sa.update(tasks_table)
            .where(tasks_table.c.id == t1.id)
            .values(next_run_at=datetime.now(UTC))
        )
        await session.commit()

        turn_counter = 0

        class _WorkingAgentSDK:
            def __init__(self) -> None:
                self.aio = SimpleNamespace(models=self)

            async def generate_content(self, **_kwargs: Any) -> Any:
                nonlocal turn_counter
                turn_counter += 1
                if turn_counter == 1:
                    return SimpleNamespace(
                        function_calls=[
                            SimpleNamespace(
                                id="fc_list",
                                name="bookkeeping.list_accounts",
                                args={"active_only": True},
                            )
                        ],
                        text=None,
                        usage_metadata=None,
                    )
                if turn_counter == 2:
                    # Attempt consequential tool during Step 2 -> must be denied by adapter/executor
                    return SimpleNamespace(
                        function_calls=[
                            SimpleNamespace(
                                id="fc_post_bypass",
                                name="bookkeeping.post_approved_invoice",
                                args={"invoice_id": str(uuid4())},
                            )
                        ],
                        text=None,
                        usage_metadata=None,
                    )
                return SimpleNamespace(
                    function_calls=[],
                    text=json.dumps(
                        {
                            "status": "needs_review",
                            "summary": "Staged extraction ready for human approval.",
                            "confidence": 0.92,
                        }
                    ),
                    usage_metadata=None,
                )

            def close(self) -> None:
                pass

        working_agent_client = GeminiAgentModelClient(
            _real_cfg(),
            client_factory=lambda _k: _WorkingAgentSDK(),
        )
        did_work_2 = await run_worker_once(
            factory,
            config=WorkerConfig(worker_id="w-11a", heartbeat_interval_seconds=60.0),
            settings=_real_cfg(),
            storage_client=storage,
            model_client=working_agent_client,
            extractor=ext_mock,
        )
        assert did_work_2 is True
        assert turn_counter == 3

        row_paused = (
            (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == t1.id)))
            .mappings()
            .one()
        )
        assert row_paused["status"] == TaskStatus.waiting_approval.value

        invs, _ = await list_accounting_invoices(session, organization_id=ORG_A, limit=10)
        assert len(invs) == 1  # No duplicate invoices across crash/retry recovery
        revs = (
            (
                await session.execute(
                    sa.select(review_items_table).where(review_items_table.c.task_id == t1.id)
                )
            )
            .mappings()
            .all()
        )
        assert len(revs) >= 1
    finally:
        await session.close()


async def test_gst_return_prep_fails_closed_on_agent_error() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    root = pathlib.Path(__file__).resolve().parents[1] / "supabase" / "migrations"
    for fname in (
        "20261203090000_sanjeet_tax_gst_compliance.sql",
        "20261203100000_sanjeet_tax_gst_hardening.sql",
    ):
        session.conn.executescript(_convert_ddl_for_sqlite((root / fname).read_text("utf-8")))
    try:
        await _seed_org_and_actors(session)
        async with session.begin():
            t_tax, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=REV_1,
                actor_role=Role.reviewer,
                payload=TaskCreate(
                    type=TaskType.gst_return_prep,
                    message="Prepare GST for 2026-11",
                    idempotency_key="wp11a-tax-fail-1",
                ),
            )

        class _BadTaxModels:
            async def generate_content(self, **_kwargs: Any) -> Any:
                return SimpleNamespace(function_calls=[], text="not json {{", usage_metadata=None)

        class _BadTaxClient:
            def __init__(self) -> None:
                self.aio = SimpleNamespace(models=_BadTaxModels())

            def close(self) -> None:
                pass

        tax_gemini = GeminiAgentModelClient(
            _real_cfg(),
            client_factory=lambda _k: _BadTaxClient(),
        )
        outcome = await execute_task(
            task_id=t_tax.id,
            organization_id=ORG_A,
            user_id=REV_1,
            task_type=TaskType.gst_return_prep,
            message="Prepare GST for 2026-11",
            document_ids=[],
            session=session,
            settings=_real_cfg(),
            model_client=tax_gemini,
        )
        assert outcome.status == TaskStatus.failed
        events = (
            (
                await session.execute(
                    sa.select(task_events_table).where(task_events_table.c.task_id == t_tax.id)
                )
            )
            .mappings()
            .all()
        )
        assert any(ev["event_subtype"] == "task.failed" for ev in events)
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# 6. CLI Smoke Utility Tests (No Live Calls)
# ---------------------------------------------------------------------------


def test_check_gemini_requires_explicit_opt_in_and_classifies_errors(monkeypatch, capsys) -> None:
    # Without capability flags, returns exit 2 without making network calls
    rc_noop = check_gemini.run_checks(settings=_real_cfg())
    assert rc_noop == 2
    assert "explicit opt-in" in capsys.readouterr().out.lower()

    class _FakeSmokeClient:
        def __init__(self, fail_mode: str) -> None:
            self._fail_mode = fail_mode
            self.models = self

        def list(self):
            return [SimpleNamespace(name="models/gemini-3.8-flash")]

        def get(self, model: str):
            if self._fail_mode == "not_found":
                raise genai_errors.APIError(404, {"error": {"message": f"NOT_FOUND {model}"}}, None)
            return SimpleNamespace(name=f"models/{model}", display_name="Gemini 3.8 Flash")

        def generate_content(self, **kwargs: Any):
            if self._fail_mode == "503":
                raise genai_errors.APIError(
                    503, {"error": {"message": f"UNAVAILABLE key={FAKE_KEY}"}}, None
                )
            contents = kwargs.get("contents")
            if isinstance(contents, list):
                return SimpleNamespace(text='{"seller":"Synthetic Co","total":"11800.00"}')
            if kwargs.get("config") and getattr(kwargs["config"], "tools", None):
                fc = SimpleNamespace(name="_lookup_hsn_rate", args={"hsn_code": "4802"})
                return SimpleNamespace(function_calls=[fc], text=None)
            if kwargs.get("config") and getattr(kwargs["config"], "response_schema", None):
                return SimpleNamespace(
                    text=json.dumps(
                        {
                            "vendor_name": "Northstar Office Supplies LLP",
                            "invoice_number": "INV-SYN-0042",
                            "invoice_date": "2026-11-20",
                            "taxable_amount": "2000.00",
                            "gst_amount": "360.00",
                            "grand_total": "2360.00",
                        }
                    )
                )
            return SimpleNamespace(text="READY")

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        check_gemini,
        "build_gemini_client",
        lambda _k, **_kw: _FakeSmokeClient("ok"),
    )
    assert check_gemini.run_checks(run_all=True, settings=_real_cfg()) == 0
    out_ok = capsys.readouterr().out
    assert "4/4 checks passed" in out_ok

    monkeypatch.setattr(
        check_gemini,
        "build_gemini_client",
        lambda _k, **_kw: _FakeSmokeClient("503"),
    )
    assert check_gemini.run_checks(run_text=True, max_retries=0, settings=_real_cfg()) == 1
    out_503 = capsys.readouterr().out
    assert "classification=transient_503_504" in out_503
    assert FAKE_KEY not in out_503
