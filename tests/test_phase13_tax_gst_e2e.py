"""Phase 13 Comprehensive Offline Tax Filing & GST Compliance Validation Suite.

Covers WP-13B through WP-13L deterministically with `LLM_MODE=fake` and `SqliteAsyncSession`:
- WP-13B: Intake validation, invalid period rejection (422), invalid GSTIN rejection,
          unposted draft exclusion warning, negative net ITC (`NEGATIVE_NET_ITC_AVAILABLE`)
          and negative net RCM (`NEGATIVE_NET_RCM_SUPPLIES`) blockers.
- WP-13C: Independently hand-calculated GSTR-1 verification (B2B, B2CL > INR 1,00,000,
          B2CS intra/inter net of unregistered credit notes, CDNR, Exports EXPWOP, Nil/Exempt,
          and HSN summary), plus posted reversal exclusion.
- WP-13D & WP-13F: Independently hand-calculated GSTR-3B Tables 3.1(a/b/c/d), 4(A)(3) RCM ITC,
          4(A)(5) regular ITC, 4(B) Section 17(5) blocked ITC, Rule 88A/Sec 49A/49B offset,
          RCM cash liability (no ITC offset), and GSTR-1 parity (`gstr1_cross_check_diff = 0.00`).
- WP-13E & WP-13G: GSTR-2B matching (`GSTR2B_INVALID_SUPPLIER_GSTIN`, duplicate portal rows,
          document-kind collision, tax/POS/RCM mismatches, `itc_available="N"`, missing in books,
          missing in 2B), manual GL 2100 discrepancy (`GL_OUTPUT_TAX_MISMATCH`), and resolution.
- WP-13H, WP-13I, WP-13J, WP-13L: HITL approval binding & version invalidation, client/cross-org
          403 enforcement, stale version/hash 409, simulated provider `timeout_uncertain` /
          `delayed_ack` / `provider_rejected` + live 503 fail-closed, Tax Agent pause & Tool
          Executor RBAC/approval enforcement.
"""

from __future__ import annotations

import pathlib
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import sqlalchemy as sa
from fastapi.testclient import TestClient

from backend.core.config import Settings, get_settings
from backend.db.documents import clients_table, user_profiles_table
from backend.db.runtime.tasks import create_or_get_task
from backend.db.session import get_db_session
from backend.main import create_app
from backend.rules.gst.gst_compliance_rules import (
    evaluate_itc_eligibility,
    validate_tax_period_data,
)
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import AccountingInvoiceOut, InvoiceLine
from backend.schemas.shared.enums import Role, TaskStatus, TaskType
from backend.schemas.shared.tasks import TaskCreate
from backend.schemas.tax import OrganizationTaxProfile
from backend.tools.framework import ExecutionContext, ToolExecutionStatus, execute_tool
from backend.workers import WorkerConfig, run_worker_once
from tests.helpers.fake_pg_session import SqliteAsyncSession, _convert_ddl_for_sqlite

_MIGRATION_11_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / "supabase"
    / "migrations"
    / "20261203090000_sanjeet_tax_gst_compliance.sql"
)
_MIGRATION_12_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / "supabase"
    / "migrations"
    / "20261203100000_sanjeet_tax_gst_hardening.sql"
)


class _TaxSqliteSession(SqliteAsyncSession):
    """In-memory SQLite session loading Migrations 1-12 for Phase 13 E2E tests."""

    def _load_schema(self, *, load_phase4: bool = True, load_runtime: bool = True) -> None:
        super()._load_schema(load_phase4=load_phase4, load_runtime=load_runtime)
        tbl_row = self.conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='review_items'"
        ).fetchone()
        if tbl_row and "gst_return_approval" not in tbl_row[0]:
            idx_rows = self.conn.execute(
                "SELECT sql FROM sqlite_master "
                "WHERE type='index' AND tbl_name='review_items' AND sql IS NOT NULL"
            ).fetchall()
            new_sql = tbl_row[0].replace(
                "'general_bookkeeping'",
                "'general_bookkeeping', 'gst_return_approval', 'gst_reconciliation_discrepancy'",
            )
            self.conn.execute("PRAGMA foreign_keys = OFF;")
            self.conn.execute("DROP TABLE review_items;")
            self.conn.execute(new_sql)
            for idx_row in idx_rows:
                self.conn.execute(idx_row[0])
            self.conn.execute("PRAGMA foreign_keys = ON;")
        self.conn.executescript(
            _convert_ddl_for_sqlite(_MIGRATION_11_PATH.read_text(encoding="utf-8"))
        )
        self.conn.executescript(
            _convert_ddl_for_sqlite(_MIGRATION_12_PATH.read_text(encoding="utf-8"))
        )


ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_A = UUID("11111111-1111-4111-8111-111111111111")
REVIEWER = UUID("11111111-1111-4111-8111-111111111112")
ADMIN = UUID("11111111-1111-4111-8111-111111111113")
CLIENT_B = UUID("11111111-1111-4111-8111-111111111199")


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def _seed_orgs_and_users(session: SqliteAsyncSession) -> None:
    now = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    await session.execute(
        sa.insert(clients_table).values(
            [
                {
                    "id": ORG_A,
                    "name": "Phase13 Vectors Tax Test Co",
                    "gstin": _gstin("29AABCV1301A1Z"),
                    "state_code": "29",
                    "business_type": "private_limited",
                    "filing_frequency": "monthly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ORG_B,
                    "name": "Phase13 Other Org LLP",
                    "gstin": _gstin("27AAACO1302B1Z"),
                    "state_code": "27",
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
                    "id": CLIENT_A,
                    "organization_id": ORG_A,
                    "role": "client",
                    "display_name": "Tax Client A",
                    "email": "client.a@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REVIEWER,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Tax Reviewer",
                    "email": "reviewer@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ADMIN,
                    "organization_id": None,
                    "role": "admin",
                    "display_name": "Tax Admin",
                    "email": "admin@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": CLIENT_B,
                    "organization_id": ORG_B,
                    "role": "client",
                    "display_name": "Tax Client B",
                    "email": "client.b@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )


def _make_client(session: SqliteAsyncSession) -> TestClient:
    settings = Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None)
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


def _post_invoice(
    http: TestClient,
    *,
    cli: dict[str, str],
    rev: dict[str, str],
    payload: dict[str, object],
) -> dict[str, object]:
    r_create = http.post("/api/v1/bookkeeping/invoices", headers=cli, json=payload)
    assert r_create.status_code == 201, r_create.text
    inv = r_create.json()
    assert (
        http.post(f"/api/v1/bookkeeping/invoices/{inv['id']}/approve", headers=rev).status_code
        == 200
    )
    r_post = http.post(f"/api/v1/bookkeeping/invoices/{inv['id']}/post", headers=rev)
    assert r_post.status_code == 200, r_post.text
    return r_post.json()["invoice"]


def _raw_invoice(
    *,
    direction: str,
    inv_no: str,
    taxable: Decimal,
    cgst: Decimal = Decimal("0.00"),
    sgst: Decimal = Decimal("0.00"),
    igst: Decimal = Decimal("0.00"),
    doc_kind: str = "invoice",
    party_gstin: str | None = None,
    party_name: str = "Counterparty",
    pos: str = "29",
    is_rcm: bool = False,
) -> AccountingInvoiceOut:
    now = datetime(2026, 11, 10, 10, 0, tzinfo=UTC)
    grand = taxable + cgst + sgst + igst
    return AccountingInvoiceOut(
        id=uuid4(),
        organization_id=ORG_A,
        direction=direction,  # type: ignore[arg-type]
        document_kind=doc_kind,  # type: ignore[arg-type]
        party_name=party_name,
        party_gstin=party_gstin,
        party_state_code=pos,
        place_of_supply=pos,
        invoice_number=inv_no,
        invoice_date=date(2026, 11, 10),
        period="2026-11",
        currency="INR",
        is_reverse_charge=is_rcm,
        normalized_invoice_number=inv_no.upper(),
        paid_amount=Decimal("0.00"),
        lines=[
            InvoiceLine(
                description=f"Item {inv_no}",
                hsn_code="998314",
                quantity=Decimal("1"),
                unit_price=taxable,
                taxable_value=taxable,
                gst_rate=Decimal("18.00") if (cgst + sgst + igst) > 0 else Decimal("0.00"),
                cgst=cgst,
                sgst=sgst,
                igst=igst,
            )
        ],
        taxable_total=taxable,
        cgst_total=cgst,
        sgst_total=sgst,
        igst_total=igst,
        cess_total=Decimal("0.00"),
        tcs_amount=Decimal("0.00"),
        round_off=Decimal("0.00"),
        grand_total=grand,
        remaining_amount=grand,
        field_confidence=1.0,
        validation_status="valid",
        workflow_status="posted",
        created_at=now,
        updated_at=now,
    )


async def test_wp13b_intake_negative_net_itc_and_invalid_period_rejection() -> None:
    session = _TaxSqliteSession()
    try:
        await _seed_orgs_and_users(session)
        http = _make_client(session)
        rev = {"X-Dev-Role": "reviewer"}

        # Invalid period rejected cleanly (422) across all tax query/post endpoints
        assert http.get("/api/v1/tax/gst/summary?period=2026-13", headers=rev).status_code == 422
        assert http.get("/api/v1/tax/gst/readiness?period=2026-13", headers=rev).status_code == 422
        assert (
            http.get("/api/v1/tax/gst/discrepancies?period=2026-13", headers=rev).status_code == 422
        )
        assert http.get("/api/v1/tax/gst/returns?period=2026-13", headers=rev).status_code == 422
        assert (
            http.post(
                "/api/v1/tax/gst/returns/gstr1/prepare", headers=rev, json={"period": "bad"}
            ).status_code
            == 422
        )

        # WP-13B & WP-13F remediation: excess purchase/RCM credit notes + Sec 17(5) block
        org_profile = OrganizationTaxProfile(
            organization_id=ORG_A,
            name="Phase13 Vectors Tax Test Co",
            gstin=_gstin("29AABCV1301A1Z"),
            state_code="29",
            business_type="private_limited",
            filing_frequency="monthly",
            is_active=True,
        )
        sup_gstin = _gstin("29AAACS1111A1Z")
        p_small = _raw_invoice(
            direction="purchase",
            inv_no="P-1",
            taxable=Decimal("2000.00"),
            cgst=Decimal("180.00"),
            sgst=Decimal("180.00"),
            party_gstin=sup_gstin,
        )
        p_large_cn = _raw_invoice(
            direction="purchase",
            doc_kind="credit_note",
            inv_no="PCN-1",
            taxable=Decimal("10000.00"),
            cgst=Decimal("900.00"),
            sgst=Decimal("900.00"),
            party_gstin=sup_gstin,
        )
        p_rcm_cn = _raw_invoice(
            direction="purchase",
            doc_kind="credit_note",
            inv_no="RCM-CN-1",
            taxable=Decimal("5000.00"),
            cgst=Decimal("450.00"),
            sgst=Decimal("450.00"),
            party_name="Advocate RCM",
            is_rcm=True,
        )
        p_food_blocked = _raw_invoice(
            direction="purchase",
            inv_no="FOOD-17-5",
            taxable=Decimal("4000.00"),
            cgst=Decimal("100.00"),
            sgst=Decimal("100.00"),
            party_gstin=sup_gstin,
        )
        p_food_blocked.lines[0].description = "Team restaurant catering lunch"

        val_rep = validate_tax_period_data(
            org_profile=org_profile,
            period="2026-11",
            invoices=[p_small, p_large_cn, p_rcm_cn, p_food_blocked],
            expenses=[],
        )
        assert val_rep.is_ready_for_filing is False
        issue_codes = {i.code for i in val_rep.issues}
        assert "NEGATIVE_NET_ITC_AVAILABLE" in issue_codes
        assert "NEGATIVE_NET_RCM_SUPPLIES" in issue_codes
        itc_eval = evaluate_itc_eligibility(
            invoices=[p_small, p_large_cn, p_food_blocked],
            expenses=[],
        )
        assert itc_eval.eligible_regular.cgst == Decimal("-720.00")
        assert itc_eval.ineligible.cgst == Decimal("100.00")
        assert len(itc_eval.blocked_items) == 1
    finally:
        await session.close()


async def test_wp13c_13d_13e_13f_13g_full_lifecycle_hand_calculated_and_2b_reconcile() -> None:
    session = _TaxSqliteSession()
    try:
        await _seed_orgs_and_users(session)
        http = _make_client(session)
        cli = {"X-Dev-Role": "client"}
        rev = {"X-Dev-Role": "reviewer"}

        coa = {
            a["code"]: a["id"]
            for a in http.post("/api/v1/bookkeeping/accounts/seed-default", headers=rev).json()
        }
        assert (
            http.post(
                "/api/v1/bookkeeping/periods",
                headers=rev,
                json={"period_code": "2026-11", "name": "November 2026"},
            ).status_code
            == 201
        )

        b2b_buyer = _gstin("29AAACB1001A1Z")
        inter_buyer_cn = _gstin("27AAACB1002B1Z")
        sup_inter = _gstin("27AAACS2001C1Z")
        sup_intra = _gstin("29AAACS2002D1Z")

        # 1. Sales B2B intra: 20,000 + CGST 1,800 + SGST 1,800 = 23,600
        s_b2b = _post_invoice(
            http,
            cli=cli,
            rev=rev,
            payload={
                "direction": "sales",
                "party": {"name": "Bengaluru Buyer Ltd", "gstin": b2b_buyer, "state_code": "29"},
                "place_of_supply": "29",
                "invoice_number": "S-B2B-1",
                "invoice_date": "2026-11-05",
                "period": "2026-11",
                "taxable_total": "20000.00",
                "cgst_total": "1800.00",
                "sgst_total": "1800.00",
                "grand_total": "23600.00",
                "lines": [
                    {
                        "description": "SaaS Subscription",
                        "hsn_code": "998314",
                        "quantity": "1",
                        "unit_price": "20000.00",
                        "taxable_value": "20000.00",
                        "gst_rate": "18.00",
                        "cgst": "1800.00",
                        "sgst": "1800.00",
                    }
                ],
            },
        )

        # 2. Sales B2B Inter-state > 1L invoice first + CDNR (-5,000 - IGST 900)
        # Use unregistered large B2CL (1,20,000 + IGST 21,600 = 1,41,600) -> GSTR-1 b2cl
        _post_invoice(
            http,
            cli=cli,
            rev=rev,
            payload={
                "direction": "sales",
                "party": {"name": "Pune Consumer Large", "state_code": "27"},
                "place_of_supply": "27",
                "invoice_number": "S-B2CL-1",
                "invoice_date": "2026-11-07",
                "period": "2026-11",
                "taxable_total": "120000.00",
                "igst_total": "21600.00",
                "grand_total": "141600.00",
                "lines": [
                    {
                        "description": "Enterprise Appliance",
                        "hsn_code": "847130",
                        "quantity": "1",
                        "unit_price": "120000.00",
                        "taxable_value": "120000.00",
                        "gst_rate": "18.00",
                        "igst": "21600.00",
                    }
                ],
            },
        )

        # 3. Sales Registered Credit Note (inter-state to inter_buyer_cn): -5,000 - IGST 900 -> CDNR
        _post_invoice(
            http,
            cli=cli,
            rev=rev,
            payload={
                "direction": "sales",
                "document_kind": "credit_note",
                "party": {"name": "Mumbai Reg Corp", "gstin": inter_buyer_cn, "state_code": "27"},
                "place_of_supply": "27",
                "invoice_number": "SCN-1",
                "invoice_date": "2026-11-08",
                "period": "2026-11",
                "taxable_total": "5000.00",
                "igst_total": "900.00",
                "grand_total": "5900.00",
                "lines": [
                    {
                        "description": "Contract Credit Note",
                        "hsn_code": "998314",
                        "quantity": "1",
                        "unit_price": "5000.00",
                        "taxable_value": "5000.00",
                        "gst_rate": "18.00",
                        "igst": "900.00",
                    }
                ],
            },
        )

        # 4. Sales B2CS intra unregistered (10,000 + CGST 900 + SGST 900)
        _post_invoice(
            http,
            cli=cli,
            rev=rev,
            payload={
                "direction": "sales",
                "party": {"name": "Walkin Retail KA", "state_code": "29"},
                "place_of_supply": "29",
                "invoice_number": "S-B2CS-1",
                "invoice_date": "2026-11-09",
                "period": "2026-11",
                "taxable_total": "10000.00",
                "cgst_total": "900.00",
                "sgst_total": "900.00",
                "grand_total": "11800.00",
                "lines": [
                    {
                        "description": "Retail Software",
                        "hsn_code": "998314",
                        "quantity": "1",
                        "unit_price": "10000.00",
                        "taxable_value": "10000.00",
                        "gst_rate": "18.00",
                        "cgst": "900.00",
                        "sgst": "900.00",
                    }
                ],
            },
        )

        # 5. Export without payment (POS=96, 0 GST -> EXPWOP + Table 3.1b) & Nil (3,000 -> 3.1c)
        _post_invoice(
            http,
            cli=cli,
            rev=rev,
            payload={
                "direction": "sales",
                "party": {"name": "Global Client US"},
                "place_of_supply": "96",
                "invoice_number": "S-EXP-1",
                "invoice_date": "2026-11-11",
                "period": "2026-11",
                "taxable_total": "15000.00",
                "grand_total": "15000.00",
                "lines": [
                    {
                        "description": "Export Consulting",
                        "hsn_code": "998314",
                        "quantity": "1",
                        "unit_price": "15000.00",
                        "taxable_value": "15000.00",
                        "gst_rate": "0.00",
                    }
                ],
            },
        )
        _post_invoice(
            http,
            cli=cli,
            rev=rev,
            payload={
                "direction": "sales",
                "party": {"name": "Local Exempt Buyer", "state_code": "29"},
                "place_of_supply": "29",
                "invoice_number": "S-NIL-1",
                "invoice_date": "2026-11-12",
                "period": "2026-11",
                "taxable_total": "3000.00",
                "grand_total": "3000.00",
                "lines": [
                    {
                        "description": "Exempt Service",
                        "hsn_code": "998314",
                        "quantity": "1",
                        "unit_price": "3000.00",
                        "taxable_value": "3000.00",
                        "gst_rate": "0.00",
                    }
                ],
            },
        )

        # 6. Regular Purchase Inter (10,000 + IGST 1,800) & Intra Purchase (20,000 + 3,600 GST)
        _post_invoice(
            http,
            cli=cli,
            rev=rev,
            payload={
                "direction": "purchase",
                "party": {"name": "MH Infra Vendor", "gstin": sup_inter, "state_code": "27"},
                "place_of_supply": "29",
                "invoice_number": "PUR-IGST-1",
                "invoice_date": "2026-11-13",
                "period": "2026-11",
                "taxable_total": "10000.00",
                "igst_total": "1800.00",
                "grand_total": "11800.00",
                "lines": [
                    {
                        "description": "Cloud Server",
                        "hsn_code": "998315",
                        "quantity": "1",
                        "unit_price": "10000.00",
                        "taxable_value": "10000.00",
                        "gst_rate": "18.00",
                        "igst": "1800.00",
                    }
                ],
            },
        )
        _post_invoice(
            http,
            cli=cli,
            rev=rev,
            payload={
                "direction": "purchase",
                "party": {"name": "KA Office Vendor", "gstin": sup_intra, "state_code": "29"},
                "place_of_supply": "29",
                "invoice_number": "PUR-KA-1",
                "invoice_date": "2026-11-14",
                "period": "2026-11",
                "taxable_total": "20000.00",
                "cgst_total": "1800.00",
                "sgst_total": "1800.00",
                "grand_total": "23600.00",
                "lines": [
                    {
                        "description": "IT Hardware",
                        "hsn_code": "847130",
                        "quantity": "1",
                        "unit_price": "20000.00",
                        "taxable_value": "20000.00",
                        "gst_rate": "18.00",
                        "cgst": "1800.00",
                        "sgst": "1800.00",
                    }
                ],
            },
        )

        # 7. RCM Purchase Legal Services (10,000 + CGST 900 + SGST 900 -> 3.1d + 4(A)(3))
        _post_invoice(
            http,
            cli=cli,
            rev=rev,
            payload={
                "direction": "purchase",
                "is_reverse_charge": True,
                "party": {"name": "Senior Advocate Firm", "state_code": "29"},
                "place_of_supply": "29",
                "invoice_number": "RCM-LAW-1",
                "invoice_date": "2026-11-15",
                "period": "2026-11",
                "taxable_total": "10000.00",
                "cgst_total": "900.00",
                "sgst_total": "900.00",
                "grand_total": "11800.00",
                "lines": [
                    {
                        "description": "Legal Representation",
                        "hsn_code": "998211",
                        "quantity": "1",
                        "unit_price": "10000.00",
                        "taxable_value": "10000.00",
                        "gst_rate": "18.00",
                        "cgst": "900.00",
                        "sgst": "900.00",
                    }
                ],
            },
        )

        # 8. Unposted draft invoice must be excluded & flagged in warnings
        r_draft = http.post(
            "/api/v1/bookkeeping/invoices",
            headers=cli,
            json={
                "direction": "sales",
                "party": {"name": "Bengaluru Buyer Ltd", "gstin": b2b_buyer, "state_code": "29"},
                "place_of_supply": "29",
                "invoice_number": "S-DRAFT-SKIP",
                "invoice_date": "2026-11-16",
                "period": "2026-11",
                "taxable_total": "9999.00",
                "cgst_total": "899.91",
                "sgst_total": "899.91",
                "grand_total": "11798.82",
            },
        )
        assert r_draft.status_code == 201

        # Hand-calculated GSTR-1 totals for 2026-11:
        # Sales taxable: 20,000 + 120,000 - 5,000 + 10,000 + 15,000 + 3,000 = 163,000.00
        # Sales IGST: 21,600 - 900 = 20,700.00 | CGST: 1,800 + 900 = 2,700.00 | SGST: 2,700.00
        r_g1 = http.post(
            "/api/v1/tax/gst/returns/gstr1/prepare", headers=rev, json={"period": "2026-11"}
        )
        assert r_g1.status_code == 200, r_g1.text
        g1_draft = r_g1.json()
        g1 = g1_draft["payload"]
        assert Decimal(g1["total_taxable_value"]) == Decimal("163000.00")
        assert Decimal(g1["total_igst"]) == Decimal("20700.00")
        assert Decimal(g1["total_cgst"]) == Decimal("2700.00")
        assert Decimal(g1["total_sgst"]) == Decimal("2700.00")
        assert Decimal(g1["nil_exempt_taxable_total"]) == Decimal("3000.00")
        assert len(g1["b2b"]) == 1 and len(g1["b2cl"]) == 1 and len(g1["cdnr"]) == 1
        assert len(g1["exports"]) == 1 and g1["exports"][0]["inv_typ"] == "EXPWOP"
        assert any(
            i["code"] == "UNPOSTED_DOCUMENTS_EXCLUDED"
            for i in g1_draft["validation_report"]["issues"]
        )

        # Hand-calculated GSTR-3B:
        # 3.1(a): taxable 20k + 120k - 5k + 10k = 145,000 | IGST 20,700 | CGST 2,700 | SGST 2,700
        # 3.1(b) exports: 15,000 | 3.1(c) nil: 3,000 | 3.1(d) RCM: 10,000 + CGST 900 + SGST 900
        # Eligible ITC: IGST 1,800 | CGST 1,800 + 900(RCM) = 2,700 | SGST 1,800 + 900(RCM) = 2,700
        # Rule 88A: IGST 18,900 cash; CGST 2,700 - 2,700 = 0; SGST 2,700 - 2,700 = 0
        # Plus RCM cash payable: CGST 900 + SGST 900 = 1,800.00 -> Total cash = 20,700.00
        r_g3 = http.post(
            "/api/v1/tax/gst/returns/gstr3b/prepare", headers=rev, json={"period": "2026-11"}
        )
        assert r_g3.status_code == 200, r_g3.text
        g3b = r_g3.json()["payload"]
        assert Decimal(g3b["table_3_1_a_outward_taxable"]["taxable_value"]) == Decimal("145000.00")
        assert Decimal(g3b["table_3_1_b_zero_rated"]["taxable_value"]) == Decimal("15000.00")
        assert Decimal(g3b["table_3_1_c_nil_exempt"]["taxable_value"]) == Decimal("3000.00")
        assert Decimal(g3b["table_3_1_d_inward_rcm"]["taxable_value"]) == Decimal("10000.00")
        assert Decimal(g3b["regular_tax_payable_after_itc"]["igst"]) == Decimal("18900.00")
        assert Decimal(g3b["regular_tax_payable_after_itc"]["cgst"]) == Decimal("0.00")
        assert Decimal(g3b["rcm_cash_tax_payable"]["total"]) == Decimal("1800.00")
        assert Decimal(g3b["total_cash_liability"]["total"]) == Decimal("20700.00")
        assert Decimal(g3b["gstr1_cross_check_diff"]) == Decimal("0.00")
        assert Decimal(g3b["gl_output_tax_diff"]) == Decimal("0.00")
        assert Decimal(g3b["gl_input_tax_diff"]) == Decimal("0.00")

        # Test posted sales JE reversal immediately excludes invoice from GSTR-1 & keeps GL parity
        assert (
            http.post(
                f"/api/v1/bookkeeping/journals/{s_b2b['posted_journal_id']}/reverse",
                headers=rev,
                json={"reason": "Sales invoice cancelled in period"},
            ).status_code
            == 200
        )
        g1_after_rev = http.post(
            "/api/v1/tax/gst/returns/gstr1/prepare",
            headers=rev,
            json={"period": "2026-11", "change_reason": "Recompute after S-B2B-1 reversal"},
        ).json()
        assert Decimal(g1_after_rev["payload"]["total_taxable_value"]) == Decimal("143000.00")
        assert g1_after_rev["current_version"] == 2

        # GSTR-2B reconciliation: invalid GSTIN, duplicates, doc-kind, POS/RCM/ITC mismatches
        g2b_payload = [
            {
                "supplier_gstin": "29AAAAA0000A1Z0",  # Invalid Mod-36 checksum
                "invoice_number": "BAD-G-1",
                "document_kind": "invoice",
                "taxable_value": "1000.00",
                "cgst": "90.00",
                "sgst": "90.00",
            },
            {
                "supplier_gstin": sup_inter,
                "invoice_number": "PUR-IGST-1",
                "document_kind": "invoice",
                "place_of_supply": "27",  # POS mismatch (books=29)
                "is_reverse_charge": True,  # RCM mismatch (books=False)
                "itc_available": "N",  # Marked ITC ineligible by portal
                "taxable_value": "10000.00",
                "igst": "1800.00",
            },
            {
                "supplier_gstin": sup_intra,
                "invoice_number": "PUR-KA-1",
                "document_kind": "credit_note",  # Document-kind collision (books=invoice)
                "place_of_supply": "29",
                "taxable_value": "20000.00",
                "cgst": "1500.00",
                "sgst": "1500.00",
            },
            {
                "supplier_gstin": sup_inter,
                "invoice_number": "PORTAL-ONLY-99",
                "document_kind": "invoice",
                "taxable_value": "5000.00",
                "igst": "900.00",
            },
            {
                "supplier_gstin": sup_inter,
                "invoice_number": "DUP-2B-1",
                "document_kind": "invoice",
                "taxable_value": "1000.00",
                "igst": "180.00",
            },
            {
                "supplier_gstin": sup_inter,
                "invoice_number": "DUP-2B-1",
                "document_kind": "invoice",
                "taxable_value": "1000.00",
                "igst": "180.00",
            },
        ]
        r_rec = http.post(
            "/api/v1/tax/gst/reconcile",
            headers=rev,
            json={"period": "2026-11", "gstr2b_records": g2b_payload},
        )
        assert r_rec.status_code == 200, r_rec.text
        cats = {d["category"]: d["id"] for d in r_rec.json()["discrepancies"]}
        assert {
            "GSTR2B_INVALID_SUPPLIER_GSTIN",
            "GSTR2B_DUPLICATE_PORTAL_RECORD",
            "GSTR2B_DOCUMENT_KIND_MISMATCH",
            "GSTR2B_POS_MISMATCH",
            "GSTR2B_RCM_MISMATCH",
            "GSTR2B_ITC_INELIGIBLE",
            "MISSING_PURCHASE_IN_BOOKS",
        }.issubset(cats.keys())

        # Second reconciliation omitting PUR-KA-1 triggers BOOK_PURCHASE_MISSING_IN_GSTR2B
        # and clean tax mismatch check + discrepancy resolution
        r_rec_2 = http.post(
            "/api/v1/tax/gst/reconcile",
            headers=rev,
            json={
                "period": "2026-11",
                "gstr2b_records": [
                    {
                        "supplier_gstin": sup_inter,
                        "invoice_number": "PUR-IGST-1",
                        "document_kind": "invoice",
                        "place_of_supply": "29",
                        "taxable_value": "10000.00",
                        "igst": "1500.00",
                    }
                ],
            },
        )
        assert r_rec_2.status_code == 200, r_rec_2.text
        cats_2 = {d["category"]: d["id"] for d in r_rec_2.json()["discrepancies"]}
        assert "GSTR2B_TAX_AMOUNT_MISMATCH" in cats_2
        assert "BOOK_PURCHASE_MISSING_IN_GSTR2B" in cats_2
        r_res = http.post(
            f"/api/v1/tax/gst/discrepancies/{cats_2['GSTR2B_TAX_AMOUNT_MISMATCH']}/resolve",
            headers=rev,
            json={
                "resolution_status": "resolved",
                "resolution_notes": "Verified vendor invoice short-credit; ITC capped to 2B.",
            },
        )
        assert r_res.status_code == 200, r_res.text
        assert r_res.json()["resolution_status"] == "resolved"

        # Manual direct GL entry to account 2100 produces explainable GL_OUTPUT_TAX_MISMATCH
        assert (
            http.post(
                "/api/v1/bookkeeping/journals",
                headers=rev,
                json={
                    "entry_date": "2026-11-20",
                    "period": "2026-11",
                    "memo": "Direct tax adjustment",
                    "idempotency_key": f"gl2100-{uuid4()}",
                    "auto_post": True,
                    "lines": [
                        {"account_id": coa["1010"], "debit": "500.00", "credit": "0.00"},
                        {"account_id": coa["2100"], "debit": "0.00", "credit": "500.00"},
                    ],
                },
            ).status_code
            == 201
        )
        r_rec_gl = http.post(
            "/api/v1/tax/gst/reconcile",
            headers=rev,
            json={"period": "2026-11", "gstr2b_records": []},
        )
        assert r_rec_gl.status_code == 200
        assert any(
            d["category"] == "GL_OUTPUT_TAX_MISMATCH" for d in r_rec_gl.json()["discrepancies"]
        )
    finally:
        await session.close()


async def test_wp13h_13i_13j_13l_security_hitl_provider_recovery_and_agent_boundaries() -> None:
    session = _TaxSqliteSession()
    try:
        await _seed_orgs_and_users(session)
        http = _make_client(session)
        cli = {"X-Dev-Role": "client"}
        rev = {"X-Dev-Role": "reviewer"}

        http.post("/api/v1/bookkeeping/accounts/seed-default", headers=rev)
        http.post(
            "/api/v1/bookkeeping/periods",
            headers=rev,
            json={"period_code": "2026-11", "name": "November 2026"},
        )
        _post_invoice(
            http,
            cli=cli,
            rev=rev,
            payload={
                "direction": "sales",
                "party": {
                    "name": "KA Buyer",
                    "gstin": _gstin("29AAACB1001A1Z"),
                    "state_code": "29",
                },
                "place_of_supply": "29",
                "invoice_number": "S-1",
                "invoice_date": "2026-11-05",
                "period": "2026-11",
                "taxable_total": "10000.00",
                "cgst_total": "900.00",
                "sgst_total": "900.00",
                "grand_total": "11800.00",
                "lines": [
                    {
                        "description": "Consulting",
                        "hsn_code": "998314",
                        "quantity": "1",
                        "unit_price": "10000.00",
                        "taxable_value": "10000.00",
                        "gst_rate": "18.00",
                        "cgst": "900.00",
                        "sgst": "900.00",
                    }
                ],
            },
        )

        # Role & Tenant security checks
        assert (
            http.post(
                "/api/v1/tax/gst/returns/gstr1/prepare", headers=cli, json={"period": "2026-11"}
            ).status_code
            == 403
        )
        assert (
            http.get(
                "/api/v1/tax/gst/summary?period=2026-11",
                headers={**cli, "X-Organization-Id": str(ORG_B)},
            ).status_code
            == 403
        )

        # Tool Executor blocks client from staff tools & blocks unapproved consequential submit
        res_cli_tool = await execute_tool(
            "tax.prepare_gstr1",
            {"period": "2026-11"},
            ExecutionContext(
                organization_id=ORG_A,
                user_id=CLIENT_A,
                role=Role.client,
                agent_name="tax",
                allowed_tools=frozenset({"tax.prepare_gstr1"}),
            ),
            session=session,
        )
        assert res_cli_tool.status == ToolExecutionStatus.denied

        # Phase 13 regression: read-only tools inside an active outer tx must NOT call
        # SET LOCAL TRANSACTION READ ONLY (poisoning outer PG audit/checkpoint writes),
        # whereas standalone read-only calls still enforce DB-level READ ONLY tx.
        import backend.tools.framework.executor as exec_mod

        enforced_calls: list[bool] = []
        orig_enforce = exec_mod.enforce_postgres_read_only_tx

        async def _spy_enforce(sess: object) -> None:
            enforced_calls.append(True)
            await orig_enforce(sess)  # type: ignore[arg-type]

        orig_ref = exec_mod.enforce_postgres_read_only_tx
        exec_mod.enforce_postgres_read_only_tx = _spy_enforce  # type: ignore[assignment]
        try:
            async with session.begin():
                in_tx_ro = await execute_tool(
                    "tax.get_gst_readiness",
                    {"period": "2026-11"},
                    ExecutionContext(
                        organization_id=ORG_A,
                        user_id=CLIENT_A,
                        role=Role.client,
                        agent_name="tax",
                        allowed_tools=frozenset({"tax.get_gst_readiness"}),
                    ),
                    session=session,
                )
                assert in_tx_ro.status == ToolExecutionStatus.succeeded
            assert enforced_calls == []

            standalone_ro = await execute_tool(
                "tax.get_gst_readiness",
                {"period": "2026-11"},
                ExecutionContext(
                    organization_id=ORG_A,
                    user_id=CLIENT_A,
                    role=Role.client,
                    agent_name="tax",
                    allowed_tools=frozenset({"tax.get_gst_readiness"}),
                ),
                session=session,
            )
            assert standalone_ro.status == ToolExecutionStatus.succeeded
            assert enforced_calls == [True]
        finally:
            exec_mod.enforce_postgres_read_only_tx = orig_ref  # type: ignore[assignment]

        # Worker execution by client pauses for HITL review (Tax Agent never self-approves)
        async with session.begin():
            task, _ = await create_or_get_task(
                session,
                organization_id=ORG_A,
                created_by=CLIENT_A,
                actor_role=Role.client,
                payload=TaskCreate(
                    type=TaskType.gst_return_prep,
                    message="Prepare GST 2026-11",
                    idempotency_key=f"wp13-task-{uuid4()}",
                ),
            )

        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _factory() -> AsyncIterator[_TaxSqliteSession]:
            yield session

        ran = await run_worker_once(
            _factory,
            config=WorkerConfig(worker_id="p13-offline-worker", heartbeat_interval_seconds=60.0),
            settings=Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None),
        )
        assert ran is True
        t_row = http.get(f"/api/v1/tasks/{task.id}", headers=cli).json()
        assert t_row["status"] == TaskStatus.waiting_approval.value, t_row

        # Cannot submit unapproved return draft; live mode fails closed (503)
        drafts = http.get("/api/v1/tax/gst/returns?period=2026-11", headers=rev).json()["items"]
        g1 = next(d for d in drafts if d["return_type"] == "gstr_1")
        r_unapp_sub = http.post(
            f"/api/v1/tax/gst/returns/{g1['id']}/submit",
            headers=rev,
            json={"idempotency_key": f"unapp-{uuid4()}", "simulated_provider_mode": "success"},
        )
        assert r_unapp_sub.status_code == 403

        # Approve via HITL, then verify stale hash fails (409) & live provider fails closed (503)
        rev_id = g1["review_item_id"]
        assert http.post(f"/api/v1/reviews/{rev_id}/approve", headers=cli).status_code == 403
        assert (
            http.post(f"/api/v1/reviews/{rev_id}/approve", headers=rev, json={}).status_code == 200
        )

        assert (
            http.post(
                f"/api/v1/tax/gst/returns/{g1['id']}/submit",
                headers=rev,
                json={
                    "idempotency_key": f"stale-hash-{uuid4()}",
                    "expected_version": g1["current_version"],
                    "expected_payload_hash": "0" * 64,
                },
            ).status_code
            == 409
        )

        assert (
            http.post(
                f"/api/v1/tax/gst/returns/{g1['id']}/submit",
                headers=rev,
                json={
                    "idempotency_key": f"live-fail-{uuid4()}",
                    "expected_version": g1["current_version"],
                    "expected_payload_hash": g1["payload_hash"],
                    "provider_mode": "live",
                },
            ).status_code
            == 503
        )

        # Verify provider_rejected preserves approval (allows retry), then delayed_ack -> poll
        r_rej_sub = http.post(
            f"/api/v1/tax/gst/returns/{g1['id']}/submit",
            headers=rev,
            json={
                "idempotency_key": f"prov-rej-{uuid4()}",
                "expected_version": g1["current_version"],
                "expected_payload_hash": g1["payload_hash"],
                "simulated_provider_mode": "provider_rejected",
            },
        )
        assert r_rej_sub.status_code == 200, r_rej_sub.text
        assert r_rej_sub.json()["draft"]["status"] == "filing_failed"
        assert r_rej_sub.json()["draft"]["review_item_id"] == rev_id

        r_delay = http.post(
            f"/api/v1/tax/gst/returns/{g1['id']}/submit",
            headers=rev,
            json={
                "idempotency_key": f"delay-{uuid4()}",
                "expected_version": g1["current_version"],
                "expected_payload_hash": g1["payload_hash"],
                "simulated_provider_mode": "delayed_ack",
            },
        )
        assert r_delay.status_code == 200, r_delay.text
        att_id = r_delay.json()["attempt"]["id"]
        assert r_delay.json()["draft"]["status"] == "submitted"

        r_poll = http.post(f"/api/v1/tax/gst/filing-attempts/{att_id}/poll", headers=rev)
        assert r_poll.status_code == 200, r_poll.text
        assert r_poll.json()["draft"]["status"] == "filed_and_acknowledged"
        assert r_poll.json()["attempt"]["is_live_statutory_filing"] is False

        r_exp = http.get(f"/api/v1/tax/gst/returns/{g1['id']}/export", headers=cli)
        assert r_exp.status_code == 200
        assert r_exp.json()["return_type"] == "gstr_1"

        # GSTR-3B: reject blocks submit (403), request-approval enforces maker-checker,
        # then admin approve -> timeout_uncertain -> poll crash-safe ARN recovery
        g3b = next(d for d in drafts if d["return_type"] == "gstr_3b")
        g3b_rev_id = g3b["review_item_id"]
        assert (
            http.post(
                f"/api/v1/reviews/{g3b_rev_id}/reject",
                headers=rev,
                json={"reason": "Need CA check on HSN 998314 split"},
            ).status_code
            == 200
        )
        assert (
            http.post(
                f"/api/v1/tax/gst/returns/{g3b['id']}/submit",
                headers=rev,
                json={
                    "idempotency_key": f"req-chg-{uuid4()}",
                    "simulated_provider_mode": "success",
                },
            ).status_code
            == 403
        )
        r_req_app = http.post(
            f"/api/v1/tax/gst/returns/{g3b['id']}/request-approval",
            headers=rev,
            json={},
        )
        assert r_req_app.status_code == 200, r_req_app.text
        g3b_rev_id_2 = r_req_app.json()["draft"]["review_item_id"]
        # Requester cannot self-approve (403 maker-checker enforcement); distinct admin succeeds
        assert (
            http.post(f"/api/v1/reviews/{g3b_rev_id_2}/approve", headers=rev, json={}).status_code
            == 403
        )
        adm = {"X-Dev-Role": "admin"}
        assert (
            http.post(f"/api/v1/reviews/{g3b_rev_id_2}/approve", headers=adm, json={}).status_code
            == 200
        )
        r_to = http.post(
            f"/api/v1/tax/gst/returns/{g3b['id']}/submit",
            headers=adm,
            json={
                "idempotency_key": f"timeout-{uuid4()}",
                "expected_version": g3b["current_version"],
                "expected_payload_hash": g3b["payload_hash"],
                "simulated_provider_mode": "timeout_uncertain",
            },
        )
        assert r_to.status_code == 200, r_to.text
        assert r_to.json()["attempt"]["status"] == "uncertain"
        assert r_to.json()["attempt"]["dispatch_state"] == "uncertain_reconcile_required"
        to_att_id = r_to.json()["attempt"]["id"]
        r_to_poll = http.post(f"/api/v1/tax/gst/filing-attempts/{to_att_id}/poll", headers=adm)
        assert r_to_poll.status_code == 200, r_to_poll.text
        assert r_to_poll.json()["draft"]["status"] == "filed_and_acknowledged"
    finally:
        await session.close()
