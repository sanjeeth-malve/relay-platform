"""Authenticated & token-bound Reviewer invitation routes (Phase 3)."""

from __future__ import annotations

import time
from collections import deque
from threading import Lock
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import (
    AuthContext,
    VerifiedJwtIdentity,
    get_verified_jwt_identity,
    require_owner_membership,
    require_verified_email,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import ForbiddenError, RateLimitError
from backend.db.invitations import (
    accept_reviewer_invitation,
    cancel_reviewer_invitation,
    create_invitation_auth_flow,
    create_reviewer_invitation,
    inspect_invitation_by_token,
    list_organization_invitations,
    record_invitation_delivery_result,
    redeem_invitation_auth_flow,
    resend_reviewer_invitation,
)
from backend.db.session import get_db_session
from backend.integrations.invitation_delivery import (
    InvitationDeliveryContext,
    OutboxInvitationDeliveryAdapter,
    get_invitation_delivery_adapter,
)
from backend.schemas.invitation import (
    InvitationAcceptOut,
    InvitationAcceptRequest,
    InvitationAuthFlowCreateOut,
    InvitationAuthFlowRedeemOut,
    InvitationCreateRequest,
    InvitationDeliveryStatus,
    InvitationFlowRedeemRequest,
    InvitationInspectOut,
    InvitationListOut,
    InvitationStatus,
    InvitationTokenRequest,
    OrganizationInvitationOut,
)

router = APIRouter(prefix="/invitations", tags=["invitations"])


class _SlidingWindowIpLimiter:
    def __init__(self, *, max_calls: int = 30, window_seconds: int = 60) -> None:
        self._max_calls = max_calls
        self._window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        cutoff = now - self._window_seconds
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self._max_calls:
                raise RateLimitError(
                    "Too many invitation verification requests. Wait a minute before retrying."
                )
            bucket.append(now)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


_INVITATION_PUBLIC_RATE_LIMITER = _SlidingWindowIpLimiter()


def clear_invitation_rate_limiter_for_tests() -> None:
    """Clear per-client invitation rate limiter state between automated tests."""
    _INVITATION_PUBLIC_RATE_LIMITER.clear()


def _client_rate_limit_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if forwarded:
        return forwarded
    return request.client.host if request.client else "unknown"


def _is_local_origin(origin: str) -> bool:
    lowered = origin.lower()
    return (
        "://localhost" in lowered
        or "://127.0.0.1" in lowered
        or "://[::1]" in lowered
        or lowered.endswith(".local")
    )


def _build_invitation_url(settings: Settings, *, raw_token: str) -> str:
    explicit = settings.FRONTEND_APP_URL.strip().rstrip("/")
    if explicit and explicit != "*":
        return f"{explicit}/invitations/accept?token={raw_token}"

    candidates = [o.rstrip("/") for o in settings.CORS_ORIGINS if o and o != "*"]
    non_local_https = next(
        (o for o in candidates if o.lower().startswith("https://") and not _is_local_origin(o)),
        None,
    )
    non_local = non_local_https or next((o for o in candidates if not _is_local_origin(o)), None)
    base_origin = non_local or (candidates[0] if candidates else "https://app.relay.local")
    return f"{base_origin}/invitations/accept?token={raw_token}"


async def _deliver_invitation(
    session: AsyncSession,
    *,
    settings: Settings,
    invitation: OrganizationInvitationOut,
    raw_token: str,
    org_name: str,
    owner_name: str,
    actor_user_id: UUID,
    is_resend: bool = False,
) -> OrganizationInvitationOut:
    adapter = get_invitation_delivery_adapter(settings, session=session)
    ctx = InvitationDeliveryContext(
        invitation_id=invitation.id,
        organization_id=invitation.organization_id,
        organization_name=org_name,
        recipient_email=invitation.invited_email,
        inviter_display_name=owner_name,
        invited_role=invitation.invited_role.value,
        expires_at=invitation.expires_at,
        invitation_url=_build_invitation_url(settings, raw_token=raw_token),
        raw_token=raw_token,
        actor_user_id=actor_user_id,
        is_resend=is_resend,
    )
    if isinstance(adapter, OutboxInvitationDeliveryAdapter):
        # Transactional outbox failures must abort and roll back the invitation transaction.
        result = await adapter.send_reviewer_invitation(ctx)
        status_val = result.status
        err_val = result.error
        sent_at = result.sent_at
    else:
        try:
            result = await adapter.send_reviewer_invitation(ctx)
            status_val = result.status
            err_val = result.error
            sent_at = result.sent_at
        except Exception:
            status_val = InvitationDeliveryStatus.failed
            err_val = "Invitation email delivery failed unexpectedly."
            sent_at = None

    return await record_invitation_delivery_result(
        session,
        invitation_id=invitation.id,
        delivery_status=status_val,
        delivery_error=err_val,
        sent_at=sent_at,
    )


@router.post(
    "",
    response_model=OrganizationInvitationOut,
    summary="Create a Reviewer invitation for the owner's organization",
)
async def create_invitation_route(
    payload: InvitationCreateRequest,
    current_user: AuthContext = Depends(require_owner_membership),
    _verified: AuthContext = Depends(require_verified_email),
    settings: Settings = Depends(get_settings),
    session: AsyncSession = Depends(get_db_session),
) -> OrganizationInvitationOut:
    if current_user.organization_id is None:
        raise ForbiddenError("Client owner organization context is missing.")

    entered_in_tx = session.in_transaction()
    if entered_in_tx:
        inv, raw_token, org_name, owner_name = await create_reviewer_invitation(
            session,
            owner_user_id=current_user.user_id,
            organization_id=current_user.organization_id,
            invited_email=payload.email,
            expires_in_hours=payload.expires_in_hours,
        )
        return await _deliver_invitation(
            session,
            settings=settings,
            invitation=inv,
            raw_token=raw_token,
            org_name=org_name,
            owner_name=owner_name,
            actor_user_id=current_user.user_id,
            is_resend=False,
        )

    async with session.begin():
        inv, raw_token, org_name, owner_name = await create_reviewer_invitation(
            session,
            owner_user_id=current_user.user_id,
            organization_id=current_user.organization_id,
            invited_email=payload.email,
            expires_in_hours=payload.expires_in_hours,
        )
        return await _deliver_invitation(
            session,
            settings=settings,
            invitation=inv,
            raw_token=raw_token,
            org_name=org_name,
            owner_name=owner_name,
            actor_user_id=current_user.user_id,
            is_resend=False,
        )


@router.get(
    "",
    response_model=InvitationListOut,
    summary="List Reviewer invitations for the owner's organization",
)
async def list_invitations_route(
    status: InvitationStatus | None = Query(default=None),
    current_user: AuthContext = Depends(require_owner_membership),
    session: AsyncSession = Depends(get_db_session),
) -> InvitationListOut:
    if current_user.organization_id is None:
        raise ForbiddenError("Client owner organization context is missing.")
    entered_in_tx = session.in_transaction()
    try:
        return await list_organization_invitations(
            session,
            owner_user_id=current_user.user_id,
            organization_id=current_user.organization_id,
            status_filter=status,
        )
    finally:
        if not entered_in_tx and session.in_transaction():
            await session.rollback()


@router.post(
    "/{invitation_id}/resend",
    response_model=OrganizationInvitationOut,
    summary="Rotate invitation token, extend expiry, and resend Reviewer invitation",
)
async def resend_invitation_route(
    invitation_id: UUID,
    current_user: AuthContext = Depends(require_owner_membership),
    _verified: AuthContext = Depends(require_verified_email),
    settings: Settings = Depends(get_settings),
    session: AsyncSession = Depends(get_db_session),
) -> OrganizationInvitationOut:
    if current_user.organization_id is None:
        raise ForbiddenError("Client owner organization context is missing.")

    if session.in_transaction():
        inv, raw_token, org_name, owner_name = await resend_reviewer_invitation(
            session,
            owner_user_id=current_user.user_id,
            organization_id=current_user.organization_id,
            invitation_id=invitation_id,
        )
        return await _deliver_invitation(
            session,
            settings=settings,
            invitation=inv,
            raw_token=raw_token,
            org_name=org_name,
            owner_name=owner_name,
            actor_user_id=current_user.user_id,
            is_resend=True,
        )

    async with session.begin():
        inv, raw_token, org_name, owner_name = await resend_reviewer_invitation(
            session,
            owner_user_id=current_user.user_id,
            organization_id=current_user.organization_id,
            invitation_id=invitation_id,
        )
        return await _deliver_invitation(
            session,
            settings=settings,
            invitation=inv,
            raw_token=raw_token,
            org_name=org_name,
            owner_name=owner_name,
            actor_user_id=current_user.user_id,
            is_resend=True,
        )


@router.post(
    "/{invitation_id}/cancel",
    response_model=OrganizationInvitationOut,
    summary="Cancel a pending Reviewer invitation",
)
async def cancel_invitation_route(
    invitation_id: UUID,
    current_user: AuthContext = Depends(require_owner_membership),
    session: AsyncSession = Depends(get_db_session),
) -> OrganizationInvitationOut:
    if current_user.organization_id is None:
        raise ForbiddenError("Client owner organization context is missing.")

    if session.in_transaction():
        return await cancel_reviewer_invitation(
            session,
            owner_user_id=current_user.user_id,
            organization_id=current_user.organization_id,
            invitation_id=invitation_id,
        )

    async with session.begin():
        return await cancel_reviewer_invitation(
            session,
            owner_user_id=current_user.user_id,
            organization_id=current_user.organization_id,
            invitation_id=invitation_id,
        )


@router.post(
    "/inspect",
    response_model=InvitationInspectOut,
    summary="Inspect non-sensitive invitation metadata by token",
)
async def inspect_invitation_route(
    payload: InvitationTokenRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
) -> InvitationInspectOut:
    _INVITATION_PUBLIC_RATE_LIMITER.check(_client_rate_limit_key(request))
    entered_in_tx = session.in_transaction()
    try:
        return await inspect_invitation_by_token(session, token=payload.token)
    finally:
        if not entered_in_tx and session.in_transaction():
            await session.rollback()


@router.post(
    "/auth-flow",
    response_model=InvitationAuthFlowCreateOut,
    summary="Exchange an invitation token for a short-lived opaque auth flow handle",
)
async def create_invitation_auth_flow_route(
    payload: InvitationTokenRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
    session: AsyncSession = Depends(get_db_session),
) -> InvitationAuthFlowCreateOut:
    _INVITATION_PUBLIC_RATE_LIMITER.check(_client_rate_limit_key(request))
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).lower()
    host = (request.url.hostname or "").lower()
    if (
        settings.AUTH_MODE == "prod"
        and proto != "https"
        and host not in ("testserver", "localhost", "127.0.0.1")
    ):
        raise ForbiddenError("HTTPS is required for invitation authentication flow creation.")

    if session.in_transaction():
        return await create_invitation_auth_flow(session, token=payload.token)

    async with session.begin():
        return await create_invitation_auth_flow(session, token=payload.token)


@router.post(
    "/auth-flow/redeem",
    response_model=InvitationAuthFlowRedeemOut,
    summary="Redeem an opaque invitation auth flow handle after Supabase authentication",
)
async def redeem_invitation_auth_flow_route(
    payload: InvitationFlowRedeemRequest,
    identity: VerifiedJwtIdentity = Depends(get_verified_jwt_identity),
    session: AsyncSession = Depends(get_db_session),
) -> InvitationAuthFlowRedeemOut:
    if session.in_transaction():
        return await redeem_invitation_auth_flow(
            session, identity=identity, flow_id=payload.flow_id
        )

    async with session.begin():
        return await redeem_invitation_auth_flow(
            session, identity=identity, flow_id=payload.flow_id
        )


@router.post(
    "/accept",
    response_model=InvitationAcceptOut,
    summary="Accept a Reviewer invitation as the verified intended recipient",
)
async def accept_invitation_route(
    payload: InvitationAcceptRequest,
    identity: VerifiedJwtIdentity = Depends(get_verified_jwt_identity),
    session: AsyncSession = Depends(get_db_session),
) -> InvitationAcceptOut:
    if session.in_transaction():
        return await accept_reviewer_invitation(
            session,
            identity=identity,
            token=payload.token,
            accept_proof=payload.accept_proof,
        )

    async with session.begin():
        return await accept_reviewer_invitation(
            session,
            identity=identity,
            token=payload.token,
            accept_proof=payload.accept_proof,
        )
