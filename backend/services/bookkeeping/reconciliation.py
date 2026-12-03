"""Service orchestration layer for Bookkeeping Phase 4 Bank Reconciliation.

Global Lock Order (deadlock prevention on PostgreSQL):
  1b. `bank_statement_import` -> 1c. `reconciliation_match`
  2a. `journal_write` -> 2b. `review_items`
  3. Row locks (`bank_transactions` / `accounting_invoices` / `accounting_expenses` `FOR UPDATE`)
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import BadRequestError, ConflictError, NotFoundError
from backend.db.bookkeeping.accounting import (
    apply_invoice_payment_delta,
    create_journal_entry,
    get_accounting_expense,
    get_accounting_invoice,
    get_journal_entry,
    get_posted_account_balance,
    list_accounting_expenses_keyset,
    list_accounting_invoices_keyset,
    reverse_journal_entry,
)
from backend.db.bookkeeping.masters import (
    create_review_item,
    get_account,
    get_account_by_code,
    get_financial_period_by_code,
    record_audit_event,
    verify_active_actor_profile,
)
from backend.db.bookkeeping.reconciliation import (
    complete_reconciliation_session_row,
    count_pending_bank_reviews,
    create_reconciliation_session_row,
    fetch_expense_payment_credit_accounts,
    fetch_unlinked_bank_gl_entries,
    get_bank_account,
    get_bank_transaction,
    get_reconciliation_session,
    get_statement_by_extraction,
    get_statement_by_sha,
    insert_match_link,
    list_active_links_for_transaction,
    list_bank_transactions_keyset,
    list_transactions_for_statement,
    mark_match_link_reversed,
    not_linked_bank_journal_clause,
    persist_statement_and_dedup_transactions,
    reopen_reconciliation_session_row,
    resolve_pending_reviews_for_bank_transaction,
    sum_active_links_by_target_type,
    sum_active_links_for_target,
    summarize_bank_transactions_for_window,
    update_bank_transaction_match_state,
)
from backend.db.bookkeeping.tables import (
    acquire_org_advisory_lock,
    as_decimal,
    journal_entries_table,
    ledger_entries_table,
)
from backend.db.document_extractions import get_document_extraction_by_id
from backend.rules.bookkeeping.accounting_rules import default_month_bounds, quantize_money
from backend.rules.bookkeeping.reconciliation_rules import (
    NormalizedStatementRow,
    check_running_balance_continuity,
    compute_bank_txn_fingerprint,
    extract_counterparty_hint,
    extract_reference_token,
    normalize_narration_for_fingerprint,
    parse_csv_bank_statement,
    sanitize_untrusted_bank_text,
    score_match_candidate,
    suggest_bank_only_adjustment,
)
from backend.rules.bookkeeping.thresholds import (
    UNMATCHED_BANK_DEBIT_REVIEW_THRESHOLD,
    evaluate_unmatched_bank_debit_threshold,
)
from backend.schemas.accounting import (
    AccountingInvoiceWorkflowStatus,
    ExpenseOut,
    ExpenseWorkflowStatus,
    FinancialPeriodStatus,
    JournalEntryCreate,
    JournalLineInput,
    JournalSourceType,
    JournalStatus,
)
from backend.schemas.bookkeeping import BookkeepingDocType, ExtractedBankStatementPayload
from backend.schemas.reconciliation import (
    BankAdjustmentApproveRequest,
    BankAdjustmentApproveResult,
    BankAdjustmentSuggestionOut,
    BankCsvColumnMap,
    BankMatchLinkOut,
    BankStatementImportResult,
    BankStatementSourceType,
    BankTransactionMatchStatus,
    BankTransactionMatchSuggestionOut,
    BankTransactionOut,
    ManualMatchCreateRequest,
    MatchCandidateOut,
    MatchKind,
    MatchRunRequest,
    MatchRunResult,
    MatchTargetType,
    ReconciliationReportOut,
    ReconciliationSessionCreate,
    ReconciliationSessionOut,
    ReconciliationSessionReopenRequest,
    ReconciliationSessionStatus,
)
from backend.schemas.shared.enums import Role

# ---------------------------------------------------------------------------
# Checkpoint 4: CSV & PDF Bank Statement Ingestion
# ---------------------------------------------------------------------------


async def import_csv_bank_statement(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_account_id: UUID,
    raw_bytes: bytes,
    original_filename: str | None = None,
    column_map: BankCsvColumnMap | None = None,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> BankStatementImportResult:
    """Dedicated CSV statement importer independent from Phase 1 image/PDF upload endpoint."""
    if actor_user_id is not None or actor_role is not None:
        await verify_active_actor_profile(
            session,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action="import CSV bank statements",
            require_staff=False,
        )
    bank_acct = await get_bank_account(
        session, organization_id=organization_id, bank_account_id=bank_account_id
    )
    if bank_acct is None:
        raise NotFoundError(f"Bank account {bank_account_id} was not found.")
    if not bank_acct.is_active:
        raise ConflictError(f"Bank account '{bank_acct.account_name}' is inactive.")

    try:
        parsed = parse_csv_bank_statement(
            raw_bytes=raw_bytes,
            default_currency=bank_acct.currency,
            column_map=column_map,
        )
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc

    await acquire_org_advisory_lock(
        session, namespace="bank_statement_import", organization_id=organization_id
    )
    existing_stmt = await get_statement_by_sha(
        session,
        organization_id=organization_id,
        bank_account_id=bank_account_id,
        file_sha256=parsed.file_sha256,
    )
    if existing_stmt is not None:
        existing_txns = await list_transactions_for_statement(
            session, organization_id=organization_id, statement_id=existing_stmt.id
        )
        return BankStatementImportResult(
            statement=existing_stmt,
            reused_existing_statement=True,
            transactions=existing_txns,
        )

    stmt, txns = await persist_statement_and_dedup_transactions(
        session,
        organization_id=organization_id,
        bank_account_id=bank_account_id,
        source_type=BankStatementSourceType.csv,
        document_id=None,
        extraction_id=None,
        file_sha256=parsed.file_sha256,
        original_filename=original_filename,
        period_start=parsed.period_start,
        period_end=parsed.period_end,
        currency=bank_acct.currency,
        opening_balance=parsed.opening_balance,
        closing_balance=parsed.closing_balance,
        warnings=parsed.warnings,
        normalized_rows=parsed.rows,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )
    return BankStatementImportResult(
        statement=stmt, reused_existing_statement=False, transactions=txns
    )


async def import_pdf_bank_statement_from_extraction(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_account_id: UUID,
    extraction_id: UUID,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> BankStatementImportResult:
    """Normalize and import bank statement rows from a Phase 2 PDF bank_statement extraction."""
    if actor_user_id is not None or actor_role is not None:
        await verify_active_actor_profile(
            session,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action="import extracted bank statements",
            require_staff=False,
        )
    bank_acct = await get_bank_account(
        session, organization_id=organization_id, bank_account_id=bank_account_id
    )
    if bank_acct is None:
        raise NotFoundError(f"Bank account {bank_account_id} was not found.")
    if not bank_acct.is_active:
        raise ConflictError(f"Bank account '{bank_acct.account_name}' is inactive.")

    await acquire_org_advisory_lock(
        session, namespace="bank_statement_import", organization_id=organization_id
    )
    existing_stmt = await get_statement_by_extraction(
        session,
        organization_id=organization_id,
        bank_account_id=bank_account_id,
        extraction_id=extraction_id,
    )
    if existing_stmt is not None:
        existing_txns = await list_transactions_for_statement(
            session, organization_id=organization_id, statement_id=existing_stmt.id
        )
        return BankStatementImportResult(
            statement=existing_stmt,
            reused_existing_statement=True,
            transactions=existing_txns,
        )

    extraction = await get_document_extraction_by_id(
        session, organization_id=organization_id, extraction_id=extraction_id
    )
    if extraction is None:
        raise NotFoundError(f"Document extraction {extraction_id} was not found.")
    if extraction.doc_type != BookkeepingDocType.bank_statement:
        raise BadRequestError(
            f"Extraction {extraction_id} has doc_type '{extraction.doc_type.value}', "
            "expected 'bank_statement'."
        )

    parsed_stmt = ExtractedBankStatementPayload.model_validate(extraction.extracted_payload)
    stmt_currency = (parsed_stmt.currency or "INR").strip().upper()
    if stmt_currency != bank_acct.currency:
        raise BadRequestError(
            f"Statement currency '{stmt_currency}' does not match "
            f"bank account currency '{bank_acct.currency}'."
        )
    if (
        parsed_stmt.account_number_last4 is not None
        and parsed_stmt.account_number_last4 != bank_acct.account_number_last4
    ):
        raise ConflictError(
            f"Statement masked account ending '{parsed_stmt.account_number_last4}' does not match "
            f"bank account ending '{bank_acct.account_number_last4}'."
        )
    if not parsed_stmt.transactions:
        raise BadRequestError(f"Bank statement extraction {extraction_id} contains zero rows.")

    normalized_rows: list[NormalizedStatementRow] = []
    warnings: list[str] = [
        f"{issue.code}: {issue.message}"
        for issue in (extraction.validation_errors + extraction.validation_warnings)
    ]
    for idx, row in enumerate(parsed_stmt.transactions, start=1):
        amt = quantize_money(row.amount)
        if amt <= Decimal("0.00"):
            raise BadRequestError(f"Extracted row {idx} has non-positive amount {amt}.")
        clean_narr, _ = sanitize_untrusted_bank_text(row.narration)
        norm_narr = normalize_narration_for_fingerprint(clean_narr)
        ref_token = extract_reference_token(clean_narr, row.reference)
        bal_val = quantize_money(row.balance) if row.balance is not None else None
        fp = compute_bank_txn_fingerprint(
            transaction_date=row.date,
            direction=row.direction,
            amount=amt,
            balance=bal_val,
            normalized_narration=norm_narr,
            reference=ref_token,
        )
        normalized_rows.append(
            NormalizedStatementRow(
                row_index=idx,
                transaction_date=row.date,
                value_date=None,
                period=f"{row.date.year:04d}-{row.date.month:02d}",
                narration=clean_narr,
                normalized_narration=norm_narr,
                reference=ref_token,
                counterparty_name=extract_counterparty_hint(clean_narr),
                direction=row.direction,
                amount=amt,
                balance=bal_val,
                currency=stmt_currency,
                dedup_fingerprint=fp,
                raw_row_json=row.model_dump(mode="json"),
            )
        )

    is_rev, open_bal, close_bal, cont_warnings = check_running_balance_continuity(
        [(r.transaction_date, r.direction, r.amount, r.balance) for r in normalized_rows]
    )
    warnings.extend(cont_warnings)
    if is_rev:
        warnings.append("STATEMENT_ORDER_REVERSE_CHRONOLOGICAL")

    dates = [r.transaction_date for r in normalized_rows]
    stmt, txns = await persist_statement_and_dedup_transactions(
        session,
        organization_id=organization_id,
        bank_account_id=bank_account_id,
        source_type=BankStatementSourceType.pdf_extraction,
        document_id=extraction.document_id,
        extraction_id=extraction.id,
        file_sha256=None,
        original_filename=None,
        period_start=parsed_stmt.statement_period_start or min(dates),
        period_end=parsed_stmt.statement_period_end or max(dates),
        currency=stmt_currency,
        opening_balance=parsed_stmt.opening_balance or open_bal,
        closing_balance=parsed_stmt.closing_balance or close_bal,
        warnings=warnings,
        normalized_rows=normalized_rows,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )
    return BankStatementImportResult(
        statement=stmt, reused_existing_statement=False, transactions=txns
    )


# ---------------------------------------------------------------------------
# Checkpoint 5: Deterministic Matching, Manual Linking & Reversal
# ---------------------------------------------------------------------------


async def _post_invoice_settlement_journal(
    session: AsyncSession,
    *,
    organization_id: UUID,
    link_id: UUID,
    bank_txn: BankTransactionOut,
    bank_gl_account_id: UUID,
    invoice_id: UUID,
    invoice_number: str,
    invoice_direction: str,
    invoice_party_id: UUID | None,
    allocated_amount: Decimal,
    actor_user_id: UUID | None,
    actor_role: str | None,
) -> UUID:
    """Post AR/AP clearing vs Bank GL entry via Phase 3 Double-Entry Journal Engine."""
    ar_ap_code = "1100" if invoice_direction == "sales" else "2010"
    ar_ap_acct = await get_account_by_code(
        session, organization_id=organization_id, code=ar_ap_code
    )
    if ar_ap_acct is None or not ar_ap_acct.is_active:
        raise ConflictError(f"Default control account '{ar_ap_code}' is missing or inactive.")

    amt = quantize_money(allocated_amount)
    if invoice_direction == "sales":
        # Incoming bank receipt: Debit Bank, Credit AR
        lines = [
            JournalLineInput(
                account_id=bank_gl_account_id,
                party_id=invoice_party_id,
                debit=amt,
                memo=f"Receipt for {invoice_number}",
            ),
            JournalLineInput(
                account_id=ar_ap_acct.id,
                party_id=invoice_party_id,
                credit=amt,
                memo=f"Clear AR for {invoice_number}",
            ),
        ]
    else:
        # Outgoing vendor payment: Debit AP, Credit Bank
        lines = [
            JournalLineInput(
                account_id=ar_ap_acct.id,
                party_id=invoice_party_id,
                debit=amt,
                memo=f"Payment for {invoice_number}",
            ),
            JournalLineInput(
                account_id=bank_gl_account_id,
                party_id=invoice_party_id,
                credit=amt,
                memo=f"Bank payout for {invoice_number}",
            ),
        ]

    journal = await create_journal_entry(
        session,
        organization_id=organization_id,
        payload=JournalEntryCreate(
            entry_date=bank_txn.transaction_date,
            period=bank_txn.period,
            currency=bank_txn.currency,
            source_type=JournalSourceType.bank_transaction,
            source_id=bank_txn.id,
            memo=(
                f"Settlement of {invoice_number} via bank txn "
                f"{bank_txn.reference or bank_txn.narration[:40]}"
            ),
            idempotency_key=f"bank-settlement:{link_id}",
            lines=lines,
            auto_post=True,
        ),
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )
    return journal.id


async def _apply_link_internal(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_txn: BankTransactionOut,
    bank_gl_account_id: UUID,
    target_type: MatchTargetType,
    target_id: UUID,
    allocated_amount: Decimal,
    match_kind: MatchKind,
    confidence: float,
    reasons: list[str],
    allow_partial: bool,
    post_settlement_journal: bool,
    actor_user_id: UUID | None,
    actor_role: str | None,
) -> tuple[BankTransactionOut, BankMatchLinkOut]:
    if bank_txn.is_reconciled:
        raise ConflictError(
            "Cannot modify matches on a bank transaction locked in a completed reconciliation."
        )
    if bank_txn.match_status == BankTransactionMatchStatus.adjusted:
        raise ConflictError("Bank transaction already has a posted bank adjustment.")
    if bank_txn.match_status in (
        BankTransactionMatchStatus.matched,
        BankTransactionMatchStatus.ignored,
    ) or bank_txn.unmatched_amount <= Decimal("0.00"):
        raise ConflictError(
            f"Bank transaction is already '{bank_txn.match_status.value}' "
            "with no remaining unmatched balance."
        )
    if bank_txn.match_status in (
        BankTransactionMatchStatus.matched,
        BankTransactionMatchStatus.ignored,
    ) or bank_txn.unmatched_amount <= Decimal("0.00"):
        raise ConflictError(
            f"Bank transaction is already '{bank_txn.match_status.value}' "
            "with no remaining unmatched balance."
        )

    alloc = quantize_money(allocated_amount)
    if alloc <= Decimal("0.00"):
        raise BadRequestError("allocated_amount must be > 0.00.")
    if alloc > bank_txn.unmatched_amount:
        raise ConflictError(
            f"Allocated amount ({alloc:.2f}) exceeds unmatched transaction amount "
            f"({bank_txn.unmatched_amount:.2f})."
        )
    if alloc < bank_txn.unmatched_amount and not allow_partial:
        raise ConflictError("Partial allocation requires explicit allow_partial=true.")

    link_id = uuid4()
    settlement_journal_id: UUID | None = None
    matched_invoice_id: UUID | None = bank_txn.matched_invoice_id

    if target_type == MatchTargetType.invoice:
        inv = await get_accounting_invoice(
            session, organization_id=organization_id, invoice_id=target_id, for_update=True
        )
        if inv is None:
            raise NotFoundError(f"Invoice {target_id} was not found in organization.")
        if inv.currency != bank_txn.currency:
            raise BadRequestError(
                f"Currency mismatch: bank txn is {bank_txn.currency}, invoice is {inv.currency}."
            )
        expected_dir = "credit" if inv.direction == "sales" else "debit"
        if bank_txn.direction != expected_dir:
            raise ConflictError(
                f"Direction mismatch: '{inv.direction}' invoice requires "
                f"bank '{expected_dir}', got '{bank_txn.direction}'."
            )
        if inv.workflow_status not in (
            AccountingInvoiceWorkflowStatus.posted,
            AccountingInvoiceWorkflowStatus.partially_paid,
        ):
            raise ConflictError(
                f"Invoice '{inv.invoice_number}' must be posted before bank matching "
                f"(status: '{inv.workflow_status.value}')."
            )
        if alloc > inv.remaining_amount:
            raise ConflictError(
                f"Allocated amount ({alloc:.2f}) exceeds remaining invoice "
                f"balance ({inv.remaining_amount:.2f})."
            )
        await apply_invoice_payment_delta(
            session, organization_id=organization_id, invoice_id=inv.id, delta_amount=alloc
        )
        matched_invoice_id = inv.id
        if post_settlement_journal:
            settlement_journal_id = await _post_invoice_settlement_journal(
                session,
                organization_id=organization_id,
                link_id=link_id,
                bank_txn=bank_txn,
                bank_gl_account_id=bank_gl_account_id,
                invoice_id=inv.id,
                invoice_number=inv.invoice_number,
                invoice_direction=inv.direction,
                invoice_party_id=inv.party_id,
                allocated_amount=alloc,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
            )

    elif target_type == MatchTargetType.expense:
        exp = await get_accounting_expense(
            session, organization_id=organization_id, expense_id=target_id, for_update=True
        )
        if exp is None:
            raise NotFoundError(f"Expense {target_id} was not found.")
        if exp.currency != bank_txn.currency:
            raise BadRequestError("Currency mismatch with expense.")
        if bank_txn.direction != "debit":
            raise ConflictError("Expenses can only match bank debit transactions.")
        if exp.workflow_status != ExpenseWorkflowStatus.posted:
            raise ConflictError("Expense must be posted before matching to a bank transaction.")
        if exp.payment_account_id is not None:
            if exp.payment_account_id != bank_gl_account_id:
                raise ConflictError(
                    f"Expense '{exp.vendor_name}' was posted with payment account "
                    f"{exp.payment_account_id}, incompatible with bank GL account "
                    f"{bank_gl_account_id}; record a bank-to-cash transfer or reclassification "
                    "journal instead."
                )
        else:
            credit_accts = await fetch_expense_payment_credit_accounts(
                session,
                organization_id=organization_id,
                journal_ids=[exp.posted_journal_id] if exp.posted_journal_id else [],
            )
            credited = (
                credit_accts.get(exp.posted_journal_id, set())
                if exp.posted_journal_id is not None
                else set()
            )
            if credited != {bank_gl_account_id}:
                raise ConflictError(
                    f"Expense '{exp.vendor_name}' posting does not credit bank GL account "
                    f"{bank_gl_account_id}; cannot match non-bank payment directly."
                )
        already_allocated = await sum_active_links_for_target(
            session,
            organization_id=organization_id,
            target_type=MatchTargetType.expense,
            target_id=exp.id,
        )
        remaining_exp = quantize_money(exp.total_amount - already_allocated)
        if alloc > remaining_exp:
            raise ConflictError(
                f"Allocated amount ({alloc:.2f}) exceeds remaining unmatched "
                f"expense balance ({remaining_exp:.2f})."
            )

    else:
        journal = await get_journal_entry(
            session, organization_id=organization_id, journal_id=target_id
        )
        if journal is None:
            raise NotFoundError(f"Journal entry {target_id} was not found.")
        if journal.currency != bank_txn.currency:
            raise BadRequestError("Currency mismatch with journal entry.")
        if journal.status != JournalStatus.posted:
            raise ConflictError("Only posted journal entries can be matched.")
        bank_lines = [line for line in journal.lines if line.account_id == bank_gl_account_id]
        if not bank_lines:
            raise ConflictError("Journal entry does not touch this bank account's GL account.")
        net_bank = quantize_money(
            sum((line.debit - line.credit for line in bank_lines), Decimal("0.00"))
        )
        expected_net = alloc if bank_txn.direction == "credit" else -alloc
        if net_bank != expected_net:
            raise ConflictError(
                f"Journal bank GL delta ({net_bank:.2f}) does not match "
                f"expected ({expected_net:.2f})."
            )
        already_linked = await sum_active_links_for_target(
            session,
            organization_id=organization_id,
            target_type=MatchTargetType.journal_entry,
            target_id=journal.id,
        )
        if already_linked > Decimal("0.00"):
            raise ConflictError("Journal entry is already matched to a bank transaction.")

    link = await insert_match_link(
        session,
        organization_id=organization_id,
        bank_transaction_id=bank_txn.id,
        target_type=target_type,
        target_id=target_id,
        allocated_amount=alloc,
        match_kind=match_kind,
        confidence=confidence,
        match_reasons=reasons,
        settlement_journal_id=settlement_journal_id,
        created_by=actor_user_id,
        link_id=link_id,
    )
    if actor_user_id is not None and actor_role in (Role.reviewer.value, Role.admin.value):
        await resolve_pending_reviews_for_bank_transaction(
            session,
            organization_id=organization_id,
            bank_transaction_id=bank_txn.id,
            decided_by=actor_user_id,
            resolution_notes=f"Resolved via {match_kind.value} match.",
        )
    new_matched_total = quantize_money(bank_txn.matched_amount + alloc)
    new_status = (
        BankTransactionMatchStatus.matched
        if new_matched_total == bank_txn.amount
        else BankTransactionMatchStatus.partially_matched
    )
    updated_txn = await update_bank_transaction_match_state(
        session,
        organization_id=organization_id,
        bank_transaction_id=bank_txn.id,
        match_status=new_status,
        matched_amount=new_matched_total,
        matched_invoice_id=matched_invoice_id,
        adjustment_journal_id=bank_txn.adjustment_journal_id,
    )
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="bank_transaction.matched",
        entity_type="bank_transaction",
        entity_id=bank_txn.id,
        details={
            "target_type": target_type.value,
            "target_id": str(target_id),
            "allocated_amount": f"{alloc:.2f}",
            "match_kind": match_kind.value,
            "settlement_journal_id": str(settlement_journal_id) if settlement_journal_id else None,
        },
    )
    return updated_txn, link


async def apply_manual_match(
    session: AsyncSession,
    *,
    organization_id: UUID,
    request: ManualMatchCreateRequest,
    actor_user_id: UUID,
    actor_role: str,
) -> tuple[BankTransactionOut, BankMatchLinkOut]:
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="apply manual bank matches",
        require_staff=True,
    )
    await acquire_org_advisory_lock(
        session, namespace="reconciliation_match", organization_id=organization_id
    )
    await acquire_org_advisory_lock(
        session, namespace="journal_write", organization_id=organization_id
    )
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    bank_txn = await get_bank_transaction(
        session,
        organization_id=organization_id,
        bank_transaction_id=request.bank_transaction_id,
        for_update=True,
    )
    if bank_txn is None:
        raise NotFoundError(f"Bank transaction {request.bank_transaction_id} was not found.")
    bank_acct = await get_bank_account(
        session, organization_id=organization_id, bank_account_id=bank_txn.bank_account_id
    )
    assert bank_acct is not None
    alloc = (
        quantize_money(request.allocated_amount)
        if request.allocated_amount is not None
        else bank_txn.unmatched_amount
    )
    return await _apply_link_internal(
        session,
        organization_id=organization_id,
        bank_txn=bank_txn,
        bank_gl_account_id=bank_acct.gl_account_id,
        target_type=request.target_type,
        target_id=request.target_id,
        allocated_amount=alloc,
        match_kind=MatchKind.partial
        if request.allow_partial and alloc < bank_txn.unmatched_amount
        else MatchKind.manual,
        confidence=1.0,
        reasons=["Manual human match selection"],
        allow_partial=request.allow_partial,
        post_settlement_journal=request.post_settlement_journal,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )


async def unmatch_bank_transaction(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_transaction_id: UUID,
    reason: str,
    actor_user_id: UUID,
    actor_role: str,
) -> BankTransactionOut:
    """Reverse active matches and settlement journals safely for an unreconciled transaction."""
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="unmatch bank transactions",
        require_staff=True,
    )
    if not reason or len(reason.strip()) < 3:
        raise BadRequestError("A non-empty reason is required to unmatch.")

    await acquire_org_advisory_lock(
        session, namespace="reconciliation_match", organization_id=organization_id
    )
    await acquire_org_advisory_lock(
        session, namespace="journal_write", organization_id=organization_id
    )
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    bank_txn = await get_bank_transaction(
        session,
        organization_id=organization_id,
        bank_transaction_id=bank_transaction_id,
        for_update=True,
    )
    if bank_txn is None:
        raise NotFoundError(f"Bank transaction {bank_transaction_id} was not found.")
    if bank_txn.is_reconciled:
        raise ConflictError(
            "Reopen the completed reconciliation session before unmatching this transaction."
        )

    active_links = await list_active_links_for_transaction(
        session, organization_id=organization_id, bank_transaction_id=bank_transaction_id
    )
    if not active_links:
        return bank_txn

    for link in active_links:
        await mark_match_link_reversed(
            session, organization_id=organization_id, link_id=link.id, actor_user_id=actor_user_id
        )
        if link.target_type == MatchTargetType.invoice:
            await apply_invoice_payment_delta(
                session,
                organization_id=organization_id,
                invoice_id=link.target_id,
                delta_amount=-link.allocated_amount,
            )

    updated = await update_bank_transaction_match_state(
        session,
        organization_id=organization_id,
        bank_transaction_id=bank_txn.id,
        match_status=BankTransactionMatchStatus.unmatched,
        matched_amount=Decimal("0.00"),
        matched_invoice_id=None,
        adjustment_journal_id=None,
    )

    for link in active_links:
        if link.settlement_journal_id is not None:
            await reverse_journal_entry(
                session,
                organization_id=organization_id,
                journal_id=link.settlement_journal_id,
                reversal_date=bank_txn.transaction_date,
                reason=f"Unmatch bank txn: {reason.strip()}",
                actor_user_id=actor_user_id,
                actor_role=actor_role,
            )
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="bank_transaction.unmatched",
        entity_type="bank_transaction",
        entity_id=bank_txn.id,
        details={"reversed_links": len(active_links), "reason": reason.strip()},
    )
    return updated


async def run_deterministic_matching(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_account_id: UUID,
    request: MatchRunRequest | None = None,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> MatchRunResult:
    """Run deterministic matching with strict ambiguity, currency, GL, and threshold guards."""
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="execute bank transaction matching",
        require_staff=True,
    )
    req = request or MatchRunRequest()
    await acquire_org_advisory_lock(
        session, namespace="reconciliation_match", organization_id=organization_id
    )
    if req.auto_apply_exact or req.post_settlement_journal:
        await acquire_org_advisory_lock(
            session, namespace="journal_write", organization_id=organization_id
        )
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    bank_acct = await get_bank_account(
        session, organization_id=organization_id, bank_account_id=bank_account_id
    )
    if bank_acct is None:
        raise NotFoundError(f"Bank account {bank_account_id} was not found.")

    eligible_txns = await list_bank_transactions_keyset(
        session,
        organization_id=organization_id,
        bank_account_id=bank_account_id,
        period=req.period,
        match_statuses=(
            BankTransactionMatchStatus.unmatched,
            BankTransactionMatchStatus.partially_matched,
            BankTransactionMatchStatus.ambiguous,
        ),
    )
    eligible_txns = [
        t for t in eligible_txns if not t.is_reconciled and t.unmatched_amount > Decimal("0.00")
    ]

    # Candidate Invoices (ALL open posted or partially_paid in same org + same currency, keyset)
    open_invoices = await list_accounting_invoices_keyset(
        session,
        organization_id=organization_id,
        currency=bank_acct.currency,
        workflow_statuses=(
            AccountingInvoiceWorkflowStatus.posted.value,
            AccountingInvoiceWorkflowStatus.partially_paid.value,
        ),
        only_active_posted_journal=True,
        only_unpaid=True,
    )
    candidate_invoices = {
        inv.id: inv for inv in open_invoices if inv.remaining_amount > Decimal("0.00")
    }

    # Candidate Posted Expenses compatible with THIS bank account's GL account (keyset + bulk SQL)
    exps_posted = await list_accounting_expenses_keyset(
        session,
        organization_id=organization_id,
        currency=bank_acct.currency,
        workflow_status=ExpenseWorkflowStatus.posted,
    )
    exp_allocs = await sum_active_links_by_target_type(
        session, organization_id=organization_id, target_type=MatchTargetType.expense
    )
    exps_needing_journal_check = [
        e.posted_journal_id
        for e in exps_posted
        if e.payment_account_id is None and e.posted_journal_id is not None
    ]
    exp_credit_map = await fetch_expense_payment_credit_accounts(
        session, organization_id=organization_id, journal_ids=exps_needing_journal_check
    )
    candidate_expenses: dict[UUID, tuple[ExpenseOut, Decimal]] = {}
    for exp in exps_posted:
        if exp.payment_account_id is not None:
            if exp.payment_account_id != bank_acct.gl_account_id:
                continue
        else:
            credited = (
                exp_credit_map.get(exp.posted_journal_id, set())
                if exp.posted_journal_id is not None
                else set()
            )
            if credited != {bank_acct.gl_account_id}:
                continue
        used = exp_allocs.get(exp.id, Decimal("0.00"))
        rem = quantize_money(exp.total_amount - used)
        if rem > Decimal("0.00"):
            candidate_expenses[exp.id] = (exp, rem)

    # Candidate unlinked posted GL entries touching bank_acct.gl_account_id via SQL NOT EXISTS
    le = ledger_entries_table
    je = journal_entries_table
    gl_rows = (
        (
            await session.execute(
                sa.select(
                    je.c.id.label("journal_id"),
                    je.c.entry_number,
                    je.c.entry_date,
                    je.c.memo,
                    je.c.currency,
                    sa.func.sum(le.c.debit - le.c.credit).label("net_bank"),
                )
                .select_from(
                    le.join(
                        je,
                        sa.and_(
                            je.c.id == le.c.journal_id,
                            je.c.organization_id == le.c.organization_id,
                        ),
                    )
                )
                .where(
                    le.c.organization_id == organization_id,
                    le.c.account_id == bank_acct.gl_account_id,
                    le.c.currency == bank_acct.currency,
                    je.c.status == JournalStatus.posted.value,
                    je.c.source_type.in_(("manual_adjustment", "bank_transaction")),
                    not_linked_bank_journal_clause(
                        organization_id=organization_id, journal_id_col=je.c.id
                    ),
                )
                .group_by(je.c.id, je.c.entry_number, je.c.entry_date, je.c.memo, je.c.currency)
            )
        )
        .mappings()
        .all()
    )
    candidate_journals = {
        row["journal_id"]: row
        for row in gl_rows
        if quantize_money(as_decimal(row["net_bank"])) != Decimal("0.00")
    }

    auto_matched = 0
    ambiguous_cnt = 0
    partial_cnt = 0
    unmatched_cnt = 0
    high_debit_reviews = 0
    skipped_non_inr_threshold = 0
    run_warnings: list[str] = []
    results: list[BankTransactionMatchSuggestionOut] = []

    for txn in eligible_txns:
        scored: list[MatchCandidateOut] = []

        for inv_id, inv in candidate_invoices.items():
            if inv.remaining_amount <= Decimal("0.00"):
                continue
            cand = score_match_candidate(
                txn_id=txn.id,
                txn_date=txn.transaction_date,
                txn_direction=txn.direction,
                txn_remaining=txn.unmatched_amount,
                txn_narration=txn.narration,
                txn_reference=txn.reference,
                txn_currency=txn.currency,
                target_type=MatchTargetType.invoice,
                target_id=inv_id,
                target_label=inv.invoice_number,
                target_date=inv.invoice_date,
                target_direction_expected="credit" if inv.direction == "sales" else "debit",
                target_remaining=inv.remaining_amount,
                target_currency=inv.currency,
                target_party_name=inv.party_name,
                date_tolerance_days=req.date_tolerance_days,
            )
            if cand is not None:
                scored.append(cand)

        for exp_id, (exp, rem_amt) in list(candidate_expenses.items()):
            cand = score_match_candidate(
                txn_id=txn.id,
                txn_date=txn.transaction_date,
                txn_direction=txn.direction,
                txn_remaining=txn.unmatched_amount,
                txn_narration=txn.narration,
                txn_reference=txn.reference,
                txn_currency=txn.currency,
                target_type=MatchTargetType.expense,
                target_id=exp_id,
                target_label=exp.vendor_name,
                target_date=exp.expense_date,
                target_direction_expected="debit",
                target_remaining=rem_amt,
                target_currency=exp.currency,
                target_party_name=exp.vendor_name,
                date_tolerance_days=req.date_tolerance_days,
            )
            if cand is not None:
                scored.append(cand)

        for jid, jrow in list(candidate_journals.items()):
            net_bank = quantize_money(as_decimal(jrow["net_bank"]))
            j_dir = "credit" if net_bank > Decimal("0.00") else "debit"
            cand = score_match_candidate(
                txn_id=txn.id,
                txn_date=txn.transaction_date,
                txn_direction=txn.direction,
                txn_remaining=txn.unmatched_amount,
                txn_narration=txn.narration,
                txn_reference=txn.reference,
                txn_currency=txn.currency,
                target_type=MatchTargetType.journal_entry,
                target_id=jid,
                target_label=jrow["entry_number"],
                target_date=jrow["entry_date"],
                target_direction_expected=j_dir,
                target_remaining=abs(net_bank),
                target_currency=jrow["currency"],
                target_party_name=jrow["memo"],
                date_tolerance_days=req.date_tolerance_days,
            )
            if cand is not None:
                scored.append(cand)

        scored.sort(key=lambda c: (-c.confidence, c.suggested_kind.value))

        # Check exact unambiguous vs ambiguous vs partial vs weak-text
        high_exact = [
            c
            for c in scored
            if c.suggested_kind in (MatchKind.exact, MatchKind.reference_utr)
            and c.confidence >= 0.90
        ]
        if len(high_exact) == 1 and req.auto_apply_exact:
            chosen = high_exact[0]
            # Lock txn row for update and apply match cleanly
            locked_txn = await get_bank_transaction(
                session,
                organization_id=organization_id,
                bank_transaction_id=txn.id,
                for_update=True,
            )
            assert locked_txn is not None
            _, link = await _apply_link_internal(
                session,
                organization_id=organization_id,
                bank_txn=locked_txn,
                bank_gl_account_id=bank_acct.gl_account_id,
                target_type=chosen.target_type,
                target_id=chosen.target_id,
                allocated_amount=locked_txn.unmatched_amount,
                match_kind=chosen.suggested_kind,
                confidence=chosen.confidence,
                reasons=chosen.reasons,
                allow_partial=False,
                post_settlement_journal=req.post_settlement_journal,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
            )
            # Remove/update matched target so subsequent txns in batch cannot double-consume it!
            if chosen.target_type == MatchTargetType.invoice:
                candidate_invoices.pop(chosen.target_id, None)
            elif chosen.target_type == MatchTargetType.expense:
                candidate_expenses.pop(chosen.target_id, None)
            else:
                candidate_journals.pop(chosen.target_id, None)

            auto_matched += 1
            results.append(
                BankTransactionMatchSuggestionOut(
                    bank_transaction_id=txn.id,
                    outcome="auto_matched",
                    matched_link=link,
                    candidates=scored,
                )
            )
            continue

        if len(high_exact) >= 2 or any(
            c.suggested_kind == MatchKind.strong_candidate for c in scored
        ):
            ambiguous_cnt += 1
            await update_bank_transaction_match_state(
                session,
                organization_id=organization_id,
                bank_transaction_id=txn.id,
                match_status=BankTransactionMatchStatus.ambiguous,
                matched_amount=txn.matched_amount,
                matched_invoice_id=txn.matched_invoice_id,
                adjustment_journal_id=txn.adjustment_journal_id,
            )
            review = await create_review_item(
                session,
                organization_id=organization_id,
                entity_type="bank_transaction",
                entity_id=txn.id,
                kind="ambiguous_bank_match",
                summary=(
                    f"Ambiguous or weak-text match for bank {txn.direction} "
                    f"{txn.currency} {txn.amount:.2f} ('{txn.narration[:60]}')."
                ),
                evidence={
                    "candidate_count": len(scored),
                    "candidates": [c.model_dump(mode="json") for c in scored[:5]],
                },
                suggested_action=(
                    "Reviewer must select the intended invoice/journal or treat as bank-only entry."
                ),
            )
            results.append(
                BankTransactionMatchSuggestionOut(
                    bank_transaction_id=txn.id,
                    outcome="ambiguous_review_required",
                    candidates=scored,
                    review_item_id=review.id,
                )
            )
            continue

        partial_cands = [c for c in scored if c.suggested_kind == MatchKind.partial]
        if partial_cands:
            partial_cnt += 1
            review = await create_review_item(
                session,
                organization_id=organization_id,
                entity_type="bank_transaction",
                entity_id=txn.id,
                kind="partial_match_confirmation",
                summary=(
                    f"Partial settlement candidate for bank {txn.direction} "
                    f"{txn.currency} {txn.amount:.2f} ('{txn.narration[:60]}')."
                ),
                evidence={"candidates": [c.model_dump(mode="json") for c in partial_cands[:5]]},
                suggested_action="Confirm partial allocation against the referenced invoice.",
            )
            results.append(
                BankTransactionMatchSuggestionOut(
                    bank_transaction_id=txn.id,
                    outcome="partial_candidate_suggested",
                    candidates=partial_cands,
                    review_item_id=review.id,
                )
            )
            continue

        # Completely unmatched
        unmatched_cnt += 1
        review_id: UUID | None = None
        if txn.direction == "debit":
            threshold_eval = evaluate_unmatched_bank_debit_threshold(
                currency=txn.currency, unmatched_amount=txn.unmatched_amount
            )
            if threshold_eval.skipped_reason is not None:
                skipped_non_inr_threshold += 1
                if threshold_eval.skipped_reason not in run_warnings:
                    run_warnings.append(threshold_eval.skipped_reason)
            elif threshold_eval.exceeds_threshold:
                high_debit_reviews += 1
                review = await create_review_item(
                    session,
                    organization_id=organization_id,
                    entity_type="bank_transaction",
                    entity_id=txn.id,
                    kind="unmatched_debit",
                    summary=(
                        f"Unmatched bank debit of {txn.currency} {txn.amount:.2f} "
                        f"(>= {UNMATCHED_BANK_DEBIT_REVIEW_THRESHOLD:.2f}) "
                        "lacks matching invoice/expense."
                    ),
                    evidence={
                        "narration": txn.narration,
                        "amount": f"{txn.amount:.2f}",
                        "threshold": f"{UNMATCHED_BANK_DEBIT_REVIEW_THRESHOLD:.2f}",
                    },
                    suggested_action=(
                        "Upload missing vendor bill/receipt or approve a classified adjustment."
                    ),
                )
                review_id = review.id

        results.append(
            BankTransactionMatchSuggestionOut(
                bank_transaction_id=txn.id,
                outcome="unmatched",
                candidates=scored,
                review_item_id=review_id,
            )
        )

    return MatchRunResult(
        bank_account_id=bank_account_id,
        evaluated_count=len(eligible_txns),
        auto_matched_count=auto_matched,
        ambiguous_count=ambiguous_cnt,
        partial_suggested_count=partial_cnt,
        unmatched_count=unmatched_cnt,
        unmatched_high_value_debit_reviews=high_debit_reviews,
        unmatched_debit_threshold_currency="INR",
        skipped_non_inr_debit_threshold_count=skipped_non_inr_threshold,
        warnings=run_warnings,
        results=results,
    )


# ---------------------------------------------------------------------------
# Checkpoint 5: Bank-Only Transaction Adjustment Approval Workflow
# ---------------------------------------------------------------------------


async def suggest_bank_adjustment(
    session: AsyncSession, *, organization_id: UUID, bank_transaction_id: UUID
) -> BankAdjustmentSuggestionOut:
    txn = await get_bank_transaction(
        session, organization_id=organization_id, bank_transaction_id=bank_transaction_id
    )
    if txn is None:
        raise NotFoundError(f"Bank transaction {bank_transaction_id} was not found.")
    return suggest_bank_only_adjustment(
        bank_transaction_id=txn.id,
        narration=txn.narration,
        direction=txn.direction,
    )


async def propose_bank_adjustment_for_review(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_transaction_id: UUID,
    offset_account_id: UUID | None = None,
    memo: str | None = None,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> UUID:
    """Create a pending review item proposing a bank-only adjustment (never auto-posted)."""
    if actor_user_id is not None or actor_role is not None:
        await verify_active_actor_profile(
            session,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action="propose bank adjustments for review",
            require_staff=False,
        )
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    txn = await get_bank_transaction(
        session, organization_id=organization_id, bank_transaction_id=bank_transaction_id
    )
    if txn is None:
        raise NotFoundError(f"Bank transaction {bank_transaction_id} was not found.")
    if txn.is_reconciled:
        raise ConflictError("Bank transaction is already reconciled.")
    if txn.matched_amount > Decimal("0.00"):
        raise ConflictError("Bank transaction already has active matches or adjustment.")

    suggestion = suggest_bank_only_adjustment(
        bank_transaction_id=txn.id, narration=txn.narration, direction=txn.direction
    )
    target_acct_code = suggestion.suggested_account_code
    if offset_account_id is not None:
        acct = await get_account(
            session, organization_id=organization_id, account_id=offset_account_id
        )
        if acct is None or not acct.is_active:
            raise ConflictError("Offset account does not exist or is inactive.")
        target_acct_code = acct.code

    review = await create_review_item(
        session,
        organization_id=organization_id,
        entity_type="bank_transaction",
        entity_id=txn.id,
        kind="bank_only_adjustment",
        summary=(
            f"Proposed {txn.direction} adjustment of {txn.currency} {txn.amount:.2f} "
            f"to GL '{target_acct_code}' ('{txn.narration[:60]}')."
        ),
        evidence={
            "suggested_account_code": target_acct_code,
            "confidence": suggestion.confidence,
            "rationale": suggestion.rationale,
            "memo": memo,
        },
        suggested_action="Approve bank adjustment journal posting via human reviewer.",
    )
    if actor_user_id is not None or actor_role is not None:
        await record_audit_event(
            session,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            event_type="bank_adjustment.proposed",
            entity_type="bank_transaction",
            entity_id=txn.id,
            details={"review_item_id": str(review.id), "suggested_account_code": target_acct_code},
        )
    return review.id


async def approve_and_post_bank_adjustment(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_transaction_id: UUID,
    request: BankAdjustmentApproveRequest,
    actor_user_id: UUID,
    actor_role: str,
) -> BankAdjustmentApproveResult:
    """Human-approved posting of a bank txn strictly via Phase 3 Double-Entry engine."""
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="approve and post bank adjustments",
        require_staff=True,
    )

    await acquire_org_advisory_lock(
        session, namespace="reconciliation_match", organization_id=organization_id
    )
    await acquire_org_advisory_lock(
        session, namespace="journal_write", organization_id=organization_id
    )
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    txn = await get_bank_transaction(
        session,
        organization_id=organization_id,
        bank_transaction_id=bank_transaction_id,
        for_update=True,
    )
    if txn is None:
        raise NotFoundError(f"Bank transaction {bank_transaction_id} was not found.")
    if txn.is_reconciled:
        raise ConflictError("Cannot post adjustment on a locked reconciled transaction.")
    if (
        txn.adjustment_journal_id is not None
        or txn.match_status == BankTransactionMatchStatus.adjusted
    ):
        raise ConflictError("Bank adjustment journal has already been posted for this transaction.")
    if txn.matched_amount > Decimal("0.00"):
        raise ConflictError(
            "Unmatch existing invoice/journal links before posting a bank adjustment."
        )

    bank_acct = await get_bank_account(
        session, organization_id=organization_id, bank_account_id=txn.bank_account_id
    )
    assert bank_acct is not None

    if request.offset_account_id is not None:
        offset_acct = await get_account(
            session, organization_id=organization_id, account_id=request.offset_account_id
        )
    else:
        suggestion = suggest_bank_only_adjustment(
            bank_transaction_id=txn.id, narration=txn.narration, direction=txn.direction
        )
        offset_acct = await get_account_by_code(
            session, organization_id=organization_id, code=suggestion.suggested_account_code
        )
    if offset_acct is None or not offset_acct.is_active:
        raise ConflictError("Target offset GL account does not exist or is inactive.")
    if offset_acct.id == bank_acct.gl_account_id:
        raise BadRequestError("Offset GL account cannot be the same bank GL account.")
    if offset_acct.currency != txn.currency:
        raise BadRequestError("Offset GL account currency mismatch.")

    amt = quantize_money(txn.amount)
    memo_text = (
        request.memo.strip()
        if request.memo and request.memo.strip()
        else f"Bank adjustment: {txn.narration[:100]}"
    )

    if txn.direction == "debit":
        lines = [
            JournalLineInput(account_id=offset_acct.id, debit=amt, memo=memo_text),
            JournalLineInput(account_id=bank_acct.gl_account_id, credit=amt, memo=memo_text),
        ]
    else:
        lines = [
            JournalLineInput(account_id=bank_acct.gl_account_id, debit=amt, memo=memo_text),
            JournalLineInput(account_id=offset_acct.id, credit=amt, memo=memo_text),
        ]

    adj_id = uuid4()
    journal = await create_journal_entry(
        session,
        organization_id=organization_id,
        payload=JournalEntryCreate(
            entry_date=txn.transaction_date,
            period=txn.period,
            currency=txn.currency,
            source_type=JournalSourceType.bank_adjustment,
            source_id=txn.id,
            memo=memo_text,
            idempotency_key=f"bank-adjustment:{txn.id}:{adj_id}",
            lines=lines,
            auto_post=True,
        ),
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )

    link = await insert_match_link(
        session,
        organization_id=organization_id,
        bank_transaction_id=txn.id,
        target_type=MatchTargetType.journal_entry,
        target_id=journal.id,
        allocated_amount=amt,
        match_kind=MatchKind.bank_adjustment,
        confidence=1.0,
        match_reasons=[f"Approved bank-only adjustment to {offset_acct.code} {offset_acct.name}"],
        settlement_journal_id=journal.id,
        created_by=actor_user_id,
    )
    updated_txn = await update_bank_transaction_match_state(
        session,
        organization_id=organization_id,
        bank_transaction_id=txn.id,
        match_status=BankTransactionMatchStatus.adjusted,
        matched_amount=amt,
        matched_invoice_id=None,
        adjustment_journal_id=journal.id,
    )
    await resolve_pending_reviews_for_bank_transaction(
        session,
        organization_id=organization_id,
        bank_transaction_id=txn.id,
        decided_by=actor_user_id,
        resolution_notes=f"Approved bank adjustment journal {journal.entry_number}.",
    )
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="bank_adjustment.posted",
        entity_type="bank_transaction",
        entity_id=txn.id,
        details={
            "journal_id": str(journal.id),
            "entry_number": journal.entry_number,
            "offset_account_code": offset_acct.code,
            "notes": request.notes,
        },
    )
    return BankAdjustmentApproveResult(
        bank_transaction=updated_txn,
        journal_entry=journal,
        match_link=link,
    )


# ---------------------------------------------------------------------------
# Checkpoint 5: Reconciliation Sessions, Reporting & Completion Gate
# ---------------------------------------------------------------------------


async def create_reconciliation_session(
    session: AsyncSession,
    *,
    organization_id: UUID,
    payload: ReconciliationSessionCreate,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> ReconciliationSessionOut:
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="start bank reconciliation sessions",
        require_staff=True,
    )
    bank_acct = await get_bank_account(
        session, organization_id=organization_id, bank_account_id=payload.bank_account_id
    )
    if bank_acct is None:
        raise NotFoundError(f"Bank account {payload.bank_account_id} was not found.")
    period_obj = await get_financial_period_by_code(
        session, organization_id=organization_id, period_code=payload.period
    )
    if period_obj is None:
        raise NotFoundError(
            f"Financial period '{payload.period}' must exist before starting reconciliation."
        )
    default_start, default_end = default_month_bounds(payload.period)
    p_start = payload.period_start or default_start
    p_end = payload.period_end or default_end
    if p_start > p_end:
        raise BadRequestError("period_start must be <= period_end.")

    stmt_open = (
        quantize_money(payload.statement_opening_balance)
        if payload.statement_opening_balance is not None
        else bank_acct.opening_balance
    )
    stmt_close = quantize_money(payload.statement_closing_balance)
    book_close = await get_posted_account_balance(
        session,
        organization_id=organization_id,
        account_id=bank_acct.gl_account_id,
        currency=bank_acct.currency,
        as_of_date=p_end,
    )
    diff = quantize_money(stmt_close - book_close)

    sess = await create_reconciliation_session_row(
        session,
        organization_id=organization_id,
        bank_account_id=bank_acct.id,
        period=payload.period,
        period_id=period_obj.id,
        statement_id=payload.statement_id,
        period_start=p_start,
        period_end=p_end,
        currency=bank_acct.currency,
        statement_opening_balance=stmt_open,
        statement_closing_balance=stmt_close,
        book_closing_balance=book_close,
        reconciled_book_balance=book_close,
        difference_amount=diff,
        status=ReconciliationSessionStatus.in_progress,
        summary_snapshot={},
        created_by=actor_user_id,
    )
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="reconciliation.started",
        entity_type="reconciliation_session",
        entity_id=sess.id,
        details={"period": sess.period, "bank_account_id": str(sess.bank_account_id)},
    )
    return sess


async def compute_reconciliation_report(
    session: AsyncSession, *, organization_id: UUID, session_id: UUID
) -> ReconciliationReportOut:
    sess = await get_reconciliation_session(
        session, organization_id=organization_id, session_id=session_id
    )
    if sess is None:
        raise NotFoundError(f"Reconciliation session {session_id} was not found.")
    bank_acct = await get_bank_account(
        session, organization_id=organization_id, bank_account_id=sess.bank_account_id
    )
    assert bank_acct is not None

    period_obj = await get_financial_period_by_code(
        session, organization_id=organization_id, period_code=sess.period
    )
    summary = await summarize_bank_transactions_for_window(
        session,
        organization_id=organization_id,
        bank_account_id=sess.bank_account_id,
        period_start=sess.period_start,
        period_end=sess.period_end,
    )
    counts = summary["counts"]
    matched_count = counts[BankTransactionMatchStatus.matched.value]
    adjusted_count = counts[BankTransactionMatchStatus.adjusted.value]
    ambiguous_count = counts[BankTransactionMatchStatus.ambiguous.value]
    partial_count = counts[BankTransactionMatchStatus.partially_matched.value]
    unmatched_count = (
        counts[BankTransactionMatchStatus.unmatched.value]
        + counts[BankTransactionMatchStatus.suspicious.value]
    )
    matched_stmt_total = summary["matched_statement_total"]
    unmatched_stmt_total = summary["unmatched_statement_total"]

    open_exception_txns = await list_bank_transactions_keyset(
        session,
        organization_id=organization_id,
        bank_account_id=sess.bank_account_id,
        date_from=sess.period_start,
        date_to=sess.period_end,
        match_statuses=(
            BankTransactionMatchStatus.unmatched,
            BankTransactionMatchStatus.suspicious,
            BankTransactionMatchStatus.partially_matched,
            BankTransactionMatchStatus.ambiguous,
        ),
    )
    ambiguous_txns = [
        t for t in open_exception_txns if t.match_status == BankTransactionMatchStatus.ambiguous
    ]
    partial_txns = [
        t
        for t in open_exception_txns
        if t.match_status == BankTransactionMatchStatus.partially_matched
    ]
    unmatched_txns = [
        t
        for t in open_exception_txns
        if t.match_status
        in (BankTransactionMatchStatus.unmatched, BankTransactionMatchStatus.suspicious)
    ]

    prior_book = await get_posted_account_balance(
        session,
        organization_id=organization_id,
        account_id=bank_acct.gl_account_id,
        currency=bank_acct.currency,
        as_of_date=sess.period_start - timedelta(days=1),
    )
    book_close = await get_posted_account_balance(
        session,
        organization_id=organization_id,
        account_id=bank_acct.gl_account_id,
        currency=bank_acct.currency,
        as_of_date=sess.period_end,
    )
    opening_variance = quantize_money(sess.statement_opening_balance - prior_book)
    raw_diff = quantize_money(sess.statement_closing_balance - book_close)
    unlinked_gl_cnt, unlinked_gl_net = await fetch_unlinked_bank_gl_entries(
        session,
        organization_id=organization_id,
        gl_account_id=bank_acct.gl_account_id,
        currency=bank_acct.currency,
        period_start=sess.period_start,
        period_end=sess.period_end,
    )
    unexplained_diff = quantize_money(raw_diff + unlinked_gl_net - opening_variance)
    pending_reviews = await count_pending_bank_reviews(
        session,
        organization_id=organization_id,
        session_id=sess.id,
        bank_account_id=sess.bank_account_id,
        period_start=sess.period_start,
        period_end=sess.period_end,
    )

    blocking_reasons: list[str] = []
    if period_obj is not None and period_obj.status == FinancialPeriodStatus.closed:
        blocking_reasons.append(f"Financial period '{sess.period}' is closed.")
    if unmatched_count > 0:
        blocking_reasons.append(
            f"{unmatched_count} unmatched/suspicious bank transaction(s) remain."
        )
    if partial_count > 0:
        blocking_reasons.append(f"{partial_count} partially matched bank transaction(s) remain.")
    if ambiguous_count > 0:
        blocking_reasons.append(f"{ambiguous_count} ambiguous bank match(es) require decision.")
    if pending_reviews > 0:
        blocking_reasons.append(f"{pending_reviews} pending bookkeeping review item(s) remain.")
    if unexplained_diff != Decimal("0.00"):
        blocking_reasons.append(
            "Unexplained statement vs book closing balance difference of "
            f"{sess.currency} {unexplained_diff:.2f}."
        )

    # Refresh live computed figures cleanly on the returned session view
    refreshed_sess = sess.model_copy(
        update={
            "book_closing_balance": book_close,
            "reconciled_book_balance": quantize_money(book_close - unlinked_gl_net),
            "difference_amount": raw_diff,
        }
    )

    return ReconciliationReportOut(
        session=refreshed_sess,
        total_statement_transactions=summary["total"],
        matched_count=matched_count,
        adjusted_count=adjusted_count,
        ambiguous_count=ambiguous_count,
        partially_matched_count=partial_count,
        unmatched_count=unmatched_count,
        pending_review_count=pending_reviews,
        matched_statement_total=matched_stmt_total,
        unmatched_statement_total=unmatched_stmt_total,
        unmatched_book_gl_entries_count=unlinked_gl_cnt,
        unmatched_book_gl_net_amount=unlinked_gl_net,
        unexplained_difference=unexplained_diff,
        ready_to_complete=len(blocking_reasons) == 0,
        blocking_reasons=blocking_reasons,
        unmatched_transactions=unmatched_txns + partial_txns,
        ambiguous_transactions=ambiguous_txns,
    )


async def complete_reconciliation(
    session: AsyncSession,
    *,
    organization_id: UUID,
    session_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> ReconciliationSessionOut:
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="complete reconciliation sessions",
        require_staff=True,
    )

    # Serialize completion with any concurrent statement imports or matching for this org
    await acquire_org_advisory_lock(
        session, namespace="bank_statement_import", organization_id=organization_id
    )
    await acquire_org_advisory_lock(
        session, namespace="reconciliation_match", organization_id=organization_id
    )
    sess = await get_reconciliation_session(
        session, organization_id=organization_id, session_id=session_id, for_update=True
    )
    if sess is None:
        raise NotFoundError(f"Reconciliation session {session_id} was not found.")
    if sess.status == ReconciliationSessionStatus.completed:
        return sess

    report = await compute_reconciliation_report(
        session, organization_id=organization_id, session_id=session_id
    )
    if not report.ready_to_complete:
        raise ConflictError(
            "Cannot complete reconciliation session: " + " | ".join(report.blocking_reasons)
        )

    snapshot = {
        "total_statement_transactions": report.total_statement_transactions,
        "matched_count": report.matched_count,
        "adjusted_count": report.adjusted_count,
        "unmatched_book_gl_entries_count": report.unmatched_book_gl_entries_count,
        "unmatched_book_gl_net_amount": str(report.unmatched_book_gl_net_amount),
        "unexplained_difference": str(report.unexplained_difference),
    }
    return await complete_reconciliation_session_row(
        session,
        organization_id=organization_id,
        session_id=session_id,
        bank_account_id=sess.bank_account_id,
        period_start=sess.period_start,
        period_end=sess.period_end,
        book_closing_balance=report.session.book_closing_balance,
        reconciled_book_balance=report.session.reconciled_book_balance,
        difference_amount=report.session.difference_amount,
        summary_snapshot=snapshot,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )


async def reopen_reconciliation(
    session: AsyncSession,
    *,
    organization_id: UUID,
    session_id: UUID,
    request: ReconciliationSessionReopenRequest,
    actor_user_id: UUID,
    actor_role: str,
) -> ReconciliationSessionOut:
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="reopen completed reconciliation sessions",
        require_staff=True,
    )
    sess = await get_reconciliation_session(
        session, organization_id=organization_id, session_id=session_id
    )
    if sess is None:
        raise NotFoundError(f"Reconciliation session {session_id} was not found.")
    return await reopen_reconciliation_session_row(
        session,
        organization_id=organization_id,
        session_id=session_id,
        bank_account_id=sess.bank_account_id,
        reason=request.reason,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )
