"""PostgreSQL and SQLite repository for Phase 4 transactional email outbox."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import BadRequestError, ConflictError, NotFoundError
from backend.db.runtime.tables import (
    acquire_runtime_advisory_lock,
    compute_payload_sha256,
    ensure_utc,
    is_postgresql_session,
    utcnow,
)
from backend.schemas.email import (
    EmailErrorClassification,
    EmailOutboxClaimedRecord,
    EmailOutboxCreate,
    EmailOutboxOut,
    EmailOutboxStatus,
    normalize_email_address,
)

RESEND_IDEMPOTENCY_WINDOW = timedelta(hours=24)

_FORBIDDEN_TEMPLATE_VAR_KEYS: frozenset[str] = frozenset(
    {
        "raw_token",
        "token",
        "invitation_url",
        "secret",
        "password",
        "api_key",
        "authorization",
        "bearer",
    }
)

_EMAIL_OUTBOX_METADATA = sa.MetaData()

email_outbox_table = sa.Table(
    "email_outbox",
    _EMAIL_OUTBOX_METADATA,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("organization_id", sa.Uuid(), nullable=False),
    sa.Column("email_type", sa.Text(), nullable=False),
    sa.Column("recipient_email", sa.Text(), nullable=False),
    sa.Column("template_id", sa.Text(), nullable=False),
    sa.Column("template_version", sa.Text(), nullable=False),
    sa.Column("template_vars", JSONB(), nullable=False),
    sa.Column("encrypted_context", sa.Text(), nullable=True),
    sa.Column("encryption_key_id", sa.Text(), nullable=True),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("attempt_count", sa.Integer(), nullable=False),
    sa.Column("max_attempts", sa.Integer(), nullable=False),
    sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("locked_by", sa.Text(), nullable=True),
    sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("lease_fencing_token", sa.BigInteger(), nullable=False, server_default="0"),
    sa.Column("provider_name", sa.Text(), nullable=True),
    sa.Column("provider_message_id", sa.Text(), nullable=True),
    sa.Column("provider_idempotency_key", sa.Text(), nullable=False),
    sa.Column("last_error_code", sa.Text(), nullable=True),
    sa.Column("last_error_classification", sa.Text(), nullable=True),
    sa.Column("last_error_message", sa.Text(), nullable=True),
    sa.Column("idempotency_key", sa.Text(), nullable=False),
    sa.Column("request_fingerprint", sa.Text(), nullable=False),
    sa.Column("correlation_type", sa.Text(), nullable=True),
    sa.Column("correlation_id", sa.Uuid(), nullable=True),
    sa.Column("created_by", sa.Uuid(), nullable=True),
    sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)


class StaleEmailOutboxLeaseError(ConflictError):
    """Raised when a stale worker attempts to update an outbox row with an outdated lease."""


def _as_uuid(value: Any) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def _validate_template_vars_no_secrets(template_vars: Mapping[str, Any]) -> None:
    """Reject forbidden secret keys in template_vars before any DB persistence."""
    for key in template_vars:
        if str(key).strip().lower() in _FORBIDDEN_TEMPLATE_VAR_KEYS:
            raise BadRequestError(
                f"Template variable '{key}' is forbidden in email outbox persistence."
            )


def compute_email_outbox_fingerprint(payload: EmailOutboxCreate) -> str:
    """Compute canonical SHA-256 fingerprint for idempotency conflict detection."""
    return compute_payload_sha256(
        {
            "email_type": payload.email_type,
            "recipient_email": payload.recipient_email,
            "template_id": payload.template_id,
            "template_version": payload.template_version,
            "template_vars": payload.template_vars,
            "correlation_type": payload.correlation_type,
            "correlation_id": str(payload.correlation_id) if payload.correlation_id else None,
        }
    )


def row_to_email_outbox_out(row: Mapping[str, Any]) -> EmailOutboxOut:
    """Map a DB row to sanitized EmailOutboxOut (never exposes encrypted_context)."""
    raw_err_class = row.get("last_error_classification")
    return EmailOutboxOut(
        id=_as_uuid(row["id"]),
        organization_id=_as_uuid(row["organization_id"]),
        email_type=str(row["email_type"]),
        recipient_email=str(row["recipient_email"]),
        template_id=str(row["template_id"]),
        template_version=str(row["template_version"]),
        template_vars=dict(row.get("template_vars") or {}),
        status=EmailOutboxStatus(str(row["status"])),
        attempt_count=int(row["attempt_count"]),
        max_attempts=int(row["max_attempts"]),
        next_attempt_at=ensure_utc(row["next_attempt_at"]),  # type: ignore[arg-type]
        last_attempt_at=(
            ensure_utc(row["last_attempt_at"]) if row.get("last_attempt_at") is not None else None
        ),
        provider_name=str(row["provider_name"]) if row.get("provider_name") is not None else None,
        provider_message_id=(
            str(row["provider_message_id"]) if row.get("provider_message_id") is not None else None
        ),
        last_error_code=(
            str(row["last_error_code"]) if row.get("last_error_code") is not None else None
        ),
        last_error_classification=(
            EmailErrorClassification(str(raw_err_class)) if raw_err_class is not None else None
        ),
        last_error_message=(
            str(row["last_error_message"]) if row.get("last_error_message") is not None else None
        ),
        idempotency_key=str(row["idempotency_key"]),
        correlation_type=(
            str(row["correlation_type"]) if row.get("correlation_type") is not None else None
        ),
        correlation_id=(
            _as_uuid(row["correlation_id"]) if row.get("correlation_id") is not None else None
        ),
        has_encrypted_context=row.get("encrypted_context") is not None,
        sent_at=ensure_utc(row["sent_at"]) if row.get("sent_at") is not None else None,
        created_at=ensure_utc(row["created_at"]),  # type: ignore[arg-type]
        updated_at=ensure_utc(row["updated_at"]),  # type: ignore[arg-type]
    )


def _row_to_claimed_record(row: Mapping[str, Any]) -> EmailOutboxClaimedRecord:
    return EmailOutboxClaimedRecord(
        outbox=row_to_email_outbox_out(row),
        lease_fencing_token=int(row["lease_fencing_token"]),
        provider_idempotency_key=str(row["provider_idempotency_key"]),
        request_fingerprint=str(row["request_fingerprint"]),
        encrypted_context=(
            str(row["encrypted_context"]) if row.get("encrypted_context") is not None else None
        ),
        encryption_key_id=(
            str(row["encryption_key_id"]) if row.get("encryption_key_id") is not None else None
        ),
    )


async def enqueue_email_outbox(
    session: AsyncSession,
    payload: EmailOutboxCreate,
    *,
    created_by: UUID | None = None,
    outbox_id: UUID | None = None,
    encrypted_context_builder: Callable[[UUID], tuple[str, str]] | None = None,
    now: datetime | None = None,
) -> tuple[EmailOutboxOut, bool]:
    """Transactionally enqueue an email outbox record with durable idempotency.

    Returns ``(outbox_entry, created)``. If ``(organization_id, idempotency_key)`` already
    exists with an identical ``request_fingerprint``, returns ``(existing, False)``.
    If the fingerprint differs, raises ``ConflictError``.
    """
    _validate_template_vars_no_secrets(payload.template_vars)
    if (payload.correlation_type is None) != (payload.correlation_id is None):
        raise BadRequestError("correlation_type and correlation_id must be provided together.")
    if (payload.encrypted_context is None) != (payload.encryption_key_id is None):
        raise BadRequestError("encrypted_context and encryption_key_id must be provided together.")

    ts = ensure_utc(now) or utcnow()
    normalized_recipient = normalize_email_address(payload.recipient_email)
    fingerprint = compute_email_outbox_fingerprint(payload)

    await acquire_runtime_advisory_lock(
        session,
        namespace="email_outbox",
        scope_key=f"{payload.organization_id}:{payload.idempotency_key}",
    )

    existing = (
        (
            await session.execute(
                sa.select(email_outbox_table).where(
                    email_outbox_table.c.organization_id == payload.organization_id,
                    email_outbox_table.c.idempotency_key == payload.idempotency_key,
                )
            )
        )
        .mappings()
        .first()
    )
    if existing is not None:
        if str(existing["request_fingerprint"]) != fingerprint:
            raise ConflictError(
                f"idempotency_key '{payload.idempotency_key}' was already used with a "
                "different email payload."
            )
        return row_to_email_outbox_out(existing), False

    resolved_id = outbox_id or uuid4()
    enc_ctx = payload.encrypted_context
    enc_key_id = payload.encryption_key_id
    if encrypted_context_builder is not None:
        enc_ctx, enc_key_id = encrypted_context_builder(resolved_id)

    provider_idem = payload.provider_idempotency_key or f"relay:{resolved_id}"
    if len(provider_idem) > 256:
        raise BadRequestError("provider_idempotency_key must not exceed 256 characters.")

    try:
        inserted = (
            (
                await session.execute(
                    sa.insert(email_outbox_table)
                    .values(
                        id=resolved_id,
                        organization_id=payload.organization_id,
                        email_type=payload.email_type,
                        recipient_email=normalized_recipient,
                        template_id=payload.template_id,
                        template_version=payload.template_version,
                        template_vars=dict(payload.template_vars),
                        encrypted_context=enc_ctx,
                        encryption_key_id=enc_key_id,
                        status=EmailOutboxStatus.pending.value,
                        attempt_count=0,
                        max_attempts=payload.max_attempts,
                        next_attempt_at=ts,
                        last_attempt_at=None,
                        locked_by=None,
                        locked_at=None,
                        lease_expires_at=None,
                        lease_fencing_token=0,
                        provider_name=None,
                        provider_message_id=None,
                        provider_idempotency_key=provider_idem,
                        last_error_code=None,
                        last_error_classification=None,
                        last_error_message=None,
                        idempotency_key=payload.idempotency_key,
                        request_fingerprint=fingerprint,
                        correlation_type=payload.correlation_type,
                        correlation_id=payload.correlation_id,
                        created_by=created_by,
                        sent_at=None,
                        created_at=ts,
                        updated_at=ts,
                    )
                    .returning(email_outbox_table)
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError as exc:
        orig = getattr(exc, "orig", None)
        constraint = getattr(orig, "constraint_name", None)
        sqlstate = getattr(orig, "sqlstate", None)
        if constraint != "uq_email_outbox_org_idempotency" and sqlstate != "23505":
            raise
        existing_race = (
            (
                await session.execute(
                    sa.select(email_outbox_table).where(
                        email_outbox_table.c.organization_id == payload.organization_id,
                        email_outbox_table.c.idempotency_key == payload.idempotency_key,
                    )
                )
            )
            .mappings()
            .first()
        )
        if existing_race is not None:
            if str(existing_race["request_fingerprint"]) != fingerprint:
                raise ConflictError(
                    f"idempotency_key '{payload.idempotency_key}' was already used with a "
                    "different email payload."
                ) from exc
            return row_to_email_outbox_out(existing_race), False
        raise

    return row_to_email_outbox_out(inserted), True


async def claim_next_email_outbox_batch(
    session: AsyncSession,
    *,
    worker_id: str,
    batch_size: int = 10,
    lease_seconds: float = 60.0,
    organization_id: UUID | None = None,
    now: datetime | None = None,
) -> list[EmailOutboxClaimedRecord]:
    """Claim due or lease-expired outbox entries via FOR UPDATE SKIP LOCKED."""
    if batch_size < 1:
        raise BadRequestError("batch_size must be at least 1.")
    ts = ensure_utc(now) or utcnow()
    lease_until = ts + timedelta(seconds=lease_seconds)

    eligible_clause = sa.and_(
        email_outbox_table.c.status.in_(
            (EmailOutboxStatus.pending.value, EmailOutboxStatus.retry_scheduled.value)
        ),
        email_outbox_table.c.next_attempt_at <= ts,
    )

    where_clauses: list[Any] = [
        eligible_clause,
        email_outbox_table.c.attempt_count < email_outbox_table.c.max_attempts,
    ]
    if organization_id is not None:
        where_clauses.append(email_outbox_table.c.organization_id == organization_id)

    stmt = (
        sa.select(email_outbox_table)
        .where(*where_clauses)
        .order_by(
            email_outbox_table.c.next_attempt_at.asc(),
            email_outbox_table.c.created_at.asc(),
            email_outbox_table.c.id.asc(),
        )
        .limit(batch_size)
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update(skip_locked=True)

    candidates = (await session.execute(stmt)).mappings().all()
    claimed: list[EmailOutboxClaimedRecord] = []
    for candidate in candidates:
        current_token = int(candidate["lease_fencing_token"])
        update_clauses: list[Any] = [
            email_outbox_table.c.id == candidate["id"],
            email_outbox_table.c.organization_id == candidate["organization_id"],
            email_outbox_table.c.status == candidate["status"],
            email_outbox_table.c.lease_fencing_token == current_token,
        ]
        updated = (
            (
                await session.execute(
                    sa.update(email_outbox_table)
                    .where(*update_clauses)
                    .values(
                        status=EmailOutboxStatus.processing.value,
                        attempt_count=int(candidate["attempt_count"]) + 1,
                        last_attempt_at=ts,
                        locked_by=worker_id,
                        locked_at=ts,
                        lease_expires_at=lease_until,
                        lease_fencing_token=current_token + 1,
                        updated_at=ts,
                    )
                    .returning(email_outbox_table)
                )
            )
            .mappings()
            .first()
        )
        if updated is not None:
            claimed.append(_row_to_claimed_record(updated))
    return claimed


async def _require_fenced_processing_row(
    session: AsyncSession,
    *,
    organization_id: UUID,
    outbox_id: UUID,
    expected_worker_id: str,
    expected_fencing_token: int,
) -> Mapping[str, Any]:
    stmt = sa.select(email_outbox_table).where(
        email_outbox_table.c.id == outbox_id,
        email_outbox_table.c.organization_id == organization_id,
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().first()
    if row is None:
        raise NotFoundError(f"Email outbox entry {outbox_id} was not found.")
    if (
        str(row["status"]) != EmailOutboxStatus.processing.value
        or row["locked_by"] != expected_worker_id
        or int(row["lease_fencing_token"]) != expected_fencing_token
    ):
        raise StaleEmailOutboxLeaseError(
            f"Stale lease for email outbox {outbox_id} (worker={expected_worker_id}, "
            f"token={expected_fencing_token})."
        )
    return row


async def mark_email_outbox_sent(
    session: AsyncSession,
    *,
    organization_id: UUID,
    outbox_id: UUID,
    expected_worker_id: str,
    expected_fencing_token: int,
    provider_name: str,
    provider_message_id: str | None,
    now: datetime | None = None,
) -> EmailOutboxOut:
    """Mark an outbox row as sent and immediately wipe any ephemeral encrypted_context."""
    ts = ensure_utc(now) or utcnow()
    await _require_fenced_processing_row(
        session,
        organization_id=organization_id,
        outbox_id=outbox_id,
        expected_worker_id=expected_worker_id,
        expected_fencing_token=expected_fencing_token,
    )
    updated = (
        (
            await session.execute(
                sa.update(email_outbox_table)
                .where(
                    email_outbox_table.c.id == outbox_id,
                    email_outbox_table.c.organization_id == organization_id,
                    email_outbox_table.c.lease_fencing_token == expected_fencing_token,
                )
                .values(
                    status=EmailOutboxStatus.sent.value,
                    provider_name=provider_name,
                    provider_message_id=provider_message_id,
                    last_error_code=None,
                    last_error_classification=None,
                    last_error_message=None,
                    encrypted_context=None,
                    encryption_key_id=None,
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    sent_at=ts,
                    updated_at=ts,
                )
                .returning(email_outbox_table)
            )
        )
        .mappings()
        .one()
    )
    return row_to_email_outbox_out(updated)


async def mark_email_outbox_dead_letter(
    session: AsyncSession,
    *,
    organization_id: UUID,
    outbox_id: UUID,
    expected_worker_id: str,
    expected_fencing_token: int,
    error_code: str,
    error_classification: EmailErrorClassification,
    error_message: str,
    provider_name: str | None = None,
    now: datetime | None = None,
) -> EmailOutboxOut:
    """Move an outbox row to terminal dead_letter and wipe encrypted_context."""
    ts = ensure_utc(now) or utcnow()
    await _require_fenced_processing_row(
        session,
        organization_id=organization_id,
        outbox_id=outbox_id,
        expected_worker_id=expected_worker_id,
        expected_fencing_token=expected_fencing_token,
    )
    updated = (
        (
            await session.execute(
                sa.update(email_outbox_table)
                .where(
                    email_outbox_table.c.id == outbox_id,
                    email_outbox_table.c.organization_id == organization_id,
                    email_outbox_table.c.lease_fencing_token == expected_fencing_token,
                )
                .values(
                    status=EmailOutboxStatus.dead_letter.value,
                    provider_name=provider_name,
                    last_error_code=error_code,
                    last_error_classification=error_classification.value,
                    last_error_message=error_message[:1000],
                    encrypted_context=None,
                    encryption_key_id=None,
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    updated_at=ts,
                )
                .returning(email_outbox_table)
            )
        )
        .mappings()
        .one()
    )
    return row_to_email_outbox_out(updated)


async def mark_email_outbox_retry_scheduled(
    session: AsyncSession,
    *,
    organization_id: UUID,
    outbox_id: UUID,
    expected_worker_id: str,
    expected_fencing_token: int,
    error_code: str,
    error_message: str,
    next_attempt_at: datetime,
    provider_name: str | None = None,
    now: datetime | None = None,
) -> EmailOutboxOut:
    """Schedule bounded transient retry, or transition to dead_letter if attempts exhausted."""
    ts = ensure_utc(now) or utcnow()
    row = await _require_fenced_processing_row(
        session,
        organization_id=organization_id,
        outbox_id=outbox_id,
        expected_worker_id=expected_worker_id,
        expected_fencing_token=expected_fencing_token,
    )
    if int(row["attempt_count"]) >= int(row["max_attempts"]):
        return await mark_email_outbox_dead_letter(
            session,
            organization_id=organization_id,
            outbox_id=outbox_id,
            expected_worker_id=expected_worker_id,
            expected_fencing_token=expected_fencing_token,
            error_code="EMAIL_RETRIES_EXHAUSTED",
            error_classification=EmailErrorClassification.transient,
            error_message=error_message,
            provider_name=provider_name,
            now=ts,
        )

    updated = (
        (
            await session.execute(
                sa.update(email_outbox_table)
                .where(
                    email_outbox_table.c.id == outbox_id,
                    email_outbox_table.c.organization_id == organization_id,
                    email_outbox_table.c.lease_fencing_token == expected_fencing_token,
                )
                .values(
                    status=EmailOutboxStatus.retry_scheduled.value,
                    provider_name=provider_name,
                    last_error_code=error_code,
                    last_error_classification=EmailErrorClassification.transient.value,
                    last_error_message=error_message[:1000],
                    next_attempt_at=ensure_utc(next_attempt_at),
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    updated_at=ts,
                )
                .returning(email_outbox_table)
            )
        )
        .mappings()
        .one()
    )
    return row_to_email_outbox_out(updated)


async def mark_email_outbox_uncertain(
    session: AsyncSession,
    *,
    organization_id: UUID,
    outbox_id: UUID,
    expected_worker_id: str,
    expected_fencing_token: int,
    error_code: str,
    error_message: str,
    provider_name: str | None = None,
    provider_message_id: str | None = None,
    now: datetime | None = None,
) -> EmailOutboxOut:
    """Record uncertain provider outcome; halts auto-retry and retains encrypted_context."""
    ts = ensure_utc(now) or utcnow()
    await _require_fenced_processing_row(
        session,
        organization_id=organization_id,
        outbox_id=outbox_id,
        expected_worker_id=expected_worker_id,
        expected_fencing_token=expected_fencing_token,
    )
    updated = (
        (
            await session.execute(
                sa.update(email_outbox_table)
                .where(
                    email_outbox_table.c.id == outbox_id,
                    email_outbox_table.c.organization_id == organization_id,
                    email_outbox_table.c.lease_fencing_token == expected_fencing_token,
                )
                .values(
                    status=EmailOutboxStatus.uncertain.value,
                    provider_name=provider_name,
                    provider_message_id=provider_message_id,
                    last_error_code=error_code,
                    last_error_classification=EmailErrorClassification.uncertain.value,
                    last_error_message=error_message[:1000],
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    updated_at=ts,
                )
                .returning(email_outbox_table)
            )
        )
        .mappings()
        .one()
    )
    return row_to_email_outbox_out(updated)


async def reconcile_expired_email_outbox_leases(
    session: AsyncSession,
    *,
    limit: int = 50,
    organization_id: UUID | None = None,
    now: datetime | None = None,
) -> int:
    """Transition expired processing rows to uncertain, retaining encrypted_context.

    Because an expired lease cannot prove from persisted state alone whether the crashed
    worker already dispatched the email to the provider, expired processing rows are
    never automatically re-sent; they move to 'uncertain' with fencing token incremented.
    """
    ts = ensure_utc(now) or utcnow()
    where_clauses: list[Any] = [
        email_outbox_table.c.status == EmailOutboxStatus.processing.value,
        email_outbox_table.c.lease_expires_at.is_not(None),
        email_outbox_table.c.lease_expires_at <= ts,
    ]
    if organization_id is not None:
        where_clauses.append(email_outbox_table.c.organization_id == organization_id)

    stmt = (
        sa.select(email_outbox_table)
        .where(*where_clauses)
        .order_by(email_outbox_table.c.lease_expires_at.asc(), email_outbox_table.c.id.asc())
        .limit(limit)
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update(skip_locked=True)

    candidates = (await session.execute(stmt)).mappings().all()
    resolved = 0
    for row in candidates:
        cur_token = int(row["lease_fencing_token"])
        updated = (
            (
                await session.execute(
                    sa.update(email_outbox_table)
                    .where(
                        email_outbox_table.c.id == row["id"],
                        email_outbox_table.c.organization_id == row["organization_id"],
                        email_outbox_table.c.status == EmailOutboxStatus.processing.value,
                        email_outbox_table.c.lease_fencing_token == cur_token,
                    )
                    .values(
                        status=EmailOutboxStatus.uncertain.value,
                        last_error_code="WORKER_LEASE_EXPIRED_UNCERTAIN",
                        last_error_classification=EmailErrorClassification.uncertain.value,
                        last_error_message=(
                            "Worker lease expired while processing; delivery outcome is uncertain."
                        ),
                        locked_by=None,
                        locked_at=None,
                        lease_expires_at=None,
                        lease_fencing_token=cur_token + 1,
                        updated_at=ts,
                    )
                    .returning(email_outbox_table.c.id)
                )
            )
            .mappings()
            .first()
        )
        if updated is not None:
            resolved += 1
    return resolved


async def cancel_email_outbox_rows_for_correlation(
    session: AsyncSession,
    *,
    organization_id: UUID,
    correlation_type: str,
    correlation_id: UUID,
    reason: str = "Correlated resource closed or rotated.",
    include_uncertain: bool = True,
    now: datetime | None = None,
) -> int:
    """Cancel active outbox rows for a correlation and wipe encrypted_context."""
    ts = ensure_utc(now) or utcnow()
    cancellable: tuple[str, ...] = (
        (
            EmailOutboxStatus.pending.value,
            EmailOutboxStatus.retry_scheduled.value,
            EmailOutboxStatus.uncertain.value,
        )
        if include_uncertain
        else (
            EmailOutboxStatus.pending.value,
            EmailOutboxStatus.retry_scheduled.value,
        )
    )
    updated = (
        (
            await session.execute(
                sa.update(email_outbox_table)
                .where(
                    email_outbox_table.c.organization_id == organization_id,
                    email_outbox_table.c.correlation_type == correlation_type,
                    email_outbox_table.c.correlation_id == correlation_id,
                    email_outbox_table.c.status.in_(cancellable),
                )
                .values(
                    status=EmailOutboxStatus.cancelled.value,
                    last_error_code="OUTBOX_CANCELLED",
                    last_error_message=reason[:1000],
                    encrypted_context=None,
                    encryption_key_id=None,
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    updated_at=ts,
                )
                .returning(email_outbox_table.c.id)
            )
        )
        .mappings()
        .all()
    )
    return len(updated)


async def retry_email_outbox_entry(
    session: AsyncSession,
    *,
    organization_id: UUID,
    outbox_id: UUID,
    actor_kind: Literal["user", "system"],
    actor_user_id: UUID | None = None,
    confirm_uncertain_retry: bool = False,
    now: datetime | None = None,
) -> EmailOutboxOut:
    """Authorized retry for eligible failed/dead_letter or bounded-window uncertain rows.

    Enforces:
    - Strict organization_id scoping and explicit actor_kind separation.
    - Invitation dead_letter/failed rows whose encrypted_context was cleared cannot be retried;
      caller must use the invitation resend flow with token rotation.
    - Uncertain rows require ``confirm_uncertain_retry=True`` and must still be within Resend's
      24-hour idempotency window, reusing the exact same ``provider_idempotency_key``.
    """
    if actor_kind == "user" and actor_user_id is None:
        raise BadRequestError("actor_user_id is required when actor_kind='user'.")
    ts = ensure_utc(now) or utcnow()

    stmt = sa.select(email_outbox_table).where(
        email_outbox_table.c.id == outbox_id,
        email_outbox_table.c.organization_id == organization_id,
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().first()
    if row is None:
        raise NotFoundError(f"Email outbox entry {outbox_id} was not found.")

    status_val = EmailOutboxStatus(str(row["status"]))
    if status_val in (
        EmailOutboxStatus.pending,
        EmailOutboxStatus.processing,
        EmailOutboxStatus.retry_scheduled,
        EmailOutboxStatus.sent,
        EmailOutboxStatus.cancelled,
    ):
        raise ConflictError(f"Cannot retry email outbox entry in status '{status_val.value}'.")

    is_invitation = row.get("correlation_type") == "invitation"
    if status_val in (EmailOutboxStatus.dead_letter, EmailOutboxStatus.failed):
        if is_invitation or row.get("encrypted_context") is None and is_invitation:
            raise ConflictError(
                "Invitation outbox record is terminal and its encrypted context was cleared; "
                "use the secure invitation resend flow to rotate the token."
            )
    elif status_val == EmailOutboxStatus.uncertain:
        if not confirm_uncertain_retry:
            raise ConflictError(
                "Uncertain email delivery requires explicit confirm_uncertain_retry=True."
            )
        last_attempt = (
            ensure_utc(row["last_attempt_at"]) if row.get("last_attempt_at") is not None else None
        )
        if last_attempt is None or (ts - last_attempt) > RESEND_IDEMPOTENCY_WINDOW:
            raise ConflictError(
                "Provider 24-hour idempotency window has elapsed for this uncertain delivery; "
                "use secure invitation resend with token rotation or resolve manually."
            )
        if is_invitation and row.get("encrypted_context") is None:
            raise ConflictError(
                "Invitation encrypted context is unavailable; use secure invitation resend."
            )

    updated = (
        (
            await session.execute(
                sa.update(email_outbox_table)
                .where(
                    email_outbox_table.c.id == outbox_id,
                    email_outbox_table.c.organization_id == organization_id,
                )
                .values(
                    status=EmailOutboxStatus.pending.value,
                    attempt_count=0,
                    next_attempt_at=ts,
                    locked_by=None,
                    locked_at=None,
                    lease_expires_at=None,
                    updated_at=ts,
                )
                .returning(email_outbox_table)
            )
        )
        .mappings()
        .one()
    )
    return row_to_email_outbox_out(updated)


async def resolve_uncertain_email_outbox_entry(
    session: AsyncSession,
    *,
    organization_id: UUID,
    outbox_id: UUID,
    resolution: Literal["sent", "dead_letter"],
    actor_kind: Literal["user", "system"],
    actor_user_id: UUID | None = None,
    provider_message_id: str | None = None,
    reason: str | None = None,
    now: datetime | None = None,
) -> EmailOutboxOut:
    """Resolve an uncertain outbox row to sent or dead_letter and wipe encrypted_context."""
    if actor_kind == "user" and actor_user_id is None:
        raise BadRequestError("actor_user_id is required when actor_kind='user'.")
    ts = ensure_utc(now) or utcnow()

    stmt = sa.select(email_outbox_table).where(
        email_outbox_table.c.id == outbox_id,
        email_outbox_table.c.organization_id == organization_id,
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().first()
    if row is None:
        raise NotFoundError(f"Email outbox entry {outbox_id} was not found.")
    if str(row["status"]) != EmailOutboxStatus.uncertain.value:
        raise ConflictError(
            f"Only 'uncertain' outbox entries can be resolved (found '{row['status']}')."
        )

    values: dict[str, Any] = {
        "status": resolution,
        "encrypted_context": None,
        "encryption_key_id": None,
        "locked_by": None,
        "locked_at": None,
        "lease_expires_at": None,
        "updated_at": ts,
    }
    if resolution == EmailOutboxStatus.sent.value:
        values["sent_at"] = ts
        if provider_message_id is not None:
            values["provider_message_id"] = provider_message_id
        values["last_error_code"] = None
        values["last_error_classification"] = None
        values["last_error_message"] = None
    else:
        values["last_error_code"] = "UNCERTAIN_DELIVERY_ABANDONED"
        values["last_error_classification"] = EmailErrorClassification.uncertain.value
        values["last_error_message"] = (reason or "Uncertain delivery marked dead_letter.")[:1000]

    updated = (
        (
            await session.execute(
                sa.update(email_outbox_table)
                .where(
                    email_outbox_table.c.id == outbox_id,
                    email_outbox_table.c.organization_id == organization_id,
                )
                .values(**values)
                .returning(email_outbox_table)
            )
        )
        .mappings()
        .one()
    )
    return row_to_email_outbox_out(updated)


async def get_email_outbox_entry(
    session: AsyncSession,
    *,
    organization_id: UUID,
    outbox_id: UUID,
) -> EmailOutboxOut:
    """Fetch a single sanitized outbox entry scoped strictly to organization_id."""
    row = (
        (
            await session.execute(
                sa.select(email_outbox_table).where(
                    email_outbox_table.c.id == outbox_id,
                    email_outbox_table.c.organization_id == organization_id,
                )
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Email outbox entry {outbox_id} was not found.")
    return row_to_email_outbox_out(row)


async def list_email_outbox_entries(
    session: AsyncSession,
    *,
    organization_id: UUID,
    status: EmailOutboxStatus | None = None,
    correlation_type: str | None = None,
    correlation_id: UUID | None = None,
    limit: int = 50,
) -> list[EmailOutboxOut]:
    """List sanitized outbox entries scoped strictly to organization_id."""
    clauses: list[Any] = [email_outbox_table.c.organization_id == organization_id]
    if status is not None:
        clauses.append(email_outbox_table.c.status == status.value)
    if correlation_type is not None:
        clauses.append(email_outbox_table.c.correlation_type == correlation_type)
    if correlation_id is not None:
        clauses.append(email_outbox_table.c.correlation_id == correlation_id)

    rows = (
        (
            await session.execute(
                sa.select(email_outbox_table)
                .where(*clauses)
                .order_by(email_outbox_table.c.created_at.desc())
                .limit(max(1, min(limit, 200)))
            )
        )
        .mappings()
        .all()
    )
    return [row_to_email_outbox_out(r) for r in rows]


async def list_email_outbox_entries_paginated(
    session: AsyncSession,
    *,
    organization_id: UUID,
    status: EmailOutboxStatus | None = None,
    correlation_type: str | None = None,
    correlation_id: UUID | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[EmailOutboxOut], int]:
    """List sanitized outbox entries with total count scoped strictly to organization_id."""
    clauses: list[Any] = [email_outbox_table.c.organization_id == organization_id]
    if status is not None:
        clauses.append(email_outbox_table.c.status == status.value)
    if correlation_type is not None:
        clauses.append(email_outbox_table.c.correlation_type == correlation_type)
    if correlation_id is not None:
        clauses.append(email_outbox_table.c.correlation_id == correlation_id)

    bounded_limit = max(1, min(limit, 100))
    bounded_offset = max(0, offset)
    total = int(
        (
            await session.execute(
                sa.select(sa.func.count()).select_from(email_outbox_table).where(*clauses)
            )
        ).scalar_one()
    )
    rows = (
        (
            await session.execute(
                sa.select(email_outbox_table)
                .where(*clauses)
                .order_by(email_outbox_table.c.created_at.desc(), email_outbox_table.c.id.desc())
                .limit(bounded_limit)
                .offset(bounded_offset)
            )
        )
        .mappings()
        .all()
    )
    return [row_to_email_outbox_out(r) for r in rows], total


async def get_email_outbox_observability(
    session: AsyncSession,
    *,
    organization_id: UUID,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute safe operational outbox metrics scoped strictly to organization_id."""
    ts = ensure_utc(now) or utcnow()
    rows = (
        (
            await session.execute(
                sa.select(
                    email_outbox_table.c.status,
                    email_outbox_table.c.attempt_count,
                    email_outbox_table.c.created_at,
                ).where(email_outbox_table.c.organization_id == organization_id)
            )
        )
        .mappings()
        .all()
    )
    counts: dict[str, int] = {s.value: 0 for s in EmailOutboxStatus}
    total_attempts = 0
    oldest_pending: datetime | None = None
    for row in rows:
        st = str(row["status"])
        counts[st] = counts.get(st, 0) + 1
        total_attempts += int(row["attempt_count"])
        if st in (EmailOutboxStatus.pending.value, EmailOutboxStatus.retry_scheduled.value):
            created = ensure_utc(row["created_at"])
            if created is not None and (oldest_pending is None or created < oldest_pending):
                oldest_pending = created

    oldest_age = (
        max(0.0, (ts - oldest_pending).total_seconds()) if oldest_pending is not None else None
    )
    return {
        "organization_id": organization_id,
        "total_count": len(rows),
        "counts_by_status": counts,
        "uncertain_count": counts.get(EmailOutboxStatus.uncertain.value, 0),
        "dead_letter_count": counts.get(EmailOutboxStatus.dead_letter.value, 0),
        "total_attempts": total_attempts,
        "oldest_pending_age_seconds": oldest_age,
    }


async def count_active_rows_for_encryption_key(
    session: AsyncSession,
    *,
    encryption_key_id: str,
) -> int:
    """Count active/recoverable rows still referencing an encryption_key_id before retirement."""
    active_statuses = (
        EmailOutboxStatus.pending.value,
        EmailOutboxStatus.processing.value,
        EmailOutboxStatus.retry_scheduled.value,
        EmailOutboxStatus.uncertain.value,
    )
    count = await session.execute(
        sa.select(sa.func.count())
        .select_from(email_outbox_table)
        .where(
            email_outbox_table.c.encryption_key_id == encryption_key_id,
            email_outbox_table.c.encrypted_context.is_not(None),
            email_outbox_table.c.status.in_(active_statuses),
        )
    )
    return int(count.scalar_one())


async def rotate_email_outbox_encryption_key(
    session: AsyncSession,
    *,
    source_key_id: str,
    target_key_id: str,
    reencrypt_fn: Callable[[UUID, UUID, str | None, UUID | None, str], str],
    batch_size: int = 50,
    now: datetime | None = None,
) -> int:
    """Re-encrypt pending/retry_scheduled/uncertain rows from source_key_id to target_key_id."""
    if source_key_id == target_key_id:
        raise BadRequestError("source_key_id and target_key_id must differ.")
    ts = ensure_utc(now) or utcnow()
    rotatable_statuses = (
        EmailOutboxStatus.pending.value,
        EmailOutboxStatus.retry_scheduled.value,
        EmailOutboxStatus.uncertain.value,
    )
    stmt = (
        sa.select(email_outbox_table)
        .where(
            email_outbox_table.c.encryption_key_id == source_key_id,
            email_outbox_table.c.encrypted_context.is_not(None),
            email_outbox_table.c.status.in_(rotatable_statuses),
        )
        .limit(batch_size)
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update(skip_locked=True)

    rows = (await session.execute(stmt)).mappings().all()
    rotated = 0
    for row in rows:
        new_ciphertext = reencrypt_fn(
            _as_uuid(row["id"]),
            _as_uuid(row["organization_id"]),
            str(row["correlation_type"]) if row.get("correlation_type") is not None else None,
            _as_uuid(row["correlation_id"]) if row.get("correlation_id") is not None else None,
            str(row["encrypted_context"]),
        )
        res = await session.execute(
            sa.update(email_outbox_table)
            .where(
                email_outbox_table.c.id == row["id"],
                email_outbox_table.c.organization_id == row["organization_id"],
                email_outbox_table.c.encryption_key_id == source_key_id,
                email_outbox_table.c.status.in_(rotatable_statuses),
            )
            .values(
                encrypted_context=new_ciphertext,
                encryption_key_id=target_key_id,
                updated_at=ts,
            )
            .returning(email_outbox_table.c.id)
        )
        if res.mappings().first() is not None:
            rotated += 1
    return rotated
