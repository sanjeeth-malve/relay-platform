"""Tests for organization-scoped worker claiming, lease isolation, and config validation."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

import backend.workers.__main__ as worker_cli
import backend.workers.polling_worker as polling_worker
from backend.core.config import Settings
from backend.db.runtime.tables import review_items_table, task_events_table, tasks_table
from backend.db.runtime.tasks import claim_next_task, reconcile_expired_task_leases
from backend.workers.__main__ import run_worker_process
from backend.workers.polling_worker import (
    WorkerConfig,
    resolve_worker_organization_scope,
    run_worker_loop,
    run_worker_once,
)
from tests.helpers.fake_pg_session import SqliteAsyncSession

ORG_RELAY_DEMO = UUID("b1374282-bc9a-46e0-a223-b8950a889a26")
ORG_VECTORS = UUID("22222222-0000-4000-8000-000000000002")
USER_DEMO = UUID("11111111-0000-4000-8000-000000000011")
USER_VECTORS = UUID("22222222-0000-4000-8000-000000000022")


def _seed_two_orgs() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    now = datetime.now(UTC).isoformat()
    for org_id, name, gstin, state_code in (
        (ORG_RELAY_DEMO, "Relay Demo", "29AABCR1234D1Z5", "29"),
        (ORG_VECTORS, "Vectors Pvt Ltd", "27AABCV5678B1Z2", "27"),
    ):
        session.conn.execute(
            "INSERT INTO clients "
            "(id, name, gstin, state_code, business_type, filing_frequency, "
            "is_active, created_at, updated_at) VALUES (?, ?, ?, ?, 'pvt_ltd', 'monthly', 1, ?, ?)",
            (str(org_id), name, gstin, state_code, now, now),
        )
    for user_id, org_id, name, email in (
        (USER_DEMO, ORG_RELAY_DEMO, "Demo Owner", "owner@relaydemo.in"),
        (USER_VECTORS, ORG_VECTORS, "Vectors Owner", "owner@vectors.in"),
    ):
        session.conn.execute(
            "INSERT INTO user_profiles "
            "(id, organization_id, role, display_name, email, is_active, created_at, updated_at) "
            "VALUES (?, ?, 'client', ?, ?, 1, ?, ?)",
            (str(user_id), str(org_id), name, email, now, now),
        )
    session.conn.commit()
    return session


def _session_factory(session: SqliteAsyncSession):
    @asynccontextmanager
    async def _factory() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    return _factory


async def _insert_task(
    session: SqliteAsyncSession,
    *,
    task_id: UUID,
    org_id: UUID,
    user_id: UUID,
    status: str = "queued",
    created_at: datetime,
    attempt_count: int = 0,
    max_attempts: int = 3,
    locked_by: str | None = None,
    lease_expires_at: datetime | None = None,
    lease_fencing_token: int = 0,
) -> None:
    await session.execute(
        sa.insert(tasks_table).values(
            id=task_id,
            organization_id=org_id,
            created_by=user_id,
            type="monthly_close",
            status=status,
            message=f"Task for {org_id}",
            document_ids=[],
            idempotency_key=f"idem-{task_id}",
            request_fingerprint="a" * 64,
            attempt_count=attempt_count,
            max_attempts=max_attempts,
            next_run_at=created_at,
            locked_by=locked_by,
            lease_expires_at=lease_expires_at,
            lease_fencing_token=lease_fencing_token,
            created_at=created_at,
            updated_at=created_at,
        )
    )
    await session.commit()


def test_worker_org_scope_validation_and_conflict_rejection() -> None:
    unset = Settings(WORKER_ORGANIZATION_ID="", _env_file=None)
    assert unset.WORKER_ORGANIZATION_ID is None

    valid = Settings(WORKER_ORGANIZATION_ID=str(ORG_RELAY_DEMO), _env_file=None)
    assert valid.WORKER_ORGANIZATION_ID == ORG_RELAY_DEMO

    for bad_val in ("Relay Demo", "*", "all", "12345"):
        with pytest.raises(ValidationError):
            Settings(WORKER_ORGANIZATION_ID=bad_val, _env_file=None)

    with pytest.raises(ValueError, match="valid UUID"):
        WorkerConfig(organization_id="not-a-uuid")  # type: ignore[arg-type]

    conflict_cfg = WorkerConfig(organization_id=ORG_RELAY_DEMO)
    conflict_settings = Settings(WORKER_ORGANIZATION_ID=str(ORG_VECTORS), _env_file=None)
    with pytest.raises(ValueError, match="Ambiguous worker organization scope"):
        resolve_worker_organization_scope(conflict_cfg, conflict_settings)


async def test_run_worker_process_rejects_conflicting_cli_org_scope() -> None:
    cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA="relay_test",
        DATABASE_URL="postgresql://relay:pw@localhost:5432/postgres",
        WORKER_ORGANIZATION_ID=str(ORG_VECTORS),
        _env_file=None,
    )
    code = await run_worker_process(settings=cfg, organization_id=ORG_RELAY_DEMO)
    assert code == 1


async def test_scoped_claim_claims_relay_demo_and_never_claims_vectors() -> None:
    session = _seed_two_orgs()
    try:
        t0 = datetime.now(UTC) - timedelta(minutes=10)
        vectors_task = uuid4()
        demo_task = uuid4()

        # Vectors task is older (created_at = t0), Relay Demo task is newer (t0 + 1m).
        await _insert_task(
            session,
            task_id=vectors_task,
            org_id=ORG_VECTORS,
            user_id=USER_VECTORS,
            created_at=t0,
        )
        await _insert_task(
            session,
            task_id=demo_task,
            org_id=ORG_RELAY_DEMO,
            user_id=USER_DEMO,
            created_at=t0 + timedelta(minutes=1),
        )

        # Scoped claim skips older Vectors task and claims Relay Demo task directly in SQL.
        claimed = await claim_next_task(
            session,
            worker_id="scoped-demo-worker",
            organization_id=ORG_RELAY_DEMO,
        )
        await session.commit()
        assert claimed is not None
        assert claimed["id"] == demo_task
        assert claimed["organization_id"] == ORG_RELAY_DEMO

        # Second scoped claim returns None even though Vectors task is still queued.
        claimed_second = await claim_next_task(
            session,
            worker_id="scoped-demo-worker",
            organization_id=ORG_RELAY_DEMO,
        )
        await session.commit()
        assert claimed_second is None

        # Verify Vectors task was completely untouched.
        vectors_row = (
            (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == vectors_task)))
            .mappings()
            .one()
        )
        assert vectors_row["status"] == "queued"
        assert vectors_row["attempt_count"] == 0
        assert vectors_row["locked_by"] is None

        # Unscoped worker remains compatible and claims the remaining Vectors task.
        unscoped = await claim_next_task(session, worker_id="unscoped-prod-worker")
        await session.commit()
        assert unscoped is not None
        assert unscoped["id"] == vectors_task
        assert unscoped["organization_id"] == ORG_VECTORS
    finally:
        session.conn.close()


async def test_scoped_worker_cannot_reclaim_or_reconcile_other_org_expired_leases() -> None:
    session = _seed_two_orgs()
    try:
        now = datetime.now(UTC)
        vectors_expired = uuid4()
        vectors_orphaned = uuid4()
        demo_expired = uuid4()

        await _insert_task(
            session,
            task_id=vectors_expired,
            org_id=ORG_VECTORS,
            user_id=USER_VECTORS,
            status="running",
            created_at=now - timedelta(minutes=15),
            attempt_count=1,
            max_attempts=3,
            locked_by="crashed-vectors-worker",
            lease_expires_at=now - timedelta(minutes=5),
            lease_fencing_token=1,
        )
        await _insert_task(
            session,
            task_id=vectors_orphaned,
            org_id=ORG_VECTORS,
            user_id=USER_VECTORS,
            status="running",
            created_at=now - timedelta(minutes=20),
            attempt_count=3,
            max_attempts=3,
            locked_by="crashed-vectors-worker",
            lease_expires_at=now - timedelta(minutes=5),
            lease_fencing_token=2,
        )
        await _insert_task(
            session,
            task_id=demo_expired,
            org_id=ORG_RELAY_DEMO,
            user_id=USER_DEMO,
            status="running",
            created_at=now - timedelta(minutes=5),
            attempt_count=1,
            max_attempts=3,
            locked_by="crashed-demo-worker",
            lease_expires_at=now - timedelta(minutes=2),
            lease_fencing_token=1,
        )

        # Scoped maintenance sweep must NOT resolve Vectors' orphaned expired lease.
        reconciled = await reconcile_expired_task_leases(
            session,
            now=now,
            organization_id=ORG_RELAY_DEMO,
        )
        await session.commit()
        assert reconciled == 0

        # Scoped reclaim skips Vectors' expired active lease and claims Relay Demo's expired lease.
        reclaimed = await claim_next_task(
            session,
            worker_id="scoped-demo-worker",
            now=now,
            organization_id=ORG_RELAY_DEMO,
        )
        await session.commit()
        assert reclaimed is not None
        assert reclaimed["id"] == demo_expired
        assert reclaimed["lease_fencing_token"] == 2

        # Both Vectors tasks remain untouched.
        for tid, expected_token in ((vectors_expired, 1), (vectors_orphaned, 2)):
            row = (
                (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == tid)))
                .mappings()
                .one()
            )
            assert row["status"] == "running"
            assert row["lease_fencing_token"] == expected_token
    finally:
        session.conn.close()


async def test_run_worker_once_enforces_settings_worker_organization_id() -> None:
    session = _seed_two_orgs()
    try:
        now = datetime.now(UTC)
        vectors_task = uuid4()
        await _insert_task(
            session,
            task_id=vectors_task,
            org_id=ORG_VECTORS,
            user_id=USER_VECTORS,
            created_at=now,
        )

        cfg = Settings(
            AUTH_MODE="dev",
            LLM_MODE="fake",
            DB_SCHEMA="relay_test",
            WORKER_ORGANIZATION_ID=str(ORG_RELAY_DEMO),
            _env_file=None,
        )
        did_work = await run_worker_once(
            _session_factory(session),
            config=WorkerConfig(worker_id="scoped-once", heartbeat_interval_seconds=60.0),
            settings=cfg,
        )
        assert did_work is False

        row = (
            (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == vectors_task)))
            .mappings()
            .one()
        )
        assert row["status"] == "queued"
        assert row["attempt_count"] == 0
    finally:
        session.conn.close()


async def test_mismatched_claim_rolls_back_and_never_executes_workflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _seed_two_orgs()
    try:
        now = datetime.now(UTC)
        vectors_task = uuid4()
        await _insert_task(
            session,
            task_id=vectors_task,
            org_id=ORG_VECTORS,
            user_id=USER_VECTORS,
            created_at=now,
        )

        real_claim = claim_next_task

        async def _buggy_unfiltered_claim(
            claim_sess: Any,
            *,
            worker_id: str,
            lease_seconds: float = 120.0,
            organization_id: UUID | None = None,
        ) -> Any:
            del organization_id
            return await real_claim(
                claim_sess,
                worker_id=worker_id,
                lease_seconds=lease_seconds,
            )

        called: list[str] = []

        async def _forbid_execute(*_args: Any, **_kwargs: Any) -> None:
            called.append("execute_task")

        async def _forbid_heartbeat(*_args: Any, **_kwargs: Any) -> tuple[bool, bool]:
            called.append("heartbeat_task_lease")
            return True, False

        async def _forbid_progress(*_args: Any, **_kwargs: Any) -> None:
            called.append("update_task_progress")

        monkeypatch.setattr(polling_worker, "claim_next_task", _buggy_unfiltered_claim)
        monkeypatch.setattr(polling_worker, "execute_task", _forbid_execute)
        monkeypatch.setattr(polling_worker, "heartbeat_task_lease", _forbid_heartbeat)
        monkeypatch.setattr(polling_worker, "update_task_progress", _forbid_progress)

        cfg = Settings(
            AUTH_MODE="dev",
            LLM_MODE="fake",
            DB_SCHEMA="relay_test",
            WORKER_ORGANIZATION_ID=str(ORG_RELAY_DEMO),
            _env_file=None,
        )
        with pytest.raises(RuntimeError, match="Worker scope violation"):
            await run_worker_once(
                _session_factory(session),
                config=WorkerConfig(worker_id="scoped-guard", heartbeat_interval_seconds=60.0),
                settings=cfg,
                run_maintenance=False,
            )

        assert called == []

        row = (
            (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == vectors_task)))
            .mappings()
            .one()
        )
        assert row["status"] == "queued"
        assert row["attempt_count"] == 0
        assert row["locked_by"] is None
        assert row["lease_fencing_token"] == 0

        events = (
            (
                await session.execute(
                    sa.select(task_events_table).where(task_events_table.c.task_id == vectors_task)
                )
            )
            .mappings()
            .all()
        )
        assert events == []
    finally:
        session.conn.close()


async def _insert_review_item(
    session: SqliteAsyncSession,
    *,
    review_id: UUID,
    org_id: UUID,
    entity_id: UUID,
    status: str,
    expires_at: datetime | None,
    claimed_by: UUID | None = None,
    claimed_at: datetime | None = None,
    claim_expires_at: datetime | None = None,
    now: datetime,
) -> None:
    await session.execute(
        sa.insert(review_items_table).values(
            id=review_id,
            organization_id=org_id,
            task_id=None,
            kind="journal_entry_approval",
            action_type="post_journal_entry",
            entity_type="journal_entry",
            entity_id=entity_id,
            summary="Review entry",
            evidence={},
            suggested_action="approve",
            proposed_payload={},
            proposed_payload_hash="b" * 64,
            proposed_version=1,
            status=status,
            claimed_by=claimed_by,
            claimed_at=claimed_at,
            claim_expires_at=claim_expires_at,
            expires_at=expires_at,
            created_at=now,
            updated_at=now,
        )
    )
    await session.commit()


async def test_scoped_expire_overdue_reviews_leaves_other_org_untouched() -> None:
    session = _seed_two_orgs()
    try:
        now = datetime.now(UTC)
        vectors_overdue = uuid4()
        vectors_claimed_expired = uuid4()
        demo_overdue = uuid4()
        demo_claimed_expired = uuid4()

        await _insert_review_item(
            session,
            review_id=vectors_overdue,
            org_id=ORG_VECTORS,
            entity_id=uuid4(),
            status="pending",
            expires_at=now - timedelta(minutes=5),
            now=now,
        )
        await _insert_review_item(
            session,
            review_id=vectors_claimed_expired,
            org_id=ORG_VECTORS,
            entity_id=uuid4(),
            status="claimed",
            expires_at=now + timedelta(hours=1),
            claimed_by=USER_VECTORS,
            claimed_at=now - timedelta(minutes=10),
            claim_expires_at=now - timedelta(minutes=5),
            now=now,
        )
        await _insert_review_item(
            session,
            review_id=demo_overdue,
            org_id=ORG_RELAY_DEMO,
            entity_id=uuid4(),
            status="pending",
            expires_at=now - timedelta(minutes=5),
            now=now,
        )
        await _insert_review_item(
            session,
            review_id=demo_claimed_expired,
            org_id=ORG_RELAY_DEMO,
            entity_id=uuid4(),
            status="claimed",
            expires_at=now + timedelta(hours=1),
            claimed_by=USER_DEMO,
            claimed_at=now - timedelta(minutes=10),
            claim_expires_at=now - timedelta(minutes=5),
            now=now,
        )

        cfg = Settings(
            AUTH_MODE="dev",
            LLM_MODE="fake",
            DB_SCHEMA="relay_test",
            WORKER_ORGANIZATION_ID=str(ORG_RELAY_DEMO),
            _env_file=None,
        )
        did_work = await run_worker_once(
            _session_factory(session),
            config=WorkerConfig(worker_id="scoped-review-sweep", heartbeat_interval_seconds=60.0),
            settings=cfg,
            run_maintenance=True,
        )
        assert did_work is False

        rows_by_id = {
            row["id"]: row
            for row in (await session.execute(sa.select(review_items_table))).mappings().all()
        }
        assert rows_by_id[demo_overdue]["status"] == "expired"
        assert rows_by_id[demo_claimed_expired]["status"] == "pending"
        assert rows_by_id[demo_claimed_expired]["claimed_by"] is None

        assert rows_by_id[vectors_overdue]["status"] == "pending"
        assert rows_by_id[vectors_claimed_expired]["status"] == "claimed"
        assert rows_by_id[vectors_claimed_expired]["claimed_by"] == USER_VECTORS
    finally:
        session.conn.close()


async def test_postgresql_sql_compilation_includes_org_filter_and_skip_locked() -> None:
    class _PgResultMappings:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def first(self) -> dict[str, Any] | None:
            return self._rows[0] if self._rows else None

        def all(self) -> list[dict[str, Any]]:
            return list(self._rows)

    class _PgResult:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def mappings(self) -> _PgResultMappings:
            return _PgResultMappings(self._rows)

    class _PgSpySession:
        def __init__(self, candidate_row: dict[str, Any]) -> None:
            self._candidate_row = candidate_row
            self.compiled_sql: list[str] = []

        def get_bind(self) -> Any:
            class _Dialect:
                name = "postgresql"

            class _Bind:
                dialect = _Dialect()

            return _Bind()

        async def execute(self, stmt: Any, *_args: Any, **_kwargs: Any) -> _PgResult:
            if hasattr(stmt, "compile"):
                sql = str(stmt.compile(dialect=postgresql.dialect()))
                self.compiled_sql.append(sql)
                if sql.lstrip().startswith("SELECT"):
                    return _PgResult([self._candidate_row])
            return _PgResult([])

    now = datetime.now(UTC)
    candidate = {
        "id": uuid4(),
        "organization_id": ORG_RELAY_DEMO,
        "status": "queued",
        "attempt_count": 1,
        "max_attempts": 3,
        "lease_fencing_token": 0,
        "started_at": None,
        "cancel_requested": True,
        "cancelled_at": None,
    }

    claim_spy = _PgSpySession(candidate)
    await claim_next_task(
        claim_spy,  # type: ignore[arg-type]
        worker_id="pg-spy",
        now=now,
        organization_id=ORG_RELAY_DEMO,
    )
    claim_select = next(s for s in claim_spy.compiled_sql if s.lstrip().startswith("SELECT"))
    claim_update = next(s for s in claim_spy.compiled_sql if s.lstrip().startswith("UPDATE"))
    assert "FOR UPDATE SKIP LOCKED" in claim_select
    assert "tasks.organization_id =" in claim_select
    assert "tasks.organization_id =" in claim_update

    reconcile_spy = _PgSpySession(candidate)
    await reconcile_expired_task_leases(
        reconcile_spy,  # type: ignore[arg-type]
        now=now,
        organization_id=ORG_RELAY_DEMO,
    )
    rec_select = next(s for s in reconcile_spy.compiled_sql if s.lstrip().startswith("SELECT"))
    rec_update = next(s for s in reconcile_spy.compiled_sql if s.lstrip().startswith("UPDATE"))
    assert "FOR UPDATE SKIP LOCKED" in rec_select
    assert "tasks.organization_id =" in rec_select
    assert "tasks.organization_id =" in rec_update


def test_cli_rejects_blank_organization_id(monkeypatch: pytest.MonkeyPatch) -> None:
    for blank in ("", "   "):
        monkeypatch.setattr(sys, "argv", ["relay-worker", "--organization-id", blank])
        with pytest.raises(SystemExit) as exc_info:
            worker_cli.main()
        assert exc_info.value.code == 1


async def test_run_worker_loop_propagates_organization_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _seed_two_orgs()
    try:
        now = datetime.now(UTC)
        vectors_task = uuid4()
        await _insert_task(
            session,
            task_id=vectors_task,
            org_id=ORG_VECTORS,
            user_id=USER_VECTORS,
            created_at=now,
        )

        stop_event = asyncio.Event()
        observed_scopes: list[tuple[str, UUID | None]] = []

        real_expire = polling_worker.expire_overdue_reviews
        real_reconcile = polling_worker.reconcile_expired_task_leases
        real_claim = polling_worker.claim_next_task

        async def _spy_expire(sess: Any, **kwargs: Any) -> dict[str, int]:
            observed_scopes.append(("expire", kwargs.get("organization_id")))
            return await real_expire(sess, **kwargs)

        async def _spy_reconcile(sess: Any, **kwargs: Any) -> int:
            observed_scopes.append(("reconcile", kwargs.get("organization_id")))
            return await real_reconcile(sess, **kwargs)

        async def _spy_claim(sess: Any, **kwargs: Any) -> Any:
            observed_scopes.append(("claim", kwargs.get("organization_id")))
            stop_event.set()
            return await real_claim(sess, **kwargs)

        monkeypatch.setattr(polling_worker, "expire_overdue_reviews", _spy_expire)
        monkeypatch.setattr(polling_worker, "reconcile_expired_task_leases", _spy_reconcile)
        monkeypatch.setattr(polling_worker, "claim_next_task", _spy_claim)

        cfg = Settings(
            AUTH_MODE="dev",
            LLM_MODE="fake",
            DB_SCHEMA="relay_test",
            _env_file=None,
        )
        await run_worker_loop(
            _session_factory(session),
            stop_event=stop_event,
            config=WorkerConfig(
                worker_id="loop-scoped",
                organization_id=ORG_RELAY_DEMO,
                poll_interval_seconds=0.01,
                heartbeat_interval_seconds=60.0,
            ),
            settings=cfg,
        )

        assert observed_scopes == [
            ("expire", ORG_RELAY_DEMO),
            ("reconcile", ORG_RELAY_DEMO),
            ("claim", ORG_RELAY_DEMO),
        ]

        row = (
            (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == vectors_task)))
            .mappings()
            .one()
        )
        assert row["status"] == "queued"
    finally:
        session.conn.close()


async def test_unscoped_worker_once_preserves_no_org_kwarg_and_claims_all(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _seed_two_orgs()
    try:
        now = datetime.now(UTC)
        vectors_task = uuid4()
        await _insert_task(
            session,
            task_id=vectors_task,
            org_id=ORG_VECTORS,
            user_id=USER_VECTORS,
            created_at=now,
        )

        seen_kwargs: list[tuple[str, set[str]]] = []
        real_claim = polling_worker.claim_next_task

        async def _spy_expire(sess: Any, **kwargs: Any) -> dict[str, int]:
            seen_kwargs.append(("expire", set(kwargs.keys())))
            return {"expired_reviews": 0, "released_claims": 0}

        async def _spy_reconcile(sess: Any, **kwargs: Any) -> int:
            seen_kwargs.append(("reconcile", set(kwargs.keys())))
            return 0

        async def _spy_claim(sess: Any, **kwargs: Any) -> Any:
            seen_kwargs.append(("claim", set(kwargs.keys())))
            return await real_claim(sess, **kwargs)

        async def _noop_execute(**_kwargs: Any) -> None:
            return None

        monkeypatch.setattr(polling_worker, "expire_overdue_reviews", _spy_expire)
        monkeypatch.setattr(polling_worker, "reconcile_expired_task_leases", _spy_reconcile)
        monkeypatch.setattr(polling_worker, "claim_next_task", _spy_claim)
        monkeypatch.setattr(polling_worker, "execute_task", _noop_execute)

        cfg = Settings(
            AUTH_MODE="dev",
            LLM_MODE="fake",
            DB_SCHEMA="relay_test",
            WORKER_ORGANIZATION_ID="",
            _env_file=None,
        )
        did_work = await run_worker_once(
            _session_factory(session),
            config=WorkerConfig(worker_id="unscoped-once", heartbeat_interval_seconds=60.0),
            settings=cfg,
            run_maintenance=True,
        )
        assert did_work is True
        assert ("expire", set()) in seen_kwargs
        assert ("reconcile", set()) in seen_kwargs
        claim_keys = next(keys for name, keys in seen_kwargs if name == "claim")
        assert "organization_id" not in claim_keys

        row = (
            (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == vectors_task)))
            .mappings()
            .one()
        )
        assert row["status"] == "planning"
        assert row["locked_by"] == "unscoped-once"
    finally:
        session.conn.close()


async def test_run_worker_process_once_invokes_run_worker_once_and_never_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    once_calls: list[UUID | None] = []
    loop_calls: list[bool] = []
    disposed: list[bool] = []

    class _DummyEngine:
        pass

    async def _fake_dispose(_engine: Any) -> None:
        disposed.append(True)

    async def _fake_once(
        _session_factory: Any,
        *,
        config: WorkerConfig,
        settings: Settings,
        **_kwargs: Any,
    ) -> bool:
        del settings
        once_calls.append(config.organization_id)
        return False

    async def _forbid_loop(*_args: Any, **_kwargs: Any) -> None:
        loop_calls.append(True)

    monkeypatch.setattr(worker_cli, "create_db_engine", lambda _cfg: _DummyEngine())
    monkeypatch.setattr(worker_cli, "create_session_factory", lambda _eng: object())
    monkeypatch.setattr(worker_cli, "dispose_db_engine", _fake_dispose)
    monkeypatch.setattr(worker_cli, "run_worker_once", _fake_once)
    monkeypatch.setattr(worker_cli, "run_worker_loop", _forbid_loop)

    cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA="relay_test",
        DATABASE_URL="postgresql://relay:pw@localhost:5432/postgres",
        _env_file=None,
    )
    code = await run_worker_process(settings=cfg, organization_id=ORG_RELAY_DEMO, once=True)
    assert code == 0
    assert once_calls == [ORG_RELAY_DEMO]
    assert loop_calls == []
    assert disposed == [True]


async def test_run_worker_process_once_waiting_approval_exits_after_single_cycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _seed_two_orgs()
    try:
        now = datetime.now(UTC)
        demo_task = uuid4()
        await _insert_task(
            session,
            task_id=demo_task,
            org_id=ORG_RELAY_DEMO,
            user_id=USER_DEMO,
            created_at=now,
        )

        loop_calls: list[bool] = []
        execute_calls: list[UUID] = []

        async def _waiting_approval_execute(
            *,
            task_id: UUID,
            organization_id: UUID,
            worker_id: str,
            lease_fencing_token: int,
            session_factory: Any,
            **_kwargs: Any,
        ) -> None:
            execute_calls.append(task_id)
            async with session_factory() as s, s.begin():
                await polling_worker.update_task_progress(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    status=polling_worker.TaskStatus.waiting_approval,
                    expected_worker_id=worker_id,
                    expected_fencing_token=lease_fencing_token,
                    clear_lock=True,
                )

        async def _forbid_loop(*_args: Any, **_kwargs: Any) -> None:
            loop_calls.append(True)

        async def _noop_dispose(_engine: Any) -> None:
            return None

        monkeypatch.setattr(worker_cli, "create_db_engine", lambda _cfg: object())
        monkeypatch.setattr(
            worker_cli, "create_session_factory", lambda _eng: _session_factory(session)
        )
        monkeypatch.setattr(worker_cli, "dispose_db_engine", _noop_dispose)
        monkeypatch.setattr(worker_cli, "run_worker_loop", _forbid_loop)
        monkeypatch.setattr(polling_worker, "execute_task", _waiting_approval_execute)

        cfg = Settings(
            AUTH_MODE="dev",
            LLM_MODE="fake",
            DB_SCHEMA="relay_test",
            DATABASE_URL="postgresql://relay:pw@localhost:5432/postgres",
            WORKER_ORGANIZATION_ID=str(ORG_RELAY_DEMO),
            _env_file=None,
        )
        code = await run_worker_process(settings=cfg, organization_id=ORG_RELAY_DEMO, once=True)
        assert code == 0
        assert execute_calls == [demo_task]
        assert loop_calls == []

        row = (
            (await session.execute(sa.select(tasks_table).where(tasks_table.c.id == demo_task)))
            .mappings()
            .one()
        )
        assert row["status"] == "waiting_approval"
    finally:
        session.conn.close()


async def test_run_worker_process_once_exception_returns_nonzero_and_omitted_once_uses_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disposed: list[bool] = []
    loop_calls: list[UUID | None] = []

    async def _fake_dispose(_engine: Any) -> None:
        disposed.append(True)

    async def _boom_once(*_args: Any, **_kwargs: Any) -> bool:
        raise RuntimeError("simulated once failure")

    async def _fake_loop(_sf: Any, *, config: WorkerConfig, **_kwargs: Any) -> None:
        loop_calls.append(config.organization_id)

    monkeypatch.setattr(worker_cli, "create_db_engine", lambda _cfg: object())
    monkeypatch.setattr(worker_cli, "create_session_factory", lambda _eng: object())
    monkeypatch.setattr(worker_cli, "dispose_db_engine", _fake_dispose)
    monkeypatch.setattr(worker_cli, "run_worker_once", _boom_once)
    monkeypatch.setattr(worker_cli, "run_worker_loop", _fake_loop)

    cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA="relay_test",
        DATABASE_URL="postgresql://relay:pw@localhost:5432/postgres",
        _env_file=None,
    )
    fail_code = await run_worker_process(settings=cfg, organization_id=ORG_RELAY_DEMO, once=True)
    assert fail_code == 1
    assert disposed == [True]

    loop_code = await run_worker_process(settings=cfg, organization_id=ORG_RELAY_DEMO, once=False)
    assert loop_code == 0
    assert loop_calls == [ORG_RELAY_DEMO]


def test_cli_once_flag_and_conflicting_scope_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_calls: list[tuple[UUID | None, bool]] = []

    async def _fake_process(
        settings: Settings | None = None,
        *,
        organization_id: UUID | None = None,
        once: bool = False,
    ) -> int:
        del settings
        seen_calls.append((organization_id, once))
        return 0

    monkeypatch.setattr(worker_cli, "run_worker_process", _fake_process)
    monkeypatch.setattr(
        sys,
        "argv",
        ["relay-worker", "--organization-id", str(ORG_RELAY_DEMO), "--once"],
    )
    with pytest.raises(SystemExit) as exc_ok:
        worker_cli.main()
    assert exc_ok.value.code == 0
    assert seen_calls == [(ORG_RELAY_DEMO, True)]

    # Conflicting scope with --once still fails closed before run_worker_once.
    monkeypatch.undo()
    once_called: list[bool] = []

    async def _forbid_once(*_args: Any, **_kwargs: Any) -> bool:
        once_called.append(True)
        return False

    monkeypatch.setattr(worker_cli, "run_worker_once", _forbid_once)
    cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA="relay_test",
        DATABASE_URL="postgresql://relay:pw@localhost:5432/postgres",
        WORKER_ORGANIZATION_ID=str(ORG_VECTORS),
        _env_file=None,
    )
    code = asyncio.run(run_worker_process(settings=cfg, organization_id=ORG_RELAY_DEMO, once=True))
    assert code == 1
    assert once_called == []
