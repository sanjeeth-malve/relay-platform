"""Repositories for Double-Entry Journals, General Ledger, Trial Balance, Invoices & Expenses.

Lock Order: always acquire org advisory locks (`2a: journal_write` -> `2b: review_items`)
before locking any `journal_entries`, `financial_periods`, `accounting_invoices`,
`accounting_expenses`, or `accounting_parties` rows (`FOR UPDATE` / `FOR SHARE`).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import BadRequestError, ConflictError, NotFoundError
from backend.db.bookkeeping.masters import (
    create_review_item,
    find_financial_period_for_date,
    get_financial_period_by_code,
    get_party,
    record_audit_event,
    require_staff_role,
)
from backend.db.bookkeeping.tables import (
    accounting_expenses_table,
    accounting_invoices_table,
    accounting_parties_table,
    accounts_table,
    acquire_org_advisory_lock,
    as_decimal,
    bank_accounts_table,
    bank_match_links_table,
    bank_transactions_table,
    bookkeeping_review_items_table,
    ensure_active_client_exists,
    ensure_utc,
    extract_pg_constraint_name,
    journal_entries_table,
    ledger_entries_table,
    utcnow,
)
from backend.db.document_extractions import document_extractions_table
from backend.db.documents import documents_table
from backend.rules.bookkeeping.accounting_rules import (
    compute_normal_balance_signed,
    default_month_bounds,
    derive_period_from_date,
    normalize_invoice_number,
    quantize_money,
    validate_balanced_lines,
)
from backend.schemas.accounting import (
    AccountingInvoiceCreate,
    AccountingInvoiceOut,
    AccountingInvoiceWorkflowStatus,
    AccountType,
    ExpenseClassification,
    ExpenseCreate,
    ExpenseOut,
    ExpenseWorkflowStatus,
    FinancialPeriodStatus,
    GeneralLedgerOut,
    GeneralLedgerRowOut,
    InvoiceDocumentKind,
    JournalEntryCreate,
    JournalEntryOut,
    JournalEntryUpdate,
    JournalLineInput,
    JournalLineOut,
    JournalSourceType,
    JournalStatus,
    NormalBalance,
    PeriodStatus,
    TrialBalanceOut,
    TrialBalanceRowOut,
)
from backend.schemas.bookkeeping import InvoiceLine
from backend.schemas.shared.documents import DocumentOut
from backend.schemas.shared.enums import DocumentKind, DocumentStatus

POSTED_LEDGER_STATUSES: tuple[str, ...] = (
    JournalStatus.posted.value,
    JournalStatus.reversed.value,
)


def _row_to_journal_line(row: Mapping[str, Any]) -> JournalLineOut:
    return JournalLineOut(
        id=row["id"],
        journal_id=row["journal_id"],
        organization_id=row["organization_id"],
        line_no=int(row["line_no"]),
        entry_date=row["entry_date"],
        period=row["period"],
        account_id=row["account_id"],
        account_code=row["account_code"],
        party_id=row["party_id"],
        currency=row["currency"],
        debit=quantize_money(as_decimal(row["debit"])),
        credit=quantize_money(as_decimal(row["credit"])),
        source_type=row["source_type"],
        source_id=row["source_id"],
        memo=row["memo"],
        created_at=ensure_utc(row["created_at"]) or utcnow(),
    )


def _assemble_journal(
    header: Mapping[str, Any], line_rows: list[Mapping[str, Any]]
) -> JournalEntryOut:
    lines = [_row_to_journal_line(line) for line in line_rows]
    total_debit = quantize_money(sum((line.debit for line in lines), Decimal("0.00")))
    total_credit = quantize_money(sum((line.credit for line in lines), Decimal("0.00")))
    return JournalEntryOut(
        id=header["id"],
        organization_id=header["organization_id"],
        entry_number=header["entry_number"],
        entry_date=header["entry_date"],
        period=header["period"],
        period_id=header["period_id"],
        currency=header["currency"],
        source_type=JournalSourceType(header["source_type"]),
        source_id=header["source_id"],
        memo=header["memo"],
        status=JournalStatus(header["status"]),
        idempotency_key=header["idempotency_key"],
        reversal_of_journal_id=header["reversal_of_journal_id"],
        reversed_by_journal_id=header["reversed_by_journal_id"],
        total_debit=total_debit,
        total_credit=total_credit,
        lines=lines,
        created_by=header["created_by"],
        approved_by=header["approved_by"],
        posted_by=header["posted_by"],
        approved_at=ensure_utc(header["approved_at"]),
        posted_at=ensure_utc(header["posted_at"]),
        reversed_at=ensure_utc(header["reversed_at"]),
        created_at=ensure_utc(header["created_at"]) or utcnow(),
        updated_at=ensure_utc(header["updated_at"]) or utcnow(),
    )


async def _fetch_journal_lines(
    session: AsyncSession, *, organization_id: UUID, journal_id: UUID
) -> list[Mapping[str, Any]]:
    return list(
        (
            await session.execute(
                sa.select(ledger_entries_table)
                .where(
                    ledger_entries_table.c.journal_id == journal_id,
                    ledger_entries_table.c.organization_id == organization_id,
                )
                .order_by(ledger_entries_table.c.line_no.asc())
            )
        )
        .mappings()
        .all()
    )


async def _validate_journal_accounts_and_period(
    session: AsyncSession,
    *,
    organization_id: UUID,
    entry_date: date,
    explicit_period: str | None,
    currency: str,
    lines: list[JournalLineInput],
    lock_for_share: bool = True,
) -> tuple[Any, dict[UUID, Mapping[str, Any]]]:
    """Verify open financial period and active same-org same-currency accounts."""
    period = await find_financial_period_for_date(
        session,
        organization_id=organization_id,
        target_date=entry_date,
        lock_for_share=lock_for_share,
    )
    if period is None:
        raise ConflictError(
            f"No financial period covers entry_date {entry_date.isoformat()} "
            f"for organization {organization_id}."
        )
    if period.status != FinancialPeriodStatus.open:
        raise ConflictError(
            f"Financial period '{period.period_code}' is closed and cannot accept entries."
        )
    if explicit_period is not None and explicit_period != period.period_code:
        raise BadRequestError(
            f"Specified period '{explicit_period}' does not match "
            f"covering period '{period.period_code}'."
        )

    try:
        validate_balanced_lines(lines)
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc

    account_ids = sorted({line.account_id for line in lines})
    acct_stmt = sa.select(accounts_table).where(
        accounts_table.c.organization_id == organization_id,
        accounts_table.c.id.in_(account_ids),
    )
    if lock_for_share:
        acct_stmt = acct_stmt.with_for_update(read=True)
    acct_rows = (await session.execute(acct_stmt)).mappings().all()
    acct_map = {row["id"]: row for row in acct_rows}

    for acct_id in account_ids:
        acct = acct_map.get(acct_id)
        if acct is None:
            raise NotFoundError(
                f"Account {acct_id} does not belong to organization {organization_id}."
            )
        if not acct["is_active"]:
            raise ConflictError(
                f"Account '{acct['code']} {acct['name']}' is inactive and cannot be posted to."
            )
        if acct["currency"] != currency:
            raise BadRequestError(
                f"Currency mismatch: account '{acct['code']}' is {acct['currency']}, "
                f"journal is {currency}."
            )

    party_ids = sorted({line.party_id for line in lines if line.party_id is not None})
    for pid in party_ids:
        party = await get_party(session, organization_id=organization_id, party_id=pid)
        if party is None:
            raise NotFoundError(f"Party {pid} does not belong to organization {organization_id}.")

    return period, acct_map


async def _next_entry_number(
    session: AsyncSession, *, organization_id: UUID, period_code: str
) -> str:
    prefix = f"JRN-{period_code}-"
    existing_count = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(journal_entries_table)
                .where(
                    journal_entries_table.c.organization_id == organization_id,
                    journal_entries_table.c.entry_number.like(f"{prefix}%"),
                )
            )
        ).scalar_one()
    )
    return f"{prefix}{existing_count + 1:04d}"


def _canonical_journal_payload(
    *,
    entry_date: date,
    period_code: str,
    currency: str,
    source_type: str,
    source_id: UUID,
    memo: str,
    lines: list[tuple[UUID, UUID | None, Decimal, Decimal]],
) -> tuple[Any, ...]:
    return (
        entry_date,
        period_code,
        currency,
        source_type,
        source_id,
        memo.strip(),
        tuple(lines),
    )


async def create_journal_entry(
    session: AsyncSession,
    *,
    organization_id: UUID,
    payload: JournalEntryCreate,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> JournalEntryOut:
    """Create a balanced draft or immediately posted double-entry journal idempotently."""
    if payload.auto_post or payload.source_type == JournalSourceType.manual_adjustment:
        require_staff_role(actor_role, "post journals or create manual GL entries")
    await ensure_active_client_exists(session, organization_id)
    await acquire_org_advisory_lock(
        session, namespace="journal_write", organization_id=organization_id
    )

    existing_header = (
        (
            await session.execute(
                sa.select(journal_entries_table).where(
                    journal_entries_table.c.organization_id == organization_id,
                    journal_entries_table.c.idempotency_key == payload.idempotency_key,
                )
            )
        )
        .mappings()
        .first()
    )
    effective_source_id = payload.source_id
    if existing_header is not None:
        existing_lines = await _fetch_journal_lines(
            session, organization_id=organization_id, journal_id=existing_header["id"]
        )
        existing_sig = _canonical_journal_payload(
            entry_date=existing_header["entry_date"],
            period_code=existing_header["period"],
            currency=existing_header["currency"],
            source_type=existing_header["source_type"],
            source_id=existing_header["source_id"],
            memo=existing_header["memo"],
            lines=[
                (
                    line["account_id"],
                    line["party_id"],
                    quantize_money(as_decimal(line["debit"])),
                    quantize_money(as_decimal(line["credit"])),
                )
                for line in existing_lines
            ],
        )
        period_code = payload.period or derive_period_from_date(payload.entry_date)
        req_source_id = effective_source_id or existing_header["source_id"]
        req_sig = _canonical_journal_payload(
            entry_date=payload.entry_date,
            period_code=period_code,
            currency=payload.currency,
            source_type=payload.source_type.value,
            source_id=req_source_id,
            memo=payload.memo,
            lines=[
                (
                    line.account_id,
                    line.party_id,
                    quantize_money(line.debit),
                    quantize_money(line.credit),
                )
                for line in payload.lines
            ],
        )
        if existing_sig != req_sig:
            raise ConflictError(
                f"idempotency_key '{payload.idempotency_key}' was already used with a "
                "different journal payload."
            )
        return _assemble_journal(existing_header, existing_lines)

    period, acct_map = await _validate_journal_accounts_and_period(
        session,
        organization_id=organization_id,
        entry_date=payload.entry_date,
        explicit_period=payload.period,
        currency=payload.currency,
        lines=payload.lines,
        lock_for_share=True,
    )

    journal_id = uuid4()
    source_id = effective_source_id or journal_id
    entry_number = await _next_entry_number(
        session, organization_id=organization_id, period_code=period.period_code
    )
    now = utcnow()
    status = JournalStatus.posted.value if payload.auto_post else JournalStatus.draft.value
    posted_at = now if payload.auto_post else None
    posted_by = actor_user_id if payload.auto_post else None

    try:
        header = (
            (
                await session.execute(
                    sa.insert(journal_entries_table)
                    .values(
                        id=journal_id,
                        organization_id=organization_id,
                        entry_number=entry_number,
                        entry_date=payload.entry_date,
                        period=period.period_code,
                        period_id=period.id,
                        currency=payload.currency,
                        source_type=payload.source_type.value,
                        source_id=source_id,
                        memo=payload.memo.strip(),
                        status=status,
                        idempotency_key=payload.idempotency_key,
                        created_by=actor_user_id,
                        approved_by=actor_user_id if payload.auto_post else None,
                        posted_by=posted_by,
                        approved_at=posted_at,
                        posted_at=posted_at,
                        created_at=now,
                        updated_at=now,
                    )
                    .returning(journal_entries_table)
                )
            )
            .mappings()
            .one()
        )
        line_values = [
            {
                "id": uuid4(),
                "journal_id": journal_id,
                "organization_id": organization_id,
                "line_no": idx,
                "entry_date": payload.entry_date,
                "period": period.period_code,
                "account_id": line.account_id,
                "account_code": acct_map[line.account_id]["code"],
                "party_id": line.party_id,
                "currency": payload.currency,
                "debit": quantize_money(line.debit),
                "credit": quantize_money(line.credit),
                "source_type": payload.source_type.value,
                "source_id": source_id,
                "memo": (
                    line.memo.strip() if line.memo and line.memo.strip() else payload.memo.strip()
                ),
                "created_at": now,
            }
            for idx, line in enumerate(payload.lines, start=1)
        ]
        line_rows = list(
            (
                await session.execute(
                    sa.insert(ledger_entries_table)
                    .values(line_values)
                    .returning(ledger_entries_table)
                )
            )
            .mappings()
            .all()
        )
    except IntegrityError as exc:
        constraint = extract_pg_constraint_name(exc)
        if constraint == "uq_journal_entries_org_idempotency":
            raise ConflictError("Duplicate idempotency_key conflict.") from exc
        raise

    out = _assemble_journal(header, line_rows)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="journal.posted" if payload.auto_post else "journal.created",
        entity_type="journal_entry",
        entity_id=out.id,
        details={
            "entry_number": out.entry_number,
            "status": out.status.value,
            "total_debit": str(out.total_debit),
            "currency": out.currency,
        },
    )
    return out


async def get_journal_entry(
    session: AsyncSession, *, organization_id: UUID, journal_id: UUID
) -> JournalEntryOut | None:
    header = (
        (
            await session.execute(
                sa.select(journal_entries_table).where(
                    journal_entries_table.c.id == journal_id,
                    journal_entries_table.c.organization_id == organization_id,
                )
            )
        )
        .mappings()
        .first()
    )
    if header is None:
        return None
    lines = await _fetch_journal_lines(
        session, organization_id=organization_id, journal_id=journal_id
    )
    return _assemble_journal(header, lines)


async def list_journal_entries(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str | None = None,
    status: JournalStatus | None = None,
    source_type: JournalSourceType | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[JournalEntryOut], int]:
    clauses = [journal_entries_table.c.organization_id == organization_id]
    if period is not None:
        clauses.append(journal_entries_table.c.period == period)
    if status is not None:
        clauses.append(journal_entries_table.c.status == status.value)
    if source_type is not None:
        clauses.append(journal_entries_table.c.source_type == source_type.value)

    total = int(
        (
            await session.execute(
                sa.select(sa.func.count()).select_from(journal_entries_table).where(*clauses)
            )
        ).scalar_one()
    )
    headers = (
        (
            await session.execute(
                sa.select(journal_entries_table)
                .where(*clauses)
                .order_by(
                    journal_entries_table.c.entry_date.desc(),
                    journal_entries_table.c.created_at.desc(),
                )
                .limit(limit)
                .offset(offset)
            )
        )
        .mappings()
        .all()
    )
    if not headers:
        return [], total
    journal_ids = [h["id"] for h in headers]
    all_lines = (
        (
            await session.execute(
                sa.select(ledger_entries_table)
                .where(
                    ledger_entries_table.c.organization_id == organization_id,
                    ledger_entries_table.c.journal_id.in_(journal_ids),
                )
                .order_by(ledger_entries_table.c.journal_id, ledger_entries_table.c.line_no.asc())
            )
        )
        .mappings()
        .all()
    )
    lines_by_journal: dict[UUID, list[Mapping[str, Any]]] = {jid: [] for jid in journal_ids}
    for row in all_lines:
        lines_by_journal[row["journal_id"]].append(row)
    return [_assemble_journal(h, lines_by_journal[h["id"]]) for h in headers], total


async def update_draft_journal_entry(
    session: AsyncSession,
    *,
    organization_id: UUID,
    journal_id: UUID,
    payload: JournalEntryUpdate,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> JournalEntryOut:
    """Update a draft journal entry; strictly rejects edits to non-draft/posted entries."""
    require_staff_role(actor_role, "modify manual/draft journal entries")
    header = (
        (
            await session.execute(
                sa.select(journal_entries_table)
                .where(
                    journal_entries_table.c.id == journal_id,
                    journal_entries_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if header is None:
        raise NotFoundError(f"Journal entry {journal_id} was not found.")
    if header["status"] != JournalStatus.draft.value:
        raise ConflictError(
            f"Journal entry {header['entry_number']} cannot be modified in status "
            f"'{header['status']}'; posted or reversed entries are immutable."
        )

    existing_lines = await _fetch_journal_lines(
        session, organization_id=organization_id, journal_id=journal_id
    )
    target_date = payload.entry_date or header["entry_date"]
    target_memo = payload.memo.strip() if payload.memo is not None else header["memo"]
    target_lines = payload.lines or [
        JournalLineInput(
            account_id=line["account_id"],
            party_id=line["party_id"],
            debit=as_decimal(line["debit"]),
            credit=as_decimal(line["credit"]),
            memo=line["memo"],
        )
        for line in existing_lines
    ]

    period, acct_map = await _validate_journal_accounts_and_period(
        session,
        organization_id=organization_id,
        entry_date=target_date,
        explicit_period=payload.period,
        currency=header["currency"],
        lines=target_lines,
        lock_for_share=True,
    )

    now = utcnow()
    updated_header = (
        (
            await session.execute(
                sa.update(journal_entries_table)
                .where(
                    journal_entries_table.c.id == journal_id,
                    journal_entries_table.c.organization_id == organization_id,
                )
                .values(
                    entry_date=target_date,
                    period=period.period_code,
                    period_id=period.id,
                    memo=target_memo,
                    updated_at=now,
                )
                .returning(journal_entries_table)
            )
        )
        .mappings()
        .one()
    )

    await session.execute(
        sa.delete(ledger_entries_table).where(
            ledger_entries_table.c.journal_id == journal_id,
            ledger_entries_table.c.organization_id == organization_id,
        )
    )
    new_line_rows = list(
        (
            await session.execute(
                sa.insert(ledger_entries_table)
                .values(
                    [
                        {
                            "id": uuid4(),
                            "journal_id": journal_id,
                            "organization_id": organization_id,
                            "line_no": idx,
                            "entry_date": target_date,
                            "period": period.period_code,
                            "account_id": line.account_id,
                            "account_code": acct_map[line.account_id]["code"],
                            "party_id": line.party_id,
                            "currency": header["currency"],
                            "debit": quantize_money(line.debit),
                            "credit": quantize_money(line.credit),
                            "source_type": header["source_type"],
                            "source_id": header["source_id"],
                            "memo": (
                                line.memo.strip()
                                if line.memo and line.memo.strip()
                                else target_memo
                            ),
                            "created_at": now,
                        }
                        for idx, line in enumerate(target_lines, start=1)
                    ]
                )
                .returning(ledger_entries_table)
            )
        )
        .mappings()
        .all()
    )

    out = _assemble_journal(updated_header, new_line_rows)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="journal.updated",
        entity_type="journal_entry",
        entity_id=out.id,
        details={"entry_number": out.entry_number},
    )
    return out


async def transition_journal_status(
    session: AsyncSession,
    *,
    organization_id: UUID,
    journal_id: UUID,
    target_status: JournalStatus,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> JournalEntryOut:
    if target_status in (JournalStatus.approved, JournalStatus.posted):
        require_staff_role(actor_role, "approve or post journal entries")
    await acquire_org_advisory_lock(
        session, namespace="journal_write", organization_id=organization_id
    )
    header = (
        (
            await session.execute(
                sa.select(journal_entries_table)
                .where(
                    journal_entries_table.c.id == journal_id,
                    journal_entries_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if header is None:
        raise NotFoundError(f"Journal entry {journal_id} was not found.")

    current = JournalStatus(header["status"])
    allowed: dict[JournalStatus, set[JournalStatus]] = {
        JournalStatus.draft: {
            JournalStatus.pending_review,
            JournalStatus.approved,
            JournalStatus.posted,
        },
        JournalStatus.pending_review: {JournalStatus.approved, JournalStatus.draft},
        JournalStatus.approved: {JournalStatus.posted, JournalStatus.draft},
        JournalStatus.posted: set(),
        JournalStatus.reversed: set(),
    }
    if target_status not in allowed[current]:
        raise ConflictError(
            f"Cannot transition journal '{header['entry_number']}' from "
            f"'{current.value}' to '{target_status.value}'."
        )

    line_rows = await _fetch_journal_lines(
        session, organization_id=organization_id, journal_id=journal_id
    )
    if target_status in (JournalStatus.approved, JournalStatus.posted):
        line_inputs = [
            JournalLineInput(
                account_id=row["account_id"],
                party_id=row["party_id"],
                debit=as_decimal(row["debit"]),
                credit=as_decimal(row["credit"]),
                memo=row["memo"],
            )
            for row in line_rows
        ]
        await _validate_journal_accounts_and_period(
            session,
            organization_id=organization_id,
            entry_date=header["entry_date"],
            explicit_period=header["period"],
            currency=header["currency"],
            lines=line_inputs,
            lock_for_share=True,
        )

    now = utcnow()
    updates: dict[str, Any] = {"status": target_status.value, "updated_at": now}
    if target_status == JournalStatus.approved:
        updates["approved_by"] = actor_user_id
        updates["approved_at"] = now
    elif target_status == JournalStatus.posted:
        if header["approved_at"] is None:
            updates["approved_by"] = actor_user_id
            updates["approved_at"] = now
        updates["posted_by"] = actor_user_id
        updates["posted_at"] = now

    updated = (
        (
            await session.execute(
                sa.update(journal_entries_table)
                .where(
                    journal_entries_table.c.id == journal_id,
                    journal_entries_table.c.organization_id == organization_id,
                )
                .values(**updates)
                .returning(journal_entries_table)
            )
        )
        .mappings()
        .one()
    )
    out = _assemble_journal(updated, line_rows)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type=f"journal.{target_status.value}",
        entity_type="journal_entry",
        entity_id=out.id,
        details={"entry_number": out.entry_number, "previous_status": current.value},
    )
    return out


async def reverse_journal_entry(
    session: AsyncSession,
    *,
    organization_id: UUID,
    journal_id: UUID,
    reversal_date: date | None,
    reason: str,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> JournalEntryOut:
    """Create a posted reversing journal entry and mark the original as reversed atomically."""
    require_staff_role(actor_role, "reverse posted journal entries")
    await acquire_org_advisory_lock(
        session, namespace="journal_write", organization_id=organization_id
    )
    # Acquire review_items lock before entity FOR UPDATE locks to match posting lock order
    # (2a: journal_write -> 2b: review_items -> Level 3 row locks).
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    orig = (
        (
            await session.execute(
                sa.select(journal_entries_table)
                .where(
                    journal_entries_table.c.id == journal_id,
                    journal_entries_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if orig is None:
        raise NotFoundError(f"Journal entry {journal_id} was not found.")
    if orig["status"] != JournalStatus.posted.value:
        raise ConflictError(
            f"Only posted journal entries can be reversed (current status: '{orig['status']}')."
        )
    if orig["reversed_by_journal_id"] is not None:
        raise ConflictError(f"Journal entry {orig['entry_number']} has already been reversed.")

    eff_date = reversal_date or orig["entry_date"]
    period = await find_financial_period_for_date(
        session,
        organization_id=organization_id,
        target_date=eff_date,
        lock_for_share=True,
    )
    if period is None:
        raise ConflictError(f"No financial period covers reversal_date {eff_date.isoformat()}.")
    if period.status != FinancialPeriodStatus.open:
        raise ConflictError(f"Cannot reverse into closed financial period '{period.period_code}'.")

    # Block reversing any journal actively linked to bank reconciliation or bank adjustment
    active_bank_links_for_journal = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(bank_match_links_table)
                .where(
                    bank_match_links_table.c.organization_id == organization_id,
                    bank_match_links_table.c.status == "active",
                    sa.or_(
                        bank_match_links_table.c.settlement_journal_id == orig["id"],
                        sa.and_(
                            bank_match_links_table.c.target_type == "journal_entry",
                            bank_match_links_table.c.target_id == orig["id"],
                        ),
                    ),
                )
            )
        ).scalar_one()
    )
    if active_bank_links_for_journal > 0:
        raise ConflictError(
            f"Cannot reverse journal {orig['entry_number']} while active bank reconciliation "
            "match link(s) reference it; unmatch the bank transaction(s) first."
        )

    active_bank_adj_txns = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(bank_transactions_table)
                .where(
                    bank_transactions_table.c.organization_id == organization_id,
                    bank_transactions_table.c.adjustment_journal_id == orig["id"],
                )
            )
        ).scalar_one()
    )
    if active_bank_adj_txns > 0:
        raise ConflictError(
            f"Cannot reverse bank adjustment journal {orig['entry_number']} directly while "
            "linked to a bank transaction; unmatch the bank transaction first."
        )

    # Lock any linked invoice, expense, or party opening balance before creating reversal
    linked_inv = (
        (
            await session.execute(
                sa.select(accounting_invoices_table)
                .where(
                    accounting_invoices_table.c.organization_id == organization_id,
                    accounting_invoices_table.c.posted_journal_id == orig["id"],
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if linked_inv is not None:
        inv_paid = quantize_money(as_decimal(linked_inv["paid_amount"]))
        inv_links = int(
            (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(bank_match_links_table)
                    .where(
                        bank_match_links_table.c.organization_id == organization_id,
                        bank_match_links_table.c.target_type == "invoice",
                        bank_match_links_table.c.target_id == linked_inv["id"],
                        bank_match_links_table.c.status == "active",
                    )
                )
            ).scalar_one()
        )
        if inv_paid > Decimal("0.00") or inv_links > 0:
            raise ConflictError(
                f"Cannot reverse posting for invoice '{linked_inv['invoice_number']}' while "
                "payments or active bank match links exist; unmatch the bank transaction(s) first."
            )

    linked_exp = (
        (
            await session.execute(
                sa.select(accounting_expenses_table)
                .where(
                    accounting_expenses_table.c.organization_id == organization_id,
                    accounting_expenses_table.c.posted_journal_id == orig["id"],
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if linked_exp is not None:
        exp_links = int(
            (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(bank_match_links_table)
                    .where(
                        bank_match_links_table.c.organization_id == organization_id,
                        bank_match_links_table.c.target_type == "expense",
                        bank_match_links_table.c.target_id == linked_exp["id"],
                        bank_match_links_table.c.status == "active",
                    )
                )
            ).scalar_one()
        )
        if exp_links > 0:
            raise ConflictError(
                f"Cannot reverse posting for expense '{linked_exp['vendor_name']}' while "
                "active bank match links exist; unmatch the bank transaction(s) first."
            )

    linked_party = (
        (
            await session.execute(
                sa.select(accounting_parties_table)
                .where(
                    accounting_parties_table.c.organization_id == organization_id,
                    accounting_parties_table.c.opening_balance_journal_id == orig["id"],
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )

    orig_lines = await _fetch_journal_lines(
        session, organization_id=organization_id, journal_id=journal_id
    )
    reversed_inputs = [
        JournalLineInput(
            account_id=row["account_id"],
            party_id=row["party_id"],
            debit=quantize_money(as_decimal(row["credit"])),
            credit=quantize_money(as_decimal(row["debit"])),
            memo=f"Reversal of {orig['entry_number']}: {row['memo']}",
        )
        for row in orig_lines
    ]
    validate_balanced_lines(reversed_inputs)

    rev_id = uuid4()
    entry_number = await _next_entry_number(
        session, organization_id=organization_id, period_code=period.period_code
    )
    now = utcnow()
    rev_memo = f"Reversal of {orig['entry_number']}: {reason.strip()}"

    try:
        rev_header = (
            (
                await session.execute(
                    sa.insert(journal_entries_table)
                    .values(
                        id=rev_id,
                        organization_id=organization_id,
                        entry_number=entry_number,
                        entry_date=eff_date,
                        period=period.period_code,
                        period_id=period.id,
                        currency=orig["currency"],
                        source_type=JournalSourceType.reversal.value,
                        source_id=orig["id"],
                        memo=rev_memo,
                        status=JournalStatus.posted.value,
                        idempotency_key=f"reversal:{orig['id']}",
                        reversal_of_journal_id=orig["id"],
                        created_by=actor_user_id,
                        approved_by=actor_user_id,
                        posted_by=actor_user_id,
                        approved_at=now,
                        posted_at=now,
                        created_at=now,
                        updated_at=now,
                    )
                    .returning(journal_entries_table)
                )
            )
            .mappings()
            .one()
        )
        rev_line_rows = list(
            (
                await session.execute(
                    sa.insert(ledger_entries_table)
                    .values(
                        [
                            {
                                "id": uuid4(),
                                "journal_id": rev_id,
                                "organization_id": organization_id,
                                "line_no": idx,
                                "entry_date": eff_date,
                                "period": period.period_code,
                                "account_id": orig_row["account_id"],
                                "account_code": orig_row["account_code"],
                                "party_id": orig_row["party_id"],
                                "currency": orig["currency"],
                                "debit": line_in.debit,
                                "credit": line_in.credit,
                                "source_type": JournalSourceType.reversal.value,
                                "source_id": orig["id"],
                                "memo": line_in.memo or rev_memo,
                                "created_at": now,
                            }
                            for idx, (orig_row, line_in) in enumerate(
                                zip(orig_lines, reversed_inputs, strict=True), start=1
                            )
                        ]
                    )
                    .returning(ledger_entries_table)
                )
            )
            .mappings()
            .all()
        )
        await session.execute(
            sa.update(journal_entries_table)
            .where(
                journal_entries_table.c.id == journal_id,
                journal_entries_table.c.organization_id == organization_id,
            )
            .values(
                status=JournalStatus.reversed.value,
                reversed_by_journal_id=rev_id,
                reversed_at=now,
                updated_at=now,
            )
        )
    except IntegrityError as exc:
        constraint = extract_pg_constraint_name(exc)
        if constraint == "uq_journal_entries_reversal_source_not_null":
            raise ConflictError("Journal entry was concurrently reversed.") from exc
        raise

    out = _assemble_journal(rev_header, rev_line_rows)
    if linked_inv is not None:
        synced_inv = (
            await session.execute(
                sa.update(accounting_invoices_table)
                .where(
                    accounting_invoices_table.c.id == linked_inv["id"],
                    accounting_invoices_table.c.organization_id == organization_id,
                    accounting_invoices_table.c.posted_journal_id == orig["id"],
                )
                .values(
                    posted_journal_id=None,
                    workflow_status=AccountingInvoiceWorkflowStatus.needs_review.value,
                    last_reversed_journal_id=orig["id"],
                    last_reversal_journal_id=rev_id,
                    last_reversed_at=now,
                    reversal_count=int(linked_inv["reversal_count"]) + 1,
                    updated_at=now,
                )
                .returning(accounting_invoices_table.c.id)
            )
        ).first()
        if synced_inv is None:
            raise ConflictError(
                f"Failed to synchronize invoice '{linked_inv['invoice_number']}' during reversal."
            )
        await create_review_item(
            session,
            organization_id=organization_id,
            entity_type="accounting_invoice",
            entity_id=linked_inv["id"],
            kind="journal_reversed_review",
            summary=(
                f"Invoice '{linked_inv['invoice_number']}' posting {orig['entry_number']} was "
                f"reversed ({reason.strip()})."
            ),
            evidence={
                "original_journal_id": str(orig["id"]),
                "original_entry_number": orig["entry_number"],
                "reversal_journal_id": str(rev_id),
                "reversal_entry_number": out.entry_number,
                "reason": reason.strip(),
            },
            suggested_action=(
                "Inspect/correct the invoice and re-approve before controlled reposting."
            ),
        )
        await record_audit_event(
            session,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            event_type="invoice.posting_reversed",
            entity_type="accounting_invoice",
            entity_id=linked_inv["id"],
            details={
                "original_journal_id": str(orig["id"]),
                "reversal_journal_id": str(rev_id),
                "previous_workflow_status": linked_inv["workflow_status"],
                "new_workflow_status": AccountingInvoiceWorkflowStatus.needs_review.value,
                "reason": reason.strip(),
            },
        )

    if linked_exp is not None:
        synced_exp = (
            await session.execute(
                sa.update(accounting_expenses_table)
                .where(
                    accounting_expenses_table.c.id == linked_exp["id"],
                    accounting_expenses_table.c.organization_id == organization_id,
                    accounting_expenses_table.c.posted_journal_id == orig["id"],
                )
                .values(
                    posted_journal_id=None,
                    workflow_status=ExpenseWorkflowStatus.needs_review.value,
                    last_reversed_journal_id=orig["id"],
                    last_reversal_journal_id=rev_id,
                    last_reversed_at=now,
                    reversal_count=int(linked_exp["reversal_count"]) + 1,
                    updated_at=now,
                )
                .returning(accounting_expenses_table.c.id)
            )
        ).first()
        if synced_exp is None:
            raise ConflictError(
                f"Failed to synchronize expense '{linked_exp['vendor_name']}' during reversal."
            )
        await create_review_item(
            session,
            organization_id=organization_id,
            entity_type="accounting_expense",
            entity_id=linked_exp["id"],
            kind="journal_reversed_review",
            summary=(
                f"Expense '{linked_exp['vendor_name']}' posting {orig['entry_number']} was "
                f"reversed ({reason.strip()})."
            ),
            evidence={
                "original_journal_id": str(orig["id"]),
                "original_entry_number": orig["entry_number"],
                "reversal_journal_id": str(rev_id),
                "reversal_entry_number": out.entry_number,
                "reason": reason.strip(),
            },
            suggested_action=(
                "Inspect/correct expense classification or accounts and approve before reposting."
            ),
        )
        await record_audit_event(
            session,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            event_type="expense.posting_reversed",
            entity_type="accounting_expense",
            entity_id=linked_exp["id"],
            details={
                "original_journal_id": str(orig["id"]),
                "reversal_journal_id": str(rev_id),
                "previous_workflow_status": linked_exp["workflow_status"],
                "new_workflow_status": ExpenseWorkflowStatus.needs_review.value,
                "reason": reason.strip(),
            },
        )

    if linked_party is not None:
        await session.execute(
            sa.update(accounting_parties_table)
            .where(
                accounting_parties_table.c.id == linked_party["id"],
                accounting_parties_table.c.organization_id == organization_id,
                accounting_parties_table.c.opening_balance_journal_id == orig["id"],
            )
            .values(opening_balance_journal_id=None, updated_at=now)
        )
        await record_audit_event(
            session,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            event_type="party.opening_balance_reversed",
            entity_type="accounting_party",
            entity_id=linked_party["id"],
            details={
                "original_journal_id": str(orig["id"]),
                "reversal_journal_id": str(rev_id),
                "reason": reason.strip(),
            },
        )

    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="journal.reversed",
        entity_type="journal_entry",
        entity_id=orig["id"],
        details={
            "original_entry_number": orig["entry_number"],
            "reversal_journal_id": str(rev_id),
            "reversal_entry_number": out.entry_number,
            "reason": reason.strip(),
        },
    )
    return out


# ---------------------------------------------------------------------------
# General Ledger & Trial Balance (PostgreSQL SQL Window / Aggregation)
# ---------------------------------------------------------------------------


async def get_general_ledger(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str = "INR",
    account_id: UUID | None = None,
    period: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    party_id: UUID | None = None,
    limit: int = 100,
    offset: int = 0,
) -> GeneralLedgerOut:
    """Query posted ledger entries using SQL window functions for exact running balances."""
    le = ledger_entries_table
    je = journal_entries_table
    acc = accounts_table

    base_clauses: list[Any] = [
        le.c.organization_id == organization_id,
        le.c.currency == currency,
        je.c.status.in_(POSTED_LEDGER_STATUSES),
    ]
    if account_id is not None:
        base_clauses.append(le.c.account_id == account_id)
    if party_id is not None:
        base_clauses.append(le.c.party_id == party_id)

    effective_start: date | None = date_from
    if effective_start is None and period is not None:
        effective_start, _ = default_month_bounds(period)

    opening_balance: Decimal | None = None
    if account_id is not None:
        acct_row = (
            (
                await session.execute(
                    sa.select(acc).where(
                        acc.c.id == account_id,
                        acc.c.organization_id == organization_id,
                    )
                )
            )
            .mappings()
            .first()
        )
        if acct_row is None:
            raise NotFoundError(f"Account {account_id} was not found.")
        if effective_start is not None:
            open_row = (
                await session.execute(
                    sa.select(
                        sa.func.coalesce(sa.func.sum(le.c.debit), Decimal("0.00")),
                        sa.func.coalesce(sa.func.sum(le.c.credit), Decimal("0.00")),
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
                    .where(*base_clauses, le.c.entry_date < effective_start)
                )
            ).one()
            opening_balance = compute_normal_balance_signed(
                normal_balance=acct_row["normal_balance"],
                debit_total=as_decimal(open_row[0]),
                credit_total=as_decimal(open_row[1]),
            )
        else:
            opening_balance = Decimal("0.00")

    signed_delta = sa.case(
        (acc.c.normal_balance == "debit", le.c.debit - le.c.credit),
        else_=le.c.credit - le.c.debit,
    )
    partition_cols = [le.c.account_id, le.c.party_id] if party_id is not None else [le.c.account_id]
    running_balance_expr = (
        sa.func.sum(signed_delta)
        .over(
            partition_by=partition_cols,
            order_by=[
                le.c.entry_date.asc(),
                le.c.created_at.asc(),
                le.c.journal_id.asc(),
                le.c.line_no.asc(),
                le.c.id.asc(),
            ],
            rows=(None, 0),
        )
        .label("running_balance")
    )

    with_running = (
        sa.select(
            le.c.id.label("line_id"),
            le.c.journal_id,
            je.c.entry_number,
            le.c.entry_date,
            le.c.period,
            le.c.account_id,
            le.c.account_code,
            acc.c.name.label("account_name"),
            acc.c.account_type,
            acc.c.normal_balance,
            le.c.party_id,
            le.c.currency,
            le.c.debit,
            le.c.credit,
            running_balance_expr,
            le.c.source_type,
            le.c.source_id,
            le.c.memo,
            je.c.status.label("journal_status"),
            le.c.created_at,
            le.c.line_no,
        )
        .select_from(
            le.join(
                je,
                sa.and_(je.c.id == le.c.journal_id, je.c.organization_id == le.c.organization_id),
            ).join(
                acc,
                sa.and_(acc.c.id == le.c.account_id, acc.c.organization_id == le.c.organization_id),
            )
        )
        .where(*base_clauses)
        .cte("gl_with_running")
    )

    filter_clauses: list[Any] = []
    if period is not None:
        filter_clauses.append(with_running.c.period == period)
    if date_from is not None:
        filter_clauses.append(with_running.c.entry_date >= date_from)
    if date_to is not None:
        filter_clauses.append(with_running.c.entry_date <= date_to)

    total = int(
        (
            await session.execute(
                sa.select(sa.func.count()).select_from(with_running).where(*filter_clauses)
            )
        ).scalar_one()
    )

    rows = (
        (
            await session.execute(
                sa.select(with_running)
                .where(*filter_clauses)
                .order_by(
                    with_running.c.entry_date.asc(),
                    with_running.c.created_at.asc(),
                    with_running.c.journal_id.asc(),
                    with_running.c.line_no.asc(),
                    with_running.c.line_id.asc(),
                )
                .limit(limit)
                .offset(offset)
            )
        )
        .mappings()
        .all()
    )

    return GeneralLedgerOut(
        organization_id=organization_id,
        currency=currency,
        account_id=account_id,
        period=period,
        date_from=date_from,
        date_to=date_to,
        opening_balance=opening_balance,
        rows=[
            GeneralLedgerRowOut(
                line_id=row["line_id"],
                journal_id=row["journal_id"],
                entry_number=row["entry_number"],
                entry_date=row["entry_date"],
                period=row["period"],
                account_id=row["account_id"],
                account_code=row["account_code"],
                account_name=row["account_name"],
                account_type=AccountType(row["account_type"]),
                normal_balance=NormalBalance(row["normal_balance"]),
                party_id=row["party_id"],
                currency=row["currency"],
                debit=quantize_money(as_decimal(row["debit"])),
                credit=quantize_money(as_decimal(row["credit"])),
                running_balance=quantize_money(as_decimal(row["running_balance"])),
                source_type=row["source_type"],
                source_id=row["source_id"],
                memo=row["memo"],
                journal_status=JournalStatus(row["journal_status"]),
            )
            for row in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


async def get_trial_balance(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str = "INR",
    period: str | None = None,
    as_of_date: date | None = None,
    include_zero_balance: bool = False,
) -> TrialBalanceOut:
    """Compute Trial Balance from posted ledger entries strictly via SQL aggregation."""
    le = ledger_entries_table
    je = journal_entries_table
    acc = accounts_table

    # Left join posted journals only so unposted lines are excluded uniformly
    posted_lines_subq = (
        sa.select(
            le.c.account_id,
            le.c.organization_id,
            le.c.debit,
            le.c.credit,
            le.c.currency,
            le.c.period,
            le.c.entry_date,
        )
        .select_from(
            le.join(
                je,
                sa.and_(je.c.id == le.c.journal_id, je.c.organization_id == le.c.organization_id),
            )
        )
        .where(
            le.c.organization_id == organization_id,
            le.c.currency == currency,
            je.c.status.in_(POSTED_LEDGER_STATUSES),
            *([le.c.period == period] if period is not None else []),
            *([le.c.entry_date <= as_of_date] if as_of_date is not None else []),
        )
        .subquery("posted_tb_lines")
    )

    debit_sum = sa.func.coalesce(sa.func.sum(posted_lines_subq.c.debit), 0).label("total_debit")
    credit_sum = sa.func.coalesce(sa.func.sum(posted_lines_subq.c.credit), 0).label("total_credit")

    stmt = (
        sa.select(
            acc.c.id.label("account_id"),
            acc.c.code.label("account_code"),
            acc.c.name.label("account_name"),
            acc.c.account_type,
            acc.c.normal_balance,
            acc.c.currency,
            debit_sum,
            credit_sum,
        )
        .select_from(
            acc.outerjoin(
                posted_lines_subq,
                sa.and_(
                    posted_lines_subq.c.account_id == acc.c.id,
                    posted_lines_subq.c.organization_id == acc.c.organization_id,
                ),
            )
        )
        .where(acc.c.organization_id == organization_id, acc.c.currency == currency)
        .group_by(
            acc.c.id,
            acc.c.code,
            acc.c.name,
            acc.c.account_type,
            acc.c.normal_balance,
            acc.c.currency,
        )
        .order_by(acc.c.code.asc())
    )
    if not include_zero_balance:
        stmt = stmt.having(sa.or_(debit_sum > 0, credit_sum > 0))

    raw_rows = (await session.execute(stmt)).mappings().all()

    tb_rows: list[TrialBalanceRowOut] = []
    total_debits = Decimal("0.00")
    total_credits = Decimal("0.00")
    total_net_debits = Decimal("0.00")
    total_net_credits = Decimal("0.00")

    for r in raw_rows:
        d = quantize_money(as_decimal(r["total_debit"]))
        c = quantize_money(as_decimal(r["total_credit"]))
        net_d = quantize_money(d - c) if d > c else Decimal("0.00")
        net_c = quantize_money(c - d) if c > d else Decimal("0.00")
        total_debits = quantize_money(total_debits + d)
        total_credits = quantize_money(total_credits + c)
        total_net_debits = quantize_money(total_net_debits + net_d)
        total_net_credits = quantize_money(total_net_credits + net_c)
        tb_rows.append(
            TrialBalanceRowOut(
                account_id=r["account_id"],
                account_code=r["account_code"],
                account_name=r["account_name"],
                account_type=AccountType(r["account_type"]),
                normal_balance=NormalBalance(r["normal_balance"]),
                currency=r["currency"],
                total_debit=d,
                total_credit=c,
                net_debit=net_d,
                net_credit=net_c,
            )
        )

    imbalance = quantize_money(total_debits - total_credits)
    return TrialBalanceOut(
        organization_id=organization_id,
        currency=currency,
        period=period,
        as_of_date=as_of_date,
        rows=tb_rows,
        total_debits=total_debits,
        total_credits=total_credits,
        total_net_debits=total_net_debits,
        total_net_credits=total_net_credits,
        imbalance_amount=imbalance,
        is_balanced=imbalance == Decimal("0.00"),
    )


async def get_posted_account_balance(
    session: AsyncSession,
    *,
    organization_id: UUID,
    account_id: UUID,
    currency: str,
    as_of_date: date | None = None,
) -> Decimal:
    """Compute exact normal-balance signed GL closing balance for one account in SQL."""
    acct_row = (
        (
            await session.execute(
                sa.select(accounts_table).where(
                    accounts_table.c.id == account_id,
                    accounts_table.c.organization_id == organization_id,
                )
            )
        )
        .mappings()
        .first()
    )
    if acct_row is None:
        raise NotFoundError(f"Account {account_id} was not found.")
    le = ledger_entries_table
    je = journal_entries_table
    clauses: list[Any] = [
        le.c.organization_id == organization_id,
        le.c.account_id == account_id,
        le.c.currency == currency,
        je.c.status.in_(POSTED_LEDGER_STATUSES),
    ]
    if as_of_date is not None:
        clauses.append(le.c.entry_date <= as_of_date)

    sums = (
        await session.execute(
            sa.select(
                sa.func.coalesce(sa.func.sum(le.c.debit), Decimal("0.00")),
                sa.func.coalesce(sa.func.sum(le.c.credit), Decimal("0.00")),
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
            .where(*clauses)
        )
    ).one()
    return compute_normal_balance_signed(
        normal_balance=acct_row["normal_balance"],
        debit_total=as_decimal(sums[0]),
        credit_total=as_decimal(sums[1]),
    )


# ---------------------------------------------------------------------------
# Accounting Invoices & Purchase Bills & Credit/Debit Notes
# ---------------------------------------------------------------------------


def _row_to_accounting_invoice(row: Mapping[str, Any]) -> AccountingInvoiceOut:
    grand = quantize_money(as_decimal(row["grand_total"]))
    paid = quantize_money(as_decimal(row["paid_amount"]))
    return AccountingInvoiceOut(
        id=row["id"],
        organization_id=row["organization_id"],
        direction=row["direction"],
        document_kind=InvoiceDocumentKind(row["document_kind"]),
        related_invoice_id=row["related_invoice_id"],
        document_id=row["document_id"],
        extraction_id=row["extraction_id"],
        party_id=row["party_id"],
        party_name=row["party_name"],
        party_gstin=row["party_gstin"],
        party_state_code=row["party_state_code"],
        place_of_supply=row["place_of_supply"],
        invoice_number=row["invoice_number"],
        normalized_invoice_number=row["normalized_invoice_number"],
        invoice_date=row["invoice_date"],
        due_date=row["due_date"],
        period=row["period"],
        currency=row["currency"],
        is_reverse_charge=bool(row["is_reverse_charge"]),
        lines=[InvoiceLine.model_validate(item) for item in (row["lines"] or [])],
        extracted_snapshot=dict(row["extracted_snapshot"])
        if row["extracted_snapshot"] is not None
        else None,
        taxable_total=quantize_money(as_decimal(row["taxable_total"])),
        cgst_total=quantize_money(as_decimal(row["cgst_total"])),
        sgst_total=quantize_money(as_decimal(row["sgst_total"])),
        igst_total=quantize_money(as_decimal(row["igst_total"])),
        cess_total=quantize_money(as_decimal(row["cess_total"])),
        tcs_amount=quantize_money(as_decimal(row["tcs_amount"])),
        round_off=quantize_money(as_decimal(row["round_off"])),
        grand_total=grand,
        paid_amount=paid,
        remaining_amount=quantize_money(grand - paid),
        field_confidence=float(row["field_confidence"]),
        validation_status=row["validation_status"],
        validation_issues=list(row["validation_issues"] or []),
        workflow_status=AccountingInvoiceWorkflowStatus(row["workflow_status"]),
        posted_journal_id=row["posted_journal_id"],
        last_reversed_journal_id=row["last_reversed_journal_id"],
        last_reversal_journal_id=row["last_reversal_journal_id"],
        last_reversed_at=ensure_utc(row["last_reversed_at"]),
        reversal_count=int(row["reversal_count"]),
        reviewed_by=row["reviewed_by"],
        reviewed_at=ensure_utc(row["reviewed_at"]),
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


async def count_duplicate_invoices(
    session: AsyncSession,
    *,
    organization_id: UUID,
    direction: str,
    document_kind: InvoiceDocumentKind,
    normalized_invoice_number: str,
    party_gstin: str | None,
    party_name: str,
    exclude_invoice_id: UUID | None = None,
) -> int:
    clauses: list[Any] = [
        accounting_invoices_table.c.organization_id == organization_id,
        accounting_invoices_table.c.direction == direction,
        accounting_invoices_table.c.document_kind == document_kind.value,
        accounting_invoices_table.c.normalized_invoice_number == normalized_invoice_number,
        accounting_invoices_table.c.workflow_status != AccountingInvoiceWorkflowStatus.voided.value,
    ]
    if party_gstin is not None:
        clauses.append(accounting_invoices_table.c.party_gstin == party_gstin)
    else:
        clauses.append(
            sa.func.lower(accounting_invoices_table.c.party_name) == party_name.strip().lower()
        )
    if exclude_invoice_id is not None:
        clauses.append(accounting_invoices_table.c.id != exclude_invoice_id)

    return int(
        (
            await session.execute(
                sa.select(sa.func.count()).select_from(accounting_invoices_table).where(*clauses)
            )
        ).scalar_one()
    )


async def insert_accounting_invoice(
    session: AsyncSession,
    *,
    organization_id: UUID,
    payload: AccountingInvoiceCreate,
    party_id: UUID | None,
    party_name: str,
    party_gstin: str | None,
    party_state_code: str | None,
    extraction_id: UUID | None,
    extracted_snapshot: dict[str, Any] | None,
    normalized_lines: list[InvoiceLine],
    field_confidence: float,
    validation_status: str,
    validation_issues: list[str],
    workflow_status: AccountingInvoiceWorkflowStatus,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> AccountingInvoiceOut:
    period = payload.period or derive_period_from_date(payload.invoice_date)
    now = utcnow()
    inv_id = uuid4()
    row = (
        (
            await session.execute(
                sa.insert(accounting_invoices_table)
                .values(
                    id=inv_id,
                    organization_id=organization_id,
                    direction=payload.direction,
                    document_kind=payload.document_kind.value,
                    related_invoice_id=payload.related_invoice_id,
                    document_id=payload.document_id,
                    extraction_id=extraction_id,
                    party_id=party_id,
                    party_name=party_name,
                    party_gstin=party_gstin,
                    party_state_code=party_state_code,
                    place_of_supply=payload.place_of_supply,
                    invoice_number=payload.invoice_number.strip(),
                    normalized_invoice_number=normalize_invoice_number(payload.invoice_number),
                    invoice_date=payload.invoice_date,
                    due_date=payload.due_date,
                    period=period,
                    currency=payload.currency,
                    is_reverse_charge=payload.is_reverse_charge,
                    lines=[line.model_dump(mode="json") for line in normalized_lines],
                    extracted_snapshot=extracted_snapshot,
                    taxable_total=quantize_money(payload.taxable_total),
                    cgst_total=quantize_money(payload.cgst_total),
                    sgst_total=quantize_money(payload.sgst_total),
                    igst_total=quantize_money(payload.igst_total),
                    cess_total=quantize_money(payload.cess_total),
                    tcs_amount=quantize_money(payload.tcs_amount),
                    round_off=quantize_money(payload.round_off),
                    grand_total=quantize_money(payload.grand_total),
                    paid_amount=Decimal("0.00"),
                    field_confidence=Decimal(f"{field_confidence:.4f}"),
                    validation_status=validation_status,
                    validation_issues=list(validation_issues),
                    workflow_status=workflow_status.value,
                    created_at=now,
                    updated_at=now,
                )
                .returning(accounting_invoices_table)
            )
        )
        .mappings()
        .one()
    )
    out = _row_to_accounting_invoice(row)
    if workflow_status == AccountingInvoiceWorkflowStatus.needs_review:
        await create_review_item(
            session,
            organization_id=organization_id,
            entity_type="accounting_invoice",
            entity_id=out.id,
            kind="invoice_validation_review",
            summary=(
                f"{out.direction.title()} {out.document_kind.value} "
                f"'{out.invoice_number}' requires human review."
            ),
            evidence={
                "validation_issues": out.validation_issues,
                "field_confidence": out.field_confidence,
                "currency": out.currency,
                "grand_total": str(out.grand_total),
            },
            suggested_action=(
                "Verify extracted amounts, GSTIN/RCM/currency, or duplicates and approve/correct."
            ),
        )
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="invoice.created",
        entity_type="accounting_invoice",
        entity_id=out.id,
        details={
            "invoice_number": out.invoice_number,
            "workflow_status": out.workflow_status.value,
            "validation_status": out.validation_status,
            "currency": out.currency,
            "grand_total": str(out.grand_total),
        },
    )
    return out


async def get_accounting_invoice(
    session: AsyncSession, *, organization_id: UUID, invoice_id: UUID, for_update: bool = False
) -> AccountingInvoiceOut | None:
    stmt = sa.select(accounting_invoices_table).where(
        accounting_invoices_table.c.id == invoice_id,
        accounting_invoices_table.c.organization_id == organization_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().first()
    return _row_to_accounting_invoice(row) if row is not None else None


async def get_accounting_invoice_by_extraction(
    session: AsyncSession, *, organization_id: UUID, extraction_id: UUID
) -> AccountingInvoiceOut | None:
    row = (
        (
            await session.execute(
                sa.select(accounting_invoices_table).where(
                    accounting_invoices_table.c.organization_id == organization_id,
                    accounting_invoices_table.c.extraction_id == extraction_id,
                    accounting_invoices_table.c.workflow_status
                    != AccountingInvoiceWorkflowStatus.voided.value,
                )
            )
        )
        .mappings()
        .first()
    )
    return _row_to_accounting_invoice(row) if row is not None else None


async def list_accounting_invoices(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str | None = None,
    direction: str | None = None,
    workflow_status: AccountingInvoiceWorkflowStatus | None = None,
    currency: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[AccountingInvoiceOut], int]:
    clauses: list[Any] = [accounting_invoices_table.c.organization_id == organization_id]
    if period is not None:
        clauses.append(accounting_invoices_table.c.period == period)
    if direction is not None:
        clauses.append(accounting_invoices_table.c.direction == direction)
    if workflow_status is not None:
        clauses.append(accounting_invoices_table.c.workflow_status == workflow_status.value)
    if currency is not None:
        clauses.append(accounting_invoices_table.c.currency == currency)

    total = int(
        (
            await session.execute(
                sa.select(sa.func.count()).select_from(accounting_invoices_table).where(*clauses)
            )
        ).scalar_one()
    )
    rows = (
        (
            await session.execute(
                sa.select(accounting_invoices_table)
                .where(*clauses)
                .order_by(
                    accounting_invoices_table.c.invoice_date.desc(),
                    accounting_invoices_table.c.created_at.desc(),
                )
                .limit(limit)
                .offset(offset)
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_accounting_invoice(r) for r in rows], total


async def update_accounting_invoice_fields(
    session: AsyncSession,
    *,
    organization_id: UUID,
    invoice_id: UUID,
    updates: dict[str, Any],
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
    event_type: str = "invoice.updated",
    audit_details: dict[str, Any] | None = None,
) -> AccountingInvoiceOut:
    updated = (
        (
            await session.execute(
                sa.update(accounting_invoices_table)
                .where(
                    accounting_invoices_table.c.id == invoice_id,
                    accounting_invoices_table.c.organization_id == organization_id,
                )
                .values(**updates, updated_at=utcnow())
                .returning(accounting_invoices_table)
            )
        )
        .mappings()
        .one()
    )
    out = _row_to_accounting_invoice(updated)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type=event_type,
        entity_type="accounting_invoice",
        entity_id=out.id,
        details=dict(audit_details or {}),
    )
    return out


async def apply_invoice_payment_delta(
    session: AsyncSession,
    *,
    organization_id: UUID,
    invoice_id: UUID,
    delta_amount: Decimal,
) -> AccountingInvoiceOut:
    inv = await get_accounting_invoice(
        session, organization_id=organization_id, invoice_id=invoice_id, for_update=True
    )
    if inv is None:
        raise NotFoundError(f"Invoice {invoice_id} was not found.")
    if inv.workflow_status in (
        AccountingInvoiceWorkflowStatus.draft,
        AccountingInvoiceWorkflowStatus.needs_review,
        AccountingInvoiceWorkflowStatus.voided,
    ):
        raise ConflictError(
            f"Invoice '{inv.invoice_number}' cannot receive payment allocation "
            f"in status '{inv.workflow_status.value}'."
        )
    new_paid = quantize_money(inv.paid_amount + delta_amount)
    if new_paid < Decimal("0.00") or new_paid > inv.grand_total:
        raise ConflictError(
            f"Payment allocation exceeds remaining invoice balance for '{inv.invoice_number}'."
        )
    if new_paid == Decimal("0.00"):
        new_status = AccountingInvoiceWorkflowStatus.posted
    elif new_paid < inv.grand_total:
        new_status = AccountingInvoiceWorkflowStatus.partially_paid
    else:
        new_status = AccountingInvoiceWorkflowStatus.paid

    updated = (
        (
            await session.execute(
                sa.update(accounting_invoices_table)
                .where(
                    accounting_invoices_table.c.id == invoice_id,
                    accounting_invoices_table.c.organization_id == organization_id,
                )
                .values(
                    paid_amount=new_paid,
                    workflow_status=new_status.value,
                    updated_at=utcnow(),
                )
                .returning(accounting_invoices_table)
            )
        )
        .mappings()
        .one()
    )
    return _row_to_accounting_invoice(updated)


# ---------------------------------------------------------------------------
# Expenses
# ---------------------------------------------------------------------------


def _row_to_expense(row: Mapping[str, Any]) -> ExpenseOut:
    return ExpenseOut(
        id=row["id"],
        organization_id=row["organization_id"],
        document_id=row["document_id"],
        extraction_id=row["extraction_id"],
        party_id=row["party_id"],
        vendor_name=row["vendor_name"],
        expense_date=row["expense_date"],
        period=row["period"],
        currency=row["currency"],
        expense_account_id=row["expense_account_id"],
        payment_account_id=row["payment_account_id"],
        taxable_amount=quantize_money(as_decimal(row["taxable_amount"])),
        cgst_amount=quantize_money(as_decimal(row["cgst_amount"])),
        sgst_amount=quantize_money(as_decimal(row["sgst_amount"])),
        igst_amount=quantize_money(as_decimal(row["igst_amount"])),
        cess_amount=quantize_money(as_decimal(row.get("cess_amount") or Decimal("0.00"))),
        round_off=quantize_money(as_decimal(row.get("round_off") or Decimal("0.00"))),
        total_amount=quantize_money(as_decimal(row["total_amount"])),
        expense_classification=ExpenseClassification(row["expense_classification"]),
        is_business_expense=bool(row["is_business_expense"]),
        category_confidence=float(row["category_confidence"]),
        workflow_status=ExpenseWorkflowStatus(row["workflow_status"]),
        posted_journal_id=row["posted_journal_id"],
        last_reversed_journal_id=row["last_reversed_journal_id"],
        last_reversal_journal_id=row["last_reversal_journal_id"],
        last_reversed_at=ensure_utc(row["last_reversed_at"]),
        reversal_count=int(row["reversal_count"]),
        notes=row["notes"],
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


async def insert_accounting_expense(
    session: AsyncSession,
    *,
    organization_id: UUID,
    payload: ExpenseCreate,
    extraction_id: UUID | None,
    workflow_status: ExpenseWorkflowStatus,
    review_reasons: list[str],
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> ExpenseOut:
    period = payload.period or derive_period_from_date(payload.expense_date)
    now = utcnow()
    expense_id = uuid4()
    row = (
        (
            await session.execute(
                sa.insert(accounting_expenses_table)
                .values(
                    id=expense_id,
                    organization_id=organization_id,
                    document_id=payload.document_id,
                    extraction_id=extraction_id,
                    party_id=payload.party_id,
                    vendor_name=payload.vendor_name.strip(),
                    expense_date=payload.expense_date,
                    period=period,
                    currency=payload.currency,
                    expense_account_id=payload.expense_account_id,
                    payment_account_id=payload.payment_account_id,
                    taxable_amount=quantize_money(payload.taxable_amount),
                    cgst_amount=quantize_money(payload.cgst_amount),
                    sgst_amount=quantize_money(payload.sgst_amount),
                    igst_amount=quantize_money(payload.igst_amount),
                    cess_amount=quantize_money(payload.cess_amount),
                    round_off=quantize_money(payload.round_off),
                    total_amount=quantize_money(payload.total_amount),
                    expense_classification=payload.expense_classification.value,
                    is_business_expense=payload.is_business_expense,
                    category_confidence=Decimal(f"{payload.category_confidence:.4f}"),
                    workflow_status=workflow_status.value,
                    notes=payload.notes,
                    created_at=now,
                    updated_at=now,
                )
                .returning(accounting_expenses_table)
            )
        )
        .mappings()
        .one()
    )
    out = _row_to_expense(row)
    if workflow_status == ExpenseWorkflowStatus.needs_review:
        await create_review_item(
            session,
            organization_id=organization_id,
            entity_type="accounting_expense",
            entity_id=out.id,
            kind="expense_classification_review",
            summary=(
                f"Expense for '{out.vendor_name}' ({out.currency} {out.total_amount}) "
                "requires classification/confidence review."
            ),
            evidence={
                "reasons": review_reasons,
                "classification": out.expense_classification.value,
                "category_confidence": out.category_confidence,
            },
            suggested_action=(
                "Confirm business vs personal classification and expense category account."
            ),
        )
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="expense.created",
        entity_type="accounting_expense",
        entity_id=out.id,
        details={
            "vendor_name": out.vendor_name,
            "classification": out.expense_classification.value,
            "is_business_expense": out.is_business_expense,
            "workflow_status": out.workflow_status.value,
        },
    )
    return out


async def get_accounting_expense(
    session: AsyncSession, *, organization_id: UUID, expense_id: UUID, for_update: bool = False
) -> ExpenseOut | None:
    stmt = sa.select(accounting_expenses_table).where(
        accounting_expenses_table.c.id == expense_id,
        accounting_expenses_table.c.organization_id == organization_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().first()
    return _row_to_expense(row) if row is not None else None


async def get_accounting_expense_by_extraction(
    session: AsyncSession,
    *,
    organization_id: UUID,
    extraction_id: UUID,
    include_rejected: bool = False,
) -> ExpenseOut | None:
    """Indexed single-row lookup of the active expense staged from a document extraction."""
    clauses: list[Any] = [
        accounting_expenses_table.c.organization_id == organization_id,
        accounting_expenses_table.c.extraction_id == extraction_id,
    ]
    if not include_rejected:
        clauses.append(
            accounting_expenses_table.c.workflow_status != ExpenseWorkflowStatus.rejected.value
        )
    row = (
        (
            await session.execute(
                sa.select(accounting_expenses_table)
                .where(*clauses)
                .order_by(
                    accounting_expenses_table.c.created_at.desc(),
                    accounting_expenses_table.c.id.desc(),
                )
                .limit(1)
            )
        )
        .mappings()
        .first()
    )
    return _row_to_expense(row) if row is not None else None


async def list_accounting_expenses(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str | None = None,
    workflow_status: ExpenseWorkflowStatus | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[ExpenseOut], int]:
    clauses: list[Any] = [accounting_expenses_table.c.organization_id == organization_id]
    if period is not None:
        clauses.append(accounting_expenses_table.c.period == period)
    if workflow_status is not None:
        clauses.append(accounting_expenses_table.c.workflow_status == workflow_status.value)

    total = int(
        (
            await session.execute(
                sa.select(sa.func.count()).select_from(accounting_expenses_table).where(*clauses)
            )
        ).scalar_one()
    )
    rows = (
        (
            await session.execute(
                sa.select(accounting_expenses_table)
                .where(*clauses)
                .order_by(accounting_expenses_table.c.expense_date.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_expense(r) for r in rows], total


async def update_accounting_expense_fields(
    session: AsyncSession,
    *,
    organization_id: UUID,
    expense_id: UUID,
    updates: dict[str, Any],
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
    event_type: str = "expense.updated",
    audit_details: dict[str, Any] | None = None,
) -> ExpenseOut:
    updated = (
        (
            await session.execute(
                sa.update(accounting_expenses_table)
                .where(
                    accounting_expenses_table.c.id == expense_id,
                    accounting_expenses_table.c.organization_id == organization_id,
                )
                .values(**updates, updated_at=utcnow())
                .returning(accounting_expenses_table)
            )
        )
        .mappings()
        .one()
    )
    out = _row_to_expense(updated)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type=event_type,
        entity_type="accounting_expense",
        entity_id=out.id,
        details=dict(audit_details or {}),
    )
    return out


# ---------------------------------------------------------------------------
# Cross-Domain LedgerReader & Keyset Pagination Queries
# ---------------------------------------------------------------------------


async def list_accounting_invoices_keyset(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str | None = None,
    currency: str | None = None,
    workflow_statuses: tuple[str, ...] | None = None,
    only_active_posted_journal: bool = False,
    only_with_posting_or_reversal_history: bool = False,
    only_unpaid: bool = False,
    page_size: int = 200,
) -> list[AccountingInvoiceOut]:
    """Fetch all matching accounting invoices via deterministic keyset pagination (no 500 cap)."""
    inv = accounting_invoices_table
    je = journal_entries_table
    base_clauses: list[Any] = [inv.c.organization_id == organization_id]
    if period is not None:
        base_clauses.append(inv.c.period == period)
    if currency is not None:
        base_clauses.append(inv.c.currency == currency)
    if workflow_statuses is not None:
        base_clauses.append(inv.c.workflow_status.in_(workflow_statuses))
    if only_unpaid:
        base_clauses.append(inv.c.paid_amount < inv.c.grand_total)
    if only_with_posting_or_reversal_history:
        base_clauses.append(
            sa.or_(
                inv.c.posted_journal_id.is_not(None),
                inv.c.reversal_count > 0,
            )
        )

    src: Any = inv
    if only_active_posted_journal:
        src = inv.join(
            je,
            sa.and_(
                je.c.id == inv.c.posted_journal_id,
                je.c.organization_id == inv.c.organization_id,
            ),
        )
        base_clauses.append(inv.c.posted_journal_id.is_not(None))
        base_clauses.append(je.c.status == JournalStatus.posted.value)

    results: list[AccountingInvoiceOut] = []
    cursor_date: date | None = None
    cursor_id: UUID | None = None
    batch = max(1, page_size)

    while True:
        clauses = list(base_clauses)
        if cursor_date is not None and cursor_id is not None:
            clauses.append(
                sa.or_(
                    inv.c.invoice_date > cursor_date,
                    sa.and_(inv.c.invoice_date == cursor_date, inv.c.id > cursor_id),
                )
            )
        stmt = (
            sa.select(inv)
            .select_from(src)
            .where(*clauses)
            .order_by(inv.c.invoice_date.asc(), inv.c.id.asc())
            .limit(batch)
        )
        rows = (await session.execute(stmt)).mappings().all()
        if not rows:
            break
        results.extend(_row_to_accounting_invoice(r) for r in rows)
        if len(rows) < batch:
            break
        cursor_date = rows[-1]["invoice_date"]
        cursor_id = rows[-1]["id"]
    return results


async def list_accounting_expenses_keyset(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str | None = None,
    currency: str | None = None,
    workflow_status: ExpenseWorkflowStatus | None = None,
    page_size: int = 200,
) -> list[ExpenseOut]:
    """Fetch all matching expenses via deterministic keyset pagination (no 500 cap)."""
    exp = accounting_expenses_table
    base_clauses: list[Any] = [exp.c.organization_id == organization_id]
    if period is not None:
        base_clauses.append(exp.c.period == period)
    if currency is not None:
        base_clauses.append(exp.c.currency == currency)
    if workflow_status is not None:
        base_clauses.append(exp.c.workflow_status == workflow_status.value)

    results: list[ExpenseOut] = []
    cursor_date: date | None = None
    cursor_id: UUID | None = None
    batch = max(1, page_size)

    while True:
        clauses = list(base_clauses)
        if cursor_date is not None and cursor_id is not None:
            clauses.append(
                sa.or_(
                    exp.c.expense_date > cursor_date,
                    sa.and_(exp.c.expense_date == cursor_date, exp.c.id > cursor_id),
                )
            )
        rows = (
            (
                await session.execute(
                    sa.select(exp)
                    .where(*clauses)
                    .order_by(exp.c.expense_date.asc(), exp.c.id.asc())
                    .limit(batch)
                )
            )
            .mappings()
            .all()
        )
        if not rows:
            break
        results.extend(_row_to_expense(r) for r in rows)
        if len(rows) < batch:
            break
        cursor_date = rows[-1]["expense_date"]
        cursor_id = rows[-1]["id"]
    return results


async def fetch_verified_period_status(
    session: AsyncSession, *, client_id: UUID, period: str
) -> PeriodStatus:
    period_row = await get_financial_period_by_code(
        session, organization_id=client_id, period_code=period
    )
    unprocessed_docs = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(documents_table)
                .where(
                    documents_table.c.organization_id == client_id,
                    documents_table.c.status.in_(
                        (DocumentStatus.uploaded.value, DocumentStatus.processing.value)
                    ),
                )
            )
        ).scalar_one()
    )
    pending_extractions = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(document_extractions_table)
                .where(
                    document_extractions_table.c.organization_id == client_id,
                    document_extractions_table.c.status.in_(
                        ("pending", "processing", "needs_review")
                    ),
                )
            )
        ).scalar_one()
    )
    pending_reviews = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(bookkeeping_review_items_table)
                .where(
                    bookkeeping_review_items_table.c.organization_id == client_id,
                    bookkeeping_review_items_table.c.status == "pending",
                )
            )
        ).scalar_one()
    )
    inv = accounting_invoices_table
    je = journal_entries_table
    posted_invoices = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(
                    inv.join(
                        je,
                        sa.and_(
                            je.c.id == inv.c.posted_journal_id,
                            je.c.organization_id == inv.c.organization_id,
                        ),
                    )
                )
                .where(
                    inv.c.organization_id == client_id,
                    inv.c.period == period,
                    inv.c.workflow_status.in_(("posted", "partially_paid", "paid")),
                    inv.c.posted_journal_id.is_not(None),
                    je.c.status == JournalStatus.posted.value,
                )
            )
        ).scalar_one()
    )
    posted_ledger_entries = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(
                    ledger_entries_table.join(
                        journal_entries_table,
                        sa.and_(
                            ledger_entries_table.c.journal_id == journal_entries_table.c.id,
                            ledger_entries_table.c.organization_id
                            == journal_entries_table.c.organization_id,
                        ),
                    )
                )
                .where(
                    ledger_entries_table.c.organization_id == client_id,
                    ledger_entries_table.c.period == period,
                    journal_entries_table.c.status.in_(POSTED_LEDGER_STATUSES),
                )
            )
        ).scalar_one()
    )
    is_closed = period_row is not None and period_row.status == FinancialPeriodStatus.closed
    is_verified_complete = (
        unprocessed_docs == 0 and pending_extractions == 0 and pending_reviews == 0
    )
    return PeriodStatus(
        client_id=client_id,
        period=period,
        has_period_record=period_row is not None,
        is_closed=is_closed,
        unprocessed_documents=unprocessed_docs + pending_extractions,
        pending_review_items=pending_reviews,
        posted_invoices=posted_invoices,
        posted_ledger_entries=posted_ledger_entries,
        is_verified_complete=is_verified_complete,
    )


async def list_bookkeeping_documents_keyset(
    session: AsyncSession,
    *,
    organization_id: UUID,
    kinds: frozenset[DocumentKind],
    page_size: int = 100,
) -> list[DocumentOut]:
    """List tenant documents deterministically using (created_at, id) keyset pagination."""
    doc = documents_table
    kind_values = tuple(sorted(k.value for k in kinds))
    results: list[DocumentOut] = []
    cursor_created_at: Any | None = None
    cursor_id: UUID | None = None
    batch = max(1, min(page_size, 500))

    while True:
        clauses: list[Any] = [
            doc.c.organization_id == organization_id,
            doc.c.kind.in_(kind_values),
        ]
        if cursor_created_at is not None and cursor_id is not None:
            clauses.append(
                sa.or_(
                    doc.c.created_at > cursor_created_at,
                    sa.and_(doc.c.created_at == cursor_created_at, doc.c.id > cursor_id),
                )
            )
        rows = (
            (
                await session.execute(
                    sa.select(
                        doc.c.id,
                        doc.c.organization_id,
                        doc.c.kind,
                        doc.c.storage_path,
                        doc.c.status,
                        doc.c.original_filename,
                        doc.c.content_type,
                        doc.c.size_bytes,
                        doc.c.uploaded_at,
                        doc.c.created_at,
                    )
                    .where(*clauses)
                    .order_by(doc.c.created_at.asc(), doc.c.id.asc())
                    .limit(batch)
                )
            )
            .mappings()
            .all()
        )
        if not rows:
            break
        for row in rows:
            results.append(
                DocumentOut(
                    id=row["id"] if isinstance(row["id"], UUID) else UUID(str(row["id"])),
                    client_id=(
                        row["organization_id"]
                        if isinstance(row["organization_id"], UUID)
                        else UUID(str(row["organization_id"]))
                    ),
                    kind=DocumentKind(row["kind"]),
                    storage_path=str(row["storage_path"]),
                    status=DocumentStatus(row["status"]),
                    original_filename=row["original_filename"],
                    content_type=row["content_type"],
                    size_bytes=int(row["size_bytes"]) if row["size_bytes"] is not None else None,
                    uploaded_at=ensure_utc(row["uploaded_at"]) or utcnow(),
                    download_url=None,
                )
            )
        if len(rows) < batch:
            break
        cursor_created_at = rows[-1]["created_at"]
        cursor_id = rows[-1]["id"]

    return results


async def list_active_period_currencies(
    session: AsyncSession, *, organization_id: UUID, period: str, primary_currency: str
) -> list[str]:
    """Return every distinct currency with ledger, invoice, expense, or bank activity in period."""
    found: set[str] = {primary_currency.strip().upper()}
    for stmt in (
        sa.select(journal_entries_table.c.currency)
        .distinct()
        .where(
            journal_entries_table.c.organization_id == organization_id,
            journal_entries_table.c.period == period,
        ),
        sa.select(accounting_invoices_table.c.currency)
        .distinct()
        .where(
            accounting_invoices_table.c.organization_id == organization_id,
            accounting_invoices_table.c.period == period,
        ),
        sa.select(accounting_expenses_table.c.currency)
        .distinct()
        .where(
            accounting_expenses_table.c.organization_id == organization_id,
            accounting_expenses_table.c.period == period,
        ),
        sa.select(bank_transactions_table.c.currency)
        .distinct()
        .where(
            bank_transactions_table.c.organization_id == organization_id,
            bank_transactions_table.c.period == period,
        ),
        sa.select(bank_accounts_table.c.currency)
        .distinct()
        .where(
            bank_accounts_table.c.organization_id == organization_id,
            bank_accounts_table.c.is_active.is_(True),
        ),
    ):
        for row in (await session.execute(stmt)).all():
            val = row[0]
            if val:
                found.add(str(val).strip().upper())

    ordered = [primary_currency.strip().upper()]
    ordered.extend(sorted(c for c in found if c != ordered[0]))
    return ordered


async def fetch_period_close_blocker_counts(
    session: AsyncSession, *, organization_id: UUID, period: str
) -> dict[str, Any]:
    """Read period-close readiness metrics including failed docs, draft journals, and bank GL."""
    failed_docs = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(documents_table)
                .where(
                    documents_table.c.organization_id == organization_id,
                    documents_table.c.status == DocumentStatus.failed.value,
                )
            )
        ).scalar_one()
    )
    failed_extractions = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(document_extractions_table)
                .where(
                    document_extractions_table.c.organization_id == organization_id,
                    document_extractions_table.c.status == "failed",
                )
            )
        ).scalar_one()
    )
    uploaded_or_processing = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(documents_table)
                .where(
                    documents_table.c.organization_id == organization_id,
                    documents_table.c.status.in_(
                        (DocumentStatus.uploaded.value, DocumentStatus.processing.value)
                    ),
                )
            )
        ).scalar_one()
    )
    unposted_journals = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(journal_entries_table)
                .where(
                    journal_entries_table.c.organization_id == organization_id,
                    journal_entries_table.c.period == period,
                    journal_entries_table.c.status.in_(
                        (
                            JournalStatus.draft.value,
                            JournalStatus.pending_review.value,
                            JournalStatus.approved.value,
                        )
                    ),
                )
            )
        ).scalar_one()
    )
    le = ledger_entries_table
    je = journal_entries_table
    gl_accts_with_period_activity = {
        row[0]
        for row in (
            await session.execute(
                sa.select(le.c.account_id)
                .distinct()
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
                    le.c.period == period,
                    je.c.status.in_(POSTED_LEDGER_STATUSES),
                )
            )
        ).all()
    }
    return {
        "failed_documents_count": failed_docs,
        "failed_extractions_count": failed_extractions,
        "uploaded_or_processing_documents_count": uploaded_or_processing,
        "unposted_journals_count": unposted_journals,
        "gl_account_ids_with_period_activity": gl_accts_with_period_activity,
    }
