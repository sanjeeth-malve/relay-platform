"""Database-backed authentication identity and organization context route."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import (
    DEV_ORGANIZATION_ID,
    AuthContext,
    get_current_user,
    get_optional_db_session,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import ForbiddenError, ServiceUnavailableError
from backend.db.tenancy import (
    get_client_summary_by_id,
    list_authorized_organizations_for_staff,
    resolve_authorized_organization_for_actor,
    update_authorized_client_business_name,
)
from backend.rules.gst.onboarding_rules import normalize_and_validate_business_name
from backend.schemas.bookkeeping import Client
from backend.schemas.shared.enums import Role

router = APIRouter(prefix="/auth", tags=["auth"])


class AuthMeOut(BaseModel):
    """Response model for `/api/v1/auth/me`."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    organization_id: UUID | None = None
    role: Role
    is_active: bool = True
    client: Client | None = None
    authorized_organizations: list[Client] = Field(default_factory=list)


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
) -> AuthMeOut:
    """Return verified user context and DB-backed organization authorization."""
    if settings.AUTH_MODE == "prod":
        if session is None:
            raise ServiceUnavailableError("Database session is unavailable for /auth/me.")
        entered_in_tx = session.in_transaction()
        try:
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
                return AuthMeOut(
                    user_id=current_user.user_id,
                    organization_id=client_obj.id,
                    role=current_user.role,
                    is_active=current_user.is_active,
                    client=client_obj,
                    authorized_organizations=[client_obj],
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
            return AuthMeOut(
                user_id=current_user.user_id,
                organization_id=current_user.organization_id,
                role=current_user.role,
                is_active=current_user.is_active,
                client=selected_client,
                authorized_organizations=authorized,
            )
        finally:
            if not entered_in_tx and session.in_transaction():
                await session.rollback()

    # AUTH_MODE=dev: read DB when configured, or fall back in DB-less tests.
    if session is None:
        client_obj = _dev_unconfigured_db_client(current_user.organization_id)
        return AuthMeOut(
            user_id=current_user.user_id,
            organization_id=current_user.organization_id,
            role=current_user.role,
            is_active=current_user.is_active,
            client=client_obj,
            authorized_organizations=[client_obj] if client_obj is not None else [],
        )

    entered_in_tx = session.in_transaction()
    try:
        client_obj = (
            await get_client_summary_by_id(
                session,
                organization_id=current_user.organization_id,
                require_active=True,
            )
            if current_user.organization_id is not None
            else None
        )
        if client_obj is None and current_user.organization_id == DEV_ORGANIZATION_ID:
            client_obj = _dev_unconfigured_db_client(DEV_ORGANIZATION_ID)
        return AuthMeOut(
            user_id=current_user.user_id,
            organization_id=current_user.organization_id,
            role=current_user.role,
            is_active=current_user.is_active,
            client=client_obj,
            authorized_organizations=[client_obj] if client_obj is not None else [],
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

    async def _run_update() -> BusinessProfileUpdateOut:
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
