"""Database-backed authentication identity and organization context route."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import (
    DEV_ORGANIZATION_ID,
    AuthContext,
    VerifiedJwtIdentity,
    _extract_bearer_token,
    fetch_supabase_auth_user,
    get_current_user,
    get_optional_db_session,
    get_verified_jwt_identity,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import ForbiddenError, ServiceUnavailableError
from backend.db.documents import user_profiles_table
from backend.db.runtime.tables import utcnow
from backend.db.tenancy import (
    get_client_summary_by_id,
    list_authorized_organizations_for_staff,
    resolve_authorized_organization_for_actor,
    update_authorized_client_business_name,
)
from backend.rules.gst.onboarding_rules import normalize_and_validate_business_name
from backend.schemas.bookkeeping import Client
from backend.schemas.membership import (
    AccountAuthState,
    BusinessRole,
    MembershipCollection,
    MembershipStatus,
    OrganizationMembership,
    WorkspaceType,
)
from backend.schemas.shared.enums import Role

router = APIRouter(prefix="/auth", tags=["auth"])


class AuthMeOut(BaseModel):
    """Response model for `/api/v1/auth/me`."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    organization_id: UUID | None = None
    role: Role
    is_active: bool = True
    email_verified: bool = False
    account_state: AccountAuthState | None = None
    profile_completed: bool = True
    onboarding_state: str | None = None
    client: Client | None = None
    authorized_organizations: list[Client] = Field(default_factory=list)
    memberships: list[OrganizationMembership] = Field(default_factory=list)
    active_membership: OrganizationMembership | None = None
    available_workspaces: list[WorkspaceType] = Field(default_factory=list)
    is_owner: bool = False


class ProfileSyncOut(BaseModel):
    """Response model for `/api/v1/auth/sync-profile`."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    has_profile: bool
    email: str | None = None
    email_verified: bool = False
    display_name: str | None = None
    updated: bool = False
    account_state: AccountAuthState


def _derive_account_state(
    *,
    auth_mode: str,
    email_verified: bool,
    available_workspaces: list[WorkspaceType],
    authorized_count: int,
) -> AccountAuthState:
    if auth_mode == "prod" and not email_verified:
        return AccountAuthState.email_unverified
    has_biz = WorkspaceType.my_business in available_workspaces
    has_rev = WorkspaceType.review_work in available_workspaces
    if has_biz and has_rev:
        return AccountAuthState.dual_role
    if has_biz:
        return AccountAuthState.active_client
    if has_rev and authorized_count > 0:
        return AccountAuthState.active_reviewer
    return AccountAuthState.no_active_membership


class BusinessProfileUpdateRequest(BaseModel):
    """Request body for updating the authenticated organization's canonical business name."""

    model_config = ConfigDict(extra="forbid")

    name: str
    expected_name: str | None = Field(default=None, max_length=120)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return normalize_and_validate_business_name(value)

    @field_validator("expected_name")
    @classmethod
    def _normalize_expected_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class BusinessProfileUpdateOut(BaseModel):
    """Response model returned after updating an organization's business display name."""

    model_config = ConfigDict(extra="forbid")

    client: Client
    previous_name: str
    updated: bool


def _dev_unconfigured_db_client(organization_id: UUID | None) -> Client | None:
    if organization_id is None:
        return None
    if organization_id == DEV_ORGANIZATION_ID:
        return Client(
            id=DEV_ORGANIZATION_ID,
            name="Sharma Traders Pvt Ltd",
            gstin="29AABCS1429B1Z5",
            state_code="29",
            business_type="pvt_ltd",
            filing_frequency="monthly",
            is_active=True,
        )
    return None


@router.get(
    "/me",
    response_model=AuthMeOut,
    summary="Get current authenticated user, active client selection, and authorized orgs",
)
async def get_me(
    current_user: AuthContext = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    session: AsyncSession | None = Depends(get_optional_db_session),
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> AuthMeOut:
    """Return verified user context and DB-backed organization authorization."""
    if settings.AUTH_MODE == "prod":
        if session is None:
            raise ServiceUnavailableError("Database session is unavailable for /auth/me.")
        auth_header = authorization if isinstance(authorization, str) else None
        token = _extract_bearer_token(auth_header)
        auth_user = await fetch_supabase_auth_user(
            token,
            settings=settings,
            expected_user_id=current_user.user_id,
        )
        prod_email_verified = auth_user.email_verified
        entered_in_tx = session.in_transaction()
        try:
            membership_collection = MembershipCollection(
                user_id=current_user.user_id,
                memberships=current_user.memberships,
            )
            if current_user.role == Role.client:
                if current_user.organization_id is None:
                    raise ForbiddenError("Client user is missing organization scope.")
                client_obj = await get_client_summary_by_id(
                    session,
                    organization_id=current_user.organization_id,
                    require_active=True,
                )
                if client_obj is None:
                    raise ForbiddenError("Client organization does not exist or is inactive.")
                authorized_orgs = [client_obj]
                if membership_collection.reviewer_memberships:
                    from backend.db.memberships import list_authorized_organizations_by_membership

                    authorized_orgs = await list_authorized_organizations_by_membership(
                        session, user_id=current_user.user_id
                    )
                workspaces = (
                    membership_collection.available_workspaces
                    if current_user.memberships
                    else [WorkspaceType.my_business]
                )
                return AuthMeOut(
                    user_id=current_user.user_id,
                    organization_id=client_obj.id,
                    role=current_user.role,
                    is_active=current_user.is_active,
                    email_verified=prod_email_verified,
                    account_state=_derive_account_state(
                        auth_mode=settings.AUTH_MODE,
                        email_verified=prod_email_verified,
                        available_workspaces=workspaces,
                        authorized_count=len(authorized_orgs),
                    ),
                    profile_completed=True,
                    onboarding_state="onboarding_completed",
                    client=client_obj,
                    authorized_organizations=authorized_orgs,
                    memberships=current_user.memberships,
                    active_membership=current_user.active_membership,
                    available_workspaces=workspaces,
                    is_owner=(
                        bool(current_user.active_membership.is_owner)
                        if current_user.active_membership is not None
                        else False
                    ),
                )

            authorized = await list_authorized_organizations_for_staff(
                session,
                user_id=current_user.user_id,
                expected_role=current_user.role,
            )
            selected_client: Client | None = None
            if current_user.organization_id is not None:
                selected_client = next(
                    (org for org in authorized if org.id == current_user.organization_id),
                    None,
                )
                if selected_client is None:
                    raise ForbiddenError(
                        "Staff user is not authorized for the requested organization."
                    )
            workspaces = (
                membership_collection.available_workspaces
                if current_user.memberships
                else (
                    [WorkspaceType.review_work]
                    if current_user.role == Role.reviewer and authorized
                    else []
                )
            )
            return AuthMeOut(
                user_id=current_user.user_id,
                organization_id=current_user.organization_id,
                role=current_user.role,
                is_active=current_user.is_active,
                email_verified=prod_email_verified,
                account_state=_derive_account_state(
                    auth_mode=settings.AUTH_MODE,
                    email_verified=prod_email_verified,
                    available_workspaces=workspaces,
                    authorized_count=len(authorized),
                ),
                profile_completed=True,
                onboarding_state=None,
                client=selected_client,
                authorized_organizations=authorized,
                memberships=current_user.memberships,
                active_membership=current_user.active_membership,
                available_workspaces=workspaces,
                is_owner=False,
            )
        finally:
            if not entered_in_tx and session.in_transaction():
                await session.rollback()

    # AUTH_MODE=dev: read DB when configured, or fall back in DB-less tests.
    dev_workspaces = (
        [WorkspaceType.my_business]
        if current_user.role == Role.client
        else ([WorkspaceType.review_work] if current_user.role == Role.reviewer else [])
    )
    if session is None:
        client_obj = _dev_unconfigured_db_client(current_user.organization_id)
        return AuthMeOut(
            user_id=current_user.user_id,
            organization_id=current_user.organization_id,
            role=current_user.role,
            is_active=current_user.is_active,
            email_verified=current_user.email_verified,
            account_state=_derive_account_state(
                auth_mode=settings.AUTH_MODE,
                email_verified=current_user.email_verified,
                available_workspaces=dev_workspaces,
                authorized_count=1 if client_obj is not None else 0,
            ),
            profile_completed=True,
            onboarding_state="onboarding_completed",
            client=client_obj,
            authorized_organizations=[client_obj] if client_obj is not None else [],
            available_workspaces=dev_workspaces,
            is_owner=(current_user.role == Role.client),
        )

    entered_in_tx = session.in_transaction()
    try:
        prof = (
            (
                await session.execute(
                    sa.select(
                        user_profiles_table.c.id,
                        user_profiles_table.c.is_active,
                    ).where(user_profiles_table.c.id == current_user.user_id)
                )
            )
            .mappings()
            .first()
        )
        if prof is None or not bool(prof["is_active"]):
            return AuthMeOut(
                user_id=current_user.user_id,
                organization_id=None,
                role=current_user.role,
                is_active=False if prof is not None else current_user.is_active,
                email_verified=current_user.email_verified,
                account_state=AccountAuthState.no_active_membership,
                profile_completed=False,
                onboarding_state=None,
                client=None,
                authorized_organizations=[],
                memberships=[],
                active_membership=None,
                available_workspaces=[],
                is_owner=False,
            )

        client_obj = (
            await get_client_summary_by_id(
                session,
                organization_id=current_user.organization_id,
                require_active=True,
            )
            if current_user.organization_id is not None
            else None
        )

        memberships: list[OrganizationMembership] = []
        authorized_orgs: list[Client] = [client_obj] if client_obj is not None else []
        try:
            from backend.db.memberships import (
                has_organization_memberships_table,
                list_authorized_organizations_by_membership,
                list_user_memberships,
            )

            if await has_organization_memberships_table(session):
                membership_collection = await list_user_memberships(
                    session,
                    user_id=current_user.user_id,
                )
                memberships = list(membership_collection.memberships)
                if memberships:
                    authorized_orgs = await list_authorized_organizations_by_membership(
                        session,
                        user_id=current_user.user_id,
                    )
        except SQLAlchemyError:
            memberships = []

        membership_collection = MembershipCollection(
            user_id=current_user.user_id,
            memberships=memberships,
        )
        active_membership = (
            next(
                (m for m in memberships if m.organization_id == current_user.organization_id),
                None,
            )
            if current_user.organization_id is not None
            else None
        )
        if memberships:
            workspaces = membership_collection.available_workspaces
        elif client_obj is not None:
            workspaces = dev_workspaces
        else:
            workspaces = []

        return AuthMeOut(
            user_id=current_user.user_id,
            organization_id=client_obj.id if client_obj is not None else None,
            role=current_user.role,
            is_active=current_user.is_active,
            email_verified=current_user.email_verified,
            account_state=_derive_account_state(
                auth_mode=settings.AUTH_MODE,
                email_verified=current_user.email_verified,
                available_workspaces=workspaces,
                authorized_count=len(authorized_orgs),
            ),
            profile_completed=True,
            onboarding_state="onboarding_completed" if client_obj is not None else None,
            client=client_obj,
            authorized_organizations=authorized_orgs,
            memberships=memberships,
            active_membership=active_membership,
            available_workspaces=workspaces,
            is_owner=(
                bool(active_membership.is_owner)
                if active_membership is not None
                else (current_user.role == Role.client and client_obj is not None)
            ),
        )
    finally:
        if not entered_in_tx and session.in_transaction():
            await session.rollback()


@router.post(
    "/sync-profile",
    response_model=ProfileSyncOut,
    summary="Safely synchronize verified identity email/display name on existing user profile",
)
async def sync_profile(
    identity: VerifiedJwtIdentity = Depends(get_verified_jwt_identity),
    settings: Settings = Depends(get_settings),
    session: AsyncSession | None = Depends(get_optional_db_session),
) -> ProfileSyncOut:
    """Sync verified JWT email (never trusting unverified metadata) without altering roles."""
    if settings.AUTH_MODE == "prod" and not identity.email_verified:
        return ProfileSyncOut(
            user_id=identity.user_id,
            has_profile=False,
            email=None,
            email_verified=False,
            display_name=None,
            updated=False,
            account_state=AccountAuthState.email_unverified,
        )
    if session is None:
        return ProfileSyncOut(
            user_id=identity.user_id,
            has_profile=True,
            email=identity.email,
            email_verified=identity.email_verified,
            display_name=identity.full_name,
            updated=False,
            account_state=AccountAuthState.active_client,
        )

    entered_in_tx = session.in_transaction()
    try:
        prof = (
            (
                await session.execute(
                    sa.select(user_profiles_table).where(
                        user_profiles_table.c.id == identity.user_id
                    )
                )
            )
            .mappings()
            .first()
        )
        if prof is None:
            return ProfileSyncOut(
                user_id=identity.user_id,
                has_profile=False,
                email=identity.email if identity.email_verified else None,
                email_verified=identity.email_verified,
                display_name=identity.full_name,
                updated=False,
                account_state=AccountAuthState.profile_incomplete,
            )

        updates: dict[str, object] = {}
        if identity.email_verified and identity.email and prof["email"] != identity.email:
            updates["email"] = identity.email
        if prof["display_name"] is None and identity.full_name:
            updates["display_name"] = identity.full_name

        updated_flag = False
        if updates:
            updates["updated_at"] = utcnow()
            await session.execute(
                sa.update(user_profiles_table)
                .where(user_profiles_table.c.id == identity.user_id)
                .values(**updates)
            )
            if not entered_in_tx:
                await session.commit()
            updated_flag = True

        return ProfileSyncOut(
            user_id=identity.user_id,
            has_profile=True,
            email=str(updates.get("email") or prof["email"])
            if (updates.get("email") or prof["email"])
            else None,
            email_verified=identity.email_verified,
            display_name=str(updates.get("display_name") or prof["display_name"])
            if (updates.get("display_name") or prof["display_name"])
            else None,
            updated=updated_flag,
            account_state=AccountAuthState.active_client
            if str(prof["role"]) == Role.client.value
            else AccountAuthState.active_reviewer,
        )
    finally:
        if not entered_in_tx and session.in_transaction():
            await session.rollback()


@router.patch(
    "/business-profile",
    response_model=BusinessProfileUpdateOut,
    summary="Update authenticated organization's canonical business display name",
)
async def update_business_profile(
    payload: BusinessProfileUpdateRequest,
    current_user: AuthContext = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    session: AsyncSession | None = Depends(get_optional_db_session),
    x_organization_id: str | None = Header(default=None, alias="X-Organization-Id"),
) -> BusinessProfileUpdateOut:
    """Allow an active client owner or authorized org admin to rename the canonical client."""
    if session is None:
        raise ServiceUnavailableError(
            "Database session is unavailable for business profile updates."
        )
    if current_user.role not in (Role.client, Role.admin):
        raise ForbiddenError(
            "Only a business client owner or authorized organization administrator may update "
            "the business name."
        )
    if current_user.role == Role.client and current_user.active_membership is not None:
        am = current_user.active_membership
        if (
            am.role != BusinessRole.client
            or am.status != MembershipStatus.active
            or not am.is_owner
        ):
            raise ForbiddenError(
                "Only the active Client owner or authorized organization administrator may update "
                "the business name."
            )

    async def _run_update() -> BusinessProfileUpdateOut:
        from backend.db.memberships import (
            has_organization_memberships_table,
            list_user_memberships,
            organization_memberships_table,
            verify_organization_membership,
        )

        if settings.AUTH_MODE == "prod":
            target_client = await resolve_authorized_organization_for_actor(
                session,
                user_id=current_user.user_id,
                role=current_user.role,
                profile_organization_id=current_user.organization_id,
                header_organization_id=x_organization_id,
            )
            target_org_id = target_client.id
        elif current_user.role == Role.client:
            if current_user.organization_id is None:
                raise ForbiddenError("Client profile is missing bound organization scope.")
            if x_organization_id is not None and x_organization_id.strip():
                from backend.db.tenancy import parse_organization_id_header

                if parse_organization_id_header(x_organization_id) != current_user.organization_id:
                    raise ForbiddenError(
                        "Client users cannot access or override another organization."
                    )
            target_org_id = current_user.organization_id
        else:
            # Local AUTH_MODE=dev admin convenience with header validation when provided.
            from backend.db.tenancy import parse_organization_id_header

            target_org_id = (
                parse_organization_id_header(x_organization_id)
                if x_organization_id is not None and x_organization_id.strip()
                else current_user.organization_id
            )
            if target_org_id is None:
                raise ForbiddenError("Organization selection is required.")

        if current_user.role == Role.client and await has_organization_memberships_table(session):
            if settings.AUTH_MODE == "prod":
                await verify_organization_membership(
                    session,
                    user_id=current_user.user_id,
                    organization_id=target_org_id,
                    required_role=BusinessRole.client,
                    require_owner=True,
                )
            else:
                user_mems = await list_user_memberships(
                    session, user_id=current_user.user_id, include_inactive=True
                )
                org_has_owner = (
                    await session.execute(
                        sa.select(organization_memberships_table.c.id).where(
                            organization_memberships_table.c.organization_id == target_org_id,
                            organization_memberships_table.c.role == BusinessRole.client.value,
                            organization_memberships_table.c.is_owner.is_(True),
                            organization_memberships_table.c.status.in_(
                                [MembershipStatus.active.value, MembershipStatus.suspended.value]
                            ),
                        )
                    )
                ).first()
                if user_mems.memberships or org_has_owner is not None:
                    await verify_organization_membership(
                        session,
                        user_id=current_user.user_id,
                        organization_id=target_org_id,
                        required_role=BusinessRole.client,
                        require_owner=True,
                    )

        updated_client, previous_name, changed = await update_authorized_client_business_name(
            session,
            organization_id=target_org_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role,
            new_name=payload.name,
            expected_name=payload.expected_name,
        )
        return BusinessProfileUpdateOut(
            client=updated_client,
            previous_name=previous_name,
            updated=changed,
        )

    if session.in_transaction():
        return await _run_update()
    async with session.begin():
        return await _run_update()
