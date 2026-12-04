"""Tests for AUTH_MODE=dev role-to-UUID mapping, auth gates, and uploader parity."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql import Select

from backend.auth.dependencies import (
    DEV_ADMIN_USER_ID,
    DEV_CLIENT_USER_ID,
    DEV_ORGANIZATION_ID,
    DEV_REVIEWER_USER_ID,
    DEV_USER_ID,
    AuthContext,
    get_current_user,
    require_reviewer,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import (
    BadRequestError,
    ForbiddenError,
    ServiceUnavailableError,
    UnauthorizedError,
)
from backend.db.documents import verify_active_client_and_uploader
from backend.main import create_app
from backend.schemas.shared.enums import Role
from scripts import seed_dev


class _Mappings:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def first(self) -> dict[str, Any] | None:
        return dict(self._row) if self._row is not None else None


class _Result:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def mappings(self) -> _Mappings:
        return _Mappings(self._row)


class _SeededAuthRepoSession:
    """Minimal fake AsyncSession preloaded from scripts.seed_dev canonical identities."""

    def __init__(self) -> None:
        self.clients: dict[UUID, dict[str, Any]] = {
            UUID(seed_dev.EXPECTED_DEV_CLIENT.id): {
                "id": UUID(seed_dev.EXPECTED_DEV_CLIENT.id),
                "is_active": seed_dev.EXPECTED_DEV_CLIENT.is_active,
            }
        }
        self.user_profiles: dict[UUID, dict[str, Any]] = {
            UUID(profile.id): {
                "id": UUID(profile.id),
                "organization_id": (
                    UUID(profile.organization_id) if profile.organization_id else None
                ),
                "role": profile.role,
                "is_active": profile.is_active,
            }
            for profile in seed_dev.EXPECTED_DEV_PROFILES
        }

    async def execute(self, statement: Any, *_args: Any, **_kwargs: Any) -> _Result:
        assert isinstance(statement, Select)
        compiled = statement.compile(dialect=postgresql.dialect())
        target_id = compiled.params.get("id_1")
        table_names = [tbl.name for tbl in statement.get_final_froms()]
        if table_names == ["clients"]:
            return _Result(self.clients.get(target_id))
        if table_names == ["user_profiles"]:
            return _Result(self.user_profiles.get(target_id))
        raise AssertionError(f"Unexpected query target: {table_names}")


async def test_default_dev_identity_preserves_client_uuid_and_org() -> None:
    settings = Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None)
    ctx = await get_current_user(settings=settings, x_dev_role=None)

    assert ctx.role == Role.client
    assert ctx.user_id == DEV_USER_ID
    assert ctx.user_id == DEV_CLIENT_USER_ID
    assert ctx.user_id == UUID("11111111-1111-4111-8111-111111111111")
    assert ctx.organization_id == DEV_ORGANIZATION_ID
    assert ctx.organization_id == UUID("22222222-2222-4222-8222-222222222222")


@pytest.mark.parametrize(
    ("header_value", "expected_role", "expected_uuid"),
    [
        ("client", Role.client, UUID("11111111-1111-4111-8111-111111111111")),
        ("CLIENT", Role.client, UUID("11111111-1111-4111-8111-111111111111")),
        ("  Client \t", Role.client, UUID("11111111-1111-4111-8111-111111111111")),
        ("reviewer", Role.reviewer, UUID("11111111-1111-4111-8111-111111111112")),
        (" Reviewer ", Role.reviewer, UUID("11111111-1111-4111-8111-111111111112")),
        ("admin", Role.admin, UUID("11111111-1111-4111-8111-111111111113")),
        ("\tAdMiN  ", Role.admin, UUID("11111111-1111-4111-8111-111111111113")),
    ],
)
async def test_x_dev_role_maps_roles_and_normalizes_case_and_whitespace(
    header_value: str,
    expected_role: Role,
    expected_uuid: UUID,
) -> None:
    settings = Settings(AUTH_MODE="dev", DEV_USER_ROLE=Role.client, LLM_MODE="fake", _env_file=None)
    ctx = await get_current_user(settings=settings, x_dev_role=header_value)
    assert ctx.role == expected_role
    assert ctx.user_id == expected_uuid
    assert ctx.organization_id == DEV_ORGANIZATION_ID


@pytest.mark.parametrize(
    ("configured_role", "expected_uuid"),
    [
        (Role.client, DEV_CLIENT_USER_ID),
        (Role.reviewer, DEV_REVIEWER_USER_ID),
        (Role.admin, DEV_ADMIN_USER_ID),
    ],
)
async def test_dev_user_role_setting_maps_to_distinct_uuids(
    configured_role: Role,
    expected_uuid: UUID,
) -> None:
    settings = Settings(
        AUTH_MODE="dev",
        DEV_USER_ROLE=configured_role,
        LLM_MODE="fake",
        _env_file=None,
    )
    ctx = await get_current_user(settings=settings, x_dev_role=None)
    assert ctx.role == configured_role
    assert ctx.user_id == expected_uuid
    assert ctx.organization_id == DEV_ORGANIZATION_ID


def test_invalid_x_dev_role_returns_400_and_prod_mode_returns_501(client: TestClient) -> None:
    bad_resp = client.get("/api/v1/auth/me", headers={"X-Dev-Role": "superadmin"})
    assert bad_resp.status_code == 400
    assert bad_resp.json()["error"]["code"] == "BAD_REQUEST"

    reviewer_resp = client.get("/api/v1/auth/me", headers={"X-Dev-Role": " reviewer "})
    assert reviewer_resp.status_code == 200
    assert reviewer_resp.json()["user_id"] == str(DEV_REVIEWER_USER_ID)
    assert reviewer_resp.json()["role"] == "reviewer"

    admin_resp = client.get("/api/v1/auth/me", headers={"X-Dev-Role": "admin"})
    assert admin_resp.status_code == 200
    assert admin_resp.json()["user_id"] == str(DEV_ADMIN_USER_ID)
    assert admin_resp.json()["role"] == "admin"

    prod_settings = Settings(AUTH_MODE="prod", LLM_MODE="fake", _env_file=None)
    prod_app = create_app(settings=prod_settings)
    prod_app.dependency_overrides[get_settings] = lambda: prod_settings
    prod_client = TestClient(prod_app)
    prod_resp = prod_client.get("/api/v1/auth/me", headers={"X-Dev-Role": "admin"})
    assert prod_resp.status_code == 503
    assert prod_resp.json()["error"]["code"] == "SERVICE_UNAVAILABLE"

    configured_prod_settings = Settings(
        AUTH_MODE="prod",
        SUPABASE_URL="https://projref.supabase.co",
        LLM_MODE="fake",
        _env_file=None,
    )
    configured_prod_app = create_app(settings=configured_prod_settings)
    configured_prod_app.dependency_overrides[get_settings] = lambda: configured_prod_settings
    configured_prod_client = TestClient(configured_prod_app)
    unauth_resp = configured_prod_client.get("/api/v1/auth/me", headers={"X-Dev-Role": "admin"})
    assert unauth_resp.status_code == 401
    assert unauth_resp.json()["error"]["code"] == "UNAUTHORIZED"


async def test_direct_invalid_role_and_prod_mode_exceptions_and_require_reviewer() -> None:
    dev_settings = Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None)
    with pytest.raises(BadRequestError, match="Invalid X-Dev-Role"):
        await get_current_user(settings=dev_settings, x_dev_role="unknown")

    unconfigured_prod = Settings(AUTH_MODE="prod", LLM_MODE="fake", _env_file=None)
    with pytest.raises(ServiceUnavailableError):
        await get_current_user(settings=unconfigured_prod, x_dev_role="client")

    configured_prod = Settings(
        AUTH_MODE="prod",
        SUPABASE_URL="https://projref.supabase.co",
        LLM_MODE="fake",
        _env_file=None,
    )
    with pytest.raises(UnauthorizedError):
        await get_current_user(settings=configured_prod, x_dev_role="client")

    client_ctx = AuthContext(
        user_id=DEV_CLIENT_USER_ID,
        organization_id=DEV_ORGANIZATION_ID,
        role=Role.client,
    )
    with pytest.raises(ForbiddenError):
        await require_reviewer(client_ctx)

    reviewer_ctx = AuthContext(
        user_id=DEV_REVIEWER_USER_ID,
        organization_id=DEV_ORGANIZATION_ID,
        role=Role.reviewer,
    )
    admin_ctx = AuthContext(
        user_id=DEV_ADMIN_USER_ID,
        organization_id=DEV_ORGANIZATION_ID,
        role=Role.admin,
    )
    assert await require_reviewer(reviewer_ctx) == reviewer_ctx
    assert await require_reviewer(admin_ctx) == admin_ctx


def test_dev_identity_constants_match_seed_dev_exactly() -> None:
    assert str(DEV_ORGANIZATION_ID) == seed_dev.DEV_ORGANIZATION_ID
    assert str(DEV_USER_ID) == seed_dev.DEV_CLIENT_USER_ID
    assert str(DEV_CLIENT_USER_ID) == seed_dev.DEV_CLIENT_USER_ID
    assert str(DEV_REVIEWER_USER_ID) == seed_dev.DEV_REVIEWER_USER_ID
    assert str(DEV_ADMIN_USER_ID) == seed_dev.DEV_ADMIN_USER_ID
    assert len({DEV_CLIENT_USER_ID, DEV_REVIEWER_USER_ID, DEV_ADMIN_USER_ID}) == 3


@pytest.mark.parametrize("role_header", ["client", "reviewer", "admin"])
async def test_dev_auth_identities_pass_document_repository_uploader_verification(
    role_header: str,
) -> None:
    settings = Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None)
    auth = await get_current_user(settings=settings, x_dev_role=role_header)
    fake_session = _SeededAuthRepoSession()

    await verify_active_client_and_uploader(
        fake_session,  # type: ignore[arg-type]
        organization_id=auth.organization_id,
        uploader_user_id=auth.user_id,
        uploader_role=auth.role,
        settings=Settings(AUTH_MODE="dev", DB_SCHEMA="relay_sanjeet", _env_file=None),
    )
