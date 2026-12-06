"""PostgreSQL tenancy, staff membership, and X-Organization-Id resolution helpers (CR-012)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, MetaData, Table, Text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import BadRequestError, ConflictError, ForbiddenError
from backend.db.documents import clients_table, user_profiles_table
from backend.schemas.bookkeeping import Client
from backend.schemas.shared.enums import Role

_METADATA = MetaData()

staff_organization_memberships_table = Table(
    "staff_organization_memberships",
    _METADATA,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column("user_id", PG_UUID(as_uuid=True), nullable=False),
    Column("staff_role", Text, nullable=False),
    Column(
        "organization_id",
        PG_UUID(as_uuid=True),
        ForeignKey("clients.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("is_active", Boolean, nullable=False),
    Column(
        "granted_by",
        PG_UUID(as_uuid=True),
        ForeignKey("user_profiles.id", ondelete="RESTRICT"),
        nullable=True,
    ),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


def parse_organization_id_header(raw_header: str | None) -> UUID:
    """Validate required X-Organization-Id header strictly as a UUID (never query params)."""
    if raw_header is None or not raw_header.strip():
        raise BadRequestError(
            "X-Organization-Id header is required for organization-scoped staff requests."
        )
    try:
        return UUID(raw_header.strip())
    except ValueError as exc:
        raise BadRequestError("Malformed X-Organization-Id header; expected a valid UUID.") from exc


def is_postgresql_session(session: AsyncSession) -> bool:
    """Return True only when the SQLAlchemy AsyncSession is bound to PostgreSQL."""
    bind = session.get_bind() if hasattr(session, "get_bind") else None
    return getattr(getattr(bind, "dialect", None), "name", None) == "postgresql"


def _row_to_client(row: Any) -> Client:
    return Client(
        id=row["id"],
        name=row["name"],
        gstin=row["gstin"],
        state_code=row["state_code"],
        business_type=row["business_type"],
        filing_frequency=row["filing_frequency"],
    )


async def has_staff_organization_memberships_table(session: AsyncSession) -> bool:
    """Return True when `staff_organization_memberships` exists without aborting an active tx."""
    if is_postgresql_session(session):
        row = (
            await session.execute(
                sa.text("SELECT to_regclass('staff_organization_memberships') IS NOT NULL")
            )
        ).scalar_one_or_none()
        return bool(row)
    row = (
        await session.execute(
            sa.text(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'table' AND name = 'staff_organization_memberships'"
            )
        )
    ).first()
    return row is not None


async def get_client_summary_by_id(
    session: AsyncSession,
    *,
    organization_id: UUID,
    require_active: bool = True,
) -> Client | None:
    """Fetch persisted Client summary row by organization ID."""
    stmt = sa.select(clients_table).where(clients_table.c.id == organization_id)
    if require_active:
        stmt = stmt.where(clients_table.c.is_active.is_(True))
    row = (await session.execute(stmt)).mappings().first()
    return _row_to_client(row) if row is not None else None


async def verify_staff_org_membership(
    session: AsyncSession,
    *,
    user_id: UUID,
    expected_role: Role,
    organization_id: UUID,
    for_share: bool = False,
) -> Client:
    """Verify active staff user_profile + active membership row + active target client."""
    if expected_role not in (Role.reviewer, Role.admin):
        raise ForbiddenError("Staff membership lookup requires reviewer or admin role.")

    if expected_role == Role.admin:
        from backend.db.memberships import has_organization_memberships_table

        if await has_organization_memberships_table(session):
            raise ForbiddenError(
                "Legacy admin accounts do not have organization-scoped business permissions; "
                "an explicit reviewer membership is required."
            )

    if expected_role == Role.reviewer:
        from backend.db.memberships import (
            has_organization_memberships_table,
            organization_memberships_table,
            verify_organization_membership,
        )
        from backend.schemas.membership import BusinessRole

        if await has_organization_memberships_table(session):
            existing_mem = (
                (
                    await session.execute(
                        sa.select(
                            organization_memberships_table.c.id,
                            organization_memberships_table.c.status,
                            organization_memberships_table.c.role,
                        ).where(
                            organization_memberships_table.c.user_id == user_id,
                            organization_memberships_table.c.organization_id == organization_id,
                        )
                    )
                )
                .mappings()
                .all()
            )
            if existing_mem:
                _, client_obj = await verify_organization_membership(
                    session,
                    user_id=user_id,
                    organization_id=organization_id,
                    required_role=BusinessRole.reviewer,
                    for_share=for_share,
                )
                return client_obj

    if not await has_staff_organization_memberships_table(session):
        raise ForbiddenError("Staff user is not authorized for the requested organization.")

    stmt = (
        sa.select(
            clients_table,
            staff_organization_memberships_table.c.staff_role,
            staff_organization_memberships_table.c.is_active.label("membership_active"),
            user_profiles_table.c.role.label("profile_role"),
            user_profiles_table.c.is_active.label("profile_active"),
            user_profiles_table.c.organization_id.label("profile_org_id"),
        )
        .select_from(
            staff_organization_memberships_table.join(
                user_profiles_table,
                user_profiles_table.c.id == staff_organization_memberships_table.c.user_id,
            ).join(
                clients_table,
                clients_table.c.id == staff_organization_memberships_table.c.organization_id,
            )
        )
        .where(
            staff_organization_memberships_table.c.user_id == user_id,
            staff_organization_memberships_table.c.organization_id == organization_id,
        )
    )
    if for_share and is_postgresql_session(session):
        stmt = stmt.with_for_update(
            read=True,
            of=[staff_organization_memberships_table, user_profiles_table],
        )
    row = (await session.execute(stmt)).mappings().first()
    if row is None:
        raise ForbiddenError("Staff user is not authorized for the requested organization.")
    if not bool(row["profile_active"]) or row["profile_role"] != expected_role.value:
        raise ForbiddenError("Active matching staff profile is required.")
    if row["profile_org_id"] is not None:
        raise ForbiddenError("Staff user profiles must remain organization-unscoped.")
    if row["staff_role"] != expected_role.value or not bool(row["membership_active"]):
        raise ForbiddenError("Organization membership is inactive or role-mismatched.")
    if not bool(row["is_active"]):
        raise ForbiddenError("Target client organization does not exist or is inactive.")
    return _row_to_client(row)


async def list_authorized_organizations_for_staff(
    session: AsyncSession,
    *,
    user_id: UUID,
    expected_role: Role,
) -> list[Client]:
    """Return ONLY active client organizations explicitly granted to this staff user."""
    if expected_role not in (Role.reviewer, Role.admin):
        raise ForbiddenError("Only reviewer or admin users may list staff organizations.")

    orgs_by_id: dict[UUID, Client] = {}
    blocked_org_ids: set[UUID] = set()

    if expected_role == Role.admin:
        from backend.db.memberships import has_organization_memberships_table

        if await has_organization_memberships_table(session):
            return []

    if expected_role == Role.reviewer:
        from backend.db.memberships import (
            has_organization_memberships_table,
            list_authorized_organizations_by_membership,
            organization_memberships_table,
        )
        from backend.schemas.membership import BusinessRole, MembershipStatus

        if await has_organization_memberships_table(session):
            for c in await list_authorized_organizations_by_membership(
                session, user_id=user_id, role=BusinessRole.reviewer
            ):
                orgs_by_id[c.id] = c
            inactive_rows = (
                await session.execute(
                    sa.select(organization_memberships_table.c.organization_id).where(
                        organization_memberships_table.c.user_id == user_id,
                        organization_memberships_table.c.status.in_(
                            [MembershipStatus.suspended.value, MembershipStatus.revoked.value]
                        ),
                    )
                )
            ).all()
            for r in inactive_rows:
                raw_oid = r[0]
                blocked_org_ids.add(raw_oid if isinstance(raw_oid, UUID) else UUID(str(raw_oid)))

    if not await has_staff_organization_memberships_table(session):
        return sorted(orgs_by_id.values(), key=lambda c: (c.name, str(c.id)))

    stmt = (
        sa.select(clients_table)
        .select_from(
            staff_organization_memberships_table.join(
                user_profiles_table,
                user_profiles_table.c.id == staff_organization_memberships_table.c.user_id,
            ).join(
                clients_table,
                clients_table.c.id == staff_organization_memberships_table.c.organization_id,
            )
        )
        .where(
            staff_organization_memberships_table.c.user_id == user_id,
            staff_organization_memberships_table.c.staff_role == expected_role.value,
            staff_organization_memberships_table.c.is_active.is_(True),
            user_profiles_table.c.is_active.is_(True),
            user_profiles_table.c.role == expected_role.value,
            user_profiles_table.c.organization_id.is_(None),
            clients_table.c.is_active.is_(True),
        )
        .order_by(clients_table.c.name.asc(), clients_table.c.id.asc())
    )
    rows = (await session.execute(stmt)).mappings().all()
    for r in rows:
        c = _row_to_client(r)
        if c.id not in blocked_org_ids and c.id not in orgs_by_id:
            orgs_by_id[c.id] = c
    return sorted(orgs_by_id.values(), key=lambda c: (c.name, str(c.id)))


async def resolve_authorized_organization_for_actor(
    session: AsyncSession,
    *,
    user_id: UUID,
    role: Role,
    profile_organization_id: UUID | None,
    header_organization_id: str | None = None,
) -> Client:
    """Resolve and validate target organization from DB profile (client) or X-Organization-Id."""
    if role == Role.client:
        if profile_organization_id is None:
            raise ForbiddenError("Client profile is missing bound organization scope.")
        if header_organization_id is not None and header_organization_id.strip():
            requested = parse_organization_id_header(header_organization_id)
            if requested != profile_organization_id:
                raise ForbiddenError("Client users cannot access or override another organization.")
        client_obj = await get_client_summary_by_id(
            session, organization_id=profile_organization_id, require_active=True
        )
        if client_obj is None:
            raise ForbiddenError("Client organization is missing or inactive.")
        return client_obj

    target_org_id = parse_organization_id_header(header_organization_id)
    return await verify_staff_org_membership(
        session,
        user_id=user_id,
        expected_role=role,
        organization_id=target_org_id,
    )


async def update_authorized_client_business_name(
    session: AsyncSession,
    *,
    organization_id: UUID,
    actor_user_id: UUID,
    actor_role: Role,
    new_name: str,
    expected_name: str | None = None,
) -> tuple[Client, str, bool]:
    """Atomically rename an authorized active `clients` organization record and log audit."""
    if actor_role not in (Role.client, Role.admin):
        raise ForbiddenError(
            "Only a business client owner or authorized organization administrator may update "
            "the business name."
        )

    from backend.db.runtime.tables import utcnow
    from backend.db.runtime.tools import record_runtime_audit_event

    stmt = sa.select(clients_table).where(
        clients_table.c.id == organization_id,
        clients_table.c.is_active.is_(True),
    )
    if is_postgresql_session(session):
        stmt = stmt.with_for_update(of=[clients_table])
    current = (await session.execute(stmt)).mappings().first()
    if current is None:
        raise ForbiddenError("Client organization does not exist or is inactive.")

    previous_name = str(current["name"])
    expected_clean = expected_name.strip() if expected_name is not None else None
    if expected_clean is not None and previous_name != expected_clean:
        raise ConflictError(
            "Business name was updated in another session. Reload the latest business profile "
            "before saving again.",
            code="STALE_BUSINESS_PROFILE",
        )

    if new_name == previous_name:
        return _row_to_client(current), previous_name, False

    now = utcnow()
    upd_stmt = sa.update(clients_table).where(
        clients_table.c.id == organization_id,
        clients_table.c.is_active.is_(True),
    )
    if expected_clean is not None:
        upd_stmt = upd_stmt.where(clients_table.c.name == expected_clean)
    result = await session.execute(
        upd_stmt.values(name=new_name, updated_at=now).returning(clients_table)
    )
    updated_row = result.mappings().first()
    if updated_row is None:
        raise ConflictError(
            "Business name was updated concurrently. Reload the latest business profile.",
            code="STALE_BUSINESS_PROFILE",
        )

    await record_runtime_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role.value,
        event_type="business_profile.name_updated",
        entity_type="client",
        entity_id=organization_id,
        details={
            "previous_name": previous_name,
            "new_name": new_name,
            "changed_fields": ["name"],
        },
    )
    return _row_to_client(updated_row), previous_name, True
