"""Comprehensive tests covering Phase 3 & Phase 4 audit correction Findings 1-6, 8, and 9."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from backend.core.config import Settings, get_settings
from backend.core.errors import ConflictError, ForbiddenError, NotFoundError
from backend.db.bookkeeping import accounting as accounting_db
from backend.db.bookkeeping.accounting import (
    create_journal_entry,
    get_accounting_expense,
    get_accounting_invoice,
    get_journal_entry,
    list_accounting_invoices_keyset,
    reverse_journal_entry,
)
from backend.db.bookkeeping.masters import (
    create_account,
    create_financial_period,
    create_party,
    delete_account,
    list_audit_events,
    list_review_items,
    seed_default_chart_of_accounts,
    update_account,
)
from backend.db.bookkeeping.reconciliation import (
    create_bank_account,
    list_linked_journal_ids_for_org,
)
from backend.db.documents import clients_table, user_profiles_table
from backend.db.session import get_db_session
from backend.main import create_app
from backend.rules.bookkeeping.reconciliation_rules import parse_csv_bank_statement
from backend.schemas.accounting import (
    AccountCreate,
    AccountingInvoiceCorrectionRequest,
    AccountingInvoiceCreate,
    AccountingInvoiceWorkflowStatus,
    AccountingPartyCreate,
    AccountType,
    AccountUpdate,
    ExpenseCreate,
    ExpenseWorkflowStatus,
    FinancialPeriodCreate,
    JournalEntryCreate,
    JournalLineInput,
    JournalReversalRequest,
    JournalSourceType,
    JournalStatus,
    PartyType,
)
from backend.schemas.bookkeeping import PartyInfo
from backend.schemas.reconciliation import (
    BankAccountCreate,
    ManualMatchCreateRequest,
    MatchRunRequest,
    MatchTargetType,
    ReconciliationSessionCreate,
)
from backend.schemas.shared.enums import Role
from backend.services.bookkeeping.accounting import (
    approve_accounting_expense,
    correct_and_revalidate_invoice,
    create_accounting_expense,
    create_accounting_invoice,
    post_accounting_expense,
    post_accounting_invoice,
    post_draft_journal,
    reverse_posted_journal,
)
from backend.services.bookkeeping.ledger_reader import BookkeepingLedgerReader
from backend.services.bookkeeping.reconciliation import (
    apply_manual_match,
    complete_reconciliation,
    compute_reconciliation_report,
    create_reconciliation_session,
    import_csv_bank_statement,
    run_deterministic_matching,
    unmatch_bank_transaction,
)
from tests.helpers.fake_pg_session import SqliteAsyncSession

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_A = UUID("11111111-1111-4111-8111-111111111111")
REVIEWER = UUID("11111111-1111-4111-8111-111111111112")
ADMIN = UUID("11111111-1111-4111-8111-111111111113")


async def _seed_orgs_and_staff(session: SqliteAsyncSession) -> dict[str, Any]:
    now = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    await session.execute(
        sa.insert(clients_table).values(
            [
                {
                    "id": ORG_A,
                    "name": "Sharma Traders Pvt Ltd",
                    "gstin": "29AABCS1429B1ZS",
                    "state_code": "29",
                    "business_type": "pvt_ltd",
                    "filing_frequency": "monthly",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ORG_B,
                    "name": "Other Tenant LLP",
                    "gstin": None,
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
                    "display_name": "Dev Client",
                    "email": "client@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": REVIEWER,
                    "organization_id": None,
                    "role": "reviewer",
                    "display_name": "Dev Reviewer",
                    "email": "reviewer@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": ADMIN,
                    "organization_id": None,
                    "role": "admin",
                    "display_name": "Dev Admin",
                    "email": "admin@relay.local",
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                },
            ]
        )
    )
    accts = await seed_default_chart_of_accounts(session, organization_id=ORG_A)
    await create_financial_period(
        session,
        organization_id=ORG_A,
        payload=FinancialPeriodCreate(period_code="2026-11"),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    await seed_default_chart_of_accounts(session, organization_id=ORG_B)
    await create_financial_period(
        session,
        organization_id=ORG_B,
        payload=FinancialPeriodCreate(period_code="2026-11"),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    return {a.code: a for a in accts}


def _make_client(session: SqliteAsyncSession) -> TestClient:
    settings = Settings(AUTH_MODE="dev", LLM_MODE="fake", _env_file=None)
    app = create_app(settings=settings)
    app.dependency_overrides[get_settings] = lambda: settings

    async def _override_db() -> AsyncIterator[SqliteAsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


async def test_finding1_invoice_and_expense_reversal_sync_repost_and_ledger_reader() -> None:
    session = SqliteAsyncSession()
    await _seed_orgs_and_staff(session)
    reader = BookkeepingLedgerReader(session)

    # 1. Invoice post -> LedgerReader sees it -> reverse -> source synced + review created
    inv = await create_accounting_invoice(
        session,
        organization_id=ORG_A,
        payload=AccountingInvoiceCreate(
            direction="sales",
            party=PartyInfo(name="Apex Buyers"),
            invoice_number="SYNC-INV-01",
            invoice_date=date(2026, 11, 5),
            taxable_total=Decimal("1000.00"),
            cgst_total=Decimal("90.00"),
            sgst_total=Decimal("90.00"),
            grand_total=Decimal("1180.00"),
        ),
        actor_user_id=CLIENT_A,
        actor_role="client",
    )
    posted_inv, orig_inv_j = await post_accounting_invoice(
        session,
        organization_id=ORG_A,
        invoice_id=inv.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert len(await reader.list_invoices(ORG_A, "2026-11")) == 1

    rev_inv_j = await reverse_posted_journal(
        session,
        organization_id=ORG_A,
        journal_id=orig_inv_j.id,
        payload=JournalReversalRequest(
            reversal_date=date(2026, 11, 6), reason="Wrong taxable value billed"
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert rev_inv_j.reversal_of_journal_id == orig_inv_j.id

    synced_inv = await get_accounting_invoice(session, organization_id=ORG_A, invoice_id=inv.id)
    assert synced_inv is not None
    assert synced_inv.workflow_status == AccountingInvoiceWorkflowStatus.needs_review
    assert synced_inv.posted_journal_id is None
    assert synced_inv.last_reversed_journal_id == orig_inv_j.id
    assert synced_inv.last_reversal_journal_id == rev_inv_j.id
    assert synced_inv.last_reversed_at is not None
    assert synced_inv.reversal_count == 1

    # Double reversal blocked
    with pytest.raises(ConflictError):
        await reverse_posted_journal(
            session,
            organization_id=ORG_A,
            journal_id=orig_inv_j.id,
            payload=JournalReversalRequest(
                reversal_date=date(2026, 11, 6), reason="Duplicate reversal"
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

    # Active Tax LedgerReader excludes reversed invoice, while history & GL entries stay visible!
    assert await reader.list_invoices(ORG_A, "2026-11") == []
    assert (await reader.get_period_status(ORG_A, "2026-11")).posted_invoices == 0
    history = await reader.list_invoice_posting_history(ORG_A, "2026-11", include_reversed=True)
    assert [h.invoice_number for h in history] == ["SYNC-INV-01"]
    assert history[0].last_reversed_journal_id == orig_inv_j.id
    assert await reader.list_ledger_entries(ORG_A, "2026-11")  # original + reversal lines kept

    # Direct repost blocked before reviewer correction/approval
    with pytest.raises(ConflictError):
        await post_accounting_invoice(
            session,
            organization_id=ORG_A,
            invoice_id=inv.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

    # Correct -> approve -> controlled repost succeeds with v2 idempotency key!
    corrected = await correct_and_revalidate_invoice(
        session,
        organization_id=ORG_A,
        invoice_id=inv.id,
        payload=AccountingInvoiceCorrectionRequest(
            taxable_total=Decimal("2000.00"),
            cgst_total=Decimal("180.00"),
            sgst_total=Decimal("180.00"),
            grand_total=Decimal("2360.00"),
            reason="Adjusted amount after customer confirmation",
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert corrected.workflow_status == AccountingInvoiceWorkflowStatus.approved
    reposted_inv, repost_j = await post_accounting_invoice(
        session,
        organization_id=ORG_A,
        invoice_id=inv.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert reposted_inv.workflow_status == AccountingInvoiceWorkflowStatus.posted
    assert reposted_inv.posted_journal_id == repost_j.id
    assert reposted_inv.last_reversed_journal_id == orig_inv_j.id
    assert repost_j.idempotency_key.endswith(":v2")
    assert [i.grand_total for i in await reader.list_invoices(ORG_A, "2026-11")] == [
        Decimal("2360.00")
    ]
    # Concurrent/duplicate repost immediately rejected cleanly
    with pytest.raises(ConflictError):
        await post_accounting_invoice(
            session,
            organization_id=ORG_A,
            invoice_id=inv.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

    # 2. Expense post -> reverse -> source synced -> approve -> controlled repost
    exp = await create_accounting_expense(
        session,
        organization_id=ORG_A,
        payload=ExpenseCreate(
            vendor_name="Fiber Internet Co",
            expense_date=date(2026, 11, 7),
            taxable_amount=Decimal("500.00"),
            total_amount=Decimal("500.00"),
        ),
        actor_user_id=CLIENT_A,
        actor_role="client",
    )
    _, orig_exp_j = await post_accounting_expense(
        session,
        organization_id=ORG_A,
        expense_id=exp.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    rev_exp_j = await reverse_journal_entry(
        session,
        organization_id=ORG_A,
        journal_id=orig_exp_j.id,
        reversal_date=date(2026, 11, 8),
        reason="Booked to wrong expense category",
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    synced_exp = await get_accounting_expense(session, organization_id=ORG_A, expense_id=exp.id)
    assert synced_exp is not None
    assert synced_exp.workflow_status == ExpenseWorkflowStatus.needs_review
    assert synced_exp.posted_journal_id is None
    assert synced_exp.last_reversed_journal_id == orig_exp_j.id
    assert synced_exp.last_reversal_journal_id == rev_exp_j.id
    assert synced_exp.reversal_count == 1
    with pytest.raises(ConflictError):
        await post_accounting_expense(
            session,
            organization_id=ORG_A,
            expense_id=exp.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
    await approve_accounting_expense(
        session,
        organization_id=ORG_A,
        expense_id=exp.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    reposted_exp, exp_j2 = await post_accounting_expense(
        session,
        organization_id=ORG_A,
        expense_id=exp.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert reposted_exp.workflow_status == ExpenseWorkflowStatus.posted
    assert exp_j2.idempotency_key.endswith(":v2")

    inv_reviews, _ = await list_review_items(
        session, organization_id=ORG_A, entity_type="accounting_invoice", entity_id=inv.id
    )
    assert any(r.kind == "journal_reversed_review" for r in inv_reviews)
    audit_events, _ = await list_audit_events(
        session, organization_id=ORG_A, entity_type="accounting_invoice", entity_id=inv.id
    )
    assert any(e.event_type == "invoice.posting_reversed" for e in audit_events)


async def test_finding1_reversal_blocked_while_bank_linked_and_rolls_back_atomically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = SqliteAsyncSession()
    await _seed_orgs_and_staff(session)
    bank = await create_bank_account(
        session,
        organization_id=ORG_A,
        payload=BankAccountCreate(
            account_name="Main HDFC", bank_name="HDFC", account_number_last4="4321"
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    inv = await create_accounting_invoice(
        session,
        organization_id=ORG_A,
        payload=AccountingInvoiceCreate(
            direction="sales",
            party=PartyInfo(name="Beta Traders"),
            invoice_number="LINKED-01",
            invoice_date=date(2026, 11, 4),
            taxable_total=Decimal("1000.00"),
            grand_total=Decimal("1000.00"),
        ),
        actor_user_id=CLIENT_A,
        actor_role="client",
    )
    _, inv_j = await post_accounting_invoice(
        session,
        organization_id=ORG_A,
        invoice_id=inv.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    imp = await import_csv_bank_statement(
        session,
        organization_id=ORG_A,
        bank_account_id=bank.id,
        raw_bytes=(
            b"Date,Narration,Credit,Balance\n2026-11-05,NEFT BETA LINKED-01,1000.00,1000.00\n"
        ),
        actor_user_id=CLIENT_A,
        actor_role="client",
    )
    _, link = await apply_manual_match(
        session,
        organization_id=ORG_A,
        request=ManualMatchCreateRequest(
            bank_transaction_id=imp.transactions[0].id,
            target_type=MatchTargetType.invoice,
            target_id=inv.id,
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert link.settlement_journal_id is not None

    # Blocking direct reversal of BOTH the invoice journal AND the settlement journal while linked
    with pytest.raises(ConflictError):
        await reverse_journal_entry(
            session,
            organization_id=ORG_A,
            journal_id=inv_j.id,
            reversal_date=date(2026, 11, 6),
            reason="Cannot bypass bank match",
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
    with pytest.raises(ConflictError):
        await reverse_journal_entry(
            session,
            organization_id=ORG_A,
            journal_id=link.settlement_journal_id,
            reversal_date=date(2026, 11, 6),
            reason="Cannot reverse settlement directly",
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

    # Atomic rollback check if source sync fails mid-transaction
    async def _boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Simulated mid-reversal review persistence failure")

    monkeypatch.setattr(accounting_db, "create_review_item", _boom)
    inv_unmatched = await create_accounting_invoice(
        session,
        organization_id=ORG_A,
        payload=AccountingInvoiceCreate(
            direction="sales",
            party=PartyInfo(name="Rollback Customer"),
            invoice_number="RB-01",
            invoice_date=date(2026, 11, 5),
            taxable_total=Decimal("500.00"),
            grand_total=Decimal("500.00"),
        ),
    )
    _, rb_j = await post_accounting_invoice(
        session,
        organization_id=ORG_A,
        invoice_id=inv_unmatched.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    await session.commit()
    with pytest.raises(RuntimeError, match="Simulated mid-reversal"):
        async with session.begin():
            await reverse_journal_entry(
                session,
                organization_id=ORG_A,
                journal_id=rb_j.id,
                reversal_date=date(2026, 11, 6),
                reason="Test rollback",
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
    j_after = await get_journal_entry(session, organization_id=ORG_A, journal_id=rb_j.id)
    inv_after = await get_accounting_invoice(
        session, organization_id=ORG_A, invoice_id=inv_unmatched.id
    )
    assert j_after is not None and j_after.status == JournalStatus.posted
    assert inv_after is not None
    assert inv_after.workflow_status == AccountingInvoiceWorkflowStatus.posted
    assert inv_after.posted_journal_id == rb_j.id


async def test_finding2_and_6_rbac_and_system_and_bank_account_guards() -> None:
    session = SqliteAsyncSession()
    by_code = await _seed_orgs_and_staff(session)
    http = _make_client(session)
    rev = {"X-Dev-Role": "reviewer"}

    # Client can submit draft invoices and expenses, read own records, and propose adjustments.
    r_inv = http.post(
        "/api/v1/bookkeeping/invoices",
        json={
            "direction": "sales",
            "party": {"name": "Client Submission Customer"},
            "invoice_number": "RBAC-01",
            "invoice_date": "2026-11-05",
            "taxable_total": "100.00",
            "grand_total": "100.00",
        },
    )
    assert r_inv.status_code == 201
    inv_id = r_inv.json()["id"]

    r_exp = http.post(
        "/api/v1/bookkeeping/expenses",
        json={
            "vendor_name": "Client Office Supply",
            "expense_date": "2026-11-06",
            "taxable_amount": "50.00",
            "total_amount": "50.00",
        },
    )
    assert r_exp.status_code == 201
    exp_id = r_exp.json()["id"]

    # Create custom unused tenant account & draft journal via reviewer first for negative RBAC tests
    custom_unused = http.post(
        "/api/v1/bookkeeping/accounts",
        headers=rev,
        json={"code": "5950", "name": "Temp Custom Expense", "account_type": "expense"},
    )
    assert custom_unused.status_code == 201
    custom_id = custom_unused.json()["id"]

    draft_j = http.post(
        "/api/v1/bookkeeping/journals",
        headers=rev,
        json={
            "entry_date": "2026-11-05",
            "memo": "Draft entry",
            "idempotency_key": "rbac-draft-1",
            "auto_post": False,
            "lines": [
                {"account_id": str(by_code["5100"].id), "debit": "100.00"},
                {"account_id": str(by_code["1010"].id), "credit": "100.00"},
            ],
        },
    )
    assert draft_j.status_code == 201
    draft_jid = draft_j.json()["id"]

    # All client restricted GL / COA / period / matching routes must return 403
    client_forbidden_calls = [
        ("POST", "/api/v1/bookkeeping/accounts/seed-default", {}),
        (
            "POST",
            "/api/v1/bookkeeping/accounts",
            {"code": "5951", "name": "Blocked Client Acct", "account_type": "expense"},
        ),
        ("PATCH", f"/api/v1/bookkeeping/accounts/{custom_id}", {"is_active": False}),
        ("DELETE", f"/api/v1/bookkeeping/accounts/{custom_id}", None),
        ("POST", "/api/v1/bookkeeping/periods", {"period_code": "2026-12"}),
        ("POST", f"/api/v1/bookkeeping/invoices/{inv_id}/post", None),
        ("POST", f"/api/v1/bookkeeping/expenses/{exp_id}/post", None),
        (
            "POST",
            "/api/v1/bookkeeping/journals",
            {
                "entry_date": "2026-11-05",
                "memo": "Client auto post blocked",
                "idempotency_key": "cli-auto",
                "auto_post": True,
                "lines": [
                    {"account_id": str(by_code["5100"].id), "debit": "100.00"},
                    {"account_id": str(by_code["1010"].id), "credit": "100.00"},
                ],
            },
        ),
        (
            "POST",
            "/api/v1/bookkeeping/journals",
            {
                "entry_date": "2026-11-05",
                "memo": "Client manual draft blocked",
                "idempotency_key": "cli-draft",
                "auto_post": False,
                "lines": [
                    {"account_id": str(by_code["5100"].id), "debit": "100.00"},
                    {"account_id": str(by_code["1010"].id), "credit": "100.00"},
                ],
            },
        ),
        ("PATCH", f"/api/v1/bookkeeping/journals/{draft_jid}", {"memo": "Tamper"}),
        ("POST", f"/api/v1/bookkeeping/journals/{draft_jid}/post", None),
        (
            "POST",
            "/api/v1/reconciliation/bank-accounts",
            {
                "account_name": "Blocked Bank",
                "bank_name": "HDFC",
                "account_number_last4": "1111",
            },
        ),
    ]
    for method, url, payload in client_forbidden_calls:
        kwargs = {"json": payload} if payload is not None else {}
        resp = http.request(method, url, **kwargs)
        assert resp.status_code == 403, (
            f"Expected 403 for client {method} {url}, got {resp.status_code}"
        )

    # Direct service-layer client authorization checks
    with pytest.raises(ForbiddenError):
        await post_draft_journal(
            session,
            organization_id=ORG_A,
            journal_id=UUID(draft_jid),
            actor_user_id=CLIENT_A,
            actor_role="client",
        )
    with pytest.raises(ForbiddenError):
        await update_account(
            session,
            organization_id=ORG_A,
            account_id=UUID(custom_id),
            payload=AccountUpdate(is_active=False),
            actor_user_id=CLIENT_A,
            actor_role="client",
        )
    with pytest.raises(ForbiddenError):
        await delete_account(
            session,
            organization_id=ORG_A,
            account_id=UUID(custom_id),
            actor_user_id=CLIENT_A,
            actor_role="client",
        )

    # Finding 6: System default account deactivation blocked even when unused (`5910`)
    assert (
        http.patch(
            f"/api/v1/bookkeeping/accounts/{by_code['5910'].id}",
            headers=rev,
            json={"is_active": False},
        ).status_code
        == 409
    )

    # Create custom bank GL account, link active bank account -> block deactivation & deletion!
    bank_gl2 = http.post(
        "/api/v1/bookkeeping/accounts",
        headers=rev,
        json={"code": "1012", "name": "ICICI Current GL", "account_type": "asset"},
    ).json()
    bank2 = http.post(
        "/api/v1/reconciliation/bank-accounts",
        headers=rev,
        json={
            "account_name": "ICICI Operating",
            "bank_name": "ICICI Bank",
            "account_number_last4": "8888",
            "gl_account_id": bank_gl2["id"],
        },
    )
    assert bank2.status_code == 201
    assert (
        http.patch(
            f"/api/v1/bookkeeping/accounts/{bank_gl2['id']}",
            headers=rev,
            json={"is_active": False},
        ).status_code
        == 409
    )
    assert (
        http.delete(f"/api/v1/bookkeeping/accounts/{bank_gl2['id']}", headers=rev).status_code
        == 409
    )

    # Unused tenant-created account deactivation & deletion work for reviewer
    deact = http.patch(
        f"/api/v1/bookkeeping/accounts/{custom_id}",
        headers=rev,
        json={"is_active": False},
    )
    assert deact.status_code == 200 and deact.json()["is_active"] is False
    assert http.delete(f"/api/v1/bookkeeping/accounts/{custom_id}", headers=rev).status_code == 204


async def test_finding3_expense_gl_validation_and_linked_journal_tracking() -> None:
    session = SqliteAsyncSession()
    by_code = await _seed_orgs_and_staff(session)
    bank = await create_bank_account(
        session,
        organization_id=ORG_A,
        payload=BankAccountCreate(
            account_name="HDFC Bank", bank_name="HDFC Bank", account_number_last4="4321"
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )

    # Opening bank GL 1010 = 10,000
    await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 11, 1),
            memo="Opening Bank",
            idempotency_key="f3-open",
            auto_post=True,
            lines=[
                JournalLineInput(account_id=by_code["1010"].id, debit=Decimal("10000.00")),
                JournalLineInput(account_id=by_code["3000"].id, credit=Decimal("10000.00")),
            ],
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )

    # Expense 1: Paid by Bank (1010)
    exp_bank = await create_accounting_expense(
        session,
        organization_id=ORG_A,
        payload=ExpenseCreate(
            vendor_name="Cloud Host Ltd",
            expense_date=date(2026, 11, 5),
            payment_account_id=by_code["1010"].id,
            taxable_amount=Decimal("1200.00"),
            total_amount=Decimal("1200.00"),
        ),
    )
    _, exp_bank_j = await post_accounting_expense(
        session,
        organization_id=ORG_A,
        expense_id=exp_bank.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )

    # Expense 2: Paid by Cash (1000) — must NEVER auto-match OR manual-match to HDFC Bank (1010)!
    exp_cash = await create_accounting_expense(
        session,
        organization_id=ORG_A,
        payload=ExpenseCreate(
            vendor_name="Petty Cash Cafe",
            expense_date=date(2026, 11, 6),
            payment_account_id=by_code["1000"].id,
            taxable_amount=Decimal("350.00"),
            total_amount=Decimal("350.00"),
        ),
    )
    await post_accounting_expense(
        session,
        organization_id=ORG_A,
        expense_id=exp_cash.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )

    # Cross-tenant expense check setup in ORG_B
    exp_org_b = await create_accounting_expense(
        session,
        organization_id=ORG_B,
        payload=ExpenseCreate(
            vendor_name="Org B Vendor",
            expense_date=date(2026, 11, 6),
            taxable_amount=Decimal("350.00"),
            total_amount=Decimal("350.00"),
        ),
    )
    await post_accounting_expense(
        session,
        organization_id=ORG_B,
        expense_id=exp_org_b.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )

    imp = await import_csv_bank_statement(
        session,
        organization_id=ORG_A,
        bank_account_id=bank.id,
        raw_bytes=(
            b"Date,Narration,Debit,Balance\n"
            b"2026-11-05,IMPS CLOUD HOST LTD,1200.00,8800.00\n"
            b"2026-11-06,UPI PETTY CASH CAFE,350.00,8450.00\n"
        ),
    )
    bank_txn_ok, cash_txn_bad = imp.transactions[0], imp.transactions[1]

    match_res = await run_deterministic_matching(
        session,
        organization_id=ORG_A,
        bank_account_id=bank.id,
        request=MatchRunRequest(period="2026-11"),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert match_res.auto_matched_count == 1
    assert match_res.unmatched_count == 1

    # Cash-paid expense rejected manually
    with pytest.raises(ConflictError):
        await apply_manual_match(
            session,
            organization_id=ORG_A,
            request=ManualMatchCreateRequest(
                bank_transaction_id=cash_txn_bad.id,
                target_type=MatchTargetType.expense,
                target_id=exp_cash.id,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
    # Cross-tenant expense rejected cleanly
    with pytest.raises(NotFoundError):
        await apply_manual_match(
            session,
            organization_id=ORG_A,
            request=ManualMatchCreateRequest(
                bank_transaction_id=cash_txn_bad.id,
                target_type=MatchTargetType.expense,
                target_id=exp_org_b.id,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
    # Duplicate match on already matched expense rejected
    with pytest.raises(ConflictError):
        await apply_manual_match(
            session,
            organization_id=ORG_A,
            request=ManualMatchCreateRequest(
                bank_transaction_id=cash_txn_bad.id,
                target_type=MatchTargetType.expense,
                target_id=exp_bank.id,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

    # list_linked_journal_ids_for_org MUST include exp_bank_j.id!
    linked_jids = await list_linked_journal_ids_for_org(session, organization_id=ORG_A)
    assert exp_bank_j.id in linked_jids

    sess = await create_reconciliation_session(
        session,
        organization_id=ORG_A,
        payload=ReconciliationSessionCreate(
            bank_account_id=bank.id,
            period="2026-11",
            statement_opening_balance=Decimal("10000.00"),
            statement_closing_balance=Decimal("8800.00"),
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    # Check unmatched GL count via compute_reconciliation_report:
    # Unlinked GL entries only contains the opening balance journal (10,000), NOT exp_bank_j!
    rep = await compute_reconciliation_report(session, organization_id=ORG_A, session_id=sess.id)
    assert rep.unmatched_book_gl_entries_count == 1  # only opening capital entry in window

    # Unmatch removes expense journal from linked_jids cleanly
    await unmatch_bank_transaction(
        session,
        organization_id=ORG_A,
        bank_transaction_id=bank_txn_ok.id,
        reason="Test unmatch expense",
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert exp_bank_j.id not in await list_linked_journal_ids_for_org(
        session, organization_id=ORG_A
    )


async def test_finding4_one_to_one_bank_to_gl_isolation_and_update() -> None:
    session = SqliteAsyncSession()
    by_code = await _seed_orgs_and_staff(session)
    http = _make_client(session)
    rev = {"X-Dev-Role": "reviewer"}

    # First bank account binds default 1010 cleanly
    b1 = http.post(
        "/api/v1/reconciliation/bank-accounts",
        headers=rev,
        json={
            "account_name": "HDFC Primary",
            "bank_name": "HDFC Bank",
            "account_number_last4": "4321",
        },
    )
    assert b1.status_code == 201
    b1_id = b1.json()["id"]

    # Second bank account trying default 1010 OR explicit 1010 -> 409 Conflict!
    assert (
        http.post(
            "/api/v1/reconciliation/bank-accounts",
            headers=rev,
            json={
                "account_name": "SBI Secondary",
                "bank_name": "SBI",
                "account_number_last4": "9999",
            },
        ).status_code
        == 409
    )
    assert (
        http.post(
            "/api/v1/reconciliation/bank-accounts",
            headers=rev,
            json={
                "account_name": "SBI Secondary",
                "bank_name": "SBI",
                "account_number_last4": "9999",
                "gl_account_id": str(by_code["1010"].id),
            },
        ).status_code
        == 409
    )

    # Create dedicated GL account 1012 for SBI -> second bank account reconciles independently!
    sbi_gl = await create_account(
        session,
        organization_id=ORG_A,
        payload=AccountCreate(code="1012", name="SBI Bank", account_type=AccountType.asset),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    b2 = http.post(
        "/api/v1/reconciliation/bank-accounts",
        headers=rev,
        json={
            "account_name": "SBI Secondary",
            "bank_name": "SBI",
            "account_number_last4": "9999",
            "gl_account_id": str(sbi_gl.id),
            "opening_balance": "0.00",
        },
    )
    assert b2.status_code == 201
    b2_id = b2.json()["id"]

    # Update name/IFSC works, reassigning to already claimed 1010 fails 409
    assert (
        http.patch(
            f"/api/v1/reconciliation/bank-accounts/{b2_id}",
            headers=rev,
            json={"account_name": "SBI Operating", "ifsc_code": "SBIN0001234"},
        ).status_code
        == 200
    )
    assert (
        http.patch(
            f"/api/v1/reconciliation/bank-accounts/{b2_id}",
            headers=rev,
            json={"gl_account_id": str(by_code["1010"].id)},
        ).status_code
        == 409
    )

    # Fund HDFC (1010) with 10,000 and SBI (1012) with 3,000 -> sessions see ONLY own GL balance!
    await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 11, 1),
            memo="Open HDFC",
            idempotency_key="b1-open",
            auto_post=True,
            lines=[
                JournalLineInput(account_id=by_code["1010"].id, debit=Decimal("10000.00")),
                JournalLineInput(account_id=by_code["3000"].id, credit=Decimal("10000.00")),
            ],
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 11, 1),
            memo="Open SBI",
            idempotency_key="b2-open",
            auto_post=True,
            lines=[
                JournalLineInput(account_id=sbi_gl.id, debit=Decimal("3000.00")),
                JournalLineInput(account_id=by_code["3000"].id, credit=Decimal("3000.00")),
            ],
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    s1 = await create_reconciliation_session(
        session,
        organization_id=ORG_A,
        payload=ReconciliationSessionCreate(
            bank_account_id=UUID(b1_id),
            period="2026-11",
            statement_opening_balance=Decimal("10000.00"),
            statement_closing_balance=Decimal("10000.00"),
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    s2 = await create_reconciliation_session(
        session,
        organization_id=ORG_A,
        payload=ReconciliationSessionCreate(
            bank_account_id=UUID(b2_id),
            period="2026-11",
            statement_opening_balance=Decimal("3000.00"),
            statement_closing_balance=Decimal("3000.00"),
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert s1.book_closing_balance == Decimal("10000.00")
    assert s2.book_closing_balance == Decimal("3000.00")


async def test_finding5_no_silent_500_truncation_in_ledger_matching_or_reports() -> None:
    session = SqliteAsyncSession()
    await _seed_orgs_and_staff(session)
    bank = await create_bank_account(
        session,
        organization_id=ORG_A,
        payload=BankAccountCreate(
            account_name="High Volume HDFC", bank_name="HDFC Bank", account_number_last4="5555"
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    party = await create_party(
        session,
        organization_id=ORG_A,
        payload=AccountingPartyCreate(
            party_type=PartyType.customer,
            name="Volume Retail",
            allow_potential_duplicate=True,
        ),
    )

    # Create and post 525 distinct invoices and import 525 matching bank receipts!
    from backend.db.bookkeeping.tables import (
        accounting_invoices_table,
        journal_entries_table,
        ledger_entries_table,
    )

    by_code = {
        a.code: a for a in await seed_default_chart_of_accounts(session, organization_id=ORG_A)
    }
    period_rows = (
        await session.execute(
            sa.text(
                "SELECT id FROM financial_periods "
                "WHERE organization_id = :org AND period_code = '2026-11'"
            ),
            {"org": str(ORG_A)},
        )
    ).one()
    period_id = UUID(str(period_rows[0]))
    now = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)

    inv_values = []
    je_values = []
    le_values = []
    csv_lines = ["Date,Narration,Reference,Debit,Credit,Balance"]
    running = Decimal("0.00")

    for i in range(1, 526):
        inv_id = uuid4()
        je_id = uuid4()
        amt = Decimal(f"{100 + i}.00")
        inv_num = f"VOL-{i:04d}"
        inv_date = date(2026, 11, (i % 28) + 1)
        inv_values.append(
            {
                "id": inv_id,
                "organization_id": ORG_A,
                "direction": "sales",
                "document_kind": "invoice",
                "related_invoice_id": None,
                "document_id": None,
                "extraction_id": None,
                "party_id": party.id,
                "party_name": party.name,
                "party_gstin": None,
                "party_state_code": None,
                "place_of_supply": None,
                "invoice_number": inv_num,
                "normalized_invoice_number": inv_num,
                "invoice_date": inv_date,
                "due_date": None,
                "period": "2026-11",
                "currency": "INR",
                "is_reverse_charge": False,
                "lines": [],
                "extracted_snapshot": None,
                "taxable_total": amt,
                "cgst_total": Decimal("0.00"),
                "sgst_total": Decimal("0.00"),
                "igst_total": Decimal("0.00"),
                "cess_total": Decimal("0.00"),
                "tcs_amount": Decimal("0.00"),
                "round_off": Decimal("0.00"),
                "grand_total": amt,
                "paid_amount": Decimal("0.00"),
                "field_confidence": Decimal("1.0000"),
                "validation_status": "valid",
                "validation_issues": [],
                "workflow_status": "posted",
                "posted_journal_id": je_id,
                "last_reversed_journal_id": None,
                "last_reversal_journal_id": None,
                "last_reversed_at": None,
                "reversal_count": 0,
                "reviewed_by": REVIEWER,
                "reviewed_at": now,
                "created_at": now,
                "updated_at": now,
            }
        )
        je_values.append(
            {
                "id": je_id,
                "organization_id": ORG_A,
                "entry_number": f"JRN-2026-11-{i:04d}",
                "entry_date": inv_date,
                "period": "2026-11",
                "period_id": period_id,
                "currency": "INR",
                "source_type": "invoice",
                "source_id": inv_id,
                "memo": f"Sales {inv_num}",
                "status": "posted",
                "idempotency_key": f"vol-inv-{i}",
                "created_by": REVIEWER,
                "approved_by": REVIEWER,
                "posted_by": REVIEWER,
                "approved_at": now,
                "posted_at": now,
                "created_at": now,
                "updated_at": now,
            }
        )
        le_values.extend(
            [
                {
                    "id": uuid4(),
                    "journal_id": je_id,
                    "organization_id": ORG_A,
                    "line_no": 1,
                    "entry_date": inv_date,
                    "period": "2026-11",
                    "account_id": by_code["1100"].id,
                    "account_code": "1100",
                    "party_id": party.id,
                    "currency": "INR",
                    "debit": amt,
                    "credit": Decimal("0.00"),
                    "source_type": "invoice",
                    "source_id": inv_id,
                    "memo": inv_num,
                    "created_at": now,
                },
                {
                    "id": uuid4(),
                    "journal_id": je_id,
                    "organization_id": ORG_A,
                    "line_no": 2,
                    "entry_date": inv_date,
                    "period": "2026-11",
                    "account_id": by_code["4010"].id,
                    "account_code": "4010",
                    "party_id": party.id,
                    "currency": "INR",
                    "debit": Decimal("0.00"),
                    "credit": amt,
                    "source_type": "invoice",
                    "source_id": inv_id,
                    "memo": inv_num,
                    "created_at": now,
                },
            ]
        )
        running += amt
        csv_lines.append(
            f"{inv_date.isoformat()},NEFT VOLUME RETAIL {inv_num},"
            f"UTR{i:05d},,{amt:.2f},{running:.2f}"
        )

    await session.execute(sa.insert(journal_entries_table).values(je_values))
    await session.execute(sa.insert(ledger_entries_table).values(le_values))
    await session.execute(sa.insert(accounting_invoices_table).values(inv_values))

    # 1. LedgerReader & keyset helper return ALL 525 invoices (never truncated at 500)
    reader = BookkeepingLedgerReader(session)
    lr_invoices = await reader.list_invoices(ORG_A, "2026-11")
    assert len(lr_invoices) == 525
    assert len({inv.id for inv in lr_invoices}) == 525
    assert (
        len(await list_accounting_invoices_keyset(session, organization_id=ORG_A, period="2026-11"))
        == 525
    )

    # 2. Import 525 transactions & match ALL 525
    csv_bytes = "\n".join(csv_lines).encode("utf-8")
    imp = await import_csv_bank_statement(
        session, organization_id=ORG_A, bank_account_id=bank.id, raw_bytes=csv_bytes
    )
    assert len(imp.transactions) == 525

    match_res = await run_deterministic_matching(
        session,
        organization_id=ORG_A,
        bank_account_id=bank.id,
        request=MatchRunRequest(period="2026-11"),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert match_res.evaluated_count == 525
    assert match_res.auto_matched_count == 525

    # 3. Reconciliation report & completion process all 525 txns without silent omission
    sess = await create_reconciliation_session(
        session,
        organization_id=ORG_A,
        payload=ReconciliationSessionCreate(
            bank_account_id=bank.id,
            period="2026-11",
            statement_opening_balance=Decimal("0.00"),
            statement_closing_balance=running,
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    rep = await compute_reconciliation_report(session, organization_id=ORG_A, session_id=sess.id)
    assert rep.total_statement_transactions == 525
    assert rep.matched_count == 525
    assert rep.ready_to_complete is True
    done = await complete_reconciliation(
        session,
        organization_id=ORG_A,
        session_id=sess.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert done.summary_snapshot["total_statement_transactions"] == 525


async def test_finding8_and_9_zero_amount_csv_and_non_inr_debit_threshold() -> None:
    # Finding 8: zero-amount informational CSV rows skipped cleanly with explicit warning
    parsed = parse_csv_bank_statement(
        raw_bytes=(
            b"Date,Narration,Debit,Credit,Balance\n"
            b"2026-11-01,STATEMENT HEADER INFO SUMMARY,,,10000.00\n"
            b"2026-11-02,UPI VENDOR 001,250.00,0.00,9750.00\n"
            b"2026-11-03,MEMO ZERO ROW,0.00,0.00,9750.00\n"
        )
    )
    assert len(parsed.rows) == 1
    assert parsed.rows[0].amount == Decimal("250.00")
    assert any("CSV_ZERO_AMOUNT_ROWS_SKIPPED" in w for w in parsed.warnings)

    # Finding 9: non-INR (USD) unmatched debit >= 5000 does NOT trigger INR threshold review
    session = SqliteAsyncSession()
    await _seed_orgs_and_staff(session)
    usd_gl = await create_account(
        session,
        organization_id=ORG_A,
        payload=AccountCreate(
            code="1015-USD",
            name="USD EEFC Account",
            account_type=AccountType.asset,
            currency="USD",
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    usd_bank = await create_bank_account(
        session,
        organization_id=ORG_A,
        payload=BankAccountCreate(
            account_name="USD Operating",
            bank_name="HDFC EEFC",
            account_number_last4="7777",
            currency="USD",
            gl_account_id=usd_gl.id,
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    await import_csv_bank_statement(
        session,
        organization_id=ORG_A,
        bank_account_id=usd_bank.id,
        raw_bytes=(
            b"Date,Narration,Debit,Credit,Balance\n"
            b"2026-11-10,WIRE UNKNOWN SUPPLIER,6000.00,,4000.00\n"
        ),
    )
    match_res = await run_deterministic_matching(
        session,
        organization_id=ORG_A,
        bank_account_id=usd_bank.id,
        request=MatchRunRequest(period="2026-11"),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert match_res.unmatched_count == 1
    assert match_res.unmatched_high_value_debit_reviews == 0
    assert match_res.skipped_non_inr_debit_threshold_count == 1
    assert any("strictly to INR" in w for w in match_res.warnings)


async def test_audit_cleanup_reversed_journal_excluded_from_deterministic_matching() -> None:
    session = SqliteAsyncSession()
    by_code = await _seed_orgs_and_staff(session)
    bank = await create_bank_account(
        session,
        organization_id=ORG_A,
        payload=BankAccountCreate(
            account_name="HDFC Matching", bank_name="HDFC Bank", account_number_last4="4455"
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )

    rev_target_j = await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 11, 10),
            memo="Manual adjustment later reversed",
            source_type=JournalSourceType.manual_adjustment,
            idempotency_key="cleanup-j-reversed",
            auto_post=True,
            lines=[
                JournalLineInput(account_id=by_code["1010"].id, debit=Decimal("1500.00")),
                JournalLineInput(account_id=by_code["4900"].id, credit=Decimal("1500.00")),
            ],
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    await reverse_journal_entry(
        session,
        organization_id=ORG_A,
        journal_id=rev_target_j.id,
        reversal_date=date(2026, 11, 11),
        reason="Recorded twice by mistake",
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )

    posted_target_j = await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 11, 10),
            memo="Valid bank interest adjustment",
            source_type=JournalSourceType.manual_adjustment,
            idempotency_key="cleanup-j-posted",
            auto_post=True,
            lines=[
                JournalLineInput(account_id=by_code["1010"].id, debit=Decimal("2200.00")),
                JournalLineInput(account_id=by_code["4900"].id, credit=Decimal("2200.00")),
            ],
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )

    imp = await import_csv_bank_statement(
        session,
        organization_id=ORG_A,
        bank_account_id=bank.id,
        raw_bytes=(
            "Date,Narration,Credit,Balance\n"
            f"2026-11-10,NEFT {rev_target_j.entry_number} REV TEST,1500.00,1500.00\n"
            f"2026-11-10,NEFT {posted_target_j.entry_number} INTEREST,2200.00,3700.00\n"
        ).encode(),
        actor_user_id=CLIENT_A,
        actor_role="client",
    )
    txn_for_reversed, txn_for_posted = imp.transactions

    match_res = await run_deterministic_matching(
        session,
        organization_id=ORG_A,
        bank_account_id=bank.id,
        request=MatchRunRequest(period="2026-11"),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert match_res.evaluated_count == 2
    assert match_res.auto_matched_count == 1
    assert match_res.unmatched_count == 1

    by_txn = {item.bank_transaction_id: item for item in match_res.results}
    assert by_txn[txn_for_reversed.id].outcome == "unmatched"
    assert by_txn[txn_for_reversed.id].candidates == []

    posted_outcome = by_txn[txn_for_posted.id]
    assert posted_outcome.outcome == "auto_matched"
    assert posted_outcome.matched_link is not None
    assert posted_outcome.matched_link.target_type == MatchTargetType.journal_entry
    assert posted_outcome.matched_link.target_id == posted_target_j.id

    with pytest.raises(ConflictError, match="Only posted journal entries can be matched"):
        await apply_manual_match(
            session,
            organization_id=ORG_A,
            request=ManualMatchCreateRequest(
                bank_transaction_id=txn_for_reversed.id,
                target_type=MatchTargetType.journal_entry,
                target_id=rev_target_j.id,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )


async def test_audit_cleanup_service_and_route_staff_auth_for_correction_and_manual_match() -> None:
    session = SqliteAsyncSession()
    by_code = await _seed_orgs_and_staff(session)
    http = _make_client(session)
    rev_headers = {"X-Dev-Role": "reviewer"}
    admin_headers = {"X-Dev-Role": "admin"}

    bank = await create_bank_account(
        session,
        organization_id=ORG_A,
        payload=BankAccountCreate(
            account_name="HDFC Auth", bank_name="HDFC Bank", account_number_last4="5566"
        ),
        actor_user_id=REVIEWER,
        actor_role=Role.reviewer.value,
    )
    inv_a = await create_accounting_invoice(
        session,
        organization_id=ORG_A,
        payload=AccountingInvoiceCreate(
            direction="sales",
            party=PartyInfo(name="Auth Customer A"),
            invoice_number="AUTH-INV-01",
            invoice_date=date(2026, 11, 5),
            taxable_total=Decimal("1000.00"),
            grand_total=Decimal("1000.00"),
        ),
        actor_user_id=CLIENT_A,
        actor_role=Role.client.value,
    )
    inv_b = await create_accounting_invoice(
        session,
        organization_id=ORG_A,
        payload=AccountingInvoiceCreate(
            direction="sales",
            party=PartyInfo(name="Auth Customer B"),
            invoice_number="AUTH-INV-02",
            invoice_date=date(2026, 11, 6),
            taxable_total=Decimal("1500.00"),
            grand_total=Decimal("1500.00"),
        ),
        actor_user_id=CLIENT_A,
        actor_role=Role.client.value,
    )
    await post_accounting_invoice(
        session,
        organization_id=ORG_A,
        invoice_id=inv_b.id,
        actor_user_id=REVIEWER,
        actor_role=Role.reviewer.value,
    )

    j_rev = await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 11, 5),
            memo="Manual credit 1",
            source_type=JournalSourceType.manual_adjustment,
            idempotency_key="auth-j-1",
            auto_post=True,
            lines=[
                JournalLineInput(account_id=by_code["1010"].id, debit=Decimal("400.00")),
                JournalLineInput(account_id=by_code["4900"].id, credit=Decimal("400.00")),
            ],
        ),
        actor_user_id=REVIEWER,
        actor_role=Role.reviewer.value,
    )
    j_adm = await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 11, 6),
            memo="Manual credit 2",
            source_type=JournalSourceType.manual_adjustment,
            idempotency_key="auth-j-2",
            auto_post=True,
            lines=[
                JournalLineInput(account_id=by_code["1010"].id, debit=Decimal("600.00")),
                JournalLineInput(account_id=by_code["4900"].id, credit=Decimal("600.00")),
            ],
        ),
        actor_user_id=ADMIN,
        actor_role=Role.admin.value,
    )
    imp = await import_csv_bank_statement(
        session,
        organization_id=ORG_A,
        bank_account_id=bank.id,
        raw_bytes=(
            b"Date,Narration,Credit,Balance\n"
            b"2026-11-05,NEFT CREDIT ONE,400.00,400.00\n"
            b"2026-11-06,NEFT CREDIT TWO,600.00,1000.00\n"
            b"2026-11-07,NEFT AUTH-INV-02,1500.00,2500.00\n"
        ),
        actor_user_id=CLIENT_A,
        actor_role=Role.client.value,
    )
    txn_rev, txn_adm, txn_route = imp.transactions

    disallowed_roles: tuple[Any, ...] = (
        Role.client.value,
        None,
        "",
        "unknown_role",
        "system",
        "REVIEWER",
    )
    corr_payload = AccountingInvoiceCorrectionRequest(
        taxable_total=Decimal("1000.00"),
        grand_total=Decimal("1000.00"),
        reason="Unauthorized attempt should fail",
    )
    for bad_role in disallowed_roles:
        with pytest.raises(ForbiddenError):
            await correct_and_revalidate_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=inv_a.id,
                payload=corr_payload,
                actor_user_id=CLIENT_A,
                actor_role=bad_role,
            )
        with pytest.raises(ForbiddenError):
            await apply_manual_match(
                session,
                organization_id=ORG_A,
                request=ManualMatchCreateRequest(
                    bank_transaction_id=txn_rev.id,
                    target_type=MatchTargetType.journal_entry,
                    target_id=j_rev.id,
                ),
                actor_user_id=CLIENT_A,
                actor_role=bad_role,
            )

    # Service layer allows authorized staff roles (reviewer & admin)
    corrected_rev = await correct_and_revalidate_invoice(
        session,
        organization_id=ORG_A,
        invoice_id=inv_a.id,
        payload=AccountingInvoiceCorrectionRequest(
            taxable_total=Decimal("1050.00"),
            grand_total=Decimal("1050.00"),
            reason="Reviewer correction",
        ),
        actor_user_id=REVIEWER,
        actor_role=Role.reviewer.value,
    )
    assert corrected_rev.grand_total == Decimal("1050.00")
    assert corrected_rev.workflow_status == AccountingInvoiceWorkflowStatus.approved

    corrected_adm = await correct_and_revalidate_invoice(
        session,
        organization_id=ORG_A,
        invoice_id=inv_a.id,
        payload=AccountingInvoiceCorrectionRequest(
            taxable_total=Decimal("1100.00"),
            grand_total=Decimal("1100.00"),
            reason="Admin correction",
        ),
        actor_user_id=ADMIN,
        actor_role=Role.admin.value,
    )
    assert corrected_adm.grand_total == Decimal("1100.00")
    assert corrected_adm.workflow_status == AccountingInvoiceWorkflowStatus.approved

    _, link_rev = await apply_manual_match(
        session,
        organization_id=ORG_A,
        request=ManualMatchCreateRequest(
            bank_transaction_id=txn_rev.id,
            target_type=MatchTargetType.journal_entry,
            target_id=j_rev.id,
        ),
        actor_user_id=REVIEWER,
        actor_role=Role.reviewer.value,
    )
    assert link_rev.target_id == j_rev.id

    _, link_adm = await apply_manual_match(
        session,
        organization_id=ORG_A,
        request=ManualMatchCreateRequest(
            bank_transaction_id=txn_adm.id,
            target_type=MatchTargetType.journal_entry,
            target_id=j_adm.id,
        ),
        actor_user_id=ADMIN,
        actor_role=Role.admin.value,
    )
    assert link_adm.target_id == j_adm.id

    # Route-level authorization remains enforced (client -> 403, reviewer/admin -> 200)
    assert (
        http.patch(
            f"/api/v1/bookkeeping/invoices/{inv_a.id}/correct",
            json={"reason": "Client HTTP blocked"},
        ).status_code
        == 403
    )
    assert (
        http.post(
            "/api/v1/reconciliation/matches/manual",
            json={
                "bank_transaction_id": str(txn_route.id),
                "target_type": "invoice",
                "target_id": str(inv_b.id),
            },
        ).status_code
        == 403
    )
    assert (
        http.patch(
            f"/api/v1/bookkeeping/invoices/{inv_a.id}/correct",
            headers=rev_headers,
            json={"reason": "Reviewer HTTP allowed"},
        ).status_code
        == 200
    )
    assert (
        http.post(
            "/api/v1/reconciliation/matches/manual",
            headers=admin_headers,
            json={
                "bank_transaction_id": str(txn_route.id),
                "target_type": "invoice",
                "target_id": str(inv_b.id),
            },
        ).status_code
        == 200
    )
