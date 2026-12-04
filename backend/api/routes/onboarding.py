"""Self-service business onboarding & provisioning API endpoints (Phase 11D)."""

from __future__ import annotations

import threading
import time
from collections import deque
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import (
    DEV_ORGANIZATION_ID,
    VerifiedJwtIdentity,
    get_optional_db_session,
    get_verified_jwt_identity,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import (
    BadRequestError,
    RateLimitError,
    RelayError,
    ServiceUnavailableError,
)
from backend.db.onboarding import (
    get_current_owner_registration,
    get_onboarding_status,
    reconcile_onboarding_recovery,
    submit_business_registration,
    upsert_registration_draft,
)
from backend.integrations.supabase_storage import SupabaseStorageClient
from backend.schemas.bookkeeping import Client
from backend.schemas.onboarding import (
    OnboardingLifecycleState,
    OnboardingLogoUploadOut,
    OnboardingRecoveryResponse,
    OnboardingRegistrationOut,
    OnboardingStatusOut,
    OnboardingSubmitResponse,
    RegistrationDraftUpsertRequest,
    RegistrationSubmitRequest,
)
from backend.schemas.shared.enums import Role
from backend.services.document_validation import sanitize_filename

router = APIRouter(prefix="/onboarding", tags=["onboarding"])

_MAX_LOGO_BYTES = 2 * 1024 * 1024  # 2 MiB max logo upload
_ALLOWED_LOGO_MIMES = frozenset({"image/png", "image/jpeg", "image/webp"})


class _SlidingWindowUserLimiter:
    """In-memory per-user sliding window limiter protecting registration endpoints."""

    def __init__(self, *, max_calls: int = 30, window_seconds: float = 60.0) -> None:
        self._max_calls = max_calls
        self._window_seconds = window_seconds
        self._lock = threading.Lock()
        self._hits: dict[UUID, deque[float]] = {}

    def check(self, user_id: UUID) -> None:
        now = time.monotonic()
        cutoff = now - self._window_seconds
        with self._lock:
            bucket = self._hits.setdefault(user_id, deque())
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self._max_calls:
                raise RateLimitError("Too many onboarding requests. Wait a minute before retrying.")
            bucket.append(now)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


_ONBOARDING_RATE_LIMITER = _SlidingWindowUserLimiter()


def clear_onboarding_rate_limiter_for_tests() -> None:
    """Clear per-user onboarding rate limiter state between automated tests."""
    _ONBOARDING_RATE_LIMITER.clear()


def _detect_logo_mime(raw: bytes) -> str | None:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def _require_db_or_dev_stub(
    session: AsyncSession | None,
    *,
    settings: Settings,
    action: str,
) -> AsyncSession | None:
    if session is not None:
        return session
    if settings.AUTH_MODE == "prod":
        raise ServiceUnavailableError(f"Database session is unavailable for {action}.")
    return None


@router.get(
    "/status",
    response_model=OnboardingStatusOut,
    summary="Get authoritative onboarding lifecycle state for the authenticated user",
)
async def onboarding_status(
    identity: VerifiedJwtIdentity = Depends(get_verified_jwt_identity),
    settings: Settings = Depends(get_settings),
    session: AsyncSession | None = Depends(get_optional_db_session),
) -> OnboardingStatusOut:
    """Return authoritative backend onboarding status without trusting frontend metadata."""
    db_session = _require_db_or_dev_stub(session, settings=settings, action="onboarding status")
    if db_session is None:
        # DB-less AUTH_MODE=dev smoke compatibility matches `/api/v1/auth/me`.
        stub_client = Client(
            id=DEV_ORGANIZATION_ID,
            name="Sharma Traders Pvt Ltd",
            gstin="29AABCS1429B1Z5",
            state_code="29",
            business_type="pvt_ltd",
            filing_frequency="monthly",
        )
        return OnboardingStatusOut(
            lifecycle_state=OnboardingLifecycleState.onboarding_completed,
            user_id=identity.user_id,
            verified_email=identity.email,
            email_verified=identity.email_verified,
            suggested_full_name=identity.full_name,
            has_profile=True,
            role=Role.client,
            is_active=True,
            organization_id=DEV_ORGANIZATION_ID,
            client=stub_client,
            registration=None,
            can_register=False,
            recovery_available=False,
            redirect_to="/app",
            message="Development stub workspace active.",
        )

    entered_in_tx = db_session.in_transaction()
    try:
        return await get_onboarding_status(db_session, identity=identity)
    finally:
        if not entered_in_tx and db_session.in_transaction():
            await db_session.rollback()


@router.get(
    "/registration",
    response_model=OnboardingRegistrationOut,
    summary="Get the authenticated owner's current registration draft or completed record",
)
async def get_registration(
    identity: VerifiedJwtIdentity = Depends(get_verified_jwt_identity),
    settings: Settings = Depends(get_settings),
    session: AsyncSession | None = Depends(get_optional_db_session),
) -> OnboardingRegistrationOut:
    """Return only the caller's own registration record (`404` if none exists)."""
    db_session = _require_db_or_dev_stub(session, settings=settings, action="registration lookup")
    if db_session is None:
        raise ServiceUnavailableError("Database session is unavailable for registration lookup.")

    entered_in_tx = db_session.in_transaction()
    try:
        return await get_current_owner_registration(db_session, identity=identity)
    finally:
        if not entered_in_tx and db_session.in_transaction():
            await db_session.rollback()


@router.put(
    "/draft",
    response_model=OnboardingRegistrationOut,
    summary="Create or update the authenticated user's onboarding registration draft",
)
async def save_registration_draft(
    payload: RegistrationDraftUpsertRequest,
    identity: VerifiedJwtIdentity = Depends(get_verified_jwt_identity),
    settings: Settings = Depends(get_settings),
    session: AsyncSession | None = Depends(get_optional_db_session),
) -> OnboardingRegistrationOut:
    """Persist partial multi-step onboarding progress server-side."""
    _ONBOARDING_RATE_LIMITER.check(identity.user_id)
    if session is None:
        raise ServiceUnavailableError(
            "Database session is unavailable for saving onboarding draft."
        )

    if session.in_transaction():
        return await upsert_registration_draft(session, identity=identity, payload=payload)

    async with session.begin():
        return await upsert_registration_draft(session, identity=identity, payload=payload)


@router.post(
    "/submit",
    response_model=OnboardingSubmitResponse,
    summary="Atomically register and provision the owner's single RELAY business organization",
)
async def submit_registration(
    payload: RegistrationSubmitRequest,
    identity: VerifiedJwtIdentity = Depends(get_verified_jwt_identity),
    settings: Settings = Depends(get_settings),
    session: AsyncSession | None = Depends(get_optional_db_session),
) -> OnboardingSubmitResponse:
    """Validate consent & tax rules, serialize provisioning, and commit atomically."""
    _ONBOARDING_RATE_LIMITER.check(identity.user_id)
    if session is None:
        raise ServiceUnavailableError(
            "Database session is unavailable for registration submission."
        )

    if session.in_transaction():
        return await submit_business_registration(session, identity=identity, payload=payload)

    async with session.begin():
        return await submit_business_registration(session, identity=identity, payload=payload)


@router.post(
    "/recover",
    response_model=OnboardingRecoveryResponse,
    summary="Reconcile interrupted provisioning or recover post-commit onboarding status",
)
async def recover_onboarding(
    identity: VerifiedJwtIdentity = Depends(get_verified_jwt_identity),
    settings: Settings = Depends(get_settings),
    session: AsyncSession | None = Depends(get_optional_db_session),
) -> OnboardingRecoveryResponse:
    """Recover safely from an interrupted submission without creating a second organization."""
    _ONBOARDING_RATE_LIMITER.check(identity.user_id)
    if session is None:
        raise ServiceUnavailableError("Database session is unavailable for onboarding recovery.")

    if session.in_transaction():
        return await reconcile_onboarding_recovery(session, identity=identity)

    async with session.begin():
        return await reconcile_onboarding_recovery(session, identity=identity)


@router.post(
    "/logo",
    response_model=OnboardingLogoUploadOut,
    summary="Upload an optional PNG, JPEG, or WebP business logo during onboarding",
)
async def upload_onboarding_logo(
    file: UploadFile = File(...),
    identity: VerifiedJwtIdentity = Depends(get_verified_jwt_identity),
    settings: Settings = Depends(get_settings),
) -> OnboardingLogoUploadOut:
    """Validate logo magic bytes/size strictly (no SVG) and store under user onboarding prefix."""
    _ONBOARDING_RATE_LIMITER.check(identity.user_id)
    try:
        raw_bytes = await file.read(_MAX_LOGO_BYTES + 1)
    finally:
        await file.close()
    if not raw_bytes:
        raise BadRequestError("Uploaded logo file is empty.")
    if len(raw_bytes) > _MAX_LOGO_BYTES:
        raise BadRequestError("Business logo must be 2 MiB or smaller.")

    detected_mime = _detect_logo_mime(raw_bytes)
    if detected_mime not in _ALLOWED_LOGO_MIMES:
        raise RelayError(
            "Business logo must be a valid PNG, JPEG, or WebP image.",
            code="UNSUPPORTED_MEDIA_TYPE",
            status_code=415,
        )

    safe_name = sanitize_filename(file.filename or "logo.png")
    ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}[detected_mime]
    if not safe_name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
        safe_name = f"logo{ext}"

    storage_key = f"{settings.DB_SCHEMA}/onboarding/{identity.user_id}/{uuid4()}/{safe_name}"
    if settings.SUPABASE_URL and settings.SUPABASE_SECRET_KEY:
        async with SupabaseStorageClient(settings) as storage:
            await storage.upload_object(
                object_path=storage_key,
                content=raw_bytes,
                content_type=detected_mime,
            )

    return OnboardingLogoUploadOut(
        logo_storage_path=storage_key,
        content_type=detected_mime,
        size_bytes=len(raw_bytes),
    )
