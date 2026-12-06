"""PostgreSQL repository and transactional lifecycle for Reviewer invitations (Phase 3)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import zlib
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy import Column, DateTime, ForeignKey, MetaData, Table, Text, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import VerifiedJwtIdentity
from backend.core.errors import ConflictError, ForbiddenError, NotFoundError
from backend.db.documents import clients_table, user_profiles_table
from backend.db.email_outbox import cancel_email_outbox_rows_for_correlation
from backend.db.memberships import (
    create_organization_membership,
    organization_memberships_table,
)
from backend.db.runtime.tables import ensure_utc, utcnow
from backend.db.tenancy import is_postgresql_session
from backend.schemas.invitation import (
    InvitationAcceptOut,
    InvitationAuthFlowCreateOut,
    InvitationAuthFlowRedeemOut,
    InvitationDeliveryStatus,
    InvitationInspectOut,
    InvitationListOut,
    InvitationStatus,
    OrganizationInvitationOut,
    mask_invitation_email,
    normalize_invitation_email,
)
from backend.schemas.membership import BusinessRole, MembershipStatus, OrganizationMembership

_METADATA = MetaData()

organization_invitations_table = Table(
    "organization_invitations",
    _METADATA,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column(
        "organization_id",
        PG_UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("invited_email", Text, nullable=False),
    Column(
        "invited_by",
        PG_UUID(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("invited_role", Text, nullable=False),
    Column("token_hash", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("accepted_at", DateTime(timezone=True), nullable=True),
    Column(
        "accepted_by",
        PG_UUID(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    Column("cancelled_at", DateTime(timezone=True), nullable=True),
    Column("delivery_status", Text, nullable=False),
    Column("delivery_error", Text, nullable=True),
    Column("last_sent_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

invitation_auth_flows_table = Table(
    "invitation_auth_flows",
    _METADATA,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column(
        "invitation_id",
        PG_UUID(as_uuid=True),
        ForeignKey("organization_invitations.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("flow_hash", Text, nullable=False),
    Column("token_hash_snapshot", Text, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("consumed_at", DateTime(timezone=True), nullable=True),
    Column(
        "consumed_by",
        PG_UUID(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    Column("accept_proof_hash", Text, nullable=True),
    Column("accept_used_at", DateTime(timezone=True), nullable=True),
)


def _as_uuid(value: Any) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def generate_invitation_token() -> str:
    """Generate a URL-safe cryptographic token with >= 256 bits of entropy."""
    return secrets.token_urlsafe(32)


def hash_invitation_token(raw_token: str) -> str:
    """Compute SHA-256 hex digest of an invitation token (never store plaintext)."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _effective_status(row: Any, *, now: datetime) -> InvitationStatus:
    raw = InvitationStatus(str(row["status"]))
    if raw == InvitationStatus.pending and ensure_utc(row["expires_at"]) <= now:
        return InvitationStatus.expired
    return raw


def _row_to_invitation(row: Any, *, now: datetime | None = None) -> OrganizationInvitationOut:
    ref_now = now or utcnow()
    return OrganizationInvitationOut(
        id=_as_uuid(row["id"]),
        organization_id=_as_uuid(row["organization_id"]),
        invited_email=str(row["invited_email"]),
        invited_by=_as_uuid(row["invited_by"]),
        invited_role=BusinessRole(str(row["invited_role"])),
        status=_effective_status(row, now=ref_now),
        expires_at=ensure_utc(row["expires_at"]),
        accepted_at=ensure_utc(row["accepted_at"]) if row["accepted_at"] is not None else None,
        accepted_by=_as_uuid(row["accepted_by"]) if row["accepted_by"] is not None else None,
        cancelled_at=ensure_utc(row["cancelled_at"]) if row["cancelled_at"] is not None else None,
        delivery_status=InvitationDeliveryStatus(str(row["delivery_status"])),
        delivery_error=str(row["delivery_error"]) if row["delivery_error"] is not None else None,
        last_sent_at=ensure_utc(row["last_sent_at"]) if row["last_sent_at"] is not None else None,
        created_at=ensure_utc(row["created_at"]),
        updated_at=ensure_utc(row["updated_at"]),
    )


async def _acquire_invitation_lock(
    session: AsyncSession,
    *,
    organization_id: UUID,
    key_suffix: str,
) -> None:
    if not is_postgresql_session(session):
        return
    lock_key = zlib.crc32(f"inv:{organization_id}:{key_suffix}".encode()) & 0x7FFFFFFF
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": lock_key})


async def _require_active_client_owner(
    session: AsyncSession,
    *,
    user_id: UUID,
    organization_id: UUID,
) -> tuple[str, str]:
    """Verify caller holds active Client-owner membership and return (org_name, owner_name)."""
    org_row = (
        (
            await session.execute(
                sa.select(
                    clients_table.c.id, clients_table.c.name, clients_table.c.is_active
                ).where(clients_table.c.id == organization_id)
            )
        )
        .mappings()
        .first()
    )
    if org_row is None or not bool(org_row["is_active"]):
        raise ForbiddenError("Organization does not exist or is inactive.")

    owner_mem = (
        (
            await session.execute(
                sa.select(organization_memberships_table.c.id).where(
                    organization_memberships_table.c.user_id == user_id,
                    organization_memberships_table.c.organization_id == organization_id,
                    organization_memberships_table.c.role == BusinessRole.client.value,
                    organization_memberships_table.c.is_owner.is_(True),
                    organization_memberships_table.c.status == MembershipStatus.active.value,
                )
            )
        )
        .mappings()
        .first()
    )
    if owner_mem is None:
        raise ForbiddenError("Only the active Client owner can manage Reviewer invitations.")

    owner_prof = (
        (
            await session.execute(
                sa.select(
                    user_profiles_table.c.display_name,
                    user_profiles_table.c.email,
                    user_profiles_table.c.is_active,
                ).where(user_profiles_table.c.id == user_id)
            )
        )
        .mappings()
        .first()
    )
    if owner_prof is None or not bool(owner_prof["is_active"]):
        raise ForbiddenError("Owner user profile is inactive.")

    owner_name = str(owner_prof["display_name"] or owner_prof["email"] or "Business Owner")
    return str(org_row["name"]), owner_name


async def create_reviewer_invitation(
    session: AsyncSession,
    *,
    owner_user_id: UUID,
    organization_id: UUID,
    invited_email: str,
    expires_in_hours: int = 72,
    now: datetime | None = None,
) -> tuple[OrganizationInvitationOut, str, str, str]:
    """Create a pending Reviewer invitation; return (invitation, raw_token, org_name, owner)."""
    normalized_email = normalize_invitation_email(invited_email)
    ts = now or utcnow()
    await _acquire_invitation_lock(
        session, organization_id=organization_id, key_suffix=normalized_email
    )

    org_name, owner_name = await _require_active_client_owner(
        session, user_id=owner_user_id, organization_id=organization_id
    )

    owner_prof = (
        (
            await session.execute(
                sa.select(user_profiles_table.c.email).where(
                    user_profiles_table.c.id == owner_user_id
                )
            )
        )
        .mappings()
        .first()
    )
    if (
        owner_prof
        and owner_prof["email"]
        and str(owner_prof["email"]).strip().lower() == normalized_email
    ):
        raise ConflictError("The organization owner cannot invite themselves as a Reviewer.")

    # Check if an existing RELAY user already holds incompatible membership in this org.
    existing_user = (
        (
            await session.execute(
                sa.select(user_profiles_table.c.id).where(
                    sa.func.lower(user_profiles_table.c.email) == normalized_email
                )
            )
        )
        .mappings()
        .first()
    )
    if existing_user is not None:
        target_uid = _as_uuid(existing_user["id"])
        if target_uid == owner_user_id:
            raise ConflictError("The organization owner cannot invite themselves as a Reviewer.")
        existing_mem = (
            (
                await session.execute(
                    sa.select(
                        organization_memberships_table.c.role,
                        organization_memberships_table.c.status,
                    ).where(
                        organization_memberships_table.c.user_id == target_uid,
                        organization_memberships_table.c.organization_id == organization_id,
                        organization_memberships_table.c.status.in_(
                            [MembershipStatus.active.value, MembershipStatus.suspended.value]
                        ),
                    )
                )
            )
            .mappings()
            .first()
        )
        if existing_mem is not None:
            role_val = str(existing_mem["role"])
            status_val = str(existing_mem["status"])
            if role_val == BusinessRole.client.value:
                raise ConflictError(
                    "A Client of this organization cannot also be invited as a Reviewer."
                )
            if status_val == MembershipStatus.suspended.value:
                raise ConflictError(
                    "This user has a suspended membership in this organization; "
                    "manage membership directly instead of inviting."
                )
            raise ConflictError("This user already holds an active Reviewer membership here.")

    # Check existing pending invitation for (organization_id, normalized_email).
    pending_stmt = sa.select(organization_invitations_table).where(
        organization_invitations_table.c.organization_id == organization_id,
        organization_invitations_table.c.invited_email == normalized_email,
        organization_invitations_table.c.status == InvitationStatus.pending.value,
    )
    if is_postgresql_session(session):
        pending_stmt = pending_stmt.with_for_update()
    existing_pending = (await session.execute(pending_stmt)).mappings().first()
    if existing_pending is not None:
        if ensure_utc(existing_pending["expires_at"]) > ts:
            raise ConflictError(
                "A pending invitation already exists for this email; resend or cancel it instead."
            )
        # Expire stale pending row before creating a new one.
        await session.execute(
            sa.update(organization_invitations_table)
            .where(organization_invitations_table.c.id == existing_pending["id"])
            .values(status=InvitationStatus.expired.value, updated_at=ts)
        )

    raw_token = generate_invitation_token()
    token_hash = hash_invitation_token(raw_token)
    inv_id = uuid4()
    expires_at = ts + timedelta(hours=expires_in_hours)

    try:
        inserted = (
            (
                await session.execute(
                    sa.insert(organization_invitations_table)
                    .values(
                        id=inv_id,
                        organization_id=organization_id,
                        invited_email=normalized_email,
                        invited_by=owner_user_id,
                        invited_role=BusinessRole.reviewer.value,
                        token_hash=token_hash,
                        status=InvitationStatus.pending.value,
                        expires_at=expires_at,
                        accepted_at=None,
                        accepted_by=None,
                        cancelled_at=None,
                        delivery_status=InvitationDeliveryStatus.not_configured.value,
                        delivery_error=None,
                        last_sent_at=None,
                        created_at=ts,
                        updated_at=ts,
                    )
                    .returning(organization_invitations_table)
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError as exc:
        raise ConflictError("A pending invitation already exists for this email.") from exc

    return _row_to_invitation(inserted, now=ts), raw_token, org_name, owner_name


async def record_invitation_delivery_result(
    session: AsyncSession,
    *,
    invitation_id: UUID,
    delivery_status: InvitationDeliveryStatus,
    delivery_error: str | None,
    sent_at: datetime | None,
    now: datetime | None = None,
) -> OrganizationInvitationOut:
    """Persist delivery outcome separately from invitation lifecycle state."""
    ts = now or utcnow()
    updated = (
        (
            await session.execute(
                sa.update(organization_invitations_table)
                .where(organization_invitations_table.c.id == invitation_id)
                .values(
                    delivery_status=delivery_status.value,
                    delivery_error=delivery_error,
                    last_sent_at=sent_at
                    if sent_at is not None
                    else organization_invitations_table.c.last_sent_at,
                    updated_at=ts,
                )
                .returning(organization_invitations_table)
            )
        )
        .mappings()
        .one()
    )
    return _row_to_invitation(updated, now=ts)


async def _has_email_outbox_table(session: AsyncSession) -> bool:
    if is_postgresql_session(session):
        return True
    row = (
        await session.execute(
            text(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'email_outbox' LIMIT 1"
            )
        )
    ).first()
    return row is not None


async def sync_invitation_delivery_status_from_outbox(
    session: AsyncSession,
    *,
    organization_id: UUID,
    invitation_id: UUID,
    outbox_id: UUID,
    delivery_status: InvitationDeliveryStatus,
    delivery_error: str | None = None,
    sent_at: datetime | None = None,
    now: datetime | None = None,
) -> bool:
    """Sync organization_invitations.delivery_status iff outbox_id is still current.

    Locks the invitation row (FOR UPDATE on PostgreSQL) to serialize against concurrent
    token rotation in resend_reviewer_invitation(), and verifies the completing outbox_id
    matches the active token_hash prefix (and has no newer outbox row). Returns True iff
    updated.
    """
    if not await _has_email_outbox_table(session):
        return False
    from backend.db.email_outbox import email_outbox_table

    inv_stmt = sa.select(
        organization_invitations_table.c.id,
        organization_invitations_table.c.token_hash,
    ).where(
        organization_invitations_table.c.id == invitation_id,
        organization_invitations_table.c.organization_id == organization_id,
    )
    if is_postgresql_session(session):
        inv_stmt = inv_stmt.with_for_update()
    inv_row = (await session.execute(inv_stmt)).mappings().first()
    if inv_row is None:
        return False

    ob_row = (
        (
            await session.execute(
                sa.select(
                    email_outbox_table.c.id,
                    email_outbox_table.c.idempotency_key,
                    email_outbox_table.c.created_at,
                ).where(
                    email_outbox_table.c.id == outbox_id,
                    email_outbox_table.c.organization_id == organization_id,
                    email_outbox_table.c.correlation_type == "invitation",
                    email_outbox_table.c.correlation_id == invitation_id,
                )
            )
        )
        .mappings()
        .first()
    )
    if ob_row is None:
        return False

    expected_idem = f"inv:{invitation_id}:{str(inv_row['token_hash'])[:16]}"
    if str(ob_row["idempotency_key"]) != expected_idem:
        return False

    newer_exists = (
        await session.execute(
            sa.select(email_outbox_table.c.id)
            .where(
                email_outbox_table.c.organization_id == organization_id,
                email_outbox_table.c.correlation_type == "invitation",
                email_outbox_table.c.correlation_id == invitation_id,
                email_outbox_table.c.id != outbox_id,
                sa.or_(
                    email_outbox_table.c.created_at > ob_row["created_at"],
                    sa.and_(
                        email_outbox_table.c.created_at == ob_row["created_at"],
                        email_outbox_table.c.id > outbox_id,
                    ),
                ),
            )
            .limit(1)
        )
    ).first()
    if newer_exists is not None:
        return False

    ts = now or utcnow()
    await session.execute(
        sa.update(organization_invitations_table)
        .where(
            organization_invitations_table.c.id == invitation_id,
            organization_invitations_table.c.organization_id == organization_id,
        )
        .values(
            delivery_status=delivery_status.value,
            delivery_error=delivery_error,
            last_sent_at=(
                sent_at if sent_at is not None else organization_invitations_table.c.last_sent_at
            ),
            updated_at=ts,
        )
    )
    return True


async def list_organization_invitations(
    session: AsyncSession,
    *,
    owner_user_id: UUID,
    organization_id: UUID,
    status_filter: InvitationStatus | None = None,
    now: datetime | None = None,
) -> InvitationListOut:
    """List invitations for the owner's organization."""
    ref_now = now or utcnow()
    await _require_active_client_owner(
        session, user_id=owner_user_id, organization_id=organization_id
    )
    stmt = (
        sa.select(organization_invitations_table)
        .where(organization_invitations_table.c.organization_id == organization_id)
        .order_by(organization_invitations_table.c.created_at.desc())
    )
    rows = (await session.execute(stmt)).mappings().all()
    items = [_row_to_invitation(r, now=ref_now) for r in rows]
    if status_filter is not None:
        items = [item for item in items if item.status == status_filter]
    return InvitationListOut(organization_id=organization_id, invitations=items)


async def resend_reviewer_invitation(
    session: AsyncSession,
    *,
    owner_user_id: UUID,
    organization_id: UUID,
    invitation_id: UUID,
    expires_in_hours: int = 72,
    now: datetime | None = None,
) -> tuple[OrganizationInvitationOut, str, str, str]:
    """Rotate token and extend expiry on a pending invitation; invalidates previous token."""
    ts = now or utcnow()
    org_name, owner_name = await _require_active_client_owner(
        session, user_id=owner_user_id, organization_id=organization_id
    )
    stmt = sa.select(organization_invitations_table).where(
        organization_invitations_table.c.id == invitation_id,
        organization_invitations_table.c.organization_id == organization_id,
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().first()
    if row is None:
        raise NotFoundError("Invitation not found.")

    current_status = InvitationStatus(str(row["status"]))
    if current_status != InvitationStatus.pending:
        raise ConflictError(f"Cannot resend an invitation with status '{current_status.value}'.")

    raw_token = generate_invitation_token()
    new_hash = hash_invitation_token(raw_token)
    new_expiry = ts + timedelta(hours=expires_in_hours)
    updated = (
        (
            await session.execute(
                sa.update(organization_invitations_table)
                .where(organization_invitations_table.c.id == invitation_id)
                .values(
                    token_hash=new_hash,
                    expires_at=new_expiry,
                    updated_at=ts,
                )
                .returning(organization_invitations_table)
            )
        )
        .mappings()
        .one()
    )
    return _row_to_invitation(updated, now=ts), raw_token, org_name, owner_name


async def cancel_reviewer_invitation(
    session: AsyncSession,
    *,
    owner_user_id: UUID,
    organization_id: UUID,
    invitation_id: UUID,
    now: datetime | None = None,
) -> OrganizationInvitationOut:
    """Cancel a pending invitation (idempotent if already cancelled)."""
    ts = now or utcnow()
    await _require_active_client_owner(
        session, user_id=owner_user_id, organization_id=organization_id
    )
    stmt = sa.select(organization_invitations_table).where(
        organization_invitations_table.c.id == invitation_id,
        organization_invitations_table.c.organization_id == organization_id,
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().first()
    if row is None:
        raise NotFoundError("Invitation not found.")

    current_status = InvitationStatus(str(row["status"]))
    if current_status == InvitationStatus.cancelled:
        return _row_to_invitation(row, now=ts)
    if current_status != InvitationStatus.pending:
        raise ConflictError(f"Cannot cancel an invitation with status '{current_status.value}'.")

    updated = (
        (
            await session.execute(
                sa.update(organization_invitations_table)
                .where(organization_invitations_table.c.id == invitation_id)
                .values(
                    status=InvitationStatus.cancelled.value,
                    cancelled_at=ts,
                    updated_at=ts,
                )
                .returning(organization_invitations_table)
            )
        )
        .mappings()
        .one()
    )
    if await _has_email_outbox_table(session):
        await cancel_email_outbox_rows_for_correlation(
            session,
            organization_id=organization_id,
            correlation_type="invitation",
            correlation_id=invitation_id,
            reason="Invitation cancelled by organization owner.",
            include_uncertain=False,
            now=ts,
        )
    return _row_to_invitation(updated, now=ts)


async def inspect_invitation_by_token(
    session: AsyncSession,
    *,
    token: str,
    now: datetime | None = None,
) -> InvitationInspectOut:
    """Inspect non-sensitive invitation metadata by token without disclosing org ID/email."""
    ts = now or utcnow()
    token_hash = hash_invitation_token(token)
    row = (
        (
            await session.execute(
                sa.select(
                    organization_invitations_table,
                    clients_table.c.name.label("organization_name"),
                    clients_table.c.is_active.label("organization_active"),
                )
                .join(
                    clients_table,
                    clients_table.c.id == organization_invitations_table.c.organization_id,
                )
                .where(organization_invitations_table.c.token_hash == token_hash)
            )
        )
        .mappings()
        .first()
    )
    if row is None or not hmac.compare_digest(token_hash, str(row["token_hash"])):
        raise NotFoundError("Invitation not found or invalid.")

    eff_status = _effective_status(row, now=ts)
    is_expired = eff_status == InvitationStatus.expired
    can_accept = eff_status == InvitationStatus.pending and bool(row["organization_active"])
    return InvitationInspectOut(
        status=eff_status,
        organization_name=str(row["organization_name"]),
        invited_email_masked=mask_invitation_email(str(row["invited_email"])),
        invited_role=BusinessRole(str(row["invited_role"])),
        expires_at=ensure_utc(row["expires_at"]),
        is_expired=is_expired,
        can_accept=can_accept,
    )


async def accept_reviewer_invitation(
    session: AsyncSession,
    *,
    identity: VerifiedJwtIdentity,
    token: str | None = None,
    accept_proof: str | None = None,
    now: datetime | None = None,
) -> InvitationAcceptOut:
    """Atomically validate token/accept_proof, verified email, and create Reviewer membership."""
    ts = now or utcnow()
    if not identity.email_verified or not identity.email:
        raise ForbiddenError(
            "Verify your email address before accepting a Reviewer invitation.",
            code="EMAIL_VERIFICATION_REQUIRED",
        )
    if (token is None) == (accept_proof is None):
        raise ConflictError("Provide exactly one of 'token' or 'accept_proof'.")

    verified_email = normalize_invitation_email(identity.email)

    if accept_proof is not None:
        proof_hash = hash_invitation_token(accept_proof)
        flow_stmt = sa.select(invitation_auth_flows_table).where(
            invitation_auth_flows_table.c.accept_proof_hash == proof_hash
        )
        if is_postgresql_session(session):
            flow_stmt = flow_stmt.with_for_update()
        flow_row = (await session.execute(flow_stmt)).mappings().first()
        if flow_row is None or not hmac.compare_digest(
            proof_hash, str(flow_row["accept_proof_hash"])
        ):
            raise NotFoundError("Invitation confirmation proof is invalid or expired.")
        if flow_row["consumed_by"] is None or _as_uuid(flow_row["consumed_by"]) != identity.user_id:
            raise ForbiddenError("Invitation confirmation proof belongs to another user.")
        if flow_row["accept_used_at"] is not None:
            raise ConflictError("This invitation confirmation proof has already been used.")
        if ensure_utc(flow_row["expires_at"]) <= ts:
            raise ConflictError("This invitation authentication flow has expired.")

        stmt = sa.select(organization_invitations_table).where(
            organization_invitations_table.c.id == _as_uuid(flow_row["invitation_id"])
        )
        if is_postgresql_session(session):
            stmt = stmt.with_for_update()
        row = (await session.execute(stmt)).mappings().first()
        if row is None:
            raise NotFoundError("Invitation not found or invalid.")
        if not hmac.compare_digest(str(flow_row["token_hash_snapshot"]), str(row["token_hash"])):
            raise ConflictError(
                "This invitation was rotated or resent; open the latest invitation link."
            )
        await session.execute(
            sa.update(invitation_auth_flows_table)
            .where(invitation_auth_flows_table.c.id == flow_row["id"])
            .values(accept_used_at=ts)
        )
    else:
        assert token is not None
        token_hash = hash_invitation_token(token)
        stmt = sa.select(organization_invitations_table).where(
            organization_invitations_table.c.token_hash == token_hash
        )
        if is_postgresql_session(session):
            stmt = stmt.with_for_update()
        row = (await session.execute(stmt)).mappings().first()
        if row is None or not hmac.compare_digest(token_hash, str(row["token_hash"])):
            raise NotFoundError("Invitation not found or invalid.")

    org_id = _as_uuid(row["organization_id"])
    inv_id = _as_uuid(row["id"])
    invited_email = str(row["invited_email"])
    current_status = InvitationStatus(str(row["status"]))

    if current_status == InvitationStatus.cancelled:
        raise ConflictError("This invitation has been cancelled.")
    if current_status == InvitationStatus.expired or (
        current_status == InvitationStatus.pending and ensure_utc(row["expires_at"]) <= ts
    ):
        if current_status == InvitationStatus.pending:
            await session.execute(
                sa.update(organization_invitations_table)
                .where(organization_invitations_table.c.id == inv_id)
                .values(status=InvitationStatus.expired.value, updated_at=ts)
            )
        raise ConflictError("This invitation has expired.")

    if verified_email != invited_email:
        raise ForbiddenError("Authenticated email address does not match the invited recipient.")

    if current_status == InvitationStatus.accepted:
        accepted_by = _as_uuid(row["accepted_by"]) if row["accepted_by"] is not None else None
        if accepted_by != identity.user_id:
            raise ConflictError("This invitation has already been accepted by another account.")
        mem_row = (
            (
                await session.execute(
                    sa.select(organization_memberships_table).where(
                        organization_memberships_table.c.user_id == identity.user_id,
                        organization_memberships_table.c.organization_id == org_id,
                        organization_memberships_table.c.role == BusinessRole.reviewer.value,
                        organization_memberships_table.c.status == MembershipStatus.active.value,
                    )
                )
            )
            .mappings()
            .first()
        )
        if mem_row is None:
            raise ConflictError(
                "Previously accepted Reviewer membership is no longer active "
                "and cannot be restored here."
            )
        membership = OrganizationMembership(
            id=_as_uuid(mem_row["id"]),
            user_id=_as_uuid(mem_row["user_id"]),
            organization_id=_as_uuid(mem_row["organization_id"]),
            role=BusinessRole(str(mem_row["role"])),
            is_owner=bool(mem_row["is_owner"]),
            status=MembershipStatus(str(mem_row["status"])),
            granted_by=_as_uuid(mem_row["granted_by"])
            if mem_row["granted_by"] is not None
            else None,
            created_at=ensure_utc(mem_row["created_at"]),
            updated_at=ensure_utc(mem_row["updated_at"]),
            revoked_at=ensure_utc(mem_row["revoked_at"])
            if mem_row["revoked_at"] is not None
            else None,
        )
        return InvitationAcceptOut(
            invitation=_row_to_invitation(row, now=ts),
            membership=membership,
            idempotent_replay=True,
        )

    # Verify target organization is active.
    org_row = (
        (
            await session.execute(
                sa.select(clients_table.c.is_active).where(clients_table.c.id == org_id)
            )
        )
        .mappings()
        .first()
    )
    if org_row is None or not bool(org_row["is_active"]):
        raise ConflictError("Target organization is inactive or unavailable.")

    # Ensure global user_profiles row exists without altering existing role/organization_id.
    prof_row = (
        (
            await session.execute(
                sa.select(
                    user_profiles_table.c.id,
                    user_profiles_table.c.is_active,
                ).where(user_profiles_table.c.id == identity.user_id)
            )
        )
        .mappings()
        .first()
    )
    if prof_row is None:
        await session.execute(
            sa.insert(user_profiles_table).values(
                id=identity.user_id,
                organization_id=None,
                role=BusinessRole.reviewer.value,
                display_name=identity.full_name,
                email=verified_email,
                is_active=True,
                created_at=ts,
                updated_at=ts,
            )
        )
    elif not bool(prof_row["is_active"]):
        raise ForbiddenError("Inactive accounts cannot accept organization invitations.")

    # Check existing membership in this org (never overwrite Client or reactivate suspended).
    existing_mem = (
        (
            await session.execute(
                sa.select(
                    organization_memberships_table.c.role,
                    organization_memberships_table.c.status,
                ).where(
                    organization_memberships_table.c.user_id == identity.user_id,
                    organization_memberships_table.c.organization_id == org_id,
                    organization_memberships_table.c.status.in_(
                        [MembershipStatus.active.value, MembershipStatus.suspended.value]
                    ),
                )
            )
        )
        .mappings()
        .first()
    )
    if existing_mem is not None:
        if str(existing_mem["role"]) == BusinessRole.client.value:
            raise ConflictError(
                "A Client of this organization cannot also hold a Reviewer membership in it."
            )
        if str(existing_mem["status"]) == MembershipStatus.suspended.value:
            raise ConflictError(
                "A suspended membership cannot be reactivated through an invitation."
            )
        raise ConflictError("You already hold an active Reviewer membership in this organization.")

    membership = await create_organization_membership(
        session,
        user_id=identity.user_id,
        organization_id=org_id,
        role=BusinessRole.reviewer,
        is_owner=False,
        status=MembershipStatus.active,
        granted_by=_as_uuid(row["invited_by"]),
        sync_client_owner=False,
        now=ts,
    )

    updated_inv = (
        (
            await session.execute(
                sa.update(organization_invitations_table)
                .where(organization_invitations_table.c.id == inv_id)
                .values(
                    status=InvitationStatus.accepted.value,
                    accepted_at=ts,
                    accepted_by=identity.user_id,
                    updated_at=ts,
                )
                .returning(organization_invitations_table)
            )
        )
        .mappings()
        .one()
    )
    if await _has_email_outbox_table(session):
        await cancel_email_outbox_rows_for_correlation(
            session,
            organization_id=org_id,
            correlation_type="invitation",
            correlation_id=inv_id,
            reason="Invitation accepted by recipient.",
            include_uncertain=False,
            now=ts,
        )

    return InvitationAcceptOut(
        invitation=_row_to_invitation(updated_inv, now=ts),
        membership=membership,
        idempotent_replay=False,
    )


async def create_invitation_auth_flow(
    session: AsyncSession,
    *,
    token: str,
    ttl_minutes: int = 30,
    now: datetime | None = None,
) -> InvitationAuthFlowCreateOut:
    """Create a short-lived opaque flow_id bound to a pending invitation's token_hash."""
    ts = now or utcnow()
    token_hash = hash_invitation_token(token)
    row = (
        (
            await session.execute(
                sa.select(
                    organization_invitations_table.c.id,
                    organization_invitations_table.c.token_hash,
                    organization_invitations_table.c.status,
                    organization_invitations_table.c.expires_at,
                    clients_table.c.is_active.label("organization_active"),
                )
                .join(
                    clients_table,
                    clients_table.c.id == organization_invitations_table.c.organization_id,
                )
                .where(organization_invitations_table.c.token_hash == token_hash)
            )
        )
        .mappings()
        .first()
    )
    if row is None or not hmac.compare_digest(token_hash, str(row["token_hash"])):
        raise NotFoundError("Invitation not found or invalid.")

    eff_status = _effective_status(row, now=ts)
    if eff_status == InvitationStatus.cancelled:
        raise ConflictError("This invitation has been cancelled.")
    if eff_status == InvitationStatus.expired:
        raise ConflictError("This invitation has expired.")
    if eff_status == InvitationStatus.accepted:
        raise ConflictError("This invitation has already been accepted.")
    if not bool(row["organization_active"]):
        raise ConflictError("Target organization is inactive or unavailable.")

    inv_expires = ensure_utc(row["expires_at"])
    flow_expires = min(ts + timedelta(minutes=ttl_minutes), inv_expires)
    if flow_expires <= ts:
        raise ConflictError("This invitation has expired.")

    flow_id = generate_invitation_token()
    flow_hash = hash_invitation_token(flow_id)
    await session.execute(
        sa.insert(invitation_auth_flows_table).values(
            id=uuid4(),
            invitation_id=_as_uuid(row["id"]),
            flow_hash=flow_hash,
            token_hash_snapshot=str(row["token_hash"]),
            expires_at=flow_expires,
            created_at=ts,
            consumed_at=None,
            consumed_by=None,
            accept_proof_hash=None,
            accept_used_at=None,
        )
    )
    return InvitationAuthFlowCreateOut(flow_id=flow_id, expires_at=flow_expires)


async def redeem_invitation_auth_flow(
    session: AsyncSession,
    *,
    identity: VerifiedJwtIdentity,
    flow_id: str,
    now: datetime | None = None,
) -> InvitationAuthFlowRedeemOut:
    """Redeem an opaque flow_id once after auth, without creating membership or accepting."""
    ts = now or utcnow()
    if not identity.email_verified or not identity.email:
        raise ForbiddenError(
            "Verify your email address before continuing with this invitation.",
            code="EMAIL_VERIFICATION_REQUIRED",
        )
    verified_email = normalize_invitation_email(identity.email)
    flow_hash = hash_invitation_token(flow_id)

    flow_stmt = sa.select(invitation_auth_flows_table).where(
        invitation_auth_flows_table.c.flow_hash == flow_hash
    )
    if is_postgresql_session(session):
        flow_stmt = flow_stmt.with_for_update()
    flow_row = (await session.execute(flow_stmt)).mappings().first()
    if flow_row is None or not hmac.compare_digest(flow_hash, str(flow_row["flow_hash"])):
        raise NotFoundError("Invitation authentication flow was not found or is invalid.")

    if flow_row["consumed_at"] is not None:
        raise ConflictError("This invitation authentication flow has already been used.")
    if ensure_utc(flow_row["expires_at"]) <= ts:
        raise ConflictError("This invitation authentication flow has expired.")

    inv_stmt = (
        sa.select(
            organization_invitations_table,
            clients_table.c.name.label("organization_name"),
            clients_table.c.is_active.label("organization_active"),
        )
        .join(
            clients_table,
            clients_table.c.id == organization_invitations_table.c.organization_id,
        )
        .where(organization_invitations_table.c.id == _as_uuid(flow_row["invitation_id"]))
    )
    if is_postgresql_session(session):
        inv_stmt = inv_stmt.with_for_update()
    inv_row = (await session.execute(inv_stmt)).mappings().first()
    if inv_row is None:
        raise NotFoundError("Invitation not found or invalid.")

    if not hmac.compare_digest(
        str(flow_row["token_hash_snapshot"]), str(inv_row["token_hash"])
    ):
        raise ConflictError(
            "This invitation was resent or rotated; open the latest invitation link."
        )

    eff_status = _effective_status(inv_row, now=ts)
    if eff_status == InvitationStatus.cancelled:
        raise ConflictError("This invitation has been cancelled.")
    if eff_status == InvitationStatus.expired:
        raise ConflictError("This invitation has expired.")
    if eff_status == InvitationStatus.accepted:
        raise ConflictError("This invitation has already been accepted.")
    if not bool(inv_row["organization_active"]):
        raise ConflictError("Target organization is inactive or unavailable.")

    if verified_email != str(inv_row["invited_email"]):
        raise ForbiddenError(
            "Authenticated email address does not match the invited recipient."
        )

    prof_row = (
        (
            await session.execute(
                sa.select(
                    user_profiles_table.c.id,
                    user_profiles_table.c.is_active,
                ).where(user_profiles_table.c.id == identity.user_id)
            )
        )
        .mappings()
        .first()
    )
    if prof_row is None:
        await session.execute(
            sa.insert(user_profiles_table).values(
                id=identity.user_id,
                organization_id=None,
                role=BusinessRole.reviewer.value,
                display_name=identity.full_name,
                email=verified_email,
                is_active=True,
                created_at=ts,
                updated_at=ts,
            )
        )
    elif not bool(prof_row["is_active"]):
        raise ForbiddenError("Inactive accounts cannot redeem organization invitations.")

    accept_proof = generate_invitation_token()
    accept_proof_hash = hash_invitation_token(accept_proof)
    await session.execute(
        sa.update(invitation_auth_flows_table)
        .where(invitation_auth_flows_table.c.id == flow_row["id"])
        .values(
            consumed_at=ts,
            consumed_by=identity.user_id,
            accept_proof_hash=accept_proof_hash,
        )
    )

    return InvitationAuthFlowRedeemOut(
        status=eff_status,
        organization_name=str(inv_row["organization_name"]),
        invited_email_masked=mask_invitation_email(str(inv_row["invited_email"])),
        invited_role=BusinessRole(str(inv_row["invited_role"])),
        expires_at=ensure_utc(inv_row["expires_at"]),
        can_accept=True,
        accept_proof=accept_proof,
    )
