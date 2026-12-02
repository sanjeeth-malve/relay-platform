"""FastAPI auth dependencies for dev stub mode and prod boundary."""

from __future__ import annotations

from uuid import UUID

from fastapi import Depends, Header
from pydantic import BaseModel

from backend.core.config import Settings, get_settings
from backend.core.errors import BadRequestError, ForbiddenError, NotImplementedError_
from backend.schemas.shared.enums import Role

DEV_USER_ID = UUID("11111111-1111-4111-8111-111111111111")
DEV_CLIENT_USER_ID = DEV_USER_ID
DEV_REVIEWER_USER_ID = UUID("11111111-1111-4111-8111-111111111112")
DEV_ADMIN_USER_ID = UUID("11111111-1111-4111-8111-111111111113")
DEV_ORGANIZATION_ID = UUID("22222222-2222-4222-8222-222222222222")

_DEV_USER_IDS_BY_ROLE: dict[Role, UUID] = {
    Role.client: DEV_CLIENT_USER_ID,
    Role.reviewer: DEV_REVIEWER_USER_ID,
    Role.admin: DEV_ADMIN_USER_ID,
}


class AuthContext(BaseModel):
    user_id: UUID
    organization_id: UUID
    role: Role


async def get_current_user(
    settings: Settings = Depends(get_settings),
    x_dev_role: str | None = Header(default=None, alias="X-Dev-Role"),
) -> AuthContext:
    """Resolve authenticated caller context; prod JWT verification lands in Phase 1A."""
    if settings.AUTH_MODE == "prod":
        raise NotImplementedError_(
            "JWT verification is not implemented in Phase 0B (available in Phase 1A)."
        )

    role = settings.DEV_USER_ROLE
    if x_dev_role is not None:
        try:
            role = Role(x_dev_role.strip().lower())
        except ValueError as exc:
            raise BadRequestError(
                f"Invalid X-Dev-Role '{x_dev_role}'. Expected one of: client, reviewer, admin."
            ) from exc

    return AuthContext(
        user_id=_DEV_USER_IDS_BY_ROLE[role],
        organization_id=DEV_ORGANIZATION_ID,
        role=role,
    )


async def require_reviewer(
    current_user: AuthContext = Depends(get_current_user),
) -> AuthContext:
    """Restrict endpoint to firm staff roles (reviewer or admin)."""
    if current_user.role not in (Role.reviewer, Role.admin):
        raise ForbiddenError("Reviewer or admin role is required for this action.")
    return current_user
