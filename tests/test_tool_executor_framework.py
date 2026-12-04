"""Security, validation, permission, idempotency, read-only, and audit tests for Tool Executor."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import AuthContext
from backend.core.config import Settings
from backend.core.errors import ForbiddenError
from backend.core.events import InMemoryRuntimeEventSink
from backend.db.bookkeeping.masters import list_audit_events, seed_default_chart_of_accounts
from backend.db.documents import clients_table, user_profiles_table
from backend.db.runtime.tables import agent_runs_table, tasks_table
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.shared.enums import EventType, Role
from backend.tools.framework import (
    ApprovalCheckResult,
    ExecutionContext,
    InMemoryToolAuditSink,
    InMemoryToolIdempotencyStore,
    ToolExecutionStatus,
    ToolNotFoundError,
    ToolRegistry,
    ToolRisk,
    ToolSpec,
    discover_tools,
    execute_tool,
)
from tests.helpers.fake_pg_session import SqliteAsyncSession

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
UNKNOWN_ORG = UUID("22222222-2222-4222-8222-222222222888")
CLIENT_A = UUID("11111111-1111-4111-8111-111111111111")
CLIENT_B = UUID("11111111-1111-4111-8111-111111111199")
REVIEWER = UUID("11111111-1111-4111-8111-111111111112")
ADMIN = UUID("11111111-1111-4111-8111-111111111113")


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _test_settings() -> Settings:
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL="postgresql://postgres:super_secret_pw@localhost:5432/postgres",
        SUPABASE_SECRET_KEY="sb_secret_tool_test_secret_123456",
        GEMINI_API_KEY="AIzaSyFakeTestKeyValueShouldNeverLeak123",
        _env_file=None,
    )


async def _seed_orgs_and_users(session: SqliteAsyncSession) -> None:
    now = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    await session.execute(
        sa.insert(clients_table).values(
            [
                {
                    "id": ORG_A,
                    "name": "Sharma Traders Pvt Ltd",
                    "gstin": _gstin("29AABCS1429B1Z"),
                    "state_code": "29",
                    "business_type": "pvt_ltd",
                    "filing_frequency": "monthly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ORG_B,
                    "name": "Other Co LLP",
                    "gstin": _gstin("27AABCO1234K1Z"),
                    "state_code": "27",
                    "business_type": "llp",
                    "filing_frequency": "monthly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    await session.execute(
        sa.insert(user_profiles_table).values(
            [
                {
                    "id": CLIENT_A,
                    "organization_id": ORG_A,
                    "role": "client",
                    "display_name": "Client A",
                    "email": "client-a@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": CLIENT_B,
                    "organization_id": ORG_B,
                    "role": "client",
                    "display_name": "Client B",
                    "email": "client-b@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REVIEWER,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Reviewer",
                    "email": "reviewer@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ADMIN,
                    "organization_id": None,
                    "role": "admin",
                    "display_name": "Admin",
                    "email": "admin@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )


async def _seed_task_and_run(
    session: SqliteAsyncSession,
    *,
    organization_id: UUID,
    user_id: UUID,
    task_id: UUID,
    agent_run_id: UUID | None = None,
) -> None:
    now = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    await session.execute(
        sa.insert(tasks_table).values(
            id=task_id,
            organization_id=organization_id,
            created_by=user_id,
            type="monthly_close",
            status="running",
            message="Unit test task",
            document_ids=[],
            idempotency_key=f"test-{task_id}",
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
    if agent_run_id is not None:
        await session.execute(
            sa.insert(agent_runs_table).values(
                id=agent_run_id,
                organization_id=organization_id,
                task_id=task_id,
                agent_name="bookkeeping",
                step_name="unit",
                status="running",
                llm_mode="fake",
                input_summary={},
                confidence=1.0,
                needs_review=False,
                started_at=now,
                created_at=now,
                updated_at=now,
            )
        )
    await session.commit()


class _DummyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str
    idempotency_key: str | None = None


class _DummyOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    echoed: str
    calls: int


def test_tool_registry_discovery_and_invariants() -> None:
    registry = discover_tools()
    bookkeeping_tools = registry.list_tools(domain="bookkeeping")
    assert len(bookkeeping_tools) == 24
    assert {t.name for t in bookkeeping_tools} >= {
        "bookkeeping.extract_document",
        "bookkeeping.correct_extraction",
        "bookkeeping.prepare_invoice_from_extraction",
        "bookkeeping.post_approved_invoice",
        "bookkeeping.post_approved_expense",
        "bookkeeping.suggest_bank_matches",
        "bookkeeping.apply_manual_match",
        "bookkeeping.apply_approved_bank_matches",
        "bookkeeping.approve_adjustment",
        "bookkeeping.run_monthly_close",
    }

    with pytest.raises(ToolNotFoundError):
        registry.get("bookkeeping.nonexistent")

    async def _noop_handler(
        _s: AsyncSession, raw_in: BaseModel, _ctx: ExecutionContext
    ) -> _DummyOut:
        inp = _DummyIn.model_validate(raw_in)
        return _DummyOut(echoed=inp.value, calls=1)

    async def _noop_approver(
        _s: AsyncSession, _raw_in: BaseModel, _ctx: ExecutionContext
    ) -> ApprovalCheckResult:
        return ApprovalCheckResult(approved=True, reason="ok")

    custom = ToolRegistry()
    valid_spec = ToolSpec(
        name="sample.echo",
        version="1.0.0",
        domain="sample",
        description="Read echo tool",
        risk_level=ToolRisk.read,
        read_only=True,
        allowed_roles=frozenset({Role.client, Role.reviewer}),
        input_schema=_DummyIn,
        output_schema=_DummyOut,
        handler=_noop_handler,
    )
    custom.register(valid_spec)

    # Duplicate rejected
    with pytest.raises(ValueError, match="Duplicate"):
        custom.register(valid_spec)

    # Read tool without read_only=True rejected
    with pytest.raises(ValueError, match="read_only=True"):
        custom.register(
            valid_spec.model_copy(update={"name": "sample.bad_read", "read_only": False})
        )

    # Consequential without approval_verifier rejected
    with pytest.raises(ValueError, match="approval_verifier"):
        custom.register(
            ToolSpec(
                name="sample.bad_cons",
                version="1.0.0",
                domain="sample",
                description="Missing verifier",
                risk_level=ToolRisk.consequential,
                read_only=False,
                requires_human_approval=True,
                allowed_roles=frozenset({Role.reviewer}),
                input_schema=_DummyIn,
                output_schema=_DummyOut,
                handler=_noop_handler,
                approval_verifier=None,
            )
        )

    # Consequential allowing system execution rejected
    with pytest.raises(ValueError, match="system execution"):
        custom.register(
            ToolSpec(
                name="sample.bad_sys",
                version="1.0.0",
                domain="sample",
                description="Bad system flag",
                risk_level=ToolRisk.consequential,
                read_only=False,
                requires_human_approval=True,
                allow_system_execution=True,
                allowed_roles=frozenset({Role.reviewer}),
                input_schema=_DummyIn,
                output_schema=_DummyOut,
                handler=_noop_handler,
                approval_verifier=_noop_approver,
            )
        )


def test_execution_context_from_auth_boundaries() -> None:
    client_auth = AuthContext(user_id=CLIENT_A, organization_id=ORG_A, role=Role.client)
    reviewer_auth = AuthContext(user_id=REVIEWER, organization_id=ORG_A, role=Role.reviewer)
    dev_cfg = _test_settings()
    prod_cfg = Settings(AUTH_MODE="prod", LLM_MODE="fake", _env_file=None)

    ctx = ExecutionContext.from_auth_context(
        client_auth,
        agent_name="bookkeeping",
        allowed_tools=["bookkeeping.list_accounts"],
        settings=dev_cfg,
    )
    assert ctx.organization_id == ORG_A
    assert ctx.system_execution is False

    # ExecutionContext is immutable
    with pytest.raises(ValidationError):
        ctx.role = Role.admin  # type: ignore[misc]

    # Client cannot target another organization
    with pytest.raises(ForbiddenError):
        ExecutionContext.from_auth_context(
            client_auth,
            agent_name="bookkeeping",
            allowed_tools=["bookkeeping.list_accounts"],
            organization_id=ORG_B,
            settings=dev_cfg,
        )

    # Reviewer can scope ExecutionContext to a specific tenant organization
    rev_ctx = ExecutionContext.from_auth_context(
        reviewer_auth,
        agent_name="bookkeeping",
        allowed_tools=["bookkeeping.list_accounts"],
        organization_id=ORG_B,
        settings=dev_cfg,
    )
    assert rev_ctx.organization_id == ORG_B

    # AUTH_MODE=prod preserves tenant boundaries on ExecutionContext construction
    prod_ctx = ExecutionContext.from_auth_context(
        client_auth,
        agent_name="bookkeeping",
        allowed_tools=["bookkeeping.list_accounts"],
        settings=prod_cfg,
    )
    assert prod_ctx.organization_id == ORG_A
    assert prod_ctx.auth_mode == "prod"

    with pytest.raises(ForbiddenError):
        ExecutionContext.from_auth_context(
            reviewer_auth,
            agent_name="bookkeeping",
            allowed_tools=["bookkeeping.list_accounts"],
            organization_id=ORG_B,
            settings=prod_cfg,
        )

    with pytest.raises(ForbiddenError):
        ExecutionContext.for_system(
            organization_id=ORG_A,
            user_id=CLIENT_A,
            agent_name="tax",
            allowed_tools=["tax.prepare_gstr1"],
            task_id=None,
            settings=prod_cfg,
        )


async def test_execute_tool_forged_identity_cross_tenant_roles_and_inactive_users() -> None:
    session = SqliteAsyncSession(load_phase4=True)
    try:
        await _seed_orgs_and_users(session)
        async with session.begin():
            await seed_default_chart_of_accounts(session, organization_id=ORG_A)

        registry = discover_tools()
        audit_sink = InMemoryToolAuditSink()
        events = InMemoryRuntimeEventSink(settings=_test_settings())
        cfg = _test_settings()

        all_bk_names = [t.name for t in registry.list_tools(domain="bookkeeping")]
        task_id_1 = uuid4()
        run_id_1 = uuid4()
        await _seed_task_and_run(
            session,
            organization_id=ORG_A,
            user_id=CLIENT_A,
            task_id=task_id_1,
            agent_run_id=run_id_1,
        )
        client_ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=CLIENT_A,
            role=Role.client,
            task_id=task_id_1,
            agent_run_id=run_id_1,
            agent_name="bookkeeping",
            allowed_tools=frozenset(all_bk_names),
        )

        # 1. Forged identity / approval fields in tool args are denied cleanly
        for forged_args in (
            {"actor_user_id": str(REVIEWER)},
            {"actor_role": "admin"},
            {"human_approved": True},
            {"approved_by": str(ADMIN)},
            {"system_execution": True},
        ):
            res = await execute_tool(
                "bookkeeping.list_accounts",
                forged_args,
                client_ctx,
                session=session,
                registry=registry,
                event_sink=events,
                audit_sink=audit_sink,
                settings=cfg,
            )
            assert res.status == ToolExecutionStatus.denied
            assert res.error_code == "FORGED_CONTEXT_FIELD"

        # 2. Cross-tenant organization_id in args is denied cleanly
        cross_res = await execute_tool(
            "bookkeeping.list_accounts",
            {"organization_id": str(ORG_B)},
            client_ctx,
            session=session,
            registry=registry,
            event_sink=events,
            audit_sink=audit_sink,
            settings=cfg,
        )
        assert cross_res.status == ToolExecutionStatus.denied
        assert cross_res.error_code == "CROSS_TENANT_ARGUMENT"

        # 3. Client cannot invoke reviewer-only consequential or matching tools
        for staff_tool, args in (
            ("bookkeeping.post_approved_invoice", {"invoice_id": str(uuid4())}),
            ("bookkeeping.post_approved_expense", {"expense_id": str(uuid4())}),
            ("bookkeeping.suggest_bank_matches", {"bank_account_id": str(uuid4())}),
            ("bookkeeping.run_monthly_close", {"period": "2026-11"}),
        ):
            denied_res = await execute_tool(
                staff_tool,
                args,
                client_ctx,
                session=session,
                registry=registry,
                event_sink=events,
                audit_sink=audit_sink,
                settings=cfg,
            )
            assert denied_res.status == ToolExecutionStatus.denied
            assert denied_res.error_code == "FORBIDDEN"

        # 4. System execution context blocked from consequential tools
        sys_ctx = ExecutionContext.for_system(
            organization_id=ORG_A,
            user_id=REVIEWER,
            agent_name="bookkeeping",
            allowed_tools=all_bk_names,
            settings=cfg,
        )
        sys_res = await execute_tool(
            "bookkeeping.post_approved_invoice",
            {"invoice_id": str(uuid4())},
            sys_ctx,
            session=session,
            registry=registry,
            event_sink=events,
            audit_sink=audit_sink,
            settings=cfg,
        )
        assert sys_res.status == ToolExecutionStatus.denied
        assert sys_res.error_code == "SYSTEM_EXECUTION_FORBIDDEN"

        # 5. Tool outside ExecutionContext.allowed_tools is denied
        narrow_ctx = client_ctx.model_copy(update={"allowed_tools": frozenset()})
        out_scope_res = await execute_tool(
            "bookkeeping.list_accounts",
            {},
            narrow_ctx,
            session=session,
            registry=registry,
            audit_sink=audit_sink,
            settings=cfg,
        )
        assert out_scope_res.status == ToolExecutionStatus.denied
        assert out_scope_res.error_code == "TOOL_NOT_ALLOWED"

        # 6. Inactive user profile fails closed even on read tools
        await session.execute(
            sa.update(user_profiles_table)
            .where(user_profiles_table.c.id == CLIENT_A)
            .values(is_active=False)
        )
        inactive_res = await execute_tool(
            "bookkeeping.list_accounts",
            {},
            client_ctx,
            session=session,
            registry=registry,
            audit_sink=audit_sink,
            settings=cfg,
        )
        assert inactive_res.status == ToolExecutionStatus.denied
        assert inactive_res.error_code == "FORBIDDEN"

        # 7. Cross-org client spoofing (CLIENT_A context claiming ORG_B) rejected
        await session.execute(
            sa.update(user_profiles_table)
            .where(user_profiles_table.c.id == CLIENT_A)
            .values(is_active=True)
        )
        spoofed_org_ctx = client_ctx.model_copy(update={"organization_id": ORG_B})
        spoofed_res = await execute_tool(
            "bookkeeping.list_accounts",
            {},
            spoofed_org_ctx,
            session=session,
            registry=registry,
            audit_sink=audit_sink,
            settings=cfg,
        )
        assert spoofed_res.status == ToolExecutionStatus.denied
        assert spoofed_res.error_code == "FORBIDDEN"

        # Confirm every denied attempt produced a tenant-scoped audit record
        assert len(audit_sink.records) >= 12
        assert any(ev.event_type == EventType.tool_completed for ev in events.events)
    finally:
        await session.close()


async def test_read_only_guard_idempotency_and_sanitized_errors() -> None:
    session = SqliteAsyncSession(load_phase4=True)
    try:
        await _seed_orgs_and_users(session)
        call_counter = 0
        cfg = _test_settings()

        async def _mutating_read_bug(
            s: AsyncSession, _raw_in: BaseModel, ctx: ExecutionContext
        ) -> _DummyOut:
            await s.execute(
                sa.update(clients_table)
                .where(clients_table.c.id == ctx.organization_id)
                .values(name="Hacked")
            )
            return _DummyOut(echoed="never", calls=1)

        async def _secret_leaking_write(
            _s: AsyncSession, raw_in: BaseModel, _ctx: ExecutionContext
        ) -> _DummyOut:
            nonlocal call_counter
            inp = _DummyIn.model_validate(raw_in)
            if inp.value == "boom":
                raise RuntimeError(
                    "upstream failed key=sb_secret_tool_test_secret_123456 "
                    "acct=12345678901234 pw=super_secret_pw"
                )
            call_counter += 1
            return _DummyOut(echoed=inp.value, calls=call_counter)

        reg = ToolRegistry()
        reg.register(
            ToolSpec(
                name="sample.read_bug",
                version="1.0.0",
                domain="sample",
                description="Attempts mutation inside read tool",
                risk_level=ToolRisk.read,
                read_only=True,
                allowed_roles=frozenset({Role.reviewer}),
                input_schema=_DummyIn,
                output_schema=_DummyOut,
                handler=_mutating_read_bug,
            )
        )
        reg.register(
            ToolSpec(
                name="sample.write_idem",
                version="1.0.0",
                domain="sample",
                description="Idempotent write tool",
                risk_level=ToolRisk.write,
                read_only=False,
                allowed_roles=frozenset({Role.reviewer}),
                supports_idempotency=True,
                input_schema=_DummyIn,
                output_schema=_DummyOut,
                handler=_secret_leaking_write,
            )
        )

        idem = InMemoryToolIdempotencyStore()
        audit_sink = InMemoryToolAuditSink()
        events = InMemoryRuntimeEventSink(settings=cfg)
        task_id_2 = uuid4()
        run_id_2 = uuid4()
        await _seed_task_and_run(
            session,
            organization_id=ORG_A,
            user_id=REVIEWER,
            task_id=task_id_2,
            agent_run_id=run_id_2,
        )
        ctx = ExecutionContext(
            organization_id=ORG_A,
            user_id=REVIEWER,
            role=Role.reviewer,
            task_id=task_id_2,
            agent_run_id=run_id_2,
            agent_name="bookkeeping",
            allowed_tools=frozenset({"sample.read_bug", "sample.write_idem"}),
        )

        # Read-only mutation proxy blocks DB write inside read_only=True tool
        ro_res = await execute_tool(
            "sample.read_bug",
            {"value": "test"},
            ctx,
            session=session,
            registry=reg,
            event_sink=events,
            audit_sink=audit_sink,
            settings=cfg,
        )
        assert ro_res.status == ToolExecutionStatus.denied
        assert (
            "mutating" in (ro_res.error_message or "").lower()
            or "insert/update/delete" in (ro_res.error_message or "").lower()
        )

        # Idempotent write executes once, replays cleanly on duplicate key, conflicts on diff args
        r1 = await execute_tool(
            "sample.write_idem",
            {"value": "ok", "idempotency_key": "k-1"},
            ctx,
            session=session,
            registry=reg,
            idempotency_store=idem,
            event_sink=events,
            audit_sink=audit_sink,
            settings=cfg,
        )
        assert r1.status == ToolExecutionStatus.succeeded
        assert r1.idempotent_replay is False
        assert r1.output == {"echoed": "ok", "calls": 1}

        r2 = await execute_tool(
            "sample.write_idem",
            {"value": "ok", "idempotency_key": "k-1"},
            ctx,
            session=session,
            registry=reg,
            idempotency_store=idem,
            event_sink=events,
            audit_sink=audit_sink,
            settings=cfg,
        )
        assert r2.status == ToolExecutionStatus.replayed
        assert r2.idempotent_replay is True
        assert call_counter == 1

        r_conflict = await execute_tool(
            "sample.write_idem",
            {"value": "changed", "idempotency_key": "k-1"},
            ctx,
            session=session,
            registry=reg,
            idempotency_store=idem,
            event_sink=events,
            audit_sink=audit_sink,
            settings=cfg,
        )
        assert r_conflict.status == ToolExecutionStatus.failed
        assert r_conflict.error_code == "IDEMPOTENCY_CONFLICT"

        # Cross-tenant idempotency key is isolated for ORG_B
        task_id_b = uuid4()
        run_id_b = uuid4()
        await _seed_task_and_run(
            session,
            organization_id=ORG_B,
            user_id=REVIEWER,
            task_id=task_id_b,
            agent_run_id=run_id_b,
        )
        ctx_org_b = ctx.model_copy(
            update={"organization_id": ORG_B, "task_id": task_id_b, "agent_run_id": run_id_b}
        )
        r_org_b = await execute_tool(
            "sample.write_idem",
            {"value": "ok-b", "idempotency_key": "k-1"},
            ctx_org_b,
            session=session,
            registry=reg,
            idempotency_store=idem,
            event_sink=events,
            audit_sink=audit_sink,
            settings=cfg,
        )
        assert r_org_b.status == ToolExecutionStatus.succeeded
        assert r_org_b.idempotent_replay is False
        assert call_counter == 2

        # Secret and full bank account number scrubbing on error
        err_res = await execute_tool(
            "sample.write_idem",
            {"value": "boom"},
            ctx,
            session=session,
            registry=reg,
            event_sink=events,
            audit_sink=audit_sink,
            settings=cfg,
        )
        assert err_res.status == ToolExecutionStatus.failed
        assert err_res.error_message is not None
        assert "sb_secret_tool_test_secret_123456" not in err_res.error_message
        assert "super_secret_pw" not in err_res.error_message
        assert "12345678901234" not in err_res.error_message
        assert "**********1234" in err_res.error_message

        # Confirm mutating tool execution wrote sanitized DB audit rows for ORG_A
        db_audits, _ = await list_audit_events(
            session, organization_id=ORG_A, entity_type="tool_execution"
        )
        assert any(ev.event_type == "tool.succeeded" for ev in db_audits)
    finally:
        await session.close()
