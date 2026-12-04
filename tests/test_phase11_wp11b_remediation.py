"""Adversarial WP-11B security remediation tests (Findings 1, 2, and 3)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from backend.api.routes import bookkeeping as bookkeeping_routes
from backend.api.routes import reviews as reviews_routes
from backend.api.routes import tasks as tasks_routes
from backend.api.routes import tax as tax_routes
from backend.auth.dependencies import (
    SupabaseJWKSCache,
    clear_jwks_cache,
    get_jwks_cache,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import ForbiddenError, ServiceUnavailableError, UnauthorizedError
from backend.db.documents import clients_table, user_profiles_table
from backend.db.runtime.reviews import create_or_get_review_item, reassign_review_item
from backend.db.runtime.tasks import create_or_get_task, record_task_event
from backend.db.session import DatabaseManager, get_db_session
from backend.db.tax.gst_returns import list_filing_attempts_for_draft
from backend.db.tenancy import staff_organization_memberships_table
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.reviews import ReviewCategory
from backend.schemas.shared.enums import EventType, Role, TaskStatus, TaskType
from backend.schemas.shared.tasks import TaskCreate
from backend.services.tax.gst_service import poll_gst_filing_status, prepare_gstr1_return
from tests.helpers.fake_pg_session import SqliteAsyncSession
from tests.test_tax_gst_compliance import _TaxSqliteSession

SUPABASE_URL = "https://relay-wp11b-remediation.supabase.co"
JWKS_URL = f"{SUPABASE_URL}/auth/v1/.well-known/jwks.json"
ISSUER = f"{SUPABASE_URL}/auth/v1"

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_A = UUID("11111111-1111-4111-8111-111111111111")
REVIEWER_A = UUID("11111111-1111-4111-8111-111111111112")
REVIEWER_B = UUID("11111111-1111-4111-8111-111111111122")
REVIEWER_ZERO = UUID("11111111-1111-4111-8111-111111111132")
REVIEWER_INACTIVE = UUID("11111111-1111-4111-8111-111111111142")
REVIEWER_REVOKED = UUID("11111111-1111-4111-8111-111111111152")
ADMIN_A = UUID("11111111-1111-4111-8111-111111111113")
ADMIN_A2 = UUID("11111111-1111-4111-8111-111111111123")


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _generate_ec_keypair(
    kid: str,
    *,
    curve: ec.EllipticCurve | None = None,
    alg: str | None = "ES256",
    use: str | None = "sig",
) -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(curve or ec.SECP256R1())
    pub_dict = jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    pub_dict["kid"] = kid
    if use is not None:
        pub_dict["use"] = use
    if alg is not None:
        pub_dict["alg"] = alg
    return private_key, pub_dict


def _sign_jwt(
    private_key: ec.EllipticCurvePrivateKey,
    *,
    kid: str,
    sub: str,
    alg: str = "ES256",
) -> str:
    now_ts = int(datetime.now(UTC).timestamp())
    return jwt.encode(
        {
            "sub": sub,
            "iss": ISSUER,
            "aud": "authenticated",
            "iat": now_ts,
            "exp": now_ts + 3600,
        },
        private_key,
        algorithm=alg,
        headers={"kid": kid},
    )


def _prod_settings(**overrides: Any) -> Settings:
    data: dict[str, Any] = {
        "AUTH_MODE": "prod",
        "LLM_MODE": "fake",
        "SUPABASE_URL": SUPABASE_URL,
        "DB_SCHEMA": "relay_sanjeet",
        "_env_file": None,
    }
    data.update(overrides)
    return Settings(**data)


async def _seed_remediation_db(session: SqliteAsyncSession) -> None:
    session.conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS staff_organization_memberships (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            staff_role TEXT NOT NULL,
            organization_id TEXT NOT NULL,
            is_active INTEGER NOT NULL,
            granted_by TEXT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    await session.execute(
        sa.insert(clients_table).values(
            [
                {
                    "id": ORG_A,
                    "name": "Alpha Manufacturing Pvt Ltd",
                    "gstin": _gstin("29AABCA1429B1Z"),
                    "state_code": "29",
                    "business_type": "pvt_ltd",
                    "filing_frequency": "monthly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ORG_B,
                    "name": "Beta Exports LLP",
                    "gstin": _gstin("27AABCB9999B1Z"),
                    "state_code": "27",
                    "business_type": "llp",
                    "filing_frequency": "quarterly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    await session.execute(
        sa.insert(user_profiles_table).values(
            [
                {
                    "id": CLIENT_A,
                    "organization_id": ORG_A,
                    "role": "client",
                    "display_name": "Client A",
                    "email": "client_a@relay.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REVIEWER_A,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Reviewer A",
                    "email": "rev_a@relay.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REVIEWER_B,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Reviewer B",
                    "email": "rev_b@relay.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REVIEWER_ZERO,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Reviewer Zero",
                    "email": "rev_zero@relay.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REVIEWER_INACTIVE,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Reviewer Inactive",
                    "email": "rev_inactive@relay.in",
                    "is_active": False,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REVIEWER_REVOKED,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Reviewer Revoked",
                    "email": "rev_revoked@relay.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ADMIN_A,
                    "organization_id": None,
                    "role": "admin",
                    "display_name": "Admin A",
                    "email": "admin_a@relay.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ADMIN_A2,
                    "organization_id": None,
                    "role": "admin",
                    "display_name": "Admin A2",
                    "email": "admin_a2@relay.in",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    await session.execute(
        sa.insert(staff_organization_memberships_table).values(
            [
                {
                    "id": uuid4(),
                    "user_id": REVIEWER_A,
                    "staff_role": "reviewer",
                    "organization_id": ORG_A,
                    "is_active": True,
                    "granted_by": ADMIN_A,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": uuid4(),
                    "user_id": REVIEWER_B,
                    "staff_role": "reviewer",
                    "organization_id": ORG_B,
                    "is_active": True,
                    "granted_by": ADMIN_A,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": uuid4(),
                    "user_id": REVIEWER_INACTIVE,
                    "staff_role": "reviewer",
                    "organization_id": ORG_A,
                    "is_active": True,
                    "granted_by": ADMIN_A,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": uuid4(),
                    "user_id": REVIEWER_REVOKED,
                    "staff_role": "reviewer",
                    "organization_id": ORG_A,
                    "is_active": False,
                    "granted_by": ADMIN_A,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": uuid4(),
                    "user_id": ADMIN_A,
                    "staff_role": "admin",
                    "organization_id": ORG_A,
                    "is_active": True,
                    "granted_by": None,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": uuid4(),
                    "user_id": ADMIN_A2,
                    "staff_role": "admin",
                    "organization_id": ORG_A,
                    "is_active": True,
                    "granted_by": ADMIN_A,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    await session.commit()


class _SharedSessionDbManager(DatabaseManager):
    """In-memory DB manager stub enabling follow=True SSE polling against SqliteAsyncSession."""

    def __init__(self, shared_session: SqliteAsyncSession) -> None:
        super().__init__()
        self._session = shared_session
        self.session_factory = object()  # type: ignore[assignment]

    @asynccontextmanager
    async def session(self) -> AsyncIterator[SqliteAsyncSession]:  # type: ignore[override]
        yield self._session


def _build_prod_client(
    session: SqliteAsyncSession,
    *,
    jwks_keys: list[dict[str, Any]],
    settings: Settings | None = None,
    use_shared_db_manager: bool = False,
) -> TestClient:
    cfg = settings or _prod_settings()
    clear_jwks_cache()

    async def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"keys": jwks_keys})

    get_jwks_cache().set_transport(httpx.MockTransport(_handler))
    app = create_app(settings=cfg)
    app.dependency_overrides[get_settings] = lambda: cfg

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    if use_shared_db_manager:
        app.state.db = _SharedSessionDbManager(session)
    return TestClient(app)


# ---------------------------------------------------------------------------
# Finding 1: Review Reassignment Target Staff Membership Enforcement
# ---------------------------------------------------------------------------


async def test_finding1_reassign_review_enforces_target_org_membership_in_prod() -> None:
    session = _TaxSqliteSession(load_phase4=True, load_runtime=True)
    priv_1, jwk_1 = _generate_ec_keypair("kid-reass-1")
    try:
        await _seed_remediation_db(session)
        task_out, _ = await create_or_get_task(
            session,
            organization_id=ORG_A,
            created_by=CLIENT_A,
            actor_role=Role.client,
            payload=TaskCreate(
                type=TaskType.monthly_close,
                period="2026-10",
                idempotency_key="reass-task-1",
            ),
        )
        review_row, _ = await create_or_get_review_item(
            session,
            organization_id=ORG_A,
            task_id=task_out.id,
            action_type="bookkeeping.post_invoice",
            entity_type="accounting_invoice",
            entity_id=uuid4(),
            kind="journal_posting_approval",
            summary="Verify invoice GST posting",
            evidence={"source": "test"},
            suggested_action="approve",
            proposed_payload={"amount": "12500.00"},
            review_category=ReviewCategory.journal_posting_approval,
            required_permission="reviewer",
        )
        await session.commit()

        http = _build_prod_client(session, jwks_keys=[jwk_1])
        admin_tok = _sign_jwt(priv_1, kid="kid-reass-1", sub=str(ADMIN_A))
        headers = {
            "Authorization": f"Bearer {admin_tok}",
            "X-Organization-Id": str(ORG_A),
        }

        # 1. Wrong org (REVIEWER_B only in ORG_B) -> 403
        r_wrong_org = http.post(
            f"/api/v1/reviews/{review_row['id']}/reassign",
            headers=headers,
            json={"assignee_user_id": str(REVIEWER_B), "reason": "Try wrong org"},
        )
        assert r_wrong_org.status_code == 403

        # 2. Zero memberships (REVIEWER_ZERO) -> 403
        r_zero = http.post(
            f"/api/v1/reviews/{review_row['id']}/reassign",
            headers=headers,
            json={"assignee_user_id": str(REVIEWER_ZERO), "reason": "Try zero memberships"},
        )
        assert r_zero.status_code == 403

        # 3. Inactive assignee profile -> 400
        r_inactive = http.post(
            f"/api/v1/reviews/{review_row['id']}/reassign",
            headers=headers,
            json={"assignee_user_id": str(REVIEWER_INACTIVE), "reason": "Try inactive"},
        )
        assert r_inactive.status_code == 400

        # 4. Revoked membership in ORG_A -> 403
        r_revoked = http.post(
            f"/api/v1/reviews/{review_row['id']}/reassign",
            headers=headers,
            json={"assignee_user_id": str(REVIEWER_REVOKED), "reason": "Try revoked"},
        )
        assert r_revoked.status_code == 403

        # 5. Matching active reviewer membership in ORG_A -> 200
        r_ok_rev = http.post(
            f"/api/v1/reviews/{review_row['id']}/reassign",
            headers=headers,
            json={"assignee_user_id": str(REVIEWER_A), "reason": "Authorized Org A reviewer"},
        )
        assert r_ok_rev.status_code == 200
        assert r_ok_rev.json()["assigned_reviewer_id"] == str(REVIEWER_A)

        # 6. Matching active admin membership in ORG_A -> 200
        r_ok_admin = http.post(
            f"/api/v1/reviews/{review_row['id']}/reassign",
            headers=headers,
            json={"assignee_user_id": str(ADMIN_A2), "reason": "Authorized Org A co-admin"},
        )
        assert r_ok_admin.status_code == 200
        assert r_ok_admin.json()["assigned_reviewer_id"] == str(ADMIN_A2)

        # 7. Role mismatch (admin membership for user whose profile role is reviewer) -> 403
        async with session.begin():
            await session.execute(
                sa.update(staff_organization_memberships_table)
                .where(
                    staff_organization_memberships_table.c.user_id == REVIEWER_A,
                    staff_organization_memberships_table.c.organization_id == ORG_A,
                )
                .values(staff_role="admin")
            )
        with pytest.raises(ForbiddenError):
            async with session.begin():
                await reassign_review_item(
                    session,
                    organization_id=ORG_A,
                    review_id=review_row["id"],
                    admin_user_id=ADMIN_A,
                    actor_role="admin",
                    assignee_user_id=REVIEWER_A,
                    reason="Role drift should fail",
                    enforce_org_membership=True,
                )
    finally:
        clear_jwks_cache()
        await session.close()


# ---------------------------------------------------------------------------
# Finding 2: JWKS Cache Ambiguity, JWK Validation & Cooldown Hardening
# ---------------------------------------------------------------------------


async def test_finding2_jwks_rejects_duplicate_kid_invalid_keys_and_bounds_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    priv_a, jwk_a = _generate_ec_keypair("kid-dup")
    priv_b, jwk_b = _generate_ec_keypair("kid-dup")
    priv_good, jwk_good = _generate_ec_keypair("kid-good")
    _, jwk_p384 = _generate_ec_keypair("kid-p384", curve=ec.SECP384R1(), alg="ES256")
    _, jwk_bad_alg = _generate_ec_keypair("kid-bad-alg", alg="HS256")
    _, jwk_bad_use = _generate_ec_keypair("kid-bad-use", use="enc")
    _, jwk_bad_ops = _generate_ec_keypair("kid-bad-ops")
    jwk_bad_ops["key_ops"] = ["encrypt"]
    _, jwk_bad_coords = _generate_ec_keypair("kid-bad-coords")
    jwk_bad_coords["x"] = ""

    oct_jwk = {"kty": "oct", "kid": "kid-oct", "k": "c2VjcmV0"}
    rsa_jwk = {"kty": "RSA", "kid": "kid-rsa", "n": "AQAB", "e": "AQAB"}

    fake_now = 1000.0
    monkeypatch.setattr("backend.auth.dependencies.time.monotonic", lambda: fake_now)

    fetch_count = 0
    outage = False
    active_keys: list[dict[str, Any]] = [
        jwk_a,
        jwk_b,  # ambiguous duplicate kid!
        jwk_good,
        jwk_p384,
        jwk_bad_alg,
        jwk_bad_use,
        jwk_bad_ops,
        jwk_bad_coords,
        oct_jwk,
        rsa_jwk,
    ]

    async def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal fetch_count
        fetch_count += 1
        if outage:
            return httpx.Response(503, json={"error": "unavailable"})
        return httpx.Response(200, json={"keys": active_keys})

    cache = SupabaseJWKSCache(
        ttl_seconds=300.0,
        miss_refresh_cooldown_seconds=15.0,
        transport=httpx.MockTransport(_handler),
    )

    # Unique valid ES256 P-256 key works cleanly.
    resolved = await cache.get_signing_key(JWKS_URL, "kid-good")
    assert resolved.key_id == "kid-good"
    assert fetch_count == 1
    assert _sign_jwt(priv_good, kid="kid-good", sub=str(CLIENT_A))

    # Duplicate kid-dup MUST fail closed rather than picking jwk_b (or jwk_a).
    with pytest.raises(UnauthorizedError):
        await cache.get_signing_key(JWKS_URL, "kid-dup")
    assert fetch_count == 1  # already flagged duplicate on initial fetch; zero extra fetch!
    assert _sign_jwt(priv_a, kid="kid-dup", sub=str(CLIENT_A))
    assert _sign_jwt(priv_b, kid="kid-dup", sub=str(CLIENT_A))

    # Invalid / unsupported keys rejected and first miss consumes ONE cooldown refresh.
    with pytest.raises(UnauthorizedError):
        await cache.get_signing_key(JWKS_URL, "kid-p384")
    assert fetch_count == 2

    # Subsequent invalid keys & random unknown kids inside cooldown hit ZERO HTTP fetches!
    for bad_kid in (
        "kid-bad-alg",
        "kid-bad-use",
        "kid-bad-ops",
        "kid-bad-coords",
        "kid-oct",
        "kid-rsa",
        "unknown-1",
        "unknown-2",
        "unknown-3",
    ):
        with pytest.raises(UnauthorizedError):
            await cache.get_signing_key(JWKS_URL, bad_kid)
    assert fetch_count == 2

    # Advance past cooldown, fire 20 concurrent unknown kids -> coalesced into EXACTLY 1 HTTP fetch.
    fake_now += 20.0
    concurrent_results = await asyncio.gather(
        *(cache.get_signing_key(JWKS_URL, f"storm-{i}") for i in range(20)),
        return_exceptions=True,
    )
    assert all(isinstance(exc, UnauthorizedError) for exc in concurrent_results)
    assert fetch_count == 3

    # Legitimate key rotation succeeds cleanly once cooldown elapses.
    priv_rot, jwk_rot = _generate_ec_keypair("kid-rotated")
    active_keys = [jwk_good, jwk_rot]
    with pytest.raises(UnauthorizedError):
        await cache.get_signing_key(JWKS_URL, "kid-rotated")
    assert fetch_count == 3  # blocked inside cooldown window

    fake_now += 16.0
    rot_key = await cache.get_signing_key(JWKS_URL, "kid-rotated")
    assert rot_key.key_id == "kid-rotated"
    assert fetch_count == 4
    assert priv_rot

    # Outage on cold cache fails closed with 503 ServiceUnavailableError.
    cache.clear()
    outage = True
    with pytest.raises(ServiceUnavailableError):
        await cache.get_signing_key(JWKS_URL, "kid-good")


# ---------------------------------------------------------------------------
# Finding 3A: Write-Tx Revocation Revalidation (TOCTOU Closure)
# ---------------------------------------------------------------------------


async def test_finding3a_revocation_before_write_tx_blocks_review_bookkeeping_task_and_tax(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validate SQLite transaction-boundary revocation closure across all sensitive mutations.

    Limitation: SQLite executes serialized async transactions in-memory and does not simulate
    concurrent PostgreSQL READ COMMITTED `FOR SHARE` row locks waiting behind an uncommitted
    `UPDATE staff_organization_memberships`. PostgreSQL lock ordering is guaranteed by locking
    `(user_profiles, staff_organization_memberships) FOR SHARE` prior to domain row locks.
    """
    session = _TaxSqliteSession(load_phase4=True, load_runtime=True)
    priv_1, jwk_1 = _generate_ec_keypair("kid-toctou")
    try:
        await _seed_remediation_db(session)
        task_out, _ = await create_or_get_task(
            session,
            organization_id=ORG_A,
            created_by=CLIENT_A,
            actor_role=Role.client,
            payload=TaskCreate(
                type=TaskType.monthly_close,
                period="2026-10",
                idempotency_key="toctou-task-1",
            ),
        )
        review_row, _ = await create_or_get_review_item(
            session,
            organization_id=ORG_A,
            task_id=task_out.id,
            action_type="bookkeeping.post_invoice",
            entity_type="accounting_invoice",
            entity_id=uuid4(),
            kind="journal_posting_approval",
            summary="Review approval TOCTOU",
            evidence={"source": "test"},
            suggested_action="approve",
            proposed_payload={"amount": "1500.00"},
            review_category=ReviewCategory.journal_posting_approval,
            required_permission="reviewer",
        )
        await session.commit()

        http = _build_prod_client(session, jwks_keys=[jwk_1])
        rev_tok = _sign_jwt(priv_1, kid="kid-toctou", sub=str(REVIEWER_A))
        headers = {"Authorization": f"Bearer {rev_tok}", "X-Organization-Id": str(ORG_A)}

        # 1. Review claim TOCTOU: initial resolve succeeds, then membership revoked before tx2!
        orig_expire = reviews_routes.expire_overdue_reviews

        async def _revoke_after_expiry(s: SqliteAsyncSession, **kwargs: Any) -> Any:
            res = await orig_expire(s, **kwargs)
            await s.execute(
                sa.update(staff_organization_memberships_table)
                .where(
                    staff_organization_memberships_table.c.user_id == REVIEWER_A,
                    staff_organization_memberships_table.c.organization_id == ORG_A,
                )
                .values(is_active=False)
            )
            return res

        monkeypatch.setattr(reviews_routes, "expire_overdue_reviews", _revoke_after_expiry)
        claim_resp = http.post(f"/api/v1/reviews/{review_row['id']}/claim", headers=headers)
        assert claim_resp.status_code == 403
        # Verify review was NOT claimed or mutated.
        monkeypatch.setattr(reviews_routes, "expire_overdue_reviews", orig_expire)
        admin_tok = _sign_jwt(priv_1, kid="kid-toctou", sub=str(ADMIN_A))
        review_state = http.get(
            f"/api/v1/reviews/{review_row['id']}/detail",
            headers={"Authorization": f"Bearer {admin_tok}", "X-Organization-Id": str(ORG_A)},
        )
        assert review_state.status_code == 200
        review_body = review_state.json()["review"]
        assert review_body["status"] == "pending"
        assert review_body["assigned_reviewer_id"] is None
        assert review_body["claimed_by"] is None

        # Restore REVIEWER_A membership and test 2: Task cancel TOCTOU before write tx
        async with session.begin():
            await session.execute(
                sa.update(staff_organization_memberships_table)
                .where(
                    staff_organization_memberships_table.c.user_id == REVIEWER_A,
                    staff_organization_memberships_table.c.organization_id == ORG_A,
                )
                .values(is_active=True)
            )

        orig_task_resolve = tasks_routes.resolve_scoped_organization_id

        async def _revoke_after_task_precheck(s: Any, **kwargs: Any) -> Any:
            org_val = await orig_task_resolve(s, **kwargs)
            if kwargs.get("action") == "cancel task":
                await s.execute(
                    sa.update(staff_organization_memberships_table)
                    .where(
                        staff_organization_memberships_table.c.user_id == REVIEWER_A,
                        staff_organization_memberships_table.c.organization_id == ORG_A,
                    )
                    .values(is_active=False)
                )
                await s.commit()
            return org_val

        monkeypatch.setattr(
            tasks_routes, "resolve_scoped_organization_id", _revoke_after_task_precheck
        )
        cancel_resp = http.post(f"/api/v1/tasks/{task_out.id}/cancel", headers=headers)
        assert cancel_resp.status_code == 403
        monkeypatch.setattr(tasks_routes, "resolve_scoped_organization_id", orig_task_resolve)

        # 3. Bookkeeping `_verified_tx` catches revocation after get_current_user.
        orig_bk_resolve = bookkeeping_routes.resolve_scoped_organization_id

        async def _revoke_at_bk_tx_start(s: Any, **kwargs: Any) -> Any:
            if kwargs.get("action") == "seed default chart of accounts":
                await s.execute(
                    sa.update(staff_organization_memberships_table)
                    .where(
                        staff_organization_memberships_table.c.user_id == REVIEWER_A,
                        staff_organization_memberships_table.c.organization_id == ORG_A,
                    )
                    .values(is_active=False)
                )
            return await orig_bk_resolve(s, **kwargs)

        monkeypatch.setattr(
            bookkeeping_routes, "resolve_scoped_organization_id", _revoke_at_bk_tx_start
        )
        coa_resp = http.post("/api/v1/bookkeeping/accounts/seed-default", headers=headers)
        assert coa_resp.status_code == 403
        monkeypatch.setattr(bookkeeping_routes, "resolve_scoped_organization_id", orig_bk_resolve)

        # Deactivate profile directly -> `_verified_tx` blocks inside tx with 403.
        async with session.begin():
            await session.execute(
                sa.update(staff_organization_memberships_table)
                .where(
                    staff_organization_memberships_table.c.user_id == REVIEWER_A,
                    staff_organization_memberships_table.c.organization_id == ORG_A,
                )
                .values(is_active=True)
            )
        # Deactivate user profile -> _verified_tx blocks immediately with 403:
        async with session.begin():
            await session.execute(
                sa.update(user_profiles_table)
                .where(user_profiles_table.c.id == REVIEWER_A)
                .values(is_active=False)
            )
        assert (
            http.post("/api/v1/bookkeeping/accounts/seed-default", headers=headers).status_code
            == 403
        )
        async with session.begin():
            await session.execute(
                sa.update(user_profiles_table)
                .where(user_profiles_table.c.id == REVIEWER_A)
                .values(is_active=True)
            )

        # 4. Tax GST submit & poll TOCTOU between route precheck and tx.
        async with session.begin():
            draft = await prepare_gstr1_return(
                session,
                organization_id=ORG_A,
                period="2026-10",
                actor_user_id=REVIEWER_A,
                actor_role="reviewer",
            )

        orig_tax_resolve = tax_routes._resolve_tax_org_and_actor

        async def _revoke_after_tax_precheck(*args: Any, **kwargs: Any) -> UUID:
            org_val = await orig_tax_resolve(*args, **kwargs)
            s = args[0]
            await s.execute(
                sa.update(staff_organization_memberships_table)
                .where(
                    staff_organization_memberships_table.c.user_id == REVIEWER_A,
                    staff_organization_memberships_table.c.organization_id == ORG_A,
                )
                .values(is_active=False)
            )
            return org_val

        monkeypatch.setattr(tax_routes, "_resolve_tax_org_and_actor", _revoke_after_tax_precheck)
        submit_resp = http.post(
            f"/api/v1/tax/gst/returns/{draft.id}/submit",
            headers=headers,
            json={"idempotency_key": "tax-toctou-1"},
        )
        assert submit_resp.status_code == 403
        assert (
            await list_filing_attempts_for_draft(session, organization_id=ORG_A, draft_id=draft.id)
            == []
        )

        # Direct poll_gst_filing_status in prod mode with revoked membership fails closed too.
        with pytest.raises(ForbiddenError):
            await poll_gst_filing_status(
                session,
                organization_id=ORG_A,
                attempt_id=uuid4(),
                actor_user_id=REVIEWER_A,
                actor_role="reviewer",
                auth_mode="prod",
            )
    finally:
        clear_jwks_cache()
        await session.close()


# ---------------------------------------------------------------------------
# Finding 3B: Live SSE follow=True Revocation & Last-Event-ID Preservation
# ---------------------------------------------------------------------------


async def test_finding3b_sse_follow_terminates_on_revocation_and_preserves_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _TaxSqliteSession(load_phase4=True, load_runtime=True)
    priv_1, jwk_1 = _generate_ec_keypair("kid-sse-1")
    monkeypatch.setattr(tasks_routes, "DEFAULT_SSE_POLL_INTERVAL_SECONDS", 0.01)

    try:
        await _seed_remediation_db(session)
        task_out, _ = await create_or_get_task(
            session,
            organization_id=ORG_A,
            created_by=CLIENT_A,
            actor_role=Role.client,
            payload=TaskCreate(
                type=TaskType.monthly_close,
                period="2026-10",
                idempotency_key="sse-follow-task",
            ),
        )
        await record_task_event(
            session,
            task_id=task_out.id,
            organization_id=ORG_A,
            event_type=EventType.task_status,
            event_subtype="created",
            data={"message": "Event 1 created"},
        )
        await session.commit()

        http = _build_prod_client(session, jwks_keys=[jwk_1], use_shared_db_manager=True)
        rev_tok = _sign_jwt(priv_1, kid="kid-sse-1", sub=str(REVIEWER_A))
        headers = {"Authorization": f"Bearer {rev_tok}", "X-Organization-Id": str(ORG_A)}

        # Case 1: Staff membership revoked right on first poll cycle -> Event 2 NOT leaked!
        async def _append_event_and_revoke_staff() -> None:
            async with session.begin():
                await record_task_event(
                    session,
                    task_id=task_out.id,
                    organization_id=ORG_A,
                    event_type=EventType.agent_started,
                    event_subtype="step",
                    data={"message": "SECRET EVENT 2 POST-REVOCATION"},
                )
                await session.execute(
                    sa.update(staff_organization_memberships_table)
                    .where(
                        staff_organization_memberships_table.c.user_id == REVIEWER_A,
                        staff_organization_memberships_table.c.organization_id == ORG_A,
                    )
                    .values(is_active=False)
                )

        real_sleep = asyncio.sleep
        revoked_once = False

        async def _sleep_hook_staff(delay: float) -> None:
            nonlocal revoked_once
            await real_sleep(delay)
            if not revoked_once:
                revoked_once = True
                await _append_event_and_revoke_staff()

        monkeypatch.setattr(tasks_routes.asyncio, "sleep", _sleep_hook_staff)
        sse_revoked = http.get(
            f"/api/v1/tasks/{task_out.id}/events?follow=true&max_follow_seconds=1.0",
            headers=headers,
        )
        assert sse_revoked.status_code == 200
        assert revoked_once is True
        assert "Event 1 created" in sse_revoked.text
        assert "SECRET EVENT 2 POST-REVOCATION" not in sse_revoked.text

        # Case 2: Client user deactivated mid-stream -> Event 3 NOT leaked!
        cli_tok = _sign_jwt(priv_1, kid="kid-sse-1", sub=str(CLIENT_A))
        cli_revoked = False

        async def _sleep_hook_client(delay: float) -> None:
            nonlocal cli_revoked
            await real_sleep(delay)
            if not cli_revoked:
                cli_revoked = True
                async with session.begin():
                    await record_task_event(
                        session,
                        task_id=task_out.id,
                        organization_id=ORG_A,
                        event_type=EventType.agent_completed,
                        event_subtype="step",
                        data={"message": "SECRET EVENT 3 CLIENT-REVOKED"},
                    )
                    await session.execute(
                        sa.update(user_profiles_table)
                        .where(user_profiles_table.c.id == CLIENT_A)
                        .values(is_active=False)
                    )

        monkeypatch.setattr(tasks_routes.asyncio, "sleep", _sleep_hook_client)
        sse_client = http.get(
            f"/api/v1/tasks/{task_out.id}/events?follow=true&max_follow_seconds=1.0",
            headers={"Authorization": f"Bearer {cli_tok}"},
        )
        assert sse_client.status_code == 200
        assert cli_revoked is True
        assert "SECRET EVENT 2 POST-REVOCATION" in sse_client.text
        assert "SECRET EVENT 3 CLIENT-REVOKED" not in sse_client.text

        # Case 3: Authorized staff (ADMIN_A) receives follow events cleanly AND Last-Event-ID works.
        monkeypatch.setattr(tasks_routes.asyncio, "sleep", real_sleep)
        admin_tok = _sign_jwt(priv_1, kid="kid-sse-1", sub=str(ADMIN_A))
        admin_headers = {"Authorization": f"Bearer {admin_tok}", "X-Organization-Id": str(ORG_A)}
        admin_completed = False

        async def _sleep_hook_admin(delay: float) -> None:
            nonlocal admin_completed
            await real_sleep(delay)
            if not admin_completed:
                admin_completed = True
                async with session.begin():
                    await record_task_event(
                        session,
                        task_id=task_out.id,
                        organization_id=ORG_A,
                        event_type=EventType.output_ready,
                        event_subtype="completed",
                        data={"message": "Event 4 final completed"},
                    )
                    from backend.db.runtime.tables import tasks_table

                    await session.execute(
                        sa.update(tasks_table)
                        .where(tasks_table.c.id == task_out.id)
                        .values(status=TaskStatus.completed.value)
                    )

        monkeypatch.setattr(tasks_routes.asyncio, "sleep", _sleep_hook_admin)
        sse_ok = http.get(
            f"/api/v1/tasks/{task_out.id}/events?follow=true&max_follow_seconds=1.0",
            headers=admin_headers,
        )
        assert sse_ok.status_code == 200
        assert admin_completed is True
        assert "Event 1 created" in sse_ok.text
        assert "Event 4 final completed" in sse_ok.text

        ids = [
            int(line.split(":", 1)[1].strip())
            for line in sse_ok.text.splitlines()
            if line.startswith("id:")
        ]
        assert len(ids) >= 4
        replay = http.get(
            f"/api/v1/tasks/{task_out.id}/events",
            headers={**admin_headers, "Last-Event-ID": str(ids[1])},
        )
        assert replay.status_code == 200
        replay_ids = [
            int(line.split(":", 1)[1].strip())
            for line in replay.text.splitlines()
            if line.startswith("id:")
        ]
        assert replay_ids == ids[2:]
    finally:
        clear_jwks_cache()
        await session.close()
