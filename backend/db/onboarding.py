"""PostgreSQL-backed repository for self-service business onboarding and atomic provisioning."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.dependencies import VerifiedJwtIdentity
from backend.core.errors import ConflictError, ForbiddenError, NotFoundError
from backend.db.bookkeeping.masters import (
    create_financial_period,
    seed_default_chart_of_accounts,
)
from backend.db.bookkeeping.tables import (
    accounts_table,
    extract_pg_constraint_name,
    financial_periods_table,
    utcnow,
)
from backend.db.documents import clients_table, user_profiles_table
from backend.db.runtime.tables import ensure_utc
from backend.db.runtime.tools import record_runtime_audit_event
from backend.db.tenancy import is_postgresql_session
from backend.rules.gst.onboarding_rules import (
    current_indian_financial_year,
    current_period_code,
    hash_pan,
    validate_onboarding_gst_rules,
)
from backend.schemas.accounting import FinancialPeriodCreate
from backend.schemas.bookkeeping import Client
from backend.schemas.onboarding import (
    OnboardingLifecycleState,
    OnboardingRecoveryResponse,
    OnboardingRegistrationOut,
    OnboardingRegistrationStatus,
    OnboardingStatusOut,
    OnboardingSubmitResponse,
    RegistrationDraftUpsertRequest,
    RegistrationSubmitRequest,
)
from backend.schemas.shared.enums import Role

_METADATA = sa.MetaData()

# Dedicated view of `clients` including Migration 14 `owner_user_id` column.
# Kept separate from `backend.db.documents.clients_table` so existing CRM/auth
# queries stay backwards-compatible on Migration 13 schemas until Migration 14 rolls out.
onboarding_clients_table = sa.Table(
    "clients",
    _METADATA,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("gstin", sa.Text(), nullable=True),
    sa.Column("state_code", sa.Text(), nullable=False),
    sa.Column("business_type", sa.Text(), nullable=False),
    sa.Column("filing_frequency", sa.Text(), nullable=False),
    sa.Column("is_active", sa.Boolean(), nullable=False),
    sa.Column("owner_user_id", sa.Uuid(), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

business_registrations_table = sa.Table(
    "business_registrations",
    _METADATA,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("user_id", sa.Uuid(), nullable=False),
    sa.Column("organization_id", sa.Uuid(), nullable=True),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("submission_idempotency_key", sa.Text(), nullable=True),
    sa.Column("submission_payload_hash", sa.Text(), nullable=True),
    sa.Column("owner_full_name", sa.Text(), nullable=True),
    sa.Column("owner_email", sa.Text(), nullable=True),
    sa.Column("owner_email_verified", sa.Boolean(), nullable=False),
    sa.Column("owner_mobile", sa.Text(), nullable=True),
    sa.Column("owner_designation", sa.Text(), nullable=True),
    sa.Column("owner_alt_contact", sa.Text(), nullable=True),
    sa.Column("business_display_name", sa.Text(), nullable=True),
    sa.Column("legal_business_name", sa.Text(), nullable=True),
    sa.Column("business_type", sa.Text(), nullable=True),
    sa.Column("industry_category", sa.Text(), nullable=True),
    sa.Column("business_constitution", sa.Text(), nullable=True),
    sa.Column("business_description", sa.Text(), nullable=True),
    sa.Column("logo_storage_path", sa.Text(), nullable=True),
    sa.Column("gst_registered", sa.Boolean(), nullable=True),
    sa.Column("gstin", sa.Text(), nullable=True),
    sa.Column("gst_state_code", sa.Text(), nullable=True),
    sa.Column("composition_scheme", sa.Boolean(), nullable=False),
    sa.Column("pan_masked", sa.Text(), nullable=True),
    sa.Column("pan_sha256", sa.Text(), nullable=True),
    sa.Column("principal_address", JSONB(), nullable=True),
    sa.Column("billing_same_as_principal", sa.Boolean(), nullable=False),
    sa.Column("billing_address", JSONB(), nullable=True),
    sa.Column("financial_year", sa.Text(), nullable=True),
    sa.Column("accounting_basis", sa.Text(), nullable=True),
    sa.Column("base_currency", sa.Text(), nullable=False),
    sa.Column("filing_frequency", sa.Text(), nullable=True),
    sa.Column("accuracy_confirmed", sa.Boolean(), nullable=False),
    sa.Column("terms_accepted", sa.Boolean(), nullable=False),
    sa.Column("privacy_acknowledged", sa.Boolean(), nullable=False),
    sa.Column("consent_version", sa.Text(), nullable=True),
    sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("blocked_reason", sa.Text(), nullable=True),
    sa.Column("last_error_code", sa.Text(), nullable=True),
    sa.Column("last_error_message", sa.Text(), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)


def _compute_payload_hash(payload: RegistrationSubmitRequest) -> str:
    canonical_data = payload.model_dump(
        mode="json",
        exclude={"idempotency_key", "pan"},
    )
    canonical_data["pan_sha256"] = hash_pan(payload.pan)
    encoded = json.dumps(canonical_data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def _acquire_user_onboarding_lock(session: AsyncSession, *, user_id: UUID) -> None:
    """Serialize onboarding draft/submit mutations per user in PostgreSQL."""
    if not is_postgresql_session(session):
        return
    await session.execute(
        sa.text("SELECT pg_advisory_xact_lock(hashtext('onboarding_user:' || :uid))"),
        {"uid": str(user_id)},
    )


def _row_to_client(row: Mapping[str, Any]) -> Client:
    return Client(
        id=row["id"],
        name=row["name"],
        gstin=row["gstin"],
        state_code=row["state_code"],
        business_type=row["business_type"],
        filing_frequency=row["filing_frequency"],
    )


def _derive_lifecycle_from_row(
    row: Mapping[str, Any],
    *,
    profile_row: Mapping[str, Any] | None,
    client_row: Mapping[str, Any] | None,
) -> OnboardingLifecycleState:
    status = OnboardingRegistrationStatus(str(row["status"]))
    if status == OnboardingRegistrationStatus.blocked:
        return OnboardingLifecycleState.inactive_or_blocked
    if profile_row is not None:
        if not bool(profile_row["is_active"]):
            return OnboardingLifecycleState.inactive_or_blocked
        if str(profile_row["role"]) in (Role.reviewer.value, Role.admin.value):
            return OnboardingLifecycleState.inactive_or_blocked
        if client_row is not None and not bool(client_row["is_active"]):
            return OnboardingLifecycleState.inactive_or_blocked
        if (
            status == OnboardingRegistrationStatus.completed
            and profile_row["organization_id"] == row["organization_id"]
        ):
            return OnboardingLifecycleState.onboarding_completed
        return OnboardingLifecycleState.onboarding_recovery_required
    if status in (OnboardingRegistrationStatus.submitting, OnboardingRegistrationStatus.completed):
        return OnboardingLifecycleState.onboarding_recovery_required
    return OnboardingLifecycleState.onboarding_in_progress


def _row_to_registration_out(
    row: Mapping[str, Any],
    *,
    lifecycle_state: OnboardingLifecycleState,
) -> OnboardingRegistrationOut:
    return OnboardingRegistrationOut(
        id=row["id"],
        user_id=row["user_id"],
        organization_id=row["organization_id"],
        status=OnboardingRegistrationStatus(str(row["status"])),
        lifecycle_state=lifecycle_state,
        owner_full_name=row["owner_full_name"],
        owner_email=row["owner_email"],
        owner_email_verified=bool(row["owner_email_verified"]),
        owner_mobile=row["owner_mobile"],
        owner_designation=row["owner_designation"],
        owner_alt_contact=row["owner_alt_contact"],
        business_display_name=row["business_display_name"],
        legal_business_name=row["legal_business_name"],
        business_type=row["business_type"],
        industry_category=row["industry_category"],
        business_constitution=row["business_constitution"],
        business_description=row["business_description"],
        logo_storage_path=row["logo_storage_path"],
        gst_registered=row["gst_registered"],
        gstin=row["gstin"],
        gst_state_code=row["gst_state_code"],
        composition_scheme=bool(row["composition_scheme"]),
        gst_format_validated_only=True,
        pan_provided=bool(row["pan_sha256"]),
        pan_masked=row["pan_masked"],
        principal_address=dict(row["principal_address"]) if row["principal_address"] else None,
        billing_same_as_principal=bool(row["billing_same_as_principal"]),
        billing_address=dict(row["billing_address"]) if row["billing_address"] else None,
        financial_year=row["financial_year"],
        accounting_basis=row["accounting_basis"],
        base_currency=row["base_currency"] or "INR",
        filing_frequency=row["filing_frequency"],
        accuracy_confirmed=bool(row["accuracy_confirmed"]),
        terms_accepted=bool(row["terms_accepted"]),
        privacy_acknowledged=bool(row["privacy_acknowledged"]),
        consent_version=row["consent_version"],
        accepted_at=ensure_utc(row["accepted_at"]),
        completed_at=ensure_utc(row["completed_at"]),
        blocked_reason=row["blocked_reason"],
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


async def _fetch_profile_row(
    session: AsyncSession, *, user_id: UUID, for_update: bool = False
) -> Mapping[str, Any] | None:
    stmt = sa.select(user_profiles_table).where(user_profiles_table.c.id == user_id)
    if for_update and is_postgresql_session(session):
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).mappings().first()


async def _fetch_registration_row(
    session: AsyncSession, *, user_id: UUID, for_update: bool = False
) -> Mapping[str, Any] | None:
    stmt = sa.select(business_registrations_table).where(
        business_registrations_table.c.user_id == user_id
    )
    if for_update and is_postgresql_session(session):
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).mappings().first()


async def _fetch_client_row_by_id(
    session: AsyncSession, *, organization_id: UUID, for_update: bool = False
) -> Mapping[str, Any] | None:
    stmt = sa.select(clients_table).where(clients_table.c.id == organization_id)
    if for_update and is_postgresql_session(session):
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).mappings().first()


async def _fetch_client_row_by_owner(
    session: AsyncSession, *, user_id: UUID, for_update: bool = False
) -> Mapping[str, Any] | None:
    stmt = sa.select(onboarding_clients_table).where(
        onboarding_clients_table.c.owner_user_id == user_id
    )
    if for_update and is_postgresql_session(session):
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).mappings().first()


def _translate_integrity_error(exc: IntegrityError) -> ConflictError:
    constraint = extract_pg_constraint_name(exc) or ""
    msg = str(exc.orig or exc).lower()
    if constraint == "uq_clients_gstin_not_null" or "clients.gstin" in msg:
        return ConflictError(
            "A business organization with this GSTIN is already registered on RELAY. "
            "Duplicate self-registrations for the same GSTIN are not merged automatically.",
            code="GSTIN_ALREADY_REGISTERED",
        )
    if (
        constraint in ("uq_clients_owner_user_id", "uq_business_registrations_user")
        or "owner_user_id" in msg
        or "business_registrations.user_id" in msg
    ):
        return ConflictError(
            "This account already owns a RELAY business organization (one account = one business).",
            code="ACCOUNT_ALREADY_OWNS_BUSINESS",
        )
    if constraint == "uq_user_profiles_email_not_null" or "user_profiles.email" in msg:
        return ConflictError(
            "An account with this contact email already exists on RELAY.",
            code="EMAIL_ALREADY_REGISTERED",
        )
    if constraint == "uq_business_registrations_user_idem" or "submission_idempotency_key" in msg:
        return ConflictError(
            "Idempotency key was already used for a conflicting registration request.",
            code="IDEMPOTENCY_CONFLICT",
        )
    return ConflictError(
        "Registration conflicts with an existing RELAY business or profile record.",
        code="REGISTRATION_CONFLICT",
    )


async def get_onboarding_status(
    session: AsyncSession,
    *,
    identity: VerifiedJwtIdentity,
) -> OnboardingStatusOut:
    """Resolve authoritative onboarding lifecycle state from PostgreSQL."""
    profile = await _fetch_profile_row(session, user_id=identity.user_id)
    reg_row = await _fetch_registration_row(session, user_id=identity.user_id)

    client_row: Mapping[str, Any] | None = None
    if profile is not None and profile["organization_id"] is not None:
        client_row = await _fetch_client_row_by_id(
            session, organization_id=profile["organization_id"]
        )
    elif reg_row is not None and reg_row["organization_id"] is not None:
        client_row = await _fetch_client_row_by_id(
            session, organization_id=reg_row["organization_id"]
        )

    if profile is None:
        from backend.db.memberships import (
            has_organization_memberships_table,
            list_user_memberships,
        )
        from backend.schemas.membership import BusinessRole

        if await has_organization_memberships_table(session):
            mem_collection = await list_user_memberships(
                session, user_id=identity.user_id, include_inactive=True
            )
            if any(m.role == BusinessRole.reviewer for m in mem_collection.memberships):
                return OnboardingStatusOut(
                    lifecycle_state=OnboardingLifecycleState.inactive_or_blocked,
                    user_id=identity.user_id,
                    verified_email=identity.email,
                    email_verified=identity.email_verified,
                    suggested_full_name=identity.full_name,
                    has_profile=False,
                    role=Role.reviewer,
                    is_active=True,
                    organization_id=None,
                    client=None,
                    registration=None,
                    can_register=False,
                    recovery_available=False,
                    redirect_to="/app",
                    message=(
                        "Reviewer accounts use organization memberships and cannot "
                        "self-register a client business."
                    ),
                )

    if profile is not None:
        try:
            role = Role(str(profile["role"]))
        except ValueError:
            role = None
        if not bool(profile["is_active"]):
            reg_out = (
                _row_to_registration_out(
                    reg_row, lifecycle_state=OnboardingLifecycleState.inactive_or_blocked
                )
                if reg_row is not None
                else None
            )
            return OnboardingStatusOut(
                lifecycle_state=OnboardingLifecycleState.inactive_or_blocked,
                user_id=identity.user_id,
                verified_email=identity.email,
                email_verified=identity.email_verified,
                suggested_full_name=identity.full_name,
                has_profile=True,
                role=role,
                is_active=False,
                organization_id=profile["organization_id"],
                client=_row_to_client(client_row)
                if client_row and bool(client_row["is_active"])
                else None,
                registration=reg_out,
                can_register=False,
                recovery_available=False,
                redirect_to="/login",
                message="Your RELAY account is deactivated. Contact your administrator.",
            )

        if role in (Role.reviewer, Role.admin):
            reg_out = (
                _row_to_registration_out(
                    reg_row, lifecycle_state=OnboardingLifecycleState.inactive_or_blocked
                )
                if reg_row is not None
                else None
            )
            return OnboardingStatusOut(
                lifecycle_state=OnboardingLifecycleState.inactive_or_blocked,
                user_id=identity.user_id,
                verified_email=identity.email,
                email_verified=identity.email_verified,
                suggested_full_name=identity.full_name,
                has_profile=True,
                role=role,
                is_active=True,
                organization_id=None,
                client=None,
                registration=reg_out,
                can_register=False,
                recovery_available=False,
                redirect_to="/app",
                message=(
                    "Staff accounts use firm organization memberships and cannot "
                    "self-register a client business."
                ),
            )

        if role == Role.client:
            if client_row is None or not bool(client_row["is_active"]):
                reg_out = (
                    _row_to_registration_out(
                        reg_row, lifecycle_state=OnboardingLifecycleState.inactive_or_blocked
                    )
                    if reg_row is not None
                    else None
                )
                return OnboardingStatusOut(
                    lifecycle_state=OnboardingLifecycleState.inactive_or_blocked,
                    user_id=identity.user_id,
                    verified_email=identity.email,
                    email_verified=identity.email_verified,
                    suggested_full_name=identity.full_name,
                    has_profile=True,
                    role=role,
                    is_active=False,
                    organization_id=profile["organization_id"],
                    client=None,
                    registration=reg_out,
                    can_register=False,
                    recovery_available=False,
                    redirect_to="/login",
                    message="Your business organization is inactive or unavailable.",
                )

            if (
                reg_row is not None
                and str(reg_row["status"]) != OnboardingRegistrationStatus.completed.value
            ):
                reg_out = _row_to_registration_out(
                    reg_row,
                    lifecycle_state=OnboardingLifecycleState.onboarding_recovery_required,
                )
                return OnboardingStatusOut(
                    lifecycle_state=OnboardingLifecycleState.onboarding_recovery_required,
                    user_id=identity.user_id,
                    verified_email=identity.email,
                    email_verified=identity.email_verified,
                    suggested_full_name=identity.full_name,
                    has_profile=True,
                    role=role,
                    is_active=True,
                    organization_id=client_row["id"],
                    client=_row_to_client(client_row),
                    registration=reg_out,
                    can_register=False,
                    recovery_available=True,
                    redirect_to="/onboarding",
                    message="Your business workspace needs final onboarding status reconciliation.",
                )

            reg_out = (
                _row_to_registration_out(
                    reg_row, lifecycle_state=OnboardingLifecycleState.onboarding_completed
                )
                if reg_row is not None
                else None
            )
            return OnboardingStatusOut(
                lifecycle_state=OnboardingLifecycleState.onboarding_completed,
                user_id=identity.user_id,
                verified_email=identity.email,
                email_verified=identity.email_verified,
                suggested_full_name=identity.full_name,
                has_profile=True,
                role=role,
                is_active=True,
                organization_id=client_row["id"],
                client=_row_to_client(client_row),
                registration=reg_out,
                can_register=False,
                recovery_available=False,
                redirect_to="/app",
                message="Business onboarding is complete.",
            )

    # No user_profiles row exists yet: inspect registration draft or orphaned client ownership.
    owner_client = await _fetch_client_row_by_owner(session, user_id=identity.user_id)
    if reg_row is not None:
        state = _derive_lifecycle_from_row(reg_row, profile_row=None, client_row=owner_client)
        reg_out = _row_to_registration_out(reg_row, lifecycle_state=state)
        if state == OnboardingLifecycleState.inactive_or_blocked:
            return OnboardingStatusOut(
                lifecycle_state=state,
                user_id=identity.user_id,
                verified_email=identity.email,
                email_verified=identity.email_verified,
                suggested_full_name=identity.full_name,
                has_profile=False,
                role=None,
                is_active=False,
                organization_id=None,
                client=None,
                registration=reg_out,
                can_register=False,
                recovery_available=False,
                redirect_to="/login",
                message=reg_out.blocked_reason
                or "Self-service onboarding is currently blocked for this account.",
            )
        if state == OnboardingLifecycleState.onboarding_recovery_required:
            return OnboardingStatusOut(
                lifecycle_state=state,
                user_id=identity.user_id,
                verified_email=identity.email,
                email_verified=identity.email_verified,
                suggested_full_name=identity.full_name,
                has_profile=False,
                role=None,
                is_active=True,
                organization_id=reg_row["organization_id"]
                or (owner_client["id"] if owner_client else None),
                client=_row_to_client(owner_client)
                if owner_client and bool(owner_client["is_active"])
                else None,
                registration=reg_out,
                can_register=False,
                recovery_available=True,
                redirect_to="/onboarding",
                message=(
                    "A previous onboarding attempt was interrupted. "
                    "Run recovery to resume or finalize."
                ),
            )
        return OnboardingStatusOut(
            lifecycle_state=OnboardingLifecycleState.onboarding_in_progress,
            user_id=identity.user_id,
            verified_email=identity.email,
            email_verified=identity.email_verified,
            suggested_full_name=identity.full_name,
            has_profile=False,
            role=None,
            is_active=True,
            organization_id=None,
            client=None,
            registration=reg_out,
            can_register=True,
            recovery_available=False,
            redirect_to="/onboarding",
            message="Resume your saved business registration draft.",
        )

    if owner_client is not None:
        return OnboardingStatusOut(
            lifecycle_state=OnboardingLifecycleState.onboarding_recovery_required,
            user_id=identity.user_id,
            verified_email=identity.email,
            email_verified=identity.email_verified,
            suggested_full_name=identity.full_name,
            has_profile=False,
            role=None,
            is_active=True,
            organization_id=owner_client["id"],
            client=_row_to_client(owner_client) if bool(owner_client["is_active"]) else None,
            registration=None,
            can_register=False,
            recovery_available=True,
            redirect_to="/onboarding",
            message="An incomplete organization link was detected. Run onboarding recovery.",
        )

    email_ready = identity.email_verified or identity.auth_provider == "dev"
    return OnboardingStatusOut(
        lifecycle_state=OnboardingLifecycleState.authenticated_unregistered,
        user_id=identity.user_id,
        verified_email=identity.email,
        email_verified=identity.email_verified,
        suggested_full_name=identity.full_name,
        has_profile=False,
        role=None,
        is_active=True,
        organization_id=None,
        client=None,
        registration=None,
        can_register=email_ready,
        recovery_available=False,
        redirect_to="/onboarding" if email_ready else "/login",
        message=(
            "Complete business registration to provision your RELAY workspace."
            if email_ready
            else "Verify your email address before registering your business."
        ),
    )


async def get_current_owner_registration(
    session: AsyncSession,
    *,
    identity: VerifiedJwtIdentity,
) -> OnboardingRegistrationOut:
    """Return the authenticated user's own registration record or raise 404."""
    reg_row = await _fetch_registration_row(session, user_id=identity.user_id)
    if reg_row is None:
        raise NotFoundError("No business registration draft or submission exists for this account.")
    profile = await _fetch_profile_row(session, user_id=identity.user_id)
    client_row = (
        await _fetch_client_row_by_id(session, organization_id=reg_row["organization_id"])
        if reg_row["organization_id"] is not None
        else None
    )
    state = _derive_lifecycle_from_row(reg_row, profile_row=profile, client_row=client_row)
    return _row_to_registration_out(reg_row, lifecycle_state=state)


async def upsert_registration_draft(
    session: AsyncSession,
    *,
    identity: VerifiedJwtIdentity,
    payload: RegistrationDraftUpsertRequest,
) -> OnboardingRegistrationOut:
    """Create or update the authenticated user's server-side onboarding draft."""
    if identity.auth_provider != "dev" and not identity.email_verified:
        raise ForbiddenError(
            "Verify your email address before saving business registration.",
            code="EMAIL_VERIFICATION_REQUIRED",
        )
    await _acquire_user_onboarding_lock(session, user_id=identity.user_id)

    from backend.db.memberships import (
        has_organization_memberships_table,
        list_user_memberships,
    )
    from backend.schemas.membership import BusinessRole

    if await has_organization_memberships_table(session):
        mem_coll = await list_user_memberships(
            session, user_id=identity.user_id, include_inactive=True
        )
        if any(m.role == BusinessRole.reviewer for m in mem_coll.memberships):
            raise ForbiddenError(
                "Staff accounts cannot create or modify self-service business registrations."
            )
        if any(m.role == BusinessRole.client for m in mem_coll.memberships):
            raise ConflictError(
                "This account already owns a provisioned RELAY business organization "
                "(one account = one business).",
                code="ACCOUNT_ALREADY_OWNS_BUSINESS",
            )

    profile = await _fetch_profile_row(session, user_id=identity.user_id, for_update=True)
    if profile is None:
        from backend.db.memberships import (
            has_organization_memberships_table,
            list_user_memberships,
        )
        from backend.schemas.membership import BusinessRole

        if await has_organization_memberships_table(session):
            mem_collection = await list_user_memberships(
                session, user_id=identity.user_id, include_inactive=True
            )
            if any(m.role == BusinessRole.reviewer for m in mem_collection.memberships):
                return OnboardingStatusOut(
                    lifecycle_state=OnboardingLifecycleState.inactive_or_blocked,
                    user_id=identity.user_id,
                    verified_email=identity.email,
                    email_verified=identity.email_verified,
                    suggested_full_name=identity.full_name,
                    has_profile=False,
                    role=Role.reviewer,
                    is_active=True,
                    organization_id=None,
                    client=None,
                    registration=None,
                    can_register=False,
                    recovery_available=False,
                    redirect_to="/app",
                    message=(
                        "Reviewer accounts use organization memberships and cannot "
                        "self-register a client business."
                    ),
                )

    if profile is not None:
        role_val = str(profile["role"])
        if role_val in (Role.reviewer.value, Role.admin.value):
            raise ForbiddenError(
                "Staff accounts cannot create or modify self-service business registrations."
            )
        if not bool(profile["is_active"]):
            raise ForbiddenError("Inactive accounts cannot modify onboarding registrations.")
        raise ConflictError(
            "This account already owns a provisioned RELAY business organization "
            "(one account = one business).",
            code="ACCOUNT_ALREADY_OWNS_BUSINESS",
        )

    existing_owner_client = await _fetch_client_row_by_owner(
        session, user_id=identity.user_id, for_update=True
    )
    if existing_owner_client is not None:
        raise ConflictError(
            "An organization already exists for this user account. Use onboarding recovery.",
            code="RECOVERY_REQUIRED",
        )

    existing_reg = await _fetch_registration_row(session, user_id=identity.user_id, for_update=True)
    if existing_reg is not None:
        existing_status = OnboardingRegistrationStatus(str(existing_reg["status"]))
        if existing_status == OnboardingRegistrationStatus.completed:
            raise ConflictError(
                "Registration is already completed for this account.",
                code="ACCOUNT_ALREADY_OWNS_BUSINESS",
            )
        if existing_status == OnboardingRegistrationStatus.submitting:
            raise ConflictError(
                "Provisioning is awaiting recovery confirmation; call /api/v1/onboarding/recover.",
                code="RECOVERY_REQUIRED",
            )
        if existing_status == OnboardingRegistrationStatus.blocked:
            raise ForbiddenError(
                existing_reg["blocked_reason"] or "Onboarding is blocked for this account."
            )

    now = utcnow()
    fields = payload.model_dump(exclude_unset=True)

    # Verified email from Supabase JWT is authoritative and never overridable.
    resolved_email = (
        identity.email
        if identity.email_verified and identity.email
        else fields.get(
            "owner_email", existing_reg["owner_email"] if existing_reg else identity.email
        )
    )
    email_verified = bool(
        (identity.email_verified and identity.email)
        or (existing_reg["owner_email_verified"] if existing_reg else False)
    )

    values: dict[str, Any] = {
        "updated_at": now,
        "owner_email": resolved_email,
        "owner_email_verified": email_verified,
    }
    direct_cols = (
        "owner_full_name",
        "owner_mobile",
        "owner_designation",
        "owner_alt_contact",
        "business_display_name",
        "legal_business_name",
        "industry_category",
        "business_description",
        "logo_storage_path",
        "gst_registered",
        "gstin",
        "gst_state_code",
        "composition_scheme",
        "billing_same_as_principal",
        "financial_year",
        "base_currency",
        "accuracy_confirmed",
        "terms_accepted",
        "privacy_acknowledged",
        "consent_version",
    )
    for col in direct_cols:
        if col in fields:
            values[col] = fields[col]
    for enum_col in (
        "business_type",
        "business_constitution",
        "accounting_basis",
        "filing_frequency",
    ):
        if enum_col in fields:
            raw_enum = fields[enum_col]
            values[enum_col] = raw_enum.value if hasattr(raw_enum, "value") else raw_enum

    if "principal_address" in fields:
        values["principal_address"] = (
            payload.principal_address.model_dump(mode="json")
            if payload.principal_address is not None
            else None
        )
    if "billing_address" in fields:
        values["billing_address"] = (
            payload.billing_address.model_dump(mode="json")
            if payload.billing_address is not None
            else None
        )
    if "pan" in fields:
        if payload.pan is None:
            values["pan_masked"] = None
            values["pan_sha256"] = None
        else:
            from backend.rules.gst.onboarding_rules import mask_pan

            values["pan_masked"] = mask_pan(payload.pan)
            values["pan_sha256"] = hash_pan(payload.pan)

    # Clear GSTIN/composition cleanly when caller explicitly switches gst_registered -> False.
    if fields.get("gst_registered") is False:
        values.setdefault("gstin", None)
        values["composition_scheme"] = False
        values.setdefault("filing_frequency", "none")

    if existing_reg is None:
        reg_id = uuid4()
        insert_values: dict[str, Any] = {
            "id": reg_id,
            "user_id": identity.user_id,
            "organization_id": None,
            "status": OnboardingRegistrationStatus.draft.value,
            "owner_full_name": values.get("owner_full_name") or identity.full_name,
            "owner_email": resolved_email,
            "owner_email_verified": email_verified,
            "composition_scheme": bool(values.get("composition_scheme", False)),
            "billing_same_as_principal": bool(values.get("billing_same_as_principal", True)),
            "financial_year": values.get("financial_year") or current_indian_financial_year(now),
            "base_currency": values.get("base_currency") or "INR",
            "accuracy_confirmed": bool(values.get("accuracy_confirmed", False)),
            "terms_accepted": bool(values.get("terms_accepted", False)),
            "privacy_acknowledged": bool(values.get("privacy_acknowledged", False)),
            "created_at": now,
            **values,
        }
        try:
            row = (
                (
                    await session.execute(
                        sa.insert(business_registrations_table)
                        .values(**insert_values)
                        .returning(business_registrations_table)
                    )
                )
                .mappings()
                .one()
            )
        except IntegrityError as exc:
            raise _translate_integrity_error(exc) from exc
    else:
        row = (
            (
                await session.execute(
                    sa.update(business_registrations_table)
                    .where(business_registrations_table.c.id == existing_reg["id"])
                    .values(**values)
                    .returning(business_registrations_table)
                )
            )
            .mappings()
            .one()
        )

    return _row_to_registration_out(
        row, lifecycle_state=OnboardingLifecycleState.onboarding_in_progress
    )


async def submit_business_registration(
    session: AsyncSession,
    *,
    identity: VerifiedJwtIdentity,
    payload: RegistrationSubmitRequest,
) -> OnboardingSubmitResponse:
    """Atomically provision one client organization, owner profile, and initial setup."""
    if identity.auth_provider != "dev" and not identity.email_verified:
        raise ForbiddenError(
            "Verify your email address before creating a business organization.",
            code="EMAIL_VERIFICATION_REQUIRED",
        )
    await _acquire_user_onboarding_lock(session, user_id=identity.user_id)

    from backend.db.memberships import (
        has_organization_memberships_table,
        list_user_memberships,
    )
    from backend.schemas.membership import BusinessRole

    has_client_membership = False
    if await has_organization_memberships_table(session):
        mem_coll = await list_user_memberships(
            session, user_id=identity.user_id, include_inactive=True
        )
        if any(m.role == BusinessRole.reviewer for m in mem_coll.memberships):
            raise ForbiddenError("Staff accounts cannot self-register a business organization.")
        has_client_membership = any(m.role == BusinessRole.client for m in mem_coll.memberships)

    # Recompute authoritative GST/state/frequency & payload hash inside tx.
    norm_gstin, effective_state, effective_freq = validate_onboarding_gst_rules(
        gst_registered=payload.gst_registered,
        gstin=payload.gstin,
        gst_state_code=payload.gst_state_code,
        composition_scheme=payload.composition_scheme,
        filing_frequency=payload.filing_frequency.value if payload.filing_frequency else None,
        principal_state_code=payload.principal_address.state_code,
        pan=payload.pan,
    )
    resolved_email = (
        identity.email
        if identity.email_verified and identity.email
        else (payload.owner_email or identity.email)
    )
    if not resolved_email:
        raise ConflictError(
            "A verified contact email is required before completing registration.",
            code="CONTACT_EMAIL_REQUIRED",
        )
    if (
        identity.email_verified
        and identity.email
        and payload.owner_email
        and payload.owner_email != identity.email
    ):
        raise ForbiddenError(
            "Verified sign-in email cannot be substituted during self-registration."
        )

    payload_copy = payload.model_copy(
        update={
            "owner_email": resolved_email,
            "gstin": norm_gstin,
            "gst_state_code": effective_state,
        }
    )
    payload_hash = _compute_payload_hash(payload_copy)

    profile = await _fetch_profile_row(session, user_id=identity.user_id, for_update=True)
    reg_row = await _fetch_registration_row(session, user_id=identity.user_id, for_update=True)

    # Idempotent replay / conflict checks for an already-completed or restricted user.
    if profile is not None:
        role_val = str(profile["role"])
        if role_val in (Role.reviewer.value, Role.admin.value):
            raise ForbiddenError("Staff accounts cannot self-register a business organization.")
        if not bool(profile["is_active"]):
            raise ForbiddenError("Inactive accounts cannot complete business registration.")

        if (
            reg_row is not None
            and reg_row["status"] == OnboardingRegistrationStatus.completed.value
            and reg_row["submission_idempotency_key"] == payload.idempotency_key
        ):
            if reg_row["submission_payload_hash"] != payload_hash:
                raise ConflictError(
                    "Idempotency key was already used with different registration details.",
                    code="IDEMPOTENCY_CONFLICT",
                )
            org_row = await _fetch_client_row_by_id(
                session, organization_id=reg_row["organization_id"]
            )
            if org_row is None:
                raise ConflictError(
                    "Completed registration organization record is unavailable; run recovery.",
                    code="RECOVERY_REQUIRED",
                )
            reg_out = _row_to_registration_out(
                reg_row, lifecycle_state=OnboardingLifecycleState.onboarding_completed
            )
            return OnboardingSubmitResponse(
                lifecycle_state=OnboardingLifecycleState.onboarding_completed,
                registration=reg_out,
                client=_row_to_client(org_row),
                organization_id=org_row["id"],
                auth_me_refresh_required=True,
                idempotent_replay=True,
                welcome_message=f"Welcome to {org_row['name']}. Your RELAY workspace is ready.",
                redirect_to="/app",
            )

        if reg_row is not None and reg_row["submission_idempotency_key"]:
            # If user re-submits with a new key after owning a business -> 1-account conflict.
            raise ConflictError(
                "This account already owns a RELAY business organization "
                "(one account = one business).",
                code="ACCOUNT_ALREADY_OWNS_BUSINESS",
            )
        raise ConflictError(
            "This account already has an active client profile and business workspace "
            "(one account = one business).",
            code="ACCOUNT_ALREADY_OWNS_BUSINESS",
        )

    if has_client_membership:
        raise ConflictError(
            "This account already owns a RELAY business organization (one account = one business).",
            code="ACCOUNT_ALREADY_OWNS_BUSINESS",
        )

    if reg_row is not None:
        reg_status = OnboardingRegistrationStatus(str(reg_row["status"]))
        if reg_status == OnboardingRegistrationStatus.blocked:
            raise ForbiddenError(
                reg_row["blocked_reason"] or "Onboarding is blocked for this account."
            )
        if reg_status in (
            OnboardingRegistrationStatus.completed,
            OnboardingRegistrationStatus.submitting,
        ):
            raise ConflictError(
                "An interrupted or completed registration exists for this account. "
                "Call recovery first.",
                code="RECOVERY_REQUIRED",
            )

    existing_owner_client = await _fetch_client_row_by_owner(
        session, user_id=identity.user_id, for_update=True
    )
    if existing_owner_client is not None:
        raise ConflictError(
            "This user already owns an organization row. Call onboarding recovery.",
            code="RECOVERY_REQUIRED",
        )

    # Proactive conflict checks for clearer UX errors before PostgreSQL constraint catch.
    if norm_gstin is not None:
        dup_gstin = (
            await session.execute(
                sa.select(clients_table.c.id).where(clients_table.c.gstin == norm_gstin)
            )
        ).first()
        if dup_gstin is not None:
            raise ConflictError(
                "A business organization with this GSTIN is already registered on RELAY. "
                "Duplicate registrations for the same GSTIN are blocked under the "
                "one-account-one-business policy.",
                code="GSTIN_ALREADY_REGISTERED",
            )

    dup_email = (
        await session.execute(
            sa.select(user_profiles_table.c.id).where(
                sa.func.lower(user_profiles_table.c.email) == resolved_email.lower()
            )
        )
    ).first()
    if dup_email is not None:
        raise ConflictError(
            "This email address is already linked to another RELAY profile.",
            code="EMAIL_ALREADY_REGISTERED",
        )

    now = utcnow()
    org_id = uuid4()

    try:
        client_row = (
            (
                await session.execute(
                    sa.insert(onboarding_clients_table)
                    .values(
                        id=org_id,
                        name=payload.business_display_name,
                        gstin=norm_gstin,
                        state_code=effective_state,
                        business_type=payload.business_type.value,
                        filing_frequency=effective_freq,
                        is_active=True,
                        owner_user_id=identity.user_id,
                        created_at=now,
                        updated_at=now,
                    )
                    .returning(onboarding_clients_table)
                )
            )
            .mappings()
            .one()
        )

        await session.execute(
            sa.insert(user_profiles_table).values(
                id=identity.user_id,
                organization_id=org_id,
                role=Role.client.value,
                display_name=payload.owner_full_name,
                email=resolved_email.lower(),
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )

        from backend.db.memberships import (
            create_organization_membership,
            has_organization_memberships_table,
        )
        from backend.schemas.membership import BusinessRole, MembershipStatus

        if await has_organization_memberships_table(session):
            await create_organization_membership(
                session,
                user_id=identity.user_id,
                organization_id=org_id,
                role=BusinessRole.client,
                is_owner=True,
                status=MembershipStatus.active,
                granted_by=None,
                sync_client_owner=False,
                now=now,
            )

        # Initialize standard Indian SMB Chart of Accounts and open period atomically.
        await seed_default_chart_of_accounts(session, organization_id=org_id, currency="INR")
        await create_financial_period(
            session,
            organization_id=org_id,
            payload=FinancialPeriodCreate(period_code=current_period_code(now)),
            actor_user_id=identity.user_id,
            actor_role=None,
        )

        reg_values: dict[str, Any] = {
            "organization_id": org_id,
            "status": OnboardingRegistrationStatus.completed.value,
            "submission_idempotency_key": payload.idempotency_key,
            "submission_payload_hash": payload_hash,
            "owner_full_name": payload.owner_full_name,
            "owner_email": resolved_email.lower(),
            "owner_email_verified": bool(identity.email_verified and identity.email),
            "owner_mobile": payload.owner_mobile,
            "owner_designation": payload.owner_designation,
            "owner_alt_contact": payload.owner_alt_contact,
            "business_display_name": payload.business_display_name,
            "legal_business_name": payload.legal_business_name,
            "business_type": payload.business_type.value,
            "industry_category": payload.industry_category,
            "business_constitution": payload.business_constitution.value,
            "business_description": payload.business_description,
            "logo_storage_path": payload.logo_storage_path,
            "gst_registered": payload.gst_registered,
            "gstin": norm_gstin,
            "gst_state_code": effective_state,
            "composition_scheme": payload.composition_scheme,
            "pan_masked": payload.pan_masked_value(),
            "pan_sha256": hash_pan(payload.pan),
            "principal_address": payload.principal_address.model_dump(mode="json"),
            "billing_same_as_principal": payload.billing_same_as_principal,
            "billing_address": (
                payload.billing_address.model_dump(mode="json")
                if payload.billing_address is not None
                else None
            ),
            "financial_year": payload.financial_year,
            "accounting_basis": payload.accounting_basis.value,
            "base_currency": payload.base_currency,
            "filing_frequency": effective_freq,
            "accuracy_confirmed": True,
            "terms_accepted": True,
            "privacy_acknowledged": True,
            "consent_version": payload.consent_version,
            "accepted_at": now,
            "completed_at": now,
            "last_error_code": None,
            "last_error_message": None,
            "updated_at": now,
        }

        if reg_row is None:
            reg_id = uuid4()
            saved_reg_row = (
                (
                    await session.execute(
                        sa.insert(business_registrations_table)
                        .values(id=reg_id, user_id=identity.user_id, created_at=now, **reg_values)
                        .returning(business_registrations_table)
                    )
                )
                .mappings()
                .one()
            )
        else:
            reg_id = reg_row["id"]
            saved_reg_row = (
                (
                    await session.execute(
                        sa.update(business_registrations_table)
                        .where(business_registrations_table.c.id == reg_id)
                        .values(**reg_values)
                        .returning(business_registrations_table)
                    )
                )
                .mappings()
                .one()
            )

        await record_runtime_audit_event(
            session,
            organization_id=org_id,
            actor_user_id=identity.user_id,
            actor_role=Role.client.value,
            event_type="onboarding.organization.provisioned",
            entity_type="business_registration",
            entity_id=reg_id,
            details={
                "business_display_name": payload.business_display_name,
                "business_type": payload.business_type.value,
                "gst_registered": payload.gst_registered,
                "gst_state_code": effective_state,
                "filing_frequency": effective_freq,
                "financial_year": payload.financial_year,
                "accounting_basis": payload.accounting_basis.value,
                "consent_version": payload.consent_version,
            },
        )
    except IntegrityError as exc:
        raise _translate_integrity_error(exc) from exc

    reg_out = _row_to_registration_out(
        saved_reg_row, lifecycle_state=OnboardingLifecycleState.onboarding_completed
    )
    client_out = _row_to_client(client_row)
    return OnboardingSubmitResponse(
        lifecycle_state=OnboardingLifecycleState.onboarding_completed,
        registration=reg_out,
        client=client_out,
        organization_id=client_out.id,
        auth_me_refresh_required=True,
        idempotent_replay=False,
        welcome_message=f"Welcome to {client_out.name}. Your RELAY workspace is ready.",
        redirect_to="/app",
    )


async def reconcile_onboarding_recovery(
    session: AsyncSession,
    *,
    identity: VerifiedJwtIdentity,
) -> OnboardingRecoveryResponse:
    """Reconcile interrupted provisioning safely without creating a duplicate organization."""
    await _acquire_user_onboarding_lock(session, user_id=identity.user_id)

    profile = await _fetch_profile_row(session, user_id=identity.user_id, for_update=True)
    reg_row = await _fetch_registration_row(session, user_id=identity.user_id, for_update=True)
    owner_client = await _fetch_client_row_by_owner(
        session, user_id=identity.user_id, for_update=True
    )

    if profile is None:
        from backend.db.memberships import (
            has_organization_memberships_table,
            list_user_memberships,
        )
        from backend.schemas.membership import BusinessRole

        if await has_organization_memberships_table(session):
            mem_collection = await list_user_memberships(
                session, user_id=identity.user_id, include_inactive=True
            )
            if any(m.role == BusinessRole.reviewer for m in mem_collection.memberships):
                return OnboardingStatusOut(
                    lifecycle_state=OnboardingLifecycleState.inactive_or_blocked,
                    user_id=identity.user_id,
                    verified_email=identity.email,
                    email_verified=identity.email_verified,
                    suggested_full_name=identity.full_name,
                    has_profile=False,
                    role=Role.reviewer,
                    is_active=True,
                    organization_id=None,
                    client=None,
                    registration=None,
                    can_register=False,
                    recovery_available=False,
                    redirect_to="/app",
                    message=(
                        "Reviewer accounts use organization memberships and cannot "
                        "self-register a client business."
                    ),
                )

    if profile is not None:
        if not bool(profile["is_active"]) or str(profile["role"]) in (
            Role.reviewer.value,
            Role.admin.value,
        ):
            reg_out = (
                _row_to_registration_out(
                    reg_row, lifecycle_state=OnboardingLifecycleState.inactive_or_blocked
                )
                if reg_row
                else None
            )
            return OnboardingRecoveryResponse(
                lifecycle_state=OnboardingLifecycleState.inactive_or_blocked,
                recovered=False,
                client=None,
                organization_id=None,
                registration=reg_out,
                message="Account is inactive or a firm staff profile; recovery not applicable.",
            )

        org_id: UUID | None = profile["organization_id"]
        if org_id is None:
            return OnboardingRecoveryResponse(
                lifecycle_state=OnboardingLifecycleState.inactive_or_blocked,
                recovered=False,
                message="Client profile is missing organization scope.",
            )
        client_row = await _fetch_client_row_by_id(session, organization_id=org_id)
        if client_row is None or not bool(client_row["is_active"]):
            return OnboardingRecoveryResponse(
                lifecycle_state=OnboardingLifecycleState.inactive_or_blocked,
                recovered=False,
                message="Provisioned organization is missing or inactive.",
            )

        from backend.db.memberships import (
            create_organization_membership,
            get_active_membership_for_org,
            has_organization_memberships_table,
        )
        from backend.schemas.membership import BusinessRole, MembershipStatus

        if await has_organization_memberships_table(session):
            existing_mem = await get_active_membership_for_org(
                session,
                user_id=identity.user_id,
                organization_id=org_id,
            )
            if existing_mem is None:
                await create_organization_membership(
                    session,
                    user_id=identity.user_id,
                    organization_id=org_id,
                    role=BusinessRole.client,
                    is_owner=True,
                    status=MembershipStatus.active,
                    granted_by=None,
                    sync_client_owner=(owner_client is None),
                )

        # Ensure initial COA & period exist (idempotent) + reconcile registration row if needed.
        existing_acct = (
            await session.execute(
                sa.select(accounts_table.c.id)
                .where(accounts_table.c.organization_id == org_id)
                .limit(1)
            )
        ).first()
        if existing_acct is None:
            await seed_default_chart_of_accounts(session, organization_id=org_id, currency="INR")

        existing_period = (
            await session.execute(
                sa.select(financial_periods_table.c.id)
                .where(financial_periods_table.c.organization_id == org_id)
                .limit(1)
            )
        ).first()
        if existing_period is None:
            await create_financial_period(
                session,
                organization_id=org_id,
                payload=FinancialPeriodCreate(period_code=current_period_code()),
                actor_user_id=identity.user_id,
                actor_role=None,
            )

        updated_reg = reg_row
        if (
            reg_row is not None
            and str(reg_row["status"]) != OnboardingRegistrationStatus.completed.value
        ):
            now = utcnow()
            updated_reg = (
                (
                    await session.execute(
                        sa.update(business_registrations_table)
                        .where(business_registrations_table.c.id == reg_row["id"])
                        .values(
                            organization_id=org_id,
                            status=OnboardingRegistrationStatus.completed.value,
                            completed_at=reg_row["completed_at"] or now,
                            updated_at=now,
                        )
                        .returning(business_registrations_table)
                    )
                )
                .mappings()
                .one()
            )
        reg_out = (
            _row_to_registration_out(
                updated_reg, lifecycle_state=OnboardingLifecycleState.onboarding_completed
            )
            if updated_reg
            else None
        )
        return OnboardingRecoveryResponse(
            lifecycle_state=OnboardingLifecycleState.onboarding_completed,
            recovered=True,
            client=_row_to_client(client_row),
            organization_id=client_row["id"],
            registration=reg_out,
            message="Recovered completed business workspace.",
        )

    # No profile yet: repair orphan client link or reset interrupted 'submitting' draft.
    if owner_client is not None:
        org_id = owner_client["id"]
        now = utcnow()
        owner_name = reg_row["owner_full_name"] if reg_row else owner_client["name"]
        owner_email = (reg_row["owner_email"] if reg_row else None) or (
            identity.email if identity.email else None
        )
        await session.execute(
            sa.insert(user_profiles_table).values(
                id=identity.user_id,
                organization_id=org_id,
                role=Role.client.value,
                display_name=owner_name,
                email=owner_email.lower() if isinstance(owner_email, str) else None,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        await seed_default_chart_of_accounts(session, organization_id=org_id, currency="INR")
        existing_period = (
            await session.execute(
                sa.select(financial_periods_table.c.id)
                .where(financial_periods_table.c.organization_id == org_id)
                .limit(1)
            )
        ).first()
        if existing_period is None:
            await create_financial_period(
                session,
                organization_id=org_id,
                payload=FinancialPeriodCreate(period_code=current_period_code(now)),
                actor_user_id=identity.user_id,
                actor_role=None,
            )
        updated_reg = None
        if reg_row is not None:
            updated_reg = (
                (
                    await session.execute(
                        sa.update(business_registrations_table)
                        .where(business_registrations_table.c.id == reg_row["id"])
                        .values(
                            organization_id=org_id,
                            status=OnboardingRegistrationStatus.completed.value,
                            completed_at=now,
                            updated_at=now,
                        )
                        .returning(business_registrations_table)
                    )
                )
                .mappings()
                .one()
            )
        await record_runtime_audit_event(
            session,
            organization_id=org_id,
            actor_user_id=identity.user_id,
            actor_role=Role.client.value,
            event_type="onboarding.recovery.reconciled",
            entity_type="business_registration",
            entity_id=(updated_reg["id"] if updated_reg else org_id),
            details={"organization_id": str(org_id)},
        )
        return OnboardingRecoveryResponse(
            lifecycle_state=OnboardingLifecycleState.onboarding_completed,
            recovered=True,
            client=_row_to_client(owner_client),
            organization_id=org_id,
            registration=(
                _row_to_registration_out(
                    updated_reg, lifecycle_state=OnboardingLifecycleState.onboarding_completed
                )
                if updated_reg
                else None
            ),
            message="Recovered interrupted provisioning and linked your owner profile.",
        )

    if reg_row is not None and str(reg_row["status"]) in (
        OnboardingRegistrationStatus.submitting.value,
        OnboardingRegistrationStatus.completed.value,
    ):
        now = utcnow()
        reset_row = (
            (
                await session.execute(
                    sa.update(business_registrations_table)
                    .where(business_registrations_table.c.id == reg_row["id"])
                    .values(
                        status=OnboardingRegistrationStatus.draft.value,
                        organization_id=None,
                        completed_at=None,
                        last_error_code="RECOVERED_TO_DRAFT",
                        last_error_message="Interrupted attempt reset safely to draft for retry.",
                        updated_at=now,
                    )
                    .returning(business_registrations_table)
                )
            )
            .mappings()
            .one()
        )
        return OnboardingRecoveryResponse(
            lifecycle_state=OnboardingLifecycleState.onboarding_in_progress,
            recovered=True,
            registration=_row_to_registration_out(
                reset_row, lifecycle_state=OnboardingLifecycleState.onboarding_in_progress
            ),
            message="Reset interrupted onboarding attempt to draft. Review and submit again.",
        )

    return OnboardingRecoveryResponse(
        lifecycle_state=OnboardingLifecycleState.authenticated_unregistered,
        recovered=False,
        registration=(
            _row_to_registration_out(
                reg_row, lifecycle_state=OnboardingLifecycleState.onboarding_in_progress
            )
            if reg_row
            else None
        ),
        message="No interrupted onboarding recovery needed.",
    )
