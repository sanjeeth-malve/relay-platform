"""Auth stub routes."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from backend.api.stubs.fixtures import STUB_CLIENT
from backend.auth.dependencies import AuthContext, get_current_user
from backend.schemas.bookkeeping import Client
from backend.schemas.shared.enums import Role

router = APIRouter(prefix="/auth", tags=["auth"])


class AuthMeOut(BaseModel):
    user_id: UUID
    organization_id: UUID
    role: Role
    client: Client


@router.get(
    "/me",
    response_model=AuthMeOut,
    summary="Get current authenticated user and client context",
)
async def get_me(current_user: AuthContext = Depends(get_current_user)) -> AuthMeOut:
    return AuthMeOut(
        user_id=current_user.user_id,
        organization_id=current_user.organization_id,
        role=current_user.role,
        client=STUB_CLIENT,
    )
