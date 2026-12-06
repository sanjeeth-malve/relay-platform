"""Tests for Phase 4 Task 4.6: Email Agent discovery, ToolExecutor boundaries & authorization."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import sqlalchemy as sa

from backend.agents.framework.registry import discover_agents
from backend.agents.framework.runner import run_agent
from backend.core.config import Settings
from backend.db.email_outbox import (
    claim_next_email_outbox_batch,
    enqueue_email_outbox,
    mark_email_outbox_dead_letter,
    mark_email_outbox_uncertain,
)
from backend.db.memberships import create_organization_membership
from backend.db.runtime.tables import audit_events_table
from backend.schemas.email import (
    EmailErrorClassification,
    EmailOutboxCreate,
    EmailOutboxStatus,
)
from backend.schemas.membership import BusinessRole
from backend.schemas.shared.enums import Role
from backend.tools.email import EMAIL_ALLOWED_TOOL_NAMES, TOOLS
from backend.tools.framework.executor import execute_tool
from backend.tools.framework.models import ExecutionContext, ToolExecutionStatus
from backend.tools.framework.registry import discover_tools
from scripts.migrate import DEFAULT_MIGRATIONS_DIR
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite


def _new_agent_session() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    for mig in (
        "20261204073500_sanjeet_staff_organization_memberships.sql",
        "20261204100000_sanjeet_self_service_business_onboarding.sql",
        "20261205180000_sanjeet_identity_and_organization_memberships.sql",
        "20261206000000_sanjeet_reviewer_invitations.sql",
    ):
        sql = (DEFAULT_MIGRATIONS_DIR / mig).read_text(encoding="utf-8")
        session.conn.executescript(_convert_ddl_for_sqlite(sql))
    m18_sql = (DEFAULT_MIGRATIONS_DIR / "20261206010000_sanjeet_email_outbox.sql").read_text(
        encoding="utf-8"
    )
    session.conn.executescript(
        _convert_ddl_for_sqlite(m18_sql[m18_sql.index("CREATE TABLE email_outbox") :])
    )
    return session


async def _seed_org_and_users(
    session: SqliteAsyncSession,
) -> tuple[UUID, UUID, UUID, UUID, UUID]:
    org_a = uuid4()
    org_b = uuid4()
    client_a = uuid4()
    reviewer_a = uuid4()
    now = datetime.now(UTC).isoformat()

    for oid, name, gstin in (
        (org_a, "Org A", f"29AABCU{org_a.int % 9000 + 1000}H1Z5"),
        (org_b, "Org B", f"29AABCU{org_b.int % 9000 + 1000}H1Z6"),
    ):
        session.conn.execute(
            "INSERT INTO clients (id, name, gstin, state_code, business_type, "
            "filing_frequency, is_active, created_at, updated_at) VALUES "
            "(?, ?, ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?)",
            (str(oid), name, gstin, now, now),
        )
    session.conn.execute(
        "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
        "is_active, created_at, updated_at) VALUES "
        "(?, ?, 'client', 'Client A', 'clienta@orga.in', 1, ?, ?)",
        (str(client_a), str(org_a), now, now),
    )
    session.conn.execute(
        "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
        "is_active, created_at, updated_at) VALUES "
        "(?, NULL, 'reviewer', 'Reviewer A', 'reva@firm.in', 1, ?, ?)",
        (str(reviewer_a), now, now),
    )
    session.conn.execute(
        "INSERT INTO staff_organization_memberships "
        "(id, user_id, organization_id, staff_role, is_active, created_at, updated_at) "
        "VALUES (?, ?, ?, 'reviewer', 1, ?, ?)",
        (str(uuid4()), str(reviewer_a), str(org_a), now, now),
    )
    await create_organization_membership(
        session, user_id=client_a, organization_id=org_a, role=BusinessRole.client, is_owner=True
    )
    task_id = uuid4()
    session.conn.execute(
        "INSERT INTO tasks (id, organization_id, created_by, type, status, document_ids, "
        "idempotency_key, request_fingerprint, attempt_count, max_attempts, next_run_at, "
        "cancel_requested, created_at, updated_at) VALUES "
        "(?, ?, ?, 'monthly_close', 'running', '[]', ?, 'fp1', 1, 3, ?, 0, ?, ?)",
        (str(task_id), str(org_a), str(client_a), f"t:{task_id}", now, now, now),
    )
    await session.commit()
    return org_a, org_b, client_a, reviewer_a, task_id


def test_email_agent_and_tools_auto_discovered_without_admin_role() -> None:
    agent_reg = discover_agents()
    spec = agent_reg.get("email")
    assert spec.domain == "email"
    assert spec.allowed_tool_names == EMAIL_ALLOWED_TOOL_NAMES

    tool_reg = discover_tools()
    for tool_spec in TOOLS:
        registered = tool_reg.get(tool_spec.name)
        assert registered.domain == "email"
        assert Role.admin not in registered.allowed_roles


async def test_email_agent_run_and_tool_executor_boundaries() -> None:
    session = _new_agent_session()
    org_a, org_b, client_a, reviewer_a, task_id = await _seed_org_and_users(session)
    settings = Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None)
    agent_reg = discover_agents()
    tool_reg = discover_tools()

    client_ctx = ExecutionContext(
        organization_id=org_a,
        user_id=client_a,
        role=Role.client,
        task_id=task_id,
        agent_name="email",
        allowed_tools=EMAIL_ALLOWED_TOOL_NAMES,
        auth_mode="dev",
        system_execution=False,
    )

    # 1. Run Email Agent via run_agent (prepare + enqueue through ToolExecutor)
    outcome = await run_agent(
        agent_reg.get("email"),
        {
            "action": "enqueue",
            "email_type": "organization_notification",
            "recipient_email": "clienta@orga.in",
            "template_id": "organization_notification",
            "template_vars": {
                "organization_name": "Org A",
                "title": "Close Complete",
                "message": "Your books are closed.",
            },
            "idempotency_key": "agent:close:2026-11",
        },
        client_ctx,
        session=session,
        tool_registry=tool_reg,
        settings=settings,
    )
    assert outcome.status.value == "completed"
    assert len(outcome.data["tool_invocations"]) == 2

    # 2. Idempotent enqueue replay
    replay = await execute_tool(
        "email.enqueue_transactional_email",
        {
            "email_type": "organization_notification",
            "recipient_email": "clienta@orga.in",
            "template_id": "organization_notification",
            "template_vars": {
                "organization_name": "Org A",
                "title": "Close Complete",
                "message": "Your books are closed.",
            },
            "idempotency_key": "agent:close:2026-11",
        },
        client_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert replay.status == ToolExecutionStatus.replayed
    outbox_id = UUID(replay.output["outbox"]["id"])

    # 3. Spoofed organization_id, actor_user_id, and actor_kind='system' are rejected
    spoof_org = await execute_tool(
        "email.get_email_delivery_status",
        {"organization_id": str(org_b), "outbox_id": str(outbox_id)},
        client_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert spoof_org.status == ToolExecutionStatus.denied
    assert spoof_org.error_code == "CROSS_TENANT_ARGUMENT"

    spoof_actor = await execute_tool(
        "email.enqueue_transactional_email",
        {
            "actor_user_id": str(reviewer_a),
            "email_type": "organization_notification",
            "recipient_email": "clienta@orga.in",
            "template_id": "organization_notification",
            "template_vars": {"organization_name": "Org A", "title": "T", "message": "M"},
            "idempotency_key": "spoof:1",
        },
        client_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert spoof_actor.status == ToolExecutionStatus.denied
    assert spoof_actor.error_code == "FORGED_CONTEXT_FIELD"

    spoof_sys = await execute_tool(
        "email.enqueue_transactional_email",
        {
            "actor_kind": "system",
            "email_type": "organization_notification",
            "recipient_email": "clienta@orga.in",
            "template_id": "organization_notification",
            "template_vars": {"organization_name": "Org A", "title": "T", "message": "M"},
            "idempotency_key": "spoof:2",
        },
        client_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert spoof_sys.status == ToolExecutionStatus.failed
    assert spoof_sys.error_code == "VALIDATION_ERROR"

    # 4. Arbitrary external recipient rejected; invalid template/vars rejected
    bad_recip = await execute_tool(
        "email.enqueue_transactional_email",
        {
            "email_type": "organization_notification",
            "recipient_email": "attacker@external.evil",
            "template_id": "organization_notification",
            "template_vars": {"organization_name": "Org A", "title": "T", "message": "M"},
            "idempotency_key": "ext:1",
        },
        client_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert bad_recip.status == ToolExecutionStatus.denied

    bad_tpl = await execute_tool(
        "email.enqueue_transactional_email",
        {
            "email_type": "reviewer_invitation",
            "recipient_email": "clienta@orga.in",
            "template_id": "reviewer_invitation",
            "template_vars": {"organization_name": "Org A"},
            "idempotency_key": "inv:direct:1",
        },
        client_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert bad_tpl.status == ToolExecutionStatus.failed

    # 5. Unauthorized role rejection: admin denied; client denied on resolve_uncertain_email
    admin_ctx = ExecutionContext(
        organization_id=org_a,
        user_id=reviewer_a,
        role=Role.admin,
        agent_name="email",
        allowed_tools=EMAIL_ALLOWED_TOOL_NAMES,
        auth_mode="dev",
    )
    admin_res = await execute_tool(
        "email.get_email_delivery_status",
        {"outbox_id": str(outbox_id)},
        admin_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert admin_res.status == ToolExecutionStatus.denied

    client_resolve = await execute_tool(
        "email.resolve_uncertain_email",
        {"outbox_id": str(outbox_id), "resolution": "dead_letter", "rationale": "Testing denial"},
        client_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert client_resolve.status == ToolExecutionStatus.denied

    # 6. Pending cancel works; cross-org status/cancel rejected
    cancel_res = await execute_tool(
        "email.cancel_pending_email",
        {"outbox_id": str(outbox_id), "reason": "No longer needed"},
        client_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert cancel_res.status == ToolExecutionStatus.succeeded
    assert cancel_res.output["outbox"]["status"] == EmailOutboxStatus.cancelled.value

    # 7. Reviewer resolves uncertain & retries non-invitation dead_letter
    rev_ctx = ExecutionContext(
        organization_id=org_a,
        user_id=reviewer_a,
        role=Role.reviewer,
        agent_name="email",
        allowed_tools=EMAIL_ALLOWED_TOOL_NAMES,
        auth_mode="dev",
    )
    unc_row, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_a,
            email_type="organization_notification",
            recipient_email="clienta@orga.in",
            template_id="organization_notification",
            template_vars={"organization_name": "Org A", "title": "U", "message": "M"},
            idempotency_key="unc:tool:1",
        ),
    )
    c_unc = (await claim_next_email_outbox_batch(session, worker_id="w1"))[0]
    await mark_email_outbox_uncertain(
        session,
        organization_id=org_a,
        outbox_id=unc_row.id,
        expected_worker_id="w1",
        expected_fencing_token=c_unc.lease_fencing_token,
        error_code="TIMEOUT",
        error_message="Uncertain",
    )
    bad_rat = await execute_tool(
        "email.resolve_uncertain_email",
        {"outbox_id": str(unc_row.id), "resolution": "dead_letter", "rationale": "x"},
        rev_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert bad_rat.status == ToolExecutionStatus.failed

    good_res = await execute_tool(
        "email.resolve_uncertain_email",
        {
            "outbox_id": str(unc_row.id),
            "resolution": "dead_letter",
            "rationale": "Confirmed not delivered after manual check",
        },
        rev_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert good_res.status == ToolExecutionStatus.succeeded
    assert good_res.output["outbox"]["status"] == EmailOutboxStatus.dead_letter.value

    # Reviewer retries non-invitation dead_letter
    retry_ok = await execute_tool(
        "email.retry_failed_email",
        {"outbox_id": str(unc_row.id)},
        rev_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert retry_ok.status == ToolExecutionStatus.succeeded
    assert retry_ok.output["outbox"]["status"] == EmailOutboxStatus.pending.value

    # Invitation dead_letter retry is rejected
    inv_row, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_a,
            email_type="reviewer_invitation",
            recipient_email="reva@firm.in",
            template_id="reviewer_invitation",
            template_vars={"organization_name": "Org A"},
            idempotency_key="inv:dl:tool",
            correlation_type="invitation",
            correlation_id=uuid4(),
        ),
    )
    claimed_batch = await claim_next_email_outbox_batch(session, worker_id="w1", batch_size=10)
    c_inv = next(c for c in claimed_batch if c.outbox.id == inv_row.id)
    await mark_email_outbox_dead_letter(
        session,
        organization_id=org_a,
        outbox_id=inv_row.id,
        expected_worker_id="w1",
        expected_fencing_token=c_inv.lease_fencing_token,
        error_code="PERM",
        error_classification=EmailErrorClassification.permanent,
        error_message="Hard bounce",
    )
    retry_inv = await execute_tool(
        "email.retry_failed_email",
        {"outbox_id": str(inv_row.id)},
        rev_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert retry_inv.status == ToolExecutionStatus.failed

    # 8. Verify audit_events were recorded with human actor identity
    audits = (
        (
            await session.execute(
                sa.select(audit_events_table).where(
                    audit_events_table.c.organization_id == org_a,
                    audit_events_table.c.entity_type == "email_outbox",
                )
            )
        )
        .mappings()
        .all()
    )
    assert len(audits) >= 4
    assert all(a["actor_role"] in ("client", "reviewer") for a in audits)

    # 9. Uncertain resolution system-execution denial, cross-org reviewer denial & human audit
    unc2_row, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_a,
            email_type="organization_notification",
            recipient_email="clienta@orga.in",
            template_id="organization_notification",
            template_vars={"organization_name": "Org A", "title": "U2", "message": "M"},
            idempotency_key="unc:tool:2",
        ),
    )
    c_unc2 = next(
        c
        for c in await claim_next_email_outbox_batch(session, worker_id="w1", batch_size=10)
        if c.outbox.id == unc2_row.id
    )
    await mark_email_outbox_uncertain(
        session,
        organization_id=org_a,
        outbox_id=unc2_row.id,
        expected_worker_id="w1",
        expected_fencing_token=c_unc2.lease_fencing_token,
        error_code="TIMEOUT",
        error_message="Uncertain 2",
    )

    sys_ctx = ExecutionContext.for_system(
        organization_id=org_a,
        user_id=reviewer_a,
        agent_name="email",
        allowed_tools=EMAIL_ALLOWED_TOOL_NAMES,
        task_id=task_id,
        settings=settings,
    )
    sys_res = await execute_tool(
        "email.resolve_uncertain_email",
        {
            "outbox_id": str(unc2_row.id),
            "resolution": "dead_letter",
            "rationale": "System context must not resolve uncertain deliveries",
        },
        sys_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert sys_res.status == ToolExecutionStatus.denied
    assert sys_res.error_code == "SYSTEM_EXECUTION_FORBIDDEN"

    # Cross-org reviewer cannot resolve org_a's uncertain delivery
    rev_org_b_ctx = ExecutionContext(
        organization_id=org_b,
        user_id=reviewer_a,
        role=Role.reviewer,
        agent_name="email",
        allowed_tools=EMAIL_ALLOWED_TOOL_NAMES,
        auth_mode="dev",
    )
    cross_org_res = await execute_tool(
        "email.resolve_uncertain_email",
        {
            "outbox_id": str(unc2_row.id),
            "resolution": "dead_letter",
            "rationale": "Cross-org reviewer must be denied",
        },
        rev_org_b_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert cross_org_res.status == ToolExecutionStatus.failed
    assert cross_org_res.error_code == "RESOURCE_NOT_FOUND"

    # In prod mode, unassigned reviewer on org_b is denied at membership check
    prod_settings = Settings(AUTH_MODE="prod", LLM_MODE="fake", _env_file=None)
    rev_org_b_prod_ctx = ExecutionContext(
        organization_id=org_b,
        user_id=reviewer_a,
        role=Role.reviewer,
        agent_name="email",
        allowed_tools=EMAIL_ALLOWED_TOOL_NAMES,
        auth_mode="prod",
    )
    cross_org_prod = await execute_tool(
        "email.resolve_uncertain_email",
        {
            "outbox_id": str(unc2_row.id),
            "resolution": "dead_letter",
            "rationale": "Cross-org reviewer must be denied in prod",
        },
        rev_org_b_prod_ctx,
        session=session,
        registry=tool_reg,
        settings=prod_settings,
    )
    assert cross_org_prod.status == ToolExecutionStatus.denied

    # Authorized human reviewer resolves -> audit preserves human actor_user_id & role='reviewer'
    human_res = await execute_tool(
        "email.resolve_uncertain_email",
        {
            "outbox_id": str(unc2_row.id),
            "resolution": "sent",
            "rationale": "Confirmed via provider dashboard",
        },
        rev_ctx,
        session=session,
        registry=tool_reg,
        settings=settings,
    )
    assert human_res.status == ToolExecutionStatus.succeeded
    assert human_res.output["outbox"]["status"] == EmailOutboxStatus.sent.value
    unc2_audits = (
        (
            await session.execute(
                sa.select(audit_events_table).where(
                    audit_events_table.c.entity_id == unc2_row.id,
                    audit_events_table.c.event_type == "email.outbox.uncertain_resolved",
                )
            )
        )
        .mappings()
        .all()
    )
    assert len(unc2_audits) == 1
    assert str(unc2_audits[0]["actor_user_id"]) == str(reviewer_a)
    assert unc2_audits[0]["actor_role"] == "reviewer"
