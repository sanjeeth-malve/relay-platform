"""Opt-in live PostgreSQL concurrency & uniqueness tests for Migration 14 (CR-013).

Runs ONLY when RELAY_TEST_POSTGRES_URL is configured and the authorized test schema
(`relay_test_integration`) already has Migration 14 applied. Never writes to `public`,
`relay_sanjeet`, or un-migrated live schemas.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import httpx
import jwt
import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.auth.dependencies import (
    VerifiedJwtIdentity,
    clear_jwks_cache,
    get_auth_user_verifier,
    get_db_session,
    get_jwks_cache,
    get_optional_db_session,
)
from backend.core.config import Settings, get_settings, quote_schema_ident, validate_db_schema
from backend.core.errors import ConflictError
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.onboarding import reconcile_onboarding_recovery, submit_business_registration
from backend.db.tenancy import list_authorized_organizations_for_staff, verify_staff_org_membership
from backend.main import create_app
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.rules.gst.onboarding_rules import current_indian_financial_year
from backend.schemas.onboarding import RegistrationSubmitRequest
from backend.schemas.shared.enums import Role

pytestmark = pytest.mark.asyncio


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _resolve_live_pg_with_migration14() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip(
            "Live PG onboarding concurrency suite skipped: set RELAY_TEST_POSTGRES_URL "
            "with Migration 14 applied on relay_test_integration to enable."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    )
    if schema not in {"relay_test_integration", "relay_test_feature_val"}:
        pytest.fail(f"Refusing to run PG onboarding tests outside isolated test schemas: {schema}")
    return raw_url, schema


async def test_postgresql_advisory_lock_and_concurrent_registration_race() -> None:
    url, schema = _resolve_live_pg_with_migration14()
    raw_dsn = url.replace("postgresql+asyncpg://", "postgresql://")
    probe_conn = await asyncpg.connect(raw_dsn)
    try:
        has_table = await probe_conn.fetchval(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = $1 AND table_name = 'business_registrations'",
            schema,
        )
        if not has_table:
            pytest.skip(
                f"Schema {schema} is not yet at Migration 14 "
                "(business_registrations absent); skipping."
            )
    finally:
        await probe_conn.close()

    settings = Settings(
        DATABASE_URL=url,
        DB_SCHEMA=schema,
        AUTH_MODE="prod",
        LLM_MODE="fake",
        _env_file=None,
    )
    engine: AsyncEngine = create_db_engine(
        settings,
        poolclass=sa.pool.NullPool,
        pool_pre_ping=False,
    )
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    uid = uuid4()
    identity = VerifiedJwtIdentity(
        user_id=uid,
        email=f"race-{uid.hex[:8]}@relay-test.in",
        email_verified=True,
    )
    gstin = _gstin(f"29AABCP{uid.int % 9000 + 1000}M1Z")

    def _req(key: str) -> RegistrationSubmitRequest:
        return RegistrationSubmitRequest(
            idempotency_key=key,
            owner_full_name="Concurrency Owner",
            owner_email=identity.email,
            owner_mobile="9876543210",
            owner_designation="Founder",
            business_display_name="PG Concurrency Test Biz",
            legal_business_name="PG Concurrency Test Biz Pvt Ltd",
            business_type="retail_shop",
            industry_category="Retail",
            business_constitution="private_limited",
            gst_registered=True,
            gstin=gstin,
            gst_state_code="29",
            composition_scheme=False,
            pan=gstin[2:12],
            principal_address={
                "line1": "10 Race Track",
                "city": "Bengaluru",
                "state": "Karnataka",
                "state_code": "29",
                "pin_code": "560001",
                "country": "IN",
            },
            billing_same_as_principal=True,
            financial_year=current_indian_financial_year(),
            accounting_basis="accrual",
            base_currency="INR",
            filing_frequency="monthly",
            accuracy_confirmed=True,
            terms_accepted=True,
            privacy_acknowledged=True,
            consent_version="2026-12-v1",
        )

    barrier = asyncio.Barrier(2)

    async def _run_concurrent(key: str) -> UUID | ConflictError | IntegrityError:
        async with factory() as session, session.begin():
            await asyncio.wait_for(barrier.wait(), timeout=20.0)
            try:
                res = await submit_business_registration(
                    session, identity=identity, payload=_req(key)
                )
                return res.organization_id
            except (ConflictError, IntegrityError) as exc:
                return exc

    try:
        r1, r2 = await asyncio.gather(
            _run_concurrent("pg-race-key-0001"),
            _run_concurrent("pg-race-key-0002"),
        )
        orgs = [r for r in (r1, r2) if isinstance(r, UUID)]
        conflicts = [r for r in (r1, r2) if not isinstance(r, UUID)]
        assert len(orgs) == 1
        assert len(conflicts) == 1
    finally:
        # Clean synthetic rows created by this test cleanly from relay_test_integration.
        cleanup_conn = await asyncpg.connect(raw_dsn)
        try:
            async with cleanup_conn.transaction():
                await cleanup_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)}")
                org_ids = await cleanup_conn.fetch(
                    "SELECT id FROM clients WHERE owner_user_id = $1", uid
                )
                for row in org_ids:
                    oid = row["id"]
                    await cleanup_conn.execute(
                        "DELETE FROM audit_events WHERE organization_id = $1", oid
                    )
                    await cleanup_conn.execute(
                        "DELETE FROM bookkeeping_audit_events WHERE organization_id = $1", oid
                    )
                    await cleanup_conn.execute(
                        "DELETE FROM financial_periods WHERE organization_id = $1", oid
                    )
                    await cleanup_conn.execute(
                        "DELETE FROM accounts WHERE organization_id = $1", oid
                    )
                await cleanup_conn.execute(
                    "DELETE FROM business_registrations WHERE user_id = $1", uid
                )
                has_org_mem = await cleanup_conn.fetchval(
                    "SELECT to_regclass('organization_memberships') IS NOT NULL"
                )
                if has_org_mem:
                    await cleanup_conn.execute(
                        "DELETE FROM organization_memberships WHERE user_id = $1", uid
                    )
                await cleanup_conn.execute("DELETE FROM user_profiles WHERE id = $1", uid)
                await cleanup_conn.execute("DELETE FROM clients WHERE owner_user_id = $1", uid)
        finally:
            await cleanup_conn.close()
        await dispose_db_engine(engine)


async def test_postgresql_e2e_onboarding_security_recovery_rename_and_tenancy_intact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Comprehensive B3 live-Postgres suite against relay_test_integration with strict cleanup."""
    url, schema = _resolve_live_pg_with_migration14()
    raw_dsn = url.replace("postgresql+asyncpg://", "postgresql://")
    supabase_url = "https://relay-pg-onboarding-test.supabase.co"
    kid = "kid-pg-e2e-1"

    private_key = ec.generate_private_key(ec.SECP256R1())
    pub_jwk: dict[str, Any] = json.loads(
        jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key())
    )
    pub_jwk["kid"] = kid
    pub_jwk["use"] = "sig"
    pub_jwk["alg"] = "ES256"
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )

    def _sign(*, sub: UUID, email: str) -> str:
        now = int(datetime.now(UTC).timestamp())
        return jwt.encode(
            {
                "sub": str(sub),
                "aud": "authenticated",
                "iss": f"{supabase_url}/auth/v1",
                "iat": now - 5,
                "exp": now + 3600,
                "email": email,
                "email_verified": True,
                "user_metadata": {"email_verified": True, "full_name": "PG Owner"},
            },
            pem,
            algorithm="ES256",
            headers={"kid": kid},
        )

    settings = Settings(
        APP_ENV="test",
        DATABASE_URL=url,
        DB_SCHEMA=schema,
        AUTH_MODE="prod",
        LLM_MODE="fake",
        SUPABASE_URL=supabase_url,
        SUPABASE_ANON_KEY="anon",
        _env_file=None,
    )
    engine: AsyncEngine = create_db_engine(
        settings,
        poolclass=sa.pool.NullPool,
        pool_pre_ping=False,
    )
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    uid_owner = uuid4()
    uid_other = uuid4()
    uid_staff = uuid4()
    uid_rec = uuid4()
    created_org_ids: list[UUID] = []
    created_user_ids = [uid_owner, uid_other, uid_staff, uid_rec]

    gstin_owner = _gstin(f"29AABCR{uid_owner.int % 9000 + 1000}K1Z")
    pan_owner = gstin_owner[2:12]

    def _payload(
        *,
        idem: str,
        email: str,
        name: str = "PG Kaveri Foods Pvt Ltd",
        gstin: str = gstin_owner,
    ) -> dict[str, Any]:
        return {
            "idempotency_key": idem,
            "owner_full_name": "Ananya Deshmukh",
            "owner_email": email,
            "owner_mobile": "9876543210",
            "owner_designation": "Director",
            "business_display_name": name,
            "legal_business_name": f"{name}",
            "business_type": "retail_shop",
            "industry_category": "Manufacturing",
            "business_constitution": "private_limited",
            "gst_registered": True,
            "gstin": gstin,
            "gst_state_code": "29",
            "composition_scheme": False,
            "pan": gstin[2:12],
            "principal_address": {
                "line1": "100 Indiranagar",
                "city": "Bengaluru",
                "state": "Karnataka",
                "state_code": "29",
                "pin_code": "560038",
                "country": "IN",
            },
            "billing_same_as_principal": True,
            "financial_year": current_indian_financial_year(),
            "accounting_basis": "accrual",
            "base_currency": "INR",
            "filing_frequency": "monthly",
            "accuracy_confirmed": True,
            "terms_accepted": True,
            "privacy_acknowledged": True,
            "consent_version": "2026-12-v1",
        }

    clear_jwks_cache()
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with factory() as s:
            yield s

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_optional_db_session] = _override_db

    def _jwks(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/.well-known/jwks.json"):
            return httpx.Response(200, json={"keys": [pub_jwk]})
        if request.url.path.endswith("/auth/v1/user"):
            token = request.headers.get("authorization", "").split(" ", 1)[-1]
            claims = jwt.decode(token, options={"verify_signature": False})
            return httpx.Response(
                200,
                json={
                    "id": claims["sub"],
                    "email": claims.get("email"),
                    "email_confirmed_at": "2026-12-05T00:00:00Z",
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_jwks)
    get_jwks_cache().set_transport(transport)
    get_auth_user_verifier().set_transport(transport)

    seed_conn = await asyncpg.connect(raw_dsn)
    seeded_client_id: UUID | None = None
    baseline_clients = 0
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as http:
            # Capture baseline existing clients before test
            baseline_clients = await seed_conn.fetchval(f'SELECT count(*) FROM "{schema}".clients')
            # Seed synthetic staff profile + membership against an existing or disposable client
            existing_client_id = await seed_conn.fetchval(
                f'SELECT id FROM "{schema}".clients ORDER BY id LIMIT 1'
            )
            now = datetime.now(UTC)
            async with seed_conn.transaction():
                await seed_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)}")
                if existing_client_id is None:
                    seeded_client_id = uuid4()
                    existing_client_id = seeded_client_id
                    await seed_conn.execute(
                        "INSERT INTO clients "
                        "(id, name, gstin, state_code, business_type, filing_frequency, "
                        "is_active, created_at, updated_at) "
                        "VALUES ($1, $2, $3, '29', 'pvt_ltd', 'monthly', true, $4, $4)",
                        seeded_client_id,
                        f"Seed Org {seeded_client_id.hex[:6]}",
                        _gstin(f"29AADCS{seeded_client_id.int % 9000 + 1000}K1Z"),
                        now,
                    )
                await seed_conn.execute(
                    "INSERT INTO user_profiles "
                    "(id, organization_id, role, display_name, email, "
                    "is_active, created_at, updated_at) "
                    "VALUES ($1, NULL, 'reviewer', 'PG Reviewer', $2, true, $3, $3)",
                    uid_staff,
                    f"staff-{uid_staff.hex[:8]}@relay-test.in",
                    now,
                )
                await seed_conn.execute(
                    "INSERT INTO staff_organization_memberships "
                    "(id, user_id, staff_role, organization_id, is_active, created_at, updated_at) "
                    "VALUES ($1, $2, 'reviewer', $3, true, $4, $4)",
                    uuid4(),
                    uid_staff,
                    existing_client_id,
                    now,
                )

            owner_email = f"owner-{uid_owner.hex[:8]}@relay-test.in"
            tok_owner = _sign(sub=uid_owner, email=owner_email)
            h_owner = {"Authorization": f"Bearer {tok_owner}"}

            other_email = f"other-{uid_other.hex[:8]}@relay-test.in"
            tok_other = _sign(sub=uid_other, email=other_email)
            h_other = {"Authorization": f"Bearer {tok_other}"}

            tok_staff = _sign(sub=uid_staff, email=f"staff-{uid_staff.hex[:8]}@relay-test.in")
            h_staff = {"Authorization": f"Bearer {tok_staff}"}

            # 1. Privilege escalation attempt rejected; staff self-registration blocked
            bad_priv = _payload(idem="priv-escalate-01", email=owner_email)
            bad_priv["role"] = "admin"
            assert (
                await http.post("/api/v1/onboarding/submit", headers=h_owner, json=bad_priv)
            ).status_code == 422
            assert (
                await http.post(
                    "/api/v1/onboarding/submit",
                    headers=h_staff,
                    json=_payload(
                        idem="staff-selfreg-01",
                        email=f"staff-{uid_staff.hex[:8]}@relay-test.in",
                    ),
                )
            ).status_code == 403

            # 2. Submit valid onboarding registration atomically
            submit_json = _payload(idem="pg-submit-000001", email=owner_email)
            sub_res = await http.post(
                "/api/v1/onboarding/submit", headers=h_owner, json=submit_json
            )
            assert sub_res.status_code == 200, sub_res.text
            sub_body = sub_res.json()
            org_id = UUID(sub_body["organization_id"])
            created_org_ids.append(org_id)
            assert sub_body["idempotent_replay"] is False
            assert "pan" not in sub_body["registration"]
            assert "pan_hash" not in sub_body["registration"]
            reg_no_gstin = {k: v for k, v in sub_body["registration"].items() if k != "gstin"}
            assert pan_owner not in json.dumps(reg_no_gstin)

            # 3. Verify Postgres rows: owner, client profile, 17 COA, open period, audit
            async with factory() as verify_s:
                await verify_s.execute(
                    sa.text(f"SET LOCAL search_path TO {quote_schema_ident(schema)}")
                )
                c_owner = (
                    await verify_s.execute(
                        sa.text("SELECT owner_user_id FROM clients WHERE id = :oid"),
                        {"oid": org_id},
                    )
                ).scalar_one()
                assert c_owner == uid_owner
                p_role = (
                    await verify_s.execute(
                        sa.text("SELECT role FROM user_profiles WHERE id = :uid"),
                        {"uid": uid_owner},
                    )
                ).scalar_one()
                assert p_role == "client"
                coa_cnt = (
                    await verify_s.execute(
                        sa.text("SELECT count(*) FROM accounts WHERE organization_id = :oid"),
                        {"oid": org_id},
                    )
                ).scalar_one()
                per_cnt = (
                    await verify_s.execute(
                        sa.text(
                            "SELECT count(*) FROM financial_periods "
                            "WHERE organization_id = :oid AND status = 'open'"
                        ),
                        {"oid": org_id},
                    )
                ).scalar_one()
                audit_rows = (
                    await verify_s.execute(
                        sa.text(
                            "SELECT event_type, details::text FROM audit_events "
                            "WHERE organization_id = :oid "
                            "AND event_type = 'onboarding.organization.provisioned'"
                        ),
                        {"oid": org_id},
                    )
                ).all()
                assert coa_cnt == 17
                assert per_cnt == 1
                assert len(audit_rows) == 1
                assert pan_owner not in str(audit_rows[0][1])

                # Existing clients + staff membership behavior remain intact
                verified_org = await verify_staff_org_membership(
                    verify_s,
                    user_id=uid_staff,
                    expected_role=Role.reviewer,
                    organization_id=existing_client_id,
                )
                assert verified_org.id == existing_client_id
                staff_orgs = await list_authorized_organizations_for_staff(
                    verify_s, user_id=uid_staff, expected_role=Role.reviewer
                )
                assert [o.id for o in staff_orgs] == [existing_client_id]

            # 4. Idempotent replay succeeds without duplicates; key + different payload -> 409
            replay_res = await http.post(
                "/api/v1/onboarding/submit", headers=h_owner, json=submit_json
            )
            assert replay_res.status_code == 200
            assert replay_res.json()["idempotent_replay"] is True
            assert replay_res.json()["organization_id"] == str(org_id)

            mismatch_json = _payload(
                idem="pg-submit-000001", email=owner_email, name="Tampered Biz"
            )
            mismatch_res = await http.post(
                "/api/v1/onboarding/submit", headers=h_owner, json=mismatch_json
            )
            assert mismatch_res.status_code == 409
            assert mismatch_res.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

            # 5. Cross-user isolation: another user cannot inspect/use duplicate GSTIN
            assert (
                await http.get("/api/v1/onboarding/registration", headers=h_other)
            ).status_code == 404
            dup_gstin_res = await http.post(
                "/api/v1/onboarding/submit",
                headers=h_other,
                json=_payload(idem="other-user-dup-gstin", email=other_email),
            )
            assert dup_gstin_res.status_code == 409
            assert dup_gstin_res.json()["error"]["code"] == "GSTIN_ALREADY_REGISTERED"

            # 6. Business profile rename in live Postgres + stale guard + audit event
            rename_res = await http.patch(
                "/api/v1/auth/business-profile",
                headers=h_owner,
                json={
                    "name": "PG Kaveri Enterprises LLP",
                    "expected_name": "PG Kaveri Foods Pvt Ltd",
                },
            )
            assert rename_res.status_code == 200, rename_res.text
            assert rename_res.json()["client"]["name"] == "PG Kaveri Enterprises LLP"
            assert (
                await http.patch(
                    "/api/v1/auth/business-profile",
                    headers=h_owner,
                    json={"name": "Stale Attempt", "expected_name": "PG Kaveri Foods Pvt Ltd"},
                )
            ).status_code == 409

            # 7. Rollback & interrupted 'submitting' recovery on Postgres without duplicates
            rec_email = f"rec-{uid_rec.hex[:8]}@relay-test.in"
            rec_gstin = _gstin(f"29AADCR{uid_rec.int % 9000 + 1000}L1Z")
            rec_identity = VerifiedJwtIdentity(
                user_id=uid_rec, email=rec_email, email_verified=True
            )
            rec_req = RegistrationSubmitRequest(
                **_payload(idem="rec-rollback-01", email=rec_email, gstin=rec_gstin)
            )

            async def _boom(*_a: Any, **_k: Any) -> None:
                raise RuntimeError("PG mid-tx failure")

            monkeypatch.setattr("backend.db.onboarding.seed_default_chart_of_accounts", _boom)
            with pytest.raises(RuntimeError, match="PG mid-tx failure"):
                async with factory() as fail_s, fail_s.begin():
                    await fail_s.execute(
                        sa.text(f"SET LOCAL search_path TO {quote_schema_ident(schema)}")
                    )
                    await submit_business_registration(
                        fail_s, identity=rec_identity, payload=rec_req
                    )
            monkeypatch.undo()

            assert (
                await seed_conn.fetchval(
                    f'SELECT count(*) FROM "{schema}".clients WHERE owner_user_id = $1', uid_rec
                )
                == 0
            )

            async with seed_conn.transaction():
                await seed_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)}")
                await seed_conn.execute(
                    "INSERT INTO business_registrations "
                    "(id, user_id, organization_id, status, owner_full_name, owner_email, "
                    "owner_email_verified, composition_scheme, billing_same_as_principal, "
                    "base_currency, accuracy_confirmed, terms_accepted, privacy_acknowledged, "
                    "created_at, updated_at) "
                    "VALUES ($1, $2, NULL, 'submitting', 'Recover Owner', $3, true, false, true, "
                    "'INR', true, true, true, $4, $4)",
                    uuid4(),
                    uid_rec,
                    rec_email,
                    now,
                )
            async with factory() as rec_s, rec_s.begin():
                await rec_s.execute(
                    sa.text(f"SET LOCAL search_path TO {quote_schema_ident(schema)}")
                )
                rec_out = await reconcile_onboarding_recovery(rec_s, identity=rec_identity)
            assert rec_out.recovered is True
            assert rec_out.lifecycle_state.value == "onboarding_in_progress"
    finally:
        get_jwks_cache().set_transport(None)
        get_auth_user_verifier().set_transport(None)
        clear_jwks_cache()
        try:
            async with seed_conn.transaction():
                await seed_conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)}")
                for oid in created_org_ids:
                    await seed_conn.execute(
                        "DELETE FROM audit_events WHERE organization_id = $1", oid
                    )
                    await seed_conn.execute(
                        "DELETE FROM bookkeeping_audit_events WHERE organization_id = $1", oid
                    )
                    await seed_conn.execute(
                        "DELETE FROM financial_periods WHERE organization_id = $1", oid
                    )
                    await seed_conn.execute("DELETE FROM accounts WHERE organization_id = $1", oid)
                for uid in created_user_ids:
                    await seed_conn.execute(
                        "DELETE FROM staff_organization_memberships WHERE user_id = $1", uid
                    )
                    has_org_mem = await seed_conn.fetchval(
                        "SELECT to_regclass('organization_memberships') IS NOT NULL"
                    )
                    if has_org_mem:
                        await seed_conn.execute(
                            "DELETE FROM organization_memberships WHERE user_id = $1", uid
                        )
                    await seed_conn.execute(
                        "DELETE FROM business_registrations WHERE user_id = $1", uid
                    )
                    await seed_conn.execute("DELETE FROM user_profiles WHERE id = $1", uid)
                    await seed_conn.execute("DELETE FROM clients WHERE owner_user_id = $1", uid)
                if seeded_client_id is not None:
                    await seed_conn.execute("DELETE FROM clients WHERE id = $1", seeded_client_id)
        finally:
            remaining_clients = await seed_conn.fetchval(f'SELECT count(*) FROM "{schema}".clients')
            await seed_conn.close()
        await dispose_db_engine(engine)
        assert remaining_clients == baseline_clients
