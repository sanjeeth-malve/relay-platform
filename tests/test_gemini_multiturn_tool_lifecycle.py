"""Offline regression tests for Gemini multi-turn tool-call lifecycle, signatures, and retries."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import sqlalchemy as sa
from google import genai
from google.genai import types as genai_types
from pydantic import SecretStr, ValidationError

from backend.agents.bookkeeping import AGENT as BOOKKEEPING_AGENT
from backend.agents.bookkeeping import BOOKKEEPING_ALLOWED_TOOL_NAMES
from backend.agents.framework import AgentFinalDecision, run_agent
from backend.core.config import Settings
from backend.core.events import InMemoryRuntimeEventSink
from backend.core.llm import (
    GeminiAgentModelClient,
    LLMInvocationError,
    LLMMessage,
    LLMToolCall,
    LLMToolDeclaration,
    LLMToolResponse,
)
from backend.core.openai_provider import OpenAIAgentModelClient
from backend.core.openrouter_provider import OpenRouterAgentModelClient
from backend.db.bookkeeping.masters import create_financial_period, seed_default_chart_of_accounts
from backend.db.documents import clients_table, user_profiles_table
from backend.db.runtime.tables import tasks_table
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import FinancialPeriodCreate
from backend.schemas.shared.enums import AgentResultStatus, Role
from backend.tools.bookkeeping import use_bookkeeping_tool_deps
from backend.tools.framework import (
    ExecutionContext,
    InMemoryToolAuditSink,
    InMemoryToolIdempotencyStore,
)
from tests.helpers.fake_pg_session import SqliteAsyncSession

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
REVIEWER = UUID("11111111-1111-4111-8111-111111111112")


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _gemini_test_settings() -> Settings:
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE="real",
        LLM_PROVIDER="gemini",
        GEMINI_API_KEY=SecretStr("AIzaFakeOfflineMultiTurnKey0000"),
        GEMINI_MODEL="gemini-4-hydrogen",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL="postgresql://postgres:secret_db_pw@localhost:5432/postgres",
        SUPABASE_SECRET_KEY="sb_secret_offline_test_0000",
        _env_file=None,
    )


def _mock_genai_client_factory(
    handler: Any,
    captured_wire: list[dict[str, Any]],
) -> Any:
    def _factory(_api_key: str) -> genai.Client:
        def _transport_handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            captured_wire.append(payload)
            return handler(payload)

        async_http = httpx.AsyncClient(transport=httpx.MockTransport(_transport_handler))
        return genai.Client(
            api_key="AIzaFakeOfflineMultiTurnKey0000",
            http_options=genai_types.HttpOptions(httpx_async_client=async_http),
        )

    return _factory


async def _seed_bookkeeping_session(session: SqliteAsyncSession) -> UUID:
    now = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    await session.execute(
        sa.insert(clients_table).values(
            [
                {
                    "id": ORG_A,
                    "name": "Vectors Pvt Ltd",
                    "gstin": _gstin("29AABCS1429B1Z"),
                    "state_code": "29",
                    "business_type": "pvt_ltd",
                    "filing_frequency": "monthly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                }
            ]
        )
    )
    await session.execute(
        sa.insert(user_profiles_table).values(
            [
                {
                    "id": REVIEWER,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Reviewer",
                    "email": "reviewer@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                }
            ]
        )
    )
    async with session.begin():
        await seed_default_chart_of_accounts(session, organization_id=ORG_A)
        await create_financial_period(
            session,
            organization_id=ORG_A,
            payload=FinancialPeriodCreate(period_code="2026-11"),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
    task_id = uuid4()
    await session.execute(
        sa.insert(tasks_table).values(
            id=task_id,
            organization_id=ORG_A,
            created_by=REVIEWER,
            type="monthly_close",
            status="running",
            message="Inspect accounts and period status for 2026-11",
            document_ids=[],
            idempotency_key=f"gemini-multiturn-{task_id}",
            request_fingerprint="0" * 64,
            target_period="2026-11",
            attempt_count=1,
            max_attempts=3,
            next_run_at=now,
            cancel_requested=False,
            created_at=now,
            updated_at=now,
        )
    )
    await session.commit()
    return task_id


async def test_gemini_thought_signature_and_call_ids_roundtrip_via_mock_transport() -> None:
    sig1_b64 = base64.b64encode(b"sig-turn-1-alpha").decode("ascii")
    sig2_b64 = base64.b64encode(b"sig-turn-2-beta").decode("ascii")
    captured_wire: list[dict[str, Any]] = []
    turn = 0

    def _handler(_payload: dict[str, Any]) -> httpx.Response:
        nonlocal turn
        turn += 1
        if turn == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {"text": "Internal reasoning", "thought": True},
                                    {
                                        "functionCall": {
                                            "id": "fc_gemini_1",
                                            "name": "bookkeeping.list_accounts",
                                            "args": {"active_only": True},
                                        },
                                        "thoughtSignature": sig1_b64,
                                    },
                                ],
                            }
                        }
                    ]
                },
            )
        if turn == 2:
            # Second tool call omits fc.id on purpose -> must allocate non-colliding synthetic ID
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "functionCall": {
                                            "name": "bookkeeping.get_period_status",
                                            "args": {"period": "2026-11"},
                                        },
                                        "thoughtSignature": sig2_b64,
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "status": "completed",
                                            "summary": "Verified accounts and period.",
                                            "confidence": 0.94,
                                        }
                                    )
                                }
                            ],
                        }
                    }
                ]
            },
        )

    client = GeminiAgentModelClient(
        _gemini_test_settings(),
        client_factory=_mock_genai_client_factory(_handler, captured_wire),
        max_retries=0,
    )
    tools = [
        LLMToolDeclaration(
            name="bookkeeping.list_accounts",
            description="List COA",
            parameters_json_schema={
                "type": "object",
                "properties": {"active_only": {"type": "boolean"}},
            },
        ),
        LLMToolDeclaration(
            name="bookkeeping.get_period_status",
            description="Check period status",
            parameters_json_schema={"type": "object", "properties": {"period": {"type": "string"}}},
        ),
    ]

    history: list[LLMMessage] = [LLMMessage(role="user", text="Check books for 2026-11.")]
    t1 = await client.generate(
        system_instruction="sys",
        messages=history,
        tools=tools,
        response_schema=AgentFinalDecision,
    )
    assert t1.text is None  # thought=True reasoning text must not leak into output text
    assert len(t1.tool_calls) == 1
    assert t1.tool_calls[0].id == "fc_gemini_1"
    assert t1.tool_calls[0].thought_signature == sig1_b64
    assert json.loads(json.dumps(t1.tool_calls[0].model_dump()))["thought_signature"] == sig1_b64

    history.append(LLMMessage(role="model", tool_calls=t1.tool_calls))
    history.append(
        LLMMessage(
            role="tool",
            tool_responses=[
                LLMToolResponse(
                    name="bookkeeping.list_accounts",
                    call_id=t1.tool_calls[0].id,
                    response={"status": "success", "output": {"count": 17}},
                )
            ],
        )
    )

    t2 = await client.generate(
        system_instruction="sys",
        messages=history,
        tools=tools,
        response_schema=AgentFinalDecision,
    )
    assert len(t2.tool_calls) == 1
    assert t2.tool_calls[0].id != "fc_gemini_1"
    assert t2.tool_calls[0].thought_signature == sig2_b64

    # Verify Turn 2 outbound wire JSON preserved Turn 1 thoughtSignature + both IDs
    wire_turn2 = captured_wire[1]["contents"]
    assert wire_turn2[1]["role"] == "model"
    assert wire_turn2[1]["parts"][0]["functionCall"]["id"] == "fc_gemini_1"
    assert wire_turn2[1]["parts"][0]["thoughtSignature"] == sig1_b64
    assert wire_turn2[2]["role"] == "user"
    assert wire_turn2[2]["parts"][0]["functionResponse"]["id"] == "fc_gemini_1"

    history.append(LLMMessage(role="model", tool_calls=t2.tool_calls))
    history.append(
        LLMMessage(
            role="tool",
            tool_responses=[
                LLMToolResponse(
                    name="bookkeeping.get_period_status",
                    call_id=t2.tool_calls[0].id,
                    response={"status": "success", "output": {"status": "open"}},
                )
            ],
        )
    )

    t3 = await client.generate(
        system_instruction="sys",
        messages=history,
        tools=tools,
        response_schema=AgentFinalDecision,
    )
    assert t3.structured_data == {
        "status": "completed",
        "summary": "Verified accounts and period.",
        "confidence": 0.94,
    }

    # Verify Turn 3 outbound wire JSON preserves both prior IDs & signatures without collisions
    wire_turn3 = captured_wire[2]["contents"]
    assert wire_turn3[3]["parts"][0]["functionCall"]["id"] == t2.tool_calls[0].id
    assert wire_turn3[3]["parts"][0]["thoughtSignature"] == sig2_b64
    assert wire_turn3[4]["parts"][0]["functionResponse"]["id"] == t2.tool_calls[0].id


async def test_parallel_calls_ordering_correlation_and_unique_synthetic_ids() -> None:
    sig_first_b64 = base64.b64encode(b"sig-parallel-head").decode("ascii")
    captured_wire: list[dict[str, Any]] = []
    call_num = 0

    def _handler(_payload: dict[str, Any]) -> httpx.Response:
        nonlocal call_num
        call_num += 1
        if call_num == 1:
            # First call lacks id and carries signature; second call lacks id and lacks signature
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {"text": "Checking two endpoints."},
                                    {
                                        "functionCall": {"name": "tool_alpha", "args": {"k": 1}},
                                        "thoughtSignature": sig_first_b64,
                                    },
                                    {
                                        "functionCall": {"name": "tool_beta", "args": {"k": 2}},
                                    },
                                ],
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {
                                    "functionCall": {"name": "tool_gamma", "args": {"k": 3}},
                                }
                            ],
                        }
                    }
                ]
            },
        )

    client = GeminiAgentModelClient(
        _gemini_test_settings(),
        client_factory=_mock_genai_client_factory(_handler, captured_wire),
        max_retries=0,
    )
    decls = [
        LLMToolDeclaration(
            name="tool_alpha",
            description="A",
            parameters_json_schema={"type": "object", "properties": {"k": {"type": "integer"}}},
        ),
        LLMToolDeclaration(
            name="tool_beta",
            description="B",
            parameters_json_schema={"type": "object", "properties": {"k": {"type": "integer"}}},
        ),
        LLMToolDeclaration(
            name="tool_gamma",
            description="C",
            parameters_json_schema={"type": "object", "properties": {"k": {"type": "integer"}}},
        ),
    ]

    history: list[LLMMessage] = [LLMMessage(role="user", text="Run parallel checks.")]
    t1 = await client.generate(system_instruction="sys", messages=history, tools=decls)
    assert [c.name for c in t1.tool_calls] == ["tool_alpha", "tool_beta"]
    assert t1.tool_calls[0].id == "call_1"
    assert t1.tool_calls[1].id == "call_2"
    assert t1.tool_calls[0].thought_signature == sig_first_b64
    assert t1.tool_calls[1].thought_signature is None
    assert t1.text == "Checking two endpoints."

    # Supply tool_responses in reversed order -> must correlate cleanly to call_1, call_2 order
    history.append(LLMMessage(role="model", text=t1.text, tool_calls=t1.tool_calls))
    history.append(
        LLMMessage(
            role="tool",
            tool_responses=[
                LLMToolResponse(name="tool_beta", call_id="call_2", response={"val": 2}),
                LLMToolResponse(name="tool_alpha", call_id="call_1", response={"val": 1}),
            ],
        )
    )
    t2 = await client.generate(system_instruction="sys", messages=history, tools=decls)
    # Turn 2 synthetic ID must not reset to call_1
    assert t2.tool_calls[0].id == "call_3"
    assert t2.tool_calls[0].thought_signature is None

    wire_model_parts = captured_wire[1]["contents"][1]["parts"]
    assert wire_model_parts[0] == {"text": "Checking two endpoints."}
    assert wire_model_parts[1]["functionCall"]["id"] == "call_1"
    assert wire_model_parts[1]["thoughtSignature"] == sig_first_b64
    assert wire_model_parts[2]["functionCall"]["id"] == "call_2"
    assert "thoughtSignature" not in wire_model_parts[2]

    wire_tool_parts = captured_wire[1]["contents"][2]["parts"]
    assert [p["functionResponse"]["id"] for p in wire_tool_parts] == ["call_1", "call_2"]
    assert [p["functionResponse"]["name"] for p in wire_tool_parts] == ["tool_alpha", "tool_beta"]


async def test_run_agent_two_turn_gemini_lifecycle_and_final_decision() -> None:
    session = SqliteAsyncSession(load_phase4=True)
    captured_wire: list[dict[str, Any]] = []
    audit_sink = InMemoryToolAuditSink()
    event_sink = InMemoryRuntimeEventSink()
    idemp_store = InMemoryToolIdempotencyStore()
    sig1_b64 = base64.b64encode(b"run-agent-sig-1").decode("ascii")
    sig2_b64 = base64.b64encode(b"run-agent-sig-2").decode("ascii")
    turn = 0

    def _handler(_payload: dict[str, Any]) -> httpx.Response:
        nonlocal turn
        turn += 1
        if turn == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "functionCall": {
                                            "id": "call_step1_coa",
                                            "name": "bookkeeping.list_accounts",
                                            "args": {"active_only": True},
                                        },
                                        "thoughtSignature": sig1_b64,
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        if turn == 2:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "functionCall": {
                                            "id": "call_step2_periods",
                                            "name": "bookkeeping.list_financial_periods",
                                            "args": {},
                                        },
                                        "thoughtSignature": sig2_b64,
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        # Turn 3 returns fenced bounded AgentFinalDecision payload while tools are supplied
        bounded_payload = {
            "status": "completed",
            "summary": "Listed accounts and verified trial balance for 2026-11.",
            "confidence": 0.96,
            "data_entries": [
                {"key": "period", "value_json": json.dumps("2026-11")},
                {"key": "balanced", "value_json": json.dumps(True)},
            ],
            "evidence_notes": ["Trial balance checked after COA inspection"],
            "missing_information": [],
            "review_reason": None,
            "errors": [],
        }
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": f"```json\n{json.dumps(bounded_payload)}\n```"}],
                        }
                    }
                ]
            },
        )

    try:
        task_id = await _seed_bookkeeping_session(session)
        ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=REVIEWER,
            role=Role.reviewer,
            task_id=task_id,
            agent_name="bookkeeping",
            allowed_tools=BOOKKEEPING_ALLOWED_TOOL_NAMES,
        )
        cfg = _gemini_test_settings()
        client = GeminiAgentModelClient(
            cfg,
            client_factory=_mock_genai_client_factory(_handler, captured_wire),
            max_retries=0,
        )
        llm_agent = BOOKKEEPING_AGENT.model_copy(update={"custom_runner": None})
        with use_bookkeeping_tool_deps(settings=cfg):
            result = await run_agent(
                llm_agent,
                {"message": "Check accounts and trial balance for 2026-11", "period": "2026-11"},
                ctx,
                session=session,
                model_client=client,
                audit_sink=audit_sink,
                event_sink=event_sink,
                idempotency_store=idemp_store,
                settings=cfg,
            )

        assert result.status == AgentResultStatus.completed
        assert result.confidence == 0.96
        assert result.data["period"] == "2026-11"
        assert result.data["balanced"] is True
        assert [inv["tool_name"] for inv in result.data["tool_invocations"]] == [
            "bookkeeping.list_accounts",
            "bookkeeping.list_financial_periods",
        ]
        # Executed via central Tool Executor exactly once per requested invocation
        assert len(audit_sink.records) == 2
        assert audit_sink.records[0].tool_name == "bookkeeping.list_accounts"
        assert audit_sink.records[0].status == "succeeded"
        assert audit_sink.records[1].tool_name == "bookkeeping.list_financial_periods"
        assert audit_sink.records[1].status == "succeeded"

        # Turn 3 HTTP wire contains both prior signatures and matching response IDs
        wire3 = captured_wire[2]["contents"]
        assert wire3[1]["parts"][0]["thoughtSignature"] == sig1_b64
        assert wire3[2]["parts"][0]["functionResponse"]["id"] == "call_step1_coa"
        assert wire3[3]["parts"][0]["thoughtSignature"] == sig2_b64
        assert wire3[4]["parts"][0]["functionResponse"]["id"] == "call_step2_periods"
    finally:
        await session.close()


async def test_run_agent_gemini_malformed_retry_role_alternation_and_fail_closed() -> None:
    session = SqliteAsyncSession(load_phase4=True)
    captured_wire: list[dict[str, Any]] = []
    sig1_b64 = base64.b64encode(b"sig-retry-turn").decode("ascii")
    turn = 0

    def _handler(_payload: dict[str, Any]) -> httpx.Response:
        nonlocal turn
        turn += 1
        if turn == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "functionCall": {
                                            "id": "call_retry_1",
                                            "name": "bookkeeping.list_accounts",
                                            "args": {"active_only": True},
                                        },
                                        "thoughtSignature": sig1_b64,
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        if turn == 2:
            # Post-tool non-JSON prose triggers ModelOutputValidationError retry in runner
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "text": (
                                            "I reviewed all 17 accounts and everything looks good."
                                        )
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "status": "completed",
                                            "summary": "Recovered validly after schema repair.",
                                            "confidence": 0.91,
                                        }
                                    )
                                }
                            ],
                        }
                    }
                ]
            },
        )

    try:
        task_id = await _seed_bookkeeping_session(session)
        ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=REVIEWER,
            role=Role.reviewer,
            task_id=task_id,
            agent_name="bookkeeping",
            allowed_tools=BOOKKEEPING_ALLOWED_TOOL_NAMES,
        )
        cfg = _gemini_test_settings()
        client = GeminiAgentModelClient(
            cfg,
            client_factory=_mock_genai_client_factory(_handler, captured_wire),
            max_retries=0,
        )
        llm_agent = BOOKKEEPING_AGENT.model_copy(update={"custom_runner": None, "max_retries": 1})
        with use_bookkeeping_tool_deps(settings=cfg):
            recovered = await run_agent(
                llm_agent,
                {"message": "Check accounts for 2026-11", "period": "2026-11"},
                ctx,
                session=session,
                model_client=client,
                sleep_fn=lambda _s: __import__("asyncio").sleep(0),
                settings=cfg,
            )

        assert recovered.status == AgentResultStatus.completed
        assert recovered.confidence == 0.91

        # Verify Turn 3 wire strictly alternates roles:
        # user -> model(fc) -> user(fr) -> model(bad text) -> user(repair)
        roles = [c["role"] for c in captured_wire[2]["contents"]]
        assert roles == ["user", "model", "user", "model", "user"]
        assert captured_wire[2]["contents"][3]["parts"][0]["text"].startswith(
            "I reviewed all 17 accounts"
        )

        # Strict schema validation failure on invalid JSON dict while tools are enabled fails closed
        invalid_client = GeminiAgentModelClient(
            cfg,
            client_factory=_mock_genai_client_factory(
                lambda _p: httpx.Response(
                    200,
                    json={
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [
                                        {
                                            "text": json.dumps(
                                                {"status": "not_a_real_status", "summary": "bad"}
                                            )
                                        }
                                    ],
                                }
                            }
                        ]
                    },
                ),
                [],
            ),
            max_retries=0,
        )
        failed = await run_agent(
            llm_agent,
            {"message": "Fail closed on bad status", "period": "2026-11"},
            ctx,
            session=session,
            model_client=invalid_client,
            settings=cfg,
        )
        assert failed.status == AgentResultStatus.failed
    finally:
        await session.close()


async def test_legacy_simplenamespace_mocks_and_invalid_signature_handling() -> None:
    # 1. Existing SimpleNamespace mocks without candidates continue to work
    class _LegacyModels:
        async def generate_content(self, **_kw: Any) -> Any:
            return SimpleNamespace(
                text=None,
                function_calls=[
                    SimpleNamespace(
                        id="legacy_fc_1",
                        name="bookkeeping.list_accounts",
                        args={"active_only": True},
                    )
                ],
                usage_metadata=None,
            )

    legacy_sdk = SimpleNamespace(
        aio=SimpleNamespace(models=_LegacyModels(), aclose=lambda: __import__("asyncio").sleep(0)),
        close=lambda: None,
    )
    client = GeminiAgentModelClient(_gemini_test_settings(), client_factory=lambda _k: legacy_sdk)
    res = await client.generate(
        system_instruction="sys",
        messages=[LLMMessage(role="user", text="hi")],
        tools=[
            LLMToolDeclaration(
                name="bookkeeping.list_accounts",
                description="List COA",
                parameters_json_schema={"type": "object", "properties": {}},
            )
        ],
    )
    assert len(res.tool_calls) == 1
    assert res.tool_calls[0].id == "legacy_fc_1"
    assert res.tool_calls[0].thought_signature is None

    # 2. Malformed non-base64 thought_signature fails strict Pydantic / Gemini validation
    with pytest.raises(ValidationError):
        LLMToolCall(
            id="c1",
            name="tool_x",
            arguments={},
            thought_signature="not-valid-base64!!!",
        )

    class _BadSigModels:
        async def generate_content(self, **_kw: Any) -> Any:
            return SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        content=SimpleNamespace(
                            parts=[
                                SimpleNamespace(
                                    function_call=SimpleNamespace(id="c1", name="tool_x", args={}),
                                    thought_signature="!!!corrupt-sig!!!",
                                )
                            ]
                        )
                    )
                ],
                usage_metadata=None,
            )

    bad_sig_sdk = SimpleNamespace(
        aio=SimpleNamespace(models=_BadSigModels(), aclose=lambda: __import__("asyncio").sleep(0)),
        close=lambda: None,
    )
    bad_client = GeminiAgentModelClient(
        _gemini_test_settings(), client_factory=lambda _k: bad_sig_sdk, max_retries=0
    )
    with pytest.raises(LLMInvocationError) as err_info:
        await bad_client.generate(
            system_instruction="sys",
            messages=[LLMMessage(role="user", text="hi")],
            tools=[],
        )
    assert err_info.value.retryable is False
    assert err_info.value.error_category == "schema_validation"


async def test_openai_and_openrouter_providers_remain_unaffected_by_thought_signature() -> None:
    oai_requests: list[dict[str, Any]] = []

    class _FakeOpenAIResponses:
        async def create(self, **kwargs: Any) -> Any:
            oai_requests.append(kwargs)
            return SimpleNamespace(
                id="resp_1",
                output=[
                    SimpleNamespace(
                        type="function_call",
                        call_id="oai_fc_1",
                        name="bookkeeping.list_accounts",
                        arguments='{"active_only": true}',
                    )
                ],
                output_text=None,
                usage=SimpleNamespace(input_tokens=10, output_tokens=5, total_tokens=15),
            )

    oai_client = OpenAIAgentModelClient(
        Settings(
            AUTH_MODE="dev",
            LLM_MODE="real",
            LLM_PROVIDER="openai",
            OPENAI_API_KEY=SecretStr("sk-fake-offline-test-only"),
            OPENAI_MODEL="gpt-4.1-mini",
            _env_file=None,
        ),
        client_factory=lambda _k: SimpleNamespace(
            responses=_FakeOpenAIResponses(),
            close=lambda: __import__("asyncio").sleep(0),
        ),
        max_retries=0,
    )
    oai_turn = await oai_client.generate(
        system_instruction="sys",
        messages=[
            LLMMessage(role="user", text="hi"),
            LLMMessage(
                role="model",
                tool_calls=[
                    LLMToolCall(
                        id="oai_prev_1",
                        name="tool_prev",
                        arguments={"x": 1},
                        thought_signature=base64.b64encode(b"ignored-by-openai").decode("ascii"),
                    )
                ],
            ),
            LLMMessage(
                role="tool",
                tool_responses=[
                    LLMToolResponse(name="tool_prev", call_id="oai_prev_1", response={"ok": True})
                ],
            ),
        ],
        tools=[],
    )
    assert len(oai_turn.tool_calls) == 1
    assert oai_turn.tool_calls[0].id == "oai_fc_1"
    assert oai_turn.tool_calls[0].thought_signature is None
    assert "thought_signature" not in json.dumps(oai_requests[0]["input"])

    or_requests: list[dict[str, Any]] = []

    class _FakeOpenRouterCompletions:
        async def create(self, **kwargs: Any) -> Any:
            or_requests.append(kwargs)
            return SimpleNamespace(
                model="test-model",
                choices=[
                    SimpleNamespace(
                        finish_reason="tool_calls",
                        message=SimpleNamespace(
                            content=None,
                            tool_calls=[
                                SimpleNamespace(
                                    id="or_tc_1",
                                    function=SimpleNamespace(
                                        name="bookkeeping.list_accounts",
                                        arguments='{"active_only": true}',
                                    ),
                                )
                            ],
                        ),
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

    or_client = OpenRouterAgentModelClient(
        Settings(
            AUTH_MODE="dev",
            LLM_MODE="real",
            LLM_PROVIDER="openrouter",
            OPENROUTER_API_KEY=SecretStr("sk-or-fake-offline-test-only"),
            OPENROUTER_MODEL="meta-llama/test-free",
            _env_file=None,
        ),
        client_factory=lambda _k: SimpleNamespace(
            chat=SimpleNamespace(completions=_FakeOpenRouterCompletions()),
            close=lambda: __import__("asyncio").sleep(0),
        ),
        max_retries=0,
    )
    or_turn = await or_client.generate(
        system_instruction="sys",
        messages=[LLMMessage(role="user", text="hi")],
        tools=[],
    )
    assert len(or_turn.tool_calls) == 1
    assert or_turn.tool_calls[0].id == "or_tc_1"
    assert or_turn.tool_calls[0].thought_signature is None
