"""Focused regression tests for Medium-severity audit remediations M1-M4."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from backend.auth.dependencies import (
    DEV_CLIENT_USER_ID,
    DEV_ORGANIZATION_ID,
    DEV_REVIEWER_USER_ID,
    get_db_session,
    get_optional_db_session,
)
from backend.core.errors import BadRequestError, ConflictError
from backend.db.bookkeeping.masters import (
    create_financial_period,
    seed_default_chart_of_accounts,
)
from backend.db.bookkeeping.tables import (
    accounting_expenses_table,
    bookkeeping_review_items_table,
)
from backend.db.documents import clients_table, user_profiles_table
from backend.db.memberships import (
    create_organization_membership,
    transfer_organization_ownership,
)
from backend.db.runtime.reviews import (
    create_or_get_review_item,
    decide_review_item,
    request_review_changes,
    request_review_information,
    sync_approved_posting_review,
)
from backend.db.runtime.tables import review_items_table
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountingInvoiceCreate,
    AccountingInvoiceLineInput,
    ExpenseClassification,
    ExpenseCreate,
    ExpenseWorkflowStatus,
    FinancialPeriodCreate,
)
from backend.schemas.bookkeeping import PartyInfo
from backend.schemas.membership import BusinessRole
from backend.schemas.reviews import ReviewCategory, ReviewChangeFieldSpec
from backend.schemas.shared.enums import ReviewStatus
from backend.schemas.shared.reviews import ReviewDecision
from backend.services.bookkeeping.accounting import (
    approve_accounting_expense,
    create_accounting_expense,
    create_accounting_invoice,
)
from scripts.migrate import DEFAULT_MIGRATIONS_DIR
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite
from tests.test_phase3_invitations import (
    _build_prod_client,
    _generate_ec_keypair,
    _sign_es256,
)


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _new_membership_session() -> SqliteAsyncSession:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    for mig in (
        "20261204073500_sanjeet_staff_organization_memberships.sql",
        "20261204100000_sanjeet_self_service_business_onboarding.sql",
        "20261205180000_sanjeet_identity_and_organization_memberships.sql",
    ):
        sql = (DEFAULT_MIGRATIONS_DIR / mig).read_text(encoding="utf-8")
        session.conn.executescript(_convert_ddl_for_sqlite(sql))
    session.conn.execute("ALTER TABLE organization_memberships ADD COLUMN permissions TEXT NULL")
    return session


async def _seed_bookkeeping_org(
    session: SqliteAsyncSession, *, period: str = "2026-12"
) -> tuple[UUID, UUID, UUID, UUID]:
    org_id = DEV_ORGANIZATION_ID
    client_id = DEV_CLIENT_USER_ID
    reviewer_a = DEV_REVIEWER_USER_ID
    reviewer_b = uuid4()
    now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    async with session.begin():
        await session.execute(
            sa.insert(clients_table).values(
                id=org_id,
                name="M-Series Audit Traders",
                gstin=_gstin("29AABCA1234A1Z"),
                state_code="29",
                business_type="pvt_ltd",
                filing_frequency="monthly",
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )
        await session.execute(
            sa.insert(user_profiles_table).values(
                [
                    {
                        "id": client_id,
                        "organization_id": org_id,
                        "role": "client",
                        "display_name": "Org Client",
                        "email": "client@mseries.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": reviewer_a,
                        "organization_id": None,
                        "role": "reviewer",
                        "display_name": "Reviewer A",
                        "email": "rev-a@mseries.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": reviewer_b,
                        "organization_id": None,
                        "role": "reviewer",
                        "display_name": "Reviewer B",
                        "email": "rev-b@mseries.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                ]
            )
        )
        await seed_default_chart_of_accounts(session, organization_id=org_id, currency="INR")
        await create_financial_period(
            session,
            organization_id=org_id,
            payload=FinancialPeriodCreate(period_code=period),
            actor_user_id=reviewer_a,
            actor_role="reviewer",
        )
    return org_id, client_id, reviewer_a, reviewer_b


def _build_m1_prod_client(session: SqliteAsyncSession, jwk: dict[str, Any]) -> TestClient:
    client = _build_prod_client(session, jwk=jwk)

    async def _override_opt_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    client.app.dependency_overrides[get_db_session] = _override_opt_db  # type: ignore[attr-defined]
    client.app.dependency_overrides[get_optional_db_session] = _override_opt_db  # type: ignore[attr-defined]
    return client


# ---------------------------------------------------------------------------
# M1: PATCH /api/v1/auth/business-profile requires active client owner or org admin
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_m1_business_profile_requires_client_owner_and_updates_on_transfer() -> None:
    session = _new_membership_session()
    priv, jwk = _generate_ec_keypair()
    org_a = uuid4()
    org_b = uuid4()
    owner_a = uuid4()
    non_owner_client_a = uuid4()
    reviewer_a = uuid4()
    admin_a = uuid4()
    owner_b = uuid4()
    now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    try:
        async with session.begin():
            await session.execute(
                sa.insert(clients_table).values(
                    [
                        {
                            "id": org_a,
                            "name": "Alpha Manufacturing",
                            "gstin": _gstin("27AABCA1111A1Z"),
                            "state_code": "27",
                            "business_type": "pvt_ltd",
                            "filing_frequency": "monthly",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": org_b,
                            "name": "Beta Services",
                            "gstin": _gstin("29AABCB2222B1Z"),
                            "state_code": "29",
                            "business_type": "llp",
                            "filing_frequency": "monthly",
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
                            "id": owner_a,
                            "organization_id": org_a,
                            "role": "client",
                            "display_name": "Owner A",
                            "email": "ownera@alpha.in",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": non_owner_client_a,
                            "organization_id": org_a,
                            "role": "client",
                            "display_name": "Team Member A",
                            "email": "membera@alpha.in",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": reviewer_a,
                            "organization_id": None,
                            "role": "reviewer",
                            "display_name": "Reviewer A",
                            "email": "reva@firm.in",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": admin_a,
                            "organization_id": None,
                            "role": "admin",
                            "display_name": "Admin A",
                            "email": "admina@firm.in",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                        {
                            "id": owner_b,
                            "organization_id": org_b,
                            "role": "client",
                            "display_name": "Owner B",
                            "email": "ownerb@beta.in",
                            "is_active": True,
                            "created_at": now,
                            "updated_at": now,
                        },
                    ]
                )
            )
            await create_organization_membership(
                session,
                user_id=owner_a,
                organization_id=org_a,
                role=BusinessRole.client,
                is_owner=True,
                granted_by=None,
            )
            await create_organization_membership(
                session,
                user_id=non_owner_client_a,
                organization_id=org_a,
                role=BusinessRole.client,
                is_owner=False,
                granted_by=owner_a,
            )
            await create_organization_membership(
                session,
                user_id=reviewer_a,
                organization_id=org_a,
                role=BusinessRole.reviewer,
                is_owner=False,
                granted_by=owner_a,
            )
            await session.execute(
                sa.text(
                    "INSERT INTO staff_organization_memberships "
                    "(id, user_id, staff_role, organization_id, is_active, granted_by, "
                    "created_at, updated_at) VALUES (:id, :uid, 'admin', :org_id, 1, :gb, :ca, :ua)"
                ),
                {
                    "id": str(uuid4()),
                    "uid": str(admin_a),
                    "org_id": str(org_a),
                    "gb": str(owner_a),
                    "ca": now.isoformat(),
                    "ua": now.isoformat(),
                },
            )
            await create_organization_membership(
                session,
                user_id=owner_b,
                organization_id=org_b,
                role=BusinessRole.client,
                is_owner=True,
                granted_by=None,
            )

        client = _build_m1_prod_client(session, jwk)
        owner_a_jwt = _sign_es256(priv, sub=owner_a, email="ownera@alpha.in")
        non_owner_jwt = _sign_es256(priv, sub=non_owner_client_a, email="membera@alpha.in")
        reviewer_jwt = _sign_es256(priv, sub=reviewer_a, email="reva@firm.in")
        admin_jwt = _sign_es256(priv, sub=admin_a, email="admina@firm.in")

        # Non-owner client member is denied (403)
        res_non_owner = client.patch(
            "/api/v1/auth/business-profile",
            headers={"Authorization": f"Bearer {non_owner_jwt}"},
            json={"name": "Unauthorized Rename"},
        )
        assert res_non_owner.status_code == 403

        # Reviewer is denied (403)
        res_reviewer = client.patch(
            "/api/v1/auth/business-profile",
            headers={
                "Authorization": f"Bearer {reviewer_jwt}",
                "X-Organization-Id": str(org_a),
            },
            json={"name": "Reviewer Rename"},
        )
        assert res_reviewer.status_code == 403

        # Client owner succeeds on own organization (200)
        res_owner = client.patch(
            "/api/v1/auth/business-profile",
            headers={"Authorization": f"Bearer {owner_a_jwt}"},
            json={"name": "Alpha Manufacturing Renamed"},
        )
        assert res_owner.status_code == 200
        assert res_owner.json()["client"]["name"] == "Alpha Manufacturing Renamed"

        # Cross-organization header attempt fails closed (403)
        res_cross = client.patch(
            "/api/v1/auth/business-profile",
            headers={
                "Authorization": f"Bearer {owner_a_jwt}",
                "X-Organization-Id": str(org_b),
            },
            json={"name": "Hijack Beta"},
        )
        assert res_cross.status_code == 403

        # Legacy Role.admin accounts fail closed (403) once M16 organization_memberships is active
        res_admin = client.patch(
            "/api/v1/auth/business-profile",
            headers={
                "Authorization": f"Bearer {admin_jwt}",
                "X-Organization-Id": str(org_a),
            },
            json={"name": "Alpha Admin Renamed"},
        )
        assert res_admin.status_code == 403

        # After ownership transfer, former owner loses permission and new owner gains it
        async with session.begin():
            await transfer_organization_ownership(
                session,
                organization_id=org_a,
                current_owner_user_id=owner_a,
                new_owner_user_id=non_owner_client_a,
            )

        res_old_owner = client.patch(
            "/api/v1/auth/business-profile",
            headers={"Authorization": f"Bearer {owner_a_jwt}"},
            json={"name": "Former Owner Attempt"},
        )
        assert res_old_owner.status_code == 403

        res_new_owner = client.patch(
            "/api/v1/auth/business-profile",
            headers={"Authorization": f"Bearer {non_owner_jwt}"},
            json={"name": "New Owner Alpha"},
        )
        assert res_new_owner.status_code == 200
        assert res_new_owner.json()["client"]["name"] == "New Owner Alpha"
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# M2: Rejected expense cannot be directly re-approved
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_m2_rejected_expense_cannot_be_reapproved() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        org_id, client_id, reviewer_a, _ = await _seed_bookkeeping_org(session)
        async with session.begin():
            created = await create_accounting_expense(
                session,
                organization_id=org_id,
                payload=ExpenseCreate(
                    vendor_name="Stationery Emporium",
                    expense_date=date(2026, 12, 10),
                    taxable_amount=Decimal("500.00"),
                    cgst_amount=Decimal("45.00"),
                    sgst_amount=Decimal("45.00"),
                    total_amount=Decimal("590.00"),
                    expense_classification=ExpenseClassification.business,
                    period="2026-12",
                ),
                actor_user_id=client_id,
                actor_role="client",
            )
            await session.execute(
                sa.update(accounting_expenses_table)
                .where(accounting_expenses_table.c.id == created.id)
                .values(workflow_status=ExpenseWorkflowStatus.rejected.value)
            )

        with pytest.raises(ConflictError, match="Rejected expense"):
            async with session.begin():
                await approve_accounting_expense(
                    session,
                    organization_id=org_id,
                    expense_id=created.id,
                    actor_user_id=reviewer_a,
                    actor_role="reviewer",
                )

        # Control: non-rejected expense can still be approved normally
        async with session.begin():
            valid_exp = await create_accounting_expense(
                session,
                organization_id=org_id,
                payload=ExpenseCreate(
                    vendor_name="Valid Cloud Hosting",
                    expense_date=date(2026, 12, 11),
                    taxable_amount=Decimal("1000.00"),
                    cgst_amount=Decimal("90.00"),
                    sgst_amount=Decimal("90.00"),
                    total_amount=Decimal("1180.00"),
                    expense_classification=ExpenseClassification.business,
                    period="2026-12",
                ),
                actor_user_id=client_id,
                actor_role="client",
            )
        async with session.begin():
            approved_exp = await approve_accounting_expense(
                session,
                organization_id=org_id,
                expense_id=valid_exp.id,
                actor_user_id=reviewer_a,
                actor_role="reviewer",
            )
        assert approved_exp.workflow_status == ExpenseWorkflowStatus.approved
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# M3: sync_approved_posting_review blocks unresolved changes/info requests & stays idempotent
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_m3_sync_approved_posting_review_blocks_open_change_requests_and_is_idempotent() -> (
    None
):
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        org_id, client_id, reviewer_a, reviewer_b = await _seed_bookkeeping_org(session)
        async with session.begin():
            inv_a = await create_accounting_invoice(
                session,
                organization_id=org_id,
                payload=AccountingInvoiceCreate(
                    direction="purchase",
                    invoice_number="M3-PINV-1",
                    invoice_date=date(2026, 12, 10),
                    party=PartyInfo(name="Vendor M3", state_code="29"),
                    taxable_total=Decimal("1000.00"),
                    cgst_total=Decimal("90.00"),
                    sgst_total=Decimal("90.00"),
                    igst_total=Decimal("0.00"),
                    grand_total=Decimal("1180.00"),
                    period="2026-12",
                    lines=[
                        AccountingInvoiceLineInput(
                            description="Supplies",
                            quantity=Decimal("1.00"),
                            unit_price=Decimal("1000.00"),
                            taxable_value=Decimal("1000.00"),
                            gst_rate=Decimal("18.00"),
                            cgst=Decimal("90.00"),
                            sgst=Decimal("90.00"),
                        )
                    ],
                ),
                actor_user_id=client_id,
                actor_role="client",
            )
            rev_changes, _ = await create_or_get_review_item(
                session,
                organization_id=org_id,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=inv_a.id,
                kind="accounting_invoice_posting_approval",
                review_category=ReviewCategory.invoice_approval,
                summary="Post M3-PINV-1",
                evidence={},
                suggested_action="approve",
                proposed_payload={"invoice_id": str(inv_a.id), "grand_total": "1180.00"},
                requested_by=client_id,
            )
            await request_review_changes(
                session,
                organization_id=org_id,
                review_id=rev_changes["id"],
                reviewer_id=reviewer_a,
                actor_role="reviewer",
                comments="Fix vendor GSTIN first",
                changes=[
                    ReviewChangeFieldSpec(
                        field="party_gstin",
                        reason="Missing GSTIN",
                        previous_value="",
                        requested_value="29AABCV1234A1Z5",
                    )
                ],
            )

        with pytest.raises(ConflictError, match="changes_requested"):
            async with session.begin():
                await sync_approved_posting_review(
                    session,
                    organization_id=org_id,
                    action_type="bookkeeping.post_invoice",
                    entity_type="accounting_invoice",
                    entity_id=inv_a.id,
                    summary="Post M3-PINV-1",
                    evidence={},
                    proposed_payload={"invoice_id": str(inv_a.id), "grand_total": "1180.00"},
                    decided_by=reviewer_b,
                    actor_role="reviewer",
                )

        # Ensure information_requested blocker also prevents bypass
        async with session.begin():
            inv_b = await create_accounting_invoice(
                session,
                organization_id=org_id,
                payload=AccountingInvoiceCreate(
                    direction="purchase",
                    invoice_number="M3-PINV-2",
                    invoice_date=date(2026, 12, 11),
                    party=PartyInfo(name="Vendor InfoReq", state_code="29"),
                    taxable_total=Decimal("500.00"),
                    cgst_total=Decimal("45.00"),
                    sgst_total=Decimal("45.00"),
                    igst_total=Decimal("0.00"),
                    grand_total=Decimal("590.00"),
                    period="2026-12",
                    lines=[
                        AccountingInvoiceLineInput(
                            description="Courier",
                            quantity=Decimal("1.00"),
                            unit_price=Decimal("500.00"),
                            taxable_value=Decimal("500.00"),
                            gst_rate=Decimal("18.00"),
                            cgst=Decimal("45.00"),
                            sgst=Decimal("45.00"),
                        )
                    ],
                ),
                actor_user_id=client_id,
                actor_role="client",
            )
            rev_info, _ = await create_or_get_review_item(
                session,
                organization_id=org_id,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=inv_b.id,
                kind="accounting_invoice_posting_approval",
                review_category=ReviewCategory.invoice_approval,
                summary="Post M3-PINV-2",
                evidence={},
                suggested_action="approve",
                proposed_payload={"invoice_id": str(inv_b.id), "grand_total": "590.00"},
                requested_by=client_id,
            )
            await request_review_information(
                session,
                organization_id=org_id,
                review_id=rev_info["id"],
                reviewer_id=reviewer_a,
                actor_role="reviewer",
                question="Please attach signed delivery challan",
                explanation="Signed delivery challan is needed for audit trail.",
                required_fields=["delivery_challan"],
            )

        with pytest.raises(ConflictError, match="information_requested"):
            async with session.begin():
                await sync_approved_posting_review(
                    session,
                    organization_id=org_id,
                    action_type="bookkeeping.post_invoice",
                    entity_type="accounting_invoice",
                    entity_id=inv_b.id,
                    summary="Post M3-PINV-2",
                    evidence={},
                    proposed_payload={"invoice_id": str(inv_b.id), "grand_total": "590.00"},
                    decided_by=reviewer_b,
                    actor_role="reviewer",
                )

        # Idempotency: pending promotion + repeated sync returns same unexpired approved review
        async with session.begin():
            inv_c = await create_accounting_invoice(
                session,
                organization_id=org_id,
                payload=AccountingInvoiceCreate(
                    direction="purchase",
                    invoice_number="M3-PINV-3",
                    invoice_date=date(2026, 12, 12),
                    party=PartyInfo(name="Vendor Idempotent", state_code="29"),
                    taxable_total=Decimal("200.00"),
                    cgst_total=Decimal("18.00"),
                    sgst_total=Decimal("18.00"),
                    igst_total=Decimal("0.00"),
                    grand_total=Decimal("236.00"),
                    period="2026-12",
                    lines=[
                        AccountingInvoiceLineInput(
                            description="Printer Ink",
                            quantity=Decimal("1.00"),
                            unit_price=Decimal("200.00"),
                            taxable_value=Decimal("200.00"),
                            gst_rate=Decimal("18.00"),
                            cgst=Decimal("18.00"),
                            sgst=Decimal("18.00"),
                        )
                    ],
                ),
                actor_user_id=client_id,
                actor_role="client",
            )
            payload_c = {"invoice_id": str(inv_c.id), "grand_total": "236.00"}
            first = await sync_approved_posting_review(
                session,
                organization_id=org_id,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=inv_c.id,
                summary="Post M3-PINV-3",
                evidence={},
                proposed_payload=payload_c,
                decided_by=reviewer_a,
                actor_role="reviewer",
            )
            second = await sync_approved_posting_review(
                session,
                organization_id=org_id,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=inv_c.id,
                summary="Post M3-PINV-3",
                evidence={},
                proposed_payload=payload_c,
                decided_by=reviewer_a,
                actor_role="reviewer",
            )
        assert second["id"] == first["id"]
        rows_c = (
            (
                await session.execute(
                    sa.select(review_items_table).where(review_items_table.c.entity_id == inv_c.id)
                )
            )
            .mappings()
            .all()
        )
        assert len(rows_c) == 1
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# M4: decide_review_item status='modified' fails closed on unsupported actions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_m4_decide_review_item_modified_fails_closed_for_unsupported_actions() -> None:
    session = SqliteAsyncSession(load_phase4=True, load_runtime=True)
    try:
        org_id, client_id, reviewer_a, _ = await _seed_bookkeeping_org(session)
        now = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
        bk_id = uuid4()
        unsupported_entity_id = uuid4()

        async with session.begin():
            await session.execute(
                sa.insert(bookkeeping_review_items_table).values(
                    id=bk_id,
                    organization_id=org_id,
                    entity_type="accounting_invoice",
                    entity_id=unsupported_entity_id,
                    kind="extraction_correction",
                    summary="Linked legacy bookkeeping review item",
                    evidence={},
                    suggested_action="review",
                    status="pending",
                    created_at=now,
                    updated_at=now,
                )
            )
            unsupported_rev, _ = await create_or_get_review_item(
                session,
                organization_id=org_id,
                action_type="tax.submit_return",
                entity_type="tax_return_draft",
                entity_id=unsupported_entity_id,
                kind="tax_return_submission",
                review_category=ReviewCategory.validation_exception,
                summary="Submit GSTR-1 return",
                evidence={},
                suggested_action="submit_return",
                proposed_payload={"period_code": "2026-12"},
                requested_by=client_id,
                bookkeeping_review_item_id=bk_id,
            )

        with pytest.raises(BadRequestError, match="does not support inline status='modified'"):
            async with session.begin():
                await decide_review_item(
                    session,
                    organization_id=org_id,
                    review_id=unsupported_rev["id"],
                    decided_by=reviewer_a,
                    actor_role="reviewer",
                    decision=ReviewDecision(
                        status=ReviewStatus.modified,
                        decision={"edits": {"period_code": "2027-01"}},
                    ),
                )

        # Positive control: supported bookkeeping.post_invoice modification succeeds
        async with session.begin():
            inv = await create_accounting_invoice(
                session,
                organization_id=org_id,
                payload=AccountingInvoiceCreate(
                    direction="purchase",
                    invoice_number="M4-OLD",
                    invoice_date=date(2026, 12, 10),
                    party=PartyInfo(name="Vendor M4", state_code="29"),
                    taxable_total=Decimal("100.00"),
                    cgst_total=Decimal("9.00"),
                    sgst_total=Decimal("9.00"),
                    igst_total=Decimal("0.00"),
                    grand_total=Decimal("118.00"),
                    period="2026-12",
                    lines=[
                        AccountingInvoiceLineInput(
                            description="Item",
                            quantity=Decimal("1.00"),
                            unit_price=Decimal("100.00"),
                            taxable_value=Decimal("100.00"),
                            gst_rate=Decimal("18.00"),
                            cgst=Decimal("9.00"),
                            sgst=Decimal("9.00"),
                        )
                    ],
                ),
                actor_user_id=client_id,
                actor_role="client",
            )
            inv_rev, _ = await create_or_get_review_item(
                session,
                organization_id=org_id,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=inv.id,
                kind="accounting_invoice_posting_approval",
                review_category=ReviewCategory.invoice_approval,
                summary="Post M4-OLD",
                evidence={},
                suggested_action="approve",
                proposed_payload={"invoice_id": str(inv.id)},
                requested_by=client_id,
            )

        async with session.begin():
            modified_item, _, _ = await decide_review_item(
                session,
                organization_id=org_id,
                review_id=inv_rev["id"],
                decided_by=reviewer_a,
                actor_role="reviewer",
                decision=ReviewDecision(
                    status=ReviewStatus.modified,
                    decision={"edits": {"invoice_number": "M4-FIXED", "reason": "Typo fix"}},
                ),
            )
        assert modified_item.status == ReviewStatus.modified
    finally:
        await session.close()
