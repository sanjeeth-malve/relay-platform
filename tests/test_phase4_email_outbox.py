"""Unit tests for Phase 4 Task 4.2 email outbox persistence and state transitions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from backend.core.errors import BadRequestError, ConflictError, NotFoundError
from backend.db.email_outbox import (
    StaleEmailOutboxLeaseError,
    cancel_email_outbox_rows_for_correlation,
    claim_next_email_outbox_batch,
    count_active_rows_for_encryption_key,
    enqueue_email_outbox,
    get_email_outbox_entry,
    list_email_outbox_entries,
    mark_email_outbox_retry_scheduled,
    mark_email_outbox_sent,
    mark_email_outbox_uncertain,
    reconcile_expired_email_outbox_leases,
    resolve_uncertain_email_outbox_entry,
    retry_email_outbox_entry,
    rotate_email_outbox_encryption_key,
)
from backend.schemas.email import (
    EmailErrorClassification,
    EmailOutboxCreate,
    EmailOutboxStatus,
)
from scripts.migrate import DEFAULT_MIGRATIONS_DIR
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite


def _new_phase4_session() -> SqliteAsyncSession:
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
    # Strip PostgreSQL ALTER TABLE DROP/ADD CONSTRAINT statements for SQLite test runner
    create_table_idx = m18_sql.index("CREATE TABLE email_outbox")
    session.conn.executescript(_convert_ddl_for_sqlite(m18_sql[create_table_idx:]))
    return session


def _seed_org(session: SqliteAsyncSession, org_id: UUID | None = None) -> UUID:
    oid = org_id or uuid4()
    now = datetime.now(UTC).isoformat()
    session.conn.execute(
        "INSERT INTO clients (id, name, gstin, state_code, business_type, "
        "filing_frequency, is_active, created_at, updated_at) VALUES "
        "(?, ?, ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?)",
        (str(oid), f"Org {str(oid)[:6]}", f"29AABCU{oid.int % 9000 + 1000}H1Z5", now, now),
    )
    session.conn.commit()
    return oid


async def test_enqueue_rejects_secret_template_vars_and_unpaired_fields() -> None:
    session = _new_phase4_session()
    org_id = _seed_org(session)

    with pytest.raises(ValueError, match="blank"):
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="   ",
            recipient_email="rev@example.com",
            template_id="reviewer_invitation",
            idempotency_key="inv:blank",
        )

    with pytest.raises(BadRequestError, match="actor_user_id"):
        await retry_email_outbox_entry(
            session,
            organization_id=org_id,
            outbox_id=uuid4(),
            actor_kind="user",
            actor_user_id=None,
        )

    with pytest.raises(BadRequestError, match="actor_user_id"):
        await resolve_uncertain_email_outbox_entry(
            session,
            organization_id=org_id,
            outbox_id=uuid4(),
            resolution="dead_letter",
            actor_kind="user",
            actor_user_id=None,
        )

    with pytest.raises(BadRequestError, match="forbidden"):
        await enqueue_email_outbox(
            session,
            EmailOutboxCreate(
                organization_id=org_id,
                email_type="reviewer_invitation",
                recipient_email="rev@example.com",
                template_id="reviewer_invitation",
                template_vars={"raw_token": "secret-token"},
                idempotency_key="inv:1",
            ),
        )

    with pytest.raises(BadRequestError, match="encrypted_context"):
        await enqueue_email_outbox(
            session,
            EmailOutboxCreate(
                organization_id=org_id,
                email_type="reviewer_invitation",
                recipient_email="rev@example.com",
                template_id="reviewer_invitation",
                template_vars={"organization_name": "Acme"},
                idempotency_key="inv:2",
                encrypted_context="v1:k1:abc",
                encryption_key_id=None,
            ),
        )


async def test_enqueue_idempotency_and_fingerprint_conflict() -> None:
    session = _new_phase4_session()
    org_a = _seed_org(session)
    org_b = _seed_org(session)

    payload = EmailOutboxCreate(
        organization_id=org_a,
        email_type="organization_notification",
        recipient_email="Owner@Example.com ",
        template_id="organization_notification",
        template_vars={"title": "Monthly Close Ready"},
        idempotency_key="notif:2026-11",
    )
    first, created1 = await enqueue_email_outbox(session, payload)
    assert created1 is True
    assert first.recipient_email == "owner@example.com"
    assert first.status == EmailOutboxStatus.pending

    replay, created2 = await enqueue_email_outbox(session, payload)
    assert created2 is False
    assert replay.id == first.id

    # Different payload with same idempotency_key -> ConflictError
    with pytest.raises(ConflictError, match="different email payload"):
        await enqueue_email_outbox(
            session,
            EmailOutboxCreate(
                organization_id=org_a,
                email_type="organization_notification",
                recipient_email="owner@example.com",
                template_id="organization_notification",
                template_vars={"title": "Changed Title"},
                idempotency_key="notif:2026-11",
            ),
        )

    # Same idempotency_key in a different organization -> allowed
    other_org_row, created3 = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_b,
            email_type="organization_notification",
            recipient_email="owner@example.com",
            template_id="organization_notification",
            template_vars={"title": "Monthly Close Ready"},
            idempotency_key="notif:2026-11",
        ),
    )
    assert created3 is True
    assert other_org_row.id != first.id


async def test_state_transitions_retry_sent_and_fencing() -> None:
    session = _new_phase4_session()
    org_id = _seed_org(session)
    inv_id = uuid4()
    t0 = datetime(2026, 12, 6, 1, 0, 0, tzinfo=UTC)

    created, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="reviewer_invitation",
            recipient_email="rev@example.com",
            template_id="reviewer_invitation",
            template_vars={"organization_name": "Acme"},
            idempotency_key=f"inv:{inv_id}:v1",
            correlation_type="invitation",
            correlation_id=inv_id,
            max_attempts=3,
        ),
        encrypted_context_builder=lambda oid: (f"v1:k1:enc:{oid}", "k1"),
        now=t0,
    )
    assert created.has_encrypted_context is True

    claimed = await claim_next_email_outbox_batch(session, worker_id="w1", now=t0)
    assert len(claimed) == 1
    c1 = claimed[0]
    assert c1.lease_fencing_token == 1
    assert c1.outbox.attempt_count == 1
    assert c1.encryption_key_id == "k1"

    # Stale worker cannot update
    with pytest.raises(StaleEmailOutboxLeaseError):
        await mark_email_outbox_sent(
            session,
            organization_id=org_id,
            outbox_id=created.id,
            expected_worker_id="w-wrong",
            expected_fencing_token=1,
            provider_name="mock",
            provider_message_id="msg-1",
            now=t0,
        )

    # Transient failure -> retry_scheduled (encrypted_context preserved)
    retried = await mark_email_outbox_retry_scheduled(
        session,
        organization_id=org_id,
        outbox_id=created.id,
        expected_worker_id="w1",
        expected_fencing_token=1,
        error_code="PROVIDER_503",
        error_message="Service unavailable",
        next_attempt_at=t0 + timedelta(seconds=30),
        provider_name="mock",
        now=t0 + timedelta(seconds=1),
    )
    assert retried.status == EmailOutboxStatus.retry_scheduled
    assert retried.has_encrypted_context is True

    # Not due yet at t0 + 10s
    assert (
        await claim_next_email_outbox_batch(session, worker_id="w1", now=t0 + timedelta(seconds=10))
        == []
    )

    # Due at t0 + 31s -> claimed -> sent (encrypted_context wiped!)
    claimed2 = await claim_next_email_outbox_batch(
        session, worker_id="w1", now=t0 + timedelta(seconds=31)
    )
    assert len(claimed2) == 1
    assert claimed2[0].lease_fencing_token == 2
    sent = await mark_email_outbox_sent(
        session,
        organization_id=org_id,
        outbox_id=created.id,
        expected_worker_id="w1",
        expected_fencing_token=2,
        provider_name="mock",
        provider_message_id="msg-123",
        now=t0 + timedelta(seconds=32),
    )
    assert sent.status == EmailOutboxStatus.sent
    assert sent.has_encrypted_context is False
    assert sent.provider_message_id == "msg-123"


async def test_dead_letter_and_uncertain_recovery_safeguards() -> None:
    session = _new_phase4_session()
    org_id = _seed_org(session)
    inv_id = uuid4()
    t0 = datetime(2026, 12, 6, 1, 0, 0, tzinfo=UTC)

    # 1. Invitation outbox -> dead_letter clears encrypted_context and blocks retry
    inv_row, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="reviewer_invitation",
            recipient_email="rev@example.com",
            template_id="reviewer_invitation",
            template_vars={"organization_name": "Acme"},
            idempotency_key=f"inv:{inv_id}:dead",
            correlation_type="invitation",
            correlation_id=inv_id,
            max_attempts=1,
        ),
        encrypted_context_builder=lambda oid: (f"v1:k1:enc:{oid}", "k1"),
        now=t0,
    )
    claimed_inv = await claim_next_email_outbox_batch(session, worker_id="w1", now=t0)
    dead_inv = await mark_email_outbox_retry_scheduled(
        session,
        organization_id=org_id,
        outbox_id=inv_row.id,
        expected_worker_id="w1",
        expected_fencing_token=claimed_inv[0].lease_fencing_token,
        error_code="TIMEOUT",
        error_message="Exhausted",
        next_attempt_at=t0 + timedelta(seconds=10),
        now=t0,
    )
    assert dead_inv.status == EmailOutboxStatus.dead_letter
    assert dead_inv.has_encrypted_context is False

    with pytest.raises(ConflictError, match="secure invitation resend"):
        await retry_email_outbox_entry(
            session,
            organization_id=org_id,
            outbox_id=inv_row.id,
            actor_kind="system",
            now=t0,
        )

    # 2. Uncertain delivery -> preserves encrypted_context & provider_idempotency_key
    unc_row, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="reviewer_invitation",
            recipient_email="rev2@example.com",
            template_id="reviewer_invitation",
            template_vars={"organization_name": "Acme"},
            idempotency_key=f"inv:{inv_id}:unc",
            correlation_type="invitation",
            correlation_id=inv_id,
            max_attempts=3,
        ),
        encrypted_context_builder=lambda oid: (f"v1:k1:enc:{oid}", "k1"),
        now=t0,
    )
    c_unc = (await claim_next_email_outbox_batch(session, worker_id="w1", now=t0))[0]
    uncertain = await mark_email_outbox_uncertain(
        session,
        organization_id=org_id,
        outbox_id=unc_row.id,
        expected_worker_id="w1",
        expected_fencing_token=c_unc.lease_fencing_token,
        error_code="PROVIDER_TIMEOUT",
        error_message="Read timeout after POST",
        provider_name="resend",
        now=t0 + timedelta(seconds=2),
    )
    assert uncertain.status == EmailOutboxStatus.uncertain
    assert uncertain.last_error_classification == EmailErrorClassification.uncertain
    assert uncertain.has_encrypted_context is True

    # Worker will NOT auto-claim uncertain row
    assert (
        await claim_next_email_outbox_batch(session, worker_id="w1", now=t0 + timedelta(minutes=5))
        == []
    )

    # Retry without confirmation fails
    with pytest.raises(ConflictError, match="confirm_uncertain_retry=True"):
        await retry_email_outbox_entry(
            session,
            organization_id=org_id,
            outbox_id=unc_row.id,
            actor_kind="system",
            confirm_uncertain_retry=False,
            now=t0 + timedelta(minutes=5),
        )

    # Retry outside 24h Resend idempotency window fails
    with pytest.raises(ConflictError, match="24-hour idempotency window"):
        await retry_email_outbox_entry(
            session,
            organization_id=org_id,
            outbox_id=unc_row.id,
            actor_kind="system",
            confirm_uncertain_retry=True,
            now=t0 + timedelta(hours=25),
        )

    # Retry within 24h window succeeds and preserves exact provider_idempotency_key
    requeued = await retry_email_outbox_entry(
        session,
        organization_id=org_id,
        outbox_id=unc_row.id,
        actor_kind="system",
        confirm_uncertain_retry=True,
        now=t0 + timedelta(hours=1),
    )
    assert requeued.status == EmailOutboxStatus.pending
    c_requeued = (
        await claim_next_email_outbox_batch(
            session, worker_id="w2", now=t0 + timedelta(hours=1, seconds=1)
        )
    )[0]
    assert c_requeued.provider_idempotency_key == c_unc.provider_idempotency_key
    assert c_requeued.request_fingerprint == c_unc.request_fingerprint

    # Resolve uncertain -> dead_letter wipes encrypted_context
    await mark_email_outbox_uncertain(
        session,
        organization_id=org_id,
        outbox_id=unc_row.id,
        expected_worker_id="w2",
        expected_fencing_token=c_requeued.lease_fencing_token,
        error_code="PROVIDER_TIMEOUT",
        error_message="Still timing out",
        now=t0 + timedelta(hours=1, seconds=2),
    )
    resolved = await resolve_uncertain_email_outbox_entry(
        session,
        organization_id=org_id,
        outbox_id=unc_row.id,
        resolution="dead_letter",
        actor_kind="system",
        reason="Abandoned",
        now=t0 + timedelta(hours=1, seconds=5),
    )
    assert resolved.status == EmailOutboxStatus.dead_letter
    assert resolved.has_encrypted_context is False


async def test_key_rotation_lease_reconcile_cancel_and_tenant_isolation() -> None:
    session = _new_phase4_session()
    org_a = _seed_org(session)
    org_b = _seed_org(session)
    corr_id = uuid4()
    t0 = datetime(2026, 12, 6, 1, 0, 0, tzinfo=UTC)

    row, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_a,
            email_type="reviewer_invitation",
            recipient_email="rev@example.com",
            template_id="reviewer_invitation",
            template_vars={"organization_name": "Org A"},
            idempotency_key="rot:1",
            correlation_type="invitation",
            correlation_id=corr_id,
            max_attempts=1,
        ),
        encrypted_context_builder=lambda oid: (f"v1:k1:{oid}", "k1"),
        now=t0,
    )
    assert await count_active_rows_for_encryption_key(session, encryption_key_id="k1") == 1

    rotated = await rotate_email_outbox_encryption_key(
        session,
        source_key_id="k1",
        target_key_id="k2",
        reencrypt_fn=lambda oid, _org, _ct, _cid, _old: f"v1:k2:{oid}",
        now=t0,
    )
    assert rotated == 1
    assert await count_active_rows_for_encryption_key(session, encryption_key_id="k1") == 0
    assert await count_active_rows_for_encryption_key(session, encryption_key_id="k2") == 1

    # Tenant isolation
    with pytest.raises(NotFoundError):
        await get_email_outbox_entry(session, organization_id=org_b, outbox_id=row.id)
    assert await list_email_outbox_entries(session, organization_id=org_b) == []

    # Cancel wipes encrypted_context
    cancelled_count = await cancel_email_outbox_rows_for_correlation(
        session,
        organization_id=org_a,
        correlation_type="invitation",
        correlation_id=corr_id,
        now=t0,
    )
    assert cancelled_count == 1
    assert await count_active_rows_for_encryption_key(session, encryption_key_id="k2") == 0
    fetched = await get_email_outbox_entry(session, organization_id=org_a, outbox_id=row.id)
    assert fetched.status == EmailOutboxStatus.cancelled
    assert fetched.has_encrypted_context is False

    # Lease expiration reconcile at max_attempts
    row2, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_a,
            email_type="organization_notification",
            recipient_email="owner@example.com",
            template_id="organization_notification",
            template_vars={"title": "Hello"},
            idempotency_key="exp:1",
            max_attempts=1,
        ),
        now=t0,
    )
    await claim_next_email_outbox_batch(session, worker_id="w1", lease_seconds=10, now=t0)
    reconciled = await reconcile_expired_email_outbox_leases(
        session, organization_id=org_a, now=t0 + timedelta(seconds=15)
    )
    assert reconciled == 1
    fetched2 = await get_email_outbox_entry(session, organization_id=org_a, outbox_id=row2.id)
    assert fetched2.status == EmailOutboxStatus.uncertain
