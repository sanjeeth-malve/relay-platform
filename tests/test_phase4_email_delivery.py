"""Unit tests for Phase 4 Task 4.4: email outbox delivery processor & worker integration."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from backend.core.config import Settings
from backend.db.email_outbox import (
    enqueue_email_outbox,
    get_email_outbox_entry,
    reconcile_expired_email_outbox_leases,
)
from backend.integrations.email_provider import (
    EmailDeliveryOutcome,
    EmailMessage,
    EmailSendResult,
    MockEmailProvider,
)
from backend.schemas.email import (
    EmailErrorClassification,
    EmailOutboxCreate,
    EmailOutboxStatus,
)
from backend.services.email.crypto import encrypt_email_context
from backend.services.email.delivery import (
    compute_retry_backoff_seconds,
    process_email_outbox_batch,
)
from backend.workers.polling_worker import WorkerConfig, run_worker_once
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
    session.conn.executescript(
        _convert_ddl_for_sqlite(m18_sql[m18_sql.index("CREATE TABLE email_outbox") :])
    )
    return session


def _seed_org(session: SqliteAsyncSession) -> UUID:
    oid = uuid4()
    now = datetime.now(UTC).isoformat()
    session.conn.execute(
        "INSERT INTO clients (id, name, gstin, state_code, business_type, "
        "filing_frequency, is_active, created_at, updated_at) VALUES "
        "(?, ?, ?, '29', 'pvt_ltd', 'monthly', 1, ?, ?)",
        (str(oid), "Acme Pvt Ltd", f"29AABCU{oid.int % 9000 + 1000}H1Z5", now, now),
    )
    session.conn.commit()
    return oid


def _make_session_factory(session: SqliteAsyncSession):
    @asynccontextmanager
    async def _factory() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    return _factory


def _test_settings() -> Settings:
    key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        EMAIL_PROVIDER="mock",
        EMAIL_PAYLOAD_ENCRYPTION_KEY_ID="k1",
        EMAIL_PAYLOAD_ENCRYPTION_KEYS=json.dumps({"k1": key}),
        _env_file=None,
    )


def test_compute_retry_backoff_bounded_with_jitter() -> None:
    d1 = compute_retry_backoff_seconds(1, base_seconds=5.0, max_seconds=60.0, jitter_fn=lambda c: c)
    d2 = compute_retry_backoff_seconds(2, base_seconds=5.0, max_seconds=60.0, jitter_fn=lambda c: c)
    d5 = compute_retry_backoff_seconds(5, base_seconds=5.0, max_seconds=60.0, jitter_fn=lambda c: c)
    assert d1 == 5.0
    assert d2 == 10.0
    assert d5 == 60.0  # bounded by max_seconds


async def test_delivery_processor_sent_encrypted_invitation_and_no_secret_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    session = _new_phase4_session()
    org_id = _seed_org(session)
    factory = _make_session_factory(session)
    settings = _test_settings()
    inv_id = uuid4()
    secret_token = "tok_super_secret_xyz_999"
    secret_url = f"https://app.relay.local/invitations/accept?token={secret_token}"
    recipient = "secret.reviewer@example.com"

    outbox, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="reviewer_invitation",
            recipient_email=recipient,
            template_id="reviewer_invitation",
            template_vars={
                "organization_name": "Acme Pvt Ltd",
                "inviter_display_name": "Priya",
                "invited_role": "reviewer",
                "expires_at_iso": "2026-12-09T00:00:00Z",
            },
            idempotency_key=f"inv:{inv_id}:1",
            correlation_type="invitation",
            correlation_id=inv_id,
        ),
        encrypted_context_builder=lambda oid: encrypt_email_context(
            {"invitation_url": secret_url},
            outbox_id=oid,
            organization_id=org_id,
            correlation_type="invitation",
            correlation_id=inv_id,
            settings=settings,
        ),
    )

    provider = MockEmailProvider()
    with caplog.at_level(logging.INFO):
        outcome = await process_email_outbox_batch(
            factory, worker_id="w1", settings=settings, email_provider=provider
        )

    assert outcome.claimed == 1
    assert outcome.sent == 1
    assert len(provider.sent_messages) == 1
    assert secret_url in provider.sent_messages[0].html_body
    assert secret_url in provider.sent_messages[0].text_body

    persisted = await get_email_outbox_entry(session, organization_id=org_id, outbox_id=outbox.id)
    assert persisted.status == EmailOutboxStatus.sent
    assert persisted.has_encrypted_context is False

    # Verify zero sensitive data in logs
    assert secret_token not in caplog.text
    assert secret_url not in caplog.text
    assert recipient not in caplog.text
    assert settings.EMAIL_PAYLOAD_ENCRYPTION_KEYS.get_secret_value() not in caplog.text  # type: ignore[union-attr]


async def test_transient_retry_max_attempts_permanent_and_uncertain() -> None:
    session = _new_phase4_session()
    org_id = _seed_org(session)
    factory = _make_session_factory(session)
    settings = _test_settings()
    t0 = datetime(2026, 12, 6, 2, 0, 0, tzinfo=UTC)
    clock_now = [t0]

    # 1. Transient failure -> retry -> max_attempts -> dead_letter
    r_trans, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="organization_notification",
            recipient_email="trans@example.com",
            template_id="organization_notification",
            template_vars={"organization_name": "Acme", "title": "T", "message": "M"},
            idempotency_key="trans:1",
            max_attempts=2,
        ),
        now=t0,
    )
    # 2. Permanent failure -> immediate dead_letter
    r_perm, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="organization_notification",
            recipient_email="perm@example.com",
            template_id="organization_notification",
            template_vars={"organization_name": "Acme", "title": "T", "message": "M"},
            idempotency_key="perm:1",
            max_attempts=3,
        ),
        now=t0,
    )
    # 3. Uncertain outcome -> uncertain (never auto-retried)
    r_unc, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="organization_notification",
            recipient_email="unc@example.com",
            template_id="organization_notification",
            template_vars={"organization_name": "Acme", "title": "T", "message": "M"},
            idempotency_key="unc:1",
            max_attempts=3,
        ),
        now=t0,
    )

    provider = MockEmailProvider(
        scripted_outcomes={
            "trans@example.com": EmailDeliveryOutcome.transient_failure,
            "perm@example.com": EmailDeliveryOutcome.permanent_failure,
            "unc@example.com": EmailDeliveryOutcome.uncertain,
        }
    )

    out1 = await process_email_outbox_batch(
        factory,
        worker_id="w1",
        settings=settings,
        email_provider=provider,
        retry_base_seconds=10.0,
        jitter_fn=lambda c: c,
        now_fn=lambda: clock_now[0],
    )
    assert out1.claimed == 3
    assert out1.retried == 1
    assert out1.dead_lettered == 1
    assert out1.uncertain == 1

    # Advance past 10s backoff: trans@example.com retries and hits max_attempts=2 -> dead_letter
    clock_now[0] = t0 + timedelta(seconds=15)
    out2 = await process_email_outbox_batch(
        factory,
        worker_id="w1",
        settings=settings,
        email_provider=provider,
        retry_base_seconds=10.0,
        jitter_fn=lambda c: c,
        now_fn=lambda: clock_now[0],
    )
    assert out2.claimed == 1
    assert out2.dead_lettered == 1

    # Verify idempotency key preserved across both attempts for trans@example.com
    trans_msgs = [m for m in provider.sent_messages if m.recipient_email == "trans@example.com"]
    assert len(trans_msgs) == 2
    assert trans_msgs[0].provider_idempotency_key == trans_msgs[1].provider_idempotency_key

    # Subsequent batch at t0 + 1 hour: uncertain row is NEVER auto-retried
    clock_now[0] = t0 + timedelta(hours=1)
    out3 = await process_email_outbox_batch(
        factory,
        worker_id="w1",
        settings=settings,
        email_provider=provider,
        now_fn=lambda: clock_now[0],
    )
    assert out3.claimed == 0

    assert (
        await get_email_outbox_entry(session, organization_id=org_id, outbox_id=r_trans.id)
    ).status == EmailOutboxStatus.dead_letter
    assert (
        await get_email_outbox_entry(session, organization_id=org_id, outbox_id=r_perm.id)
    ).status == EmailOutboxStatus.dead_letter
    unc_row = await get_email_outbox_entry(session, organization_id=org_id, outbox_id=r_unc.id)
    assert unc_row.status == EmailOutboxStatus.uncertain
    assert unc_row.last_error_classification == EmailErrorClassification.uncertain


async def test_decryption_template_unexpected_exception_and_stale_lease() -> None:
    session = _new_phase4_session()
    org_id = _seed_org(session)
    factory = _make_session_factory(session)
    settings_enc = _test_settings()
    settings_wrong_key = _test_settings()  # different key -> decryption failure

    # 1. Decryption failure -> dead_letter
    inv_id = uuid4()
    bad_dec, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="reviewer_invitation",
            recipient_email="dec@example.com",
            template_id="reviewer_invitation",
            template_vars={
                "organization_name": "Acme",
                "inviter_display_name": "Priya",
                "expires_at_iso": "2026-12-09T00:00:00Z",
            },
            idempotency_key="dec:1",
            correlation_type="invitation",
            correlation_id=inv_id,
        ),
        encrypted_context_builder=lambda oid: encrypt_email_context(
            {"invitation_url": "https://app.relay.local/inv/1"},
            outbox_id=oid,
            organization_id=org_id,
            correlation_type="invitation",
            correlation_id=inv_id,
            settings=settings_enc,
        ),
    )
    out_dec = await process_email_outbox_batch(
        factory, worker_id="w1", settings=settings_wrong_key, email_provider=MockEmailProvider()
    )
    assert out_dec.dead_lettered == 1
    assert (
        await get_email_outbox_entry(session, organization_id=org_id, outbox_id=bad_dec.id)
    ).last_error_code == "DECRYPTION_FAILED"

    # 2. Template rendering failure -> dead_letter
    bad_tpl, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="organization_notification",
            recipient_email="tpl@example.com",
            template_id="unknown_template",
            template_vars={},
            idempotency_key="tpl:1",
        ),
    )
    out_tpl = await process_email_outbox_batch(
        factory, worker_id="w1", settings=settings_enc, email_provider=MockEmailProvider()
    )
    assert out_tpl.dead_lettered == 1
    assert (
        await get_email_outbox_entry(session, organization_id=org_id, outbox_id=bad_tpl.id)
    ).last_error_code == "TEMPLATE_RENDER_FAILED"

    # 3. Unexpected provider exception -> uncertain
    class _ExplodingProvider:
        provider_name = "exploding"

        async def send(
            self, message: EmailMessage, *, timeout_seconds: float = 10.0
        ) -> EmailSendResult:
            _ = message, timeout_seconds
            raise RuntimeError("Unexpected crash during send")

    exp_row, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="organization_notification",
            recipient_email="exp@example.com",
            template_id="organization_notification",
            template_vars={"organization_name": "Acme", "title": "T", "message": "M"},
            idempotency_key="exp:1",
        ),
    )
    out_exp = await process_email_outbox_batch(
        factory, worker_id="w1", settings=settings_enc, email_provider=_ExplodingProvider()
    )
    assert out_exp.uncertain == 1
    assert (
        await get_email_outbox_entry(session, organization_id=org_id, outbox_id=exp_row.id)
    ).last_error_code == "PROVIDER_UNEXPECTED_EXCEPTION"

    # 4. Stale worker fencing during provider.send()
    stale_row, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="organization_notification",
            recipient_email="stale@example.com",
            template_id="organization_notification",
            template_vars={"organization_name": "Acme", "title": "T", "message": "M"},
            idempotency_key="stale:1",
        ),
    )

    class _LeaseStealingProvider:
        provider_name = "stealer"

        async def send(
            self, message: EmailMessage, *, timeout_seconds: float = 10.0
        ) -> EmailSendResult:
            _ = message, timeout_seconds
            # Simulate maintenance reconciling expired lease to uncertain before w1 writes back
            await reconcile_expired_email_outbox_leases(
                session,
                organization_id=org_id,
                now=datetime.now(UTC) + timedelta(minutes=5),
            )
            await session.commit()
            return EmailSendResult(
                outcome=EmailDeliveryOutcome.sent, provider_name="stealer", provider_message_id="m1"
            )

    out_stale = await process_email_outbox_batch(
        factory,
        worker_id="w1",
        settings=settings_enc,
        email_provider=_LeaseStealingProvider(),
        lease_seconds=1,
    )
    assert out_stale.stale_lease_conflicts == 1
    assert (
        await get_email_outbox_entry(session, organization_id=org_id, outbox_id=stale_row.id)
    ).status == EmailOutboxStatus.uncertain

    # 5. Misconfigured/disabled provider -> claims 0 rows and leaves attempt_count == 0
    disabled_settings = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        EMAIL_PROVIDER="mock",
        _env_file=None,
    )
    no_claim_row, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="organization_notification",
            recipient_email="noclaim@example.com",
            template_id="organization_notification",
            template_vars={"organization_name": "Acme", "title": "T", "message": "M"},
            idempotency_key="noclaim:1",
        ),
    )
    out_disabled = await process_email_outbox_batch(
        factory, worker_id="w1", settings=disabled_settings, email_provider=None
    )
    assert out_disabled.claimed == 0
    fetched_nc = await get_email_outbox_entry(
        session, organization_id=org_id, outbox_id=no_claim_row.id
    )
    assert fetched_nc.status == EmailOutboxStatus.pending
    assert fetched_nc.attempt_count == 0


async def test_graceful_shutdown_cancellation_and_worker_once_integration() -> None:
    session = _new_phase4_session()
    org_id = _seed_org(session)
    factory = _make_session_factory(session)
    settings = _test_settings()

    r1, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="onboarding_welcome",
            recipient_email="stop@example.com",
            template_id="onboarding_welcome",
            template_vars={"organization_name": "Acme", "recipient_name": "Sam"},
            idempotency_key="stop:1",
        ),
    )

    stop_event = asyncio.Event()
    stop_event.set()
    stopped_outcome = await process_email_outbox_batch(
        factory,
        worker_id="w1",
        settings=settings,
        email_provider=MockEmailProvider(),
        stop_event=stop_event,
    )
    assert stopped_outcome.claimed == 0
    assert (
        await get_email_outbox_entry(session, organization_id=org_id, outbox_id=r1.id)
    ).status == EmailOutboxStatus.pending

    # Cancellation during provider.send propagates cleanly without marking sent
    class _CancellingProvider:
        provider_name = "cancelling"

        async def send(
            self, message: EmailMessage, *, timeout_seconds: float = 10.0
        ) -> EmailSendResult:
            _ = message, timeout_seconds
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await process_email_outbox_batch(
            factory, worker_id="w1", settings=settings, email_provider=_CancellingProvider()
        )
    assert (
        await get_email_outbox_entry(session, organization_id=org_id, outbox_id=r1.id)
    ).status == EmailOutboxStatus.processing

    # run_worker_once processes a new email cleanly
    r2, _ = await enqueue_email_outbox(
        session,
        EmailOutboxCreate(
            organization_id=org_id,
            email_type="onboarding_welcome",
            recipient_email="worker@example.com",
            template_id="onboarding_welcome",
            template_vars={"organization_name": "Acme", "recipient_name": "Pat"},
            idempotency_key="worker:1",
        ),
    )
    provider = MockEmailProvider()
    did_work = await run_worker_once(
        factory,
        config=WorkerConfig(organization_id=org_id),
        settings=settings,
        email_provider=provider,
    )
    assert did_work is True
    assert (
        await get_email_outbox_entry(session, organization_id=org_id, outbox_id=r2.id)
    ).status == EmailOutboxStatus.sent
