"""Cross-endpoint regression tests for Dashboard HITL vs Bookkeeping review counts."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import sqlalchemy as sa

from backend.db.bookkeeping.masters import (
    create_financial_period,
    create_review_item,
    seed_default_chart_of_accounts,
)
from backend.db.memberships import create_organization_membership
from backend.db.runtime.reviews import create_or_get_review_item
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountingInvoiceCreate,
    AccountingInvoiceLineInput,
    BookkeepingReviewDecisionRequest,
    FinancialPeriodCreate,
)
from backend.schemas.bookkeeping import PartyInfo
from backend.schemas.membership import BusinessRole, ReviewerPermission
from backend.schemas.reviews import ReviewCategory, ReviewRiskLevel
from backend.services.bookkeeping.accounting import (
    create_accounting_invoice,
    resolve_bookkeeping_review,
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


def _new_session() -> SqliteAsyncSession:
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


async def test_review_count_consistency_across_periods_categories_and_roles() -> None:
    session = _new_session()
    priv, jwk = _generate_ec_keypair()
    org_a = uuid4()
    org_b = uuid4()
    owner_a = uuid4()
    rev_a = uuid4()
    now = datetime.now(UTC)

    try:
        for oid, name, prefix in (
            (org_a, "Review Count Org A", "29AABCA1111H1Z"),
            (org_b, "Review Count Org B", "27AABCB2222H1Z"),
        ):
            session.conn.execute(
                "INSERT INTO clients (id, name, gstin, state_code, business_type, "
                "filing_frequency, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'pvt_ltd', 'monthly', 1, ?, ?)",
                (str(oid), name, _gstin(prefix), prefix[:2], now.isoformat(), now.isoformat()),
            )
        session.conn.execute(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
            "is_active, created_at, updated_at) VALUES (?, ?, 'client', 'Owner A', ?, 1, ?, ?)",
            (str(owner_a), str(org_a), "owner@rc.test", now.isoformat(), now.isoformat()),
        )
        session.conn.execute(
            "INSERT INTO user_profiles (id, organization_id, role, display_name, email, "
            "is_active, created_at, updated_at) VALUES (?, NULL, 'reviewer', 'Rev A', ?, 1, ?, ?)",
            (str(rev_a), "rev@rc.test", now.isoformat(), now.isoformat()),
        )
        await create_organization_membership(
            session, user_id=owner_a, organization_id=org_a, role=BusinessRole.client, is_owner=True
        )
        await create_organization_membership(
            session,
            user_id=rev_a,
            organization_id=org_a,
            role=BusinessRole.reviewer,
            permissions=list(ReviewerPermission),
        )
        await seed_default_chart_of_accounts(session, organization_id=org_a)
        for pcode in ("2026-11", "2026-12", "2027-01"):
            await create_financial_period(
                session,
                organization_id=org_a,
                payload=FinancialPeriodCreate(period_code=pcode),
                actor_user_id=rev_a,
                actor_role="reviewer",
            )

        # Create invoices in 2026-11 (historical), 2026-12 (current), 2027-01 (future)
        inv_hist = await create_accounting_invoice(
            session,
            organization_id=org_a,
            payload=AccountingInvoiceCreate(
                direction="purchase",
                invoice_number="HIST-001",
                invoice_date=datetime(2026, 11, 15, tzinfo=UTC).date(),
                period="2026-11",
                party=PartyInfo(name="Vendor Hist", state_code="29"),
                lines=[
                    AccountingInvoiceLineInput(
                        description="Item",
                        quantity=Decimal("1"),
                        unit_price=Decimal("1000.00"),
                        taxable_value=Decimal("1000.00"),
                        gst_rate=Decimal("18.00"),
                        cgst=Decimal("90.00"),
                        sgst=Decimal("90.00"),
                        igst=Decimal("0.00"),
                    )
                ],
                taxable_total=Decimal("1000.00"),
                cgst_total=Decimal("90.00"),
                sgst_total=Decimal("90.00"),
                igst_total=Decimal("0.00"),
                grand_total=Decimal("1180.00"),
            ),
            actor_user_id=owner_a,
            actor_role="client",
        )
        inv_cur = await create_accounting_invoice(
            session,
            organization_id=org_a,
            payload=AccountingInvoiceCreate(
                direction="purchase",
                invoice_number="CUR-001",
                invoice_date=datetime(2026, 12, 5, tzinfo=UTC).date(),
                period="2026-12",
                party=PartyInfo(name="Vendor Cur", state_code="29"),
                lines=[
                    AccountingInvoiceLineInput(
                        description="Item",
                        quantity=Decimal("1"),
                        unit_price=Decimal("1000.00"),
                        taxable_value=Decimal("1000.00"),
                        gst_rate=Decimal("18.00"),
                        cgst=Decimal("90.00"),
                        sgst=Decimal("90.00"),
                        igst=Decimal("0.00"),
                    )
                ],
                taxable_total=Decimal("1000.00"),
                cgst_total=Decimal("90.00"),
                sgst_total=Decimal("90.00"),
                igst_total=Decimal("0.00"),
                grand_total=Decimal("1180.00"),
            ),
            actor_user_id=owner_a,
            actor_role="client",
        )
        inv_fut = await create_accounting_invoice(
            session,
            organization_id=org_a,
            payload=AccountingInvoiceCreate(
                direction="purchase",
                invoice_number="FUT-001",
                invoice_date=datetime(2027, 1, 10, tzinfo=UTC).date(),
                period="2027-01",
                party=PartyInfo(name="Vendor Fut", state_code="29"),
                lines=[
                    AccountingInvoiceLineInput(
                        description="Item",
                        quantity=Decimal("1"),
                        unit_price=Decimal("1000.00"),
                        taxable_value=Decimal("1000.00"),
                        gst_rate=Decimal("18.00"),
                        cgst=Decimal("90.00"),
                        sgst=Decimal("90.00"),
                        igst=Decimal("0.00"),
                    )
                ],
                taxable_total=Decimal("1000.00"),
                cgst_total=Decimal("90.00"),
                sgst_total=Decimal("90.00"),
                igst_total=Decimal("0.00"),
                grand_total=Decimal("1180.00"),
            ),
            actor_user_id=owner_a,
            actor_role="client",
        )
        # Keep only explicit pending bookkeeping_review_items so counts are exact
        await session.execute(sa.text("DELETE FROM bookkeeping_review_items"))
        rev_cur = await create_review_item(
            session,
            organization_id=org_a,
            entity_type="accounting_invoice",
            entity_id=inv_cur.id,
            kind="invoice_validation_exception",
            summary="Verify CUR-001 GSTIN",
            evidence={"period": "2026-12"},
            suggested_action="Review GSTIN",
        )
        await create_review_item(
            session,
            organization_id=org_a,
            entity_type="accounting_invoice",
            entity_id=inv_fut.id,
            kind="invoice_validation_exception",
            summary="Verify FUT-001",
            evidence={"period": "2027-01"},
            suggested_action="Review future invoice",
        )
        await session.commit()

        tok_client = _sign_es256(priv, sub=owner_a, email="owner@rc.test")
        tok_rev = _sign_es256(priv, sub=rev_a, email="rev@rc.test")
        h_cli = {"Authorization": f"Bearer {tok_client}"}
        h_rev = {"Authorization": f"Bearer {tok_rev}", "X-Organization-Id": str(org_a)}

        with _build_prod_client(session, jwk=jwk) as tc:
            # 1) 2026-12 has 1 bookkeeping review (fut 2027-01 excluded), 0 canonical HITL approvals
            for hdrs in (h_cli, h_rev):
                cs_dec = tc.get("/api/v1/bookkeeping/periods/2026-12/close-status", headers=hdrs)
                assert cs_dec.status_code == 200
                assert cs_dec.json()["pending_review_count"] == 1

                hq = tc.get("/api/v1/reviews/queue?status=pending&limit=5", headers=hdrs)
                assert hq.status_code == 200
                assert hq.json()["total"] == 0

            # 2) Future period 2027-01 sees both 2026-12 and 2027-01 bookkeeping reviews
            cs_jan = tc.get("/api/v1/bookkeeping/periods/2027-01/close-status", headers=h_cli)
            assert cs_jan.status_code == 200
            assert cs_jan.json()["pending_review_count"] == 2

            # 3) Historical period 2026-11 excludes future 2026-12 & 2027-01 items
            cs_nov = tc.get("/api/v1/bookkeeping/periods/2026-11/close-status", headers=h_cli)
            assert cs_nov.status_code == 200
            assert cs_nov.json()["pending_review_count"] == 0

            # Adding a historical 2026-11 review blocks both 2026-11 and 2026-12
            await create_review_item(
                session,
                organization_id=org_a,
                entity_type="accounting_invoice",
                entity_id=inv_hist.id,
                kind="invoice_validation_exception",
                summary="Verify HIST-001",
                evidence={"period": "2026-11"},
                suggested_action="Review historical invoice",
            )
            await session.commit()
            assert (
                tc.get("/api/v1/bookkeeping/periods/2026-11/close-status", headers=h_cli).json()[
                    "pending_review_count"
                ]
                == 1
            )
            assert (
                tc.get("/api/v1/bookkeeping/periods/2026-12/close-status", headers=h_cli).json()[
                    "pending_review_count"
                ]
                == 2
            )

            # 4) Pending canonical HITL approval request updates /reviews/queue independently
            await create_or_get_review_item(
                session,
                organization_id=org_a,
                task_id=None,
                action_type="bookkeeping.post_invoice",
                entity_type="accounting_invoice",
                entity_id=inv_cur.id,
                kind="invoice_approval",
                summary="Approve CUR-001 ledger posting",
                evidence={"period": "2026-12"},
                suggested_action="Approve invoice posting",
                proposed_payload={"period": "2026-12", "invoice_id": str(inv_cur.id)},
                requested_by=rev_a,
                review_category=ReviewCategory.invoice_approval,
                risk_level=ReviewRiskLevel.consequential,
            )
            await session.commit()
            assert (
                tc.get("/api/v1/reviews/queue?status=pending", headers=h_rev).json()["total"] == 1
            )
            assert (
                tc.get("/api/v1/reviews/queue?status=pending", headers=h_cli).json()["total"] == 1
            )

            # 5) Resolving rev_cur reduces 2026-12 pending_review_count from 2 to 1
            await resolve_bookkeeping_review(
                session,
                organization_id=org_a,
                review_id=UUID(str(rev_cur.id)),
                actor_user_id=rev_a,
                actor_role="reviewer",
                decision=BookkeepingReviewDecisionRequest(status="approved", notes="Verified"),
            )
            await session.commit()
            assert (
                tc.get("/api/v1/bookkeeping/periods/2026-12/close-status", headers=h_rev).json()[
                    "pending_review_count"
                ]
                == 1
            )

            # 6) Unassigned Org B access fails closed (403)
            assert (
                tc.get(
                    "/api/v1/bookkeeping/periods/2026-12/close-status",
                    headers={"Authorization": f"Bearer {tok_rev}", "X-Organization-Id": str(org_b)},
                ).status_code
                == 403
            )
    finally:
        await session.close()
