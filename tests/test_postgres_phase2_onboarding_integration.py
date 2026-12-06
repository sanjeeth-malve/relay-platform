"""Live PostgreSQL verification tests for Phase 2 auth & onboarding."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from uuid import UUID, uuid4

import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.auth.dependencies import VerifiedJwtIdentity, _resolve_prod_auth_context
from backend.core.config import Settings, quote_schema_ident, validate_db_schema
from backend.core.errors import ConflictError, ForbiddenError
from backend.db.connection import create_db_engine, dispose_db_engine
from backend.db.memberships import create_organization_membership, list_user_memberships
from backend.db.onboarding import (
    get_onboarding_status,
    submit_business_registration,
    upsert_registration_draft,
)
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.membership import BusinessRole, MembershipStatus
from backend.schemas.onboarding import (
    AccountingBasis,
    AddressInput,
    BusinessConstitution,
    BusinessTypeOption,
    OnboardingFilingFrequency,
    OnboardingLifecycleState,
    RegistrationDraftUpsertRequest,
    RegistrationSubmitRequest,
)
from backend.schemas.shared.enums import Role


def _resolve_live_pg() -> tuple[str, str]:
    raw_url = os.environ.get("RELAY_TEST_POSTGRES_URL", "").strip()
    if not raw_url:
        pytest.skip(
            "Set RELAY_TEST_POSTGRES_URL to an isolated local PostgreSQL instance to run "
            "Phase 2 live PostgreSQL verification tests."
        )
    schema = validate_db_schema(
        os.environ.get("RELAY_TEST_POSTGRES_SCHEMA", "relay_test_integration").strip()
    )
    return raw_url, schema


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def test_postgres_phase2_onboarding_verification_and_atomic_owner_creation() -> None:
    url, schema = _resolve_live_pg()
    settings = Settings(
        DATABASE_URL=url,
        DB_SCHEMA=schema,
        AUTH_MODE="prod",
        LLM_MODE="fake",
        _env_file=None,
    )
    engine = create_db_engine(settings, poolclass=sa.pool.NullPool, pool_pre_ping=False)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    unverified_user = uuid4()
    client_user = uuid4()
    reviewer_user = uuid4()
    reviewer_org = uuid4()
    created_org_id: UUID | None = None

    raw_dsn = url.replace("postgresql+asyncpg://", "postgresql://")
    conn = await asyncpg.connect(raw_dsn)
    try:
        # Seed an active org for the reviewer-only test case
        now = datetime.now(UTC)
        async with conn.transaction():
            await conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)};")
            await conn.execute(
                "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                "filing_frequency, is_active, created_at, updated_at) VALUES "
                "($1, 'PG Phase2 Reviewer Org', $2, '29', 'pvt_ltd', 'monthly', TRUE, $3, $3)",
                reviewer_org,
                _gstin(f"29AABCP{reviewer_org.int % 9000 + 1000}E1Z"),
                now,
            )
            await conn.execute(
                "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
                "is_active, created_at, updated_at) VALUES "
                "($1, NULL, 'reviewer', 'Reviewer Only', $2, TRUE, $3, $3)",
                reviewer_user,
                f"rev-{reviewer_user.hex[:8]}@pg.test",
                now,
            )

        # 1. Unverified email is blocked from draft/submit and can_register=False
        unverified_identity = VerifiedJwtIdentity(
            user_id=unverified_user,
            email=f"unverified-{unverified_user.hex[:8]}@pg.test",
            email_verified=False,
            full_name="Unverified Owner",
            auth_provider="supabase",
        )
        async with factory() as s:
            status_unverified = await get_onboarding_status(s, identity=unverified_identity)
            assert status_unverified.can_register is False
            assert status_unverified.email_verified is False
            assert status_unverified.redirect_to == "/login"

        async with factory() as s, s.begin():
            with pytest.raises(ForbiddenError) as exc_draft:
                await upsert_registration_draft(
                    s,
                    identity=unverified_identity,
                    payload=RegistrationDraftUpsertRequest(business_display_name="Blocked"),
                )
            assert exc_draft.value.code == "EMAIL_VERIFICATION_REQUIRED"

        # 2. Verified client submits -> atomically creates client, profile & owner membership
        verified_identity = VerifiedJwtIdentity(
            user_id=client_user,
            email=f"owner-{client_user.hex[:8]}@pg.test",
            email_verified=True,
            full_name="Verified Owner",
            auth_provider="supabase",
        )
        submit_payload = RegistrationSubmitRequest(
            idempotency_key=f"pg-phase2-{client_user.hex[:12]}",
            owner_full_name="Verified Owner",
            owner_mobile="+919876543210",
            owner_designation="Director",
            business_display_name="PG Phase2 Acme Pvt Ltd",
            legal_business_name="PG Phase2 Acme Private Limited",
            business_type=BusinessTypeOption.service_business,
            industry_category="Software",
            business_constitution=BusinessConstitution.private_limited,
            gst_registered=True,
            gstin=_gstin(f"29AABCA{client_user.int % 9000 + 1000}F1Z"),
            gst_state_code="29",
            principal_address=AddressInput(
                line1="100 Residency Road",
                city="Bengaluru",
                state="Karnataka",
                state_code="29",
                pin_code="560001",
                country="IN",
            ),
            billing_same_as_principal=True,
            financial_year="2026-27",
            accounting_basis=AccountingBasis.accrual,
            base_currency="INR",
            filing_frequency=OnboardingFilingFrequency.monthly,
            accuracy_confirmed=True,
            terms_accepted=True,
            privacy_acknowledged=True,
        )
        async with factory() as s, s.begin():
            submit_out = await submit_business_registration(
                s, identity=verified_identity, payload=submit_payload
            )
            created_org_id = submit_out.organization_id
            assert submit_out.lifecycle_state == OnboardingLifecycleState.onboarding_completed

        async with factory() as s:
            mems = await list_user_memberships(s, user_id=client_user)
            assert len(mems.memberships) == 1
            m = mems.memberships[0]
            assert m.organization_id == created_org_id
            assert m.role == BusinessRole.client
            assert m.is_owner is True
            assert m.status == MembershipStatus.active

            row = (
                (
                    await s.execute(
                        sa.text("SELECT owner_user_id FROM clients WHERE id = :org_id"),
                        {"org_id": created_org_id},
                    )
                )
                .mappings()
                .one()
            )
            assert row["owner_user_id"] == client_user

            resolved = await _resolve_prod_auth_context(s, user_id=client_user, org_header=None)
            assert resolved.role == Role.client
            assert resolved.organization_id == created_org_id

        # 3. Duplicate onboarding by same user is rejected with ConflictError
        dup_payload = submit_payload.model_copy(
            update={
                "idempotency_key": f"pg-phase2-dup-{client_user.hex[:12]}",
                "gstin": _gstin(f"29AABCB{client_user.int % 9000 + 1000}G1Z"),
            }
        )
        async with factory() as s, s.begin():
            with pytest.raises(ConflictError):
                await submit_business_registration(
                    s, identity=verified_identity, payload=dup_payload
                )

        # 4. Reviewer-only membership holder is blocked from Client self-onboarding
        async with factory() as s, s.begin():
            await create_organization_membership(
                s,
                user_id=reviewer_user,
                organization_id=reviewer_org,
                role=BusinessRole.reviewer,
            )
        reviewer_identity = VerifiedJwtIdentity(
            user_id=reviewer_user,
            email=f"rev-{reviewer_user.hex[:8]}@pg.test",
            email_verified=True,
            full_name="Reviewer Only",
            auth_provider="supabase",
        )
        async with factory() as s:
            rev_status = await get_onboarding_status(s, identity=reviewer_identity)
            assert rev_status.can_register is False
            assert rev_status.role == Role.reviewer
            assert rev_status.redirect_to == "/app"
    finally:
        async with conn.transaction():
            await conn.execute(f"SET LOCAL search_path TO {quote_schema_ident(schema)};")
            for u in (unverified_user, client_user, reviewer_user):
                await conn.execute("DELETE FROM audit_events WHERE actor_user_id = $1", u)
                await conn.execute(
                    "DELETE FROM bookkeeping_audit_events WHERE actor_user_id = $1", u
                )
                await conn.execute("DELETE FROM business_registrations WHERE user_id = $1", u)
                await conn.execute("DELETE FROM organization_memberships WHERE user_id = $1", u)
                await conn.execute("DELETE FROM user_profiles WHERE id = $1", u)
            for org in [o for o in (reviewer_org, created_org_id) if o is not None]:
                await conn.execute(
                    "DELETE FROM bookkeeping_audit_events WHERE organization_id = $1", org
                )
                await conn.execute("DELETE FROM audit_events WHERE organization_id = $1", org)
                await conn.execute("DELETE FROM financial_periods WHERE organization_id = $1", org)
                await conn.execute("DELETE FROM accounts WHERE organization_id = $1", org)
                await conn.execute("DELETE FROM clients WHERE id = $1", org)
        await conn.close()
        await dispose_db_engine(engine)
