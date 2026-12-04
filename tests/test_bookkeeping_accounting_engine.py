"""Phase 3 Accounting Engine unit, workflow, double-entry, GL, TB, and isolation tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from pydantic import ValidationError

from backend.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from backend.db.bookkeeping.accounting import (
    create_journal_entry,
    get_general_ledger,
    get_trial_balance,
    reverse_journal_entry,
    update_draft_journal_entry,
)
from backend.db.bookkeeping.masters import (
    close_financial_period,
    create_account,
    create_financial_period,
    create_party,
    delete_account,
    list_audit_events,
    list_review_items,
    reopen_financial_period,
    seed_default_chart_of_accounts,
    update_account,
)
from backend.db.document_extractions import document_extractions_table
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountCreate,
    AccountingInvoiceCorrectionRequest,
    AccountingInvoiceCreate,
    AccountingInvoiceFromExtractionRequest,
    AccountingInvoiceLineInput,
    AccountingInvoiceWorkflowStatus,
    AccountingPartyCreate,
    AccountType,
    AccountUpdate,
    BookkeepingReviewDecisionRequest,
    ExpenseClassification,
    ExpenseCreate,
    ExpenseWorkflowStatus,
    FinancialPeriodCreate,
    FinancialPeriodStatus,
    InvoiceDocumentKind,
    JournalEntryCreate,
    JournalEntryUpdate,
    JournalLineInput,
    OpeningBalanceSide,
    PartyType,
)
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    ExtractedInvoiceLine,
    ExtractedInvoicePayload,
    PartyInfo,
)
from backend.services.bookkeeping.accounting import (
    approve_accounting_expense,
    approve_accounting_invoice,
    correct_and_revalidate_invoice,
    create_accounting_expense,
    create_accounting_invoice,
    create_invoice_from_extraction,
    post_accounting_expense,
    post_accounting_invoice,
    post_party_opening_balance,
    resolve_bookkeeping_review,
)
from backend.services.bookkeeping.ledger_reader import BookkeepingLedgerReader
from tests.helpers.fake_pg_session import SqliteAsyncSession

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_A = UUID("11111111-1111-4111-8111-111111111111")
REVIEWER = UUID("11111111-1111-4111-8111-111111111112")
ADMIN = UUID("11111111-1111-4111-8111-111111111113")


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


async def _seed_orgs_and_users(session: SqliteAsyncSession) -> None:
    now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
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
                    "name": "Patel Logistics LLP",
                    "gstin": _gstin("27AABCP9999K1Z"),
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
                    "display_name": "Dev Client A",
                    "email": "client.a@relay.local",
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


def test_accounting_schemas_reject_float_money_and_invalid_normal_balance() -> None:
    with pytest.raises(ValidationError):
        JournalLineInput(account_id=uuid4(), debit=100.5, credit=Decimal("0.00"))  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        JournalLineInput(account_id=uuid4(), debit=Decimal("10.00"), credit=Decimal("10.00"))

    with pytest.raises(ValidationError):
        AccountCreate(
            code="4011",
            name="Bad Income",
            account_type=AccountType.income,
            normal_balance="debit",  # type: ignore[arg-type]
        )

    with pytest.raises(ValidationError):
        AccountingPartyCreate(
            party_type=PartyType.customer,
            name="Opening Without Side",
            opening_balance=Decimal("500.00"),
            opening_balance_side=OpeningBalanceSide.none,
        )


async def test_chart_of_accounts_cycle_duplicate_and_posted_archival_guards() -> None:
    session = SqliteAsyncSession()
    await _seed_orgs_and_users(session)
    accounts = await seed_default_chart_of_accounts(session, organization_id=ORG_A)
    by_code = {a.code: a for a in accounts}
    assert "1010" in by_code and "4010" in by_code and "5100" in by_code

    # Duplicate code rejected
    with pytest.raises(ConflictError):
        await create_account(
            session,
            organization_id=ORG_A,
            payload=AccountCreate(code="1010", name="Dup Bank", account_type=AccountType.asset),
        )

    # Custom child account & circular parent detection
    custom_a = await create_account(
        session,
        organization_id=ORG_A,
        payload=AccountCreate(
            code="5190",
            name="Office Tea",
            account_type=AccountType.expense,
            parent_id=by_code["5100"].id,
        ),
    )
    custom_b = await create_account(
        session,
        organization_id=ORG_A,
        payload=AccountCreate(
            code="5191",
            name="Snacks",
            account_type=AccountType.expense,
            parent_id=custom_a.id,
        ),
    )
    with pytest.raises(ConflictError):
        await update_account(
            session,
            organization_id=ORG_A,
            account_id=custom_a.id,
            payload=AccountUpdate(parent_id=custom_b.id),
        )

    # Cannot delete parent with active child
    with pytest.raises(ConflictError):
        await delete_account(session, organization_id=ORG_A, account_id=custom_a.id)

    # Create open period (reviewer only) & verify client blocked on manual/auto_post journals
    with pytest.raises(ForbiddenError):
        await create_financial_period(
            session,
            organization_id=ORG_A,
            payload=FinancialPeriodCreate(period_code="2026-11"),
            actor_user_id=CLIENT_A,
            actor_role="client",
        )
    await create_financial_period(
        session,
        organization_id=ORG_A,
        payload=FinancialPeriodCreate(period_code="2026-11"),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    with pytest.raises(ForbiddenError):
        await create_journal_entry(
            session,
            organization_id=ORG_A,
            payload=JournalEntryCreate(
                entry_date=date(2026, 11, 5),
                memo="Snacks paid",
                idempotency_key="snacks-client-blocked",
                auto_post=True,
                lines=[
                    JournalLineInput(account_id=custom_b.id, debit=Decimal("250.00")),
                    JournalLineInput(account_id=by_code["1010"].id, credit=Decimal("250.00")),
                ],
            ),
            actor_user_id=CLIENT_A,
            actor_role="client",
        )
    await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 11, 5),
            memo="Snacks paid",
            idempotency_key="snacks-1",
            auto_post=True,
            lines=[
                JournalLineInput(account_id=custom_b.id, debit=Decimal("250.00")),
                JournalLineInput(account_id=by_code["1010"].id, credit=Decimal("250.00")),
            ],
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )

    # Cannot delete or bluntly deactivate an account with posted entries
    with pytest.raises(ConflictError):
        await delete_account(session, organization_id=ORG_A, account_id=custom_b.id)
    with pytest.raises(ConflictError):
        await update_account(
            session,
            organization_id=ORG_A,
            account_id=custom_b.id,
            payload=AccountUpdate(is_active=False),
        )

    # Explicit safe archival works, and subsequent posting to archived account fails
    archived = await update_account(
        session,
        organization_id=ORG_A,
        account_id=custom_b.id,
        payload=AccountUpdate(is_active=False, allow_archive_with_history=True),
    )
    assert not archived.is_active
    with pytest.raises(ConflictError):
        await create_journal_entry(
            session,
            organization_id=ORG_A,
            payload=JournalEntryCreate(
                entry_date=date(2026, 11, 6),
                memo="Should fail on inactive",
                idempotency_key="snacks-2",
                auto_post=True,
                lines=[
                    JournalLineInput(account_id=custom_b.id, debit=Decimal("100.00")),
                    JournalLineInput(account_id=by_code["1010"].id, credit=Decimal("100.00")),
                ],
            ),
        )


async def test_financial_period_overlap_close_and_audited_reopen() -> None:
    session = SqliteAsyncSession()
    await _seed_orgs_and_users(session)
    accounts = await seed_default_chart_of_accounts(session, organization_id=ORG_A)
    by_code = {a.code: a for a in accounts}

    with pytest.raises(ForbiddenError):
        await create_financial_period(
            session,
            organization_id=ORG_A,
            payload=FinancialPeriodCreate(period_code="2026-11"),
            actor_user_id=CLIENT_A,
            actor_role="client",
        )
    nov = await create_financial_period(
        session,
        organization_id=ORG_A,
        payload=FinancialPeriodCreate(period_code="2026-11"),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    # Overlap / duplicate period rejected
    with pytest.raises(ConflictError):
        await create_financial_period(
            session,
            organization_id=ORG_A,
            payload=FinancialPeriodCreate(
                period_code="2026-12",
                start_date=date(2026, 11, 15),
                end_date=date(2026, 12, 15),
            ),
        )

    # Draft journal blocks closing period
    draft = await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 11, 12),
            memo="Draft blocking close",
            idempotency_key="draft-close-block",
            auto_post=False,
            lines=[
                JournalLineInput(account_id=by_code["5100"].id, debit=Decimal("1000.00")),
                JournalLineInput(account_id=by_code["1010"].id, credit=Decimal("1000.00")),
            ],
        ),
    )
    with pytest.raises(ConflictError):
        await close_financial_period(
            session,
            organization_id=ORG_A,
            period_id=nov.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

    # Post the draft, then close succeeds
    from backend.services.bookkeeping.accounting import post_draft_journal

    await post_draft_journal(
        session,
        organization_id=ORG_A,
        journal_id=draft.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    closed = await close_financial_period(
        session,
        organization_id=ORG_A,
        period_id=nov.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert closed.status == FinancialPeriodStatus.closed

    # Closed period blocks posting
    with pytest.raises(ConflictError):
        await create_journal_entry(
            session,
            organization_id=ORG_A,
            payload=JournalEntryCreate(
                entry_date=date(2026, 11, 20),
                memo="Blocked after close",
                idempotency_key="closed-block-1",
                auto_post=True,
                lines=[
                    JournalLineInput(account_id=by_code["5100"].id, debit=Decimal("500.00")),
                    JournalLineInput(account_id=by_code["1010"].id, credit=Decimal("500.00")),
                ],
            ),
        )

    # Client cannot reopen closed period; reviewer can with reason
    with pytest.raises(ForbiddenError):
        await reopen_financial_period(
            session,
            organization_id=ORG_A,
            period_id=nov.id,
            actor_user_id=CLIENT_A,
            actor_role="client",
            reason="Need adjustment",
        )
    reopened = await reopen_financial_period(
        session,
        organization_id=ORG_A,
        period_id=nov.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
        reason="Month-end audit adjustment required",
    )
    assert reopened.status == FinancialPeriodStatus.open
    events, total = await list_audit_events(
        session, organization_id=ORG_A, entity_type="financial_period", entity_id=nov.id
    )
    assert total == 3
    assert len(events) == 3
    assert {e.event_type for e in events} == {
        "period.created",
        "period.closed",
        "period.reopened",
    }
    assert all(
        e.organization_id == ORG_A
        and e.entity_type == "financial_period"
        and e.entity_id == nov.id
        and e.actor_user_id == REVIEWER
        and e.actor_role == "reviewer"
        and e.details.get("period_code") == "2026-11"
        for e in events
    )
    reopened_ev = next(e for e in events if e.event_type == "period.reopened")
    assert reopened_ev.details["reason"] == "Month-end audit adjustment required"

    # Schema guarantees non-increasing created_at with descending UUID PK tie-breaker
    # (random UUIDv4 does not establish causal order when sub-millisecond calls tie on created_at)
    for idx in range(len(events) - 1):
        assert (events[idx].created_at, events[idx].id) > (
            events[idx + 1].created_at,
            events[idx + 1].id,
        )
    events_repeat, total_repeat = await list_audit_events(
        session, organization_id=ORG_A, entity_type="financial_period", entity_id=nov.id
    )
    assert total_repeat == 3
    assert [e.id for e in events_repeat] == [e.id for e in events]


async def test_parties_gstin_unregistered_duplicates_and_opening_balance() -> None:
    session = SqliteAsyncSession()
    await _seed_orgs_and_users(session)
    await seed_default_chart_of_accounts(session, organization_id=ORG_A)
    await create_financial_period(
        session, organization_id=ORG_A, payload=FinancialPeriodCreate(period_code="2026-11")
    )

    # Bad GSTIN checksum rejected
    with pytest.raises(BadRequestError):
        await create_party(
            session,
            organization_id=ORG_A,
            payload=AccountingPartyCreate(
                party_type=PartyType.customer,
                name="Bad GSTIN Corp",
                gstin="29ABCDE1234F1Z0",
            ),
        )

    # Valid unregistered supplier with explicit debit/credit opening balance
    cust = await create_party(
        session,
        organization_id=ORG_A,
        payload=AccountingPartyCreate(
            party_type=PartyType.customer,
            name="Local Kirana Store",
            gstin=None,
            state_code="29",
            opening_balance=Decimal("2500.00"),
            opening_balance_side=OpeningBalanceSide.debit,
            opening_balance_date=date(2026, 11, 1),
        ),
    )
    # Near duplicate unregistered party blocked unless explicitly allowed
    with pytest.raises(ConflictError):
        await create_party(
            session,
            organization_id=ORG_A,
            payload=AccountingPartyCreate(
                party_type=PartyType.customer,
                name="  local  kirana store ",
                gstin=None,
            ),
        )

    # Opening balance posts explicitly against Owner Capital (3000), never revenue (staff only)
    with pytest.raises(ForbiddenError):
        await post_party_opening_balance(
            session,
            organization_id=ORG_A,
            party_id=cust.id,
            actor_user_id=CLIENT_A,
            actor_role="client",
        )
    open_journal = await post_party_opening_balance(
        session,
        organization_id=ORG_A,
        party_id=cust.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    codes = {line.account_code: (line.debit, line.credit) for line in open_journal.lines}
    assert codes == {
        "1100": (Decimal("2500.00"), Decimal("0.00")),
        "3000": (Decimal("0.00"), Decimal("2500.00")),
    }


async def test_journal_idempotency_immutability_reversals_gl_and_trial_balance() -> None:
    session = SqliteAsyncSession()
    await _seed_orgs_and_users(session)
    accounts = await seed_default_chart_of_accounts(session, organization_id=ORG_A)
    by_code = {a.code: a for a in accounts}
    await create_financial_period(
        session, organization_id=ORG_A, payload=FinancialPeriodCreate(period_code="2026-10")
    )
    await create_financial_period(
        session, organization_id=ORG_A, payload=FinancialPeriodCreate(period_code="2026-11")
    )

    # Opening bank cash deposit in Oct 2026: Dr Bank 50,000 Cr Owner Capital 50,000
    j_open = await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 10, 25),
            memo="Capital infusion",
            idempotency_key="cap-1",
            auto_post=True,
            lines=[
                JournalLineInput(account_id=by_code["1010"].id, debit=Decimal("50000.00")),
                JournalLineInput(account_id=by_code["3000"].id, credit=Decimal("50000.00")),
            ],
        ),
    )
    # Idempotent replay returns identical journal
    j_open_replay = await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 10, 25),
            memo="Capital infusion",
            idempotency_key="cap-1",
            auto_post=True,
            lines=[
                JournalLineInput(account_id=by_code["1010"].id, debit=Decimal("50000.00")),
                JournalLineInput(account_id=by_code["3000"].id, credit=Decimal("50000.00")),
            ],
        ),
    )
    assert j_open_replay.id == j_open.id

    # Same idempotency_key with changed amount raises ConflictError
    with pytest.raises(ConflictError):
        await create_journal_entry(
            session,
            organization_id=ORG_A,
            payload=JournalEntryCreate(
                entry_date=date(2026, 10, 25),
                memo="Capital infusion",
                idempotency_key="cap-1",
                auto_post=True,
                lines=[
                    JournalLineInput(account_id=by_code["1010"].id, debit=Decimal("60000.00")),
                    JournalLineInput(account_id=by_code["3000"].id, credit=Decimal("60000.00")),
                ],
            ),
        )

    # Posted journal cannot be edited
    with pytest.raises(ConflictError):
        await update_draft_journal_entry(
            session,
            organization_id=ORG_A,
            journal_id=j_open.id,
            payload=JournalEntryUpdate(memo="Tamper"),
        )

    # Draft entry in Nov 2026 should NOT appear in GL or Trial Balance
    await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 11, 2),
            memo="Unposted draft",
            idempotency_key="draft-unposted-1",
            auto_post=False,
            lines=[
                JournalLineInput(account_id=by_code["5100"].id, debit=Decimal("9999.00")),
                JournalLineInput(account_id=by_code["1010"].id, credit=Decimal("9999.00")),
            ],
        ),
    )

    # Post rent payment in Nov 2026, then reverse it, plus another rent payment
    j_rent1 = await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 11, 5),
            memo="Nov rent mistaken",
            idempotency_key="rent-1",
            auto_post=True,
            lines=[
                JournalLineInput(account_id=by_code["5100"].id, debit=Decimal("10000.00")),
                JournalLineInput(account_id=by_code["1010"].id, credit=Decimal("10000.00")),
            ],
        ),
    )
    j_rev = await reverse_journal_entry(
        session,
        organization_id=ORG_A,
        journal_id=j_rent1.id,
        reversal_date=date(2026, 11, 6),
        reason="Wrong amount",
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert j_rev.reversal_of_journal_id == j_rent1.id
    # Double reversal blocked
    with pytest.raises(ConflictError):
        await reverse_journal_entry(
            session,
            organization_id=ORG_A,
            journal_id=j_rent1.id,
            reversal_date=date(2026, 11, 6),
            reason="Again",
        )

    # GL for Bank (1010) in Nov 2026: opening = 50000.00, rent -10000, rev +10000 -> 50000
    gl_bank = await get_general_ledger(
        session,
        organization_id=ORG_A,
        currency="INR",
        account_id=by_code["1010"].id,
        period="2026-11",
    )
    assert gl_bank.opening_balance == Decimal("50000.00")
    assert [r.running_balance for r in gl_bank.rows] == [
        Decimal("40000.00"),
        Decimal("50000.00"),
    ]
    assert all(r.memo != "Unposted draft" for r in gl_bank.rows)

    # Trial balance cumulative matches debits == credits and reflects 50,000 net bank & capital
    tb = await get_trial_balance(session, organization_id=ORG_A, currency="INR")
    assert tb.is_balanced is True
    assert tb.imbalance_amount == Decimal("0.00")
    assert tb.total_net_debits == Decimal("50000.00")
    assert tb.total_net_credits == Decimal("50000.00")


async def test_journey_a_b_f_extraction_invoice_credit_note_expense_and_ledger_reader() -> None:
    session = SqliteAsyncSession()
    await _seed_orgs_and_users(session)
    await seed_default_chart_of_accounts(session, organization_id=ORG_A)
    await create_financial_period(
        session, organization_id=ORG_A, payload=FinancialPeriodCreate(period_code="2026-11")
    )

    # Seed Phase 1 document & Phase 2 low-confidence extraction for ORG_A
    doc_id = uuid4()
    ext_id = uuid4()
    now = datetime(2026, 11, 10, 10, 0, tzinfo=UTC)
    sup_gstin = _gstin("29AAACV1234F1Z")
    buy_gstin = "29AABCS1429B1ZS"
    await session.execute(
        sa.insert(documents_table).values(
            id=doc_id,
            organization_id=ORG_A,
            client_uploaded_by=CLIENT_A,
            client_uploader_role="client",
            staff_uploaded_by=None,
            staff_uploader_role=None,
            kind="invoice",
            storage_path=f"relay_sanjeet/{ORG_A}/{doc_id}/vendor.pdf",
            status="processed",
            original_filename="vendor.pdf",
            content_type="application/pdf",
            size_bytes=1234,
            uploaded_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    ext_payload = ExtractedInvoicePayload(
        direction="purchase",
        invoice_number="VND-001",
        invoice_date=date(2026, 11, 10),
        period="2026-11",
        supplier=PartyInfo(name="Vendor Supplies Pvt Ltd", gstin=sup_gstin, state_code="29"),
        buyer=PartyInfo(name="Sharma Traders Pvt Ltd", gstin=buy_gstin, state_code="29"),
        place_of_supply="29",
        lines=[
            ExtractedInvoiceLine(
                description="Raw Materials",
                hsn_code="7201",
                quantity=Decimal("10"),
                unit_price=Decimal("100.00"),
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
    ).model_dump(mode="json")

    await session.execute(
        sa.insert(document_extractions_table).values(
            id=ext_id,
            organization_id=ORG_A,
            document_id=doc_id,
            idempotency_key="ext-1",
            content_sha256="a" * 64,
            extractor_version="bookkeeping_v1",
            llm_mode="fake",
            model_id=None,
            prompt_version="v1",
            status="needs_review",
            doc_type=BookkeepingDocType.purchase_invoice.value,
            extraction_method="fake",
            page_count=1,
            ocr_used=False,
            classification_confidence=Decimal("0.7200"),
            overall_confidence=Decimal("0.7200"),
            extracted_payload=ext_payload,
            field_confidences={"grand_total": 0.72},
            source_evidence=[],
            validation_status="needs_review",
            validation_errors=[],
            validation_warnings=[],
            attempt_count=1,
            created_at=now,
            updated_at=now,
        )
    )

    # Create invoice from extraction -> enters needs_review due to 0.72 confidence
    inv = await create_invoice_from_extraction(
        session,
        organization_id=ORG_A,
        request=AccountingInvoiceFromExtractionRequest(extraction_id=ext_id),
        actor_user_id=CLIENT_A,
        actor_role="client",
    )
    assert inv.workflow_status == AccountingInvoiceWorkflowStatus.needs_review
    assert inv.extracted_snapshot is not None
    # Posting blocked without authenticated staff actor or before review
    with pytest.raises(ForbiddenError):
        await post_accounting_invoice(session, organization_id=ORG_A, invoice_id=inv.id)
    with pytest.raises(ConflictError):
        await post_accounting_invoice(
            session,
            organization_id=ORG_A,
            invoice_id=inv.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

    # Cross-tenant isolation: ORG_B cannot see or touch ORG_A's invoice
    with pytest.raises(NotFoundError):
        await approve_accounting_invoice(
            session,
            organization_id=ORG_B,
            invoice_id=inv.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

    # Human reviewer corrects/verifies and posts
    reviews, total_rev = await list_review_items(session, organization_id=ORG_A, entity_id=inv.id)
    assert total_rev == 1
    await resolve_bookkeeping_review(
        session,
        organization_id=ORG_A,
        review_id=reviews[0].id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
        decision=BookkeepingReviewDecisionRequest(status="approved", notes="Verified bill"),
    )
    corrected = await correct_and_revalidate_invoice(
        session,
        organization_id=ORG_A,
        invoice_id=inv.id,
        payload=AccountingInvoiceCorrectionRequest(
            invoice_number="VND-001-REV", reason="Corrected trailing stamp number"
        ),
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert corrected.workflow_status == AccountingInvoiceWorkflowStatus.approved
    assert corrected.extracted_snapshot is not None
    assert corrected.extracted_snapshot["extracted_payload"]["invoice_number"] == "VND-001"

    posted_inv, bill_journal = await post_accounting_invoice(
        session,
        organization_id=ORG_A,
        invoice_id=corrected.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert posted_inv.workflow_status == AccountingInvoiceWorkflowStatus.posted
    line_map = {line.account_code: (line.debit, line.credit) for line in bill_journal.lines}
    assert line_map["5010"] == (Decimal("1000.00"), Decimal("0.00"))
    assert line_map["1200"] == (Decimal("180.00"), Decimal("0.00"))
    assert line_map["2010"] == (Decimal("0.00"), Decimal("1180.00"))

    # Purchase debit note reverses part of the bill (taxable 200, GST 36, total 236)
    dn = await create_accounting_invoice(
        session,
        organization_id=ORG_A,
        payload=AccountingInvoiceCreate(
            direction="purchase",
            document_kind=InvoiceDocumentKind.debit_note,
            related_invoice_id=posted_inv.id,
            party_id=posted_inv.party_id,
            invoice_number="DN-001",
            invoice_date=date(2026, 11, 12),
            lines=[
                AccountingInvoiceLineInput(
                    description="Returned units",
                    quantity=Decimal("2"),
                    unit_price=Decimal("100.00"),
                    taxable_value=Decimal("200.00"),
                    gst_rate=Decimal("18.00"),
                    cgst=Decimal("18.00"),
                    sgst=Decimal("18.00"),
                )
            ],
            taxable_total=Decimal("200.00"),
            cgst_total=Decimal("18.00"),
            sgst_total=Decimal("18.00"),
            grand_total=Decimal("236.00"),
        ),
    )
    _, dn_journal = await post_accounting_invoice(
        session,
        organization_id=ORG_A,
        invoice_id=dn.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    dn_map = {line.account_code: (line.debit, line.credit) for line in dn_journal.lines}
    assert dn_map["2010"] == (Decimal("236.00"), Decimal("0.00"))
    assert dn_map["5010"] == (Decimal("0.00"), Decimal("200.00"))
    assert dn_map["1200"] == (Decimal("0.00"), Decimal("36.00"))

    # Personal vs Business: ambiguous -> review -> personal -> Owner Drawings (3010), no Input GST!
    amb_exp = await create_accounting_expense(
        session,
        organization_id=ORG_A,
        payload=ExpenseCreate(
            vendor_name="Family Dining",
            expense_date=date(2026, 11, 14),
            taxable_amount=Decimal("2000.00"),
            total_amount=Decimal("2000.00"),
            expense_classification=ExpenseClassification.ambiguous,
            is_business_expense=True,
            category_confidence=0.60,
        ),
    )
    assert amb_exp.workflow_status == ExpenseWorkflowStatus.needs_review
    with pytest.raises(ForbiddenError):
        await post_accounting_expense(session, organization_id=ORG_A, expense_id=amb_exp.id)
    with pytest.raises(ConflictError):
        await post_accounting_expense(
            session,
            organization_id=ORG_A,
            expense_id=amb_exp.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

    approved_personal = await approve_accounting_expense(
        session,
        organization_id=ORG_A,
        expense_id=amb_exp.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
        classification=ExpenseClassification.personal,
    )
    _, exp_journal = await post_accounting_expense(
        session,
        organization_id=ORG_A,
        expense_id=approved_personal.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    assert {line.account_code for line in exp_journal.lines} == {"3010", "1010"}

    # RCM invoice check: requires review even when math & GSTIN are valid
    rcm_inv = await create_accounting_invoice(
        session,
        organization_id=ORG_A,
        payload=AccountingInvoiceCreate(
            direction="purchase",
            party=PartyInfo(name="GTA Transport", gstin=_gstin("29AAACG1111A1Z"), state_code="29"),
            invoice_number="RCM-01",
            invoice_date=date(2026, 11, 16),
            is_reverse_charge=True,
            taxable_total=Decimal("5000.00"),
            cgst_total=Decimal("125.00"),
            sgst_total=Decimal("125.00"),
            grand_total=Decimal("5250.00"),
        ),
    )
    assert rcm_inv.workflow_status == AccountingInvoiceWorkflowStatus.needs_review
    assert "REVERSE_CHARGE_REVIEW_REQUIRED" in rcm_inv.validation_issues

    # LedgerReader returns verified posted invoices & posted ledger entries and empty for ORG_B
    reader = BookkeepingLedgerReader(session)
    org_a_invoices = await reader.list_invoices(ORG_A, "2026-11")
    org_b_invoices = await reader.list_invoices(ORG_B, "2026-11")
    assert {i.invoice_number for i in org_a_invoices} == {"VND-001-REV", "DN-001"}
    assert org_b_invoices == []

    org_a_entries = await reader.list_ledger_entries(ORG_A, "2026-11")
    assert len(org_a_entries) == 8  # 3 (bill) + 3 (debit note) + 2 (personal expense)
    period_status = await reader.get_period_status(ORG_A, "2026-11")
    assert period_status.posted_invoices == 2
    assert period_status.posted_ledger_entries == 8
    assert (
        period_status.unprocessed_documents == 1
    )  # ext_id was 'needs_review' in document_extractions

    # Approving and posting the RCM purchase invoice posts both Input & Output RCM GST and excludes
    # tax from Vendor Payable (2010 = taxable_total 5000.00)
    await approve_accounting_invoice(
        session,
        organization_id=ORG_A,
        invoice_id=rcm_inv.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    _, rcm_journal = await post_accounting_invoice(
        session,
        organization_id=ORG_A,
        invoice_id=rcm_inv.id,
        actor_user_id=REVIEWER,
        actor_role="reviewer",
    )
    rcm_map = {line.account_code: (line.debit, line.credit) for line in rcm_journal.lines}
    assert rcm_map["5010"] == (Decimal("5000.00"), Decimal("0.00"))
    assert rcm_map["1200"] == (Decimal("250.00"), Decimal("0.00"))
    assert rcm_map["2100"] == (Decimal("0.00"), Decimal("250.00"))
    assert rcm_map["2010"] == (Decimal("0.00"), Decimal("5000.00"))

    # Third-party unrelated GSTIN on B2B extraction flags TENANT_GSTIN_MISMATCH (invalid, blocked)
    bad_ext_id = uuid4()
    bad_payload = ExtractedInvoicePayload(
        direction="purchase",
        invoice_number="3RDPARTY-01",
        invoice_date=date(2026, 11, 17),
        period="2026-11",
        supplier=PartyInfo(name="Vendor X", gstin=sup_gstin, state_code="29"),
        buyer=PartyInfo(
            name="Unrelated Other Corp",
            gstin=_gstin("27AAACU5555B1Z"),
            state_code="27",
        ),
        place_of_supply="27",
        taxable_total=Decimal("1000.00"),
        igst_total=Decimal("180.00"),
        grand_total=Decimal("1180.00"),
    ).model_dump(mode="json")
    await session.execute(
        sa.insert(document_extractions_table).values(
            id=bad_ext_id,
            organization_id=ORG_A,
            document_id=doc_id,
            idempotency_key="ext-bad-gstin",
            content_sha256="c" * 64,
            extractor_version="bookkeeping_v1",
            llm_mode="fake",
            prompt_version="v1",
            status="completed",
            doc_type=BookkeepingDocType.purchase_invoice.value,
            extraction_method="fake",
            extracted_payload=bad_payload,
            field_confidences={},
            source_evidence=[],
            validation_status="valid",
            validation_errors=[],
            validation_warnings=[],
            attempt_count=1,
            created_at=now,
            updated_at=now,
        )
    )
    bad_inv = await create_invoice_from_extraction(
        session,
        organization_id=ORG_A,
        request=AccountingInvoiceFromExtractionRequest(extraction_id=bad_ext_id),
    )
    assert bad_inv.validation_status == "invalid"
    assert "TENANT_GSTIN_MISMATCH" in bad_inv.validation_issues
    with pytest.raises(ConflictError):
        await post_accounting_invoice(
            session,
            organization_id=ORG_A,
            invoice_id=bad_inv.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )

    # Non-INR currency segregation in COA, journals, and Trial Balance
    usd_bank = await create_account(
        session,
        organization_id=ORG_A,
        payload=AccountCreate(
            code="1015-USD",
            name="USD EEFC Bank",
            account_type=AccountType.asset,
            currency="USD",
        ),
    )
    usd_sales = await create_account(
        session,
        organization_id=ORG_A,
        payload=AccountCreate(
            code="4015-USD",
            name="Export Sales USD",
            account_type=AccountType.income,
            currency="USD",
        ),
    )
    await create_journal_entry(
        session,
        organization_id=ORG_A,
        payload=JournalEntryCreate(
            entry_date=date(2026, 11, 18),
            currency="USD",
            memo="Export receipt USD",
            idempotency_key="usd-sale-1",
            auto_post=True,
            lines=[
                JournalLineInput(account_id=usd_bank.id, debit=Decimal("100.00")),
                JournalLineInput(account_id=usd_sales.id, credit=Decimal("100.00")),
            ],
        ),
    )
    inr_tb = await get_trial_balance(session, organization_id=ORG_A, currency="INR")
    usd_tb = await get_trial_balance(session, organization_id=ORG_A, currency="USD")
    assert inr_tb.is_balanced is True
    assert usd_tb.is_balanced is True
    assert usd_tb.total_debits == Decimal("100.00")
    assert {row.account_code for row in usd_tb.rows} == {"1015-USD", "4015-USD"}
    assert "1015-USD" not in {row.account_code for row in inr_tb.rows}


async def test_audit_events_deterministic_same_timestamp_and_distinct_chronology() -> None:
    """Verify deterministic (created_at DESC, id DESC) ordering across SQLite & Postgres SQL."""
    from sqlalchemy.dialects import postgresql

    from backend.db.bookkeeping.masters import build_list_audit_events_query
    from backend.db.bookkeeping.tables import bookkeeping_audit_events_table

    session = SqliteAsyncSession()
    try:
        await _seed_orgs_and_users(session)
        entity_distinct = uuid4()
        entity_tied = uuid4()

        # 1. Distinct timestamps (including integer-second .000000 vs .000001 boundary) preserve
        # chronological descending order even when UUID tie-breaker order opposes chronology.
        t1 = datetime(2026, 11, 1, 10, 0, 0, 0, tzinfo=UTC)
        t2 = datetime(2026, 11, 1, 10, 0, 0, 1, tzinfo=UTC)
        t3 = datetime(2026, 11, 2, 10, 0, 0, 0, tzinfo=UTC)
        await session.execute(
            sa.insert(bookkeeping_audit_events_table).values(
                [
                    {
                        "id": UUID("ffffffff-ffff-4fff-8fff-ffffffffffff"),
                        "organization_id": ORG_A,
                        "actor_user_id": REVIEWER,
                        "actor_role": "reviewer",
                        "event_type": "period.created",
                        "entity_type": "financial_period",
                        "entity_id": entity_distinct,
                        "details": {"period_code": "2026-11"},
                        "created_at": t1,
                    },
                    {
                        "id": UUID("88888888-8888-4888-8888-888888888888"),
                        "organization_id": ORG_A,
                        "actor_user_id": REVIEWER,
                        "actor_role": "reviewer",
                        "event_type": "period.closed",
                        "entity_type": "financial_period",
                        "entity_id": entity_distinct,
                        "details": {"period_code": "2026-11"},
                        "created_at": t2,
                    },
                    {
                        "id": UUID("11111111-1111-4111-8111-111111111111"),
                        "organization_id": ORG_A,
                        "actor_user_id": REVIEWER,
                        "actor_role": "reviewer",
                        "event_type": "period.reopened",
                        "entity_type": "financial_period",
                        "entity_id": entity_distinct,
                        "details": {"period_code": "2026-11", "reason": "Audit adjustment"},
                        "created_at": t3,
                    },
                ]
            )
        )
        distinct_events, distinct_total = await list_audit_events(
            session,
            organization_id=ORG_A,
            entity_type="financial_period",
            entity_id=entity_distinct,
        )
        assert distinct_total == 3
        assert [e.event_type for e in distinct_events] == [
            "period.reopened",
            "period.closed",
            "period.created",
        ]

        # 2. Identical timestamps are returned deterministically via stable id DESC tie-breaker
        # across repeated reads and paginated slices without drops or duplicates.
        tied_ts = datetime(2026, 11, 5, 12, 30, 0, 123456, tzinfo=UTC)
        tied_ids = [
            UUID("10000000-0000-4000-8000-000000000001"),
            UUID("30000000-0000-4000-8000-000000000003"),
            UUID("20000000-0000-4000-8000-000000000002"),
            UUID("40000000-0000-4000-8000-000000000004"),
        ]
        await session.execute(
            sa.insert(bookkeeping_audit_events_table).values(
                [
                    {
                        "id": eid,
                        "organization_id": ORG_A,
                        "actor_user_id": REVIEWER,
                        "actor_role": "reviewer",
                        "event_type": f"event.{idx}",
                        "entity_type": "financial_period",
                        "entity_id": entity_tied,
                        "details": {"seq_hint": idx},
                        "created_at": tied_ts,
                    }
                    for idx, eid in enumerate(tied_ids)
                ]
            )
        )
        full_a, total_a = await list_audit_events(
            session,
            organization_id=ORG_A,
            entity_type="financial_period",
            entity_id=entity_tied,
        )
        full_b, total_b = await list_audit_events(
            session,
            organization_id=ORG_A,
            entity_type="financial_period",
            entity_id=entity_tied,
        )
        assert total_a == 4 and total_b == 4
        expected_tied_ids = sorted(tied_ids, reverse=True)
        assert [e.id for e in full_a] == expected_tied_ids
        assert [e.id for e in full_b] == expected_tied_ids

        page_1, _ = await list_audit_events(
            session,
            organization_id=ORG_A,
            entity_type="financial_period",
            entity_id=entity_tied,
            limit=2,
            offset=0,
        )
        page_2, _ = await list_audit_events(
            session,
            organization_id=ORG_A,
            entity_type="financial_period",
            entity_id=entity_tied,
            limit=2,
            offset=2,
        )
        assert [e.id for e in page_1 + page_2] == expected_tied_ids

        # 3. Verify PostgreSQL dialect SQL emits the identical deterministic ORDER BY clause.
        pg_stmt, _ = build_list_audit_events_query(
            organization_id=ORG_A,
            entity_type="financial_period",
            entity_id=entity_tied,
            limit=50,
            offset=0,
        )
        pg_sql = str(pg_stmt.compile(dialect=postgresql.dialect()))
        assert (
            "ORDER BY bookkeeping_audit_events.created_at DESC, bookkeeping_audit_events.id DESC"
            in pg_sql
        )

        # 4. Multi-cycle period lifecycle history remains complete even under tied timestamps.
        nov = await create_financial_period(
            session,
            organization_id=ORG_A,
            payload=FinancialPeriodCreate(period_code="2026-10"),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        await close_financial_period(
            session,
            organization_id=ORG_A,
            period_id=nov.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        await reopen_financial_period(
            session,
            organization_id=ORG_A,
            period_id=nov.id,
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            reason="Correction cycle 1",
        )
        await close_financial_period(
            session,
            organization_id=ORG_A,
            period_id=nov.id,
            actor_user_id=ADMIN,
            actor_role="admin",
        )
        lifecycle_events, lifecycle_total = await list_audit_events(
            session,
            organization_id=ORG_A,
            entity_type="financial_period",
            entity_id=nov.id,
        )
        assert lifecycle_total == 4
        assert sorted(e.event_type for e in lifecycle_events) == sorted(
            ["period.created", "period.closed", "period.reopened", "period.closed"]
        )
    finally:
        await session.close()
