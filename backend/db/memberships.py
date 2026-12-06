"""PostgreSQL repository and transactional invariants for organization_memberships (Phase 1)."""

from __future__ import annotations

import zlib
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, MetaData, Table, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError, ForbiddenError, NotFoundError
from backend.db.documents import clients_table, user_profiles_table
from backend.db.runtime.tables import utcnow
from backend.db.tenancy import (
    _row_to_client,
    is_postgresql_session,
    staff_organization_memberships_table,
)
from backend.schemas.bookkeeping import Client
from backend.schemas.membership import (
    BusinessRole,
    LegacyAdminRecord,
    MembershipBackfillReport,
    MembershipCollection,
    MembershipStatus,
    OrganizationMembership,
    ReviewerPermission,
)

_METADATA = MetaData()

organization_memberships_table = Table(
    "organization_memberships",
    _METADATA,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column(
        "user_id",
        PG_UUID(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column(
        "organization_id",
        PG_UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("role", Text, nullable=False),
    Column("is_owner", Boolean, nullable=False),
    Column("status", Text, nullable=False),
    Column(
        "granted_by",
        PG_UUID(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
)

_org_memberships_with_perms_table = Table(
    "organization_memberships",
    MetaData(),
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column("user_id", PG_UUID(as_uuid=True), nullable=False),
    Column("organization_id", PG_UUID(as_uuid=True), nullable=False),
    Column("role", Text, nullable=False),
    Column("is_owner", Boolean, nullable=False),
    Column("status", Text, nullable=False),
    Column("granted_by", PG_UUID(as_uuid=True), nullable=True),
    Column("permissions", JSONB, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
)

# Compatibility mirror of clients.owner_user_id (Migration 14) without circular imports.
_clients_owner_table = Table(
    "clients",
    MetaData(),
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column("name", Text, nullable=False),
    Column("gstin", Text, nullable=True),
    Column("state_code", Text, nullable=False),
    Column("business_type", Text, nullable=False),
    Column("filing_frequency", Text, nullable=False),
    Column("is_active", Boolean, nullable=False),
    Column("owner_user_id", PG_UUID(as_uuid=True), nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


def _as_uuid(value: Any) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def _parse_permissions(raw: Any) -> list[ReviewerPermission] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        import json

        raw = json.loads(raw)
    return [ReviewerPermission(str(item)) for item in raw]


def _row_to_membership(row: Any) -> OrganizationMembership:
    raw_perms = row.get("permissions", None) if hasattr(row, "get") else None
    return OrganizationMembership(
        id=_as_uuid(row["id"]),
        user_id=_as_uuid(row["user_id"]),
        organization_id=_as_uuid(row["organization_id"]),
        role=BusinessRole(str(row["role"])),
        is_owner=bool(row["is_owner"]),
        status=MembershipStatus(str(row["status"])),
        granted_by=_as_uuid(row["granted_by"]) if row["granted_by"] is not None else None,
        permissions=_parse_permissions(raw_perms),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        revoked_at=row["revoked_at"],
    )


async def _acquire_org_ownership_lock(session: AsyncSession, *, organization_id: UUID) -> None:
    """Serialize concurrent ownership mutations per organization on PostgreSQL."""
    if not is_postgresql_session(session):
        return
    key1 = zlib.crc32(b"org_ownership") & 0x7FFFFFFF
    key2 = zlib.crc32(str(organization_id).encode("utf-8")) & 0x7FFFFFFF
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:k1, :k2)"),
        {"k1": key1, "k2": key2},
    )


async def _has_permissions_column(session: AsyncSession) -> bool:
    """Return True when `organization_memberships.permissions` exists (Migration 20+)."""
    if is_postgresql_session(session):
        return True
    rows = (
        (await session.execute(text("PRAGMA table_info(organization_memberships)")))
        .mappings()
        .all()
    )
    return any(str(r.get("name")) == "permissions" for r in rows)


def _membership_cols(has_perms: bool) -> tuple[Any, ...]:
    if has_perms:
        return tuple(_org_memberships_with_perms_table.c)
    return tuple(organization_memberships_table.c)


async def has_organization_memberships_table(session: AsyncSession) -> bool:
    """Return True when `organization_memberships` exists without aborting an active tx."""
    if is_postgresql_session(session):
        row = (
            await session.execute(
                text("SELECT to_regclass('organization_memberships') IS NOT NULL")
            )
        ).scalar_one_or_none()
        return bool(row)
    row = (
        await session.execute(
            text(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'table' AND name = 'organization_memberships'"
            )
        )
    ).first()
    return row is not None


async def list_user_memberships(
    session: AsyncSession,
    *,
    user_id: UUID,
    include_inactive: bool = False,
) -> MembershipCollection:
    """Load all memberships for `user_id` (active-only by default)."""
    has_perms = await _has_permissions_column(session)
    tbl = _org_memberships_with_perms_table if has_perms else organization_memberships_table
    stmt = (
        sa.select(tbl)
        .where(tbl.c.user_id == user_id)
        .order_by(tbl.c.created_at.asc(), tbl.c.id.asc())
    )
    if not include_inactive:
        stmt = stmt.where(tbl.c.status == MembershipStatus.active.value)
    rows = (await session.execute(stmt)).mappings().all()
    return MembershipCollection(
        user_id=user_id,
        memberships=[_row_to_membership(r) for r in rows],
    )


async def get_active_membership_for_org(
    session: AsyncSession,
    *,
    user_id: UUID,
    organization_id: UUID,
    for_share: bool = False,
) -> OrganizationMembership | None:
    """Fetch an active membership for `(user_id, organization_id)`, if one exists."""
    has_perms = await _has_permissions_column(session)
    tbl = _org_memberships_with_perms_table if has_perms else organization_memberships_table
    stmt = sa.select(tbl).where(
        tbl.c.user_id == user_id,
        tbl.c.organization_id == organization_id,
        tbl.c.status == MembershipStatus.active.value,
    )
    if for_share and is_postgresql_session(session):
        stmt = stmt.with_for_update(read=True, of=[tbl])
    row = (await session.execute(stmt)).mappings().first()
    return _row_to_membership(row) if row is not None else None


async def verify_organization_membership(
    session: AsyncSession,
    *,
    user_id: UUID,
    organization_id: UUID,
    required_role: BusinessRole | None = None,
    require_owner: bool = False,
    for_share: bool = False,
) -> tuple[OrganizationMembership, Client]:
    """Verify active user_profile, active client organization, and active membership."""
    has_perms = await _has_permissions_column(session)
    tbl = _org_memberships_with_perms_table if has_perms else organization_memberships_table
    stmt = (
        sa.select(
            tbl,
            user_profiles_table.c.is_active.label("profile_active"),
            clients_table.c.name,
            clients_table.c.gstin,
            clients_table.c.state_code,
            clients_table.c.business_type,
            clients_table.c.filing_frequency,
            clients_table.c.is_active.label("client_active"),
        )
        .select_from(
            tbl.join(
                user_profiles_table,
                user_profiles_table.c.id == tbl.c.user_id,
            ).join(
                clients_table,
                clients_table.c.id == tbl.c.organization_id,
            )
        )
        .where(
            tbl.c.user_id == user_id,
            tbl.c.organization_id == organization_id,
            tbl.c.status.in_(
                [MembershipStatus.active.value, MembershipStatus.suspended.value]
            ),
        )
    )
    if for_share and is_postgresql_session(session):
        stmt = stmt.with_for_update(
            read=True,
            of=[tbl, user_profiles_table],
        )

    rows = (await session.execute(stmt)).mappings().all()
    if not rows:
        raise ForbiddenError("User does not have an active membership for this organization.")
    if len(rows) > 1:
        raise ForbiddenError("Ambiguous membership state detected for this organization.")

    row = rows[0]
    if not bool(row["profile_active"]):
        raise ForbiddenError("Authenticated user profile is inactive.")
    if not bool(row["client_active"]):
        raise ForbiddenError("Target client organization does not exist or is inactive.")

    membership = _row_to_membership(row)
    if membership.status != MembershipStatus.active:
        raise ForbiddenError(f"Organization membership is {membership.status.value}.")
    if required_role is not None and membership.role != required_role:
        raise ForbiddenError(f"Operation requires active '{required_role.value}' membership.")
    if require_owner and not (membership.role == BusinessRole.client and membership.is_owner):
        raise ForbiddenError("Operation requires the active Client owner of this organization.")

    client_obj = Client(
        id=_as_uuid(row["organization_id"]),
        name=str(row["name"]),
        gstin=row["gstin"],
        state_code=str(row["state_code"]),
        business_type=str(row["business_type"]),
        filing_frequency=str(row["filing_frequency"]),
        is_active=bool(row["client_active"]),
    )
    return membership, client_obj


async def list_authorized_organizations_by_membership(
    session: AsyncSession,
    *,
    user_id: UUID,
    role: BusinessRole | None = None,
) -> list[Client]:
    """List active client organizations accessible via active memberships."""
    stmt = (
        sa.select(clients_table)
        .select_from(
            organization_memberships_table.join(
                user_profiles_table,
                user_profiles_table.c.id == organization_memberships_table.c.user_id,
            ).join(
                clients_table,
                clients_table.c.id == organization_memberships_table.c.organization_id,
            )
        )
        .where(
            organization_memberships_table.c.user_id == user_id,
            organization_memberships_table.c.status == MembershipStatus.active.value,
            user_profiles_table.c.is_active.is_(True),
            clients_table.c.is_active.is_(True),
        )
        .order_by(clients_table.c.name.asc(), clients_table.c.id.asc())
    )
    if role is not None:
        stmt = stmt.where(organization_memberships_table.c.role == role.value)
    rows = (await session.execute(stmt)).mappings().all()
    return [_row_to_client(r) for r in rows]


async def create_organization_membership(
    session: AsyncSession,
    *,
    user_id: UUID,
    organization_id: UUID,
    role: BusinessRole,
    is_owner: bool = False,
    status: MembershipStatus = MembershipStatus.active,
    granted_by: UUID | None = None,
    permissions: list[ReviewerPermission] | None = None,
    sync_client_owner: bool = True,
    now: datetime | None = None,
) -> OrganizationMembership:
    """Create a membership while enforcing single-client, single-owner, and no-duplicate rules."""
    if is_owner and role != BusinessRole.client:
        raise ConflictError("Only a client membership may hold organization ownership.")
    if role == BusinessRole.client and permissions is not None:
        raise ConflictError("Client memberships cannot hold Reviewer permissions.")
    if status == MembershipStatus.revoked:
        raise ConflictError("Cannot create an already-revoked membership.")
    if granted_by is not None and granted_by == user_id:
        raise ForbiddenError("A user cannot grant a membership to themselves.")

    if is_owner:
        await _acquire_org_ownership_lock(session, organization_id=organization_id)

    # Proactive checks for clear conflict diagnostics across both PostgreSQL and SQLite.
    existing_same_org = (
        await session.execute(
            sa.select(organization_memberships_table.c.id).where(
                organization_memberships_table.c.user_id == user_id,
                organization_memberships_table.c.organization_id == organization_id,
                organization_memberships_table.c.status.in_(
                    [MembershipStatus.active.value, MembershipStatus.suspended.value]
                ),
            )
        )
    ).first()
    if existing_same_org is not None:
        raise ConflictError(
            "User already holds an active or suspended membership for this organization."
        )

    if role == BusinessRole.client:
        existing_client_elsewhere = (
            await session.execute(
                sa.select(organization_memberships_table.c.id).where(
                    organization_memberships_table.c.user_id == user_id,
                    organization_memberships_table.c.role == BusinessRole.client.value,
                    organization_memberships_table.c.status.in_(
                        [MembershipStatus.active.value, MembershipStatus.suspended.value]
                    ),
                )
            )
        ).first()
        if existing_client_elsewhere is not None:
            raise ConflictError("A user can hold at most one active Client membership globally.")

    if is_owner:
        existing_owner = (
            await session.execute(
                sa.select(organization_memberships_table.c.id).where(
                    organization_memberships_table.c.organization_id == organization_id,
                    organization_memberships_table.c.role == BusinessRole.client.value,
                    organization_memberships_table.c.is_owner.is_(True),
                    organization_memberships_table.c.status.in_(
                        [MembershipStatus.active.value, MembershipStatus.suspended.value]
                    ),
                )
            )
        ).first()
        if existing_owner is not None:
            raise ConflictError("Organization already has an active Client owner.")

    has_perms = await _has_permissions_column(session)
    cols = _membership_cols(has_perms)
    ts = now or utcnow()
    membership_id = uuid4()
    insert_values: dict[str, Any] = {
        "id": membership_id,
        "user_id": user_id,
        "organization_id": organization_id,
        "role": role.value,
        "is_owner": is_owner,
        "status": status.value,
        "granted_by": granted_by,
        "created_at": ts,
        "updated_at": ts,
        "revoked_at": None,
    }
    if permissions is not None and has_perms:
        insert_values["permissions"] = [p.value for p in permissions]
    try:
        inserted = (
            (
                await session.execute(
                    sa.insert(
                        _org_memberships_with_perms_table
                        if has_perms
                        else organization_memberships_table
                    )
                    .values(**insert_values)
                    .returning(*cols)
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError as exc:
        raise ConflictError("Membership violates uniqueness or referential constraints.") from exc

    if is_owner and sync_client_owner:
        await session.execute(
            sa.update(_clients_owner_table)
            .where(_clients_owner_table.c.id == organization_id)
            .values(owner_user_id=user_id, updated_at=ts)
        )

    return _row_to_membership(inserted)


async def suspend_organization_membership(
    session: AsyncSession,
    *,
    organization_id: UUID,
    target_user_id: UUID,
) -> OrganizationMembership:
    """Suspend a non-owner membership while preserving its record."""
    await _acquire_org_ownership_lock(session, organization_id=organization_id)
    has_perms = await _has_permissions_column(session)
    tbl = _org_memberships_with_perms_table if has_perms else organization_memberships_table
    stmt = sa.select(tbl).where(
        tbl.c.organization_id == organization_id,
        tbl.c.user_id == target_user_id,
        tbl.c.status == MembershipStatus.active.value,
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update(of=[tbl])
    row = (await session.execute(stmt)).mappings().first()
    if row is None:
        raise NotFoundError("Active membership not found.")
    if bool(row["is_owner"]):
        raise ConflictError(
            "Cannot suspend the active Client owner without transferring ownership first."
        )
    ts = utcnow()
    updated = (
        (
            await session.execute(
                sa.update(tbl)
                .where(tbl.c.id == row["id"])
                .values(status=MembershipStatus.suspended.value, updated_at=ts)
                .returning(tbl)
            )
        )
        .mappings()
        .one()
    )
    return _row_to_membership(updated)


async def revoke_organization_membership(
    session: AsyncSession,
    *,
    organization_id: UUID,
    target_user_id: UUID,
) -> OrganizationMembership:
    """Revoke a non-owner membership while preserving historical auditability."""
    await _acquire_org_ownership_lock(session, organization_id=organization_id)
    has_perms = await _has_permissions_column(session)
    tbl = _org_memberships_with_perms_table if has_perms else organization_memberships_table
    stmt = sa.select(tbl).where(
        tbl.c.organization_id == organization_id,
        tbl.c.user_id == target_user_id,
        tbl.c.status.in_(
            [MembershipStatus.active.value, MembershipStatus.suspended.value]
        ),
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update(of=[tbl])
    row = (await session.execute(stmt)).mappings().first()
    if row is None:
        raise NotFoundError("Current membership not found.")
    if bool(row["is_owner"]):
        raise ConflictError(
            "Cannot revoke the active Client owner without transferring ownership first."
        )
    ts = utcnow()
    updated = (
        (
            await session.execute(
                sa.update(tbl)
                .where(tbl.c.id == row["id"])
                .values(
                    status=MembershipStatus.revoked.value,
                    revoked_at=ts,
                    updated_at=ts,
                )
                .returning(tbl)
            )
        )
        .mappings()
        .one()
    )
    return _row_to_membership(updated)


async def transfer_organization_ownership(
    session: AsyncSession,
    *,
    organization_id: UUID,
    current_owner_user_id: UUID,
    new_owner_user_id: UUID,
) -> tuple[OrganizationMembership, OrganizationMembership]:
    """Atomically transfer organization Client ownership and sync clients.owner_user_id."""
    if current_owner_user_id == new_owner_user_id:
        raise ConflictError("New owner must be a different user.")

    await _acquire_org_ownership_lock(session, organization_id=organization_id)

    client_stmt = sa.select(_clients_owner_table).where(
        _clients_owner_table.c.id == organization_id,
        _clients_owner_table.c.is_active.is_(True),
    )
    if is_postgresql_session(session):
        client_stmt = client_stmt.with_for_update(of=[_clients_owner_table])
    client_row = (await session.execute(client_stmt)).mappings().first()
    if client_row is None:
        raise NotFoundError("Active client organization not found.")

    has_perms = await _has_permissions_column(session)
    tbl = _org_memberships_with_perms_table if has_perms else organization_memberships_table
    owner_stmt = sa.select(tbl).where(
        tbl.c.organization_id == organization_id,
        tbl.c.role == BusinessRole.client.value,
        tbl.c.is_owner.is_(True),
        tbl.c.status == MembershipStatus.active.value,
    )
    if is_postgresql_session(session):
        owner_stmt = owner_stmt.with_for_update(of=[tbl])
    current_owner_row = (await session.execute(owner_stmt)).mappings().first()
    if current_owner_row is None:
        raise ConflictError("Organization does not have an active Client owner.")
    if _as_uuid(current_owner_row["user_id"]) != current_owner_user_id:
        raise ForbiddenError("Only the current Client owner may transfer ownership.")

    new_user = (
        (
            await session.execute(
                sa.select(user_profiles_table).where(
                    user_profiles_table.c.id == new_owner_user_id,
                    user_profiles_table.c.is_active.is_(True),
                )
            )
        )
        .mappings()
        .first()
    )
    if new_user is None:
        raise NotFoundError("Target new owner user profile does not exist or is inactive.")

    # Ensure new owner has no conflicting client membership elsewhere or reviewer in same org.
    conflicting = (
        (
            await session.execute(
                sa.select(tbl).where(
                    tbl.c.user_id == new_owner_user_id,
                    tbl.c.status.in_(
                        [MembershipStatus.active.value, MembershipStatus.suspended.value]
                    ),
                )
            )
        )
        .mappings()
        .all()
    )
    existing_same_org_client: Any = None
    for m in conflicting:
        m_org = _as_uuid(m["organization_id"])
        m_role = str(m["role"])
        if m_org != organization_id and m_role == BusinessRole.client.value:
            raise ConflictError(
                "Target user already owns or belongs to another Client organization."
            )
        if m_org == organization_id and m_role == BusinessRole.reviewer.value:
            raise ConflictError("Target user is currently a Reviewer in this organization.")
        if m_org == organization_id and m_role == BusinessRole.client.value:
            existing_same_org_client = m

    ts = utcnow()
    # Demote previous owner in-place to non-owner client (or keep active non-owner client).
    old_owner_updated = (
        (
            await session.execute(
                sa.update(tbl)
                .where(tbl.c.id == current_owner_row["id"])
                .values(is_owner=False, updated_at=ts)
                .returning(tbl)
            )
        )
        .mappings()
        .one()
    )

    if existing_same_org_client is not None:
        new_owner_updated = (
            (
                await session.execute(
                    sa.update(tbl)
                    .where(tbl.c.id == existing_same_org_client["id"])
                    .values(
                        is_owner=True,
                        status=MembershipStatus.active.value,
                        updated_at=ts,
                    )
                    .returning(tbl)
                )
            )
            .mappings()
            .one()
        )
        new_owner_obj = _row_to_membership(new_owner_updated)
    else:
        new_owner_obj = await create_organization_membership(
            session,
            user_id=new_owner_user_id,
            organization_id=organization_id,
            role=BusinessRole.client,
            is_owner=True,
            status=MembershipStatus.active,
            granted_by=current_owner_user_id,
            sync_client_owner=False,
            now=ts,
        )

    await session.execute(
        sa.update(_clients_owner_table)
        .where(_clients_owner_table.c.id == organization_id)
        .values(owner_user_id=new_owner_user_id, updated_at=ts)
    )
    return _row_to_membership(old_owner_updated), new_owner_obj


async def check_ownership_consistency(
    session: AsyncSession,
    *,
    organization_id: UUID | None = None,
) -> list[dict[str, Any]]:
    """Detect divergence between clients.owner_user_id and organization_memberships.is_owner."""
    client_stmt = sa.select(
        _clients_owner_table.c.id,
        _clients_owner_table.c.owner_user_id,
        _clients_owner_table.c.is_active,
    )
    if organization_id is not None:
        client_stmt = client_stmt.where(_clients_owner_table.c.id == organization_id)
    clients = (await session.execute(client_stmt)).mappings().all()

    has_perms = await _has_permissions_column(session)
    tbl = _org_memberships_with_perms_table if has_perms else organization_memberships_table
    mem_stmt = sa.select(tbl).where(
        tbl.c.role == BusinessRole.client.value,
        tbl.c.is_owner.is_(True),
        tbl.c.status == MembershipStatus.active.value,
    )
    if organization_id is not None:
        mem_stmt = mem_stmt.where(tbl.c.organization_id == organization_id)
    owners = (await session.execute(mem_stmt)).mappings().all()

    owners_by_org: dict[UUID, list[UUID]] = {}
    for row in owners:
        oid = _as_uuid(row["organization_id"])
        owners_by_org.setdefault(oid, []).append(_as_uuid(row["user_id"]))

    divergences: list[dict[str, Any]] = []
    for c in clients:
        oid = _as_uuid(c["id"])
        legacy_owner = _as_uuid(c["owner_user_id"]) if c["owner_user_id"] is not None else None
        mem_owners = owners_by_org.get(oid, [])
        if len(mem_owners) > 1:
            divergences.append(
                {
                    "organization_id": oid,
                    "issue": "multiple_active_membership_owners",
                    "legacy_owner_user_id": legacy_owner,
                    "membership_owner_user_ids": mem_owners,
                }
            )
        elif len(mem_owners) == 0 and legacy_owner is not None:
            divergences.append(
                {
                    "organization_id": oid,
                    "issue": "missing_membership_owner",
                    "legacy_owner_user_id": legacy_owner,
                    "membership_owner_user_ids": [],
                }
            )
        elif len(mem_owners) == 1 and legacy_owner != mem_owners[0]:
            divergences.append(
                {
                    "organization_id": oid,
                    "issue": "owner_mismatch",
                    "legacy_owner_user_id": legacy_owner,
                    "membership_owner_user_ids": mem_owners,
                }
            )
    return divergences


async def backfill_organization_memberships(
    session: AsyncSession,
) -> MembershipBackfillReport:
    """Validate preflight invariants and idempotently backfill Client and Reviewer memberships."""
    clients = (await session.execute(sa.select(_clients_owner_table))).mappings().all()
    profiles = (await session.execute(sa.select(user_profiles_table))).mappings().all()
    staff_rows = (
        (await session.execute(sa.select(staff_organization_memberships_table))).mappings().all()
    )
    has_perms = await _has_permissions_column(session)
    tbl = _org_memberships_with_perms_table if has_perms else organization_memberships_table
    existing_rows = (await session.execute(sa.select(tbl))).mappings().all()

    clients_by_id = {_as_uuid(c["id"]): c for c in clients}
    profiles_by_id = {_as_uuid(p["id"]): p for p in profiles}
    current_by_pair = {
        (_as_uuid(r["user_id"]), _as_uuid(r["organization_id"])): r
        for r in existing_rows
        if str(r["status"]) in (MembershipStatus.active.value, MembershipStatus.suspended.value)
    }

    # 1. Preflight checks
    client_users_by_org: dict[UUID, list[Any]] = {}
    for p in profiles:
        if str(p["role"]) == BusinessRole.client.value:
            raw_org = p["organization_id"]
            if raw_org is None or _as_uuid(raw_org) not in clients_by_id:
                raise ConflictError(
                    f"Orphaned client profile {p['id']} references missing organization."
                )
            client_users_by_org.setdefault(_as_uuid(raw_org), []).append(p)

    for som in staff_rows:
        uid = _as_uuid(som["user_id"])
        oid = _as_uuid(som["organization_id"])
        if uid not in profiles_by_id or oid not in clients_by_id:
            raise ConflictError(
                f"Orphaned staff_organization_memberships row {som['id']} detected."
            )
        p = profiles_by_id[uid]
        if str(p["role"]) == BusinessRole.client.value and _as_uuid(p["organization_id"]) == oid:
            raise ConflictError(
                f"User {uid} holds conflicting client profile and staff membership in {oid}."
            )

    for oid, c in clients_by_id.items():
        raw_owner = c["owner_user_id"]
        if raw_owner is not None:
            owner_id = _as_uuid(raw_owner)
            owner_prof = profiles_by_id.get(owner_id)
            if (
                owner_prof is None
                or str(owner_prof["role"]) != BusinessRole.client.value
                or _as_uuid(owner_prof["organization_id"]) != oid
            ):
                raise ConflictError(f"Organization {oid} has invalid owner_user_id={owner_id}.")
        else:
            candidates = client_users_by_org.get(oid, [])
            if len(candidates) > 1:
                raise ConflictError(
                    f"Organization {oid} has NULL owner_user_id and multiple client candidates."
                )

    report = MembershipBackfillReport()
    ts = utcnow()

    # 2. Synchronize missing clients.owner_user_id when there is a sole client user.
    resolved_owners: dict[UUID, UUID | None] = {}
    for oid, c in clients_by_id.items():
        if c["owner_user_id"] is not None:
            resolved_owners[oid] = _as_uuid(c["owner_user_id"])
        else:
            candidates = client_users_by_org.get(oid, [])
            if len(candidates) == 1:
                sole_uid = _as_uuid(candidates[0]["id"])
                resolved_owners[oid] = sole_uid
                await session.execute(
                    sa.update(_clients_owner_table)
                    .where(_clients_owner_table.c.id == oid)
                    .values(owner_user_id=sole_uid, updated_at=ts)
                )
                report.owners_synchronized += 1
            else:
                resolved_owners[oid] = None

    # 3. Backfill Client memberships
    for p in profiles:
        if str(p["role"]) != BusinessRole.client.value:
            continue
        uid = _as_uuid(p["id"])
        oid = _as_uuid(p["organization_id"])
        if (uid, oid) in current_by_pair:
            report.skipped_existing += 1
            continue
        is_owner = resolved_owners.get(oid) == uid
        status = MembershipStatus.active if bool(p["is_active"]) else MembershipStatus.suspended
        await session.execute(
            sa.insert(organization_memberships_table).values(
                id=uuid4(),
                user_id=uid,
                organization_id=oid,
                role=BusinessRole.client.value,
                is_owner=is_owner,
                status=status.value,
                granted_by=None,
                created_at=p["created_at"],
                updated_at=p["updated_at"],
                revoked_at=None,
            )
        )
        current_by_pair[(uid, oid)] = True
        report.clients_backfilled += 1

    # 4. Backfill Reviewer memberships & preserve legacy Admin records without promotion
    for som in staff_rows:
        uid = _as_uuid(som["user_id"])
        oid = _as_uuid(som["organization_id"])
        staff_role = str(som["staff_role"])
        if staff_role == "admin":
            report.preserved_legacy_admins.append(
                LegacyAdminRecord(
                    user_id=uid,
                    organization_id=oid,
                    source="staff_organization_memberships",
                    is_active=bool(som["is_active"]),
                )
            )
            continue
        if staff_role != BusinessRole.reviewer.value:
            continue
        if (uid, oid) in current_by_pair:
            report.skipped_existing += 1
            continue
        p = profiles_by_id[uid]
        is_active = bool(som["is_active"]) and bool(p["is_active"])
        status = MembershipStatus.active if is_active else MembershipStatus.suspended
        await session.execute(
            sa.insert(organization_memberships_table).values(
                id=uuid4(),
                user_id=uid,
                organization_id=oid,
                role=BusinessRole.reviewer.value,
                is_owner=False,
                status=status.value,
                granted_by=_as_uuid(som["granted_by"]) if som["granted_by"] is not None else None,
                created_at=som["created_at"],
                updated_at=som["updated_at"],
                revoked_at=None,
            )
        )
        current_by_pair[(uid, oid)] = True
        report.reviewers_backfilled += 1

    # Also surface any admin user_profiles without staff_organization_memberships rows
    admin_som_users = {
        _as_uuid(s["user_id"]) for s in staff_rows if str(s["staff_role"]) == "admin"
    }
    for p in profiles:
        if str(p["role"]) == "admin" and _as_uuid(p["id"]) not in admin_som_users:
            report.preserved_legacy_admins.append(
                LegacyAdminRecord(
                    user_id=_as_uuid(p["id"]),
                    organization_id=None,
                    source="user_profiles",
                    is_active=bool(p["is_active"]),
                )
            )

    return report
