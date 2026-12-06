"""Authenticated user profile, private avatar upload, and preferences routes."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, Depends, File, Header, Request, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import (
    DEV_ORGANIZATION_ID,
    AuthContext,
    fetch_supabase_auth_user,
    get_current_user,
    get_optional_db_session,
    verify_supabase_jwt,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import (
    BadRequestError,
    ForbiddenError,
    ServiceUnavailableError,
)
from backend.core.logging import redact_secrets
from backend.db.profile import (
    UserProfileRecord,
    get_user_profile_record,
    set_user_avatar_storage_path,
    update_user_profile_record,
)
from backend.db.runtime.tables import utcnow
from backend.db.tenancy import (
    get_client_summary_by_id,
    list_authorized_organizations_for_staff,
    verify_staff_org_membership,
)
from backend.integrations.supabase_storage import (
    StorageConfigurationError,
    StorageError,
    SupabaseStorageClient,
)
from backend.schemas.bookkeeping import Client
from backend.schemas.profile import (
    DEFAULT_PROFILE_TIMEZONE,
    AvatarUploadOut,
    ProfileUpdateRequest,
    UserPreferences,
    UserProfileOut,
)
from backend.schemas.shared.enums import Role
from backend.services.profile import (
    AVATAR_SIGNED_URL_TTL_SECONDS,
    MAX_AVATAR_BYTES,
    build_user_avatar_storage_path,
    get_profile_storage_client,
    resolve_avatar_signed_url,
    validate_and_sanitize_avatar,
)

logger = logging.getLogger("relay.api.profile")

router = APIRouter(prefix="/profile", tags=["profile"])


async def get_profile_storage() -> AsyncIterator[SupabaseStorageClient | None]:
    """FastAPI dependency yielding an optional SupabaseStorageClient (overridable in tests)."""
    settings = get_settings()
    client = get_profile_storage_client(settings)
    if client is None:
        yield None
        return
    async with client as opened:
        yield opened


def _dev_fallback_client(organization_id: UUID) -> Client:
    return Client(
        id=organization_id,
        name="Aarav Industrial Supplies Pvt Ltd (Dev)",
        gstin="29AAACA1234A1Z5",
        state_code="29",
        business_type="pvt_ltd",
        filing_frequency="monthly",
        is_active=True,
    )


def _dev_fallback_profile(current_user: AuthContext) -> UserProfileOut:
    org_id = current_user.organization_id or DEV_ORGANIZATION_ID
    dev_client = _dev_fallback_client(org_id)
    display_map = {
        Role.client: ("Dev Client User", "owner@dev.relay.in"),
        Role.reviewer: ("Dev Reviewer User", "reviewer@dev.relay.in"),
        Role.admin: ("Dev Admin User", "admin@dev.relay.in"),
    }
    name, email = display_map[current_user.role]
    return UserProfileOut(
        user_id=current_user.user_id,
        email=email,
        display_name=name,
        job_title=None,
        timezone=DEFAULT_PROFILE_TIMEZONE,
        role=current_user.role,
        is_active=current_user.is_active,
        organization_id=org_id,
        client=dev_client,
        authorized_organizations=[dev_client],
        avatar_url=None,
        has_avatar=False,
        auth_mode="dev",
        auth_provider="dev",
        email_verified=False,
        preferences=UserPreferences(),
        updated_at=utcnow(),
    )


async def _resolve_auth_session_metadata(
    request: Request,
    *,
    current_user: AuthContext,
    settings: Settings,
) -> tuple[str | None, bool | None]:
    """Derive verified auth provider and email verification state when a Bearer JWT is present."""
    if settings.AUTH_MODE != "prod":
        return "dev", False

    auth_header = request.headers.get("authorization", "")
    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        return "supabase", None

    try:
        claims = await verify_supabase_jwt(parts[1].strip(), settings=settings)
    except Exception:
        return "supabase", None

    sub_str = str(claims.get("sub", ""))
    if sub_str != str(current_user.user_id):
        return "supabase", None

    app_meta = claims.get("app_metadata")
    app_meta_dict = app_meta if isinstance(app_meta, dict) else {}

    raw_provider = app_meta_dict.get("provider")
    provider = (
        raw_provider.strip().lower()
        if isinstance(raw_provider, str) and raw_provider.strip()
        else "email"
    )
    try:
        auth_user = await fetch_supabase_auth_user(
            parts[1].strip(),
            settings=settings,
            expected_user_id=current_user.user_id,
        )
        email_verified: bool | None = auth_user.email_verified
    except Exception:
        email_verified = None
    return provider, email_verified


async def _resolve_tenant_context_for_profile(
    session: AsyncSession,
    *,
    current_user: AuthContext,
    x_organization_id: str | None,
) -> tuple[UUID | None, Client | None, list[Client], UUID | None]:
    """Resolve verified organization context without ever trusting unvalidated headers."""
    if current_user.role == Role.client:
        if current_user.organization_id is None:
            raise ForbiddenError("Client user is missing organization scope.")
        if x_organization_id is not None and x_organization_id.strip():
            try:
                requested_org_id = UUID(x_organization_id.strip())
            except ValueError as exc:
                raise BadRequestError(
                    "Malformed X-Organization-Id header; expected a valid UUID."
                ) from exc
            if requested_org_id != current_user.organization_id:
                raise ForbiddenError("Client user cannot access or switch to another organization.")
        client_obj = await get_client_summary_by_id(
            session,
            organization_id=current_user.organization_id,
            require_active=True,
        )
        if client_obj is None:
            raise ForbiddenError("Client organization does not exist or is inactive.")
        return client_obj.id, client_obj, [client_obj], client_obj.id

    authorized = await list_authorized_organizations_for_staff(
        session,
        user_id=current_user.user_id,
        expected_role=current_user.role,
    )
    selected_org_id: UUID | None = None
    selected_client: Client | None = None

    if x_organization_id is not None and x_organization_id.strip():
        try:
            requested_org_id = UUID(x_organization_id.strip())
        except ValueError as exc:
            raise BadRequestError(
                "Malformed X-Organization-Id header; expected a valid UUID."
            ) from exc
        verified_client = await verify_staff_org_membership(
            session,
            user_id=current_user.user_id,
            expected_role=current_user.role,
            organization_id=requested_org_id,
        )
        selected_org_id = verified_client.id
        selected_client = next(
            (org for org in authorized if org.id == selected_org_id), verified_client
        )
    elif current_user.organization_id is not None:
        selected_client = next(
            (org for org in authorized if org.id == current_user.organization_id),
            None,
        )
        if selected_client is None:
            raise ForbiddenError("Staff user is not authorized for the active organization.")
        selected_org_id = selected_client.id
    elif len(authorized) == 1:
        selected_client = authorized[0]
        selected_org_id = selected_client.id

    audit_org_id = selected_org_id or (authorized[0].id if authorized else None)
    return selected_org_id, selected_client, authorized, audit_org_id


async def _build_profile_out(
    *,
    record: UserProfileRecord,
    selected_org_id: UUID | None,
    selected_client: Client | None,
    authorized_orgs: list[Client],
    auth_provider: str | None,
    email_verified: bool | None,
    storage_client: SupabaseStorageClient | None,
    settings: Settings,
) -> UserProfileOut:
    avatar_url = await resolve_avatar_signed_url(
        storage_path=record.avatar_storage_path,
        user_id=record.user_id,
        storage_client=storage_client,
        settings=settings,
    )
    return UserProfileOut(
        user_id=record.user_id,
        email=record.email,
        display_name=record.display_name,
        job_title=record.job_title,
        timezone=record.timezone,
        role=record.role,
        is_active=record.is_active,
        organization_id=selected_org_id,
        client=selected_client,
        authorized_organizations=authorized_orgs,
        avatar_url=avatar_url,
        has_avatar=record.avatar_storage_path is not None,
        auth_mode=settings.AUTH_MODE,
        auth_provider=auth_provider,
        email_verified=email_verified,
        preferences=record.preferences,
        updated_at=record.updated_at,
    )


async def _read_bounded_avatar_upload(file: UploadFile) -> bytes:
    try:
        content = await file.read(MAX_AVATAR_BYTES + 1)
    finally:
        await file.close()
    return content


@router.get(
    "",
    response_model=UserProfileOut,
    summary="Get the authenticated user's profile, tenant identity, and preferences",
)
async def get_my_profile(
    request: Request,
    current_user: AuthContext = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    session: AsyncSession | None = Depends(get_optional_db_session),
    storage_client: SupabaseStorageClient | None = Depends(get_profile_storage),
    x_organization_id: str | None = Header(default=None, alias="X-Organization-Id"),
) -> UserProfileOut:
    """Return the signed-in user's real DB profile, validated org scope, and preferences."""
    auth_provider, email_verified = await _resolve_auth_session_metadata(
        request, current_user=current_user, settings=settings
    )
    if session is None:
        if settings.AUTH_MODE == "prod":
            raise ServiceUnavailableError("Database session is unavailable for /profile.")
        return _dev_fallback_profile(current_user)

    entered_in_tx = session.in_transaction()
    try:
        record = await get_user_profile_record(session, user_id=current_user.user_id)
        if record is None:
            if settings.AUTH_MODE == "dev":
                return _dev_fallback_profile(current_user)
            raise ForbiddenError("User account is not provisioned or is inactive.")
        (
            selected_org_id,
            selected_client,
            authorized_orgs,
            _,
        ) = await _resolve_tenant_context_for_profile(
            session,
            current_user=current_user,
            x_organization_id=x_organization_id,
        )
        return await _build_profile_out(
            record=record,
            selected_org_id=selected_org_id,
            selected_client=selected_client,
            authorized_orgs=authorized_orgs,
            auth_provider=auth_provider,
            email_verified=email_verified,
            storage_client=storage_client,
            settings=settings,
        )
    finally:
        if not entered_in_tx and session.in_transaction():
            await session.rollback()


@router.patch(
    "",
    response_model=UserProfileOut,
    summary="Update the authenticated user's editable profile fields and preferences",
)
async def update_my_profile(
    request: Request,
    payload: ProfileUpdateRequest,
    current_user: AuthContext = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    session: AsyncSession | None = Depends(get_optional_db_session),
    storage_client: SupabaseStorageClient | None = Depends(get_profile_storage),
    x_organization_id: str | None = Header(default=None, alias="X-Organization-Id"),
) -> UserProfileOut:
    """Persist validated profile fields and Bookkeeping/GST preferences for `current_user`."""
    if session is None:
        raise ServiceUnavailableError("Database session is required to update profile.")

    auth_provider, email_verified = await _resolve_auth_session_metadata(
        request, current_user=current_user, settings=settings
    )
    entered_in_tx = session.in_transaction()
    try:
        (
            selected_org_id,
            selected_client,
            authorized_orgs,
            audit_org_id,
        ) = await _resolve_tenant_context_for_profile(
            session,
            current_user=current_user,
            x_organization_id=x_organization_id,
        )
        updated_record = await update_user_profile_record(
            session,
            user_id=current_user.user_id,
            payload=payload,
            audit_organization_id=audit_org_id,
        )
        await session.commit()
    except Exception:
        if not entered_in_tx and session.in_transaction():
            await session.rollback()
        raise

    return await _build_profile_out(
        record=updated_record,
        selected_org_id=selected_org_id,
        selected_client=selected_client,
        authorized_orgs=authorized_orgs,
        auth_provider=auth_provider,
        email_verified=email_verified,
        storage_client=storage_client,
        settings=settings,
    )


@router.post(
    "/avatar",
    response_model=AvatarUploadOut,
    status_code=status.HTTP_200_OK,
    summary="Upload and persist a validated profile photo to private Supabase Storage",
)
async def upload_my_avatar(
    file: UploadFile = File(...),
    current_user: AuthContext = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    session: AsyncSession | None = Depends(get_optional_db_session),
    storage_client: SupabaseStorageClient | None = Depends(get_profile_storage),
    x_organization_id: str | None = Header(default=None, alias="X-Organization-Id"),
) -> AvatarUploadOut:
    """Validate PNG/JPEG/WebP bytes, strip EXIF, store in private user prefix, and persist."""
    if session is None:
        await file.close()
        raise ServiceUnavailableError("Database session is required for avatar uploads.")

    raw_bytes = await _read_bounded_avatar_upload(file)
    sanitized = validate_and_sanitize_avatar(
        content=raw_bytes,
        declared_content_type=file.content_type,
    )

    if storage_client is None:
        raise ServiceUnavailableError(
            "Private avatar storage is not configured (missing Supabase Storage credentials).",
            code="STORAGE_NOT_CONFIGURED",
        )

    entered_in_tx = session.in_transaction()
    try:
        _, _, _, audit_org_id = await _resolve_tenant_context_for_profile(
            session,
            current_user=current_user,
            x_organization_id=x_organization_id,
        )
        record = await get_user_profile_record(session, user_id=current_user.user_id)
        if record is None:
            raise ForbiddenError("User account is not provisioned or is inactive.")

        object_path = build_user_avatar_storage_path(
            db_schema=settings.DB_SCHEMA,
            user_id=current_user.user_id,
            extension=sanitized.extension,
        )
        try:
            await storage_client.upload_object(
                path=object_path,
                content=sanitized.content,
                content_type=sanitized.content_type,
            )
        except StorageConfigurationError as exc:
            raise ServiceUnavailableError(
                redact_secrets(str(exc), settings.secret_values()),
                code="STORAGE_NOT_CONFIGURED",
            ) from None
        except StorageError as exc:
            raise ServiceUnavailableError(
                f"Avatar upload failed: {redact_secrets(str(exc), settings.secret_values())}",
                code="STORAGE_UPLOAD_FAILED",
            ) from None

        try:
            updated_record, previous_path = await set_user_avatar_storage_path(
                session,
                user_id=current_user.user_id,
                avatar_storage_path=object_path,
                audit_organization_id=audit_org_id,
            )
            try:
                signed_url = await storage_client.create_signed_url(
                    object_path,
                    expires_in=AVATAR_SIGNED_URL_TTL_SECONDS,
                )
            except StorageError as exc:
                raise ServiceUnavailableError(
                    f"Avatar signed URL generation failed: "
                    f"{redact_secrets(str(exc), settings.secret_values())}",
                    code="STORAGE_SIGNED_URL_FAILED",
                ) from None
            await session.commit()
        except Exception:
            if not entered_in_tx and session.in_transaction():
                await session.rollback()
            try:
                await storage_client.delete_object(object_path)
            except Exception as cleanup_exc:
                logger.warning(
                    "Best-effort orphan avatar cleanup failed: %s",
                    redact_secrets(str(cleanup_exc), settings.secret_values()),
                )
            raise
    finally:
        if not entered_in_tx and session.in_transaction():
            await session.rollback()

    if previous_path and previous_path != object_path:
        try:
            await storage_client.delete_object(previous_path)
        except Exception as cleanup_exc:
            logger.warning(
                "Previous avatar cleanup failed after replacement: %s",
                redact_secrets(str(cleanup_exc), settings.secret_values()),
            )

    return AvatarUploadOut(
        avatar_url=signed_url,
        has_avatar=True,
        content_type=sanitized.content_type,
        size_bytes=sanitized.size_bytes,
        updated_at=updated_record.updated_at or utcnow(),
    )


@router.delete(
    "/avatar",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove the authenticated user's saved profile photo",
)
async def delete_my_avatar(
    current_user: AuthContext = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    session: AsyncSession | None = Depends(get_optional_db_session),
    storage_client: SupabaseStorageClient | None = Depends(get_profile_storage),
    x_organization_id: str | None = Header(default=None, alias="X-Organization-Id"),
) -> Response:
    """Clear the avatar reference in DB and delete the private object from Storage."""
    if session is None:
        raise ServiceUnavailableError("Database session is required to remove profile photo.")

    entered_in_tx = session.in_transaction()
    previous_path: str | None = None
    try:
        _, _, _, audit_org_id = await _resolve_tenant_context_for_profile(
            session,
            current_user=current_user,
            x_organization_id=x_organization_id,
        )
        _, previous_path = await set_user_avatar_storage_path(
            session,
            user_id=current_user.user_id,
            avatar_storage_path=None,
            audit_organization_id=audit_org_id,
        )
        await session.commit()
    except Exception:
        if not entered_in_tx and session.in_transaction():
            await session.rollback()
        raise

    if previous_path and storage_client is not None:
        try:
            await storage_client.delete_object(previous_path)
        except Exception as cleanup_exc:
            logger.warning(
                "Avatar object cleanup failed after removal: %s",
                redact_secrets(str(cleanup_exc), settings.secret_values()),
            )

    return Response(status_code=status.HTTP_204_NO_CONTENT)
