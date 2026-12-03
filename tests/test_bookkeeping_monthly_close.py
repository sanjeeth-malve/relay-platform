"""Offline tests for Bookkeeping Phase 5 framework-independent orchestration & contracts."""

from __future__ import annotations

import hashlib
import io
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from PIL import Image, ImageDraw
from pydantic import SecretStr

from backend.core.config import Settings
from backend.core.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from backend.db.bookkeeping.accounting import (
    create_journal_entry,
    get_accounting_expense_by_extraction,
    get_accounting_invoice,
    list_accounting_expenses_keyset,
    list_accounting_invoices_keyset,
    list_journal_entries,
)
from backend.db.bookkeeping.masters import (
    close_financial_period,
    create_account,
    create_financial_period,
    create_review_item,
    decide_review_item,
    list_accounts,
    list_review_items,
    seed_default_chart_of_accounts,
)
from backend.db.bookkeeping.reconciliation import (
    create_bank_account,
    list_bank_transactions_keyset,
)
from backend.db.bookkeeping.tables import (
    accounting_expenses_table,
    bank_match_links_table,
    bank_statements_table,
    bookkeeping_audit_events_table,
    bookkeeping_review_items_table,
    financial_periods_table,
    journal_entries_table,
    ledger_entries_table,
)
from backend.db.document_extractions import document_extractions_table
from backend.db.documents import clients_table, documents_table, user_profiles_table
from backend.integrations.supabase_storage import DownloadedObject
from backend.rules.bookkeeping.monthly_close_rules import (
    BankAccountCloseEvidence,
    evaluate_monthly_close_outcome,
    resolve_authoritative_reconciliation_session,
    select_target_bank_account_id,
)
from backend.rules.gst.india_gst import compute_gstin_check_digit
from backend.schemas.accounting import (
    AccountCreate,
    AccountingInvoiceCreate,
    AccountingInvoiceLineInput,
    AccountingInvoiceWorkflowStatus,
    AccountType,
    BookkeepingReviewDecisionRequest,
    BookkeepingReviewStatus,
    ExpenseClassification,
    ExpenseWorkflowStatus,
    FinancialPeriodCreate,
    JournalEntryCreate,
    JournalLineInput,
    JournalSourceType,
    NormalBalance,
    PeriodStatus,
    TrialBalanceOut,
)
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    Client,
    ExtractedBankStatementPayload,
    ExtractedBankTransactionRow,
    ExtractedInvoiceLine,
    ExtractedInvoicePayload,
    ExtractedReceiptPayload,
    ExtractionValidationStatus,
    FieldTrace,
    GeminiExtractionOutput,
    PartyInfo,
    RawExtractionProviderResult,
)
from backend.schemas.bookkeeping_workflow import (
    BOOKKEEPING_TOOL_CONTRACTS,
    ApplyBankReconciliationMatchesInput,
    ApproveBankAdjustmentToolInput,
    ExtractBookkeepingDocumentInput,
    GetPeriodCloseStatusInput,
    MonthlyCloseDocumentDisposition,
    MonthlyCloseOutcomeStatus,
    MonthlyCloseRunRequest,
    PostApprovedExpenseInput,
    PostApprovedInvoiceInput,
    PostingDecisionStatus,
    PrepareExpenseFromExtractionInput,
    PrepareInvoiceFromExtractionInput,
    ProposeBankAdjustmentToolInput,
    RunBankReconciliationMatchingInput,
    SuggestBankReconciliationMatchesInput,
    ToolContractRiskLevel,
)
from backend.schemas.reconciliation import (
    BankAccountCreate,
    BankTransactionMatchStatus,
    MatchRunRequest,
    ReconciliationReportOut,
    ReconciliationSessionCreate,
    ReconciliationSessionOut,
    ReconciliationSessionStatus,
)
from backend.schemas.shared.documents import DocumentOut
from backend.schemas.shared.enums import AgentResultStatus, DocumentKind, DocumentStatus
from backend.services.bookkeeping.accounting import (
    approve_accounting_expense,
    approve_accounting_invoice,
    create_accounting_invoice,
    post_accounting_invoice,
    reverse_posted_journal,
)
from backend.services.bookkeeping.monthly_close import (
    run_monthly_close,
    tool_apply_bank_reconciliation_matches,
    tool_approve_bank_adjustment,
    tool_extract_document,
    tool_get_period_close_status,
    tool_post_approved_expense,
    tool_post_approved_invoice,
    tool_prepare_expense_from_extraction,
    tool_prepare_invoice_from_extraction,
    tool_propose_bank_adjustment,
    tool_run_bank_reconciliation_matching,
    tool_suggest_bank_reconciliation_matches,
)
from backend.services.bookkeeping.reconciliation import (
    create_reconciliation_session,
    run_deterministic_matching,
)
from backend.services.document_extractors import ExtractionProviderError, FakeDocumentExtractor
from backend.services.document_parsing import ParsedDocument
from backend.services.documents import DocumentTransactionError
from tests.helpers.fake_pg_session import SqliteAsyncSession

ORG_A = UUID("22222222-2222-4222-8222-222222222222")
ORG_B = UUID("22222222-2222-4222-8222-222222222299")
CLIENT_A = UUID("11111111-1111-4111-8111-111111111111")
CLIENT_B = UUID("11111111-1111-4111-8111-111111111199")
REVIEWER = UUID("11111111-1111-4111-8111-111111111112")
ADMIN = UUID("11111111-1111-4111-8111-111111111113")


def _gstin(prefix14: str) -> str:
    return f"{prefix14}{compute_gstin_check_digit(prefix14)}"


def _test_settings() -> Settings:
    return Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        DB_SCHEMA="relay_sanjeet",
        DATABASE_URL="postgresql://postgres:fake_pw@localhost:5432/postgres",
    )


def _png_bytes(label: str) -> bytes:
    """Create distinct valid PNG bytes for fake Supabase downloads."""
    img = Image.new("RGB", (240, 80), color=(250, 250, 250))
    draw = ImageDraw.Draw(img)
    draw.text((10, 20), label, fill=(20, 20, 20))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _DictStorageClient:
    """Offline storage client returning pre-registered object bytes."""

    def __init__(self, objects: dict[str, bytes] | None = None) -> None:
        self.objects: dict[str, bytes] = dict(objects or {})

    async def download_object(self, path: str, *, max_bytes: int = 10_485_760) -> DownloadedObject:
        del max_bytes
        if path not in self.objects:
            raise KeyError(f"Missing fake object: {path}")
        raw = self.objects[path]
        return DownloadedObject(
            bucket="documents",
            path=path,
            content_type="image/png",
            size_bytes=len(raw),
            content=raw,
        )


class _ScriptedExtractor:
    """Deterministic fake extractor per document_id (falls back to FakeDocumentExtractor)."""

    def __init__(self, scripts: dict[UUID, RawExtractionProviderResult | Exception]) -> None:
        self.scripts = scripts
        self.calls: list[UUID] = []
        self._fallback = FakeDocumentExtractor()

    async def extract(
        self,
        parsed: ParsedDocument,
        *,
        document: DocumentOut,
        client_context: Client | None = None,
    ) -> RawExtractionProviderResult:
        self.calls.append(document.id)
        item = self.scripts.get(document.id)
        if item is None:
            return await self._fallback.extract(
                parsed, document=document, client_context=client_context
            )
        if isinstance(item, Exception):
            raise item
        return item


def _make_invoice_result(
    *,
    invoice_number: str | None = "INV-2026-001",
    invoice_date: date | None = date(2026, 11, 10),
    direction: str = "sales",
    party_name: str = "Mehta Retail Pvt Ltd",
    party_gstin: str | None = None,
    party_state_code: str = "29",
    taxable: Decimal = Decimal("1000.00"),
    cgst: Decimal = Decimal("90.00"),
    sgst: Decimal = Decimal("90.00"),
    grand_total: Decimal | None = None,
    confidence: float = 0.96,
) -> RawExtractionProviderResult:
    org_party = PartyInfo(
        name="Sharma Traders Pvt Ltd",
        gstin=_gstin("29AABCS1429B1Z"),
        state_code="29",
    )
    counter_gstin = party_gstin or _gstin(f"{party_state_code}AABCM4444L1Z")
    counter_party = PartyInfo(
        name=party_name,
        gstin=counter_gstin,
        state_code=party_state_code,
    )
    supplier, buyer = (
        (org_party, counter_party) if direction == "sales" else (counter_party, org_party)
    )
    total = grand_total if grand_total is not None else (taxable + cgst + sgst)
    period_str = f"{invoice_date.year:04d}-{invoice_date.month:02d}" if invoice_date else "2026-11"
    payload = ExtractedInvoicePayload(
        direction=direction,  # type: ignore[arg-type]
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        period=period_str,
        supplier=supplier,
        buyer=buyer,
        place_of_supply="29",
        lines=[
            ExtractedInvoiceLine(
                description="Consulting Services",
                hsn_code="9983",
                quantity=Decimal("1"),
                unit_price=taxable,
                taxable_value=taxable,
                gst_rate=Decimal("18.00"),
                cgst=cgst,
                sgst=sgst,
                igst=Decimal("0.00"),
            )
        ],
        taxable_total=taxable,
        cgst_total=cgst,
        sgst_total=sgst,
        igst_total=Decimal("0.00"),
        grand_total=total,
        currency="INR",
    )
    doc_type = (
        BookkeepingDocType.sales_invoice
        if direction == "sales"
        else BookkeepingDocType.purchase_invoice
    )
    return RawExtractionProviderResult(
        output=GeminiExtractionOutput(
            doc_type=doc_type,
            classification_confidence=0.98,
            invoice=payload,
            field_traces=[
                FieldTrace(
                    field_path="invoice_number",
                    confidence=confidence,
                    source_page=1,
                    source_method="fake",
                    source_excerpt=f"Invoice {invoice_number or 'missing'}",
                ),
                FieldTrace(
                    field_path="invoice_date",
                    confidence=confidence,
                    source_page=1,
                    source_method="fake",
                    source_excerpt=str(invoice_date or "missing"),
                ),
                FieldTrace(
                    field_path="grand_total",
                    confidence=confidence,
                    source_page=1,
                    source_method="fake",
                    source_excerpt=f"Total {total}",
                ),
            ],
        ),
        llm_mode="fake",
        model_id="fake-bookkeeping-v1",
        prompt_version="bookkeeping_extract_v1",
    )


def _make_receipt_result(
    *,
    merchant_name: str = "CloudHost India",
    merchant_gstin: str | None = None,
    include_gstin: bool = True,
    receipt_date: date | None = date(2026, 11, 12),
    taxable: Decimal = Decimal("500.00"),
    cgst: Decimal = Decimal("45.00"),
    sgst: Decimal = Decimal("45.00"),
    category_confidence: float = 0.92,
    is_ambiguous: bool = False,
) -> RawExtractionProviderResult:
    grand = taxable + cgst + sgst
    period_str = f"{receipt_date.year:04d}-{receipt_date.month:02d}" if receipt_date else "2026-11"
    resolved_gstin = (
        merchant_gstin
        if merchant_gstin is not None
        else (_gstin("29AABCH5555N1Z") if include_gstin else None)
    )
    payload = ExtractedReceiptPayload(
        merchant_name=merchant_name,
        merchant_gstin=resolved_gstin,
        merchant_state_code="29",
        place_of_supply="29",
        receipt_number="RCPT-101",
        receipt_date=receipt_date,
        period=period_str,
        payment_method="bank_transfer",
        category_hint="Operating Expenses",
        category_confidence=category_confidence,
        is_business_expense_ambiguous=is_ambiguous,
        lines=[
            ExtractedInvoiceLine(
                description="Hosting Subscription",
                quantity=Decimal("1"),
                unit_price=taxable,
                taxable_value=taxable,
                gst_rate=Decimal("18.00"),
                cgst=cgst,
                sgst=sgst,
                igst=Decimal("0.00"),
            )
        ],
        taxable_total=taxable,
        cgst_total=cgst,
        sgst_total=sgst,
        igst_total=Decimal("0.00"),
        grand_total=grand,
        currency="INR",
    )
    return RawExtractionProviderResult(
        output=GeminiExtractionOutput(
            doc_type=BookkeepingDocType.expense_receipt,
            classification_confidence=0.95,
            expense_receipt=payload,
            field_traces=[
                FieldTrace(
                    field_path="merchant_name",
                    confidence=0.95,
                    source_page=1,
                    source_method="fake",
                    source_excerpt=merchant_name,
                ),
                FieldTrace(
                    field_path="receipt_date",
                    confidence=0.95,
                    source_page=1,
                    source_method="fake",
                    source_excerpt=str(receipt_date or "missing"),
                ),
                FieldTrace(
                    field_path="grand_total",
                    confidence=0.95,
                    source_page=1,
                    source_method="fake",
                    source_excerpt=str(grand),
                ),
            ],
        ),
        llm_mode="fake",
        model_id="fake-bookkeeping-v1",
        prompt_version="bookkeeping_extract_v1",
    )


def _make_bank_statement_result(
    *,
    last4: str | None = "4321",
    rows: list[ExtractedBankTransactionRow],
    opening_balance: Decimal = Decimal("0.00"),
    closing_balance: Decimal | None = None,
) -> RawExtractionProviderResult:
    net = sum(
        (r.amount if r.direction == "credit" else -r.amount for r in rows),
        Decimal("0.00"),
    )
    closing = closing_balance if closing_balance is not None else (opening_balance + net)
    payload = ExtractedBankStatementPayload(
        bank_name="HDFC Bank",
        account_number_last4=last4,
        statement_period_start=date(2026, 11, 1),
        statement_period_end=date(2026, 11, 30),
        opening_balance=opening_balance,
        closing_balance=closing,
        currency="INR",
        transactions=rows,
    )
    return RawExtractionProviderResult(
        output=GeminiExtractionOutput(
            doc_type=BookkeepingDocType.bank_statement,
            classification_confidence=0.97,
            bank_statement=payload,
            field_traces=[
                FieldTrace(
                    field_path="closing_balance",
                    confidence=0.96,
                    source_page=1,
                    source_method="fake",
                    source_excerpt=f"Closing {closing}",
                )
            ],
        ),
        llm_mode="fake",
        model_id="fake-bookkeeping-v1",
        prompt_version="bookkeeping_extract_v1",
    )


async def _seed_orgs_accounts_and_period(
    session: SqliteAsyncSession,
    *,
    seed_bank: bool = True,
    seed_org_b_data: bool = False,
    seed_period: bool = True,
) -> dict[UUID, dict[str, UUID]]:
    now = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    async with session.begin():
        await session.execute(
            sa.insert(clients_table).values(
                [
                    {
                        "id": ORG_A,
                        "name": "Sharma Traders Pvt Ltd",
                        "gstin": _gstin("29AABCS1429B1Z"),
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
                        "display_name": "Client User A",
                        "email": "client.a@relay.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": CLIENT_B,
                        "organization_id": ORG_B,
                        "role": "client",
                        "display_name": "Client User B",
                        "email": "client.b@relay.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": REVIEWER,
                        "organization_id": None,
                        "role": "reviewer",
                        "display_name": "Reviewer",
                        "email": "reviewer@relay.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": ADMIN,
                        "organization_id": None,
                        "role": "admin",
                        "display_name": "Admin",
                        "email": "admin@relay.local",
                        "is_active": True,
                        "created_at": now,
                        "updated_at": now,
                    },
                ]
            )
        )

        meta: dict[UUID, dict[str, UUID]] = {}
        orgs = [ORG_A, ORG_B] if seed_org_b_data else [ORG_A]
        for idx, org_id in enumerate(orgs):
            coas = await seed_default_chart_of_accounts(session, organization_id=org_id)
            by_code = {a.code: a for a in coas}
            if seed_period:
                await create_financial_period(
                    session,
                    organization_id=org_id,
                    payload=FinancialPeriodCreate(period_code="2026-11"),
                    actor_user_id=REVIEWER,
                    actor_role="reviewer",
                )
            org_info: dict[str, UUID] = {"bank_gl_id": by_code["1010"].id}
            if seed_bank:
                bank_acct = await create_bank_account(
                    session,
                    organization_id=org_id,
                    payload=BankAccountCreate(
                        gl_account_id=by_code["1010"].id,
                        account_name=f"HDFC Current {idx}",
                        bank_name="HDFC Bank",
                        account_number_last4="4321" if idx == 0 else "9876",
                        currency="INR",
                    ),
                    actor_user_id=REVIEWER,
                    actor_role="reviewer",
                )
                org_info["bank_account_id"] = bank_acct.id
            meta[org_id] = org_info
    return meta


async def _add_document(
    session: SqliteAsyncSession,
    storage: _DictStorageClient,
    *,
    organization_id: UUID,
    kind: DocumentKind,
    filename: str,
    image_bytes: bytes | None = None,
    document_id: UUID | None = None,
    order_offset_seconds: int = 0,
) -> UUID:
    doc_id = document_id or uuid4()
    raw = image_bytes if image_bytes is not None else _png_bytes(f"{doc_id}-{filename}")
    path = f"relay_sanjeet/{organization_id}/{doc_id}/{filename}"
    storage.objects[path] = raw
    now = datetime(2026, 11, 15, 10, 0, tzinfo=UTC) + timedelta(seconds=order_offset_seconds)
    uploader = CLIENT_A if organization_id == ORG_A else CLIENT_B
    async with session.begin():
        await session.execute(
            sa.insert(documents_table).values(
                id=doc_id,
                organization_id=organization_id,
                client_uploaded_by=uploader,
                client_uploader_role="client",
                staff_uploaded_by=None,
                staff_uploader_role=None,
                kind=kind.value,
                storage_path=path,
                status=DocumentStatus.uploaded.value,
                original_filename=filename,
                content_type="image/png",
                size_bytes=len(raw),
                uploaded_at=now,
                created_at=now,
                updated_at=now,
            )
        )
    return doc_id


@pytest.mark.asyncio
async def test_phase5_end_to_end_orchestration_with_human_approval_gate() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        meta = await _seed_orgs_accounts_and_period(session)
        bank_acct_id = meta[ORG_A]["bank_account_id"]

        inv_doc = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.invoice, filename="inv1.png"
        )
        exp_doc = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.other, filename="exp1.png"
        )
        stmt_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="stmt1.png",
        )

        extractor = _ScriptedExtractor(
            {
                inv_doc: _make_invoice_result(invoice_number="INV-2026-101"),
                exp_doc: _make_receipt_result(merchant_name="CloudHost India"),
                stmt_doc: _make_bank_statement_result(
                    last4="4321",
                    opening_balance=Decimal("0.00"),
                    closing_balance=Decimal("590.00"),
                    rows=[
                        ExtractedBankTransactionRow(
                            date=date(2026, 11, 11),
                            narration="NEFT INV-2026-101 Mehta Retail",
                            direction="credit",
                            amount=Decimal("1180.00"),
                            balance=Decimal("1180.00"),
                        ),
                        ExtractedBankTransactionRow(
                            date=date(2026, 11, 13),
                            narration="NEFT CloudHost India hosting",
                            direction="debit",
                            amount=Decimal("590.00"),
                            balance=Decimal("590.00"),
                        ),
                    ],
                ),
            }
        )

        # First pass: AI extracts and stages drafts, but MUST NOT auto-post unapproved AI drafts
        pass1 = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                bank_account_id=bank_acct_id,
                auto_post_eligible=True,
                apply_exact_bank_matches=False,
                idempotency_key="close-2026-11-pass1",
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert pass1.workflow_mode == "domain_orchestration_only"
        assert pass1.shared_task_executed is False
        assert pass1.verifier_checked is False
        assert len(pass1.pending_platform_dependencies) == 4
        assert pass1.outcome_status == MonthlyCloseOutcomeStatus.needs_review
        assert pass1.ready_for_period_close is False
        assert all(
            p.status == PostingDecisionStatus.skipped_requires_approval
            for p in pass1.posting_outcomes
        )
        assert len(pass1.match_results) == 1
        assert pass1.match_results[0].auto_matched_count == 0
        assert pass1.to_agent_result().status == AgentResultStatus.needs_review

        # Human approves the staged invoice & expense and opens a reconciliation session
        async with session.begin():
            invs = await list_accounting_invoices_keyset(session, organization_id=ORG_A)
            exps = await list_accounting_expenses_keyset(session, organization_id=ORG_A)
            assert (
                len(invs) == 1 and invs[0].workflow_status == AccountingInvoiceWorkflowStatus.draft
            )
            assert len(exps) == 1 and exps[0].workflow_status == ExpenseWorkflowStatus.draft

            await approve_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=invs[0].id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            await approve_accounting_expense(
                session,
                organization_id=ORG_A,
                expense_id=exps[0].id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
                classification=ExpenseClassification.business,
            )
            recon_sess = await create_reconciliation_session(
                session,
                organization_id=ORG_A,
                payload=ReconciliationSessionCreate(
                    bank_account_id=bank_acct_id,
                    period="2026-11",
                    statement_opening_balance=Decimal("0.00"),
                    statement_closing_balance=Decimal("590.00"),
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )

        # Second pass after human approval: posts GL journals, matches rows, completes recon
        pass2 = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                bank_account_id=bank_acct_id,
                reconciliation_session_id=recon_sess.id,
                auto_post_eligible=True,
                apply_exact_bank_matches=True,
                post_settlement_journals=True,
                human_approved_bank_matching=True,
                bank_matching_approved_by=REVIEWER,
                complete_reconciliation_if_ready=True,
                idempotency_key="close-2026-11-pass2",
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert pass2.outcome_status == MonthlyCloseOutcomeStatus.ready_to_close
        assert pass2.ready_for_period_close is True
        assert pass2.blocking_reasons == []
        assert all(p.status == PostingDecisionStatus.posted for p in pass2.posting_outcomes)
        assert len(pass2.match_results) == 1
        assert pass2.match_results[0].auto_matched_count == 2
        assert pass2.completed_reconciliation_session is not None
        assert (
            pass2.completed_reconciliation_session.status == ReconciliationSessionStatus.completed
        )
        assert pass2.trial_balance.is_balanced is True
        assert pass2.pending_review_count == 0
        assert pass2.period_status.posted_invoices == 1
        assert pass2.period_status.posted_ledger_entries >= 4
        agent_res = pass2.to_agent_result()
        assert agent_res.status == AgentResultStatus.completed
        assert agent_res.needs_review is False
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_duplicate_documents_content_and_identical_file_hash() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        await _seed_orgs_accounts_and_period(session, seed_bank=False)
        shared_bytes = _png_bytes("identical-invoice-scan")
        doc1 = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="inv_orig.png",
            image_bytes=shared_bytes,
        )
        doc2_same_bytes = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="inv_reupload.png",
            image_bytes=shared_bytes,
        )
        doc3_same_inv_num = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="inv_rescan.png",
        )
        inv_payload = _make_invoice_result(invoice_number="INV-DUP-77")
        extractor = _ScriptedExtractor(
            {
                doc1: inv_payload,
                doc2_same_bytes: inv_payload,
                doc3_same_inv_num: inv_payload,
            }
        )

        res = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                document_ids=[doc1, doc2_same_bytes, doc3_same_inv_num],
                auto_post_eligible=True,
                run_bank_matching=False,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        by_doc = {d.document_id: d for d in res.document_outcomes}
        assert by_doc[doc1].disposition == MonthlyCloseDocumentDisposition.staged_invoice
        assert (
            by_doc[doc2_same_bytes].disposition == MonthlyCloseDocumentDisposition.duplicate_flagged
        )
        assert by_doc[doc2_same_bytes].review_item_id is not None
        assert (
            by_doc[doc3_same_inv_num].disposition
            == MonthlyCloseDocumentDisposition.duplicate_flagged
        )
        assert by_doc[doc3_same_inv_num].review_item_id is not None
        assert res.outcome_status == MonthlyCloseOutcomeStatus.needs_review
        assert res.ready_for_period_close is False
        assert res.pending_review_count >= 2
        assert all(
            p.status == PostingDecisionStatus.skipped_requires_approval
            for p in res.posting_outcomes
        )
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_invalid_extraction_low_confidence_and_missing_information() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        await _seed_orgs_accounts_and_period(session, seed_bank=False)
        doc_invalid = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="bad_math.png",
        )
        doc_low_conf = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="blurry.png",
        )
        doc_missing = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="nodate.png",
        )

        extractor = _ScriptedExtractor(
            {
                # Bad GST total vs taxable+cgst+sgst -> Phase 2 validation_status == invalid
                doc_invalid: _make_invoice_result(
                    invoice_number="INV-BAD-1",
                    grand_total=Decimal("9999.00"),
                ),
                # Key field confidence < 0.80 -> needs_review
                doc_low_conf: _make_invoice_result(
                    invoice_number="INV-LOW-2",
                    confidence=0.52,
                ),
                # Missing invoice_date -> cannot stage cleanly
                doc_missing: _make_invoice_result(
                    invoice_number="INV-MISS-3",
                    invoice_date=None,
                ),
            }
        )

        res = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                auto_post_eligible=True,
                run_bank_matching=False,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        by_doc = {d.document_id: d for d in res.document_outcomes}
        assert by_doc[doc_invalid].validation_status == ExtractionValidationStatus.invalid
        assert by_doc[doc_invalid].disposition == MonthlyCloseDocumentDisposition.needs_review
        assert by_doc[doc_invalid].target_entity_id is None
        assert by_doc[doc_invalid].review_item_id is not None

        assert by_doc[doc_low_conf].disposition == MonthlyCloseDocumentDisposition.needs_review
        assert by_doc[doc_low_conf].target_entity_type == "accounting_invoice"
        assert by_doc[doc_low_conf].review_item_id is not None

        assert (
            by_doc[doc_missing].disposition == MonthlyCloseDocumentDisposition.missing_information
        )
        assert by_doc[doc_missing].review_item_id is not None
        assert any("invoice_date" in reason for reason in by_doc[doc_missing].reasons)

        assert res.outcome_status == MonthlyCloseOutcomeStatus.needs_review
        assert res.ready_for_period_close is False
        assert res.pending_review_count == 3
        assert res.period_status.posted_invoices == 0
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_approval_required_guardrails_and_tool_wrappers() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        meta = await _seed_orgs_accounts_and_period(session)
        bank_acct_id = meta[ORG_A]["bank_account_id"]

        inv_doc = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.invoice, filename="inv.png"
        )
        exp_doc = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.other, filename="exp.png"
        )
        stmt_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="stmt.png",
        )
        extractor = _ScriptedExtractor(
            {
                inv_doc: _make_invoice_result(invoice_number="INV-GUARD-1"),
                exp_doc: _make_receipt_result(
                    merchant_name="Office Depot", category_confidence=0.90
                ),
                stmt_doc: _make_bank_statement_result(
                    last4="4321",
                    rows=[
                        ExtractedBankTransactionRow(
                            date=date(2026, 11, 20),
                            narration="Monthly SMS and bank charges",
                            direction="debit",
                            amount=Decimal("236.00"),
                            balance=Decimal("764.00"),
                        )
                    ],
                    opening_balance=Decimal("1000.00"),
                    closing_balance=Decimal("764.00"),
                ),
            }
        )

        # Tool extraction -> invoice & expense staging via thin tool wrappers
        inv_ext = await tool_extract_document(
            session,
            ExtractBookkeepingDocumentInput(
                organization_id=ORG_A,
                document_id=inv_doc,
                actor_user_id=CLIENT_A,
                actor_role="client",
            ),
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        exp_ext = await tool_extract_document(
            session,
            ExtractBookkeepingDocumentInput(
                organization_id=ORG_A,
                document_id=exp_doc,
                actor_user_id=CLIENT_A,
                actor_role="client",
            ),
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        inv_out = await tool_prepare_invoice_from_extraction(
            session,
            PrepareInvoiceFromExtractionInput(
                organization_id=ORG_A,
                extraction_id=inv_ext.extraction.id,
                actor_user_id=CLIENT_A,
                actor_role="client",
            ),
        )
        exp_out = await tool_prepare_expense_from_extraction(
            session,
            PrepareExpenseFromExtractionInput(
                organization_id=ORG_A,
                extraction_id=exp_ext.extraction.id,
                actor_user_id=CLIENT_A,
                actor_role="client",
            ),
        )

        # Even direct tool_post_approved_* MUST reject unapproved drafts and client role
        with pytest.raises(ConflictError):
            await tool_post_approved_invoice(
                session,
                PostApprovedInvoiceInput(
                    organization_id=ORG_A,
                    invoice_id=inv_out.invoice.id,
                    actor_user_id=REVIEWER,
                    actor_role="reviewer",
                ),
            )
        with pytest.raises(ConflictError):
            await tool_post_approved_expense(
                session,
                PostApprovedExpenseInput(
                    organization_id=ORG_A,
                    expense_id=exp_out.expense.id,
                    actor_user_id=REVIEWER,
                    actor_role="reviewer",
                ),
            )
        with pytest.raises(ForbiddenError):
            await tool_post_approved_invoice(
                session,
                PostApprovedInvoiceInput(
                    organization_id=ORG_A,
                    invoice_id=inv_out.invoice.id,
                    actor_user_id=CLIENT_A,
                    actor_role="client",
                ),
            )

        # Stage statement (suggestions-only default), then test adjustment gate
        res = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                document_ids=[stmt_doc],
                bank_account_id=bank_acct_id,
                auto_post_eligible=False,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert res.ready_for_period_close is False

        async with session.begin():
            txns = await list_bank_transactions_keyset(
                session, organization_id=ORG_A, bank_account_id=bank_acct_id
            )
        assert len(txns) == 1

        proposed = await tool_propose_bank_adjustment(
            session,
            ProposeBankAdjustmentToolInput(
                organization_id=ORG_A,
                bank_transaction_id=txns[0].id,
                memo="Bank fee",
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            ),
        )
        assert proposed.review_item_id is not None

        with pytest.raises(ForbiddenError):
            await tool_approve_bank_adjustment(
                session,
                ApproveBankAdjustmentToolInput(
                    organization_id=ORG_A,
                    bank_transaction_id=txns[0].id,
                    actor_user_id=CLIENT_A,
                    actor_role="client",
                ),
            )

        approved_adj = await tool_approve_bank_adjustment(
            session,
            ApproveBankAdjustmentToolInput(
                organization_id=ORG_A,
                bank_transaction_id=txns[0].id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            ),
        )
        assert approved_adj.journal_entry.total_debit == Decimal("236.00")

        # Verify tool contract descriptors require approval for consequential posting actions
        assert (
            BOOKKEEPING_TOOL_CONTRACTS["bookkeeping.post_approved_invoice"].risk_level
            == ToolContractRiskLevel.consequential
        )
        assert (
            BOOKKEEPING_TOOL_CONTRACTS["bookkeeping.post_approved_invoice"].requires_human_approval
            is True
        )
        assert (
            BOOKKEEPING_TOOL_CONTRACTS["bookkeeping.get_period_close_status"].risk_level
            == ToolContractRiskLevel.read
        )
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_posting_failure_isolation_and_closed_period_guard() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        # Omit FinancialPeriod('2026-11') so human-approved posting hits period-missing error
        await _seed_orgs_accounts_and_period(session, seed_bank=False, seed_period=False)
        inv_doc = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.invoice, filename="inv.png"
        )
        extractor = _ScriptedExtractor(
            {inv_doc: _make_invoice_result(invoice_number="INV-POSTFAIL-1")}
        )

        # Stage and human-approve invoice first
        await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11", auto_post_eligible=False, run_bank_matching=False
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        async with session.begin():
            invs = await list_accounting_invoices_keyset(session, organization_id=ORG_A)
            await approve_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=invs[0].id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            summary = await tool_get_period_close_status(
                session, GetPeriodCloseStatusInput(organization_id=ORG_A, period="2026-11")
            )
            assert summary.period_status.posted_invoices == 0
            assert summary.period_status.has_period_record is False

        failed_res = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11", auto_post_eligible=True, run_bank_matching=False
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert failed_res.outcome_status == MonthlyCloseOutcomeStatus.failed
        assert failed_res.ready_for_period_close is False
        assert len(failed_res.posting_outcomes) == 1
        assert failed_res.posting_outcomes[0].status == PostingDecisionStatus.failed
        assert failed_res.posting_outcomes[0].error_code is not None
        assert failed_res.to_agent_result().status == AgentResultStatus.failed

        # Close period -> policy blocks cleanly as skipped_ineligible without calling GL post
        async with session.begin():
            period_obj = await create_financial_period(
                session,
                organization_id=ORG_A,
                payload=FinancialPeriodCreate(period_code="2026-11"),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            await close_financial_period(
                session,
                organization_id=ORG_A,
                period_id=period_obj.id,
                actor_user_id=ADMIN,
                actor_role="admin",
            )
        closed_res = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11", auto_post_eligible=True, run_bank_matching=False
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert closed_res.posting_outcomes[0].status == PostingDecisionStatus.skipped_ineligible
        assert closed_res.ready_for_period_close is False
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_reconciliation_exceptions_high_value_debit_and_last4_mismatch() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        meta = await _seed_orgs_accounts_and_period(session)
        bank_acct_id = meta[ORG_A]["bank_account_id"]

        stmt_good = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="stmt_good.png",
        )
        stmt_bad_last4 = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="stmt_wrong_acct.png",
        )
        extractor = _ScriptedExtractor(
            {
                stmt_good: _make_bank_statement_result(
                    last4="4321",
                    opening_balance=Decimal("10000.00"),
                    closing_balance=Decimal("2500.00"),
                    rows=[
                        ExtractedBankTransactionRow(
                            date=date(2026, 11, 22),
                            narration="RTGS Unexplained Director Withdrawal",
                            direction="debit",
                            amount=Decimal("7500.00"),  # >= INR 5,000 threshold -> review!
                            balance=Decimal("2500.00"),
                        )
                    ],
                ),
                stmt_bad_last4: _make_bank_statement_result(
                    last4="9999",  # Mismatched with registered '4321'
                    opening_balance=Decimal("0.00"),
                    closing_balance=Decimal("100.00"),
                    rows=[
                        ExtractedBankTransactionRow(
                            date=date(2026, 11, 23),
                            narration="Other Account Entry",
                            direction="credit",
                            amount=Decimal("100.00"),
                            balance=Decimal("100.00"),
                        )
                    ],
                ),
            }
        )

        res = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                bank_account_id=bank_acct_id,
                run_bank_matching=True,
                apply_exact_bank_matches=False,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        by_doc = {d.document_id: d for d in res.document_outcomes}
        assert (
            by_doc[stmt_good].disposition == MonthlyCloseDocumentDisposition.imported_bank_statement
        )
        assert by_doc[stmt_bad_last4].disposition == MonthlyCloseDocumentDisposition.needs_review
        assert by_doc[stmt_bad_last4].review_item_id is not None

        assert len(res.match_results) == 1
        assert res.match_results[0].unmatched_high_value_debit_reviews == 1
        assert res.outcome_status == MonthlyCloseOutcomeStatus.needs_review
        assert res.ready_for_period_close is False
        assert res.pending_review_count >= 2

        # Verify stmt_good txn stays unmatched with an unmatched_debit review item
        async with session.begin():
            txns = await list_bank_transactions_keyset(
                session, organization_id=ORG_A, bank_account_id=bank_acct_id
            )
            assert any(t.match_status == BankTransactionMatchStatus.unmatched for t in txns)
            reviews, _ = await list_review_items(
                session, organization_id=ORG_A, status=BookkeepingReviewStatus.pending
            )
            assert any(r.kind == "unmatched_debit" for r in reviews)
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_strict_tenant_isolation() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        meta = await _seed_orgs_accounts_and_period(session, seed_org_b_data=True)
        org_b_bank_id = meta[ORG_B]["bank_account_id"]

        doc_a = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.invoice, filename="a.png"
        )
        doc_b = await _add_document(
            session, storage, organization_id=ORG_B, kind=DocumentKind.invoice, filename="b.png"
        )
        extractor = _ScriptedExtractor(
            {
                doc_a: _make_invoice_result(invoice_number="INV-ORGA-1"),
                doc_b: _make_invoice_result(invoice_number="INV-ORGB-1"),
            }
        )

        # Passing Org B document_id or bank_account_id under Org A fails cleanly with NotFoundError
        with pytest.raises(NotFoundError):
            await run_monthly_close(
                session,
                organization_id=ORG_A,
                request=MonthlyCloseRunRequest(period="2026-11", document_ids=[doc_b]),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
                storage_client=storage,  # type: ignore[arg-type]
                extractor=extractor,
                settings=settings,
            )

        with pytest.raises(NotFoundError):
            await run_monthly_close(
                session,
                organization_id=ORG_A,
                request=MonthlyCloseRunRequest(period="2026-11", bank_account_id=org_b_bank_id),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
                storage_client=storage,  # type: ignore[arg-type]
                extractor=extractor,
                settings=settings,
            )

        # Running Org A with document_ids=[] processes only Org A documents and never touches Org B
        res_a = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11"),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert [d.document_id for d in res_a.document_outcomes] == [doc_a]
        assert doc_b not in extractor.calls
        async with session.begin():
            assert await list_accounting_invoices_keyset(session, organization_id=ORG_B) == []
            items_b, total_b = await list_review_items(
                session, organization_id=ORG_B, status=BookkeepingReviewStatus.pending
            )
            assert items_b == [] and total_b == 0
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_retry_and_idempotency_no_duplicate_expenses_or_journals() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        meta = await _seed_orgs_accounts_and_period(session)
        bank_acct_id = meta[ORG_A]["bank_account_id"]

        inv_doc = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.invoice, filename="inv.png"
        )
        exp_doc = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.other, filename="exp.png"
        )
        stmt_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="stmt.png",
        )
        extractor = _ScriptedExtractor(
            {
                inv_doc: _make_invoice_result(invoice_number="INV-IDEM-1"),
                exp_doc: _make_receipt_result(merchant_name="Courier Express"),
                stmt_doc: _make_bank_statement_result(
                    last4="4321",
                    opening_balance=Decimal("0.00"),
                    closing_balance=Decimal("1180.00"),
                    rows=[
                        ExtractedBankTransactionRow(
                            date=date(2026, 11, 15),
                            narration="NEFT INV-IDEM-1 Mehta Retail",
                            direction="credit",
                            amount=Decimal("1180.00"),
                            balance=Decimal("1180.00"),
                        )
                    ],
                ),
            }
        )

        # First staging run
        run1 = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                bank_account_id=bank_acct_id,
                auto_post_eligible=False,
                idempotency_key="idem-key-1",
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert all(not d.reused_cached_extraction for d in run1.document_outcomes)
        calls_after_run1 = len(extractor.calls)

        # Retry before approval: cached extractions and reused invoice/expense/statement!
        run2 = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                bank_account_id=bank_acct_id,
                auto_post_eligible=False,
                idempotency_key="idem-key-1",
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert len(extractor.calls) == calls_after_run1  # Zero duplicate LLM/extractor calls
        assert all(d.reused_cached_extraction for d in run2.document_outcomes)
        assert all(d.reused_existing_target for d in run2.document_outcomes)

        # Approve, post once, then retry with auto_post_eligible=True -> already_posted
        async with session.begin():
            invs = await list_accounting_invoices_keyset(session, organization_id=ORG_A)
            exps = await list_accounting_expenses_keyset(session, organization_id=ORG_A)
            assert len(invs) == 1
            assert len(exps) == 1  # Specifically verifies NO duplicate accounting_expenses rows!
            await approve_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=invs[0].id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            await approve_accounting_expense(
                session,
                organization_id=ORG_A,
                expense_id=exps[0].id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
                classification=ExpenseClassification.business,
            )

        run3 = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                bank_account_id=bank_acct_id,
                auto_post_eligible=True,
                idempotency_key="idem-key-2",
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert all(p.status == PostingDecisionStatus.posted for p in run3.posting_outcomes)

        run4 = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                bank_account_id=bank_acct_id,
                auto_post_eligible=True,
                idempotency_key="idem-key-2",
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert all(p.status == PostingDecisionStatus.already_posted for p in run4.posting_outcomes)
        async with session.begin():
            journals, total_j = await list_journal_entries(session, organization_id=ORG_A)
            stmt_cnt = int(
                (
                    await session.execute(
                        sa.select(sa.func.count())
                        .select_from(bank_statements_table)
                        .where(bank_statements_table.c.organization_id == ORG_A)
                    )
                ).scalar_one()
            )
            assert total_j == 2 and len(journals) == 2  # Exactly 1 invoice + 1 expense journal
            assert stmt_cnt == 1
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_partial_failure_and_recovery_reclaims_failed_document() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        await _seed_orgs_accounts_and_period(session, seed_bank=False)
        doc_good = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.invoice, filename="good.png"
        )
        doc_flaky = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.invoice, filename="flaky.png"
        )

        flaky_extractor = _ScriptedExtractor(
            {
                doc_good: _make_invoice_result(invoice_number="INV-PARTIAL-GOOD"),
                doc_flaky: ExtractionProviderError("Transient upstream timeout"),
            }
        )

        partial_res = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", run_bank_matching=False),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=flaky_extractor,
            settings=settings,
        )
        by_doc1 = {d.document_id: d for d in partial_res.document_outcomes}
        assert by_doc1[doc_good].disposition == MonthlyCloseDocumentDisposition.staged_invoice
        assert by_doc1[doc_flaky].disposition == MonthlyCloseDocumentDisposition.extraction_failed
        assert partial_res.outcome_status == MonthlyCloseOutcomeStatus.failed
        assert partial_res.ready_for_period_close is False
        async with session.begin():
            flaky_status = (
                await session.execute(
                    sa.select(documents_table.c.status).where(documents_table.c.id == doc_flaky)
                )
            ).scalar_one()
            assert flaky_status == DocumentStatus.failed.value

        # Recovery pass: replace transient failure with valid extraction; failed doc is reclaimed!
        recovered_extractor = _ScriptedExtractor(
            {
                doc_good: _make_invoice_result(invoice_number="INV-PARTIAL-GOOD"),
                doc_flaky: _make_invoice_result(invoice_number="INV-PARTIAL-RECOVERED"),
            }
        )
        recovered_res = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", run_bank_matching=False),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=recovered_extractor,
            settings=settings,
        )
        by_doc2 = {d.document_id: d for d in recovered_res.document_outcomes}
        assert by_doc2[doc_good].disposition == MonthlyCloseDocumentDisposition.staged_invoice
        assert by_doc2[doc_good].reused_cached_extraction is True
        assert by_doc2[doc_good].reused_existing_target is True
        assert by_doc2[doc_flaky].disposition == MonthlyCloseDocumentDisposition.staged_invoice
        assert by_doc2[doc_flaky].reused_cached_extraction is False
        async with session.begin():
            flaky_status2 = (
                await session.execute(
                    sa.select(documents_table.c.status).where(documents_table.c.id == doc_flaky)
                )
            ).scalar_one()
            assert flaky_status2 == DocumentStatus.processed.value
        # Still awaits human approval before posting
        assert recovered_res.outcome_status == MonthlyCloseOutcomeStatus.needs_review
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_rejects_active_transaction_passed_to_run_monthly_close() -> None:
    session = SqliteAsyncSession()
    try:
        async with session.begin():
            with pytest.raises(DocumentTransactionError):
                await run_monthly_close(
                    session,
                    organization_id=ORG_A,
                    request=MonthlyCloseRunRequest(period="2026-11"),
                )
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_low_confidence_and_missing_info_expense_receipt() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        await _seed_orgs_accounts_and_period(session, seed_bank=False)
        exp_ambig = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.other, filename="ambig.png"
        )
        exp_low_cat = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.other, filename="lowcat.png"
        )
        exp_no_date = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.other, filename="nodate.png"
        )
        extractor = _ScriptedExtractor(
            {
                exp_ambig: _make_receipt_result(merchant_name="Hotel & Spa", is_ambiguous=True),
                exp_low_cat: _make_receipt_result(
                    merchant_name="General Store", category_confidence=0.42
                ),
                exp_no_date: _make_receipt_result(merchant_name="Cab Co", receipt_date=None),
            }
        )

        res = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                auto_post_eligible=True,
                run_bank_matching=False,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        by_doc = {d.document_id: d for d in res.document_outcomes}
        assert by_doc[exp_ambig].disposition == MonthlyCloseDocumentDisposition.needs_review
        assert by_doc[exp_ambig].review_item_id is not None
        assert by_doc[exp_low_cat].disposition == MonthlyCloseDocumentDisposition.needs_review
        assert by_doc[exp_low_cat].review_item_id is not None
        assert (
            by_doc[exp_no_date].disposition == MonthlyCloseDocumentDisposition.missing_information
        )
        assert by_doc[exp_no_date].review_item_id is not None
        assert res.outcome_status == MonthlyCloseOutcomeStatus.needs_review
        assert res.ready_for_period_close is False
        assert res.pending_review_count == 3
        assert all(
            p.status == PostingDecisionStatus.skipped_requires_approval
            for p in res.posting_outcomes
        )
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_ambiguous_bank_match_and_bank_selection_rules() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        meta = await _seed_orgs_accounts_and_period(session)
        bank_acct_id = meta[ORG_A]["bank_account_id"]

        inv1_doc = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.invoice, filename="inv_a.png"
        )
        inv2_doc = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.invoice, filename="inv_b.png"
        )
        stmt_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="stmt_ambig.png",
        )
        extractor = _ScriptedExtractor(
            {
                inv1_doc: _make_invoice_result(invoice_number="INV-AMB-1", party_name="Alpha Co"),
                inv2_doc: _make_invoice_result(invoice_number="INV-AMB-2", party_name="Alpha Co"),
                stmt_doc: _make_bank_statement_result(
                    last4="4321",
                    opening_balance=Decimal("0.00"),
                    closing_balance=Decimal("1180.00"),
                    rows=[
                        ExtractedBankTransactionRow(
                            date=date(2026, 11, 18),
                            narration="NEFT Alpha Co payment",
                            direction="credit",
                            amount=Decimal("1180.00"),
                            balance=Decimal("1180.00"),
                        )
                    ],
                ),
            }
        )

        # Stage, approve both invoices, and post them so both are eligible match candidates
        await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                bank_account_id=bank_acct_id,
                auto_post_eligible=False,
                run_bank_matching=False,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        async with session.begin():
            invs = await list_accounting_invoices_keyset(session, organization_id=ORG_A)
            for inv in invs:
                await approve_accounting_invoice(
                    session,
                    organization_id=ORG_A,
                    invoice_id=inv.id,
                    actor_user_id=REVIEWER,
                    actor_role="reviewer",
                )

        # Verify tool_run_bank_reconciliation_matching safe defaults (suggestions only)
        tool_req = RunBankReconciliationMatchingInput(
            organization_id=ORG_A,
            bank_account_id=bank_acct_id,
            period="2026-11",
            actor_user_id=REVIEWER,
            actor_role="reviewer",
        )
        assert tool_req.auto_apply_exact is False and tool_req.post_settlement_journal is False

        close_res = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                auto_post_eligible=True,
                apply_exact_bank_matches=True,
                human_approved_bank_matching=True,
                bank_matching_approved_by=REVIEWER,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert len(close_res.match_results) == 1
        assert close_res.match_results[0].ambiguous_count == 1
        assert close_res.outcome_status == MonthlyCloseOutcomeStatus.needs_review
        assert close_res.ready_for_period_close is False

        direct_match = await tool_run_bank_reconciliation_matching(session, tool_req)
        assert direct_match.evaluated_count == 0 or direct_match.auto_matched_count == 0

        # Verify pure bank account resolution helper branches
        from backend.db.bookkeeping.reconciliation import list_bank_accounts

        async with session.begin():
            accts = await list_bank_accounts(session, organization_id=ORG_A, active_only=True)
        assert (
            select_target_bank_account_id(
                requested_bank_account_id=None, active_bank_accounts=accts, last4_hint="4321"
            )
            == bank_acct_id
        )
        assert (
            select_target_bank_account_id(
                requested_bank_account_id=None, active_bank_accounts=accts, last4_hint="0000"
            )
            is None
        )
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# Phase 5 Independent Audit Remediation Regression Suites (H-1..H-3, M-1..M-4, L-1)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_phase5_h1_bank_matching_authorization_and_approval_contracts() -> None:
    assert (
        BOOKKEEPING_TOOL_CONTRACTS["bookkeeping.suggest_bank_matches"].risk_level
        == ToolContractRiskLevel.write
    )
    assert (
        BOOKKEEPING_TOOL_CONTRACTS["bookkeeping.suggest_bank_matches"].requires_human_approval
        is False
    )
    assert (
        BOOKKEEPING_TOOL_CONTRACTS["bookkeeping.apply_bank_matches"].risk_level
        == ToolContractRiskLevel.consequential
    )
    assert (
        BOOKKEEPING_TOOL_CONTRACTS["bookkeeping.apply_bank_matches"].requires_human_approval is True
    )
    assert (
        BOOKKEEPING_TOOL_CONTRACTS["bookkeeping.run_bank_matching"].risk_level
        == ToolContractRiskLevel.consequential
    )
    assert (
        BOOKKEEPING_TOOL_CONTRACTS["bookkeeping.run_bank_matching"].requires_human_approval is True
    )

    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        meta = await _seed_orgs_accounts_and_period(session)
        bank_acct_id = meta[ORG_A]["bank_account_id"]

        inv_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="h1_inv.png",
        )
        stmt_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="h1_stmt.png",
        )
        extractor = _ScriptedExtractor(
            {
                inv_doc: _make_invoice_result(invoice_number="INV-H1-001"),
                stmt_doc: _make_bank_statement_result(
                    last4="4321",
                    opening_balance=Decimal("0.00"),
                    closing_balance=Decimal("1180.00"),
                    rows=[
                        ExtractedBankTransactionRow(
                            date=date(2026, 11, 11),
                            narration="NEFT INV-H1-001 Mehta Retail",
                            direction="credit",
                            amount=Decimal("1180.00"),
                            balance=Decimal("1180.00"),
                        )
                    ],
                ),
            }
        )

        await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", run_bank_matching=False),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        async with session.begin():
            invs = await list_accounting_invoices_keyset(session, organization_id=ORG_A)
            inv_id = invs[0].id
            await approve_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=inv_id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
        await tool_post_approved_invoice(
            session,
            PostApprovedInvoiceInput(
                organization_id=ORG_A,
                invoice_id=inv_id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            ),
        )

        # Direct run_deterministic_matching MUST reject missing, system, and client actors
        for bad_uid, bad_role in [(None, None), (None, "system"), (CLIENT_A, "client")]:
            with pytest.raises(ForbiddenError):
                async with session.begin():
                    await run_deterministic_matching(
                        session,
                        organization_id=ORG_A,
                        bank_account_id=bank_acct_id,
                        request=MatchRunRequest(period="2026-11", auto_apply_exact=True),
                        actor_user_id=bad_uid,
                        actor_role=bad_role,
                    )

        # Suggest wrapper rejects non-staff and allows verified reviewer in suggestion-only mode
        with pytest.raises(ForbiddenError):
            await tool_suggest_bank_reconciliation_matches(
                session,
                SuggestBankReconciliationMatchesInput(
                    organization_id=ORG_A,
                    bank_account_id=bank_acct_id,
                    period="2026-11",
                    actor_user_id=CLIENT_A,
                    actor_role="client",
                ),
            )
        suggest_res = await tool_suggest_bank_reconciliation_matches(
            session,
            SuggestBankReconciliationMatchesInput(
                organization_id=ORG_A,
                bank_account_id=bank_acct_id,
                period="2026-11",
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            ),
        )
        assert suggest_res.auto_matched_count == 0
        assert len(suggest_res.results) == 1
        assert len(suggest_res.results[0].candidates) == 1
        assert suggest_res.results[0].matched_link is None

        # Apply / run_bank_matching MUST reject unapproved or client-approved attempts
        with pytest.raises(ForbiddenError):
            await tool_apply_bank_reconciliation_matches(
                session,
                ApplyBankReconciliationMatchesInput(
                    organization_id=ORG_A,
                    bank_account_id=bank_acct_id,
                    period="2026-11",
                    human_approved=False,
                    actor_user_id=REVIEWER,
                    actor_role="reviewer",
                ),
            )
        with pytest.raises(ForbiddenError):
            await tool_apply_bank_reconciliation_matches(
                session,
                ApplyBankReconciliationMatchesInput(
                    organization_id=ORG_A,
                    bank_account_id=bank_acct_id,
                    period="2026-11",
                    human_approved=True,
                    approved_by=CLIENT_A,
                    actor_user_id=REVIEWER,
                    actor_role="reviewer",
                ),
            )
        with pytest.raises(ForbiddenError):
            await tool_run_bank_reconciliation_matching(
                session,
                RunBankReconciliationMatchingInput(
                    organization_id=ORG_A,
                    bank_account_id=bank_acct_id,
                    period="2026-11",
                    auto_apply_exact=True,
                    post_settlement_journal=True,
                    human_approved=False,
                    actor_user_id=REVIEWER,
                    actor_role="reviewer",
                ),
            )
        with pytest.raises(ForbiddenError):
            await run_monthly_close(
                session,
                organization_id=ORG_A,
                request=MonthlyCloseRunRequest(
                    period="2026-11",
                    bank_account_id=bank_acct_id,
                    apply_exact_bank_matches=True,
                    human_approved_bank_matching=False,
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
                storage_client=storage,  # type: ignore[arg-type]
                extractor=extractor,
                settings=settings,
            )

        # Confirm zero side effects before explicit human approval
        async with session.begin():
            link_cnt = int(
                (
                    await session.execute(
                        sa.select(sa.func.count())
                        .select_from(bank_match_links_table)
                        .where(bank_match_links_table.c.organization_id == ORG_A)
                    )
                ).scalar_one()
            )
            inv_before = await get_accounting_invoice(
                session, organization_id=ORG_A, invoice_id=inv_id
            )
            _, journal_cnt_before = await list_journal_entries(session, organization_id=ORG_A)
            assert link_cnt == 0
            assert inv_before is not None and inv_before.paid_amount == Decimal("0.00")
            assert journal_cnt_before == 1

        # Explicit human approval allows applying exact matches + posting settlement journal
        applied = await tool_apply_bank_reconciliation_matches(
            session,
            ApplyBankReconciliationMatchesInput(
                organization_id=ORG_A,
                bank_account_id=bank_acct_id,
                period="2026-11",
                post_settlement_journal=True,
                human_approved=True,
                approved_by=ADMIN,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            ),
        )
        assert applied.auto_matched_count == 1
        assert applied.results[0].matched_link is not None
        assert applied.results[0].matched_link.settlement_journal_id is not None
        async with session.begin():
            _, journal_cnt_after = await list_journal_entries(session, organization_id=ORG_A)
            inv_after = await get_accounting_invoice(
                session, organization_id=ORG_A, invoice_id=inv_id
            )
            assert journal_cnt_after == 2
            assert inv_after is not None and inv_after.paid_amount == Decimal("1180.00")
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_h2_idempotent_staging_and_review_dedup_on_conflict() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        await _seed_orgs_accounts_and_period(session, seed_bank=False)
        inv_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="h2_inv.png",
        )
        exp_doc = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.other, filename="h2_exp.png"
        )
        extractor = _ScriptedExtractor(
            {
                inv_doc: _make_invoice_result(invoice_number="INV-H2-1"),
                exp_doc: _make_receipt_result(merchant_name="CloudHost India"),
            }
        )

        # Unauthenticated / system callers are rejected on mutating tool wrappers
        for bad_uid, bad_role in [(None, None), (None, "system")]:
            with pytest.raises(ForbiddenError):
                await tool_extract_document(
                    session,
                    ExtractBookkeepingDocumentInput(
                        organization_id=ORG_A,
                        document_id=inv_doc,
                        actor_user_id=bad_uid,
                        actor_role=bad_role,
                    ),
                    storage_client=storage,  # type: ignore[arg-type]
                    extractor=extractor,
                    settings=settings,
                )

        inv_ext = await tool_extract_document(
            session,
            ExtractBookkeepingDocumentInput(
                organization_id=ORG_A,
                document_id=inv_doc,
                actor_user_id=CLIENT_A,
                actor_role="client",
            ),
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        exp_ext = await tool_extract_document(
            session,
            ExtractBookkeepingDocumentInput(
                organization_id=ORG_A,
                document_id=exp_doc,
                actor_user_id=CLIENT_A,
                actor_role="client",
            ),
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )

        # Preparing invoice/expense twice returns single canonical row and sets reused_existing
        inv1 = await tool_prepare_invoice_from_extraction(
            session,
            PrepareInvoiceFromExtractionInput(
                organization_id=ORG_A,
                extraction_id=inv_ext.extraction.id,
                actor_user_id=CLIENT_A,
                actor_role="client",
            ),
        )
        inv2 = await tool_prepare_invoice_from_extraction(
            session,
            PrepareInvoiceFromExtractionInput(
                organization_id=ORG_A,
                extraction_id=inv_ext.extraction.id,
                actor_user_id=CLIENT_A,
                actor_role="client",
            ),
        )
        assert inv1.reused_existing is False and inv2.reused_existing is True
        assert inv1.invoice.id == inv2.invoice.id

        exp1 = await tool_prepare_expense_from_extraction(
            session,
            PrepareExpenseFromExtractionInput(
                organization_id=ORG_A,
                extraction_id=exp_ext.extraction.id,
                actor_user_id=CLIENT_A,
                actor_role="client",
            ),
        )
        exp2 = await tool_prepare_expense_from_extraction(
            session,
            PrepareExpenseFromExtractionInput(
                organization_id=ORG_A,
                extraction_id=exp_ext.extraction.id,
                actor_user_id=CLIENT_A,
                actor_role="client",
            ),
        )
        assert exp1.reused_existing is False and exp2.reused_existing is True
        assert exp1.expense.id == exp2.expense.id

        # Indexed expense extraction lookup + Migration 6 partial unique constraints enforcement
        async with session.begin():
            indexed_exp = await get_accounting_expense_by_extraction(
                session, organization_id=ORG_A, extraction_id=exp_ext.extraction.id
            )
            assert indexed_exp is not None and indexed_exp.id == exp1.expense.id

            with pytest.raises(sa.exc.IntegrityError):
                await session.execute(
                    sa.insert(accounting_expenses_table).values(
                        id=uuid4(),
                        organization_id=ORG_A,
                        document_id=exp_doc,
                        extraction_id=exp_ext.extraction.id,
                        vendor_name="Dup",
                        expense_date=date(2026, 11, 12),
                        period="2026-11",
                        currency="INR",
                        taxable_amount="100.00",
                        cgst_amount="9.00",
                        sgst_amount="9.00",
                        igst_amount="0.00",
                        total_amount="118.00",
                        expense_classification="business",
                        is_business_expense=True,
                        category_confidence=0.9,
                        workflow_status="draft",
                        reversal_count=0,
                        created_at=datetime(2026, 11, 12, tzinfo=UTC),
                        updated_at=datetime(2026, 11, 12, tzinfo=UTC),
                    )
                )

            # create_review_item idempotently deduplicates pending (entity_type, entity_id, kind)
            rev1 = await create_review_item(
                session,
                organization_id=ORG_A,
                entity_type="accounting_invoice",
                entity_id=inv1.invoice.id,
                kind="h2_conflict_test",
                summary="First review",
                evidence={},
                suggested_action="Review",
            )
            rev2 = await create_review_item(
                session,
                organization_id=ORG_A,
                entity_type="accounting_invoice",
                entity_id=inv1.invoice.id,
                kind="h2_conflict_test",
                summary="Duplicate review",
                evidence={},
                suggested_action="Review",
            )
            assert rev1.id == rev2.id

            with pytest.raises(sa.exc.IntegrityError):
                await session.execute(
                    sa.insert(bookkeeping_review_items_table).values(
                        id=uuid4(),
                        organization_id=ORG_A,
                        entity_type="accounting_invoice",
                        entity_id=inv1.invoice.id,
                        kind="h2_conflict_test",
                        status="pending",
                        summary="Raw dup",
                        evidence="{}",
                        suggested_action="Review",
                        created_at=datetime(2026, 11, 12, tzinfo=UTC),
                        updated_at=datetime(2026, 11, 12, tzinfo=UTC),
                    )
                )
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_h3_strict_close_gate_all_seven_scenarios() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        meta = await _seed_orgs_accounts_and_period(session)
        bank1_id = meta[ORG_A]["bank_account_id"]

        inv_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="h3_inv.png",
        )
        stmt1_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="h3_s1.png",
        )
        extractor = _ScriptedExtractor(
            {
                inv_doc: _make_invoice_result(invoice_number="INV-H3-1"),
                stmt1_doc: _make_bank_statement_result(
                    last4="4321",
                    opening_balance=Decimal("0.00"),
                    closing_balance=Decimal("1180.00"),
                    rows=[
                        ExtractedBankTransactionRow(
                            date=date(2026, 11, 11),
                            narration="NEFT INV-H3-1 Mehta Retail",
                            direction="credit",
                            amount=Decimal("1180.00"),
                            balance=Decimal("1180.00"),
                        )
                    ],
                ),
            }
        )

        # Stage, approve, and post clean invoice + match statement
        await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                document_ids=[inv_doc, stmt1_doc],
                run_bank_matching=False,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        async with session.begin():
            invs = await list_accounting_invoices_keyset(session, organization_id=ORG_A)
            await approve_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=invs[0].id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            accts = await list_accounts(session, organization_id=ORG_A)
            by_code = {a.code: a.id for a in accts}

        # Scenario 4: Active bank account has GL movement & imported txn without a recon session
        res_no_session = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                document_ids=[inv_doc, stmt1_doc],
                auto_post_eligible=True,
                apply_exact_bank_matches=True,
                post_settlement_journals=True,
                human_approved_bank_matching=True,
                bank_matching_approved_by=REVIEWER,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert res_no_session.outcome_status == MonthlyCloseOutcomeStatus.blocked
        assert res_no_session.ready_for_period_close is False

        # Scenario 6: Create session for Bank 1; complete_reconciliation_if_ready=False MUST block
        async with session.begin():
            sess1 = await create_reconciliation_session(
                session,
                organization_id=ORG_A,
                payload=ReconciliationSessionCreate(
                    bank_account_id=bank1_id,
                    period="2026-11",
                    statement_opening_balance=Decimal("0.00"),
                    statement_closing_balance=Decimal("1180.00"),
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
        res_in_progress = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                document_ids=[inv_doc, stmt1_doc],
                complete_reconciliation_if_ready=False,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert res_in_progress.outcome_status == MonthlyCloseOutcomeStatus.blocked
        assert res_in_progress.ready_for_period_close is False

        # Scenario 5: Second active bank account with GL activity but not yet reconciled
        async with session.begin():
            bank2_gl = await create_account(
                session,
                organization_id=ORG_A,
                payload=AccountCreate(
                    code="1015",
                    name="ICICI Bank Current",
                    account_type=AccountType.asset,
                    normal_balance=NormalBalance.debit,
                    currency="INR",
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            bank2 = await create_bank_account(
                session,
                organization_id=ORG_A,
                payload=BankAccountCreate(
                    account_name="ICICI Bank",
                    bank_name="ICICI",
                    account_number_last4="9876",
                    gl_account_id=bank2_gl.id,
                    currency="INR",
                    opening_balance=Decimal("0.00"),
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            await create_journal_entry(
                session,
                organization_id=ORG_A,
                payload=JournalEntryCreate(
                    entry_date=date(2026, 11, 20),
                    period="2026-11",
                    currency="INR",
                    source_type=JournalSourceType.manual_adjustment,
                    memo="Capital transfer into ICICI",
                    idempotency_key="h3-bank2-cap",
                    auto_post=True,
                    lines=[
                        JournalLineInput(account_id=bank2_gl.id, debit=Decimal("500.00")),
                        JournalLineInput(account_id=by_code["3000"], credit=Decimal("500.00")),
                    ],
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )

        res_two_accts_unreconciled = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                document_ids=[inv_doc, stmt1_doc],
                complete_reconciliation_if_ready=True,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert sess1.id is not None
        assert res_two_accts_unreconciled.outcome_status == MonthlyCloseOutcomeStatus.blocked
        assert res_two_accts_unreconciled.ready_for_period_close is False
        assert any("ICICI Bank" in reason for reason in res_two_accts_unreconciled.blocking_reasons)

        # Import matching statement & complete session for Bank 2 -> BOTH accounts pass cleanly
        stmt2_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="h3_s2.png",
        )
        extractor2 = _ScriptedExtractor(
            {
                inv_doc: extractor.scripts[inv_doc],
                stmt1_doc: extractor.scripts[stmt1_doc],
                stmt2_doc: _make_bank_statement_result(
                    last4="9876",
                    opening_balance=Decimal("0.00"),
                    closing_balance=Decimal("500.00"),
                    rows=[
                        ExtractedBankTransactionRow(
                            date=date(2026, 11, 20),
                            narration="Capital transfer into ICICI",
                            direction="credit",
                            amount=Decimal("500.00"),
                            balance=Decimal("500.00"),
                        )
                    ],
                ),
            }
        )
        await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                document_ids=[stmt2_doc],
                apply_exact_bank_matches=True,
                human_approved_bank_matching=True,
                bank_matching_approved_by=REVIEWER,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor2,
            settings=settings,
        )
        async with session.begin():
            await create_reconciliation_session(
                session,
                organization_id=ORG_A,
                payload=ReconciliationSessionCreate(
                    bank_account_id=bank2.id,
                    period="2026-11",
                    statement_opening_balance=Decimal("0.00"),
                    statement_closing_balance=Decimal("500.00"),
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
        res_both_ok = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                document_ids=[inv_doc, stmt1_doc, stmt2_doc],
                complete_reconciliation_if_ready=True,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor2,
            settings=settings,
        )
        assert res_both_ok.outcome_status == MonthlyCloseOutcomeStatus.ready_to_close
        assert res_both_ok.ready_for_period_close is True
        assert len(res_both_ok.reconciliation_reports) == 2

        # Scenario 2: Draft unposted journal entry in period MUST block close
        async with session.begin():
            draft_j = await create_journal_entry(
                session,
                organization_id=ORG_A,
                payload=JournalEntryCreate(
                    entry_date=date(2026, 11, 25),
                    period="2026-11",
                    currency="INR",
                    source_type=JournalSourceType.manual_adjustment,
                    memo="Pending draft accrual",
                    idempotency_key="h3-draft-j",
                    auto_post=False,
                    lines=[
                        JournalLineInput(account_id=by_code["5100"], debit=Decimal("100.00")),
                        JournalLineInput(account_id=by_code["2010"], credit=Decimal("100.00")),
                    ],
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
        res_draft_j = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", document_ids=[inv_doc]),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor2,
            settings=settings,
        )
        assert res_draft_j.outcome_status == MonthlyCloseOutcomeStatus.blocked
        assert res_draft_j.unposted_journals_count == 1

        # Clean up draft journal so Scenario 1 & Scenario 7 isolate cleanly
        async with session.begin():
            await session.execute(
                sa.delete(ledger_entries_table).where(
                    ledger_entries_table.c.journal_id == draft_j.id
                )
            )
            await session.execute(
                sa.delete(journal_entries_table).where(journal_entries_table.c.id == draft_j.id)
            )

        # Scenario 7: Uploaded/unprocessed doc omitted from document_ids MUST block close
        unproc_doc = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.invoice, filename="h3_up.png"
        )
        res_unproc = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", document_ids=[inv_doc]),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor2,
            settings=settings,
        )
        assert res_unproc.outcome_status == MonthlyCloseOutcomeStatus.blocked
        assert res_unproc.ready_for_period_close is False

        # Scenario 1: Failed document hidden behind subset document_ids -> outcome MUST be failed
        async with session.begin():
            await session.execute(
                sa.update(documents_table)
                .where(documents_table.c.id == unproc_doc)
                .values(status=DocumentStatus.failed.value)
            )
        res_failed_hidden = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", document_ids=[inv_doc]),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor2,
            settings=settings,
        )
        assert res_failed_hidden.outcome_status == MonthlyCloseOutcomeStatus.failed
        assert res_failed_hidden.failed_documents_count >= 1
        assert res_failed_hidden.ready_for_period_close is False

        # Scenario 3: Missing FinancialPeriod row ('2026-10') MUST block close
        async with session.begin():
            await session.execute(
                sa.update(documents_table)
                .where(documents_table.c.id == unproc_doc)
                .values(status=DocumentStatus.processed.value)
            )
        res_no_period = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-10", document_ids=[inv_doc], run_bank_matching=False
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor2,
            settings=settings,
        )
        assert res_no_period.outcome_status == MonthlyCloseOutcomeStatus.blocked
        assert res_no_period.ready_for_period_close is False
        assert res_no_period.period_status.has_period_record is False
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_m1_multicurrency_trial_balance_and_imbalance_detection() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        await _seed_orgs_accounts_and_period(session, seed_bank=False)
        async with session.begin():
            accts = await list_accounts(session, organization_id=ORG_A)
            by_code = {a.code: a.id for a in accts}
            usd_ar = await create_account(
                session,
                organization_id=ORG_A,
                payload=AccountCreate(
                    code="1101",
                    name="Accounts Receivable USD",
                    account_type=AccountType.asset,
                    normal_balance=NormalBalance.debit,
                    currency="USD",
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            usd_sales = await create_account(
                session,
                organization_id=ORG_A,
                payload=AccountCreate(
                    code="4011",
                    name="Sales USD",
                    account_type=AccountType.income,
                    normal_balance=NormalBalance.credit,
                    currency="USD",
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            await create_journal_entry(
                session,
                organization_id=ORG_A,
                payload=JournalEntryCreate(
                    entry_date=date(2026, 11, 10),
                    period="2026-11",
                    currency="INR",
                    source_type=JournalSourceType.manual_adjustment,
                    memo="INR Entry",
                    idempotency_key="m1-inr",
                    auto_post=True,
                    lines=[
                        JournalLineInput(account_id=by_code["1000"], debit=Decimal("100.00")),
                        JournalLineInput(account_id=by_code["4010"], credit=Decimal("100.00")),
                    ],
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            await create_journal_entry(
                session,
                organization_id=ORG_A,
                payload=JournalEntryCreate(
                    entry_date=date(2026, 11, 11),
                    period="2026-11",
                    currency="USD",
                    source_type=JournalSourceType.manual_adjustment,
                    memo="USD SaaS Sale",
                    idempotency_key="m1-usd",
                    auto_post=True,
                    lines=[
                        JournalLineInput(account_id=usd_ar.id, debit=Decimal("250.00")),
                        JournalLineInput(account_id=usd_sales.id, credit=Decimal("250.00")),
                    ],
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )

        res_ok = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", run_bank_matching=False),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=_ScriptedExtractor({}),
            settings=settings,
        )
        assert res_ok.outcome_status == MonthlyCloseOutcomeStatus.ready_to_close
        assert set(res_ok.trial_balances_by_currency.keys()) == {"INR", "USD"}
        assert res_ok.trial_balances_by_currency["INR"].is_balanced is True
        assert res_ok.trial_balances_by_currency["USD"].is_balanced is True

        # Insert an unbalanced USD ledger line -> secondary-currency imbalance MUST fail close
        bad_j_id = uuid4()
        now = datetime(2026, 11, 12, tzinfo=UTC)
        async with session.begin():
            period_id_val = (
                await session.execute(
                    sa.select(financial_periods_table.c.id).where(
                        financial_periods_table.c.organization_id == ORG_A,
                        financial_periods_table.c.period_code == "2026-11",
                    )
                )
            ).scalar_one()
            await session.execute(
                sa.insert(journal_entries_table).values(
                    id=bad_j_id,
                    organization_id=ORG_A,
                    entry_number="JE-UNBAL-USD",
                    entry_date=date(2026, 11, 12),
                    period="2026-11",
                    period_id=period_id_val,
                    currency="USD",
                    source_type="manual_adjustment",
                    source_id=bad_j_id,
                    memo="Corrupt USD entry",
                    status="posted",
                    idempotency_key="m1-usd-bad",
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.execute(
                sa.insert(ledger_entries_table).values(
                    id=uuid4(),
                    organization_id=ORG_A,
                    journal_id=bad_j_id,
                    line_no=1,
                    entry_date=date(2026, 11, 12),
                    period="2026-11",
                    account_id=usd_ar.id,
                    account_code="1101",
                    currency="USD",
                    debit="50.00",
                    credit="0.00",
                    source_type="manual_adjustment",
                    source_id=bad_j_id,
                    memo="One-sided",
                    created_at=now,
                )
            )

        res_bad = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11", currency="INR", run_bank_matching=False
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=_ScriptedExtractor({}),
            settings=settings,
        )
        assert res_bad.outcome_status == MonthlyCloseOutcomeStatus.failed
        assert res_bad.ready_for_period_close is False
        assert res_bad.trial_balances_by_currency["INR"].is_balanced is True
        assert res_bad.trial_balances_by_currency["USD"].is_balanced is False
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_m2_resolved_review_items_not_recreated_until_invalidated() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        await _seed_orgs_accounts_and_period(session, seed_bank=False)
        doc_invalid = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="m2_invalid.png",
        )
        doc_miss = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="m2_miss.png",
            order_offset_seconds=10,
        )
        extractor = _ScriptedExtractor(
            {
                doc_invalid: _make_invoice_result(
                    invoice_number="INV-M2-BAD", grand_total=Decimal("9999.00")
                ),
                doc_miss: _make_invoice_result(invoice_number="INV-M2-MISS", invoice_date=None),
            }
        )

        r1 = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", run_bank_matching=False),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        by_doc1 = {d.document_id: d for d in r1.document_outcomes}
        bad_rev_id = by_doc1[doc_invalid].review_item_id
        miss_rev_id = by_doc1[doc_miss].review_item_id
        assert bad_rev_id is not None and miss_rev_id is not None

        # Discard invalid doc explicitly with disposition + notes; bare-approve missing-field doc
        async with session.begin():
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=bad_rev_id,
                decided_by=REVIEWER,
                actor_role="reviewer",
                payload=BookkeepingReviewDecisionRequest(
                    status="rejected",
                    notes="Discard unreadable duplicate invoice printout",
                    disposition="discard",
                ),
            )
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=miss_rev_id,
                decided_by=REVIEWER,
                actor_role="reviewer",
                payload=BookkeepingReviewDecisionRequest(status="approved", notes="Handled"),
            )

        # Second run MUST NOT recreate resolved review items; explicit discard skips safely while
        # bare approval on missing_required_fields MUST fail closed without skipping.
        r2 = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", run_bank_matching=False),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        by_doc2 = {d.document_id: d for d in r2.document_outcomes}
        assert by_doc2[doc_invalid].disposition == MonthlyCloseDocumentDisposition.skipped_other
        assert by_doc2[doc_miss].disposition == MonthlyCloseDocumentDisposition.missing_information
        assert r2.ready_for_period_close is False
        assert r2.pending_review_count == 0
        async with session.begin():
            all_revs, total_cnt = await list_review_items(
                session, organization_id=ORG_A, limit=50, offset=0
            )
            assert total_cnt == 2 and all(
                x.status != BookkeepingReviewStatus.pending for x in all_revs
            )

        # Reprocessing extraction invalidates prior decision & opens a fresh pending review
        r3 = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                document_ids=[doc_miss],
                force_reprocess_extractions=True,
                run_bank_matching=False,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert (
            r3.document_outcomes[0].disposition
            == MonthlyCloseDocumentDisposition.missing_information
        )
        assert r3.pending_review_count == 1
        async with session.begin():
            _, total_cnt_after = await list_review_items(
                session, organization_id=ORG_A, limit=50, offset=0
            )
            assert total_cnt_after == 3
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_m3_concurrent_review_blocks_posting_and_verifies_profiles() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        await _seed_orgs_accounts_and_period(session, seed_bank=False)
        inv_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="m3_inv.png",
        )
        extractor = _ScriptedExtractor({inv_doc: _make_invoice_result(invoice_number="INV-M3-1")})
        await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", run_bank_matching=False),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        async with session.begin():
            invs = await list_accounting_invoices_keyset(session, organization_id=ORG_A)
            inv_id = invs[0].id
            await approve_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=inv_id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            # Concurrent/late review item added before posting transaction opens
            await create_review_item(
                session,
                organization_id=ORG_A,
                entity_type="accounting_invoice",
                entity_id=inv_id,
                kind="late_gstin_mismatch",
                summary="Late review raised",
                evidence={},
                suggested_action="Verify GSTIN",
            )

        with pytest.raises(ConflictError):
            await tool_post_approved_invoice(
                session,
                PostApprovedInvoiceInput(
                    organization_id=ORG_A,
                    invoice_id=inv_id,
                    actor_user_id=REVIEWER,
                    actor_role="reviewer",
                ),
            )

        # Inactive reviewer profile MUST be rejected inside posting write transaction
        res_blocked = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11", auto_post_eligible=True, run_bank_matching=False
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert (
            res_blocked.posting_outcomes[0].status
            == PostingDecisionStatus.skipped_requires_approval
        )

        async with session.begin():
            await session.execute(
                sa.update(bookkeeping_review_items_table)
                .where(bookkeeping_review_items_table.c.entity_id == inv_id)
                .values(status="approved")
            )
            await session.execute(
                sa.update(user_profiles_table)
                .where(user_profiles_table.c.id == REVIEWER)
                .values(is_active=False)
            )
        with pytest.raises(ForbiddenError):
            await tool_post_approved_invoice(
                session,
                PostApprovedInvoiceInput(
                    organization_id=ORG_A,
                    invoice_id=inv_id,
                    actor_user_id=ADMIN,
                    actor_role="admin",
                ),
            )
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_m4_keyset_over_100_docs_and_future_period_isolation() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        meta = await _seed_orgs_accounts_and_period(session)
        bank_acct_id = meta[ORG_A]["bank_account_id"]

        # Seed >100 bookkeeping documents sharing timestamps across keyset page boundary
        other_ids: list[UUID] = []
        raw_map: dict[UUID, RawExtractionProviderResult] = {}
        bulk_future_doc_payload = _make_invoice_result(
            invoice_number="INV-DEC-BULK",
            invoice_date=date(2026, 12, 8),
        )
        for i in range(105):
            doc_id = await _add_document(
                session,
                storage,
                organization_id=ORG_A,
                kind=DocumentKind.invoice,
                filename=f"dec_bulk_{i:03d}.png",
                order_offset_seconds=i // 5,
            )
            other_ids.append(doc_id)
            raw_map[doc_id] = bulk_future_doc_payload

        # Add clean Nov invoice + bank statement AND future Dec low-confidence incomplete invoice
        nov_inv = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="nov_inv.png",
            order_offset_seconds=200,
        )
        nov_stmt = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="nov_stmt.png",
            order_offset_seconds=201,
        )
        dec_future_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="dec_future.png",
            order_offset_seconds=202,
        )
        raw_map[nov_inv] = _make_invoice_result(invoice_number="INV-M4-NOV")
        raw_map[nov_stmt] = _make_bank_statement_result(
            last4="4321",
            opening_balance=Decimal("0.00"),
            closing_balance=Decimal("1180.00"),
            rows=[
                ExtractedBankTransactionRow(
                    date=date(2026, 11, 12),
                    narration="NEFT INV-M4-NOV Mehta Retail",
                    direction="credit",
                    amount=Decimal("1180.00"),
                    balance=Decimal("1180.00"),
                )
            ],
        )
        raw_map[dec_future_doc] = _make_invoice_result(
            invoice_number="INV-DEC-FUTURE",
            invoice_date=date(2026, 12, 5),
            confidence=0.42,
        )
        extractor = _ScriptedExtractor(raw_map)

        # Pre-seed an open Dec review item on an unrelated future entity
        dec_entity_id = uuid4()
        async with session.begin():
            await create_financial_period(
                session,
                organization_id=ORG_A,
                payload=FinancialPeriodCreate(
                    period_code="2026-12",
                    start_date=date(2026, 12, 1),
                    end_date=date(2026, 12, 31),
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            dec_ext_id = uuid4()
            now = datetime(2026, 12, 2, tzinfo=UTC)
            await session.execute(
                sa.insert(document_extractions_table).values(
                    id=dec_ext_id,
                    organization_id=ORG_A,
                    document_id=dec_future_doc,
                    idempotency_key=f"{dec_future_doc}:{'f' * 64}:bookkeeping_v1",
                    content_sha256="f" * 64,
                    extractor_version="bookkeeping_v1",
                    llm_mode="fake",
                    prompt_version="bookkeeping_extract_v1",
                    extraction_method="fake",
                    ocr_used=False,
                    attempt_count=1,
                    doc_type="sales_invoice",
                    status="needs_review",
                    validation_status="needs_review",
                    extracted_payload=raw_map[dec_future_doc].output.invoice.model_dump(
                        mode="json"
                    ),
                    field_confidences="{}",
                    source_evidence="[]",
                    validation_errors="[]",
                    validation_warnings="[]",
                    created_at=now,
                    updated_at=now,
                )
            )
            await create_review_item(
                session,
                organization_id=ORG_A,
                entity_type="document_extraction",
                entity_id=dec_ext_id,
                kind="future_dec_confidence",
                summary="Future Dec review item",
                evidence={},
                suggested_action="Review in December",
            )

        # Pass 1 discovers ALL 108 documents across keyset boundaries & defers Dec document
        pass1 = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", document_ids=[]),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert len(pass1.document_outcomes) == 108
        by_doc = {d.document_id: d for d in pass1.document_outcomes}
        assert set(other_ids).issubset(by_doc.keys())
        assert (
            by_doc[dec_future_doc].disposition
            == MonthlyCloseDocumentDisposition.deferred_other_period
        )
        assert dec_entity_id is not None

        # Approve Nov invoice + create Nov recon session; Dec items MUST NOT block Nov close!
        async with session.begin():
            invs = await list_accounting_invoices_keyset(
                session, organization_id=ORG_A, period="2026-11"
            )
            await approve_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=invs[0].id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            await create_reconciliation_session(
                session,
                organization_id=ORG_A,
                payload=ReconciliationSessionCreate(
                    bank_account_id=bank_acct_id,
                    period="2026-11",
                    statement_opening_balance=Decimal("0.00"),
                    statement_closing_balance=Decimal("1180.00"),
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )

        pass2 = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                auto_post_eligible=True,
                apply_exact_bank_matches=True,
                post_settlement_journals=True,
                human_approved_bank_matching=True,
                bank_matching_approved_by=REVIEWER,
                complete_reconciliation_if_ready=True,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        assert pass2.outcome_status == MonthlyCloseOutcomeStatus.ready_to_close
        assert pass2.ready_for_period_close is True
        assert pass2.pending_review_count == 0
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_l1_malformed_bank_payload_isolation_and_secret_redaction() -> None:
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    secret_cfg = Settings(
        AUTH_MODE="dev",
        LLM_MODE="fake",
        SUPABASE_STORAGE_BUCKET="documents",
        DATABASE_URL=SecretStr("postgresql://postgres:ultra_secret_db_pw@db.local:5432/postgres"),
        SUPABASE_SERVICE_ROLE_KEY=SecretStr("sb_secret_super_top_secret_key"),
    )
    try:
        meta = await _seed_orgs_accounts_and_period(session)
        bank_acct_id = meta[ORG_A]["bank_account_id"]

        inv_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="l1_inv.png",
        )
        corrupt_stmt_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="l1_bad_stmt.png",
        )
        secret_fail_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="l1_secret_fail.png",
        )

        # Pre-seed corrupt bank_statement extraction matching the document's exact SHA256
        corrupt_ext_id = uuid4()
        now = datetime(2026, 11, 16, tzinfo=UTC)
        corrupt_path = f"relay_sanjeet/{ORG_A}/{corrupt_stmt_doc}/l1_bad_stmt.png"
        corrupt_sha = hashlib.sha256(storage.objects[corrupt_path]).hexdigest()
        async with session.begin():
            await session.execute(
                sa.insert(document_extractions_table).values(
                    id=corrupt_ext_id,
                    organization_id=ORG_A,
                    document_id=corrupt_stmt_doc,
                    idempotency_key=f"{corrupt_stmt_doc}:{corrupt_sha}:bookkeeping_v1",
                    content_sha256=corrupt_sha,
                    extractor_version="bookkeeping_v1",
                    llm_mode="fake",
                    prompt_version="bookkeeping_extract_v1",
                    extraction_method="fake",
                    ocr_used=False,
                    attempt_count=1,
                    doc_type="bank_statement",
                    status="completed",
                    validation_status="valid",
                    extracted_payload='{"bank_name": 12345, "transactions": "not-a-list"}',
                    field_confidences="{}",
                    source_evidence="[]",
                    validation_errors="[]",
                    validation_warnings="[]",
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.execute(
                sa.update(documents_table)
                .where(documents_table.c.id == corrupt_stmt_doc)
                .values(status=DocumentStatus.processed.value)
            )

        extractor = _ScriptedExtractor(
            {
                inv_doc: _make_invoice_result(invoice_number="INV-L1-1"),
                secret_fail_doc: ExtractionProviderError(
                    "Upstream failed with Bearer eyJhbGci.token.123 and "
                    "postgresql://postgres:ultra_secret_db_pw@db.local:5432/postgres"
                ),
            }
        )

        res = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                bank_account_id=bank_acct_id,
                run_bank_matching=False,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=secret_cfg,
        )
        by_doc = {d.document_id: d for d in res.document_outcomes}
        assert by_doc[inv_doc].disposition == MonthlyCloseDocumentDisposition.staged_invoice
        assert by_doc[corrupt_stmt_doc].disposition in (
            MonthlyCloseDocumentDisposition.missing_information,
            MonthlyCloseDocumentDisposition.needs_review,
        )
        assert by_doc[corrupt_stmt_doc].review_item_id is not None
        assert (
            by_doc[secret_fail_doc].disposition == MonthlyCloseDocumentDisposition.extraction_failed
        )
        err_blob = (
            (by_doc[secret_fail_doc].error_message or "") + " " + " ".join(res.blocking_reasons)
        )
        assert "ultra_secret_db_pw" not in err_blob
        assert "eyJhbGci.token.123" not in err_blob
        assert "[REDACTED]" in err_blob

        # Unexpected orchestration exception MUST redact DSN & tokens before raising
        with (
            patch(
                "backend.services.bookkeeping.monthly_close._post_eligible_items_for_period",
                side_effect=RuntimeError(
                    "Crash postgresql://postgres:ultra_secret_db_pw@db.local:5432/postgres "
                    "sb_secret_super_top_secret_key"
                ),
            ),
            pytest.raises(ServiceUnavailableError) as exc_info,
        ):
            await run_monthly_close(
                session,
                organization_id=ORG_A,
                request=MonthlyCloseRunRequest(period="2026-11", document_ids=[inv_doc]),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
                storage_client=storage,  # type: ignore[arg-type]
                extractor=extractor,
                settings=secret_cfg,
            )
        raised_msg = str(exc_info.value)
        assert "ultra_secret_db_pw" not in raised_msg
        assert "sb_secret_super_top_secret_key" not in raised_msg
        assert "[REDACTED]" in raised_msg
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_final_selected_bank_account_does_not_mask_other_active_accounts() -> None:
    """request.bank_account_id scopes operations only; readiness still evaluates ALL accounts."""
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        meta = await _seed_orgs_accounts_and_period(session)
        bank_a_id = meta[ORG_A]["bank_account_id"]

        async with session.begin():
            gl_bank_b = await create_account(
                session,
                organization_id=ORG_A,
                payload=AccountCreate(
                    code="1015",
                    name="ICICI Operations Bank",
                    account_type=AccountType.asset,
                    normal_balance=NormalBalance.debit,
                    currency="INR",
                ),
            )
            bank_b = await create_bank_account(
                session,
                organization_id=ORG_A,
                payload=BankAccountCreate(
                    gl_account_id=gl_bank_b.id,
                    account_name="ICICI Current B",
                    bank_name="ICICI Bank",
                    account_number_last4="7777",
                    currency="INR",
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )

        inv_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="ba_inv.png",
        )
        stmt_a_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="stmt_a.png",
            order_offset_seconds=5,
        )
        stmt_b_doc = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="stmt_b.png",
            order_offset_seconds=10,
        )
        extractor = _ScriptedExtractor(
            {
                inv_doc: _make_invoice_result(invoice_number="INV-BANK-SEL-1"),
                stmt_a_doc: _make_bank_statement_result(
                    last4="4321",
                    opening_balance=Decimal("0.00"),
                    closing_balance=Decimal("1180.00"),
                    rows=[
                        ExtractedBankTransactionRow(
                            date=date(2026, 11, 11),
                            narration="NEFT INV-BANK-SEL-1 Mehta Retail",
                            direction="credit",
                            amount=Decimal("1180.00"),
                            balance=Decimal("1180.00"),
                        )
                    ],
                ),
                stmt_b_doc: _make_bank_statement_result(
                    last4="7777",
                    opening_balance=Decimal("500.00"),
                    closing_balance=Decimal("300.00"),
                    rows=[
                        ExtractedBankTransactionRow(
                            date=date(2026, 11, 14),
                            narration="UNRECONCILED FEE ACCOUNT B",
                            direction="debit",
                            amount=Decimal("200.00"),
                            balance=Decimal("300.00"),
                        )
                    ],
                ),
            }
        )

        # Stage everything cleanly first, approve/post invoice, create session A cleanly
        await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", run_bank_matching=False),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        async with session.begin():
            invs = await list_accounting_invoices_keyset(session, organization_id=ORG_A)
            await approve_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=invs[0].id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            await post_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=invs[0].id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            await create_reconciliation_session(
                session,
                organization_id=ORG_A,
                payload=ReconciliationSessionCreate(
                    bank_account_id=bank_a_id,
                    period="2026-11",
                    statement_opening_balance=Decimal("0.00"),
                    statement_closing_balance=Decimal("1180.00"),
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
            await create_reconciliation_session(
                session,
                organization_id=ORG_A,
                payload=ReconciliationSessionCreate(
                    bank_account_id=bank_b.id,
                    period="2026-11",
                    statement_opening_balance=Decimal("500.00"),
                    statement_closing_balance=Decimal("300.00"),
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )

        # Specify bank_account_id=Bank A ONLY: operation matches/completes A cleanly, yet
        # Bank B's unreconciled activity STILL blocks close!
        res_targeted = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                bank_account_id=bank_a_id,
                apply_exact_bank_matches=True,
                post_settlement_journals=True,
                human_approved_bank_matching=True,
                bank_matching_approved_by=REVIEWER,
                complete_reconciliation_if_ready=True,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        # Matching & auto-completion operated ONLY on Bank A
        assert len(res_targeted.match_results) == 1
        assert res_targeted.match_results[0].bank_account_id == bank_a_id
        assert len(res_targeted.completed_reconciliation_sessions) == 1
        assert res_targeted.completed_reconciliation_sessions[0].bank_account_id == bank_a_id

        # Yet close readiness evaluated BOTH Bank A and Bank B and rejected closing!
        assert res_targeted.ready_for_period_close is False
        assert res_targeted.outcome_status in (
            MonthlyCloseOutcomeStatus.blocked,
            MonthlyCloseOutcomeStatus.needs_review,
        )
        assert any("ICICI Current B" in r for r in res_targeted.blocking_reasons)
    finally:
        await session.close()


def test_phase5_final_multi_session_chronology_anti_masking_and_ambiguity() -> None:
    """Verify multi-session chronological resolution, anti-masking, and ambiguity fail-closed."""
    t1 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    t2 = datetime(2026, 11, 22, 10, 0, tzinfo=UTC)
    org_id = ORG_A
    bank_id = uuid4()
    gl_id = uuid4()

    def _sess(
        sid: UUID,
        status: ReconciliationSessionStatus,
        *,
        created: datetime,
        updated: datetime,
        snapshot: dict[str, str | bool] | None = None,
    ) -> ReconciliationSessionOut:
        return ReconciliationSessionOut(
            id=sid,
            organization_id=org_id,
            bank_account_id=bank_id,
            period_id=gl_id,
            period="2026-11",
            period_start=date(2026, 11, 1),
            period_end=date(2026, 11, 30),
            currency="INR",
            statement_opening_balance=Decimal("0.00"),
            statement_closing_balance=Decimal("100.00"),
            book_closing_balance=Decimal("100.00"),
            reconciled_book_balance=Decimal("100.00"),
            difference_amount=Decimal("0.00"),
            status=status,
            summary_snapshot=dict(snapshot or {}),
            created_at=created,
            updated_at=updated,
        )

    def _report(sess: ReconciliationSessionOut, *, ready: bool = True) -> ReconciliationReportOut:
        return ReconciliationReportOut(
            session=sess,
            total_statement_transactions=1,
            matched_count=1,
            partially_matched_count=0,
            adjusted_count=0,
            unmatched_count=0,
            ambiguous_count=0,
            ignored_count=0,
            pending_review_count=0,
            matched_statement_total=Decimal("100.00"),
            unmatched_statement_total=Decimal("0.00"),
            unmatched_book_gl_entries_count=0,
            unmatched_book_gl_net_amount=Decimal("0.00"),
            unexplained_difference=Decimal("0.00") if ready else Decimal("10.00"),
            ready_to_complete=ready,
            blocking_reasons=[] if ready else [f"Session {sess.id} has unexplained difference."],
        )

    def _eval(
        sessions: list[ReconciliationSessionOut], reports: list[ReconciliationReportOut]
    ) -> tuple[MonthlyCloseOutcomeStatus, bool, list[str]]:
        tb = TrialBalanceOut(
            organization_id=org_id,
            currency="INR",
            period="2026-11",
            rows=[],
            total_debits=Decimal("100.00"),
            total_credits=Decimal("100.00"),
            total_net_debits=Decimal("100.00"),
            total_net_credits=Decimal("100.00"),
            imbalance_amount=Decimal("0.00"),
            is_balanced=True,
        )
        ps = PeriodStatus(
            client_id=org_id,
            period="2026-11",
            has_period_record=True,
            is_closed=False,
            unprocessed_documents=0,
            pending_review_items=0,
            posted_invoices=1,
            posted_ledger_entries=2,
            is_verified_complete=True,
        )
        ev = BankAccountCloseEvidence(
            bank_account_id=bank_id or gl_id,
            account_name="Primary Bank",
            currency="INR",
            has_period_gl_activity=True,
            period_transaction_count=1,
            unreconciled_or_exception_txn_count=0,
            sessions=sessions,
            reports=reports,
        )
        return evaluate_monthly_close_outcome(
            target_period="2026-11",
            document_outcomes=[],
            posting_outcomes=[],
            match_results=[],
            bank_account_evidences=[ev],
            period_status=ps,
            trial_balances_by_currency={"INR": tb},
            pending_period_review_count=0,
            failed_documents_count=0,
            failed_extractions_count=0,
            uploaded_or_processing_documents_count=0,
            unposted_journals_count=0,
            operational_errors=[],
        )

    # 1. Older completed session NEVER masks newer reopened / in_progress / awaiting_review / draft
    s1_comp = _sess(uuid4(), ReconciliationSessionStatus.completed, created=t1, updated=t1)
    for newer_status in (
        ReconciliationSessionStatus.draft,
        ReconciliationSessionStatus.in_progress,
        ReconciliationSessionStatus.reopened,
        ReconciliationSessionStatus.awaiting_review,
    ):
        s2_open = _sess(uuid4(), newer_status, created=t2, updated=t2)
        outcome, ready, reasons = _eval(
            [s1_comp, s2_open], [_report(s1_comp, ready=True), _report(s2_open, ready=False)]
        )
        assert ready is False
        assert outcome in (
            MonthlyCloseOutcomeStatus.blocked,
            MonthlyCloseOutcomeStatus.needs_review,
        )
        assert any(str(s2_open.id) in r for r in reasons)

    # 2. Ambiguous identical timestamps fail closed as needs_review
    s_tie_1 = _sess(uuid4(), ReconciliationSessionStatus.completed, created=t1, updated=t1)
    s_tie_2 = _sess(uuid4(), ReconciliationSessionStatus.in_progress, created=t1, updated=t1)
    dec_tie = resolve_authoritative_reconciliation_session(
        [s_tie_1, s_tie_2], account_name="Primary Bank", target_period="2026-11"
    )
    assert dec_tie.ambiguous_chronology is True and dec_tie.needs_review is True
    outcome_tie, ready_tie, _ = _eval([s_tie_1, s_tie_2], [_report(s_tie_1), _report(s_tie_2)])
    assert ready_tie is False and outcome_tie == MonthlyCloseOutcomeStatus.needs_review

    # 3. Conflicting concurrent un-superseded active open S1 + later completed S2 fails closed
    s1_open = _sess(uuid4(), ReconciliationSessionStatus.in_progress, created=t1, updated=t1)
    s2_comp = _sess(uuid4(), ReconciliationSessionStatus.completed, created=t2, updated=t2)
    outcome_conf, ready_conf, _ = _eval([s1_open, s2_comp], [_report(s1_open), _report(s2_comp)])
    assert ready_conf is False and outcome_conf == MonthlyCloseOutcomeStatus.needs_review

    # 4. Cancelled/superseded S1 does NOT block a cleanly completed replacement S2
    s1_superseded = _sess(
        uuid4(),
        ReconciliationSessionStatus.reopened,
        created=t1,
        updated=t1,
        snapshot={"lifecycle_status": "superseded", "superseded_by_session_id": str(s2_comp.id)},
    )
    outcome_sup, ready_sup, reasons_sup = _eval(
        [s1_superseded, s2_comp],
        [_report(s1_superseded, ready=False), _report(s2_comp, ready=True)],
    )
    assert ready_sup is True and outcome_sup == MonthlyCloseOutcomeStatus.ready_to_close
    assert reasons_sup == []

    # 5. Cancelled-only session (no active replacement) blocks cleanly
    s_cancelled = _sess(
        uuid4(),
        ReconciliationSessionStatus.draft,
        created=t1,
        updated=t1,
        snapshot={"lifecycle_status": "cancelled"},
    )
    outcome_can, ready_can, _ = _eval([s_cancelled], [_report(s_cancelled, ready=False)])
    assert ready_can is False and outcome_can == MonthlyCloseOutcomeStatus.blocked

    # 6. Multiple cleanly completed active sessions resolve deterministically to latest S2
    outcome_multi, ready_multi, _ = _eval(
        [s1_comp, s2_comp], [_report(s1_comp, ready=False), _report(s2_comp, ready=True)]
    )
    assert ready_multi is True and outcome_multi == MonthlyCloseOutcomeStatus.ready_to_close


@pytest.mark.asyncio
async def test_phase5_final_prior_and_future_out_of_period_docs_deferred_without_staging() -> None:
    """Prior (< target) & future (> target) docs are deferred cleanly without staging/reviewing."""
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        meta = await _seed_orgs_accounts_and_period(session)
        bank_acct_id = meta[ORG_A]["bank_account_id"]

        prior_valid_inv = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="oct_inv.png",
        )
        prior_bad_exp = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.other,
            filename="oct_bad_exp.png",
            order_offset_seconds=5,
        )
        future_exp = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.other,
            filename="dec_exp.png",
            order_offset_seconds=10,
        )
        nov_inv = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="nov_inv.png",
            order_offset_seconds=15,
        )

        extractor = _ScriptedExtractor(
            {
                prior_valid_inv: _make_invoice_result(
                    invoice_number="INV-OCT-01", invoice_date=date(2026, 10, 12)
                ),
                # Even an out-of-period receipt with low confidence/missing GSTIN in Oct is deferred
                prior_bad_exp: _make_receipt_result(
                    merchant_name="Oct Coffee",
                    receipt_date=date(2026, 10, 18),
                    include_gstin=False,
                    is_ambiguous=True,
                ),
                future_exp: _make_receipt_result(
                    merchant_name="Dec Vendor", receipt_date=date(2026, 12, 5)
                ),
                nov_inv: _make_invoice_result(
                    invoice_number="INV-NOV-01", invoice_date=date(2026, 11, 10)
                ),
            }
        )

        res = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(
                period="2026-11",
                bank_account_id=bank_acct_id,
                run_bank_matching=False,
            ),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        by_doc = {d.document_id: d for d in res.document_outcomes}
        for out_doc in (prior_valid_inv, prior_bad_exp, future_exp):
            assert (
                by_doc[out_doc].disposition == MonthlyCloseDocumentDisposition.deferred_other_period
            )
            assert by_doc[out_doc].target_entity_id is None
        assert by_doc[nov_inv].disposition == MonthlyCloseDocumentDisposition.staged_invoice
        assert res.deferred_other_period_documents_count == 3
        assert any("Deferred prior-period" in w for w in res.warnings)
        assert any("Deferred other-period" in w for w in res.warnings)

        # Verify zero invoices/expenses staged into 2026-10 or 2026-12 and zero pending reviews left
        async with session.begin():
            oct_invs = await list_accounting_invoices_keyset(
                session, organization_id=ORG_A, period="2026-10"
            )
            oct_exps = await list_accounting_expenses_keyset(
                session, organization_id=ORG_A, period="2026-10"
            )
            dec_exps = await list_accounting_expenses_keyset(
                session, organization_id=ORG_A, period="2026-12"
            )
            assert oct_invs == [] and oct_exps == [] and dec_exps == []
            assert res.pending_review_count == 0
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_final_resolved_exception_review_safety_gates() -> None:
    """Verify approved vs modified vs rejected rules on exception reviews."""
    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        meta = await _seed_orgs_accounts_and_period(session)
        bank_a_id = meta[ORG_A]["bank_account_id"]

        async with session.begin():
            gl_b = await create_account(
                session,
                organization_id=ORG_A,
                payload=AccountCreate(
                    code="1018",
                    name="Axis Current Bank",
                    account_type=AccountType.asset,
                    normal_balance=NormalBalance.debit,
                    currency="INR",
                ),
            )
            bank_b = await create_bank_account(
                session,
                organization_id=ORG_A,
                payload=BankAccountCreate(
                    gl_account_id=gl_b.id,
                    account_name="Axis Current B",
                    bank_name="Axis Bank",
                    account_number_last4="9999",
                    currency="INR",
                ),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )

        doc_appr_bad = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="ex_apr.png",
        )
        doc_rej_nodisp = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="ex_rejn.png",
            order_offset_seconds=5,
        )
        doc_mod_empty = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="ex_mod0.png",
            order_offset_seconds=10,
        )
        doc_mod_valid = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="ex_mod1.png",
            order_offset_seconds=15,
        )
        doc_bank_sel = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.bank_statement,
            filename="ex_bsel.png",
            order_offset_seconds=20,
        )
        doc_discard = await _add_document(
            session,
            storage,
            organization_id=ORG_A,
            kind=DocumentKind.invoice,
            filename="ex_disc.png",
            order_offset_seconds=25,
        )

        extractor = _ScriptedExtractor(
            {
                doc_appr_bad: _make_invoice_result(
                    invoice_number="INV-EX-1", grand_total=Decimal("9999.00")
                ),
                doc_rej_nodisp: _make_invoice_result(
                    invoice_number="INV-EX-2", grand_total=Decimal("9999.00")
                ),
                doc_mod_empty: _make_invoice_result(invoice_number="INV-EX-3", invoice_date=None),
                doc_mod_valid: _make_invoice_result(
                    invoice_number="INV-EX-4", grand_total=Decimal("9999.00")
                ),
                doc_bank_sel: _make_bank_statement_result(
                    last4=None,  # ambiguous across 2 active bank accounts (4321 and 9999)
                    opening_balance=Decimal("0.00"),
                    closing_balance=Decimal("100.00"),
                    rows=[
                        ExtractedBankTransactionRow(
                            date=date(2026, 11, 20),
                            narration="NEFT TEST",
                            direction="credit",
                            amount=Decimal("100.00"),
                            balance=Decimal("100.00"),
                        )
                    ],
                ),
                doc_discard: _make_invoice_result(
                    invoice_number="INV-EX-6", grand_total=Decimal("9999.00")
                ),
            }
        )

        r1 = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", run_bank_matching=False),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        by1 = {d.document_id: d for d in r1.document_outcomes}

        # Create a clean manual replacement invoice for doc_mod_valid
        async with session.begin():
            replacement_inv = await create_accounting_invoice(
                session,
                organization_id=ORG_A,
                payload=AccountingInvoiceCreate(
                    direction="sales",
                    party=PartyInfo(
                        name="Mehta Retail Pvt Ltd",
                        gstin=_gstin("29AABCM4444L1Z"),
                        state_code="29",
                    ),
                    place_of_supply="29",
                    invoice_number="INV-EX-4-FIXED",
                    invoice_date=date(2026, 11, 10),
                    period="2026-11",
                    lines=[
                        AccountingInvoiceLineInput(
                            description="Consulting",
                            unit_price=Decimal("1000.00"),
                            taxable_value=Decimal("1000.00"),
                            gst_rate=Decimal("18.00"),
                            cgst=Decimal("90.00"),
                            sgst=Decimal("90.00"),
                        )
                    ],
                    taxable_total=Decimal("1000.00"),
                    cgst_total=Decimal("90.00"),
                    sgst_total=Decimal("90.00"),
                    grand_total=Decimal("1180.00"),
                ),
            )
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=by1[doc_appr_bad].review_item_id,  # type: ignore[arg-type]
                decided_by=REVIEWER,
                actor_role="reviewer",
                payload=BookkeepingReviewDecisionRequest(status="approved", notes="Rubber stamp"),
            )
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=by1[doc_rej_nodisp].review_item_id,  # type: ignore[arg-type]
                decided_by=REVIEWER,
                actor_role="reviewer",
                payload=BookkeepingReviewDecisionRequest(
                    status="rejected", notes="Rejected without discard disposition"
                ),
            )
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=by1[doc_mod_empty].review_item_id,  # type: ignore[arg-type]
                decided_by=REVIEWER,
                actor_role="reviewer",
                payload=BookkeepingReviewDecisionRequest(
                    status="modified", notes="Modified without replacement"
                ),
            )
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=by1[doc_mod_valid].review_item_id,  # type: ignore[arg-type]
                decided_by=REVIEWER,
                actor_role="reviewer",
                payload=BookkeepingReviewDecisionRequest(
                    status="modified",
                    notes="Replaced with validated invoice",
                    edits={"replacement_invoice_id": str(replacement_inv.id)},
                ),
            )
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=by1[doc_bank_sel].review_item_id,  # type: ignore[arg-type]
                decided_by=REVIEWER,
                actor_role="reviewer",
                payload=BookkeepingReviewDecisionRequest(
                    status="modified",
                    notes="Assign to Axis Current B",
                    edits={"bank_account_id": str(bank_b.id)},
                ),
            )
            await decide_review_item(
                session,
                organization_id=ORG_A,
                review_id=by1[doc_discard].review_item_id,  # type: ignore[arg-type]
                decided_by=REVIEWER,
                actor_role="reviewer",
                payload=BookkeepingReviewDecisionRequest(
                    status="rejected",
                    notes="Illegible duplicate receipt uploaded in error",
                    disposition="discard",
                ),
            )

        r2 = await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", run_bank_matching=False),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )
        by2 = {d.document_id: d for d in r2.document_outcomes}
        assert by2[doc_appr_bad].disposition == MonthlyCloseDocumentDisposition.needs_review
        assert by2[doc_rej_nodisp].disposition == MonthlyCloseDocumentDisposition.needs_review
        assert by2[doc_mod_empty].disposition == MonthlyCloseDocumentDisposition.missing_information
        assert by2[doc_mod_valid].disposition == MonthlyCloseDocumentDisposition.staged_invoice
        assert by2[doc_mod_valid].target_entity_id == replacement_inv.id
        assert (
            by2[doc_bank_sel].disposition == MonthlyCloseDocumentDisposition.imported_bank_statement
        )
        assert by2[doc_discard].disposition == MonthlyCloseDocumentDisposition.skipped_other
        assert r2.ready_for_period_close is False

        # Verify audit events & review history are completely preserved
        async with session.begin():
            audits = (
                (
                    await session.execute(
                        sa.select(bookkeeping_audit_events_table).where(
                            bookkeeping_audit_events_table.c.organization_id == ORG_A,
                            bookkeeping_audit_events_table.c.entity_id == by1[doc_discard].entity_id
                            if hasattr(by1[doc_discard], "entity_id")
                            else bookkeeping_audit_events_table.c.event_type == "review.rejected",
                        )
                    )
                )
                .mappings()
                .all()
            )
            assert any(a["event_type"] == "review.rejected" for a in audits)
            _ = bank_a_id
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_phase5_final_late_post_posting_review_and_lock_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify post-posting review anomaly flagging and global advisory-before-row lock order."""
    import backend.db.bookkeeping.accounting as accounting_db_mod
    import backend.db.bookkeeping.masters as masters_db_mod
    import backend.services.bookkeeping.accounting as accounting_svc_mod
    import backend.services.bookkeeping.monthly_close as mc_mod
    import backend.services.bookkeeping.reconciliation as recon_svc_mod

    session = SqliteAsyncSession()
    storage = _DictStorageClient()
    settings = _test_settings()
    try:
        await _seed_orgs_accounts_and_period(session)

        inv_doc = await _add_document(
            session, storage, organization_id=ORG_A, kind=DocumentKind.invoice, filename="lock1.png"
        )
        extractor = _ScriptedExtractor({inv_doc: _make_invoice_result(invoice_number="INV-LOCK-1")})
        await run_monthly_close(
            session,
            organization_id=ORG_A,
            request=MonthlyCloseRunRequest(period="2026-11", run_bank_matching=False),
            actor_user_id=REVIEWER,
            actor_role="reviewer",
            storage_client=storage,  # type: ignore[arg-type]
            extractor=extractor,
            settings=settings,
        )

        # Trace lock acquisitions around posting and reversal
        lock_trace: list[str] = []
        orig_lock = accounting_svc_mod.acquire_org_advisory_lock

        async def _tracked_lock(s, *, namespace: str, organization_id: UUID) -> None:
            lock_trace.append(namespace)
            await orig_lock(s, namespace=namespace, organization_id=organization_id)

        for mod in (accounting_db_mod, masters_db_mod, accounting_svc_mod, recon_svc_mod, mc_mod):
            monkeypatch.setattr(mod, "acquire_org_advisory_lock", _tracked_lock)

        async with session.begin():
            invs = await list_accounting_invoices_keyset(session, organization_id=ORG_A)
            inv = invs[0]
            await approve_accounting_invoice(
                session,
                organization_id=ORG_A,
                invoice_id=inv.id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )

        lock_trace.clear()
        posted = await tool_post_approved_invoice(
            session,
            PostApprovedInvoiceInput(
                organization_id=ORG_A,
                invoice_id=inv.id,
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            ),
        )
        assert lock_trace.index("journal_write") < lock_trace.index("review_items")

        # Late post-posting review created after posting flags anomaly + audit event + blocker
        async with session.begin():
            late_rev = await create_review_item(
                session,
                organization_id=ORG_A,
                entity_type="accounting_invoice",
                entity_id=inv.id,
                kind="late_gst_mismatch_check",
                summary="GSTIN check flagged post-posting",
                evidence={"field": "party_gstin"},
                suggested_action="Inspect GSTIN and reverse posted journal if invalid.",
            )
            assert late_rev.evidence["posted_before_review"] is True
            assert late_rev.evidence["posted_journal_id"] == str(posted.invoice.posted_journal_id)
            assert late_rev.evidence["requires_journal_reversal_check"] is True
            audits = (
                (
                    await session.execute(
                        sa.select(bookkeeping_audit_events_table).where(
                            bookkeeping_audit_events_table.c.organization_id == ORG_A,
                            bookkeeping_audit_events_table.c.entity_id == inv.id,
                            bookkeeping_audit_events_table.c.event_type
                            == "review.flagged_after_posting",
                        )
                    )
                )
                .mappings()
                .all()
            )
            assert len(audits) == 1

        # Also verify reversal acquires journal_write -> review_items upfront
        lock_trace.clear()
        from backend.schemas.accounting import JournalReversalRequest

        async with session.begin():
            assert posted.journal_entry is not None
            await reverse_posted_journal(
                session,
                organization_id=ORG_A,
                journal_id=posted.journal_entry.id,
                payload=JournalReversalRequest(reason="Reverse per post-posting GST anomaly"),
                actor_user_id=REVIEWER,
                actor_role="reviewer",
            )
        assert lock_trace.index("journal_write") < lock_trace.index("review_items")
    finally:
        await session.close()
