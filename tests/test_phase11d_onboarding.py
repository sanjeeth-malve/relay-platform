"""Phase 11D offline unit, API security, atomic rollback, draft/recovery & concurrency tests."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from backend.auth.dependencies import clear_jwks_cache, get_auth_user_verifier, get_jwks_cache
from backend.core.config import Settings, get_settings
from backend.db.session import get_db_session
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.rules.gst.onboarding_rules import (
    current_indian_financial_year,
    mask_pan,
    normalize_and_validate_pan,
    normalize_mobile_number,
    normalize_pin_code,
    validate_financial_year_code,
    validate_onboarding_gst_rules,
)
from scripts.migrate import (
    DEFAULT_MIGRATIONS_DIR,
    apply_migrations_on_connection,
    discover_migrations,
    validate_migration_filename,
)
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite

EXPECTED_MIGRATION_14 = "20261204100000_sanjeet_self_service_business_onboarding.sql"
SUPABASE_URL = "https://relay-phase11d-test.supabase.co"
ISSUER = f"{SUPABASE_URL}/auth/v1"


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _generate_ec_keypair(
    kid: str = "kid-p11d",
) -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    pub = jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    pub["kid"] = kid
    pub["use"] = "sig"
    pub["alg"] = "ES256"
    return private_key, pub


def _sign_es256(
    private_key: ec.EllipticCurvePrivateKey,
    *,
    sub: UUID,
    email: str = "owner@newbiz.in",
    email_verified: bool = True,
    extra_claims: dict[str, Any] | None = None,
) -> str:
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "sub": str(sub),
        "iss": ISSUER,
        "aud": "authenticated",
        "email": email,
        "email_verified": email_verified,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
        "user_metadata": {
            "full_name": "Ananya Deshmukh",
            "email_verified": email_verified,
        },
        "app_metadata": {"provider": "google"},
    }
    if extra_claims:
        claims.update(extra_claims)
    return jwt.encode(claims, private_key, algorithm="ES256", headers={"kid": "kid-p11d"})


def _migration_14_sql() -> str:
    return (DEFAULT_MIGRATIONS_DIR / EXPECTED_MIGRATION_14).read_text(encoding="utf-8")


def _new_onboarding_sqlite_session() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    ddl = _convert_ddl_for_sqlite(_migration_14_sql())
    session.conn.executescript(ddl)
    return session


def _valid_submit_payload(
    *,
    idempotency_key: str = "sub-idem-11111111",
    gst_registered: bool = True,
    gstin: str | None = None,
    pan: str | None = "AABCS1429B",
    email: str | None = "owner@newbiz.in",
) -> dict[str, Any]:
    effective_gstin = (
        gstin if gstin is not None else (_gstin("29AABCS1429B1Z") if gst_registered else None)
    )
    return {
        "idempotency_key": idempotency_key,
        "owner_full_name": "Ananya Deshmukh",
        "owner_email": email,
        "owner_mobile": "9876543210",
        "owner_designation": "Founder & Proprietor",
        "owner_alt_contact": "9876500001",
        "business_display_name": "Kaveri Retail Enterprises",
        "legal_business_name": None if not gst_registered else "Kaveri Retail Enterprises Pvt Ltd",
        "business_type": "retail_shop",
        "industry_category": "Consumer Electronics",
        "business_constitution": "sole_proprietorship" if not gst_registered else "private_limited",
        "business_description": "Retail electronics & accessories.",
        "gst_registered": gst_registered,
        "gstin": effective_gstin,
        "gst_state_code": "29",
        "composition_scheme": False,
        "pan": pan,
        "principal_address": {
            "line1": "42 MG Road",
            "line2": "Suite 3",
            "city": "Bengaluru",
            "state": "Karnataka",
            "state_code": "29",
            "pin_code": "560001",
            "country": "IN",
        },
        "billing_same_as_principal": True,
        "billing_address": None,
        "financial_year": current_indian_financial_year(),
        "accounting_basis": "accrual",
        "base_currency": "INR",
        "filing_frequency": "monthly" if gst_registered else "none",
        "accuracy_confirmed": True,
        "terms_accepted": True,
        "privacy_acknowledged": True,
        "consent_version": "2026-12-v1",
    }


def _make_prod_test_app(
    session: SqliteAsyncSession,
    pub_jwk: dict[str, Any],
) -> TestClient:
    jwks_body = json.dumps({"keys": [pub_jwk]})

    def _mock_auth(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/auth/v1/user"):
            token = request.headers.get("authorization", "").split(" ", 1)[-1]
            claims = jwt.decode(token, options={"verify_signature": False})
            verified = claims.get("email_verified") is not False
            return httpx.Response(
                200,
                json={
                    "id": claims["sub"],
                    "email": claims.get("email"),
                    "email_confirmed_at": "2026-12-05T00:00:00Z" if verified else None,
                },
            )
        return httpx.Response(200, content=jwks_body, headers={"Content-Type": "application/json"})

    transport = httpx.MockTransport(_mock_auth)
    clear_jwks_cache()
    get_jwks_cache().set_transport(transport)
    get_auth_user_verifier().set_transport(transport)

    settings = Settings(
        AUTH_MODE="prod",
        LLM_MODE="fake",
        SUPABASE_URL=SUPABASE_URL,
        DB_SCHEMA="relay_sanjeet",
        _env_file=None,
    )
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def _db_override():
        yield session

    app.dependency_overrides[get_db_session] = _db_override
    return TestClient(app)


class _IncrementalFakeConn:
    def __init__(self, *, initially_applied: set[str]) -> None:
        self._applied = set(initially_applied)
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, query: str, *args: Any) -> str:
        self.executed.append((query, args))
        return "OK"

    async def fetch(self, query: str, *args: Any) -> list[dict[str, str]]:
        self.executed.append((query, args))
        return [{"filename": name} for name in sorted(self._applied)]

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any]:
        self.executed.append((query, args))
        return {"locked": True}

    def transaction(self) -> Any:
        conn = self

        class _Tx:
            async def __aenter__(self) -> _IncrementalFakeConn:
                return conn

            async def __aexit__(self, *_exc: object) -> None:
                pass

        return _Tx()


def test_migration_14_static_ddl_and_governance_invariants() -> None:
    validate_migration_filename(EXPECTED_MIGRATION_14)
    discovered = [p.name for p in discover_migrations(DEFAULT_MIGRATIONS_DIR)]
    assert EXPECTED_MIGRATION_14 in discovered
    assert discovered.index(EXPECTED_MIGRATION_14) >= 13

    sql = _migration_14_sql()
    upper = sql.upper()
    for forbidden in (
        "CREATE SCHEMA",
        "DROP TABLE",
        "DROP SCHEMA",
        "GEN_RANDOM_UUID()",
        "INSERT INTO",
        "CREATE TRIGGER",
        "RELAY_SANJEET.",
        "PUBLIC.",
        "RELAY_TEST_INTEGRATION.",
    ):
        assert forbidden not in upper, f"Forbidden construct '{forbidden}' in Migration 14"

    created = re.findall(r"CREATE TABLE\s+([a-z_]+)\s*\(", sql, flags=re.IGNORECASE)
    assert created == ["business_registrations"]
    for snippet in (
        "ADD COLUMN owner_user_id UUID NULL",
        "uq_clients_owner_user_id",
        "CONSTRAINT uq_business_registrations_user UNIQUE (user_id)",
        "CONSTRAINT uq_business_registrations_org UNIQUE (organization_id)",
        "pan_masked TEXT NULL",
        "pan_sha256 TEXT NULL",
    ):
        assert snippet in sql


async def test_migration_14_incremental_runner_applies_cleanly() -> None:
    all_migrations = discover_migrations(DEFAULT_MIGRATIONS_DIR)
    all_files = [p.name for p in all_migrations]
    m14_index = all_files.index(EXPECTED_MIGRATION_14)
    prior = set(all_files[:m14_index])
    conn = _IncrementalFakeConn(initially_applied=prior)
    rc = await apply_migrations_on_connection(
        conn,
        schema="relay_sanjeet",
        migrations=all_migrations[: m14_index + 1],
        dry_run=False,
    )
    assert rc == 0
    inserts = [args for q, args in conn.executed if "INSERT INTO" in q]
    assert inserts == [(EXPECTED_MIGRATION_14,)]


def test_deterministic_indian_onboarding_validation_rules() -> None:
    assert normalize_mobile_number("9876543210") == "+919876543210"
    assert normalize_mobile_number("+91 98765-43210") == "+919876543210"
    with pytest.raises(ValueError):
        normalize_mobile_number("1234567890")

    assert normalize_pin_code("560001") == "560001"
    with pytest.raises(ValueError):
        normalize_pin_code("010001")

    pan = normalize_and_validate_pan(" aabcs1429b ")
    assert pan == "AABCS1429B"
    assert mask_pan(pan) == "AA******9B"

    assert validate_financial_year_code("2026-27") == "2026-27"
    with pytest.raises(ValueError):
        validate_financial_year_code("2026-28")

    # Non-GST business supported cleanly without GSTIN
    gstin, state, freq = validate_onboarding_gst_rules(
        gst_registered=False,
        gstin=None,
        gst_state_code=None,
        composition_scheme=False,
        filing_frequency=None,
        principal_state_code="27",
        pan=None,
    )
    assert (gstin, state, freq) == (None, "27", "none")

    # Invalid GSTIN checksum rejected
    with pytest.raises(ValueError, match="checksum"):
        validate_onboarding_gst_rules(
            gst_registered=True,
            gstin="29AABCS1429B1Z0",
            gst_state_code="29",
            composition_scheme=False,
            filing_frequency="monthly",
            principal_state_code="29",
        )


def test_full_self_service_gst_registration_provisions_org_profile_accounts_and_period() -> None:
    priv, pub_jwk = _generate_ec_keypair()
    user_id = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1")
    session = _new_onboarding_sqlite_session()
    try:
        http = _make_prod_test_app(session, pub_jwk)
        tok = _sign_es256(priv, sub=user_id, email="owner@newbiz.in", email_verified=True)
        headers = {"Authorization": f"Bearer {tok}"}

        # 1. Before registration: /auth/me still fails closed (403); /documents blocked (403)
        assert http.get("/api/v1/auth/me", headers=headers).status_code == 403
        assert http.get("/api/v1/documents", headers=headers).status_code == 403

        # 2. Onboarding status reports authenticated_unregistered
        st = http.get("/api/v1/onboarding/status", headers=headers)
        assert st.status_code == 200
        assert st.json()["lifecycle_state"] == "authenticated_unregistered"
        assert st.json()["verified_email"] == "owner@newbiz.in"
        assert st.json()["can_register"] is True

        # 3. Draft save & resume (step by step)
        draft_resp = http.put(
            "/api/v1/onboarding/draft",
            headers=headers,
            json={
                "owner_full_name": "Ananya Deshmukh",
                "owner_mobile": "9876543210",
                "business_display_name": "Kaveri Retail Enterprises",
            },
        )
        assert draft_resp.status_code == 200
        assert draft_resp.json()["lifecycle_state"] == "onboarding_in_progress"

        # Resuming status shows onboarding_in_progress with draft restored
        st2 = http.get("/api/v1/onboarding/status", headers=headers)
        assert st2.status_code == 200
        assert st2.json()["lifecycle_state"] == "onboarding_in_progress"
        assert st2.json()["registration"]["business_display_name"] == "Kaveri Retail Enterprises"

        # 4. Submit complete registration atomically
        submit_payload = _valid_submit_payload()
        sub_resp = http.post("/api/v1/onboarding/submit", headers=headers, json=submit_payload)
        assert sub_resp.status_code == 200, sub_resp.text
        body = sub_resp.json()
        assert body["lifecycle_state"] == "onboarding_completed"
        assert body["idempotent_replay"] is False
        org_id = body["organization_id"]
        assert body["client"]["name"] == "Kaveri Retail Enterprises"
        # Raw PAN must NEVER appear in response outside GSTIN; only masked PAN!
        assert body["registration"]["pan_masked"] == "AA******9B"
        assert "pan" not in body["registration"]
        assert "pan_hash" not in body["registration"]
        reg_no_gstin = {k: v for k, v in body["registration"].items() if k != "gstin"}
        assert "AABCS1429B" not in json.dumps(reg_no_gstin)

        # 5. Verify 1 client, 1 client user_profile, 17 COA accounts, 1 open period, 1 audit
        c_row = session.conn.execute(
            "SELECT owner_user_id, name, state_code FROM clients WHERE id = ?", (org_id,)
        ).fetchone()
        assert c_row is not None
        assert tuple(c_row) == (str(user_id), "Kaveri Retail Enterprises", "29")
        p_row = session.conn.execute(
            "SELECT role, organization_id, is_active FROM user_profiles WHERE id = ?",
            (str(user_id),),
        ).fetchone()
        assert p_row is not None
        assert tuple(p_row) == ("client", org_id, 1)
        acct_count = session.conn.execute(
            "SELECT count(*) FROM accounts WHERE organization_id = ?", (org_id,)
        ).fetchone()[0]
        assert acct_count == 17
        per_count = session.conn.execute(
            "SELECT count(*) FROM financial_periods WHERE organization_id = ? AND status = 'open'",
            (org_id,),
        ).fetchone()[0]
        assert per_count == 1
        audit_count = session.conn.execute(
            "SELECT count(*) FROM audit_events "
            "WHERE organization_id = ? AND event_type = 'onboarding.organization.provisioned'",
            (org_id,),
        ).fetchone()[0]
        assert audit_count == 1

        # 6. /auth/me now succeeds as active client owner of the new org!
        me = http.get("/api/v1/auth/me", headers=headers)
        assert me.status_code == 200
        assert me.json()["role"] == "client"
        assert me.json()["organization_id"] == org_id

        # 7. Idempotent retry with SAME key & payload returns same org (no second org)
        replay = http.post("/api/v1/onboarding/submit", headers=headers, json=submit_payload)
        assert replay.status_code == 200
        assert replay.json()["idempotent_replay"] is True
        assert replay.json()["organization_id"] == org_id

        # 8. Same idempotency key with DIFFERENT payload -> 409 IDEMPOTENCY_CONFLICT
        mutated_same_key = _valid_submit_payload()
        mutated_same_key["business_display_name"] = "Changed Name"
        conflict_idem = http.post(
            "/api/v1/onboarding/submit", headers=headers, json=mutated_same_key
        )
        assert conflict_idem.status_code == 409

        # 9. Second business attempt with NEW idempotency key -> blocked (1 account = 1 business)
        second_biz = _valid_submit_payload(
            idempotency_key="sub-idem-22222222",
            gst_registered=False,
            pan=None,
        )
        blocked_second = http.post("/api/v1/onboarding/submit", headers=headers, json=second_biz)
        assert blocked_second.status_code == 409
        assert (
            session.conn.execute(
                "SELECT count(*) FROM clients WHERE owner_user_id = ?", (str(user_id),)
            ).fetchone()[0]
            == 1
        )
    finally:
        clear_jwks_cache()
        session.conn.close()


def test_non_gst_business_registration_and_logo_upload_security() -> None:
    priv, pub_jwk = _generate_ec_keypair()
    user_id = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2")
    session = _new_onboarding_sqlite_session()
    try:
        http = _make_prod_test_app(session, pub_jwk)
        tok = _sign_es256(priv, sub=user_id, email="nongst@shop.in", email_verified=True)
        headers = {"Authorization": f"Bearer {tok}"}

        # Logo upload rejects SVG (XSS risk) & oversized files cleanly
        bad_svg = http.post(
            "/api/v1/onboarding/logo",
            headers=headers,
            files={"file": ("logo.svg", b"<svg onload='alert(1)'></svg>", "image/svg+xml")},
        )
        assert bad_svg.status_code == 415

        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        good_png = http.post(
            "/api/v1/onboarding/logo",
            headers=headers,
            files={"file": ("shop logo.png", png_bytes, "image/png")},
        )
        assert good_png.status_code == 200
        logo_key = good_png.json()["logo_storage_path"]
        assert logo_key.endswith(".png")

        payload = _valid_submit_payload(
            idempotency_key="nongst-idem-0001",
            gst_registered=False,
            gstin=None,
            pan=None,
            email="nongst@shop.in",
        )
        payload["logo_storage_path"] = logo_key
        resp = http.post("/api/v1/onboarding/submit", headers=headers, json=payload)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["client"]["gstin"] is None
        assert data["client"]["filing_frequency"] == "none"
    finally:
        clear_jwks_cache()
        session.conn.close()


def test_security_staff_blocking_cross_user_isolation_and_spoof_rejection() -> None:
    priv, pub_jwk = _generate_ec_keypair()
    staff_uid = UUID("11111111-1111-4111-8111-111111111112")
    user_a = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1")
    user_b = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2")
    session = _new_onboarding_sqlite_session()
    try:
        now = datetime.now(UTC).isoformat()
        session.conn.execute(
            "INSERT INTO user_profiles "
            "(id, organization_id, role, display_name, email, is_active, created_at, updated_at) "
            "VALUES (?, NULL, 'reviewer', 'Reviewer', 'rev@relay.in', 1, ?, ?)",
            (str(staff_uid), now, now),
        )
        session.conn.commit()
        http = _make_prod_test_app(session, pub_jwk)

        # Unauthenticated requests rejected
        assert http.get("/api/v1/onboarding/status").status_code == 401
        assert (
            http.post("/api/v1/onboarding/submit", json=_valid_submit_payload()).status_code == 401
        )

        # Staff cannot self-register a client business
        staff_tok = _sign_es256(priv, sub=staff_uid, email="rev@relay.in")
        st_staff = http.get(
            "/api/v1/onboarding/status", headers={"Authorization": f"Bearer {staff_tok}"}
        )
        assert st_staff.status_code == 200
        assert st_staff.json()["lifecycle_state"] == "inactive_or_blocked"
        assert st_staff.json()["can_register"] is False
        assert (
            http.put(
                "/api/v1/onboarding/draft",
                headers={"Authorization": f"Bearer {staff_tok}"},
                json={"owner_full_name": "Try"},
            ).status_code
            == 403
        )
        assert (
            http.post(
                "/api/v1/onboarding/submit",
                headers={"Authorization": f"Bearer {staff_tok}"},
                json=_valid_submit_payload(email="rev@relay.in"),
            ).status_code
            == 403
        )

        # User A creates a draft; User B cannot view User A's draft (gets 404)
        tok_a = _sign_es256(priv, sub=user_a, email="a@biz.in")
        tok_b = _sign_es256(priv, sub=user_b, email="b@biz.in")
        http.put(
            "/api/v1/onboarding/draft",
            headers={"Authorization": f"Bearer {tok_a}"},
            json={"business_display_name": "Alpha Private Biz"},
        )
        reg_b = http.get(
            "/api/v1/onboarding/registration", headers={"Authorization": f"Bearer {tok_b}"}
        )
        assert reg_b.status_code == 404

        # Caller-supplied user_id/role/organization_id rejected with 422
        spoof = _valid_submit_payload(email="b@biz.in")
        spoof["role"] = "admin"
        spoof["user_id"] = str(user_a)
        assert (
            http.post(
                "/api/v1/onboarding/submit",
                headers={"Authorization": f"Bearer {tok_b}"},
                json=spoof,
            ).status_code
            == 422
        )

        # Verified email cannot be substituted in submit
        mismatch_email = _valid_submit_payload(email="spoofed@other.in")
        assert (
            http.post(
                "/api/v1/onboarding/submit",
                headers={"Authorization": f"Bearer {tok_b}"},
                json=mismatch_email,
            ).status_code
            == 403
        )

        # Duplicate GSTIN across two users -> 409 without merging
        shared_gstin = _gstin("29AADCB2230M1Z")
        sub_a = _valid_submit_payload(
            idempotency_key="idem-a-111111", gstin=shared_gstin, pan="AADCB2230M", email="a@biz.in"
        )
        assert (
            http.post(
                "/api/v1/onboarding/submit",
                headers={"Authorization": f"Bearer {tok_a}"},
                json=sub_a,
            ).status_code
            == 200
        )
        sub_b = _valid_submit_payload(
            idempotency_key="idem-b-111111", gstin=shared_gstin, pan="AADCB2230M", email="b@biz.in"
        )
        dup_gstin_resp = http.post(
            "/api/v1/onboarding/submit", headers={"Authorization": f"Bearer {tok_b}"}, json=sub_b
        )
        assert dup_gstin_resp.status_code == 409
    finally:
        clear_jwks_cache()
        session.conn.close()


async def test_atomic_rollback_recovery_and_concurrent_submission_protection(monkeypatch) -> None:
    from backend.auth.dependencies import VerifiedJwtIdentity
    from backend.db.onboarding import (
        reconcile_onboarding_recovery,
        submit_business_registration,
    )
    from backend.schemas.onboarding import RegistrationSubmitRequest

    user_id = UUID("cccccccc-cccc-4ccc-8ccc-ccccccccccc1")
    identity = VerifiedJwtIdentity(user_id=user_id, email="rollback@biz.in", email_verified=True)
    req = RegistrationSubmitRequest(**_valid_submit_payload(email="rollback@biz.in"))

    # 1. Transaction rollback guarantees ZERO orphaned clients/profiles when COA init fails
    session = _new_onboarding_sqlite_session()
    try:

        async def _boom(*_args, **_kwargs):
            raise RuntimeError("Simulated mid-provisioning failure")

        monkeypatch.setattr("backend.db.onboarding.seed_default_chart_of_accounts", _boom)
        with pytest.raises(RuntimeError, match="Simulated mid-provisioning failure"):
            async with session.begin():
                await submit_business_registration(session, identity=identity, payload=req)

        assert (
            session.conn.execute(
                "SELECT count(*) FROM clients WHERE owner_user_id = ?", (str(user_id),)
            ).fetchone()[0]
            == 0
        )
        assert (
            session.conn.execute(
                "SELECT count(*) FROM user_profiles WHERE id = ?", (str(user_id),)
            ).fetchone()[0]
            == 0
        )
        assert (
            session.conn.execute(
                "SELECT count(*) FROM business_registrations WHERE user_id = ?", (str(user_id),)
            ).fetchone()[0]
            == 0
        )
    finally:
        session.conn.close()

    # 2. Interrupted 'submitting' draft recovers cleanly without creating duplicate organizations
    session2 = _new_onboarding_sqlite_session()
    try:
        now = datetime.now(UTC).isoformat()
        reg_id = str(uuid4())
        session2.conn.execute(
            "INSERT INTO business_registrations "
            "(id, user_id, organization_id, status, owner_full_name, owner_email, "
            "owner_email_verified, composition_scheme, billing_same_as_principal, "
            "base_currency, accuracy_confirmed, terms_accepted, privacy_acknowledged, "
            "created_at, updated_at) "
            "VALUES (?, ?, NULL, 'submitting', 'Ananya', 'rollback@biz.in', "
            "1, 0, 1, 'INR', 1, 1, 1, ?, ?)",
            (reg_id, str(user_id), now, now),
        )
        session2.conn.commit()
        async with session2.begin():
            rec = await reconcile_onboarding_recovery(session2, identity=identity)
        assert rec.recovered is True
        assert rec.lifecycle_state.value == "onboarding_in_progress"
    finally:
        session2.conn.close()

    # 3. Post-commit lost response / recovery reconciles to exact same completed organization
    session3 = _new_onboarding_sqlite_session()
    try:
        monkeypatch.undo()
        async with session3.begin():
            ok = await submit_business_registration(session3, identity=identity, payload=req)
        async with session3.begin():
            rec2 = await reconcile_onboarding_recovery(session3, identity=identity)
        assert rec2.lifecycle_state.value == "onboarding_completed"
        assert rec2.organization_id == ok.organization_id
    finally:
        session3.conn.close()

    # 4. Concurrent asyncio gather for same user yields strictly 1 client row
    session4 = _new_onboarding_sqlite_session()
    try:
        req_1 = RegistrationSubmitRequest(
            **_valid_submit_payload(idempotency_key="race-key-000001", email="rollback@biz.in")
        )
        req_2 = RegistrationSubmitRequest(
            **_valid_submit_payload(idempotency_key="race-key-000002", email="rollback@biz.in")
        )

        async def _submit_tx(r: RegistrationSubmitRequest):
            async with session4.begin():
                return await submit_business_registration(session4, identity=identity, payload=r)

        results = await asyncio.gather(_submit_tx(req_1), _submit_tx(req_2), return_exceptions=True)
        successes = [r for r in results if not isinstance(r, BaseException)]
        failures = [r for r in results if isinstance(r, BaseException)]
        assert len(successes) == 1
        assert len(failures) == 1
        assert (
            session4.conn.execute(
                "SELECT count(*) FROM clients WHERE owner_user_id = ?", (str(user_id),)
            ).fetchone()[0]
            == 1
        )
    finally:
        session4.conn.close()
