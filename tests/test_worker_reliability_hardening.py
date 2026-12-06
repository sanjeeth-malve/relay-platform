"""Tests for worker reliability hardening: modes, graceful shutdown, leases, and recovery."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa

from backend.core.config import Settings
from backend.core.errors import BadGatewayError
from backend.db.email_outbox import email_outbox_table, enqueue_email_outbox
from backend.db.runtime.tables import tasks_table, utcnow
from backend.db.runtime.tasks import (
    StaleTaskLeaseError,
    cancel_task,
    claim_next_task,
    create_or_get_task,
    get_task_row,
    reconcile_expired_task_leases,
    release_task_lease_on_shutdown,
)
from backend.integrations.email_provider import (
    EmailDeliveryOutcome,
    EmailMessage,
    EmailSendResult,
)
from backend.schemas.email import EmailOutboxCreate
from backend.schemas.shared.enums import Role, TaskStatus, TaskType
from backend.schemas.shared.tasks import TaskCreate
from backend.workers.__main__ import run_worker_process, validate_worker_startup_settings
from backend.workers.polling_worker import WorkerConfig, run_worker_once
from scripts.migrate import DEFAULT_MIGRATIONS_DIR
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite


def _build_runtime_and_email_session() -> tuple[SqliteAsyncSession, object]:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    for mig in (
        "20261206000000_sanjeet_reviewer_invitations.sql",
        "20261206010000_sanjeet_email_outbox.sql",
    ):
        sql_text = (DEFAULT_MIGRATIONS_DIR / mig).read_text(encoding="utf-8")
        session.conn.executescript(_convert_ddl_for_sqlite(sql_text))

    @asynccontextmanager
    async def _factory() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    return session, _factory


def _seed_org_and_user(session: SqliteAsyncSession):
    org_id = uuid4()
    user_id = uuid4()
    now = datetime.now(UTC).isoformat()
    session.conn.execute(
        "INSERT INTO clients "
        "(id, name, gstin, state_code, business_type, filing_frequency, "
        "is_active, created_at, updated_at) VALUES (?, ?, ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?)",
        (str(org_id), f"Org {org_id.hex[:6]}", f"29ABCDE{org_id.hex[:5].upper()}1Z5", now, now),
    )
    session.conn.execute(
        "INSERT INTO user_profiles "
        "(id, organization_id, role, display_name, email, is_active, created_at, updated_at) "
        "VALUES (?, ?, 'client', 'Owner', ?, 1, ?, ?)",
        (str(user_id), str(org_id), f"owner-{user_id.hex[:6]}@example.com", now, now),
    )
    return org_id, user_id


class _FakeEmailProvider:
    provider_name = "mock"

    def __init__(self, *, stop_after_first: asyncio.Event | None = None) -> None:
        self.sent: list[EmailMessage] = []
        self._stop_after_first = stop_after_first

    async def send(
        self, message: EmailMessage, *, timeout_seconds: float = 10.0
    ) -> EmailSendResult:
        _ = timeout_seconds
        self.sent.append(message)
        if self._stop_after_first is not None:
            self._stop_after_first.set()
        return EmailSendResult(
            outcome=EmailDeliveryOutcome.sent,
            provider_name=self.provider_name,
            provider_message_id=f"msg_{len(self.sent)}",
            http_status=200,
        )


def _dev_settings() -> Settings:
    return Settings(AUTH_MODE="dev", LLM_MODE="fake", EMAIL_PROVIDER="mock")


@pytest.mark.asyncio
async def test_worker_modes_email_only_and_tasks_only() -> None:
    session, factory = _build_runtime_and_email_session()
    settings = _dev_settings()
    org_id, user_id = _seed_org_and_user(session)
    async with factory() as s, s.begin():
        await enqueue_email_outbox(
            s,
            EmailOutboxCreate(
                organization_id=org_id,
                email_type="reviewer_invitation",
                recipient_email="rev@example.com",
                template_id="organization_notification",
                template_version="v1",
                template_vars={"organization_name": "Org", "title": "Notice", "message": "Hello"},
                idempotency_key="k1",
            ),
        )
        task_row, _ = await create_or_get_task(
            s,
            organization_id=org_id,
            created_by=user_id,
            actor_role=Role.client,
            payload=TaskCreate(
                type=TaskType.monthly_close,
                period="2026-11",
                idempotency_key="task-1",
            ),
        )

    provider = _FakeEmailProvider()
    did_email = await run_worker_once(
        factory,
        config=WorkerConfig(worker_id="w-email", mode="email"),
        settings=settings,
        email_provider=provider,
    )
    assert did_email is True
    assert len(provider.sent) == 1
    async with factory() as s:
        t_after_email = await get_task_row(s, organization_id=org_id, task_id=task_row.id)
        assert t_after_email is not None
        assert t_after_email["status"] == TaskStatus.queued.value

    async with factory() as s, s.begin():
        await enqueue_email_outbox(
            s,
            EmailOutboxCreate(
                organization_id=org_id,
                email_type="reviewer_invitation",
                recipient_email="rev2@example.com",
                template_id="organization_notification",
                template_version="v1",
                template_vars={"organization_name": "Org", "title": "Notice", "message": "Hello"},
                idempotency_key="k2",
            ),
        )
    provider2 = _FakeEmailProvider()
    did_task = await run_worker_once(
        factory,
        config=WorkerConfig(worker_id="w-tasks", mode="tasks"),
        settings=settings,
        email_provider=provider2,
    )
    assert did_task is True
    assert len(provider2.sent) == 0
    async with factory() as s:
        t_after_task = await get_task_row(s, organization_id=org_id, task_id=task_row.id)
        assert t_after_task is not None
        assert t_after_task["status"] != TaskStatus.queued.value


@pytest.mark.asyncio
async def test_graceful_shutdown_during_email_batch_stops_cleanly() -> None:
    session, factory = _build_runtime_and_email_session()
    settings = _dev_settings()
    org_id, _ = _seed_org_and_user(session)
    async with factory() as s, s.begin():
        for idx in range(2):
            await enqueue_email_outbox(
                s,
                EmailOutboxCreate(
                    organization_id=org_id,
                    email_type="reviewer_invitation",
                    recipient_email=f"r{idx}@example.com",
                    template_id="organization_notification",
                    template_version="v1",
                    template_vars={
                        "organization_name": "Org",
                        "title": "Notice",
                        "message": "Hello",
                    },
                    idempotency_key=f"shut-{idx}",
                ),
            )
    stop_event = asyncio.Event()
    provider = _FakeEmailProvider(stop_after_first=stop_event)
    did_work = await run_worker_once(
        factory,
        config=WorkerConfig(worker_id="w-shut", mode="email"),
        settings=settings,
        email_provider=provider,
        stop_event=stop_event,
    )
    assert did_work is True
    assert len(provider.sent) == 1
    async with factory() as s:
        rows = (await s.execute(sa.select(email_outbox_table))).mappings().all()
        statuses = sorted(r["status"] for r in rows)
        assert statuses == ["processing", "sent"]


@pytest.mark.asyncio
async def test_graceful_shutdown_during_task_requeues_without_burning_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, factory = _build_runtime_and_email_session()
    settings = _dev_settings()
    org_id, user_id = _seed_org_and_user(session)
    async with factory() as s, s.begin():
        task_row, _ = await create_or_get_task(
            s,
            organization_id=org_id,
            created_by=user_id,
            actor_role=Role.client,
            payload=TaskCreate(
                type=TaskType.monthly_close,
                period="2026-11",
                idempotency_key="shut-task-1",
            ),
        )

    stop_event = asyncio.Event()

    async def _slow_execute_task(*args, **kwargs):
        _ = args, kwargs
        stop_event.set()
        await asyncio.sleep(5)

    monkeypatch.setattr("backend.workers.polling_worker.execute_task", _slow_execute_task)
    did_work = await run_worker_once(
        factory,
        config=WorkerConfig(worker_id="w-1", mode="tasks", heartbeat_interval_seconds=0.05),
        settings=settings,
        stop_event=stop_event,
    )
    assert did_work is True
    async with factory() as s:
        t = await get_task_row(s, organization_id=org_id, task_id=task_row.id)
        assert t is not None
        assert t["status"] == TaskStatus.queued.value
        assert t["locked_by"] is None
        assert t["lease_expires_at"] is None
        assert t["attempt_count"] == 0
        assert t["interruption_count"] == 1
        assert bool(t["cancel_requested"]) is False


@pytest.mark.asyncio
async def test_concurrent_user_cancellation_preserved_on_worker_shutdown() -> None:
    session, factory = _build_runtime_and_email_session()
    org_id, user_id = _seed_org_and_user(session)
    async with factory() as s, s.begin():
        task_row, _ = await create_or_get_task(
            s,
            organization_id=org_id,
            created_by=user_id,
            actor_role=Role.client,
            payload=TaskCreate(
                type=TaskType.monthly_close,
                period="2026-11",
                idempotency_key="cancel-race-1",
            ),
        )
    async with factory() as s, s.begin():
        claimed = await claim_next_task(s, worker_id="w-1", lease_seconds=120.0)
        assert claimed is not None
        token = int(claimed["lease_fencing_token"])

    async with factory() as s, s.begin():
        await cancel_task(
            s,
            organization_id=org_id,
            task_id=task_row.id,
            actor_user_id=user_id,
            actor_role=Role.client,
        )

    async with factory() as s, s.begin():
        outcome = await release_task_lease_on_shutdown(
            s,
            organization_id=org_id,
            task_id=task_row.id,
            expected_worker_id="w-1",
            expected_fencing_token=token,
        )
        assert outcome == "cancelled"

    async with factory() as s:
        t = await get_task_row(s, organization_id=org_id, task_id=task_row.id)
        assert t is not None
        assert t["status"] == TaskStatus.cancelled.value
        assert bool(t["cancel_requested"]) is True
        assert t["locked_by"] is None

        with pytest.raises(StaleTaskLeaseError):
            await release_task_lease_on_shutdown(
                s,
                organization_id=org_id,
                task_id=task_row.id,
                expected_worker_id="w-1",
                expected_fencing_token=token,
            )


@pytest.mark.asyncio
async def test_expired_lease_reclamation_vs_genuine_failures_and_interruption_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, factory = _build_runtime_and_email_session()
    settings = _dev_settings()
    org_id, user_id = _seed_org_and_user(session)
    async with factory() as s, s.begin():
        t1, _ = await create_or_get_task(
            s,
            organization_id=org_id,
            created_by=user_id,
            actor_role=Role.client,
            payload=TaskCreate(
                type=TaskType.monthly_close,
                period="2026-11",
                idempotency_key="exp-1",
            ),
        )

    now = utcnow()
    async with factory() as s, s.begin():
        claimed = await claim_next_task(s, worker_id="w-dead", lease_seconds=1.0, now=now)
        assert claimed is not None
        assert claimed["attempt_count"] == 1
        assert claimed["interruption_count"] == 0

    later = now + timedelta(seconds=10)
    async with factory() as s, s.begin():
        reclaimed = await claim_next_task(s, worker_id="w-2", lease_seconds=60.0, now=later)
        assert reclaimed is not None
        assert reclaimed["attempt_count"] == 1
        assert reclaimed["interruption_count"] == 1

    async def _fail_transient(*args, **kwargs):
        _ = args, kwargs
        raise BadGatewayError("upstream down")

    monkeypatch.setattr("backend.workers.polling_worker.execute_task", _fail_transient)
    async with factory() as s, s.begin():
        await s.execute(
            sa.update(tasks_table)
            .where(tasks_table.c.id == t1.id)
            .values(
                status=TaskStatus.queued.value,
                locked_by=None,
                lease_expires_at=None,
                next_run_at=now,
            )
        )
    await run_worker_once(
        factory,
        config=WorkerConfig(worker_id="w-3", mode="tasks", retry_base_seconds=0.01),
        settings=settings,
    )
    async with factory() as s:
        row = await get_task_row(s, organization_id=org_id, task_id=t1.id)
        assert row is not None
        assert row["attempt_count"] == 2
        assert row["interruption_count"] == 1
        assert row["status"] == TaskStatus.queued.value

    async with factory() as s, s.begin():
        await s.execute(
            sa.update(tasks_table)
            .where(tasks_table.c.id == t1.id)
            .values(
                status=TaskStatus.running.value,
                locked_by="w-dead",
                lease_expires_at=later - timedelta(seconds=5),
                interruption_count=5,
            )
        )
        reconciled = await reconcile_expired_task_leases(s, now=later)
        assert reconciled == 1
    async with factory() as s:
        row_final = await get_task_row(s, organization_id=org_id, task_id=t1.id)
        assert row_final is not None
        assert row_final["status"] == TaskStatus.failed.value
        assert row_final["error_code"] == "WORKER_INTERRUPTION_LIMIT_EXCEEDED"


@pytest.mark.asyncio
async def test_multi_tenant_concurrent_workers_and_cli_validation() -> None:
    session, factory = _build_runtime_and_email_session()
    settings = _dev_settings()
    org_a, user_a = _seed_org_and_user(session)
    org_b, user_b = _seed_org_and_user(session)
    async with factory() as s, s.begin():
        ta, _ = await create_or_get_task(
            s,
            organization_id=org_a,
            created_by=user_a,
            actor_role=Role.client,
            payload=TaskCreate(
                type=TaskType.monthly_close, period="2026-11", idempotency_key="mt-a"
            ),
        )
        tb, _ = await create_or_get_task(
            s,
            organization_id=org_b,
            created_by=user_b,
            actor_role=Role.client,
            payload=TaskCreate(
                type=TaskType.monthly_close, period="2026-11", idempotency_key="mt-b"
            ),
        )

    async with factory() as s1, s1.begin():
        ca = await claim_next_task(s1, worker_id="w-a")
        assert ca is not None
    async with factory() as s2, s2.begin():
        cb = await claim_next_task(s2, worker_id="w-b")
        assert cb is not None
    assert {ca["id"], cb["id"]} == {ta.id, tb.id}
    assert ca["organization_id"] != cb["organization_id"]

    prod_email_settings = Settings(
        AUTH_MODE="prod",
        LLM_MODE="gemini",
        DB_SCHEMA="relay_prod",
        DATABASE_URL="postgresql+asyncpg://u:p@db.example.com:5432/postgres?sslmode=require",
        EMAIL_PROVIDER="resend",
        _env_file=None,
    )
    assert validate_worker_startup_settings(prod_email_settings, mode="email") == []
    assert validate_worker_startup_settings(prod_email_settings, mode="tasks") != []
    assert (
        await run_worker_process(settings, once=True, mode="email", max_runtime_seconds=-1.0) == 1
    )
