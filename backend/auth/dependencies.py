"""Authentication dependencies, Supabase ES256 JWKS verification, and CR-012 tenancy enforcement."""

from __future__ import annotations

import asyncio
import hmac
import inspect
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import jwt
import sqlalchemy as sa
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import Depends, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.core.errors import (
    BadRequestError,
    ForbiddenError,
    ServiceUnavailableError,
    UnauthorizedError,
)
from backend.db.bookkeeping.masters import verify_active_actor_profile
from backend.db.documents import clients_table, user_profiles_table
from backend.db.session import get_db_manager, get_db_session
from backend.db.tenancy import (
    get_client_summary_by_id,
    has_staff_organization_memberships_table,
    parse_organization_id_header,
    resolve_authorized_organization_for_actor,
    verify_staff_org_membership,
)
from backend.schemas.bookkeeping import Client
from backend.schemas.membership import (
    BusinessRole,
    MembershipStatus,
    OrganizationAccessContext,
    OrganizationMembership,
    ReviewerPermission,
)
from backend.schemas.shared.enums import Role

DEV_USER_ID = UUID("11111111-1111-4111-8111-111111111111")
DEV_CLIENT_USER_ID = DEV_USER_ID
DEV_REVIEWER_USER_ID = UUID("11111111-1111-4111-8111-111111111112")
DEV_ADMIN_USER_ID = UUID("11111111-1111-4111-8111-111111111113")
DEV_ORGANIZATION_ID = UUID("22222222-2222-4222-8222-222222222222")

_DEV_ROLE_USER_IDS: dict[Role, UUID] = {
    Role.client: DEV_CLIENT_USER_ID,
    Role.reviewer: DEV_REVIEWER_USER_ID,
    Role.admin: DEV_ADMIN_USER_ID,
}

ALLOWED_JWT_ALGORITHMS: tuple[str, ...] = ("ES256",)
DEFAULT_JWKS_CACHE_TTL_SECONDS = 300.0
DEFAULT_JWKS_HTTP_TIMEOUT_SECONDS = 5.0
DEFAULT_JWKS_MISS_REFRESH_COOLDOWN_SECONDS = 15.0


class AuthContext(BaseModel):
    """Resolved request identity, nullable selected organization_id, and DB-authoritative role."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    organization_id: UUID | None = None
    role: Role
    is_active: bool = True
    email_verified: bool = False
    memberships: list[OrganizationMembership] = Field(default_factory=list)
    active_membership: OrganizationMembership | None = None


class VerifiedJwtIdentity(BaseModel):
    """Verified Supabase JWT subject & email claims prior to RELAY profile provisioning.

    Never carries authoritative role or organization assignments; used exclusively for
    authenticated-unregistered onboarding status, draft persistence, and provisioning.
    """

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    email: str | None = None
    email_verified: bool = False
    full_name: str | None = None
    auth_provider: str | None = None


class SupabaseAuthUser(BaseModel):
    """Authoritative Supabase Auth user record fetched from /auth/v1/user."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    email: str | None = None
    email_verified: bool = False


@dataclass(frozen=True, slots=True)
class SupabaseJWKSConfig:
    """Validated Supabase JWT issuer, audience, and JWKS URL configuration."""

    jwks_url: str
    issuer: str
    audience: str = "authenticated"


def _validate_http_url(raw: str, *, label: str) -> str:
    cleaned = raw.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ServiceUnavailableError(f"AUTH_MODE=prod requires a valid {label}.")
    return cleaned


def resolve_supabase_jwks_config(settings: Settings) -> SupabaseJWKSConfig:
    """Resolve and strictly validate Supabase JWKS config (fail-closed if incomplete)."""
    base_url = _validate_http_url(settings.SUPABASE_URL or "", label="SUPABASE_URL")
    raw_jwks = (settings.SUPABASE_JWKS_URL or "").strip()
    jwks_url = (
        _validate_http_url(raw_jwks, label="SUPABASE_JWKS_URL")
        if raw_jwks
        else f"{base_url}/auth/v1/.well-known/jwks.json"
    )
    return SupabaseJWKSConfig(
        jwks_url=jwks_url,
        issuer=f"{base_url}/auth/v1",
        audience="authenticated",
    )


class SupabaseJWKSCache:
    """Thread/async-safe TTL-cached JWKS fetcher with bounded unknown-kid refresh cooldown."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_JWKS_CACHE_TTL_SECONDS,
        timeout_seconds: float = DEFAULT_JWKS_HTTP_TIMEOUT_SECONDS,
        miss_refresh_cooldown_seconds: float = DEFAULT_JWKS_MISS_REFRESH_COOLDOWN_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._timeout_seconds = timeout_seconds
        self._miss_refresh_cooldown_seconds = max(0.0, float(miss_refresh_cooldown_seconds))
        self._transport = transport
        self._lock = asyncio.Lock()
        self._entries: dict[str, tuple[float, dict[str, jwt.PyJWK]]] = {}
        self._duplicate_kids: dict[str, set[str]] = {}
        self._last_miss_refresh_at: dict[str, float] = {}

    def clear(self) -> None:
        """Clear cached JWKS keys and miss-refresh cooldown state."""
        self._entries.clear()
        self._duplicate_kids.clear()
        self._last_miss_refresh_at.clear()

    def set_transport(self, transport: httpx.AsyncBaseTransport | None) -> None:
        """Set or reset an injected httpx async transport (primarily for offline tests)."""
        self._transport = transport
        self._entries.clear()
        self._duplicate_kids.clear()
        self._last_miss_refresh_at.clear()

    @staticmethod
    def _parse_valid_ec_p256_jwk(raw_key: dict[str, Any]) -> jwt.PyJWK | None:
        if raw_key.get("kty") != "EC":
            return None
        if raw_key.get("crv") != "P-256":
            return None
        alg = raw_key.get("alg")
        if alg is not None and alg != "ES256":
            return None
        use = raw_key.get("use")
        if use is not None and use != "sig":
            return None
        key_ops = raw_key.get("key_ops")
        if key_ops is not None and (not isinstance(key_ops, list) or "verify" not in key_ops):
            return None
        x_val = raw_key.get("x")
        y_val = raw_key.get("y")
        if not isinstance(x_val, str) or not x_val.strip():
            return None
        if not isinstance(y_val, str) or not y_val.strip():
            return None
        if raw_key.get("d") is not None:
            return None
        try:
            jwk_obj = jwt.PyJWK.from_dict(raw_key)
        except jwt.PyJWTError:
            return None
        pub_key = jwk_obj.key
        if not isinstance(pub_key, ec.EllipticCurvePublicKey):
            return None
        if not isinstance(pub_key.curve, ec.SECP256R1):
            return None
        return jwk_obj

    async def _fetch_keys(self, jwks_url: str) -> tuple[dict[str, jwt.PyJWK], set[str]]:
        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(self._timeout_seconds),
            "follow_redirects": False,
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                response = await client.get(jwks_url)
        except httpx.HTTPError as exc:
            raise ServiceUnavailableError(
                "Unable to retrieve authentication signing keys."
            ) from exc

        if response.status_code != 200:
            raise ServiceUnavailableError("Authentication signing key endpoint returned an error.")

        try:
            payload = response.json()
        except ValueError as exc:
            raise ServiceUnavailableError("Invalid JWKS response from identity provider.") from exc

        if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
            raise ServiceUnavailableError("Malformed JWKS payload from identity provider.")

        parsed_keys: dict[str, jwt.PyJWK] = {}
        seen_kids: set[str] = set()
        duplicate_kids: set[str] = set()
        for raw_key in payload["keys"]:
            if not isinstance(raw_key, dict):
                continue
            kid = raw_key.get("kid")
            if not isinstance(kid, str) or not kid.strip():
                continue
            if kid in seen_kids:
                duplicate_kids.add(kid)
                parsed_keys.pop(kid, None)
                continue
            seen_kids.add(kid)
            jwk_obj = self._parse_valid_ec_p256_jwk(raw_key)
            if jwk_obj is None:
                continue
            parsed_keys[kid] = jwk_obj
        return parsed_keys, duplicate_kids

    async def get_signing_key(self, jwks_url: str, kid: str) -> jwt.PyJWK:
        """Return cached asymmetric P-256 signing key for `kid`, with bounded miss refresh."""
        now = time.monotonic()
        entry = self._entries.get(jwks_url)
        refreshed_in_call = False
        if entry is None or (now - entry[0]) >= self._ttl_seconds:
            async with self._lock:
                latest = self._entries.get(jwks_url)
                if latest is None or (time.monotonic() - latest[0]) >= self._ttl_seconds:
                    fetched, duplicates = await self._fetch_keys(jwks_url)
                    self._entries[jwks_url] = (time.monotonic(), fetched)
                    self._duplicate_kids[jwks_url] = duplicates
                    self._last_miss_refresh_at.pop(jwks_url, None)
                    refreshed_in_call = True
                entry = self._entries[jwks_url]

        if kid in self._duplicate_kids.get(jwks_url, ()):
            if refreshed_in_call:
                self._last_miss_refresh_at[jwks_url] = time.monotonic()
            raise UnauthorizedError("JWT signing key identifier is ambiguous.")

        key = entry[1].get(kid)
        if key is None and refreshed_in_call:
            self._last_miss_refresh_at[jwks_url] = time.monotonic()
        elif key is None and not refreshed_in_call:
            last_miss = self._last_miss_refresh_at.get(jwks_url)
            if (
                last_miss is not None
                and (time.monotonic() - last_miss) < self._miss_refresh_cooldown_seconds
            ):
                raise UnauthorizedError("JWT signing key is unknown or has been rotated.")
            async with self._lock:
                # Re-check after lock acquisition in case another coroutine already refreshed.
                if kid in self._duplicate_kids.get(jwks_url, ()):
                    raise UnauthorizedError("JWT signing key identifier is ambiguous.")
                current = self._entries.get(jwks_url)
                if current is not None and kid in current[1]:
                    return current[1][kid]
                last_miss_locked = self._last_miss_refresh_at.get(jwks_url)
                if (
                    last_miss_locked is not None
                    and (time.monotonic() - last_miss_locked) < self._miss_refresh_cooldown_seconds
                ):
                    raise UnauthorizedError("JWT signing key is unknown or has been rotated.")
                fetched, duplicates = await self._fetch_keys(jwks_url)
                refresh_ts = time.monotonic()
                self._entries[jwks_url] = (refresh_ts, fetched)
                self._duplicate_kids[jwks_url] = duplicates
                if kid in duplicates:
                    self._last_miss_refresh_at[jwks_url] = refresh_ts
                    raise UnauthorizedError("JWT signing key identifier is ambiguous.")
                key = fetched.get(kid)
                if key is None:
                    self._last_miss_refresh_at[jwks_url] = refresh_ts
                else:
                    self._last_miss_refresh_at.pop(jwks_url, None)

        if key is None:
            raise UnauthorizedError("JWT signing key is unknown or has been rotated.")
        return key


_DEFAULT_JWKS_CACHE = SupabaseJWKSCache()


def get_jwks_cache() -> SupabaseJWKSCache:
    """Return the process-wide cached Supabase JWKS verifier."""
    return _DEFAULT_JWKS_CACHE


def clear_jwks_cache() -> None:
    """Clear the process-wide JWKS key cache (useful during tests or key rotation)."""
    _DEFAULT_JWKS_CACHE.clear()


class SupabaseAuthUserVerifier:
    """Server-side verifier querying Supabase Auth /auth/v1/user for email_confirmed_at."""

    def __init__(
        self,
        *,
        timeout_seconds: float = DEFAULT_JWKS_HTTP_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    def set_transport(self, transport: httpx.AsyncBaseTransport | None) -> None:
        """Set or reset an injected httpx async transport (primarily for offline tests)."""
        self._transport = transport

    async def verify_user(
        self,
        token: str,
        *,
        settings: Settings,
        expected_user_id: UUID,
    ) -> SupabaseAuthUser:
        """Fetch authoritative Supabase Auth user state; fail closed on any error."""
        base_url = _validate_http_url(settings.SUPABASE_URL or "", label="SUPABASE_URL")
        user_url = f"{base_url}/auth/v1/user"
        headers: dict[str, str] = {"Authorization": f"Bearer {token}"}
        if settings.SUPABASE_PUBLISHABLE_KEY is not None:
            api_key = settings.SUPABASE_PUBLISHABLE_KEY.get_secret_value().strip()
            if api_key:
                headers["apikey"] = api_key

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                response = await client.get(user_url, headers=headers)
        except httpx.HTTPError as exc:
            raise ServiceUnavailableError(
                "Unable to verify user email status with authentication service."
            ) from exc

        if response.status_code in (401, 403):
            raise UnauthorizedError("Authentication token was rejected by Supabase Auth.")
        if response.status_code == 404:
            raise UnauthorizedError("Authenticated Supabase user record was not found.")
        if response.status_code != 200:
            raise ServiceUnavailableError(
                "Authentication service returned an unexpected status during user lookup."
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise ServiceUnavailableError(
                "Authentication service returned invalid user JSON."
            ) from exc
        if not isinstance(payload, dict):
            raise ServiceUnavailableError(
                "Authentication service returned an invalid user payload."
            )

        try:
            auth_user_id = UUID(str(payload.get("id")))
        except (TypeError, ValueError) as exc:
            raise UnauthorizedError("Supabase Auth user payload is missing a valid id.") from exc
        if auth_user_id != expected_user_id:
            raise UnauthorizedError("Supabase Auth user identity does not match token subject.")

        raw_email = payload.get("email")
        email = (
            raw_email.strip().lower() if isinstance(raw_email, str) and raw_email.strip() else None
        )
        raw_confirmed = payload.get("email_confirmed_at")
        email_verified = isinstance(raw_confirmed, str) and bool(raw_confirmed.strip())
        return SupabaseAuthUser(
            user_id=auth_user_id,
            email=email,
            email_verified=email_verified,
        )


_DEFAULT_AUTH_USER_VERIFIER = SupabaseAuthUserVerifier()


def get_auth_user_verifier() -> SupabaseAuthUserVerifier:
    """Return the process-wide Supabase Auth user verifier."""
    return _DEFAULT_AUTH_USER_VERIFIER


async def fetch_supabase_auth_user(
    token: str,
    *,
    settings: Settings,
    expected_user_id: UUID,
    verifier: SupabaseAuthUserVerifier | None = None,
) -> SupabaseAuthUser:
    """Query Supabase Auth /auth/v1/user for authoritative email_confirmed_at."""
    active_verifier = verifier or get_auth_user_verifier()
    return await active_verifier.verify_user(
        token,
        settings=settings,
        expected_user_id=expected_user_id,
    )


def _extract_bearer_token(authorization: str | None) -> str:
    if not isinstance(authorization, str) or not authorization.strip():
        raise UnauthorizedError("Missing Bearer authorization token.")
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise UnauthorizedError("Authorization header must use Bearer token format.")
    token = parts[1].strip()
    if len(token) > 16384 or token.count(".") != 2:
        raise UnauthorizedError("Malformed Bearer token.")
    return token


async def verify_supabase_jwt(
    token: str,
    *,
    settings: Settings,
    jwks_cache: SupabaseJWKSCache | None = None,
) -> dict[str, Any]:
    """Verify Supabase JWT strictly with ES256 JWKS, issuer, audience, and temporal claims."""
    config = resolve_supabase_jwks_config(settings)
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        raise UnauthorizedError("Malformed JWT header.") from exc

    alg = header.get("alg")
    if alg not in ALLOWED_JWT_ALGORITHMS:
        raise UnauthorizedError("Unsupported or forbidden JWT signing algorithm.")

    kid = header.get("kid")
    if not isinstance(kid, str) or not kid.strip():
        raise UnauthorizedError("JWT header is missing required key identifier.")

    cache = jwks_cache or get_jwks_cache()
    signing_key = await cache.get_signing_key(config.jwks_url, kid)

    try:
        claims = jwt.decode(
            token,
            key=signing_key.key,
            algorithms=list(ALLOWED_JWT_ALGORITHMS),
            issuer=config.issuer,
            audience=config.audience,
            options={
                "require": ["sub", "exp", "iss", "aud"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_nbf": True,
                "verify_iss": True,
                "verify_aud": True,
            },
        )
    except jwt.ExpiredSignatureError as exc:
        raise UnauthorizedError("Authentication token has expired.") from exc
    except jwt.PyJWTError as exc:
        raise UnauthorizedError("Invalid authentication token.") from exc

    raw_sub = claims.get("sub")
    try:
        UUID(str(raw_sub))
    except (TypeError, ValueError) as exc:
        raise UnauthorizedError("Authentication token subject must be a valid UUID.") from exc

    if not isinstance(claims, dict):
        raise UnauthorizedError("Invalid authentication token claims.")
    return claims


@asynccontextmanager
async def _open_prod_auth_session(
    request: Request | None,
    *,
    settings: Settings,
) -> AsyncIterator[AsyncSession]:
    """Open a DB session only after Supabase JWT verification succeeds in AUTH_MODE=prod."""
    if request is not None:
        override = request.app.dependency_overrides.get(get_db_session)
        if override is not None:
            sig = inspect.signature(override)
            kwargs: dict[str, Any] = {}
            if "request" in sig.parameters:
                kwargs["request"] = request
            if "settings" in sig.parameters:
                kwargs["settings"] = settings
            resolved = override(**kwargs)
            if inspect.isasyncgen(resolved):
                try:
                    yield await anext(resolved)
                finally:
                    await resolved.aclose()
                return
            if inspect.isawaitable(resolved):
                yield await resolved
            else:
                yield resolved
            return

        manager = get_db_manager(request.app)
        has_db_url = bool(
            settings.DATABASE_URL and settings.DATABASE_URL.get_secret_value().strip()
        )
        if manager.session_factory is None and not has_db_url:
            raise ServiceUnavailableError("Database session is unavailable for auth resolution.")
        if manager.session_factory is None:
            manager.init(settings)
        async with manager.session() as db_session:
            yield db_session
        return

    raise ServiceUnavailableError("Database session is unavailable for auth resolution.")


async def get_optional_db_session(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> AsyncIterator[AsyncSession | None]:
    """Yield DB session when overridden/initialized, or None in DB-less dev unit tests."""
    override = request.app.dependency_overrides.get(get_db_session)
    if override is not None:
        sig = inspect.signature(override)
        kwargs: dict[str, Any] = {}
        if "request" in sig.parameters:
            kwargs["request"] = request
        if "settings" in sig.parameters:
            kwargs["settings"] = settings
        resolved = override(**kwargs)
        if inspect.isasyncgen(resolved):
            try:
                yield await anext(resolved)
            finally:
                await resolved.aclose()
            return
        if inspect.isawaitable(resolved):
            yield await resolved
        else:
            yield resolved
        return

    manager = get_db_manager(request.app)
    if settings.AUTH_MODE == "dev":
        if not manager.is_initialized:
            yield None
            return
        async with manager.session() as db_session:
            yield db_session
        return

    has_db_url = bool(settings.DATABASE_URL and settings.DATABASE_URL.get_secret_value().strip())
    if manager.session_factory is None and not has_db_url:
        yield None
        return

    if manager.session_factory is None:
        manager.init(settings)
    async with manager.session() as db_session:
        yield db_session


async def _load_user_profile(session: AsyncSession, *, user_id: UUID) -> dict[str, Any]:
    stmt = sa.select(
        user_profiles_table.c.id,
        user_profiles_table.c.organization_id,
        user_profiles_table.c.role,
        user_profiles_table.c.is_active,
    ).where(user_profiles_table.c.id == user_id)
    row = (await session.execute(stmt)).mappings().first()
    if row is None:
        raise ForbiddenError("Authenticated user profile is not provisioned.")
    if not bool(row["is_active"]):
        raise ForbiddenError("Authenticated user profile is inactive.")
    return dict(row)


async def _resolve_prod_auth_context(
    session: AsyncSession,
    *,
    user_id: UUID,
    org_header: str | None,
    email_verified: bool = False,
) -> AuthContext:
    from backend.db.memberships import (
        has_organization_memberships_table,
        list_user_memberships,
        verify_organization_membership,
    )

    entered_in_tx = session.in_transaction()
    try:
        profile = await _load_user_profile(session, user_id=user_id)
        try:
            role = Role(str(profile["role"]))
        except ValueError as exc:
            raise ForbiddenError("Authenticated user profile has an unrecognized role.") from exc
        profile_org_id: UUID | None = profile["organization_id"]

        if await has_organization_memberships_table(session):
            all_memberships = await list_user_memberships(
                session, user_id=user_id, include_inactive=True
            )
            if all_memberships.memberships:
                active_list = all_memberships.active_memberships
                if org_header is not None and org_header.strip():
                    target_org_id = parse_organization_id_header(org_header)
                    membership, client_obj = await verify_organization_membership(
                        session,
                        user_id=user_id,
                        organization_id=target_org_id,
                    )
                    return AuthContext(
                        user_id=user_id,
                        organization_id=client_obj.id,
                        role=Role(membership.role.value),
                        is_active=True,
                        email_verified=email_verified,
                        memberships=active_list,
                        active_membership=membership,
                    )

                if all_memberships.client_membership is not None:
                    client_m = all_memberships.client_membership
                    client_obj = await get_client_summary_by_id(
                        session, organization_id=client_m.organization_id, require_active=True
                    )
                    if client_obj is None:
                        raise ForbiddenError("Client organization does not exist or is inactive.")
                    return AuthContext(
                        user_id=user_id,
                        organization_id=client_obj.id,
                        role=Role.client,
                        is_active=True,
                        email_verified=email_verified,
                        memberships=active_list,
                        active_membership=client_m,
                    )

                if all_memberships.reviewer_memberships:
                    return AuthContext(
                        user_id=user_id,
                        organization_id=None,
                        role=Role.reviewer,
                        is_active=True,
                        email_verified=email_verified,
                        memberships=active_list,
                        active_membership=None,
                    )

                if role != Role.admin:
                    raise ForbiddenError("User has no active organization memberships.")

        if role == Role.client:
            client_obj = await resolve_authorized_organization_for_actor(
                session,
                user_id=user_id,
                role=role,
                profile_organization_id=profile_org_id,
                header_organization_id=org_header,
            )
            return AuthContext(
                user_id=user_id,
                organization_id=client_obj.id,
                role=role,
                is_active=True,
                email_verified=email_verified,
            )

        if profile_org_id is not None:
            raise ForbiddenError("Staff user profiles must remain organization-unscoped.")

        selected_org_id: UUID | None = None
        if org_header is not None and org_header.strip():
            client_obj = await resolve_authorized_organization_for_actor(
                session,
                user_id=user_id,
                role=role,
                profile_organization_id=None,
                header_organization_id=org_header,
            )
            selected_org_id = client_obj.id

        return AuthContext(
            user_id=user_id,
            organization_id=selected_org_id,
            role=role,
            is_active=True,
            email_verified=email_verified,
        )
    finally:
        if not entered_in_tx and session.in_transaction():
            await session.rollback()


async def get_current_user(
    settings: Settings = Depends(get_settings),
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_dev_role: Annotated[str | None, Header(alias="X-Dev-Role")] = None,
    x_organization_id: Annotated[str | None, Header(alias="X-Organization-Id")] = None,
    request: Request = None,  # type: ignore[assignment]
) -> AuthContext:
    """Resolve authenticated caller context for AUTH_MODE=dev or AUTH_MODE=prod."""
    auth_header = authorization if isinstance(authorization, str) else None
    dev_role_header = x_dev_role if isinstance(x_dev_role, str) else None
    org_header = x_organization_id if isinstance(x_organization_id, str) else None
    req_obj = request if isinstance(request, Request) else None

    if settings.AUTH_MODE == "prod":
        # Fail closed when Supabase JWKS settings are missing/invalid.
        resolve_supabase_jwks_config(settings)
        token = _extract_bearer_token(auth_header)
        claims = await verify_supabase_jwt(token, settings=settings)
        if dev_role_header is not None and dev_role_header.strip():
            raise ForbiddenError(
                "Development role override headers are forbidden in AUTH_MODE=prod."
            )
        user_id = UUID(str(claims["sub"]))

        async with _open_prod_auth_session(req_obj, settings=settings) as prod_session:
            return await _resolve_prod_auth_context(
                prod_session,
                user_id=user_id,
                org_header=org_header,
                email_verified=False,
            )

    # AUTH_MODE=dev preserves local role switching and canonical seed identities.
    role = settings.DEV_USER_ROLE
    if dev_role_header is not None:
        normalized = dev_role_header.strip().lower()
        try:
            role = Role(normalized)
        except ValueError as exc:
            allowed = ", ".join(r.value for r in Role)
            raise BadRequestError(
                f"Invalid X-Dev-Role '{dev_role_header}'. Expected one of: {allowed}."
            ) from exc

    resolved_org_id = DEV_ORGANIZATION_ID
    if org_header is not None and org_header.strip():
        requested_org = parse_organization_id_header(org_header)
        if role == Role.client and requested_org != DEV_ORGANIZATION_ID:
            raise ForbiddenError("Client users cannot access or override another organization.")
        resolved_org_id = requested_org

    return AuthContext(
        user_id=_DEV_ROLE_USER_IDS[role],
        organization_id=resolved_org_id,
        role=role,
        is_active=True,
        email_verified=True,
    )


async def get_verified_jwt_identity(
    settings: Settings = Depends(get_settings),
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_dev_role: Annotated[str | None, Header(alias="X-Dev-Role")] = None,
) -> VerifiedJwtIdentity:
    """Verify Supabase JWT (or AUTH_MODE=dev test role) without requiring user_profiles yet."""
    auth_header = authorization if isinstance(authorization, str) else None
    dev_role_header = x_dev_role if isinstance(x_dev_role, str) else None

    if settings.AUTH_MODE == "prod":
        resolve_supabase_jwks_config(settings)
        token = _extract_bearer_token(auth_header)
        claims = await verify_supabase_jwt(token, settings=settings)
        if dev_role_header is not None and dev_role_header.strip():
            raise ForbiddenError(
                "Development role override headers are forbidden in AUTH_MODE=prod."
            )
        user_id = UUID(str(claims["sub"]))
        auth_user = await fetch_supabase_auth_user(
            token,
            settings=settings,
            expected_user_id=user_id,
        )
        raw_email = claims.get("email")
        claim_email = (
            raw_email.strip().lower() if isinstance(raw_email, str) and raw_email.strip() else None
        )
        email = auth_user.email or claim_email
        user_meta = claims.get("user_metadata")
        user_meta_dict = user_meta if isinstance(user_meta, dict) else {}
        app_meta = claims.get("app_metadata")
        app_meta_dict = app_meta if isinstance(app_meta, dict) else {}
        email_verified = auth_user.email_verified
        raw_name = user_meta_dict.get("full_name") or user_meta_dict.get("name")
        full_name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
        raw_provider = app_meta_dict.get("provider")
        auth_provider = (
            raw_provider.strip().lower()
            if isinstance(raw_provider, str) and raw_provider.strip()
            else None
        )
        return VerifiedJwtIdentity(
            user_id=user_id,
            email=email,
            email_verified=email_verified,
            full_name=full_name,
            auth_provider=auth_provider,
        )

    role = settings.DEV_USER_ROLE
    if dev_role_header is not None:
        normalized = dev_role_header.strip().lower()
        try:
            role = Role(normalized)
        except ValueError as exc:
            allowed = ", ".join(r.value for r in Role)
            raise BadRequestError(
                f"Invalid X-Dev-Role '{dev_role_header}'. Expected one of: {allowed}."
            ) from exc

    return VerifiedJwtIdentity(
        user_id=_DEV_ROLE_USER_IDS[role],
        email=None,
        email_verified=False,
        full_name=None,
        auth_provider="dev",
    )


async def require_reviewer(
    current_user: AuthContext = Depends(get_current_user),
) -> AuthContext:
    """Require caller to be active firm staff (`reviewer` or `admin`)."""
    if current_user.role not in (Role.reviewer, Role.admin):
        raise ForbiddenError("Reviewer or admin role is required for this operation.")
    return current_user


def _parse_ops_operator_user_ids() -> frozenset[UUID]:
    raw = os.getenv("RELAY_OPS_OPERATOR_USER_IDS", "").strip()
    if not raw:
        return frozenset()
    parsed: set[UUID] = set()
    for part in raw.split(","):
        candidate = part.strip()
        if not candidate:
            continue
        try:
            parsed.add(UUID(candidate))
        except ValueError:
            # Fail closed if allowlist contains malformed UUID entries.
            return frozenset()
    return frozenset(parsed)


async def require_verified_email(
    current_user: AuthContext = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> AuthContext:
    """Enforce verified email via Supabase Auth in AUTH_MODE=prod for sensitive actions."""
    if settings.AUTH_MODE == "prod":
        auth_header = authorization if isinstance(authorization, str) else None
        token = _extract_bearer_token(auth_header)
        auth_user = await fetch_supabase_auth_user(
            token,
            settings=settings,
            expected_user_id=current_user.user_id,
        )
        if not auth_user.email_verified:
            raise ForbiddenError(
                "Email address must be verified before accessing this resource.",
                code="EMAIL_VERIFICATION_REQUIRED",
            )
        return current_user.model_copy(update={"email_verified": True})
    return current_user


async def require_ops_access(
    current_user: AuthContext = Depends(get_current_user),
    x_ops_token: Annotated[str | None, Header(alias="X-Ops-Token")] = None,
) -> AuthContext:
    """Require explicit platform operator authorization (never granted by business roles alone)."""
    allowed_ids = _parse_ops_operator_user_ids()
    if current_user.user_id in allowed_ids:
        return current_user

    configured_token = os.getenv("RELAY_OPS_TOKEN", "").strip()
    provided_token = x_ops_token.strip() if isinstance(x_ops_token, str) else ""
    if (
        len(configured_token) >= 16
        and provided_token
        and hmac.compare_digest(configured_token, provided_token)
    ):
        return current_user

    raise ForbiddenError("Platform operational access requires explicit operator authorization.")


async def require_client_membership(
    current_user: AuthContext = Depends(get_current_user),
) -> AuthContext:
    """Require caller to hold an active Client membership for the resolved organization."""
    if current_user.active_membership is not None:
        if (
            current_user.active_membership.role != BusinessRole.client
            or current_user.active_membership.status != MembershipStatus.active
        ):
            raise ForbiddenError("Active Client membership is required for this operation.")
        return current_user
    if current_user.role != Role.client or current_user.organization_id is None:
        raise ForbiddenError("Active Client membership is required for this operation.")
    return current_user


async def require_reviewer_membership(
    current_user: AuthContext = Depends(get_current_user),
) -> AuthContext:
    """Require caller to hold an active Reviewer membership (rejects Client-only)."""
    if current_user.active_membership is not None:
        if (
            current_user.active_membership.role != BusinessRole.reviewer
            or current_user.active_membership.status != MembershipStatus.active
        ):
            raise ForbiddenError("Active Reviewer membership is required for this operation.")
        return current_user
    if current_user.role != Role.reviewer:
        raise ForbiddenError("Active Reviewer membership is required for this operation.")
    return current_user


async def require_owner_membership(
    current_user: AuthContext = Depends(get_current_user),
) -> AuthContext:
    """Require caller to be the active Client owner (`is_owner=True`) of the organization."""
    if current_user.active_membership is None:
        raise ForbiddenError("Active Client owner membership is required for this operation.")
    if (
        current_user.active_membership.role != BusinessRole.client
        or current_user.active_membership.status != MembershipStatus.active
        or not current_user.active_membership.is_owner
    ):
        raise ForbiddenError("Only the active Client owner may perform this operation.")
    return current_user


def assert_reviewer_permission(
    current_user: AuthContext,
    permission: ReviewerPermission,
    *,
    settings: Settings,
    requested_organization_id: UUID | None = None,
) -> None:
    """Enforce ReviewerPermission fail-closed when active membership is required."""
    if current_user.role == Role.client:
        raise ForbiddenError("Active Reviewer membership is required for this operation.")
    if current_user.active_membership is None:
        if settings.AUTH_MODE == "prod":
            raise ForbiddenError(
                "Active Reviewer organization membership is required for this operation.",
                code="PERMISSION_DENIED",
            )
        return
    if (
        requested_organization_id is not None
        and requested_organization_id != current_user.active_membership.organization_id
    ):
        raise ForbiddenError(
            "Query parameter organization_id cannot override authorized X-Organization-Id."
        )
    if (
        current_user.active_membership.role != BusinessRole.reviewer
        or current_user.active_membership.status != MembershipStatus.active
    ):
        raise ForbiddenError("Active Reviewer membership is required for this operation.")
    if permission not in current_user.active_membership.effective_permissions:
        raise ForbiddenError(
            f"Reviewer lacks required '{permission.value}' permission.",
            code="PERMISSION_DENIED",
        )


def require_reviewer_permission(permission: ReviewerPermission):
    """Require caller to be active staff and hold the specific ReviewerPermission."""

    async def _dependency(
        organization_id: UUID | None = Query(default=None),
        current_user: AuthContext = Depends(require_reviewer),
        settings: Settings = Depends(get_settings),
    ) -> AuthContext:
        assert_reviewer_permission(
            current_user,
            permission,
            settings=settings,
            requested_organization_id=organization_id,
        )
        return current_user

    return _dependency


async def resolve_organization_access_context(
    session: AsyncSession,
    *,
    current_user: AuthContext,
    x_organization_id: str | None = None,
    required_role: BusinessRole | None = None,
    require_owner: bool = False,
    for_share: bool = False,
) -> OrganizationAccessContext:
    """Resolve and verify an authoritative OrganizationAccessContext from DB memberships."""
    from backend.db.memberships import verify_organization_membership

    target_org_id = (
        parse_organization_id_header(x_organization_id)
        if x_organization_id is not None and x_organization_id.strip()
        else current_user.organization_id
    )
    if target_org_id is None:
        raise BadRequestError(
            "X-Organization-Id header is required for organization-scoped requests."
        )
    membership, _ = await verify_organization_membership(
        session,
        user_id=current_user.user_id,
        organization_id=target_org_id,
        required_role=required_role,
        require_owner=require_owner,
        for_share=for_share,
    )
    return OrganizationAccessContext(
        user_id=current_user.user_id,
        organization_id=membership.organization_id,
        membership_id=membership.id,
        role=membership.role,
        is_owner=membership.is_owner,
        status=membership.status,
    )


@dataclass(frozen=True, slots=True)
class RequestScopeInput:
    """FastAPI-injected settings and X-Organization-Id header for central org resolution."""

    settings: Settings
    x_organization_id: str | None = None


async def get_request_scope_input(
    settings: Settings = Depends(get_settings),
    x_organization_id: Annotated[str | None, Header(alias="X-Organization-Id")] = None,
) -> RequestScopeInput:
    """Collect Settings and X-Organization-Id header while respecting dependency overrides."""
    return RequestScopeInput(
        settings=settings,
        x_organization_id=x_organization_id if isinstance(x_organization_id, str) else None,
    )


async def _verify_dev_staff_scope(
    session: AsyncSession,
    *,
    current_user: AuthContext,
    organization_id: UUID,
    action: str,
    require_staff: bool,
    lock_for_share: bool,
) -> None:
    """Verify dev-mode staff scope against membership tables when present, else user_profiles."""
    if not hasattr(session, "execute"):
        await verify_staff_org_membership(
            session,
            user_id=current_user.user_id,
            expected_role=current_user.role,
            organization_id=organization_id,
            for_share=lock_for_share,
        )
        return
    from backend.db.memberships import has_organization_memberships_table

    if await has_organization_memberships_table(
        session
    ) or await has_staff_organization_memberships_table(session):
        await verify_staff_org_membership(
            session,
            user_id=current_user.user_id,
            expected_role=current_user.role,
            organization_id=organization_id,
            for_share=lock_for_share,
        )
    else:
        await verify_active_actor_profile(
            session,
            organization_id=organization_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            action=action,
            require_staff=require_staff,
            for_share=lock_for_share,
        )


async def resolve_scoped_organization_id(
    session: AsyncSession,
    *,
    current_user: AuthContext,
    settings: Settings,
    x_organization_id: str | None = None,
    requested_organization_id: UUID | None = None,
    action: str,
    require_staff: bool = False,
    allow_unscoped_staff_in_dev: bool = False,
    verify_actor_in_dev: bool = True,
    for_share_in_tx: bool = False,
) -> UUID | None:
    """Centralized request organization and membership enforcement across HTTP routes."""
    if require_staff and current_user.role == Role.client:
        raise ForbiddenError(f"Only firm staff may {action}.")

    header_org_id: UUID | None = None
    if x_organization_id is not None and x_organization_id.strip():
        header_org_id = parse_organization_id_header(x_organization_id)

    entered_in_tx = session.in_transaction()
    lock_for_share = bool(for_share_in_tx and entered_in_tx)
    try:
        if settings.AUTH_MODE == "prod":
            if current_user.role == Role.client:
                if current_user.organization_id is None:
                    raise ForbiddenError("Client profile is missing bound organization scope.")
                if header_org_id is not None and header_org_id != current_user.organization_id:
                    raise ForbiddenError("Client users cannot access another organization.")
                if (
                    requested_organization_id is not None
                    and requested_organization_id != current_user.organization_id
                ):
                    raise ForbiddenError("Client users cannot access another organization.")
                client_obj = await get_client_summary_by_id(
                    session,
                    organization_id=current_user.organization_id,
                    require_active=True,
                )
                if client_obj is None:
                    raise ForbiddenError("Client organization does not exist or is inactive.")
                await verify_active_actor_profile(
                    session,
                    organization_id=current_user.organization_id,
                    actor_user_id=current_user.user_id,
                    actor_role=current_user.role.value,
                    action=action,
                    require_staff=require_staff,
                    for_share=lock_for_share,
                )
                if current_user.active_membership is not None:
                    from backend.db.memberships import verify_organization_membership

                    await verify_organization_membership(
                        session,
                        user_id=current_user.user_id,
                        organization_id=current_user.organization_id,
                        required_role=BusinessRole.client,
                        for_share=lock_for_share,
                    )
                return current_user.organization_id

            target_org_id = header_org_id or current_user.organization_id
            if target_org_id is None:
                raise BadRequestError(
                    "X-Organization-Id header is required for staff organization-scoped requests."
                )
            if requested_organization_id is not None and requested_organization_id != target_org_id:
                raise ForbiddenError(
                    "Query parameter organization_id cannot override authorized X-Organization-Id."
                )
            await verify_staff_org_membership(
                session,
                user_id=current_user.user_id,
                expected_role=current_user.role,
                organization_id=target_org_id,
                for_share=lock_for_share,
            )
            return target_org_id

        # AUTH_MODE=dev preserves existing test and multi-org dev ergonomics cleanly.
        if current_user.role == Role.client:
            if current_user.organization_id is None:
                raise ForbiddenError("Client profile is missing bound organization scope.")
            if header_org_id is not None and header_org_id != current_user.organization_id:
                raise ForbiddenError("Client users cannot access another organization.")
            if (
                requested_organization_id is not None
                and requested_organization_id != current_user.organization_id
            ):
                raise ForbiddenError("Client users cannot access another organization.")
            if verify_actor_in_dev:
                await verify_active_actor_profile(
                    session,
                    organization_id=current_user.organization_id,
                    actor_user_id=current_user.user_id,
                    actor_role=current_user.role.value,
                    action=action,
                    require_staff=require_staff,
                    for_share=lock_for_share,
                )
            return current_user.organization_id

        if (
            header_org_id is not None
            and requested_organization_id is not None
            and header_org_id != requested_organization_id
        ):
            raise ForbiddenError(
                "Query parameter organization_id does not match X-Organization-Id."
            )

        explicit_org = header_org_id or requested_organization_id
        if allow_unscoped_staff_in_dev:
            if explicit_org is not None and verify_actor_in_dev:
                await _verify_dev_staff_scope(
                    session,
                    current_user=current_user,
                    organization_id=explicit_org,
                    action=action,
                    require_staff=require_staff,
                    lock_for_share=lock_for_share,
                )
            elif current_user.organization_id is not None and verify_actor_in_dev:
                await verify_active_actor_profile(
                    session,
                    organization_id=current_user.organization_id,
                    actor_user_id=current_user.user_id,
                    actor_role=current_user.role.value,
                    action=action,
                    require_staff=require_staff,
                    for_share=lock_for_share,
                )
            return explicit_org

        target_org_id = explicit_org or current_user.organization_id
        if target_org_id is None:
            raise BadRequestError(
                "X-Organization-Id header is required for staff organization-scoped requests."
            )
        if verify_actor_in_dev:
            await _verify_dev_staff_scope(
                session,
                current_user=current_user,
                organization_id=target_org_id,
                action=action,
                require_staff=require_staff,
                lock_for_share=lock_for_share,
            )
        return target_org_id
    finally:
        if not entered_in_tx and session.in_transaction():
            await session.rollback()


async def revalidate_actor_membership_in_tx(
    session: AsyncSession,
    *,
    current_user: AuthContext,
    settings: Settings,
    organization_id: UUID | None,
    action: str,
    require_staff: bool = False,
    verify_actor_in_dev: bool = True,
) -> None:
    """Re-verify active actor profile and prod staff org membership inside the write tx."""
    if require_staff and current_user.role == Role.client:
        raise ForbiddenError(f"Only firm staff may {action}.")
    if not session.in_transaction():
        raise RuntimeError(
            "revalidate_actor_membership_in_tx must execute inside an active transaction."
        )

    if settings.AUTH_MODE == "prod":
        if organization_id is None:
            raise ForbiddenError("Organization scope is required in AUTH_MODE=prod.")
        if current_user.role in (Role.reviewer, Role.admin):
            await verify_staff_org_membership(
                session,
                user_id=current_user.user_id,
                expected_role=current_user.role,
                organization_id=organization_id,
                for_share=True,
            )
            return
        client_obj = await get_client_summary_by_id(
            session,
            organization_id=organization_id,
            require_active=True,
        )
        if client_obj is None:
            raise ForbiddenError("Client organization does not exist or is inactive.")
        await verify_active_actor_profile(
            session,
            organization_id=organization_id,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            action=action,
            require_staff=require_staff,
            for_share=True,
        )
        if current_user.active_membership is not None:
            from backend.db.memberships import verify_organization_membership

            await verify_organization_membership(
                session,
                user_id=current_user.user_id,
                organization_id=organization_id,
                required_role=BusinessRole.client,
                for_share=True,
            )
        return

    profile_org = organization_id or current_user.organization_id
    if verify_actor_in_dev and profile_org is not None:
        await verify_active_actor_profile(
            session,
            organization_id=profile_org,
            actor_user_id=current_user.user_id,
            actor_role=current_user.role.value,
            action=action,
            require_staff=require_staff,
            for_share=True,
        )


async def verify_runtime_org_and_actor(
    session: AsyncSession,
    *,
    organization_id: UUID,
    user_id: UUID,
    role: Role,
    auth_mode: Literal["dev", "prod"],
    system_execution: bool = False,
    require_staff: bool = False,
    action: str = "execute runtime operation",
) -> Client | None:
    """Verify active tenant organization, active user profile, and prod staff membership."""
    from backend.core.errors import NotFoundError

    client_obj = await get_client_summary_by_id(
        session, organization_id=organization_id, require_active=True
    )
    if client_obj is None:
        row = (
            await session.execute(
                sa.select(clients_table.c.id).where(clients_table.c.id == organization_id)
            )
        ).first()
        if row is None:
            raise NotFoundError(f"Organization {organization_id} was not found or is inactive.")
        raise ForbiddenError(f"Organization {organization_id} is inactive.")

    if system_execution:
        profile = await _load_user_profile(session, user_id=user_id)
        try:
            profile_role = Role(str(profile["role"]))
        except ValueError as exc:
            raise ForbiddenError("Originating user profile has an unrecognized role.") from exc
        if profile_role == Role.client:
            if profile["organization_id"] != organization_id:
                raise ForbiddenError("Client actor does not belong to the target organization.")
        else:
            if profile["organization_id"] is not None:
                raise ForbiddenError("Staff user profiles must remain organization-unscoped.")
            if auth_mode == "prod":
                await verify_staff_org_membership(
                    session,
                    user_id=user_id,
                    expected_role=profile_role,
                    organization_id=organization_id,
                )
        return client_obj

    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=user_id,
        actor_role=role.value,
        action=action,
        require_staff=require_staff,
    )

    if auth_mode == "prod" and role in (Role.reviewer, Role.admin):
        await verify_staff_org_membership(
            session,
            user_id=user_id,
            expected_role=role,
            organization_id=organization_id,
        )
    return client_obj
