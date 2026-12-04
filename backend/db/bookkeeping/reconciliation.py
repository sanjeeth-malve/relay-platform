"""SQLAlchemy Core repositories for Bookkeeping Phase 4 Bank Reconciliation."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from backend.db.bookkeeping.masters import (
    get_financial_period_by_code,
    record_audit_event,
    require_staff_role,
)
from backend.db.bookkeeping.tables import (
    accounting_expenses_table,
    accounts_table,
    acquire_org_advisory_lock,
    as_decimal,
    bank_accounts_table,
    bank_match_links_table,
    bank_statements_table,
    bank_transactions_table,
    bookkeeping_review_items_table,
    ensure_active_client_exists,
    ensure_utc,
    extract_pg_constraint_name,
    journal_entries_table,
    ledger_entries_table,
    reconciliation_sessions_table,
    utcnow,
)
from backend.rules.bookkeeping.accounting_rules import quantize_money
from backend.rules.bookkeeping.reconciliation_rules import NormalizedStatementRow
from backend.schemas.accounting import AccountType, FinancialPeriodStatus
from backend.schemas.reconciliation import (
    BankAccountCreate,
    BankAccountOut,
    BankAccountUpdate,
    BankMatchLinkOut,
    BankStatementOut,
    BankStatementSourceType,
    BankTransactionMatchStatus,
    BankTransactionOut,
    MatchKind,
    MatchTargetType,
    ReconciliationSessionOut,
    ReconciliationSessionStatus,
)
from backend.schemas.shared.enums import Role


def _row_to_bank_account(row: Mapping[str, Any]) -> BankAccountOut:
    return BankAccountOut(
        id=row["id"],
        organization_id=row["organization_id"],
        account_name=row["account_name"],
        bank_name=row["bank_name"],
        account_number_last4=row["account_number_last4"],
        ifsc_code=row["ifsc_code"],
        currency=row["currency"],
        gl_account_id=row["gl_account_id"],
        opening_balance=quantize_money(as_decimal(row["opening_balance"])),
        opening_balance_date=row["opening_balance_date"],
        is_active=bool(row["is_active"]),
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


def _row_to_statement(row: Mapping[str, Any]) -> BankStatementOut:
    open_bal = (
        quantize_money(as_decimal(row["statement_opening_balance"]))
        if row["statement_opening_balance"] is not None
        else None
    )
    close_bal = (
        quantize_money(as_decimal(row["statement_closing_balance"]))
        if row["statement_closing_balance"] is not None
        else None
    )
    return BankStatementOut(
        id=row["id"],
        organization_id=row["organization_id"],
        bank_account_id=row["bank_account_id"],
        source_type=BankStatementSourceType(row["source_type"]),
        document_id=row["document_id"],
        extraction_id=row["extraction_id"],
        file_sha256=row["file_sha256"],
        original_filename=row["original_filename"],
        period_start=row["period_start"],
        period_end=row["period_end"],
        currency=row["currency"],
        statement_opening_balance=open_bal,
        statement_closing_balance=close_bal,
        imported_count=int(row["imported_count"]),
        skipped_duplicate_count=int(row["skipped_duplicate_count"]),
        continuity_warnings=list(row["continuity_warnings"] or []),
        created_by=row["created_by"],
        created_at=ensure_utc(row["created_at"]) or utcnow(),
    )


def _row_to_bank_txn(row: Mapping[str, Any]) -> BankTransactionOut:
    amt = quantize_money(as_decimal(row["amount"]))
    matched = quantize_money(as_decimal(row["matched_amount"]))
    bal = quantize_money(as_decimal(row["balance"])) if row["balance"] is not None else None
    return BankTransactionOut(
        id=row["id"],
        organization_id=row["organization_id"],
        bank_account_id=row["bank_account_id"],
        statement_id=row["statement_id"],
        row_index=int(row["row_index"]),
        transaction_date=row["transaction_date"],
        value_date=row["value_date"],
        period=row["period"],
        narration=row["narration"],
        normalized_narration=row["normalized_narration"],
        reference=row["reference"],
        counterparty_name=row["counterparty_name"],
        direction=row["direction"],
        amount=amt,
        balance=bal,
        currency=row["currency"],
        dedup_fingerprint=row["dedup_fingerprint"],
        occurrence_index=int(row["occurrence_index"]),
        match_status=BankTransactionMatchStatus(row["match_status"]),
        matched_amount=matched,
        unmatched_amount=quantize_money(amt - matched),
        matched_invoice_id=row["matched_invoice_id"],
        adjustment_journal_id=row["adjustment_journal_id"],
        reconciled_session_id=row["reconciled_session_id"],
        is_reconciled=bool(row["is_reconciled"]),
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


def _row_to_match_link(row: Mapping[str, Any]) -> BankMatchLinkOut:
    return BankMatchLinkOut(
        id=row["id"],
        organization_id=row["organization_id"],
        bank_transaction_id=row["bank_transaction_id"],
        target_type=MatchTargetType(row["target_type"]),
        target_id=row["target_id"],
        allocated_amount=quantize_money(as_decimal(row["allocated_amount"])),
        match_kind=MatchKind(row["match_kind"]),
        confidence=float(row["confidence"]),
        match_reasons=list(row["match_reasons"] or []),
        settlement_journal_id=row["settlement_journal_id"],
        status=row["status"],
        created_by=row["created_by"],
        created_at=ensure_utc(row["created_at"]) or utcnow(),
    )


def _row_to_session(row: Mapping[str, Any]) -> ReconciliationSessionOut:
    return ReconciliationSessionOut(
        id=row["id"],
        organization_id=row["organization_id"],
        bank_account_id=row["bank_account_id"],
        period=row["period"],
        period_id=row["period_id"],
        statement_id=row["statement_id"],
        period_start=row["period_start"],
        period_end=row["period_end"],
        currency=row["currency"],
        statement_opening_balance=quantize_money(as_decimal(row["statement_opening_balance"])),
        statement_closing_balance=quantize_money(as_decimal(row["statement_closing_balance"])),
        book_closing_balance=quantize_money(as_decimal(row["book_closing_balance"])),
        reconciled_book_balance=quantize_money(as_decimal(row["reconciled_book_balance"])),
        difference_amount=quantize_money(as_decimal(row["difference_amount"])),
        status=ReconciliationSessionStatus(row["status"]),
        summary_snapshot=dict(row["summary_snapshot"] or {}),
        completed_at=ensure_utc(row["completed_at"]),
        completed_by=row["completed_by"],
        reopened_at=ensure_utc(row["reopened_at"]),
        reopened_by=row["reopened_by"],
        reopen_reason=row["reopen_reason"],
        created_by=row["created_by"],
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


# ---------------------------------------------------------------------------
# Bank Accounts
# ---------------------------------------------------------------------------


async def _validate_bank_gl_account_available(
    session: AsyncSession,
    *,
    organization_id: UUID,
    gl_account_id: UUID,
    currency: str,
    exclude_bank_account_id: UUID | None = None,
    implicit_default_1010: bool = False,
) -> Mapping[str, Any]:
    gl_row = (
        (
            await session.execute(
                sa.select(accounts_table).where(
                    accounts_table.c.id == gl_account_id,
                    accounts_table.c.organization_id == organization_id,
                )
            )
        )
        .mappings()
        .first()
    )
    if gl_row is None:
        raise NotFoundError(
            "Target bank GL account was not found in this organization (seed COA first)."
        )
    if not gl_row["is_active"]:
        raise ConflictError(f"GL account '{gl_row['code']}' is inactive.")
    if gl_row["account_type"] != AccountType.asset.value:
        raise BadRequestError(
            f"Bank account must map to an asset GL account, not '{gl_row['account_type']}'."
        )
    if gl_row["currency"] != currency:
        raise BadRequestError(
            f"GL account currency '{gl_row['currency']}' does not match '{currency}'."
        )

    clauses: list[Any] = [
        bank_accounts_table.c.organization_id == organization_id,
        bank_accounts_table.c.gl_account_id == gl_account_id,
        bank_accounts_table.c.is_active.is_(True),
    ]
    if exclude_bank_account_id is not None:
        clauses.append(bank_accounts_table.c.id != exclude_bank_account_id)
    existing_link = (
        (
            await session.execute(
                sa.select(bank_accounts_table.c.id, bank_accounts_table.c.account_name).where(
                    *clauses
                )
            )
        )
        .mappings()
        .first()
    )
    if existing_link is not None:
        if implicit_default_1010:
            raise ConflictError(
                f"Default bank GL account '{gl_row['code']}' is already linked to active bank "
                f"account '{existing_link['account_name']}'. Create and supply a dedicated asset "
                "gl_account_id for this bank account."
            )
        raise ConflictError(
            f"GL account '{gl_row['code']} {gl_row['name']}' is already linked to active bank "
            f"account '{existing_link['account_name']}'."
        )
    return gl_row


async def create_bank_account(
    session: AsyncSession,
    *,
    organization_id: UUID,
    payload: BankAccountCreate,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> BankAccountOut:
    require_staff_role(actor_role, "create bank accounts")
    await ensure_active_client_exists(session, organization_id)
    await acquire_org_advisory_lock(
        session, namespace="bank_accounts", organization_id=organization_id
    )

    implicit_default = False
    if payload.gl_account_id is not None:
        target_gl_id = payload.gl_account_id
    else:
        default_row = (
            (
                await session.execute(
                    sa.select(accounts_table.c.id).where(
                        accounts_table.c.organization_id == organization_id,
                        accounts_table.c.code == "1010",
                    )
                )
            )
            .mappings()
            .first()
        )
        if default_row is None:
            raise NotFoundError(
                "Target bank GL account was not found in this organization (seed COA first)."
            )
        target_gl_id = default_row["id"]
        implicit_default = True

    gl_row = await _validate_bank_gl_account_available(
        session,
        organization_id=organization_id,
        gl_account_id=target_gl_id,
        currency=payload.currency,
        implicit_default_1010=implicit_default,
    )

    now = utcnow()
    bank_acct_id = uuid4()
    try:
        row = (
            (
                await session.execute(
                    sa.insert(bank_accounts_table)
                    .values(
                        id=bank_acct_id,
                        organization_id=organization_id,
                        account_name=payload.account_name,
                        bank_name=payload.bank_name,
                        account_number_last4=payload.account_number_last4,
                        ifsc_code=payload.ifsc_code,
                        currency=payload.currency,
                        gl_account_id=gl_row["id"],
                        opening_balance=quantize_money(payload.opening_balance),
                        opening_balance_date=payload.opening_balance_date,
                        is_active=True,
                        created_at=now,
                        updated_at=now,
                    )
                    .returning(bank_accounts_table)
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError as exc:
        constraint = extract_pg_constraint_name(exc)
        if constraint == "uq_bank_accounts_org_identity":
            raise ConflictError(
                f"Bank account '{payload.bank_name}' ending {payload.account_number_last4} "
                f"({payload.currency}) already exists."
            ) from exc
        if constraint == "uq_bank_accounts_org_gl_active":
            raise ConflictError(
                "Target GL account is already linked to another active bank account."
            ) from exc
        raise

    out = _row_to_bank_account(row)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="bank_account.created",
        entity_type="bank_account",
        entity_id=out.id,
        details={
            "bank_name": out.bank_name,
            "last4": out.account_number_last4,
            "currency": out.currency,
        },
    )
    return out


async def get_bank_account(
    session: AsyncSession, *, organization_id: UUID, bank_account_id: UUID
) -> BankAccountOut | None:
    row = (
        (
            await session.execute(
                sa.select(bank_accounts_table).where(
                    bank_accounts_table.c.id == bank_account_id,
                    bank_accounts_table.c.organization_id == organization_id,
                )
            )
        )
        .mappings()
        .first()
    )
    return _row_to_bank_account(row) if row is not None else None


async def list_bank_accounts(
    session: AsyncSession, *, organization_id: UUID, active_only: bool = False
) -> list[BankAccountOut]:
    clauses = [bank_accounts_table.c.organization_id == organization_id]
    if active_only:
        clauses.append(bank_accounts_table.c.is_active.is_(True))
    rows = (
        (
            await session.execute(
                sa.select(bank_accounts_table)
                .where(*clauses)
                .order_by(bank_accounts_table.c.created_at.asc())
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_bank_account(r) for r in rows]


async def update_bank_account(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_account_id: UUID,
    payload: BankAccountUpdate,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> BankAccountOut:
    require_staff_role(actor_role, "update bank accounts")
    await acquire_org_advisory_lock(
        session, namespace="bank_accounts", organization_id=organization_id
    )
    row = (
        (
            await session.execute(
                sa.select(bank_accounts_table)
                .where(
                    bank_accounts_table.c.id == bank_account_id,
                    bank_accounts_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Bank account {bank_account_id} was not found.")

    updates: dict[str, Any] = {}
    if payload.account_name is not None:
        updates["account_name"] = payload.account_name
    if payload.bank_name is not None:
        updates["bank_name"] = payload.bank_name
    if payload.ifsc_code is not None:
        updates["ifsc_code"] = payload.ifsc_code

    target_gl_id = row["gl_account_id"]
    target_active = bool(row["is_active"])
    if payload.gl_account_id is not None and payload.gl_account_id != row["gl_account_id"]:
        txn_cnt = int(
            (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(bank_transactions_table)
                    .where(
                        bank_transactions_table.c.organization_id == organization_id,
                        bank_transactions_table.c.bank_account_id == bank_account_id,
                    )
                )
            ).scalar_one()
        )
        sess_cnt = int(
            (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(reconciliation_sessions_table)
                    .where(
                        reconciliation_sessions_table.c.organization_id == organization_id,
                        reconciliation_sessions_table.c.bank_account_id == bank_account_id,
                    )
                )
            ).scalar_one()
        )
        if txn_cnt > 0 or sess_cnt > 0:
            raise ConflictError(
                "Cannot reassign gl_account_id after bank transactions or reconciliation sessions "
                "have been recorded for this bank account."
            )
        target_gl_id = payload.gl_account_id
        updates["gl_account_id"] = target_gl_id

    if payload.is_active is not None:
        target_active = payload.is_active
        updates["is_active"] = target_active

    if target_active and ("gl_account_id" in updates or (payload.is_active is True)):
        await _validate_bank_gl_account_available(
            session,
            organization_id=organization_id,
            gl_account_id=target_gl_id,
            currency=row["currency"],
            exclude_bank_account_id=bank_account_id,
        )

    if not updates:
        return _row_to_bank_account(row)

    updates["updated_at"] = utcnow()
    try:
        updated = (
            (
                await session.execute(
                    sa.update(bank_accounts_table)
                    .where(
                        bank_accounts_table.c.id == bank_account_id,
                        bank_accounts_table.c.organization_id == organization_id,
                    )
                    .values(**updates)
                    .returning(bank_accounts_table)
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError as exc:
        constraint = extract_pg_constraint_name(exc)
        if constraint == "uq_bank_accounts_org_gl_active":
            raise ConflictError(
                "Target GL account is already linked to another active bank account."
            ) from exc
        raise

    out = _row_to_bank_account(updated)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="bank_account.updated",
        entity_type="bank_account",
        entity_id=out.id,
        details={"changed_fields": sorted(k for k in updates if k != "updated_at")},
    )
    return out


# ---------------------------------------------------------------------------
# Statements & Bank Transactions
# ---------------------------------------------------------------------------


async def get_statement_by_sha(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_account_id: UUID,
    file_sha256: str,
) -> BankStatementOut | None:
    row = (
        (
            await session.execute(
                sa.select(bank_statements_table).where(
                    bank_statements_table.c.organization_id == organization_id,
                    bank_statements_table.c.bank_account_id == bank_account_id,
                    bank_statements_table.c.file_sha256 == file_sha256,
                )
            )
        )
        .mappings()
        .first()
    )
    return _row_to_statement(row) if row is not None else None


async def get_statement_by_extraction(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_account_id: UUID,
    extraction_id: UUID,
) -> BankStatementOut | None:
    row = (
        (
            await session.execute(
                sa.select(bank_statements_table).where(
                    bank_statements_table.c.organization_id == organization_id,
                    bank_statements_table.c.bank_account_id == bank_account_id,
                    bank_statements_table.c.extraction_id == extraction_id,
                )
            )
        )
        .mappings()
        .first()
    )
    return _row_to_statement(row) if row is not None else None


async def list_transactions_for_statement(
    session: AsyncSession, *, organization_id: UUID, statement_id: UUID
) -> list[BankTransactionOut]:
    rows = (
        (
            await session.execute(
                sa.select(bank_transactions_table)
                .where(
                    bank_transactions_table.c.organization_id == organization_id,
                    bank_transactions_table.c.statement_id == statement_id,
                )
                .order_by(bank_transactions_table.c.row_index.asc())
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_bank_txn(r) for r in rows]


async def persist_statement_and_dedup_transactions(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_account_id: UUID,
    source_type: BankStatementSourceType,
    document_id: UUID | None,
    extraction_id: UUID | None,
    file_sha256: str | None,
    original_filename: str | None,
    period_start: date | None,
    period_end: date | None,
    currency: str,
    opening_balance: Decimal | None,
    closing_balance: Decimal | None,
    warnings: list[str],
    normalized_rows: list[NormalizedStatementRow],
    actor_user_id: UUID | None,
    actor_role: str | None,
) -> tuple[BankStatementOut, list[BankTransactionOut]]:
    """Persist statement header and insert only unseen `(fingerprint, occurrence_index)` txns."""
    await acquire_org_advisory_lock(
        session, namespace="bank_statement_import", organization_id=organization_id
    )

    fingerprints = sorted({row.dedup_fingerprint for row in normalized_rows})
    existing_keys: set[tuple[str, int]] = set()
    if fingerprints:
        existing_rows = (
            await session.execute(
                sa.select(
                    bank_transactions_table.c.dedup_fingerprint,
                    bank_transactions_table.c.occurrence_index,
                ).where(
                    bank_transactions_table.c.organization_id == organization_id,
                    bank_transactions_table.c.bank_account_id == bank_account_id,
                    bank_transactions_table.c.dedup_fingerprint.in_(fingerprints),
                )
            )
        ).all()
        existing_keys = {(str(r[0]), int(r[1])) for r in existing_rows}

    # Assign monotonic occurrence_index within THIS batch per fingerprint:
    # Overlapping re-imports produce identical (fingerprint, 1..k) and skip cleanly,
    # while two legitimate identical same-day payments in the same batch get (fp, 1) and (fp, 2).
    batch_counts: dict[str, int] = {}
    to_insert_rows: list[tuple[NormalizedStatementRow, int]] = []
    skipped_duplicates = 0
    for row in normalized_rows:
        occ = batch_counts.get(row.dedup_fingerprint, 0) + 1
        batch_counts[row.dedup_fingerprint] = occ
        if (row.dedup_fingerprint, occ) in existing_keys:
            skipped_duplicates += 1
        else:
            existing_keys.add((row.dedup_fingerprint, occ))
            to_insert_rows.append((row, occ))

    if to_insert_rows:
        new_dates = [norm.transaction_date for norm, _ in to_insert_rows]
        min_d, max_d = min(new_dates), max(new_dates)
        completed_overlap = (
            (
                await session.execute(
                    sa.select(
                        reconciliation_sessions_table.c.id,
                        reconciliation_sessions_table.c.period,
                    ).where(
                        reconciliation_sessions_table.c.organization_id == organization_id,
                        reconciliation_sessions_table.c.bank_account_id == bank_account_id,
                        reconciliation_sessions_table.c.status
                        == ReconciliationSessionStatus.completed.value,
                        reconciliation_sessions_table.c.period_start <= max_d,
                        reconciliation_sessions_table.c.period_end >= min_d,
                    )
                )
            )
            .mappings()
            .first()
        )
        if completed_overlap is not None:
            raise ConflictError(
                f"Cannot import {len(to_insert_rows)} unseen transaction(s) overlapping completed "
                f"reconciliation session for period '{completed_overlap['period']}'; "
                "reopen the reconciliation session first."
            )

    now = utcnow()
    statement_id = uuid4()
    stmt_row = (
        (
            await session.execute(
                sa.insert(bank_statements_table)
                .values(
                    id=statement_id,
                    organization_id=organization_id,
                    bank_account_id=bank_account_id,
                    source_type=source_type.value,
                    document_id=document_id,
                    extraction_id=extraction_id,
                    file_sha256=file_sha256,
                    original_filename=original_filename,
                    period_start=period_start,
                    period_end=period_end,
                    currency=currency,
                    statement_opening_balance=opening_balance,
                    statement_closing_balance=closing_balance,
                    imported_count=len(to_insert_rows),
                    skipped_duplicate_count=skipped_duplicates,
                    continuity_warnings=list(warnings),
                    created_by=actor_user_id,
                    created_at=now,
                )
                .returning(bank_statements_table)
            )
        )
        .mappings()
        .one()
    )

    inserted_txns: list[BankTransactionOut] = []
    if to_insert_rows:
        values = [
            {
                "id": uuid4(),
                "organization_id": organization_id,
                "bank_account_id": bank_account_id,
                "statement_id": statement_id,
                "row_index": norm.row_index,
                "transaction_date": norm.transaction_date,
                "value_date": norm.value_date,
                "period": norm.period,
                "narration": norm.narration,
                "normalized_narration": norm.normalized_narration,
                "reference": norm.reference,
                "counterparty_name": norm.counterparty_name,
                "direction": norm.direction,
                "amount": quantize_money(norm.amount),
                "balance": quantize_money(norm.balance) if norm.balance is not None else None,
                "currency": norm.currency,
                "raw_row_json": norm.raw_row_json,
                "dedup_fingerprint": norm.dedup_fingerprint,
                "occurrence_index": occ,
                "match_status": BankTransactionMatchStatus.unmatched.value,
                "matched_amount": Decimal("0.00"),
                "matched_invoice_id": None,
                "adjustment_journal_id": None,
                "reconciled_session_id": None,
                "is_reconciled": False,
                "created_at": now,
                "updated_at": now,
            }
            for norm, occ in to_insert_rows
        ]
        inserted_rows = (
            (
                await session.execute(
                    sa.insert(bank_transactions_table)
                    .values(values)
                    .returning(bank_transactions_table)
                )
            )
            .mappings()
            .all()
        )
        inserted_txns = [_row_to_bank_txn(r) for r in inserted_rows]

    stmt_out = _row_to_statement(stmt_row)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="bank_statement.imported",
        entity_type="bank_statement",
        entity_id=stmt_out.id,
        details={
            "source_type": stmt_out.source_type.value,
            "imported_count": stmt_out.imported_count,
            "skipped_duplicate_count": stmt_out.skipped_duplicate_count,
            "warnings_count": len(stmt_out.continuity_warnings),
        },
    )
    return stmt_out, inserted_txns


async def get_bank_transaction(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_transaction_id: UUID,
    for_update: bool = False,
) -> BankTransactionOut | None:
    stmt = sa.select(bank_transactions_table).where(
        bank_transactions_table.c.id == bank_transaction_id,
        bank_transactions_table.c.organization_id == organization_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().first()
    return _row_to_bank_txn(row) if row is not None else None


async def list_bank_transactions(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_account_id: UUID | None = None,
    period: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    match_status: BankTransactionMatchStatus | None = None,
    limit: int = 200,
    offset: int = 0,
) -> tuple[list[BankTransactionOut], int]:
    clauses: list[Any] = [bank_transactions_table.c.organization_id == organization_id]
    if bank_account_id is not None:
        clauses.append(bank_transactions_table.c.bank_account_id == bank_account_id)
    if period is not None:
        clauses.append(bank_transactions_table.c.period == period)
    if date_from is not None:
        clauses.append(bank_transactions_table.c.transaction_date >= date_from)
    if date_to is not None:
        clauses.append(bank_transactions_table.c.transaction_date <= date_to)
    if match_status is not None:
        clauses.append(bank_transactions_table.c.match_status == match_status.value)

    total = int(
        (
            await session.execute(
                sa.select(sa.func.count()).select_from(bank_transactions_table).where(*clauses)
            )
        ).scalar_one()
    )
    rows = (
        (
            await session.execute(
                sa.select(bank_transactions_table)
                .where(*clauses)
                .order_by(
                    bank_transactions_table.c.transaction_date.asc(),
                    bank_transactions_table.c.row_index.asc(),
                )
                .limit(limit)
                .offset(offset)
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_bank_txn(r) for r in rows], total


async def list_bank_transactions_keyset(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_account_id: UUID,
    period: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    match_statuses: tuple[BankTransactionMatchStatus, ...] | None = None,
    page_size: int = 200,
) -> list[BankTransactionOut]:
    """Fetch all matching bank transactions deterministically using keyset pagination."""
    bt = bank_transactions_table
    base_clauses: list[Any] = [
        bt.c.organization_id == organization_id,
        bt.c.bank_account_id == bank_account_id,
    ]
    if period is not None:
        base_clauses.append(bt.c.period == period)
    if date_from is not None:
        base_clauses.append(bt.c.transaction_date >= date_from)
    if date_to is not None:
        base_clauses.append(bt.c.transaction_date <= date_to)
    if match_statuses is not None:
        base_clauses.append(bt.c.match_status.in_([s.value for s in match_statuses]))

    results: list[BankTransactionOut] = []
    cursor: tuple[date, int, UUID] | None = None
    batch = max(1, page_size)

    while True:
        clauses = list(base_clauses)
        if cursor is not None:
            c_date, c_idx, c_id = cursor
            clauses.append(
                sa.or_(
                    bt.c.transaction_date > c_date,
                    sa.and_(bt.c.transaction_date == c_date, bt.c.row_index > c_idx),
                    sa.and_(
                        bt.c.transaction_date == c_date,
                        bt.c.row_index == c_idx,
                        bt.c.id > c_id,
                    ),
                )
            )
        rows = (
            (
                await session.execute(
                    sa.select(bt)
                    .where(*clauses)
                    .order_by(bt.c.transaction_date.asc(), bt.c.row_index.asc(), bt.c.id.asc())
                    .limit(batch)
                )
            )
            .mappings()
            .all()
        )
        if not rows:
            break
        results.extend(_row_to_bank_txn(r) for r in rows)
        if len(rows) < batch:
            break
        last = rows[-1]
        cursor = (last["transaction_date"], int(last["row_index"]), last["id"])
    return results


async def summarize_bank_transactions_for_window(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_account_id: UUID,
    period_start: date,
    period_end: date,
) -> dict[str, Any]:
    """Compute exact counts and matched/unmatched sums in SQL across unlimited transactions."""
    bt = bank_transactions_table
    rows = (
        (
            await session.execute(
                sa.select(
                    bt.c.match_status,
                    sa.func.count().label("cnt"),
                    sa.func.coalesce(sa.func.sum(bt.c.matched_amount), 0).label("matched_sum"),
                    sa.func.coalesce(sa.func.sum(bt.c.amount - bt.c.matched_amount), 0).label(
                        "unmatched_sum"
                    ),
                )
                .where(
                    bt.c.organization_id == organization_id,
                    bt.c.bank_account_id == bank_account_id,
                    bt.c.transaction_date >= period_start,
                    bt.c.transaction_date <= period_end,
                )
                .group_by(bt.c.match_status)
            )
        )
        .mappings()
        .all()
    )
    counts: dict[str, int] = {s.value: 0 for s in BankTransactionMatchStatus}
    total = 0
    matched_stmt_total = Decimal("0.00")
    unmatched_stmt_total = Decimal("0.00")
    for row in rows:
        status_val = str(row["match_status"])
        cnt = int(row["cnt"])
        total += cnt
        counts[status_val] = cnt
        if status_val in (
            BankTransactionMatchStatus.matched.value,
            BankTransactionMatchStatus.adjusted.value,
            BankTransactionMatchStatus.partially_matched.value,
        ):
            matched_stmt_total = quantize_money(matched_stmt_total + as_decimal(row["matched_sum"]))
        if status_val in (
            BankTransactionMatchStatus.unmatched.value,
            BankTransactionMatchStatus.suspicious.value,
            BankTransactionMatchStatus.ambiguous.value,
            BankTransactionMatchStatus.partially_matched.value,
        ):
            unmatched_stmt_total = quantize_money(
                unmatched_stmt_total + as_decimal(row["unmatched_sum"])
            )
    return {
        "total": total,
        "counts": counts,
        "matched_statement_total": matched_stmt_total,
        "unmatched_statement_total": unmatched_stmt_total,
    }


async def update_bank_transaction_match_state(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_transaction_id: UUID,
    match_status: BankTransactionMatchStatus,
    matched_amount: Decimal,
    matched_invoice_id: UUID | None = None,
    adjustment_journal_id: UUID | None = None,
) -> BankTransactionOut:
    updated = (
        (
            await session.execute(
                sa.update(bank_transactions_table)
                .where(
                    bank_transactions_table.c.id == bank_transaction_id,
                    bank_transactions_table.c.organization_id == organization_id,
                )
                .values(
                    match_status=match_status.value,
                    matched_amount=quantize_money(matched_amount),
                    matched_invoice_id=matched_invoice_id,
                    adjustment_journal_id=adjustment_journal_id,
                    updated_at=utcnow(),
                )
                .returning(bank_transactions_table)
            )
        )
        .mappings()
        .one()
    )
    return _row_to_bank_txn(updated)


# ---------------------------------------------------------------------------
# Match Links
# ---------------------------------------------------------------------------


async def insert_match_link(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_transaction_id: UUID,
    target_type: MatchTargetType,
    target_id: UUID,
    allocated_amount: Decimal,
    match_kind: MatchKind,
    confidence: float,
    match_reasons: list[str],
    settlement_journal_id: UUID | None,
    created_by: UUID | None,
    link_id: UUID | None = None,
) -> BankMatchLinkOut:
    row = (
        (
            await session.execute(
                sa.insert(bank_match_links_table)
                .values(
                    id=link_id or uuid4(),
                    organization_id=organization_id,
                    bank_transaction_id=bank_transaction_id,
                    target_type=target_type.value,
                    target_id=target_id,
                    allocated_amount=quantize_money(allocated_amount),
                    match_kind=match_kind.value,
                    confidence=Decimal(f"{confidence:.4f}"),
                    match_reasons=list(match_reasons),
                    settlement_journal_id=settlement_journal_id,
                    status="active",
                    created_by=created_by,
                    created_at=utcnow(),
                )
                .returning(bank_match_links_table)
            )
        )
        .mappings()
        .one()
    )
    return _row_to_match_link(row)


async def resolve_pending_reviews_for_bank_transaction(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_transaction_id: UUID,
    decided_by: UUID,
    resolution_notes: str,
) -> None:
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    now = utcnow()
    await session.execute(
        sa.update(bookkeeping_review_items_table)
        .where(
            bookkeeping_review_items_table.c.organization_id == organization_id,
            bookkeeping_review_items_table.c.entity_type == "bank_transaction",
            bookkeeping_review_items_table.c.entity_id == bank_transaction_id,
            bookkeeping_review_items_table.c.status == "pending",
        )
        .values(
            status="approved",
            decision={"notes": resolution_notes},
            decided_by=decided_by,
            decided_at=now,
            updated_at=now,
        )
    )


async def list_active_links_for_transaction(
    session: AsyncSession, *, organization_id: UUID, bank_transaction_id: UUID
) -> list[BankMatchLinkOut]:
    rows = (
        (
            await session.execute(
                sa.select(bank_match_links_table).where(
                    bank_match_links_table.c.organization_id == organization_id,
                    bank_match_links_table.c.bank_transaction_id == bank_transaction_id,
                    bank_match_links_table.c.status == "active",
                )
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_match_link(r) for r in rows]


async def sum_active_links_for_target(
    session: AsyncSession,
    *,
    organization_id: UUID,
    target_type: MatchTargetType,
    target_id: UUID,
) -> Decimal:
    total = (
        await session.execute(
            sa.select(
                sa.func.coalesce(sa.func.sum(bank_match_links_table.c.allocated_amount), 0)
            ).where(
                bank_match_links_table.c.organization_id == organization_id,
                bank_match_links_table.c.target_type == target_type.value,
                bank_match_links_table.c.target_id == target_id,
                bank_match_links_table.c.status == "active",
            )
        )
    ).scalar_one()
    return quantize_money(as_decimal(total))


async def sum_active_links_by_target_type(
    session: AsyncSession,
    *,
    organization_id: UUID,
    target_type: MatchTargetType,
) -> dict[UUID, Decimal]:
    """Aggregate active allocated amounts per target_id in one SQL GROUP BY query."""
    bml = bank_match_links_table
    rows = (
        await session.execute(
            sa.select(
                bml.c.target_id,
                sa.func.coalesce(sa.func.sum(bml.c.allocated_amount), 0),
            )
            .where(
                bml.c.organization_id == organization_id,
                bml.c.target_type == target_type.value,
                bml.c.status == "active",
            )
            .group_by(bml.c.target_id)
        )
    ).all()
    return {r[0]: quantize_money(as_decimal(r[1])) for r in rows}


async def fetch_expense_payment_credit_accounts(
    session: AsyncSession,
    *,
    organization_id: UUID,
    journal_ids: list[UUID],
) -> dict[UUID, set[UUID]]:
    """Return credited GL account_id sets keyed by posted journal_id for payment verification."""
    if not journal_ids:
        return {}
    le = ledger_entries_table
    je = journal_entries_table
    result: dict[UUID, set[UUID]] = {}
    for start in range(0, len(journal_ids), 200):
        chunk = journal_ids[start : start + 200]
        rows = (
            await session.execute(
                sa.select(le.c.journal_id, le.c.account_id)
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
                    le.c.journal_id.in_(chunk),
                    je.c.status == "posted",
                    le.c.credit > Decimal("0.00"),
                )
            )
        ).all()
        for jid, acct_id in rows:
            result.setdefault(jid, set()).add(acct_id)
    return result


async def mark_match_link_reversed(
    session: AsyncSession,
    *,
    organization_id: UUID,
    link_id: UUID,
    actor_user_id: UUID | None,
) -> None:
    await session.execute(
        sa.update(bank_match_links_table)
        .where(
            bank_match_links_table.c.id == link_id,
            bank_match_links_table.c.organization_id == organization_id,
            bank_match_links_table.c.status == "active",
        )
        .values(status="reversed", reversed_at=utcnow(), reversed_by=actor_user_id)
    )


async def list_linked_journal_ids_for_org(
    session: AsyncSession, *, organization_id: UUID
) -> set[UUID]:
    link_rows = (
        await session.execute(
            sa.select(
                bank_match_links_table.c.target_type,
                bank_match_links_table.c.target_id,
                bank_match_links_table.c.settlement_journal_id,
            ).where(
                bank_match_links_table.c.organization_id == organization_id,
                bank_match_links_table.c.status == "active",
            )
        )
    ).all()
    linked: set[UUID] = set()
    expense_ids: list[UUID] = []
    for ttype, tid, s_jid in link_rows:
        if ttype == MatchTargetType.journal_entry.value and tid is not None:
            linked.add(tid)
        elif ttype == MatchTargetType.expense.value and tid is not None:
            expense_ids.append(tid)
        if s_jid is not None:
            linked.add(s_jid)

    if expense_ids:
        for start in range(0, len(expense_ids), 200):
            chunk = expense_ids[start : start + 200]
            exp_jids = (
                await session.execute(
                    sa.select(accounting_expenses_table.c.posted_journal_id).where(
                        accounting_expenses_table.c.organization_id == organization_id,
                        accounting_expenses_table.c.id.in_(chunk),
                        accounting_expenses_table.c.posted_journal_id.is_not(None),
                    )
                )
            ).all()
            for (exp_jid,) in exp_jids:
                if exp_jid is not None:
                    linked.add(exp_jid)
    return linked


def not_linked_bank_journal_clause(*, organization_id: UUID, journal_id_col: Any) -> Any:
    """SQL NOT EXISTS predicate excluding any journal already linked via active bank_match_links."""
    bml = bank_match_links_table
    exp = accounting_expenses_table
    direct_or_settlement = sa.exists(
        sa.select(bml.c.id).where(
            bml.c.organization_id == organization_id,
            bml.c.status == "active",
            sa.or_(
                bml.c.settlement_journal_id == journal_id_col,
                sa.and_(
                    bml.c.target_type == MatchTargetType.journal_entry.value,
                    bml.c.target_id == journal_id_col,
                ),
            ),
        )
    )
    expense_linked = sa.exists(
        sa.select(bml.c.id)
        .select_from(
            bml.join(
                exp,
                sa.and_(
                    exp.c.id == bml.c.target_id,
                    exp.c.organization_id == bml.c.organization_id,
                ),
            )
        )
        .where(
            bml.c.organization_id == organization_id,
            bml.c.status == "active",
            bml.c.target_type == MatchTargetType.expense.value,
            exp.c.posted_journal_id == journal_id_col,
        )
    )
    return ~sa.or_(direct_or_settlement, expense_linked)


# ---------------------------------------------------------------------------
# Reconciliation Sessions & Unlinked GL Analysis
# ---------------------------------------------------------------------------


async def create_reconciliation_session_row(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_account_id: UUID,
    period: str,
    period_id: UUID,
    statement_id: UUID | None,
    period_start: date,
    period_end: date,
    currency: str,
    statement_opening_balance: Decimal,
    statement_closing_balance: Decimal,
    book_closing_balance: Decimal,
    reconciled_book_balance: Decimal,
    difference_amount: Decimal,
    status: ReconciliationSessionStatus,
    summary_snapshot: dict[str, Any],
    created_by: UUID | None,
) -> ReconciliationSessionOut:
    now = utcnow()
    row_id = uuid4()
    try:
        row = (
            (
                await session.execute(
                    sa.insert(reconciliation_sessions_table)
                    .values(
                        id=row_id,
                        organization_id=organization_id,
                        bank_account_id=bank_account_id,
                        period=period,
                        period_id=period_id,
                        statement_id=statement_id,
                        period_start=period_start,
                        period_end=period_end,
                        currency=currency,
                        statement_opening_balance=quantize_money(statement_opening_balance),
                        statement_closing_balance=quantize_money(statement_closing_balance),
                        book_closing_balance=quantize_money(book_closing_balance),
                        reconciled_book_balance=quantize_money(reconciled_book_balance),
                        difference_amount=quantize_money(difference_amount),
                        status=status.value,
                        summary_snapshot=dict(summary_snapshot),
                        created_by=created_by,
                        created_at=now,
                        updated_at=now,
                    )
                    .returning(reconciliation_sessions_table)
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError as exc:
        constraint = extract_pg_constraint_name(exc)
        if constraint == "uq_reconciliation_sessions_org_acct_period":
            raise ConflictError(
                f"A reconciliation session already exists for bank account {bank_account_id} "
                f"and period '{period}'."
            ) from exc
        raise
    return _row_to_session(row)


async def get_reconciliation_session(
    session: AsyncSession,
    *,
    organization_id: UUID,
    session_id: UUID,
    for_update: bool = False,
) -> ReconciliationSessionOut | None:
    stmt = sa.select(reconciliation_sessions_table).where(
        reconciliation_sessions_table.c.id == session_id,
        reconciliation_sessions_table.c.organization_id == organization_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().first()
    return _row_to_session(row) if row is not None else None


async def list_reconciliation_sessions(
    session: AsyncSession,
    *,
    organization_id: UUID,
    bank_account_id: UUID | None = None,
    period: str | None = None,
) -> list[ReconciliationSessionOut]:
    clauses: list[Any] = [reconciliation_sessions_table.c.organization_id == organization_id]
    if bank_account_id is not None:
        clauses.append(reconciliation_sessions_table.c.bank_account_id == bank_account_id)
    if period is not None:
        clauses.append(reconciliation_sessions_table.c.period == period)
    rows = (
        (
            await session.execute(
                sa.select(reconciliation_sessions_table)
                .where(*clauses)
                .order_by(
                    reconciliation_sessions_table.c.period.desc(),
                    reconciliation_sessions_table.c.created_at.desc(),
                    reconciliation_sessions_table.c.updated_at.desc(),
                    reconciliation_sessions_table.c.id.desc(),
                )
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_session(r) for r in rows]


async def count_pending_bank_reviews(
    session: AsyncSession,
    *,
    organization_id: UUID,
    session_id: UUID,
    bank_account_id: UUID,
    period_start: date,
    period_end: date,
) -> int:
    bt = bank_transactions_table
    bri = bookkeeping_review_items_table
    txn_in_window = sa.exists(
        sa.select(bt.c.id).where(
            bt.c.id == bri.c.entity_id,
            bt.c.organization_id == organization_id,
            bt.c.bank_account_id == bank_account_id,
            bt.c.transaction_date >= period_start,
            bt.c.transaction_date <= period_end,
        )
    )
    return int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(bri)
                .where(
                    bri.c.organization_id == organization_id,
                    bri.c.status == "pending",
                    sa.or_(
                        sa.and_(
                            bri.c.entity_type == "reconciliation_session",
                            bri.c.entity_id == session_id,
                        ),
                        sa.and_(
                            bri.c.entity_type == "bank_transaction",
                            txn_in_window,
                        ),
                    ),
                )
            )
        ).scalar_one()
    )


async def fetch_unlinked_bank_gl_entries(
    session: AsyncSession,
    *,
    organization_id: UUID,
    gl_account_id: UUID,
    currency: str,
    period_start: date,
    period_end: date,
) -> tuple[int, Decimal]:
    """Count and sum posted GL movements in window not linked to bank statements via SQL."""
    le = ledger_entries_table
    je = journal_entries_table
    clauses: list[Any] = [
        le.c.organization_id == organization_id,
        le.c.account_id == gl_account_id,
        le.c.currency == currency,
        je.c.status.in_(("posted", "reversed")),
        le.c.entry_date >= period_start,
        le.c.entry_date <= period_end,
        not_linked_bank_journal_clause(
            organization_id=organization_id, journal_id_col=le.c.journal_id
        ),
    ]
    row = (
        await session.execute(
            sa.select(
                sa.func.count(),
                sa.func.coalesce(sa.func.sum(le.c.debit - le.c.credit), 0),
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
    return int(row[0]), quantize_money(as_decimal(row[1]))


async def complete_reconciliation_session_row(
    session: AsyncSession,
    *,
    organization_id: UUID,
    session_id: UUID,
    bank_account_id: UUID,
    period_start: date,
    period_end: date,
    book_closing_balance: Decimal,
    reconciled_book_balance: Decimal,
    difference_amount: Decimal,
    summary_snapshot: dict[str, Any],
    actor_user_id: UUID,
    actor_role: str,
) -> ReconciliationSessionOut:
    now = utcnow()
    # Mark bank transactions within session window atomically reconciled
    await session.execute(
        sa.update(bank_transactions_table)
        .where(
            bank_transactions_table.c.organization_id == organization_id,
            bank_transactions_table.c.bank_account_id == bank_account_id,
            bank_transactions_table.c.transaction_date >= period_start,
            bank_transactions_table.c.transaction_date <= period_end,
        )
        .values(
            reconciled_session_id=session_id,
            is_reconciled=True,
            updated_at=now,
        )
    )
    updated = (
        (
            await session.execute(
                sa.update(reconciliation_sessions_table)
                .where(
                    reconciliation_sessions_table.c.id == session_id,
                    reconciliation_sessions_table.c.organization_id == organization_id,
                )
                .values(
                    book_closing_balance=quantize_money(book_closing_balance),
                    reconciled_book_balance=quantize_money(reconciled_book_balance),
                    difference_amount=quantize_money(difference_amount),
                    status=ReconciliationSessionStatus.completed.value,
                    summary_snapshot=dict(summary_snapshot),
                    completed_at=now,
                    completed_by=actor_user_id,
                    updated_at=now,
                )
                .returning(reconciliation_sessions_table)
            )
        )
        .mappings()
        .one()
    )
    out = _row_to_session(updated)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="reconciliation.completed",
        entity_type="reconciliation_session",
        entity_id=out.id,
        details={
            "period": out.period,
            "statement_closing_balance": str(out.statement_closing_balance),
            "book_closing_balance": str(out.book_closing_balance),
            "difference_amount": str(out.difference_amount),
        },
    )
    return out


async def reopen_reconciliation_session_row(
    session: AsyncSession,
    *,
    organization_id: UUID,
    session_id: UUID,
    bank_account_id: UUID,
    reason: str,
    actor_user_id: UUID,
    actor_role: str,
) -> ReconciliationSessionOut:
    if actor_role not in (Role.reviewer.value, Role.admin.value):
        raise ForbiddenError("Only reviewer or admin staff may reopen a completed reconciliation.")
    if not reason or len(reason.strip()) < 3:
        raise BadRequestError("A non-empty reopen reason is required.")

    await acquire_org_advisory_lock(
        session, namespace="bank_statement_import", organization_id=organization_id
    )
    await acquire_org_advisory_lock(
        session, namespace="reconciliation_match", organization_id=organization_id
    )
    sess_row = (
        (
            await session.execute(
                sa.select(reconciliation_sessions_table)
                .where(
                    reconciliation_sessions_table.c.id == session_id,
                    reconciliation_sessions_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if sess_row is None:
        raise NotFoundError(f"Reconciliation session {session_id} was not found.")
    if sess_row["status"] != ReconciliationSessionStatus.completed.value:
        raise ConflictError(
            "Only completed reconciliation sessions can be reopened "
            f"(current: '{sess_row['status']}')."
        )

    period = await get_financial_period_by_code(
        session, organization_id=organization_id, period_code=sess_row["period"]
    )
    if period is not None and period.status == FinancialPeriodStatus.closed:
        raise ConflictError(
            f"Cannot reopen reconciliation while financial period '{period.period_code}' is closed."
        )

    now = utcnow()
    await session.execute(
        sa.update(bank_transactions_table)
        .where(
            bank_transactions_table.c.organization_id == organization_id,
            bank_transactions_table.c.bank_account_id == bank_account_id,
            bank_transactions_table.c.reconciled_session_id == session_id,
        )
        .values(is_reconciled=False, updated_at=now)
    )
    clean_reason = reason.strip()
    updated = (
        (
            await session.execute(
                sa.update(reconciliation_sessions_table)
                .where(
                    reconciliation_sessions_table.c.id == session_id,
                    reconciliation_sessions_table.c.organization_id == organization_id,
                )
                .values(
                    status=ReconciliationSessionStatus.reopened.value,
                    reopened_at=now,
                    reopened_by=actor_user_id,
                    reopen_reason=clean_reason,
                    updated_at=now,
                )
                .returning(reconciliation_sessions_table)
            )
        )
        .mappings()
        .one()
    )
    out = _row_to_session(updated)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="reconciliation.reopened",
        entity_type="reconciliation_session",
        entity_id=out.id,
        details={"period": out.period, "reason": clean_reason},
    )
    return out
