"""Pure deterministic readiness and policy rules for Bookkeeping Phase 5 monthly close."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from backend.schemas.accounting import (
    AccountingInvoiceOut,
    AccountingInvoiceWorkflowStatus,
    ExpenseClassification,
    ExpenseOut,
    ExpenseWorkflowStatus,
    PeriodStatus,
    TrialBalanceOut,
)
from backend.schemas.bookkeeping import (
    BookkeepingDocType,
    DocumentExtractionOut,
    ExtractedBankStatementPayload,
    ExtractedInvoicePayload,
    ExtractedReceiptPayload,
)
from backend.schemas.bookkeeping_workflow import (
    MonthlyCloseDocumentDisposition,
    MonthlyCloseDocumentOutcome,
    MonthlyCloseOutcomeStatus,
    MonthlyClosePostingOutcome,
    PostingDecisionStatus,
)
from backend.schemas.reconciliation import (
    BankAccountOut,
    MatchRunResult,
    ReconciliationReportOut,
    ReconciliationSessionOut,
    ReconciliationSessionStatus,
)
from backend.schemas.shared.enums import Role


@dataclass(frozen=True)
class PostingEligibilityDecision:
    """Deterministic decision whether an invoice or expense can be posted to GL."""

    eligible: bool
    status: PostingDecisionStatus
    reasons: list[str]


@dataclass(frozen=True)
class BankAccountCloseEvidence:
    """Deterministic per-bank-account reconciliation status for one period."""

    bank_account_id: UUID
    account_name: str
    currency: str
    has_period_gl_activity: bool
    period_transaction_count: int
    unreconciled_or_exception_txn_count: int
    sessions: list[ReconciliationSessionOut] = field(default_factory=list)
    reports: list[ReconciliationReportOut] = field(default_factory=list)


@dataclass(frozen=True)
class AuthoritativeSessionDecision:
    """Deterministic resolution across one or more reconciliation sessions for one period."""

    authoritative_session: ReconciliationSessionOut | None
    active_sessions: list[ReconciliationSessionOut] = field(default_factory=list)
    ignored_sessions: list[ReconciliationSessionOut] = field(default_factory=list)
    ambiguous_chronology: bool = False
    needs_review: bool = False
    blocking_reasons: list[str] = field(default_factory=list)


def _session_lifecycle_state(sess: ReconciliationSessionOut) -> str:
    """Inspect optional snapshot lifecycle markers without altering frozen DB enums."""
    snap = sess.summary_snapshot or {}
    lifecycle = str(snap.get("lifecycle_status") or "").strip().lower()
    if lifecycle in {"cancelled", "superseded"}:
        return lifecycle
    if snap.get("cancelled") is True:
        return "cancelled"
    if snap.get("superseded") is True or snap.get("superseded_by_session_id") is not None:
        return "superseded"
    return "active"


def resolve_authoritative_reconciliation_session(
    sessions: list[ReconciliationSessionOut],
    *,
    account_name: str,
    target_period: str,
) -> AuthoritativeSessionDecision:
    """Resolve authoritative reconciliation session cleanly across multi-session histories.

    Policy & anti-masking rules:
    1. Explicitly cancelled or superseded sessions (via `summary_snapshot` lifecycle markers)
       are ignored as non-authoritative unless NO active sessions exist, in which case close
       is blocked because no active completed session governs the period.
    2. Across remaining active sessions (`draft`, `in_progress`, `awaiting_review`,
       `completed`, `reopened`), chronological order is `(created_at, updated_at)`. If any two
       active sessions share identical `(created_at, updated_at)` timestamps, chronology is
       ambiguous and close FAILS CLOSED with `needs_review=True`.
    3. The chronologically latest active session is authoritative: an older `completed`
       session NEVER masks a newer `draft`, `in_progress`, `awaiting_review`, or `reopened`
       session.
    4. Conflicting concurrent active states (e.g., an earlier active un-superseded session in
       `in_progress`/`reopened` alongside a later `completed` session) fail closed with
       `needs_review=True`.
    5. Multiple cleanly `completed` active sessions resolve to the chronologically latest
       `completed` session.
    """
    active_sessions: list[ReconciliationSessionOut] = []
    ignored_sessions: list[ReconciliationSessionOut] = []
    for sess in sessions:
        if _session_lifecycle_state(sess) in {"cancelled", "superseded"}:
            ignored_sessions.append(sess)
        else:
            active_sessions.append(sess)

    if not active_sessions:
        if ignored_sessions:
            ignored_desc = ", ".join(_session_lifecycle_state(s) for s in ignored_sessions)
            return AuthoritativeSessionDecision(
                authoritative_session=None,
                active_sessions=[],
                ignored_sessions=ignored_sessions,
                blocking_reasons=[
                    f"Bank account '{account_name}' has only non-active ({ignored_desc}) "
                    f"reconciliation session(s) for '{target_period}'; an active completed "
                    "session is required."
                ],
            )
        return AuthoritativeSessionDecision(
            authoritative_session=None,
            active_sessions=[],
            ignored_sessions=[],
            blocking_reasons=[
                f"Bank account '{account_name}' has activity in '{target_period}' without a "
                "completed reconciliation session (or imported statement)."
            ],
        )

    if len(active_sessions) > 1:
        seen_timestamps: set[tuple[Any, Any]] = set()
        for sess in active_sessions:
            ts_key = (sess.created_at, sess.updated_at)
            if ts_key in seen_timestamps:
                return AuthoritativeSessionDecision(
                    authoritative_session=None,
                    active_sessions=active_sessions,
                    ignored_sessions=ignored_sessions,
                    ambiguous_chronology=True,
                    needs_review=True,
                    blocking_reasons=[
                        f"Bank account '{account_name}' has multiple active reconciliation "
                        f"sessions in '{target_period}' with identical timestamps; human "
                        "review is required to resolve authoritative session chronology."
                    ],
                )
            seen_timestamps.add(ts_key)

    ordered = sorted(
        active_sessions,
        key=lambda s: (s.created_at, s.updated_at, str(s.id)),
    )
    latest = ordered[-1]

    if latest.status != ReconciliationSessionStatus.completed:
        return AuthoritativeSessionDecision(
            authoritative_session=latest,
            active_sessions=ordered,
            ignored_sessions=ignored_sessions,
            needs_review=latest.status == ReconciliationSessionStatus.awaiting_review,
            blocking_reasons=[
                f"Bank account '{account_name}' latest reconciliation session {latest.id} for "
                f"'{target_period}' is '{latest.status.value}', expected 'completed'."
            ],
        )

    earlier_open = [s for s in ordered[:-1] if s.status != ReconciliationSessionStatus.completed]
    if earlier_open:
        earlier_desc = ", ".join(f"{s.id} ({s.status.value})" for s in earlier_open)
        return AuthoritativeSessionDecision(
            authoritative_session=latest,
            active_sessions=ordered,
            ignored_sessions=ignored_sessions,
            needs_review=True,
            blocking_reasons=[
                f"Bank account '{account_name}' has unresolved earlier active session(s) "
                f"[{earlier_desc}] alongside completed session {latest.id} in "
                f"'{target_period}'; human review/supersession is required."
            ],
        )

    return AuthoritativeSessionDecision(
        authoritative_session=latest,
        active_sessions=ordered,
        ignored_sessions=ignored_sessions,
    )


def _is_staff_actor(actor_user_id: UUID | None, actor_role: str | None) -> bool:
    return actor_user_id is not None and actor_role in (Role.reviewer.value, Role.admin.value)


def _derive_ym(d: Any) -> str | None:
    if hasattr(d, "year") and hasattr(d, "month"):
        return f"{d.year:04d}-{d.month:02d}"
    return None


def extract_extraction_period_hint(extraction: DocumentExtractionOut) -> str | None:
    """Safely extract an unambiguous YYYY-MM accounting period implied by an extraction."""
    payload = extraction.extracted_payload or {}
    try:
        if extraction.doc_type in (
            BookkeepingDocType.sales_invoice,
            BookkeepingDocType.purchase_invoice,
        ):
            inv = ExtractedInvoicePayload.model_validate(payload)
            return inv.period or _derive_ym(inv.invoice_date)
        if extraction.doc_type == BookkeepingDocType.expense_receipt:
            rec = ExtractedReceiptPayload.model_validate(payload)
            return rec.period or _derive_ym(rec.receipt_date)
        if extraction.doc_type == BookkeepingDocType.bank_statement:
            stmt = ExtractedBankStatementPayload.model_validate(payload)
            txn_periods = {ym for r in stmt.transactions if (ym := _derive_ym(r.date)) is not None}
            if len(txn_periods) == 1:
                return next(iter(txn_periods))
            if txn_periods:
                return None
            start_ym = _derive_ym(stmt.statement_period_start)
            end_ym = _derive_ym(stmt.statement_period_end)
            if start_ym and end_ym and start_ym != end_ym:
                return None
            return start_ym or end_ym
    except Exception:
        return None
    return None


def is_future_period_hint(period_hint: str | None, *, target_period: str) -> bool:
    """Return True only when an unambiguous period hint falls strictly after target_period."""
    return period_hint is not None and period_hint > target_period


def is_out_of_period_hint(period_hint: str | None, *, target_period: str) -> bool:
    """Return True when an unambiguous period hint differs from target_period (past or future)."""
    return period_hint is not None and period_hint != target_period


def is_extraction_out_of_period(
    extraction: DocumentExtractionOut, *, target_period: str
) -> tuple[bool, str | None]:
    """Return `(True, period_label)` when an extraction belongs strictly outside `target_period`.

    Handles single-period documents (`!= target_period` for both prior and future periods) as
    well as multi-month bank statements whose transaction/statement span excludes `target_period`.
    """
    payload = extraction.extracted_payload or {}
    if extraction.doc_type == BookkeepingDocType.bank_statement:
        try:
            stmt = ExtractedBankStatementPayload.model_validate(payload)
        except Exception:
            return False, None
        txn_periods = {ym for r in stmt.transactions if (ym := _derive_ym(r.date)) is not None}
        if txn_periods:
            if target_period in txn_periods:
                return False, None
            min_p, max_p = min(txn_periods), max(txn_periods)
            if max_p < target_period or min_p > target_period:
                label = min_p if min_p == max_p else f"{min_p}..{max_p}"
                return True, label
            return False, None
        start_ym = _derive_ym(stmt.statement_period_start)
        end_ym = _derive_ym(stmt.statement_period_end)
        if start_ym and end_ym:
            if not (start_ym <= target_period <= end_ym):
                label = start_ym if start_ym == end_ym else f"{start_ym}..{end_ym}"
                return True, label
            return False, None
        single = start_ym or end_ym
        if is_out_of_period_hint(single, target_period=target_period):
            return True, single
        return False, None

    hint = extract_extraction_period_hint(extraction)
    if is_out_of_period_hint(hint, target_period=target_period):
        return True, hint
    return False, None


def evaluate_invoice_posting_eligibility(
    invoice: AccountingInvoiceOut,
    *,
    pending_review_count: int,
    period_closed: bool,
    auto_post_eligible: bool,
    actor_user_id: UUID | None,
    actor_role: str | None,
) -> PostingEligibilityDecision:
    """Enforce human approval and accounting readiness before posting an invoice."""
    if invoice.posted_journal_id is not None or invoice.workflow_status in (
        AccountingInvoiceWorkflowStatus.posted,
        AccountingInvoiceWorkflowStatus.partially_paid,
        AccountingInvoiceWorkflowStatus.paid,
    ):
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.already_posted,
            reasons=["Invoice is already posted to the general ledger."],
        )

    if invoice.workflow_status == AccountingInvoiceWorkflowStatus.voided:
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.skipped_ineligible,
            reasons=["Voided invoices cannot be posted."],
        )

    approval_reasons: list[str] = []
    if invoice.workflow_status != AccountingInvoiceWorkflowStatus.approved:
        approval_reasons.append(
            f"Invoice workflow_status is '{invoice.workflow_status.value}'; "
            "explicit human 'approved' status is required before GL posting."
        )
    if invoice.reviewed_by is None:
        approval_reasons.append("Invoice lacks reviewer sign-off (reviewed_by is required).")
    if pending_review_count > 0:
        approval_reasons.append(
            f"Invoice has {pending_review_count} pending bookkeeping review item(s)."
        )
    if invoice.validation_status == "needs_review":
        approval_reasons.append("Invoice deterministic validation status is 'needs_review'.")
    if approval_reasons:
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.skipped_requires_approval,
            reasons=approval_reasons,
        )

    ineligible_reasons: list[str] = []
    if invoice.validation_status != "valid":
        ineligible_reasons.append(
            f"Invoice validation_status is '{invoice.validation_status}' (must be 'valid')."
        )
    if "SUSPECTED_DUPLICATE_INVOICE_NUMBER" in invoice.validation_issues:
        ineligible_reasons.append("Invoice carries suspected duplicate validation issue.")
    if period_closed:
        ineligible_reasons.append(f"Financial period '{invoice.period}' is closed.")
    if ineligible_reasons:
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.skipped_ineligible,
            reasons=ineligible_reasons,
        )

    if not auto_post_eligible:
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.skipped_not_requested,
            reasons=[
                f"Approved invoice '{invoice.invoice_number}' is ready to post "
                "(auto_post_eligible=False)."
            ],
        )

    if not _is_staff_actor(actor_user_id, actor_role):
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.skipped_insufficient_role,
            reasons=["Reviewer or admin actor credentials are required to post journals."],
        )

    return PostingEligibilityDecision(
        eligible=True,
        status=PostingDecisionStatus.posted,
        reasons=["Approved, validated, and ready for GL posting."],
    )


def evaluate_expense_posting_eligibility(
    expense: ExpenseOut,
    *,
    pending_review_count: int,
    period_closed: bool,
    auto_post_eligible: bool,
    actor_user_id: UUID | None,
    actor_role: str | None,
) -> PostingEligibilityDecision:
    """Enforce human approval and business classification before posting an expense."""
    if (
        expense.posted_journal_id is not None
        or expense.workflow_status == ExpenseWorkflowStatus.posted
    ):
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.already_posted,
            reasons=["Expense is already posted to the general ledger."],
        )

    if expense.workflow_status == ExpenseWorkflowStatus.rejected:
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.skipped_ineligible,
            reasons=["Rejected expenses cannot be posted."],
        )

    if expense.expense_classification == ExpenseClassification.personal:
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.skipped_ineligible,
            reasons=["Personal or non-business expenses are excluded from GL posting."],
        )

    approval_reasons: list[str] = []
    if expense.expense_classification == ExpenseClassification.ambiguous:
        approval_reasons.append("Ambiguous expense classification requires human resolution.")
    if expense.workflow_status != ExpenseWorkflowStatus.approved:
        approval_reasons.append(
            f"Expense workflow_status is '{expense.workflow_status.value}'; "
            "explicit human 'approved' status is required before GL posting."
        )
    if pending_review_count > 0:
        approval_reasons.append(
            f"Expense has {pending_review_count} pending bookkeeping review item(s)."
        )
    if approval_reasons:
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.skipped_requires_approval,
            reasons=approval_reasons,
        )

    if not expense.is_business_expense:
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.skipped_ineligible,
            reasons=["Personal or non-business expenses are excluded from GL posting."],
        )

    if period_closed:
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.skipped_ineligible,
            reasons=[f"Financial period '{expense.period}' is closed."],
        )

    if not auto_post_eligible:
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.skipped_not_requested,
            reasons=[
                f"Approved expense '{expense.vendor_name}' is ready to post "
                "(auto_post_eligible=False)."
            ],
        )

    if not _is_staff_actor(actor_user_id, actor_role):
        return PostingEligibilityDecision(
            eligible=False,
            status=PostingDecisionStatus.skipped_insufficient_role,
            reasons=["Reviewer or admin actor credentials are required to post journals."],
        )

    return PostingEligibilityDecision(
        eligible=True,
        status=PostingDecisionStatus.posted,
        reasons=["Approved business expense is ready for GL posting."],
    )


def select_target_bank_account_id(
    *,
    requested_bank_account_id: UUID | None,
    active_bank_accounts: list[BankAccountOut],
    last4_hint: str | None,
) -> UUID | None:
    """Resolve an unambiguous active bank account ID for a statement extraction."""
    if requested_bank_account_id is not None:
        return requested_bank_account_id

    if last4_hint:
        matched = [
            acct.id
            for acct in active_bank_accounts
            if acct.account_number_last4 is not None and acct.account_number_last4 == last4_hint
        ]
        if len(matched) == 1:
            return matched[0]
        return None

    if len(active_bank_accounts) == 1:
        return active_bank_accounts[0].id
    return None


def _collect_blocking_reasons(
    *,
    target_period: str,
    document_outcomes: list[MonthlyCloseDocumentOutcome],
    posting_outcomes: list[MonthlyClosePostingOutcome],
    match_results: list[MatchRunResult],
    bank_account_evidences: list[BankAccountCloseEvidence],
    period_status: PeriodStatus,
    trial_balances_by_currency: dict[str, TrialBalanceOut],
    pending_period_review_count: int,
    failed_documents_count: int,
    failed_extractions_count: int,
    uploaded_or_processing_documents_count: int,
    unposted_journals_count: int,
    operational_errors: list[str],
) -> list[str]:
    reasons: list[str] = list(operational_errors)

    if not period_status.has_period_record:
        reasons.append(f"Financial period '{target_period}' record does not exist.")

    for doc in document_outcomes:
        if doc.disposition in (
            MonthlyCloseDocumentDisposition.extraction_failed,
            MonthlyCloseDocumentDisposition.error,
        ):
            reasons.append(doc.error_message or f"Document {doc.document_id} failed processing.")
        elif doc.disposition in (
            MonthlyCloseDocumentDisposition.needs_review,
            MonthlyCloseDocumentDisposition.duplicate_flagged,
            MonthlyCloseDocumentDisposition.missing_information,
            MonthlyCloseDocumentDisposition.in_progress,
        ):
            detail = "; ".join(doc.reasons) if doc.reasons else doc.disposition.value
            reasons.append(f"Document {doc.document_id}: {detail}")

    unrecovered_failed = max(failed_documents_count, failed_extractions_count)
    if unrecovered_failed > 0 and not any(
        doc.disposition
        in (
            MonthlyCloseDocumentDisposition.extraction_failed,
            MonthlyCloseDocumentDisposition.error,
        )
        for doc in document_outcomes
    ):
        reasons.append(
            f"{unrecovered_failed} failed document or extraction record(s) remain unresolved."
        )

    if uploaded_or_processing_documents_count > 0:
        reasons.append(
            f"{uploaded_or_processing_documents_count} uploaded/processing document(s) "
            "have not completed extraction."
        )

    for post in posting_outcomes:
        if post.status == PostingDecisionStatus.failed:
            reasons.append(
                post.error_message or f"Failed posting {post.entity_type} {post.reference_label}."
            )
        elif post.status in (
            PostingDecisionStatus.skipped_requires_approval,
            PostingDecisionStatus.skipped_not_requested,
            PostingDecisionStatus.skipped_insufficient_role,
            PostingDecisionStatus.skipped_ineligible,
        ):
            if post.status == PostingDecisionStatus.skipped_ineligible and (
                "Rejected expenses cannot be posted." in post.reasons
                or "Personal or non-business expenses are excluded from GL posting." in post.reasons
                or "Voided invoices cannot be posted." in post.reasons
            ):
                continue
            detail = "; ".join(post.reasons) if post.reasons else post.status.value
            reasons.append(f"{post.entity_type} '{post.reference_label}': {detail}")

    if unposted_journals_count > 0:
        reasons.append(
            f"{unposted_journals_count} unposted journal entry(ies) remain in period "
            f"'{target_period}'."
        )

    for curr, tb in sorted(trial_balances_by_currency.items()):
        if not tb.is_balanced:
            reasons.append(f"Trial balance for {curr} is out of balance by {tb.imbalance_amount}.")

    if pending_period_review_count > 0:
        reasons.append(
            f"{pending_period_review_count} bookkeeping review item(s) remain pending for "
            f"period '{target_period}'."
        )

    for mr in match_results:
        if mr.ambiguous_count > 0:
            reasons.append(
                f"Bank account {mr.bank_account_id} has "
                f"{mr.ambiguous_count} ambiguous bank match(es)."
            )
        if mr.partial_suggested_count > 0:
            reasons.append(
                f"Bank account {mr.bank_account_id} has {mr.partial_suggested_count} "
                "partial match suggestion(s) awaiting review."
            )
        if mr.unmatched_count > 0:
            reasons.append(
                f"Bank account {mr.bank_account_id} has "
                f"{mr.unmatched_count} unmatched bank transaction(s)."
            )

    for ev in bank_account_evidences:
        has_period_scope = (
            ev.has_period_gl_activity
            or ev.period_transaction_count > 0
            or bool(ev.sessions)
            or ev.unreconciled_or_exception_txn_count > 0
        )
        if not has_period_scope:
            continue
        if ev.unreconciled_or_exception_txn_count > 0:
            reasons.append(
                f"Bank account '{ev.account_name}' has {ev.unreconciled_or_exception_txn_count} "
                f"unreconciled/exception transaction(s) in '{target_period}'."
            )
        sess_decision = resolve_authoritative_reconciliation_session(
            ev.sessions,
            account_name=ev.account_name,
            target_period=target_period,
        )
        reasons.extend(sess_decision.blocking_reasons)
        has_resolved_auth = (
            sess_decision.authoritative_session is not None and not sess_decision.blocking_reasons
        )
        report_target_ids = (
            {sess_decision.authoritative_session.id}
            if has_resolved_auth and sess_decision.authoritative_session is not None
            else {s.id for s in sess_decision.active_sessions}
        )
        for report in ev.reports:
            if report.session.id not in report_target_ids:
                continue
            if not report.ready_to_complete:
                reasons.extend(report.blocking_reasons)

    return list(dict.fromkeys(reasons))


def evaluate_monthly_close_outcome(
    *,
    target_period: str,
    document_outcomes: list[MonthlyCloseDocumentOutcome],
    posting_outcomes: list[MonthlyClosePostingOutcome],
    match_results: list[MatchRunResult],
    bank_account_evidences: list[BankAccountCloseEvidence],
    period_status: PeriodStatus,
    trial_balances_by_currency: dict[str, TrialBalanceOut],
    pending_period_review_count: int,
    failed_documents_count: int,
    failed_extractions_count: int,
    uploaded_or_processing_documents_count: int,
    unposted_journals_count: int,
    operational_errors: list[str],
) -> tuple[MonthlyCloseOutcomeStatus, bool, list[str]]:
    """Classify the deterministic monthly-close outcome and period-close readiness."""
    blocking_reasons = _collect_blocking_reasons(
        target_period=target_period,
        document_outcomes=document_outcomes,
        posting_outcomes=posting_outcomes,
        match_results=match_results,
        bank_account_evidences=bank_account_evidences,
        period_status=period_status,
        trial_balances_by_currency=trial_balances_by_currency,
        pending_period_review_count=pending_period_review_count,
        failed_documents_count=failed_documents_count,
        failed_extractions_count=failed_extractions_count,
        uploaded_or_processing_documents_count=uploaded_or_processing_documents_count,
        unposted_journals_count=unposted_journals_count,
        operational_errors=operational_errors,
    )

    has_hard_failure = (
        bool(operational_errors)
        or failed_documents_count > 0
        or failed_extractions_count > 0
        or any(not tb.is_balanced for tb in trial_balances_by_currency.values())
        or any(
            doc.disposition
            in (
                MonthlyCloseDocumentDisposition.extraction_failed,
                MonthlyCloseDocumentDisposition.error,
            )
            for doc in document_outcomes
        )
        or any(post.status == PostingDecisionStatus.failed for post in posting_outcomes)
    )
    if has_hard_failure:
        return MonthlyCloseOutcomeStatus.failed, False, blocking_reasons

    session_decisions = [
        resolve_authoritative_reconciliation_session(
            ev.sessions,
            account_name=ev.account_name,
            target_period=target_period,
        )
        for ev in bank_account_evidences
        if (
            ev.has_period_gl_activity
            or ev.period_transaction_count > 0
            or bool(ev.sessions)
            or ev.unreconciled_or_exception_txn_count > 0
        )
    ]
    active_report_ids = {
        dec.authoritative_session.id
        if dec.authoritative_session is not None and not dec.blocking_reasons
        else s.id
        for dec in session_decisions
        for s in (
            [dec.authoritative_session]
            if dec.authoritative_session is not None and not dec.blocking_reasons
            else dec.active_sessions
        )
    }

    has_review_pending = (
        pending_period_review_count > 0
        or any(
            doc.disposition
            in (
                MonthlyCloseDocumentDisposition.needs_review,
                MonthlyCloseDocumentDisposition.duplicate_flagged,
                MonthlyCloseDocumentDisposition.missing_information,
                MonthlyCloseDocumentDisposition.in_progress,
            )
            for doc in document_outcomes
        )
        or any(
            post.status == PostingDecisionStatus.skipped_requires_approval
            for post in posting_outcomes
        )
        or any(
            mr.ambiguous_count > 0 or mr.unmatched_high_value_debit_reviews > 0
            for mr in match_results
        )
        or any(dec.needs_review for dec in session_decisions)
        or any(
            rep.pending_review_count > 0
            for ev in bank_account_evidences
            for rep in ev.reports
            if rep.session.id in active_report_ids
        )
    )
    if has_review_pending:
        return MonthlyCloseOutcomeStatus.needs_review, False, blocking_reasons

    if blocking_reasons:
        return MonthlyCloseOutcomeStatus.blocked, False, blocking_reasons

    return MonthlyCloseOutcomeStatus.ready_to_close, True, []
