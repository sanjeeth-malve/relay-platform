"""Phase 15 Step 2 offline test suite: OpenRouter adapter & Gemini/OpenRouter eval harness."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from datetime import date
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import openai
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from backend.agents.framework import run_agent
from backend.agents.framework.models import AgentFinalDecision
from backend.agents.tax import AGENT as TAX_AGENT
from backend.agents.tax import TAX_ALLOWED_TOOL_NAMES
from backend.auth.dependencies import DEV_ORGANIZATION_ID, DEV_REVIEWER_USER_ID
from backend.core.config import DEFAULT_OPENROUTER_BASE_URL, Settings, get_settings
from backend.core.llm import (
    LLMConfigurationError,
    LLMImageInput,
    LLMInvocationError,
    LLMMessage,
    resolve_active_model_id,
    resolve_agent_model_client,
    resolve_llm_provider,
    resolve_persisted_llm_mode,
    validate_llm_startup_settings,
)
from backend.core.openrouter_provider import (
    OPENROUTER_RANDOM_ROUTER_SLUG,
    OpenRouterAgentModelClient,
    adapt_response_schema_for_openrouter,
    adapt_tool_declaration_for_openrouter,
    classify_openrouter_error,
    validate_openrouter_explicit_model,
)
from backend.db.bookkeeping.masters import create_financial_period, seed_default_chart_of_accounts
from backend.db.documents import clients_table, user_profiles_table
from backend.db.runtime.tasks import create_or_get_task
from backend.db.session import get_db_session
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import FinancialPeriodCreate
from backend.schemas.bookkeeping import (
    GeminiExtractionOutput,
)
from backend.schemas.shared.enums import AgentResultStatus, DocumentKind, Role, TaskType
from backend.schemas.shared.tasks import TaskCreate
from backend.services.document_extractors import (
    ExtractionConfigurationError,
    ExtractionInputValidationError,
    OpenRouterDocumentExtractor,
    resolve_document_extractor,
)
from backend.tools.framework.models import ExecutionContext
from backend.tools.framework.registry import discover_tools
from scripts.check_llm import (
    build_synthetic_eval_fixtures,
    evaluate_provider_capabilities,
)
from tests.test_phase13_tax_gst_e2e import _TaxSqliteSession

ORG_A = DEV_ORGANIZATION_ID
REV_1 = DEV_REVIEWER_USER_ID
FAKE_OPENROUTER_KEY = "sk-or-v1-fake-relay-test-key-never-log-999"
FAKE_OPENAI_KEY = "sk-test-relay-never-log-888"
FAKE_GEMINI_KEY = "AIzaFakeRelayGeminiNeverLog777"
TEST_OPENROUTER_MODEL = "qwen/qwen2.5-vl-72b-instruct:free"


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _openrouter_cfg(
    model_id: str = TEST_OPENROUTER_MODEL,
    *,
    llm_mode: str = "openrouter",
    base_url: str = DEFAULT_OPENROUTER_BASE_URL,
) -> Settings:
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE=llm_mode,  # type: ignore[arg-type]
        OPENROUTER_API_KEY=SecretStr(FAKE_OPENROUTER_KEY),
        OPENROUTER_MODEL=model_id,
        OPENROUTER_BASE_URL=base_url,
        OPENROUTER_HTTP_REFERER="https://relay.local",
        OPENROUTER_APP_TITLE="RELAY-Eval",
        DATABASE_URL=SecretStr("postgresql+asyncpg://user:SuperSecretPgPass@localhost/db"),
        _env_file=None,
    )


def _make_http_resp(status_code: int, *, headers: dict[str, str] | None = None) -> httpx.Response:
    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    return httpx.Response(
        status_code,
        request=req,
        headers=headers or {},
        json={"error": {"message": f"HTTP {status_code}"}},
    )


def _chat_text_response(
    content: str | None,
    *,
    finish_reason: str = "stop",
    refusal: str | None = None,
    model: str = TEST_OPENROUTER_MODEL,
    prompt_tokens: int = 90,
    completion_tokens: int = 35,
    error: Any = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id="gen_or_1",
        model=model,
        error=error,
        choices=[
            SimpleNamespace(
                index=0,
                finish_reason=finish_reason,
                message=SimpleNamespace(
                    role="assistant",
                    content=content,
                    refusal=refusal,
                    tool_calls=None,
                ),
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        ),
    )


def _chat_tool_response(
    calls: list[tuple[str, str, str]],
    *,
    model: str = TEST_OPENROUTER_MODEL,
    prompt_tokens: int = 75,
    completion_tokens: int = 20,
) -> SimpleNamespace:
    return SimpleNamespace(
        id="gen_or_tool_1",
        model=model,
        error=None,
        choices=[
            SimpleNamespace(
                index=0,
                finish_reason="tool_calls",
                message=SimpleNamespace(
                    role="assistant",
                    content=None,
                    refusal=None,
                    tool_calls=[
                        SimpleNamespace(
                            id=cid,
                            type="function",
                            function=SimpleNamespace(name=name, arguments=args_json),
                        )
                        for cid, name, args_json in calls
                    ],
                ),
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        ),
    )


def _synthetic_invoice_json(
    *,
    invoice_number: str = "INV-SYN-2026-01",
    vendor_gstin: str | None = None,
    buyer_gstin: str | None = None,
) -> str:
    return json.dumps(
        {
            "doc_type": "purchase_invoice",
            "classification_confidence": 0.94,
            "invoice": {
                "direction": "purchase",
                "invoice_number": invoice_number,
                "invoice_date": "2026-11-18",
                "period": "2026-11",
                "supplier": {
                    "name": "Bharat Synthetic Paper Mills Pvt Ltd Acct 123456789012",
                    "gstin": vendor_gstin or _gstin("29AAACV1234F1Z"),
                    "state_code": "29",
                },
                "buyer": {
                    "name": "Synthetic Evaluation Traders Pvt Ltd",
                    "gstin": buyer_gstin or _gstin("29AAACS9999B1Z"),
                    "state_code": "29",
                },
                "place_of_supply": "29",
                "lines": [
                    {
                        "description": "A4 Printing Paper Reams",
                        "hsn_code": "4802",
                        "quantity": "10",
                        "unit_price": "1000.00",
                        "taxable_value": "10000.00",
                        "gst_rate": "18.00",
                        "cgst": "900.00",
                        "sgst": "900.00",
                        "igst": "0.00",
                    }
                ],
                "taxable_total": "10000.00",
                "cgst_total": "900.00",
                "sgst_total": "900.00",
                "igst_total": "0.00",
                "grand_total": "11800.00",
            },
            "expense_receipt": None,
            "bank_statement": None,
            "other": None,
            "field_traces": [
                {
                    "field_path": "invoice_number",
                    "confidence": 0.95,
                    "source_page": 1,
                    "source_method": "pdf_text",
                    "source_excerpt": f"Invoice No: {invoice_number}",
                },
                {
                    "field_path": "invoice_date",
                    "confidence": 0.95,
                    "source_page": 1,
                    "source_method": "pdf_text",
                    "source_excerpt": "Date: 2026-11-18",
                },
                {
                    "field_path": "grand_total",
                    "confidence": 0.95,
                    "source_page": 1,
                    "source_method": "pdf_text",
                    "source_excerpt": "Grand Total: INR 11800.00",
                },
            ],
        }
    )


# ---------------------------------------------------------------------------
# 1. Configuration, Explicit Model Pinning & Health Visibility
# ---------------------------------------------------------------------------


def test_openrouter_configuration_validation_headers_and_random_router_rejection() -> None:
    cfg = _openrouter_cfg()
    assert cfg.OPENROUTER_BASE_URL == "https://openrouter.ai/api/v1"
    assert resolve_llm_provider(cfg) == "openrouter"
    assert resolve_persisted_llm_mode(cfg) == "real"
    assert resolve_active_model_id(cfg) == TEST_OPENROUTER_MODEL
    assert validate_llm_startup_settings(cfg) == []
    assert FAKE_OPENROUTER_KEY in cfg.secret_values()
    assert isinstance(resolve_agent_model_client(cfg), OpenRouterAgentModelClient)

    ext, mode, mid, _ = resolve_document_extractor(cfg)
    assert isinstance(ext, OpenRouterDocumentExtractor)
    assert mode == "real" and mid == TEST_OPENROUTER_MODEL

    # Missing key / missing model / invalid URL fail closed cleanly
    missing = Settings(AUTH_MODE="dev", LLM_MODE="openrouter", _env_file=None)
    issues = validate_llm_startup_settings(missing)
    assert any("OPENROUTER_API_KEY" in i for i in issues)
    assert any("OPENROUTER_MODEL" in i for i in issues)

    # Automatic random free-model routing is rejected for benchmark/eval safety
    with pytest.raises(LLMConfigurationError):
        validate_openrouter_explicit_model(OPENROUTER_RANDOM_ROUTER_SLUG)

    rand_client = OpenRouterAgentModelClient(
        _openrouter_cfg(model_id=OPENROUTER_RANDOM_ROUTER_SLUG)
    )
    with pytest.raises(LLMConfigurationError):
        asyncio.run(
            rand_client.generate(
                system_instruction="sys",
                messages=[LLMMessage(role="user", text="hi")],
                tools=[],
            )
        )


def test_openrouter_schema_adaptation_covers_all_tools_and_extraction_schemas() -> None:
    registry = discover_tools()
    for decl in registry.to_llm_declarations(registry.list_tools()):
        adapted = adapt_tool_declaration_for_openrouter(decl)
        assert adapted["type"] == "function"
        assert adapted["function"]["name"] == decl.name
        assert adapted["function"]["strict"] is True

    dec_schema, dec_fn = adapt_response_schema_for_openrouter(AgentFinalDecision)
    assert dec_fn is not None and dec_schema["additionalProperties"] is False

    ext_schema, ext_fn = adapt_response_schema_for_openrouter(GeminiExtractionOutput)
    assert ext_fn is None and ext_schema["additionalProperties"] is False


# ---------------------------------------------------------------------------
# 2. Error Matrix, Bounded Retries, 402 Quota & Redaction
# ---------------------------------------------------------------------------


def test_openrouter_error_classification_covers_all_http_statuses_including_402() -> None:
    assert classify_openrouter_error(TimeoutError("t")).category == "timeout"
    assert (
        classify_openrouter_error(
            openai.AuthenticationError("bad", response=_make_http_resp(401), body=None)
        ).retryable
        is False
    )
    cls_402 = classify_openrouter_error(
        openai.APIStatusError("no credits", response=_make_http_resp(402), body=None)
    )
    assert (
        cls_402.category == "billing_or_credits_exhausted"
        and cls_402.http_status == 402
        and cls_402.retryable is False
    )
    assert (
        classify_openrouter_error(
            openai.PermissionDeniedError("forbidden", response=_make_http_resp(403), body=None)
        ).category
        == "permission_denied"
    )
    assert (
        classify_openrouter_error(
            openai.NotFoundError("no endpoints", response=_make_http_resp(404), body=None)
        ).category
        == "model_not_found"
    )
    cls_408 = classify_openrouter_error(
        openai.APIStatusError("request timeout", response=_make_http_resp(408), body=None)
    )
    assert cls_408.category == "timeout" and cls_408.retryable is True
    cls_429 = classify_openrouter_error(
        openai.RateLimitError(
            "rate limit",
            response=_make_http_resp(429, headers={"Retry-After": "3"}),
            body=None,
        )
    )
    assert (
        cls_429.category == "rate_limit"
        and cls_429.retryable is True
        and cls_429.retry_after_seconds == 3.0
    )
    assert (
        classify_openrouter_error(
            openai.APIStatusError("service unavailable", response=_make_http_resp(503), body=None)
        ).retryable
        is True
    )
    assert (
        classify_openrouter_error(
            openai.APIStatusError("gateway timeout", response=_make_http_resp(504), body=None)
        ).category
        == "deadline_exceeded"
    )


async def test_openrouter_client_capabilities_failures_truncation_refusal_and_cancellation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    captured_kwargs: list[dict[str, Any]] = []
    sleeps: list[float] = []
    closed_count = {"n": 0}

    def _make_client(handler: Any) -> Any:
        async def _close() -> None:
            closed_count["n"] += 1

        return SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kw: captured_kwargs.append(kw) or handler(kw)
                )
            ),
            close=_close,
        )

    # 1. Text + 429 Retry-After retry -> succeeds with fence-stripped AgentFinalDecision JSON
    attempts = {"n": 0}

    async def _rate_limit_then_fenced_decision(_kw: dict[str, Any]) -> Any:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise openai.RateLimitError(
                f"rate limited with {FAKE_OPENROUTER_KEY}",
                response=_make_http_resp(429, headers={"Retry-After": "2.0"}),
                body=None,
            )
        fenced = (
            "```json\n"
            + json.dumps(
                {
                    "status": "completed",
                    "summary": "Synthetic evaluation check ok.",
                    "confidence": 0.91,
                    "data_entries": [{"key": "period", "value_json": '"2026-11"'}],
                    "evidence_notes": ["checked synthetic COA"],
                    "missing_information": [],
                    "review_reason": None,
                    "errors": [],
                }
            )
            + "\n```"
        )
        return _chat_text_response(fenced, prompt_tokens=140, completion_tokens=50)

    with caplog.at_level(logging.WARNING):
        async with OpenRouterAgentModelClient(
            _openrouter_cfg(),
            client_factory=lambda _k: _make_client(_rate_limit_then_fenced_decision),
            sleep_fn=lambda s: asyncio.sleep(0, result=sleeps.append(s)),
        ) as client:
            res = await client.generate(
                system_instruction="Be accurate.",
                messages=[LLMMessage(role="user", text="Check period 2026-11.")],
                tools=[],
                response_schema=AgentFinalDecision,
            )

    assert closed_count["n"] == 1
    assert sleeps == [2.0]
    assert FAKE_OPENROUTER_KEY not in caplog.text
    assert res.provider == "openrouter" and res.llm_mode == "real"
    assert res.model_id == TEST_OPENROUTER_MODEL
    assert res.token_usage == {"prompt_tokens": 140, "candidates_tokens": 50, "total_tokens": 190}
    assert res.structured_data is not None
    assert AgentFinalDecision.model_validate(res.structured_data).data == {"period": "2026-11"}

    # 2. HTTP 402 does NOT retry (fails immediately) and redacts secrets
    calls_402 = {"n": 0}

    async def _raise_402(_kw: dict[str, Any]) -> Any:
        calls_402["n"] += 1
        raise openai.APIStatusError(
            f"out of credits key={FAKE_OPENROUTER_KEY}",
            response=_make_http_resp(402),
            body=None,
        )

    c_402 = OpenRouterAgentModelClient(
        _openrouter_cfg(),
        client_factory=lambda _k: _make_client(_raise_402),
        sleep_fn=lambda _s: asyncio.sleep(0),
    )
    with pytest.raises(LLMInvocationError) as exc_402:
        await c_402.generate(
            system_instruction="sys", messages=[LLMMessage(role="user", text="hi")], tools=[]
        )
    assert calls_402["n"] == 1
    assert exc_402.value.error_category == "billing_or_credits_exhausted"
    assert exc_402.value.retryable is False
    assert FAKE_OPENROUTER_KEY not in str(exc_402.value)

    # 3. Image encoding via Chat Completions image_url block
    img_reqs: list[dict[str, Any]] = []
    png_bytes = build_synthetic_fixture_png()
    c_img = OpenRouterAgentModelClient(
        _openrouter_cfg(),
        client_factory=lambda _k: SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kw: (
                        img_reqs.append(kw)
                        or asyncio.sleep(0, result=_chat_text_response("Grand total 11800.00"))
                    )
                )
            ),
            close=lambda: asyncio.sleep(0),
        ),
    )
    res_img = await c_img.generate(
        system_instruction="Read image.",
        messages=[
            LLMMessage(
                role="user",
                text="Read total.",
                images=[LLMImageInput(data_bytes=png_bytes, mime_type="image/png", detail="high")],
            )
        ],
        tools=[],
    )
    assert res_img.text == "Grand total 11800.00"
    user_blocks = img_reqs[0]["messages"][1]["content"]
    assert user_blocks[1]["type"] == "image_url"
    assert user_blocks[1]["image_url"]["url"].startswith("data:image/png;base64,")

    # 4. Truncated finish_reason='length', refusal, malformed JSON, malformed args, CancelledError
    c_trunc = OpenRouterAgentModelClient(
        _openrouter_cfg(),
        client_factory=lambda _k: _make_client(
            lambda _kw: asyncio.sleep(0, result=_chat_text_response("{", finish_reason="length"))
        ),
    )
    with pytest.raises(LLMInvocationError) as exc_trunc:
        await c_trunc.generate(
            system_instruction="sys", messages=[LLMMessage(role="user", text="x")], tools=[]
        )
    assert exc_trunc.value.error_category == "incomplete_response"

    c_refusal = OpenRouterAgentModelClient(
        _openrouter_cfg(),
        client_factory=lambda _k: _make_client(
            lambda _kw: asyncio.sleep(
                0,
                result=_chat_text_response(None, finish_reason="content_filter", refusal="Blocked"),
            )
        ),
    )
    with pytest.raises(LLMInvocationError) as exc_ref:
        await c_refusal.generate(
            system_instruction="sys", messages=[LLMMessage(role="user", text="x")], tools=[]
        )
    assert exc_ref.value.error_category == "refusal"

    c_bad_json = OpenRouterAgentModelClient(
        _openrouter_cfg(),
        client_factory=lambda _k: _make_client(
            lambda _kw: asyncio.sleep(0, result=_chat_text_response("{not-json"))
        ),
    )
    with pytest.raises(LLMInvocationError) as exc_json:
        await c_bad_json.generate(
            system_instruction="sys",
            messages=[LLMMessage(role="user", text="x")],
            tools=[],
            response_schema=AgentFinalDecision,
        )
    assert exc_json.value.error_category == "malformed_json"

    c_bad_args = OpenRouterAgentModelClient(
        _openrouter_cfg(),
        client_factory=lambda _k: _make_client(
            lambda _kw: asyncio.sleep(
                0, result=_chat_tool_response([("tc_1", "bookkeeping.list_accounts", "{bad")])
            )
        ),
    )
    with pytest.raises(LLMInvocationError) as exc_args:
        await c_bad_args.generate(
            system_instruction="sys", messages=[LLMMessage(role="user", text="x")], tools=[]
        )
    assert exc_args.value.error_category == "malformed_function_arguments"

    async def _cancel(_kw: dict[str, Any]) -> Any:
        raise asyncio.CancelledError

    c_cancel = OpenRouterAgentModelClient(
        _openrouter_cfg(), client_factory=lambda _k: _make_client(_cancel)
    )
    with pytest.raises(asyncio.CancelledError):
        await c_cancel.generate(
            system_instruction="sys", messages=[LLMMessage(role="user", text="x")], tools=[]
        )


def build_synthetic_fixture_png() -> bytes:
    _c, _d, _pt, parsed_png = build_synthetic_eval_fixtures()
    assert parsed_png.pages[0].image_png_bytes is not None
    return parsed_png.pages[0].image_png_bytes


# ---------------------------------------------------------------------------
# 3. Document Extraction, Agents through Tool Executor & No Mid-Task Failover
# ---------------------------------------------------------------------------


async def test_openrouter_extractor_validation_masking_and_mime_checks() -> None:
    client_ctx, (doc_text, doc_png), parsed_text, parsed_png = build_synthetic_eval_fixtures()
    fenced_inv = "```json\n" + _synthetic_invoice_json() + "\n```"

    captured: list[dict[str, Any]] = []

    class _MockOpenRouter:
        def __init__(self) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self._create),
            )

        async def _create(self, **kwargs: Any) -> Any:
            captured.append(kwargs)
            return _chat_text_response(fenced_inv, prompt_tokens=200, completion_tokens=80)

        async def close(self) -> None:
            return None

    ext = OpenRouterDocumentExtractor(
        _openrouter_cfg(), client_factory=lambda _k: _MockOpenRouter()
    )
    res_text = await ext.extract(parsed_text, document=doc_text, client_context=client_ctx)
    res_png = await ext.extract(parsed_png, document=doc_png, client_context=client_ctx)

    assert res_text.provider == "openrouter"
    assert res_text.model_id == TEST_OPENROUTER_MODEL
    assert res_text.token_usage == {
        "prompt_tokens": 200,
        "candidates_tokens": 80,
        "total_tokens": 280,
    }
    assert res_text.output.invoice is not None
    assert "123456789012" not in res_text.output.invoice.supplier.name

    assert res_png.provider == "openrouter"
    png_blocks = captured[1]["messages"][1]["content"]
    img_blocks = [b for b in png_blocks if b["type"] == "image_url"]
    assert len(img_blocks) == 1
    assert img_blocks[0]["image_url"]["url"].startswith("data:image/png;base64,")

    # Unsupported MIME & unconfigured key fail closed
    bad_doc = SimpleNamespace(
        id=uuid4(),
        kind=DocumentKind.invoice,
        original_filename="bad.svg",
        content_type="image/svg+xml",
    )
    with pytest.raises(ExtractionInputValidationError):
        await ext.extract(parsed_text, document=bad_doc, client_context=client_ctx)  # type: ignore[arg-type]

    unconfigured = OpenRouterDocumentExtractor(Settings(LLM_MODE="openrouter", _env_file=None))
    with pytest.raises(ExtractionConfigurationError):
        await unconfigured.extract(parsed_text, document=doc_text, client_context=client_ctx)


async def test_openrouter_agent_tool_executor_no_midtask_failover_and_health(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _TaxSqliteSession(load_phase4=True, load_runtime=True)
    try:
        async with session.begin():
            await session.execute(
                clients_table.insert().values(
                    id=ORG_A,
                    name="Synthetic Evaluation Traders Pvt Ltd",
                    gstin=_gstin("29AAACS9999B1Z"),
                    state_code="29",
                    business_type="pvt_ltd",
                    filing_frequency="monthly",
                    is_active=True,
                )
            )
            await session.execute(
                user_profiles_table.insert().values(
                    [
                        {
                            "id": REV_1,
                            "organization_id": None,
                            "role": Role.reviewer.value,
                            "display_name": "Eval Reviewer",
                            "is_active": True,
                        }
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
                actor_user_id=REV_1,
                actor_role="reviewer",
            )
            task, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=REV_1,
                actor_role=Role.reviewer,
                payload=TaskCreate(
                    type=TaskType.gst_return_prep,
                    message="Check GST readiness 2026-11",
                    idempotency_key=f"p15-or-tax-{uuid4().hex[:8]}",
                ),
            )

        # Multi-step tool calls through Central Tool Executor with exact call_id correlation
        sent_turns: list[list[dict[str, Any]]] = []
        turn = {"n": 0}

        async def _or_turns(**kwargs: Any) -> Any:
            turn["n"] += 1
            sent_turns.append(kwargs["messages"])
            if turn["n"] == 1:
                return _chat_tool_response(
                    [("or_call_1", "tax.get_gst_readiness", json.dumps({"period": "2026-11"}))]
                )
            return _chat_text_response(
                json.dumps(
                    {
                        "status": "completed",
                        "summary": "GST readiness evaluated via OpenRouter.",
                        "confidence": 0.9,
                        "data_entries": [],
                        "evidence_notes": [],
                        "missing_information": [],
                        "review_reason": None,
                        "errors": [],
                    }
                )
            )

        or_client = OpenRouterAgentModelClient(
            _openrouter_cfg(),
            client_factory=lambda _k: SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=_or_turns)),
                close=lambda: asyncio.sleep(0),
            ),
        )
        tax_ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=REV_1,
            role=Role.reviewer,
            task_id=task.id,
            agent_name="tax",
            allowed_tools=frozenset(TAX_ALLOWED_TOOL_NAMES - {"tax.submit_gst_return"}),
            auth_mode="dev",
        )
        res = await run_agent(
            TAX_AGENT,
            task_input={"period": "2026-11", "message": "Check GST readiness"},
            execution_context=tax_ctx,
            session=session,
            model_client=or_client,
            settings=_openrouter_cfg(),
        )
        assert res.status == AgentResultStatus.completed
        assert res.data["tool_invocations"][0]["tool_name"] == "tax.get_gst_readiness"
        assert res.data["tool_invocations"][0]["status"] == "succeeded"
        assert any(
            m.get("role") == "tool" and m.get("tool_call_id") == "or_call_1" for m in sent_turns[1]
        )

        # No mid-task silent failover when OpenRouter fails even if OpenAI & Gemini keys exist
        multi_cfg = Settings(
            AUTH_MODE="dev",
            LLM_MODE="openrouter",
            OPENROUTER_API_KEY=SecretStr(FAKE_OPENROUTER_KEY),
            OPENROUTER_MODEL=TEST_OPENROUTER_MODEL,
            OPENAI_API_KEY=SecretStr(FAKE_OPENAI_KEY),
            OPENAI_MODEL="gpt-5.4-mini",
            GEMINI_API_KEY=SecretStr(FAKE_GEMINI_KEY),
            GEMINI_MODEL="gemini-3.8-flash",
            _env_file=None,
        )

        async def _always_503(**_kw: Any) -> Any:
            raise openai.APIStatusError("OpenRouter down", response=_make_http_resp(503), body=None)

        outage_client = OpenRouterAgentModelClient(
            multi_cfg,
            max_retries=1,
            retry_backoff_seconds=0.0,
            client_factory=lambda _k: SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=_always_503)),
                close=lambda: asyncio.sleep(0),
            ),
        )
        fail_res = await run_agent(
            TAX_AGENT,
            task_input={"period": "2026-11", "message": "Check GST readiness"},
            execution_context=tax_ctx,
            session=session,
            model_client=outage_client,
            settings=multi_cfg,
        )
        assert fail_res.status == AgentResultStatus.failed
        assert fail_res.data["error_category"] == "unavailable"

        # Health endpoint exposes OpenRouter cleanly
        app = create_app(settings=multi_cfg)
        app.dependency_overrides[get_settings] = lambda: multi_cfg

        async def _override_db() -> AsyncIterator[_TaxSqliteSession]:
            yield session

        app.dependency_overrides[get_db_session] = _override_db
        with TestClient(app) as tc:
            live = tc.get("/api/v1/health/live")
            assert live.status_code == 200
            assert live.json()["llm_mode"] == "openrouter"
            assert live.json()["llm_provider"] == "openrouter"
            monkeypatch.setenv(
                "RELAY_OPS_OPERATOR_USER_IDS", "11111111-1111-4111-8111-111111111112"
            )
            ops = tc.get("/api/v1/health/ops", headers={"X-Dev-Role": "reviewer"})
            assert ops.status_code == 200
            deps = {d["name"]: d for d in ops.json()["dependencies"]}
            assert deps["openrouter"]["status"] == "configured"
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# 4. RELAY Contract Evaluation Harness (Gemini & OpenRouter Mocked Offline)
# ---------------------------------------------------------------------------


async def test_relay_contract_evaluation_harness_covers_gemini_and_openrouter_offline() -> None:
    invoice_json = _synthetic_invoice_json()
    decision_json = json.dumps(
        {
            "status": "completed",
            "summary": "Synthetic evaluation completed.",
            "confidence": 0.92,
            "data_entries": [],
            "evidence_notes": ["synthetic invoice verified"],
            "missing_information": [],
            "review_reason": None,
            "errors": [],
        }
    )
    structured_inv_json = json.dumps(
        {
            "vendor_name": "Northstar Office Supplies LLP",
            "invoice_number": "INV-SYN-0042",
            "invoice_date": "2026-11-20",
            "taxable_amount": "2000.00",
            "gst_amount": "360.00",
            "grand_total": "2360.00",
        }
    )

    from backend.core.llm import GeminiAgentModelClient
    from backend.services.document_extractors import GeminiDocumentExtractor

    # Mocked Gemini client + extractor using real GeminiAgentModelClient / GeminiDocumentExtractor
    def _gem_generate_content(**kwargs: Any) -> Any:
        contents = kwargs.get("contents")
        cfg = kwargs.get("config")
        schema = getattr(cfg, "response_schema", None)
        tools = getattr(cfg, "tools", None)
        if tools:
            decl_names = [fc.name for t in tools for fc in (t.function_declarations or [])]
            chosen = (
                "tax.get_gst_readiness" if "tax.get_gst_readiness" in decl_names else decl_names[0]
            )
            return SimpleNamespace(
                function_calls=[SimpleNamespace(id="fc_1", name=chosen, args={})],
                text=None,
                usage_metadata=SimpleNamespace(
                    prompt_token_count=40, candidates_token_count=10, total_token_count=50
                ),
            )
        if isinstance(schema, dict):
            props = schema.get("properties") or {}
            if "doc_type" in props:
                return SimpleNamespace(text=invoice_json, usage_metadata=None)
            if "data_entries" in props or "data" in props:
                return SimpleNamespace(text=decision_json, usage_metadata=None)
            if "vendor_name" in props:
                return SimpleNamespace(text=structured_inv_json, usage_metadata=None)
        if schema is GeminiExtractionOutput:
            return SimpleNamespace(text=invoice_json, usage_metadata=None)
        if schema is not None and getattr(schema, "__name__", None) in (
            "AgentFinalDecision",
            "_GeminiAgentFinalDecisionSchema",
        ):
            return SimpleNamespace(text=decision_json, usage_metadata=None)
        if schema is not None and getattr(schema, "__name__", None) == "_SyntheticInvoiceSchema":
            return SimpleNamespace(text=structured_inv_json, usage_metadata=None)
        txt = str(contents)
        if "grand total" in txt.lower():
            return SimpleNamespace(text="Grand total is INR 11800.00", usage_metadata=None)
        return SimpleNamespace(text="READY", usage_metadata=None)

    gem_cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="gemini",
        GEMINI_API_KEY=SecretStr(FAKE_GEMINI_KEY),
        GEMINI_MODEL="gemini-3.8-flash",
        _env_file=None,
    )
    gem_agent = GeminiAgentModelClient(
        gem_cfg,
        client_factory=lambda _k: SimpleNamespace(
            aio=SimpleNamespace(
                models=SimpleNamespace(
                    generate_content=lambda **kw: asyncio.sleep(
                        0, result=_gem_generate_content(**kw)
                    )
                ),
                aclose=lambda: asyncio.sleep(0),
            ),
            close=lambda: None,
        ),
    )
    gem_ext = GeminiDocumentExtractor(
        gem_cfg,
        client_factory=lambda _k: SimpleNamespace(
            aio=SimpleNamespace(
                models=SimpleNamespace(
                    generate_content=lambda **kw: asyncio.sleep(
                        0, result=_gem_generate_content(**kw)
                    )
                ),
                aclose=lambda: asyncio.sleep(0),
            ),
            close=lambda: None,
        ),
    )

    gem_outcomes = await evaluate_provider_capabilities(
        provider="gemini",
        cfg=gem_cfg,
        run_relay_suite=True,
        agent_client=gem_agent,
        extractor=gem_ext,
    )
    assert len(gem_outcomes) == 8
    assert all(o.passed for o in gem_outcomes), gem_outcomes

    # Mocked OpenRouter client + extractor through same RELAY evaluation suite
    def _or_chat_create(**kwargs: Any) -> Any:
        tools = kwargs.get("tools")
        rf = kwargs.get("response_format")
        if tools:
            names = [t["function"]["name"] for t in tools]
            chosen = "tax.get_gst_readiness" if "tax.get_gst_readiness" in names else names[0]
            return _chat_tool_response([("or_fc_1", chosen, "{}")])
        if rf and rf["json_schema"]["name"] == "GeminiExtractionOutput":
            return _chat_text_response(invoice_json)
        if rf and rf["json_schema"]["name"] == "AgentFinalDecision":
            return _chat_text_response(decision_json)
        if rf and rf["json_schema"]["name"] == "_SyntheticInvoiceSchema":
            return _chat_text_response(structured_inv_json)
        msgs = kwargs.get("messages") or []
        last_content = str(msgs[-1]["content"])
        if "grand total" in last_content.lower():
            return _chat_text_response("Grand total: 11800.00")
        return _chat_text_response("READY")

    or_cfg = _openrouter_cfg()
    or_agent = OpenRouterAgentModelClient(
        or_cfg,
        client_factory=lambda _k: SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kw: asyncio.sleep(0, result=_or_chat_create(**kw))
                )
            ),
            close=lambda: asyncio.sleep(0),
        ),
    )
    or_ext = OpenRouterDocumentExtractor(
        or_cfg,
        client_factory=lambda _k: SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kw: asyncio.sleep(0, result=_or_chat_create(**kw))
                )
            ),
            close=lambda: asyncio.sleep(0),
        ),
    )

    or_outcomes = await evaluate_provider_capabilities(
        provider="openrouter",
        cfg=or_cfg,
        run_relay_suite=True,
        agent_client=or_agent,
        extractor=or_ext,
    )
    assert len(or_outcomes) == 8
    assert all(o.passed for o in or_outcomes), or_outcomes
