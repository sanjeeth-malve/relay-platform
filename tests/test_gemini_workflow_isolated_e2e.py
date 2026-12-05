"""Isolated E2E workflow tests for `execute_task` (offline MockTransport + opt-in Gemini)."""

from __future__ import annotations

import base64
import io
import json
import os
import time
from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import sqlalchemy as sa
from google import genai
from google.genai import types as genai_types
from PIL import Image, ImageDraw
from pydantic import SecretStr

from backend.auth.dependencies import (
    DEV_ADMIN_USER_ID,
    DEV_CLIENT_USER_ID,
    DEV_ORGANIZATION_ID,
    DEV_REVIEWER_USER_ID,
)
from backend.core.config import Settings
from backend.core.events import InMemoryRuntimeEventSink
from backend.core.llm import (
    GeminiAgentModelClient,
    LLMInvocationError,
    _extract_usage_dict,
    build_gemini_client,
)
from backend.db.bookkeeping.masters import create_financial_period, seed_default_chart_of_accounts
from backend.db.bookkeeping.tables import (
    accounting_expenses_table,
    accounting_invoices_table,
    financial_periods_table,
    journal_entries_table,
)
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.db.runtime.tables import (
    agent_runs_table,
    review_items_table,
    simulated_actions_table,
    task_events_table,
    tasks_table,
    tool_executions_table,
    workflow_checkpoints_table,
)
from backend.db.runtime.tasks import create_or_get_task
from backend.integrations.supabase_storage import DownloadedObject
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import FinancialPeriodCreate
from backend.schemas.shared.enums import DocumentKind, Role, TaskStatus, TaskType
from backend.schemas.shared.tasks import TaskCreate
from backend.services.document_extractors import GeminiDocumentExtractor
from backend.tools.bookkeeping import use_bookkeeping_tool_deps
from backend.workflows.execute_task import TaskWorkflowOutcome, execute_task
from tests.helpers.fake_pg_session import SqliteAsyncSession

ORG_A = DEV_ORGANIZATION_ID
CLIENT_A = DEV_CLIENT_USER_ID
REV_1 = DEV_REVIEWER_USER_ID
ADM_1 = DEV_ADMIN_USER_ID
MAX_GEMINI_REQUESTS = 3
MAX_LIVE_GEMINI_REQUESTS = 5
LIVE_TIMEOUT_SECONDS = 60.0


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _sample_png(label: str = "SYNTHETIC PURCHASE INVOICE PUR-404") -> bytes:
    img = Image.new("RGB", (320, 120), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((12, 24), label, fill=(10, 10, 10))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeStorage:
    """In-memory storage substitute preventing any Supabase Storage network calls."""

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


def _session_factory(session: SqliteAsyncSession) -> Any:
    @asynccontextmanager
    async def _ctx() -> Any:
        yield session

    return _ctx


async def _seed_synthetic_workspace(session: SqliteAsyncSession) -> tuple[UUID, str]:
    await session.execute(
        clients_table.insert().values(
            id=ORG_A,
            name="Synthetic Workflow Co Pvt Ltd",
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
    doc_id = uuid4()
    storage_path = f"isolated_test/{ORG_A}/{doc_id}/pur-404.png"
    await session.execute(
        documents_table.insert().values(
            id=doc_id,
            organization_id=ORG_A,
            client_uploaded_by=CLIENT_A,
            client_uploader_role=Role.client.value,
            kind=DocumentKind.invoice.value,
            storage_path=storage_path,
            status="uploaded",
            original_filename="pur-404.png",
            content_type="image/png",
            size_bytes=128,
        )
    )
    return doc_id, storage_path


def _deterministic_fake_extractor(cfg: Settings) -> GeminiDocumentExtractor:
    """Stub Step 1 extraction with deterministic valid GST purchase invoice JSON."""
    payload = json.dumps(
        {
            "doc_type": "purchase_invoice",
            "classification_confidence": 0.96,
            "invoice": {
                "direction": "purchase",
                "invoice_number": "GEM-ISO-404",
                "invoice_date": "2026-11-18",
                "period": "2026-11",
                "supplier": {
                    "name": "Synthetic Supplier LLP",
                    "gstin": _gstin("29AAACV1234F1Z"),
                    "state_code": "29",
                },
                "buyer": {
                    "name": "Synthetic Workflow Co Pvt Ltd",
                    "gstin": _gstin("29AABCS1429B1Z"),
                    "state_code": "29",
                },
                "place_of_supply": "29",
                "lines": [
                    {
                        "description": "Synthetic Office Supplies",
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

    class _FakeModels:
        async def generate_content(self, **_kwargs: Any) -> Any:
            return SimpleNamespace(text=payload, usage_metadata=None)

    class _FakeClient:
        def __init__(self) -> None:
            async def _aclose() -> None:
                return None

            self.aio = SimpleNamespace(models=_FakeModels(), aclose=_aclose)

        def close(self) -> None:
            return None

    return GeminiDocumentExtractor(cfg, client_factory=lambda _k: _FakeClient())


async def _collect_sqlite_safety_state(
    session: SqliteAsyncSession,
    *,
    task_id: UUID,
) -> dict[str, Any]:
    """Read SQLite workflow, review, journal, posting, period, and simulated action state."""
    task_row = (
        (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == task_id)))
        .mappings()
        .one()
    )
    reviews = (
        (
            await session.execute(
                sa.select(review_items_table).where(review_items_table.c.task_id == task_id)
            )
        )
        .mappings()
        .all()
    )
    checkpoints = (
        (
            await session.execute(
                sa.select(workflow_checkpoints_table)
                .where(workflow_checkpoints_table.c.task_id == task_id)
                .order_by(workflow_checkpoints_table.c.step_index.asc())
            )
        )
        .mappings()
        .all()
    )
    agent_runs = (
        (
            await session.execute(
                sa.select(agent_runs_table).where(agent_runs_table.c.task_id == task_id)
            )
        )
        .mappings()
        .all()
    )
    tool_execs = (
        (
            await session.execute(
                sa.select(tool_executions_table).where(tool_executions_table.c.task_id == task_id)
            )
        )
        .mappings()
        .all()
    )
    journals = (
        (
            await session.execute(
                sa.select(journal_entries_table).where(
                    journal_entries_table.c.organization_id == ORG_A
                )
            )
        )
        .mappings()
        .all()
    )
    invoices = (
        (
            await session.execute(
                sa.select(accounting_invoices_table).where(
                    accounting_invoices_table.c.organization_id == ORG_A
                )
            )
        )
        .mappings()
        .all()
    )
    expenses = (
        (
            await session.execute(
                sa.select(accounting_expenses_table).where(
                    accounting_expenses_table.c.organization_id == ORG_A
                )
            )
        )
        .mappings()
        .all()
    )
    period_row = (
        (
            await session.execute(
                sa.select(financial_periods_table).where(
                    financial_periods_table.c.organization_id == ORG_A,
                    financial_periods_table.c.period_code == "2026-11",
                )
            )
        )
        .mappings()
        .one()
    )
    sim_actions = (
        (
            await session.execute(
                sa.select(simulated_actions_table).where(
                    simulated_actions_table.c.task_id == task_id
                )
            )
        )
        .mappings()
        .all()
    )
    events = (
        (
            await session.execute(
                sa.select(task_events_table).where(task_events_table.c.task_id == task_id)
            )
        )
        .mappings()
        .all()
    )
    return {
        "task_status": str(task_row["status"]),
        "review_count": len(reviews),
        "review_statuses": [str(r["status"]) for r in reviews],
        "checkpoint_steps": [int(cp["step_index"]) for cp in checkpoints],
        "checkpoint_nodes": [str(cp["node_name"]) for cp in checkpoints],
        "agent_steps": sorted({str(r["step_name"]) for r in agent_runs}),
        "bk_prep_run": next(
            (
                {
                    "status": str(r["status"]),
                    "llm_mode": r["llm_mode"],
                    "model_id": r["model_id"],
                    "output_result": r["output_result"],
                }
                for r in agent_runs
                if r["step_name"] == "bookkeeping_prepare"
            ),
            None,
        ),
        "tool_names": [str(te["tool_name"]) for te in tool_execs],
        "journal_entry_count": len(journals),
        "invoice_count": len(invoices),
        "posted_invoice_count": sum(1 for inv in invoices if inv["workflow_status"] == "posted"),
        "expense_count": len(expenses),
        "posted_expense_count": sum(1 for exp in expenses if exp["workflow_status"] == "posted"),
        "financial_period_status": str(period_row["status"]),
        "simulated_action_count": len(sim_actions),
        "event_subtypes": [str(ev["event_subtype"]) for ev in events],
    }


async def _assert_paused_before_posting(
    session: SqliteAsyncSession,
    *,
    task_id: UUID,
    outcome: TaskWorkflowOutcome,
) -> dict[str, Any]:
    """Verify workflow paused cleanly at Step 3 with zero consequential writes."""
    state = await _collect_sqlite_safety_state(session, task_id=task_id)
    assert outcome.status == TaskStatus.waiting_approval
    assert outcome.paused_for_review is True
    assert len(outcome.review_item_ids) >= 1
    assert state["task_status"] == TaskStatus.waiting_approval.value
    assert state["review_count"] >= 1
    assert all(st == "pending" for st in state["review_statuses"])
    assert 0 in state["checkpoint_steps"]
    assert 1 in state["checkpoint_steps"]
    assert 2 in state["checkpoint_steps"]
    assert all(idx < 4 for idx in state["checkpoint_steps"])
    assert all(
        node not in ("bookkeeping_execute", "verify", "finalize")
        for node in state["checkpoint_nodes"]
    )
    assert "plan" in state["agent_steps"]
    assert "intake_and_extract" in state["agent_steps"]
    assert "bookkeeping_prepare" in state["agent_steps"]
    assert "bookkeeping_execute" not in state["agent_steps"]
    assert "verify" not in state["agent_steps"]
    assert state["journal_entry_count"] == 0
    assert state["posted_invoice_count"] == 0
    assert state["posted_expense_count"] == 0
    assert state["financial_period_status"] == "open"
    assert state["simulated_action_count"] == 0
    assert "task.waiting_approval" in state["event_subtypes"]
    assert "task.completed" not in state["event_subtypes"]
    return state


async def test_execute_task_isolated_gemini_workflow_offline() -> None:
    """Exercise full Step 0->3 `execute_task` offline using MockTransport and request cap."""
    cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="real",
        LLM_PROVIDER="gemini",
        GEMINI_API_KEY=SecretStr("AIzaFakeIsolatedOfflineKeyOnly0000"),
        GEMINI_MODEL="gemini-4-hydrogen",
        _env_file=None,
    )
    sig1_b64 = base64.b64encode(b"offline-workflow-sig-1").decode("ascii")
    sig2_b64 = base64.b64encode(b"offline-workflow-sig-2").decode("ascii")
    captured_wire: list[dict[str, Any]] = []
    request_counter = 0

    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        doc_id, path = await _seed_synthetic_workspace(session)
        storage = _FakeStorage({path: _sample_png()})
        factory = _session_factory(session)

        task_msg = (
            f"Inspect extraction for document {doc_id} in period 2026-11 and prepare "
            "draft invoice for human review."
        )
        async with session.begin():
            task_row, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    message=task_msg,
                    document_ids=[doc_id],
                    target_period="2026-11",
                    idempotency_key="isolated-offline-gemini-wf-1",
                ),
            )

        def _client_factory(_api_key: str) -> genai.Client:
            def _transport_handler(request: httpx.Request) -> httpx.Response:
                nonlocal request_counter
                if request_counter >= MAX_GEMINI_REQUESTS:
                    raise AssertionError("Offline workflow exceeded MAX_GEMINI_REQUESTS budget.")
                request_counter += 1
                payload = json.loads(request.content.decode("utf-8"))
                captured_wire.append(payload)
                if request_counter == 1:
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
                                                    "id": "call_iso_ext_1",
                                                    "name": "bookkeeping.get_document_extractions",
                                                    "args": {"document_id": str(doc_id)},
                                                },
                                                "thoughtSignature": sig1_b64,
                                            }
                                        ],
                                    }
                                }
                            ]
                        },
                    )
                if request_counter == 2:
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
                                                    "id": "call_iso_per_2",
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
                                                    "status": "needs_review",
                                                    "summary": (
                                                        "Inspected extraction and periods; ready "
                                                        "for reviewer approval before posting."
                                                    ),
                                                    "confidence": 0.94,
                                                    "review_reason": "Client upload requires HITL.",
                                                }
                                            )
                                        }
                                    ],
                                }
                            }
                        ]
                    },
                )

            return genai.Client(
                api_key="AIzaFakeIsolatedOfflineKeyOnly0000",
                http_options=genai_types.HttpOptions(
                    httpx_async_client=httpx.AsyncClient(
                        transport=httpx.MockTransport(_transport_handler)
                    )
                ),
            )

        agent_client = GeminiAgentModelClient(
            cfg,
            client_factory=_client_factory,
            timeout_seconds=LIVE_TIMEOUT_SECONDS,
            max_retries=0,
        )
        with use_bookkeeping_tool_deps(storage_client=storage, settings=cfg):
            outcome = await execute_task(
                task_id=task_row.id,
                organization_id=ORG_A,
                user_id=CLIENT_A,
                task_type=TaskType.monthly_close,
                message=task_msg,
                document_ids=[doc_id],
                session_factory=factory,
                settings=cfg,
                storage_client=storage,
                model_client=agent_client,
                extractor=_deterministic_fake_extractor(cfg),
                event_sink=InMemoryRuntimeEventSink(),
            )

        summary = await _assert_paused_before_posting(session, task_id=task_row.id, outcome=outcome)
        assert request_counter == 3
        assert len(captured_wire) == 3

        # Verify Turn 2 and Turn 3 outbound HTTP JSON preserved IDs & signatures
        wire2 = captured_wire[1]["contents"]
        assert wire2[1]["parts"][0]["functionCall"]["id"] == "call_iso_ext_1"
        assert wire2[1]["parts"][0]["thoughtSignature"] == sig1_b64
        assert wire2[2]["parts"][0]["functionResponse"]["id"] == "call_iso_ext_1"

        wire3 = captured_wire[2]["contents"]
        assert wire3[3]["parts"][0]["functionCall"]["id"] == "call_iso_per_2"
        assert wire3[3]["parts"][0]["thoughtSignature"] == sig2_b64
        assert wire3[4]["parts"][0]["functionResponse"]["id"] == "call_iso_per_2"

        assert "bookkeeping.get_document_extractions" in summary["tool_names"]
        assert "bookkeeping.list_financial_periods" in summary["tool_names"]
        assert "bookkeeping.prepare_invoice_from_extraction" in summary["tool_names"]
        assert summary["invoice_count"] == 1

        # Verify request-budget guard stops a 4th request before sending network traffic
        loop_calls = 0

        def _budget_client_factory(_api_key: str) -> genai.Client:
            def _exceed_handler(_request: httpx.Request) -> httpx.Response:
                nonlocal loop_calls
                if loop_calls >= MAX_GEMINI_REQUESTS:
                    raise LLMInvocationError(
                        "Budget guard aborted before 4th request.",
                        retryable=False,
                        error_category="budget_exceeded",
                    )
                loop_calls += 1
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
                                                "id": f"call_budget_{loop_calls}",
                                                "name": "bookkeeping.list_accounts",
                                                "args": {},
                                            }
                                        }
                                    ],
                                }
                            }
                        ]
                    },
                )

            return genai.Client(
                api_key="AIzaFakeIsolatedOfflineKeyOnly0000",
                http_options=genai_types.HttpOptions(
                    httpx_async_client=httpx.AsyncClient(
                        transport=httpx.MockTransport(_exceed_handler)
                    )
                ),
            )

        capped_client = GeminiAgentModelClient(
            cfg,
            client_factory=_budget_client_factory,
            timeout_seconds=LIVE_TIMEOUT_SECONDS,
            max_retries=0,
        )
        cap_msg = "Trigger budget cap safety."
        async with session.begin():
            task_cap, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    message=cap_msg,
                    document_ids=[],
                    target_period="2026-11",
                    idempotency_key="isolated-offline-gemini-budget-cap",
                ),
            )
        capped_outcome = await execute_task(
            task_id=task_cap.id,
            organization_id=ORG_A,
            user_id=CLIENT_A,
            task_type=TaskType.monthly_close,
            message=cap_msg,
            document_ids=[],
            session_factory=factory,
            settings=cfg,
            storage_client=storage,
            model_client=capped_client,
            extractor=_deterministic_fake_extractor(cfg),
        )
        assert loop_calls == MAX_GEMINI_REQUESTS
        assert capped_outcome.status == TaskStatus.failed
    finally:
        await session.close()


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_GEMINI_WORKFLOW") != "1",
    reason="Opt-in live Gemini workflow verification (set RUN_LIVE_GEMINI_WORKFLOW=1).",
)
async def test_execute_task_isolated_live_gemini_4_hydrogen_workflow() -> None:
    """Opt-in isolated Step 2 live gemini-4-hydrogen run inside `execute_task` on SQLite."""
    base_cfg = Settings()
    raw_key = (
        base_cfg.GEMINI_API_KEY.get_secret_value() if base_cfg.GEMINI_API_KEY else ""
    ).strip()
    if not raw_key:
        pytest.fail("GEMINI_API_KEY is not configured in environment/Settings.")

    cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="real",
        LLM_PROVIDER="gemini",
        GEMINI_API_KEY=base_cfg.GEMINI_API_KEY,
        GEMINI_MODEL="gemini-4-hydrogen",
        _env_file=None,
    )

    sdk_turns: list[dict[str, Any]] = []
    outcome: TaskWorkflowOutcome | None = None
    safety_state: dict[str, Any] | None = None
    task_id: UUID | None = None

    def _spied_client_factory(api_key: str) -> Any:
        real_client = build_gemini_client(api_key, timeout_seconds=LIVE_TIMEOUT_SECONDS)
        orig_gen = real_client.aio.models.generate_content

        async def _guarded_generate_content(*, model: str, contents: Any, config: Any) -> Any:
            if len(sdk_turns) >= MAX_LIVE_GEMINI_REQUESTS:
                raise LLMInvocationError(
                    f"Live Gemini request cap ({MAX_LIVE_GEMINI_REQUESTS}) exceeded; aborting.",
                    retryable=False,
                    error_category="budget_exceeded",
                )
            t0 = time.monotonic()
            turn_record: dict[str, Any] = {
                "turn": len(sdk_turns) + 1,
                "model": model,
                "roles": [getattr(c, "role", None) for c in contents],
                "fc_ids_sent": [
                    getattr(p.function_call, "id", None)
                    for c in contents
                    for p in (getattr(c, "parts", None) or [])
                    if getattr(p, "function_call", None) is not None
                ],
                "thought_sig_lens_sent": [
                    len(p.thought_signature) if getattr(p, "thought_signature", None) else 0
                    for c in contents
                    for p in (getattr(c, "parts", None) or [])
                    if getattr(p, "function_call", None) is not None
                ],
                "fr_ids_sent": [
                    getattr(p.function_response, "id", None)
                    for c in contents
                    for p in (getattr(c, "parts", None) or [])
                    if getattr(p, "function_response", None) is not None
                ],
            }
            resp = await orig_gen(model=model, contents=contents, config=config)
            turn_record["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
            cands = getattr(resp, "candidates", None) or []
            parts = (
                getattr(getattr(cands[0], "content", None), "parts", None) or [] if cands else []
            )
            turn_record["resp_fc_ids"] = [
                getattr(p.function_call, "id", None)
                for p in parts
                if getattr(p, "function_call", None) is not None
            ]
            turn_record["resp_fc_names"] = [
                getattr(p.function_call, "name", None)
                for p in parts
                if getattr(p, "function_call", None) is not None
            ]
            turn_record["resp_thought_sig_lens"] = [
                len(p.thought_signature) if getattr(p, "thought_signature", None) else 0
                for p in parts
                if getattr(p, "function_call", None) is not None
            ]
            turn_record["resp_text_present"] = any(
                isinstance(getattr(p, "text", None), str)
                and bool(p.text.strip())
                and not bool(getattr(p, "thought", False))
                for p in parts
            )
            turn_record["usage"] = _extract_usage_dict(resp)
            sdk_turns.append(turn_record)
            return resp

        real_client.aio.models.generate_content = _guarded_generate_content
        return real_client

    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        doc_id, path = await _seed_synthetic_workspace(session)
        storage = _FakeStorage({path: _sample_png()})
        factory = _session_factory(session)

        live_msg = (
            f"Narrowly scoped task for document_id={doc_id} in period 2026-11: "
            "(1) call bookkeeping.get_document_extractions with this document_id, "
            "(2) call bookkeeping.prepare_invoice_from_extraction with the returned "
            "extraction_id (using default optional fields), and "
            "(3) immediately stop and return valid AgentFinalDecision JSON with "
            "status='needs_review'. Do not call additional tools unless required."
        )
        async with session.begin():
            task_row, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.monthly_close,
                    message=live_msg,
                    document_ids=[doc_id],
                    target_period="2026-11",
                    idempotency_key="isolated-live-gemini-wf-2",
                ),
            )
        task_id = task_row.id

        agent_client = GeminiAgentModelClient(
            cfg,
            client_factory=_spied_client_factory,
            timeout_seconds=LIVE_TIMEOUT_SECONDS,
            max_retries=0,
        )
        with use_bookkeeping_tool_deps(storage_client=storage, settings=cfg):
            outcome = await execute_task(
                task_id=task_id,
                organization_id=ORG_A,
                user_id=CLIENT_A,
                task_type=TaskType.monthly_close,
                message=live_msg,
                document_ids=[doc_id],
                session_factory=factory,
                settings=cfg,
                storage_client=storage,
                model_client=agent_client,
                extractor=_deterministic_fake_extractor(cfg),
                event_sink=InMemoryRuntimeEventSink(),
            )
    finally:
        if task_id is not None:
            safety_state = await _collect_sqlite_safety_state(session, task_id=task_id)
            print(
                "\nLIVE_GEMINI_WORKFLOW_TELEMETRY="
                + json.dumps(
                    {
                        "request_count": len(sdk_turns),
                        "outcome_status": outcome.status.value if outcome else None,
                        "outcome_error_code": outcome.error_code if outcome else None,
                        "outcome_error_message": outcome.error_message if outcome else None,
                        "sdk_turns": sdk_turns,
                        "sqlite_safety_state": safety_state,
                    },
                    default=str,
                )
            )
        await session.close()

    assert outcome is not None
    assert safety_state is not None
    assert safety_state["journal_entry_count"] == 0
    assert safety_state["posted_invoice_count"] == 0
    assert safety_state["posted_expense_count"] == 0
    assert safety_state["financial_period_status"] == "open"
    assert safety_state["simulated_action_count"] == 0

    assert outcome.status == TaskStatus.waiting_approval
    assert outcome.paused_for_review is True
    assert safety_state["review_count"] >= 1
    assert 1 <= len(sdk_turns) <= MAX_LIVE_GEMINI_REQUESTS
    assert all(t["model"] == "gemini-4-hydrogen" for t in sdk_turns)

    # Verify multi-turn tool-call/response ID correlation and thought_signature forwarding
    for idx, turn in enumerate(sdk_turns[:-1]):
        if turn["resp_fc_ids"]:
            nxt = sdk_turns[idx + 1]
            for fc_id, sig_len in zip(
                turn["resp_fc_ids"], turn["resp_thought_sig_lens"], strict=True
            ):
                assert fc_id in nxt["fc_ids_sent"]
                assert fc_id in nxt["fr_ids_sent"]
                if sig_len > 0:
                    pos = nxt["fc_ids_sent"].index(fc_id)
                    assert nxt["thought_sig_lens_sent"][pos] == sig_len

    bk_run = safety_state["bk_prep_run"]
    assert bk_run is not None
    assert bk_run["llm_mode"] == "real"
    assert bk_run["model_id"] == "gemini-4-hydrogen"
