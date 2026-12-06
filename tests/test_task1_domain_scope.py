"""Task 1 regression tests: restrict RELAY platform strictly to Bookkeeping & Tax Filing."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.agents.framework.registry import discover_agents
from backend.agents.supervisor.planner import build_execution_plan
from backend.api.stubs.fixtures import create_or_get_stub_task, reset_stub_store
from backend.auth.dependencies import (
    DEV_CLIENT_USER_ID,
    DEV_ORGANIZATION_ID,
    AuthContext,
    get_current_user,
)
from backend.core.config import Settings
from backend.core.errors import BadRequestError
from backend.db.documents import clients_table, user_profiles_table
from backend.db.runtime.tables import (
    audit_events_table,
    task_events_table,
    tasks_table,
    utcnow,
)
from backend.db.runtime.tasks import claim_next_task as real_claim_next_task
from backend.db.runtime.tasks import create_or_get_task
from backend.db.session import get_db_session
from backend.main import create_app
from backend.schemas.shared.enums import (
    SUPPORTED_DOCUMENT_KINDS,
    SUPPORTED_TASK_TYPES,
    DocumentKind,
    Role,
    TaskStatus,
    TaskType,
)
from backend.schemas.shared.tasks import TaskCreate
from backend.tools.framework.registry import discover_tools
from backend.workers.polling_worker import WorkerConfig, run_worker_once
from backend.workflows.execute_task import execute_task
from tests.helpers.fake_pg_session import (
    MIGRATIONS_DIR,
    SqliteAsyncSession,
    _convert_ddl_for_sqlite,
)

UNSUPPORTED_TASK_TYPES = (
    "compliance_check",
    "insurance_claim",
    "hiring_shortlist",
    "support_chat",
    "arbitrary_domain",
)


def _dev_settings() -> Settings:
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DATABASE_URL=None,
        SUPABASE_URL="",
        SUPABASE_SECRET_KEY=None,
        _env_file=None,
    )


def _http_client(session: SqliteAsyncSession, *, role: Role = Role.client) -> TestClient:
    app = create_app(_dev_settings())

    async def _override_session() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    async def _override_user() -> AuthContext:
        return AuthContext(
            user_id=DEV_CLIENT_USER_ID,
            organization_id=DEV_ORGANIZATION_ID,
            role=role,
        )

    app.dependency_overrides[get_db_session] = _override_session
    app.dependency_overrides[get_current_user] = _override_user
    return TestClient(app)


async def _seed_org(session: SqliteAsyncSession) -> None:
    for tax_mig in (
        "20261203090000_sanjeet_tax_gst_compliance.sql",
        "20261203100000_sanjeet_tax_gst_hardening.sql",
    ):
        session.conn.executescript(
            _convert_ddl_for_sqlite((MIGRATIONS_DIR / tax_mig).read_text(encoding="utf-8"))
        )
    now = utcnow()
    async with session.begin():
        await session.execute(
            sa.insert(clients_table).values(
                id=DEV_ORGANIZATION_ID,
                name="Scope Test Business Pvt Ltd",
                gstin="29AABCS1429B1ZS",
                state_code="29",
                business_type="pvt_ltd",
                filing_frequency="monthly",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        await session.execute(
            sa.insert(user_profiles_table).values(
                id=DEV_CLIENT_USER_ID,
                organization_id=DEV_ORGANIZATION_ID,
                role=Role.client.value,
                display_name="Scope Client",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )


def test_supported_enums_cover_only_bookkeeping_and_tax() -> None:
    assert {t.value for t in SUPPORTED_TASK_TYPES} == {"monthly_close", "gst_return_prep"}
    assert {k.value for k in SUPPORTED_DOCUMENT_KINDS} == {
        "invoice",
        "bank_statement",
        "other",
    }

    agents = {spec.name for spec in discover_agents().list_agents()}
    assert agents == {"bookkeeping", "email", "supervisor", "tax", "verifier"}

    tool_domains = {spec.domain for spec in discover_tools().list_tools()}
    assert tool_domains == {"bookkeeping", "email", "tax"}


@pytest.mark.parametrize("supported_type", ["monthly_close", "gst_return_prep"])
def test_task_create_accepts_only_supported_domains(supported_type: str) -> None:
    model = TaskCreate(type=supported_type, idempotency_key=f"ok-{supported_type}")  # type: ignore[arg-type]
    assert model.type.value == supported_type


@pytest.mark.parametrize("unsupported_type", UNSUPPORTED_TASK_TYPES)
def test_task_create_and_stub_repository_reject_unsupported_domains(
    unsupported_type: str,
) -> None:
    with pytest.raises(ValidationError):
        TaskCreate(type=unsupported_type, idempotency_key="bad-1")  # type: ignore[arg-type]

    reset_stub_store()
    forged = TaskCreate.model_construct(
        type=unsupported_type,
        message="forged",
        document_ids=[],
        idempotency_key=f"forged-{unsupported_type}",
    )
    with pytest.raises(BadRequestError):
        create_or_get_stub_task(organization_id=DEV_ORGANIZATION_ID, payload=forged)


@pytest.mark.parametrize(
    ("task_type", "expected_supported", "expected_domain"),
    [
        (TaskType.monthly_close, True, "bookkeeping"),
        (TaskType.gst_return_prep, True, "tax"),
        (TaskType.compliance_check, False, "compliance_check"),
        (TaskType.insurance_claim, False, "insurance_claim"),
        (TaskType.hiring_shortlist, False, "hiring_shortlist"),
        (TaskType.support_chat, False, "support_chat"),
    ],
)
def test_supervisor_routing_allows_only_bookkeeping_and_tax(
    task_type: TaskType,
    expected_supported: bool,
    expected_domain: str,
) -> None:
    plan = build_execution_plan(
        task_type=task_type,
        message="Test routing for 2026-11",
        document_ids=[],
        documents_meta=[],
        target_period="2026-11",
    )
    assert plan.supported is expected_supported
    assert plan.target_domain == expected_domain
    if expected_supported:
        assert len(plan.steps) > 0
        assert plan.rejection_reason is None
    else:
        assert plan.steps == []
        assert plan.rejection_reason is not None
        assert "Bookkeeping" in plan.rejection_reason
        assert "Tax Filing" in plan.rejection_reason


@pytest.mark.asyncio
async def test_api_enforces_domain_scope_on_tasks_and_documents() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_org(session)
        http = _http_client(session)

        # Supported task types succeed (202 Accepted)
        for ok_type in ("monthly_close", "gst_return_prep"):
            resp = http.post(
                "/api/v1/tasks",
                json={
                    "type": ok_type,
                    "message": "Run 2026-11",
                    "document_ids": [],
                    "idempotency_key": f"api-ok-{ok_type}",
                },
            )
            assert resp.status_code == 202, resp.text
            assert resp.json()["type"] == ok_type

        # Unsupported task types are rejected server-side at POST and GET filter
        for bad_type in UNSUPPORTED_TASK_TYPES:
            resp = http.post(
                "/api/v1/tasks",
                json={
                    "type": bad_type,
                    "message": "Run unsupported",
                    "document_ids": [],
                    "idempotency_key": f"api-bad-{bad_type}",
                },
            )
            assert resp.status_code == 422, f"{bad_type}: {resp.text}"

            list_resp = http.get("/api/v1/tasks", params={"type": bad_type})
            assert list_resp.status_code == 422

        # Direct repository call with constructed payload is also rejected server-side
        forged = TaskCreate.model_construct(
            type="insurance_claim",
            message="Bypass attempt",
            document_ids=[],
            idempotency_key="repo-forged-1",
        )
        async with session.begin():
            with pytest.raises(BadRequestError):
                await create_or_get_task(
                    session,
                    organization_id=DEV_ORGANIZATION_ID,
                    created_by=DEV_CLIENT_USER_ID,
                    actor_role=Role.client,
                    payload=forged,
                )

        # Document upload rejects unrelated document kinds ('policy', 'resume')
        for bad_kind in ("policy", "resume"):
            doc_resp = http.post(
                "/api/v1/documents",
                data={"kind": bad_kind},
                files={"file": ("doc.pdf", b"%PDF-1.4\n%%EOF\n", "application/pdf")},
            )
            assert doc_resp.status_code == 422, f"{bad_kind}: {doc_resp.text}"

        # Bookkeeping & Tax routes remain mounted and reachable
        assert http.get("/api/v1/bookkeeping/periods").status_code == 200
        assert http.get("/api/v1/tax/gst/periods").status_code == 200
        assert http.get("/api/v1/reviews").status_code == 200
        assert http.get("/api/v1/documents").status_code == 200
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "legacy_type",
    ["compliance_check", "insurance_claim", "hiring_shortlist", "support_chat"],
)
async def test_worker_safely_rejects_unsupported_db_task_without_running_workflow(
    legacy_type: str,
) -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_org(session)
        task_id = uuid4()
        now = utcnow()
        async with session.begin():
            await session.execute(
                sa.insert(tasks_table).values(
                    id=task_id,
                    organization_id=DEV_ORGANIZATION_ID,
                    created_by=DEV_CLIENT_USER_ID,
                    type=legacy_type,
                    status=TaskStatus.queued.value,
                    message="Legacy task row",
                    document_ids=[],
                    idempotency_key=f"legacy-{task_id}",
                    request_fingerprint=f"fp-{task_id}",
                    target_period=None,
                    plan=None,
                    summary_output=None,
                    error_code=None,
                    error_message=None,
                    attempt_count=0,
                    max_attempts=3,
                    next_run_at=now,
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    lease_fencing_token=0,
                    cancel_requested=False,
                    cancelled_by=None,
                    cancelled_at=None,
                    started_at=None,
                    completed_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )

        @asynccontextmanager
        async def _factory() -> AsyncIterator[SqliteAsyncSession]:
            yield session

        with patch("backend.workers.polling_worker.execute_task") as mock_execute_task:
            did_work = await run_worker_once(
                _factory,
                config=WorkerConfig(worker_id="scope-worker-1"),
                settings=_dev_settings(),
                run_maintenance=False,
            )
        assert did_work is True
        mock_execute_task.assert_not_called()

        row = (
            (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == task_id)))
            .mappings()
            .one()
        )
        assert row["status"] == TaskStatus.failed.value
        assert row["error_code"] == "UNSUPPORTED_WORKFLOW_DOMAIN"
        assert row["locked_by"] is None
        assert row["lease_expires_at"] is None
        assert row["completed_at"] is not None

        events = (
            (
                await session.execute(
                    sa.select(task_events_table).where(task_events_table.c.task_id == task_id)
                )
            )
            .mappings()
            .all()
        )
        assert any(e["event_subtype"] == "task.failed" for e in events)

        audits = (
            (
                await session.execute(
                    sa.select(audit_events_table).where(audit_events_table.c.task_id == task_id)
                )
            )
            .mappings()
            .all()
        )
        assert (
            len([a for a in audits if a["event_type"] == "worker.unsupported_task_rejected"]) == 1
        )

        # Second poll must NOT reclaim or fail the task again (no infinite loop)
        with patch("backend.workers.polling_worker.execute_task") as mock_execute_again:
            did_work_second = await run_worker_once(
                _factory,
                config=WorkerConfig(worker_id="scope-worker-1"),
                settings=_dev_settings(),
                run_maintenance=True,
            )
        assert did_work_second is False
        mock_execute_again.assert_not_called()

        events_after = (
            (
                await session.execute(
                    sa.select(task_events_table).where(task_events_table.c.task_id == task_id)
                )
            )
            .mappings()
            .all()
        )
        assert len([e for e in events_after if e["event_subtype"] == "task.failed"]) == 1
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_worker_reclaims_expired_legacy_running_task_once_and_terminates() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_org(session)
        task_id = uuid4()
        past = utcnow() - timedelta(minutes=10)
        async with session.begin():
            await session.execute(
                sa.insert(tasks_table).values(
                    id=task_id,
                    organization_id=DEV_ORGANIZATION_ID,
                    created_by=DEV_CLIENT_USER_ID,
                    type="compliance_check",
                    status=TaskStatus.running.value,
                    message="Expired legacy task",
                    document_ids=[],
                    idempotency_key=f"expired-{task_id}",
                    request_fingerprint=f"fp-expired-{task_id}",
                    target_period=None,
                    plan=None,
                    summary_output=None,
                    error_code=None,
                    error_message=None,
                    attempt_count=1,
                    max_attempts=3,
                    next_run_at=past,
                    locked_by="dead-worker",
                    locked_at=past,
                    lease_expires_at=past,
                    lease_fencing_token=1,
                    cancel_requested=False,
                    cancelled_by=None,
                    cancelled_at=None,
                    started_at=past,
                    completed_at=None,
                    created_at=past,
                    updated_at=past,
                )
            )

        @asynccontextmanager
        async def _factory() -> AsyncIterator[SqliteAsyncSession]:
            yield session

        with patch("backend.workers.polling_worker.execute_task") as mock_exec:
            assert (
                await run_worker_once(
                    _factory,
                    config=WorkerConfig(worker_id="scope-worker-reclaim"),
                    settings=_dev_settings(),
                    run_maintenance=True,
                )
                is True
            )
            mock_exec.assert_not_called()
            assert (
                await run_worker_once(
                    _factory,
                    config=WorkerConfig(worker_id="scope-worker-reclaim"),
                    settings=_dev_settings(),
                    run_maintenance=True,
                )
                is False
            )

        row = (
            (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == task_id)))
            .mappings()
            .one()
        )
        assert row["status"] == TaskStatus.failed.value
        assert row["error_code"] == "UNSUPPORTED_WORKFLOW_DOMAIN"
        assert row["locked_by"] is None
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_worker_safely_rejects_unknown_string_task_type_if_claimed() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_org(session)
        task_id = uuid4()
        now = utcnow()
        async with session.begin():
            await session.execute(
                sa.insert(tasks_table).values(
                    id=task_id,
                    organization_id=DEV_ORGANIZATION_ID,
                    created_by=DEV_CLIENT_USER_ID,
                    type="compliance_check",
                    status=TaskStatus.queued.value,
                    message="Unknown type simulation",
                    document_ids=[],
                    idempotency_key=f"unknown-{task_id}",
                    request_fingerprint=f"fp-unknown-{task_id}",
                    target_period=None,
                    plan=None,
                    summary_output=None,
                    error_code=None,
                    error_message=None,
                    attempt_count=0,
                    max_attempts=3,
                    next_run_at=now,
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    lease_fencing_token=0,
                    cancel_requested=False,
                    cancelled_by=None,
                    cancelled_at=None,
                    started_at=None,
                    completed_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )

        @asynccontextmanager
        async def _factory() -> AsyncIterator[SqliteAsyncSession]:
            yield session

        async def _fake_claim(
            claim_session: object,
            *,
            worker_id: str,
            lease_seconds: float,
        ) -> dict[str, object] | None:
            claimed = await real_claim_next_task(
                claim_session,  # type: ignore[arg-type]
                worker_id=worker_id,
                lease_seconds=lease_seconds,
            )
            if claimed is None:
                return None
            out = dict(claimed)
            out["type"] = "payroll_unknown"
            return out

        with (
            patch("backend.workers.polling_worker.claim_next_task", side_effect=_fake_claim),
            patch("backend.workers.polling_worker.execute_task") as mock_execute_task,
        ):
            did_work = await run_worker_once(
                _factory,
                config=WorkerConfig(worker_id="scope-worker-unknown"),
                settings=_dev_settings(),
                run_maintenance=False,
            )
        assert did_work is True
        mock_execute_task.assert_not_called()

        row = (
            (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == task_id)))
            .mappings()
            .one()
        )
        assert row["status"] == TaskStatus.failed.value
        assert row["error_code"] == "UNSUPPORTED_WORKFLOW_DOMAIN"
        assert "payroll_unknown" in str(row["error_message"])
    finally:
        await session.close()


def test_supported_document_kind_subset() -> None:
    assert DocumentKind.policy not in SUPPORTED_DOCUMENT_KINDS
    assert DocumentKind.resume not in SUPPORTED_DOCUMENT_KINDS


@pytest.mark.asyncio
async def test_execute_task_direct_rejects_unsupported_type_with_audit() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        await _seed_org(session)
        task_id = uuid4()
        now = utcnow()
        async with session.begin():
            await session.execute(
                sa.insert(tasks_table).values(
                    id=task_id,
                    organization_id=DEV_ORGANIZATION_ID,
                    created_by=DEV_CLIENT_USER_ID,
                    type="support_chat",
                    status=TaskStatus.queued.value,
                    message="Direct workflow invocation",
                    document_ids=[],
                    idempotency_key=f"direct-{task_id}",
                    request_fingerprint=f"fp-direct-{task_id}",
                    target_period=None,
                    plan=None,
                    summary_output=None,
                    error_code=None,
                    error_message=None,
                    attempt_count=0,
                    max_attempts=3,
                    next_run_at=now,
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    lease_fencing_token=0,
                    cancel_requested=False,
                    cancelled_by=None,
                    cancelled_at=None,
                    started_at=None,
                    completed_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )

        @asynccontextmanager
        async def _factory() -> AsyncIterator[SqliteAsyncSession]:
            yield session

        outcome = await execute_task(
            task_id=task_id,
            organization_id=DEV_ORGANIZATION_ID,
            user_id=DEV_CLIENT_USER_ID,
            task_type="payroll_unknown",
            message="Direct workflow invocation",
            document_ids=[],
            session_factory=_factory,
            settings=_dev_settings(),
        )
        assert outcome.status == TaskStatus.failed
        assert outcome.error_code == "UNSUPPORTED_WORKFLOW_DOMAIN"

        audits = (
            (
                await session.execute(
                    sa.select(audit_events_table).where(audit_events_table.c.task_id == task_id)
                )
            )
            .mappings()
            .all()
        )
        assert any(a["event_type"] == "workflow.unsupported_task_rejected" for a in audits)
    finally:
        await session.close()
