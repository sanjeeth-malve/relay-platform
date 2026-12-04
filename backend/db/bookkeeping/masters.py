"""Repositories for COA, Financial Periods, Parties, Review Items, and Audit Events.

Global Bookkeeping Lock Acquisition Order (Level 1-2 advisory locks precede Level 3 row locks):
  1. Domain coordination: extraction_stage, bank_statement_import, reconciliation_match,
     financial_periods, accounts, bank_accounts, parties
  2a. journal_write
  2b. review_items
  3. Row locks (journal_entries -> financial_periods FOR SHARE -> accounting_invoices ->
     accounting_expenses -> accounting_parties -> bank_transactions -> bookkeeping_review_items)
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from backend.db.bookkeeping.tables import (
    accounting_expenses_table,
    accounting_invoices_table,
    accounting_parties_table,
    accounts_table,
    acquire_org_advisory_lock,
    as_decimal,
    bank_accounts_table,
    bookkeeping_audit_events_table,
    bookkeeping_review_items_table,
    ensure_active_client_exists,
    ensure_utc,
    extract_pg_constraint_name,
    financial_periods_table,
    journal_entries_table,
    ledger_entries_table,
    utcnow,
)
from backend.db.documents import user_profiles_table
from backend.db.tenancy import is_postgresql_session
from backend.rules.bookkeeping.accounting_rules import (
    default_month_bounds,
    detect_potential_duplicate_parties,
    normalize_party_name,
    quantize_money,
    validate_account_hierarchy_no_cycle,
    validate_party_gstin_and_state,
)
from backend.schemas.accounting import (
    DEFAULT_CHART_OF_ACCOUNTS,
    AccountCreate,
    AccountingPartyCreate,
    AccountingPartyOut,
    AccountingPartyUpdate,
    AccountOut,
    AccountType,
    AccountUpdate,
    BookkeepingAuditEventOut,
    BookkeepingReviewDecisionRequest,
    BookkeepingReviewItemOut,
    BookkeepingReviewStatus,
    FinancialPeriodCreate,
    FinancialPeriodOut,
    FinancialPeriodStatus,
    NormalBalance,
    OpeningBalanceSide,
    PartyType,
)
from backend.schemas.shared.enums import Role


def require_staff_role(
    actor_role: str | None,
    action: str,
    *,
    allow_none: bool = True,
    allow_system: bool = True,
) -> None:
    """Enforce staff authorization at repository & service boundaries."""
    if actor_role is None:
        if allow_none:
            return
        raise ForbiddenError(f"Only reviewer or admin staff may {action}.")
    allowed_roles: tuple[str, ...] = (
        (Role.reviewer.value, Role.admin.value, "system")
        if allow_system
        else (Role.reviewer.value, Role.admin.value)
    )
    if actor_role not in allowed_roles:
        raise ForbiddenError(f"Only reviewer or admin staff may {action}.")


def _row_to_account(row: Mapping[str, Any]) -> AccountOut:
    return AccountOut(
        id=row["id"],
        organization_id=row["organization_id"],
        code=row["code"],
        name=row["name"],
        account_type=AccountType(row["account_type"]),
        normal_balance=NormalBalance(row["normal_balance"]),
        parent_id=row["parent_id"],
        description=row["description"],
        currency=row["currency"],
        is_system=bool(row["is_system"]),
        is_active=bool(row["is_active"]),
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


def _row_to_period(row: Mapping[str, Any]) -> FinancialPeriodOut:
    return FinancialPeriodOut(
        id=row["id"],
        organization_id=row["organization_id"],
        period_code=row["period_code"],
        name=row["name"],
        start_date=row["start_date"],
        end_date=row["end_date"],
        status=FinancialPeriodStatus(row["status"]),
        closed_at=ensure_utc(row["closed_at"]),
        closed_by=row["closed_by"],
        reopened_at=ensure_utc(row["reopened_at"]),
        reopened_by=row["reopened_by"],
        reopen_reason=row["reopen_reason"],
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


def _row_to_party(
    row: Mapping[str, Any], *, duplicate_warnings: list[str] | None = None
) -> AccountingPartyOut:
    return AccountingPartyOut(
        id=row["id"],
        organization_id=row["organization_id"],
        party_type=PartyType(row["party_type"]),
        name=row["name"],
        normalized_name=row["normalized_name"],
        gstin=row["gstin"],
        state_code=row["state_code"],
        email=row["email"],
        phone=row["phone"],
        address=row["address"],
        default_account_id=row["default_account_id"],
        opening_balance=quantize_money(as_decimal(row["opening_balance"])),
        opening_balance_side=OpeningBalanceSide(row["opening_balance_side"]),
        opening_balance_currency=row["opening_balance_currency"],
        opening_balance_date=row["opening_balance_date"],
        opening_balance_journal_id=row["opening_balance_journal_id"],
        duplicate_warnings=list(duplicate_warnings or []),
        is_active=bool(row["is_active"]),
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


def _row_to_review(row: Mapping[str, Any]) -> BookkeepingReviewItemOut:
    return BookkeepingReviewItemOut(
        id=row["id"],
        organization_id=row["organization_id"],
        task_id=row["task_id"],
        entity_type=row["entity_type"],
        entity_id=row["entity_id"],
        kind=row["kind"],
        summary=row["summary"],
        evidence=dict(row["evidence"] or {}),
        suggested_action=row["suggested_action"],
        status=BookkeepingReviewStatus(row["status"]),
        decision=dict(row["decision"]) if row["decision"] is not None else None,
        decided_by=row["decided_by"],
        decided_at=ensure_utc(row["decided_at"]),
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


def _row_to_audit(row: Mapping[str, Any]) -> BookkeepingAuditEventOut:
    return BookkeepingAuditEventOut(
        id=row["id"],
        organization_id=row["organization_id"],
        actor_user_id=row["actor_user_id"],
        actor_role=row["actor_role"],
        event_type=row["event_type"],
        entity_type=row["entity_type"],
        entity_id=row["entity_id"],
        details=dict(row["details"] or {}),
        created_at=ensure_utc(row["created_at"]) or utcnow(),
    )


async def record_audit_event(
    session: AsyncSession,
    *,
    organization_id: UUID,
    actor_user_id: UUID | None,
    actor_role: str | None,
    event_type: str,
    entity_type: str,
    entity_id: UUID,
    details: dict[str, Any] | None = None,
) -> BookkeepingAuditEventOut:
    """Append an immutable bookkeeping audit event inside the caller's transaction."""
    event_id = uuid4()
    now = utcnow()
    row = (
        (
            await session.execute(
                sa.insert(bookkeeping_audit_events_table)
                .values(
                    id=event_id,
                    organization_id=organization_id,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    event_type=event_type,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    details=dict(details or {}),
                    created_at=now,
                )
                .returning(bookkeeping_audit_events_table)
            )
        )
        .mappings()
        .one()
    )
    return _row_to_audit(row)


def build_list_audit_events_query(
    *,
    organization_id: UUID,
    entity_type: str | None = None,
    entity_id: UUID | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[sa.Select[Any], list[sa.ColumnElement[bool]]]:
    """Build deterministic newest-first audit query (created_at DESC, id DESC).

    Note: ``id`` (random UUIDv4 PK) is a stable tie-breaker for deterministic retrieval
    and pagination when ``created_at`` values collide; it does not establish causal order
    among events sharing the same timestamp because the schema has no sequence column.
    """
    where_clauses: list[sa.ColumnElement[bool]] = [
        bookkeeping_audit_events_table.c.organization_id == organization_id
    ]
    if entity_type is not None:
        where_clauses.append(bookkeeping_audit_events_table.c.entity_type == entity_type)
    if entity_id is not None:
        where_clauses.append(bookkeeping_audit_events_table.c.entity_id == entity_id)

    stmt = (
        sa.select(bookkeeping_audit_events_table)
        .where(*where_clauses)
        .order_by(
            bookkeeping_audit_events_table.c.created_at.desc(),
            bookkeeping_audit_events_table.c.id.desc(),
        )
        .limit(limit)
        .offset(offset)
    )
    return stmt, where_clauses


async def list_audit_events(
    session: AsyncSession,
    *,
    organization_id: UUID,
    entity_type: str | None = None,
    entity_id: UUID | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[BookkeepingAuditEventOut], int]:
    """Retrieve immutable audit events ordered by (created_at DESC, id DESC)."""
    stmt, where_clauses = build_list_audit_events_query(
        organization_id=organization_id,
        entity_type=entity_type,
        entity_id=entity_id,
        limit=limit,
        offset=offset,
    )

    total = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(bookkeeping_audit_events_table)
                .where(*where_clauses)
            )
        ).scalar_one()
    )
    rows = (await session.execute(stmt)).mappings().all()
    return [_row_to_audit(row) for row in rows], total


# ---------------------------------------------------------------------------
# Chart of Accounts
# ---------------------------------------------------------------------------


async def seed_default_chart_of_accounts(
    session: AsyncSession,
    *,
    organization_id: UUID,
    currency: str = "INR",
) -> list[AccountOut]:
    """Idempotently seed standard Indian SMB Chart of Accounts for an organization."""
    await ensure_active_client_exists(session, organization_id)
    await acquire_org_advisory_lock(session, namespace="accounts", organization_id=organization_id)

    existing_rows = (
        (
            await session.execute(
                sa.select(accounts_table).where(accounts_table.c.organization_id == organization_id)
            )
        )
        .mappings()
        .all()
    )
    by_code = {row["code"]: _row_to_account(row) for row in existing_rows}

    now = utcnow()
    to_insert: list[dict[str, Any]] = []
    for template in DEFAULT_CHART_OF_ACCOUNTS:
        if template.code in by_code:
            continue
        payload = AccountCreate(
            code=template.code,
            name=template.name,
            account_type=template.account_type,
            description=template.description,
            currency=currency,
            is_system=template.is_system,
        )
        assert payload.normal_balance is not None
        to_insert.append(
            {
                "id": uuid4(),
                "organization_id": organization_id,
                "code": payload.code,
                "name": payload.name,
                "account_type": payload.account_type.value,
                "normal_balance": payload.normal_balance.value,
                "parent_id": None,
                "description": payload.description,
                "currency": payload.currency,
                "is_system": payload.is_system,
                "is_active": True,
                "created_at": now,
                "updated_at": now,
            }
        )

    if to_insert:
        inserted = (
            (
                await session.execute(
                    sa.insert(accounts_table).values(to_insert).returning(accounts_table)
                )
            )
            .mappings()
            .all()
        )
        for row in inserted:
            acct = _row_to_account(row)
            by_code[acct.code] = acct

    return [by_code[code] for code in sorted(by_code)]


async def create_account(
    session: AsyncSession,
    *,
    organization_id: UUID,
    payload: AccountCreate,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> AccountOut:
    require_staff_role(actor_role, "create or configure Chart of Accounts entries")
    await ensure_active_client_exists(session, organization_id)
    await acquire_org_advisory_lock(session, namespace="accounts", organization_id=organization_id)

    account_id = uuid4()
    if payload.parent_id is not None:
        parent_map = await _fetch_account_parent_map(session, organization_id)
        if payload.parent_id not in parent_map:
            raise NotFoundError(f"Parent account {payload.parent_id} was not found.")
        try:
            validate_account_hierarchy_no_cycle(
                account_id=account_id,
                proposed_parent_id=payload.parent_id,
                parent_map=parent_map,
            )
        except ValueError as exc:
            raise ConflictError(str(exc)) from exc

    assert payload.normal_balance is not None
    now = utcnow()
    try:
        row = (
            (
                await session.execute(
                    sa.insert(accounts_table)
                    .values(
                        id=account_id,
                        organization_id=organization_id,
                        code=payload.code,
                        name=payload.name,
                        account_type=payload.account_type.value,
                        normal_balance=payload.normal_balance.value,
                        parent_id=payload.parent_id,
                        description=payload.description,
                        currency=payload.currency,
                        is_system=payload.is_system,
                        is_active=True,
                        created_at=now,
                        updated_at=now,
                    )
                    .returning(accounts_table)
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError as exc:
        constraint = extract_pg_constraint_name(exc)
        if constraint == "uq_accounts_org_code":
            raise ConflictError(f"Account code '{payload.code}' already exists.") from exc
        raise

    acct = _row_to_account(row)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="account.created",
        entity_type="account",
        entity_id=acct.id,
        details={"code": acct.code, "account_type": acct.account_type.value},
    )
    return acct


async def _fetch_account_parent_map(
    session: AsyncSession, organization_id: UUID
) -> dict[UUID, UUID | None]:
    rows = (
        await session.execute(
            sa.select(accounts_table.c.id, accounts_table.c.parent_id).where(
                accounts_table.c.organization_id == organization_id
            )
        )
    ).all()
    return {row[0]: row[1] for row in rows}


async def get_account(
    session: AsyncSession, *, organization_id: UUID, account_id: UUID
) -> AccountOut | None:
    row = (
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
    return _row_to_account(row) if row is not None else None


async def get_account_by_code(
    session: AsyncSession, *, organization_id: UUID, code: str
) -> AccountOut | None:
    row = (
        (
            await session.execute(
                sa.select(accounts_table).where(
                    accounts_table.c.organization_id == organization_id,
                    accounts_table.c.code == code.strip(),
                )
            )
        )
        .mappings()
        .first()
    )
    return _row_to_account(row) if row is not None else None


async def list_accounts(
    session: AsyncSession,
    *,
    organization_id: UUID,
    account_type: AccountType | None = None,
    active_only: bool = False,
) -> list[AccountOut]:
    clauses = [accounts_table.c.organization_id == organization_id]
    if account_type is not None:
        clauses.append(accounts_table.c.account_type == account_type.value)
    if active_only:
        clauses.append(accounts_table.c.is_active.is_(True))
    rows = (
        (
            await session.execute(
                sa.select(accounts_table).where(*clauses).order_by(accounts_table.c.code.asc())
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_account(r) for r in rows]


async def _account_usage_counts(
    session: AsyncSession, *, organization_id: UUID, account_id: UUID
) -> dict[str, int]:
    active_children = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(accounts_table)
                .where(
                    accounts_table.c.organization_id == organization_id,
                    accounts_table.c.parent_id == account_id,
                    accounts_table.c.is_active.is_(True),
                )
            )
        ).scalar_one()
    )
    any_children = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(accounts_table)
                .where(
                    accounts_table.c.organization_id == organization_id,
                    accounts_table.c.parent_id == account_id,
                )
            )
        ).scalar_one()
    )
    draft_lines = int(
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
                    ledger_entries_table.c.organization_id == organization_id,
                    ledger_entries_table.c.account_id == account_id,
                    journal_entries_table.c.status.in_(("draft", "pending_review", "approved")),
                )
            )
        ).scalar_one()
    )
    posted_lines = int(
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
                    ledger_entries_table.c.organization_id == organization_id,
                    ledger_entries_table.c.account_id == account_id,
                    journal_entries_table.c.status.in_(("posted", "reversed")),
                )
            )
        ).scalar_one()
    )
    party_refs = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(accounting_parties_table)
                .where(
                    accounting_parties_table.c.organization_id == organization_id,
                    accounting_parties_table.c.default_account_id == account_id,
                )
            )
        ).scalar_one()
    )
    expense_refs = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(accounting_expenses_table)
                .where(
                    accounting_expenses_table.c.organization_id == organization_id,
                    sa.or_(
                        accounting_expenses_table.c.expense_account_id == account_id,
                        accounting_expenses_table.c.payment_account_id == account_id,
                    ),
                )
            )
        ).scalar_one()
    )
    bank_account_refs = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(bank_accounts_table)
                .where(
                    bank_accounts_table.c.organization_id == organization_id,
                    bank_accounts_table.c.gl_account_id == account_id,
                )
            )
        ).scalar_one()
    )
    active_bank_account_refs = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(bank_accounts_table)
                .where(
                    bank_accounts_table.c.organization_id == organization_id,
                    bank_accounts_table.c.gl_account_id == account_id,
                    bank_accounts_table.c.is_active.is_(True),
                )
            )
        ).scalar_one()
    )
    return {
        "active_children": active_children,
        "any_children": any_children,
        "draft_lines": draft_lines,
        "posted_lines": posted_lines,
        "party_refs": party_refs,
        "expense_refs": expense_refs,
        "bank_account_refs": bank_account_refs,
        "active_bank_account_refs": active_bank_account_refs,
    }


async def update_account(
    session: AsyncSession,
    *,
    organization_id: UUID,
    account_id: UUID,
    payload: AccountUpdate,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> AccountOut:
    require_staff_role(actor_role, "modify or deactivate Chart of Accounts entries")
    await acquire_org_advisory_lock(session, namespace="accounts", organization_id=organization_id)
    row = (
        (
            await session.execute(
                sa.select(accounts_table)
                .where(
                    accounts_table.c.id == account_id,
                    accounts_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Account {account_id} was not found.")

    updates: dict[str, Any] = {}
    if payload.name is not None:
        updates["name"] = payload.name
    if payload.description is not None:
        updates["description"] = payload.description

    if payload.clear_parent:
        updates["parent_id"] = None
    elif payload.parent_id is not None:
        parent_map = await _fetch_account_parent_map(session, organization_id)
        if payload.parent_id not in parent_map:
            raise NotFoundError(f"Parent account {payload.parent_id} was not found.")
        try:
            validate_account_hierarchy_no_cycle(
                account_id=account_id,
                proposed_parent_id=payload.parent_id,
                parent_map=parent_map,
            )
        except ValueError as exc:
            raise ConflictError(str(exc)) from exc
        updates["parent_id"] = payload.parent_id

    if payload.is_active is False and row["is_active"]:
        if row["is_system"]:
            raise ConflictError(
                f"System default account '{row['code']} {row['name']}' cannot be deactivated."
            )
        usage = await _account_usage_counts(
            session, organization_id=organization_id, account_id=account_id
        )
        if usage["active_bank_account_refs"] > 0:
            raise ConflictError(
                f"Cannot deactivate account '{row['code']} {row['name']}' because it is "
                "linked to an active bank account."
            )
        if usage["active_children"] > 0:
            raise ConflictError("Cannot deactivate an account that has active child accounts.")
        if usage["draft_lines"] > 0:
            raise ConflictError(
                "Cannot deactivate an account referenced by unposted journal entries."
            )
        if usage["posted_lines"] > 0 and not payload.allow_archive_with_history:
            raise ConflictError(
                "Cannot deactivate an account with posted ledger entries unless explicit "
                "safe archival is requested."
            )
        updates["is_active"] = False
    elif payload.is_active is True and not row["is_active"]:
        updates["is_active"] = True

    if not updates:
        return _row_to_account(row)

    updates["updated_at"] = utcnow()
    updated = (
        (
            await session.execute(
                sa.update(accounts_table)
                .where(
                    accounts_table.c.id == account_id,
                    accounts_table.c.organization_id == organization_id,
                )
                .values(**updates)
                .returning(accounts_table)
            )
        )
        .mappings()
        .one()
    )
    acct = _row_to_account(updated)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="account.updated",
        entity_type="account",
        entity_id=acct.id,
        details={"changed_fields": sorted(k for k in updates if k != "updated_at")},
    )
    return acct


async def delete_account(
    session: AsyncSession,
    *,
    organization_id: UUID,
    account_id: UUID,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> None:
    require_staff_role(actor_role, "delete Chart of Accounts entries")
    await acquire_org_advisory_lock(session, namespace="accounts", organization_id=organization_id)
    row = (
        (
            await session.execute(
                sa.select(accounts_table)
                .where(
                    accounts_table.c.id == account_id,
                    accounts_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Account {account_id} was not found.")
    if row["is_system"]:
        raise ConflictError("System default accounts cannot be deleted.")

    usage = await _account_usage_counts(
        session, organization_id=organization_id, account_id=account_id
    )
    if (
        usage["posted_lines"] > 0
        or usage["draft_lines"] > 0
        or usage["any_children"] > 0
        or usage["party_refs"] > 0
        or usage["expense_refs"] > 0
        or usage["bank_account_refs"] > 0
    ):
        raise ConflictError(
            "Cannot delete account because it is referenced by bank accounts, ledger entries, "
            "expenses, parties, or child accounts."
        )
    try:
        await session.execute(
            sa.delete(accounts_table).where(
                accounts_table.c.id == account_id,
                accounts_table.c.organization_id == organization_id,
            )
        )
    except IntegrityError as exc:
        raise ConflictError(
            "Cannot delete account because dependent records reference it."
        ) from exc

    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="account.deleted",
        entity_type="account",
        entity_id=account_id,
        details={"code": row["code"]},
    )


# ---------------------------------------------------------------------------
# Financial Periods
# ---------------------------------------------------------------------------


async def create_financial_period(
    session: AsyncSession,
    *,
    organization_id: UUID,
    payload: FinancialPeriodCreate,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> FinancialPeriodOut:
    require_staff_role(actor_role, "create financial periods")
    await ensure_active_client_exists(session, organization_id)
    await acquire_org_advisory_lock(
        session, namespace="financial_periods", organization_id=organization_id
    )

    if payload.start_date is not None and payload.end_date is not None:
        start_date, end_date = payload.start_date, payload.end_date
    else:
        start_date, end_date = default_month_bounds(payload.period_code)

    period_name = (
        payload.name.strip() if payload.name and payload.name.strip() else payload.period_code
    )

    overlap = (
        await session.execute(
            sa.select(financial_periods_table.c.period_code).where(
                financial_periods_table.c.organization_id == organization_id,
                sa.or_(
                    financial_periods_table.c.period_code == payload.period_code,
                    sa.and_(
                        financial_periods_table.c.start_date <= end_date,
                        financial_periods_table.c.end_date >= start_date,
                    ),
                ),
            )
        )
    ).first()
    if overlap is not None:
        raise ConflictError(
            f"Period '{payload.period_code}' ({start_date}..{end_date}) overlaps "
            f"existing period '{overlap[0]}'."
        )

    now = utcnow()
    period_id = uuid4()
    row = (
        (
            await session.execute(
                sa.insert(financial_periods_table)
                .values(
                    id=period_id,
                    organization_id=organization_id,
                    period_code=payload.period_code,
                    name=period_name,
                    start_date=start_date,
                    end_date=end_date,
                    status=FinancialPeriodStatus.open.value,
                    created_at=now,
                    updated_at=now,
                )
                .returning(financial_periods_table)
            )
        )
        .mappings()
        .one()
    )
    period = _row_to_period(row)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="period.created",
        entity_type="financial_period",
        entity_id=period.id,
        details={
            "period_code": period.period_code,
            "start_date": period.start_date.isoformat(),
            "end_date": period.end_date.isoformat(),
        },
    )
    return period


async def get_financial_period(
    session: AsyncSession, *, organization_id: UUID, period_id: UUID
) -> FinancialPeriodOut | None:
    row = (
        (
            await session.execute(
                sa.select(financial_periods_table).where(
                    financial_periods_table.c.id == period_id,
                    financial_periods_table.c.organization_id == organization_id,
                )
            )
        )
        .mappings()
        .first()
    )
    return _row_to_period(row) if row is not None else None


async def get_financial_period_by_code(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period_code: str,
    lock_for_share: bool = False,
) -> FinancialPeriodOut | None:
    stmt = sa.select(financial_periods_table).where(
        financial_periods_table.c.organization_id == organization_id,
        financial_periods_table.c.period_code == period_code,
    )
    if lock_for_share:
        stmt = stmt.with_for_update(read=True)
    row = (await session.execute(stmt)).mappings().first()
    return _row_to_period(row) if row is not None else None


async def find_financial_period_for_date(
    session: AsyncSession,
    *,
    organization_id: UUID,
    target_date: date,
    lock_for_share: bool = False,
) -> FinancialPeriodOut | None:
    stmt = sa.select(financial_periods_table).where(
        financial_periods_table.c.organization_id == organization_id,
        financial_periods_table.c.start_date <= target_date,
        financial_periods_table.c.end_date >= target_date,
    )
    if lock_for_share:
        stmt = stmt.with_for_update(read=True)
    row = (await session.execute(stmt)).mappings().first()
    return _row_to_period(row) if row is not None else None


async def list_financial_periods(
    session: AsyncSession, *, organization_id: UUID
) -> list[FinancialPeriodOut]:
    rows = (
        (
            await session.execute(
                sa.select(financial_periods_table)
                .where(financial_periods_table.c.organization_id == organization_id)
                .order_by(financial_periods_table.c.start_date.desc())
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_period(r) for r in rows]


async def close_financial_period(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> FinancialPeriodOut:
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="close a financial period",
        require_staff=True,
    )
    row = (
        (
            await session.execute(
                sa.select(financial_periods_table)
                .where(
                    financial_periods_table.c.id == period_id,
                    financial_periods_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Financial period {period_id} was not found.")
    if row["status"] == FinancialPeriodStatus.closed.value:
        raise ConflictError(f"Financial period '{row['period_code']}' is already closed.")

    pending_journals = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(journal_entries_table)
                .where(
                    journal_entries_table.c.organization_id == organization_id,
                    journal_entries_table.c.period_id == period_id,
                    journal_entries_table.c.status.in_(("draft", "pending_review", "approved")),
                )
            )
        ).scalar_one()
    )
    if pending_journals > 0:
        raise ConflictError(
            f"Cannot close period '{row['period_code']}': "
            f"{pending_journals} unposted journal entry(ies) remain."
        )

    pending_invoices = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(accounting_invoices_table)
                .where(
                    accounting_invoices_table.c.organization_id == organization_id,
                    accounting_invoices_table.c.period == row["period_code"],
                    accounting_invoices_table.c.workflow_status == "needs_review",
                )
            )
        ).scalar_one()
    )
    if pending_invoices > 0:
        raise ConflictError(
            f"Cannot close period '{row['period_code']}': "
            f"{pending_invoices} invoice(s) still need review."
        )

    pending_expenses = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(accounting_expenses_table)
                .where(
                    accounting_expenses_table.c.organization_id == organization_id,
                    accounting_expenses_table.c.period == row["period_code"],
                    accounting_expenses_table.c.workflow_status == "needs_review",
                )
            )
        ).scalar_one()
    )
    if pending_expenses > 0:
        raise ConflictError(
            f"Cannot close period '{row['period_code']}': "
            f"{pending_expenses} expense(s) still need review."
        )

    now = utcnow()
    updated = (
        (
            await session.execute(
                sa.update(financial_periods_table)
                .where(
                    financial_periods_table.c.id == period_id,
                    financial_periods_table.c.organization_id == organization_id,
                )
                .values(
                    status=FinancialPeriodStatus.closed.value,
                    closed_at=now,
                    closed_by=actor_user_id,
                    updated_at=now,
                )
                .returning(financial_periods_table)
            )
        )
        .mappings()
        .one()
    )
    period = _row_to_period(updated)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="period.closed",
        entity_type="financial_period",
        entity_id=period.id,
        details={"period_code": period.period_code},
    )
    return period


async def reopen_financial_period(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    reason: str,
) -> FinancialPeriodOut:
    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action="reopen a closed financial period",
        require_staff=True,
    )
    if not reason or len(reason.strip()) < 3:
        raise BadRequestError("A non-empty reason is required to reopen a financial period.")

    row = (
        (
            await session.execute(
                sa.select(financial_periods_table)
                .where(
                    financial_periods_table.c.id == period_id,
                    financial_periods_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Financial period {period_id} was not found.")
    if row["status"] != FinancialPeriodStatus.closed.value:
        raise ConflictError(f"Financial period '{row['period_code']}' is already open.")

    now = utcnow()
    clean_reason = reason.strip()
    updated = (
        (
            await session.execute(
                sa.update(financial_periods_table)
                .where(
                    financial_periods_table.c.id == period_id,
                    financial_periods_table.c.organization_id == organization_id,
                )
                .values(
                    status=FinancialPeriodStatus.open.value,
                    reopened_at=now,
                    reopened_by=actor_user_id,
                    reopen_reason=clean_reason,
                    updated_at=now,
                )
                .returning(financial_periods_table)
            )
        )
        .mappings()
        .one()
    )
    period = _row_to_period(updated)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="period.reopened",
        entity_type="financial_period",
        entity_id=period.id,
        details={"period_code": period.period_code, "reason": clean_reason},
    )
    return period


# ---------------------------------------------------------------------------
# Customers & Suppliers / Accounting Parties
# ---------------------------------------------------------------------------


async def create_party(
    session: AsyncSession,
    *,
    organization_id: UUID,
    payload: AccountingPartyCreate,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> AccountingPartyOut:
    await ensure_active_client_exists(session, organization_id)
    await acquire_org_advisory_lock(session, namespace="parties", organization_id=organization_id)

    try:
        norm_gstin, norm_state = validate_party_gstin_and_state(
            gstin=payload.gstin, state_code=payload.state_code
        )
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc

    if payload.default_account_id is not None:
        acct = await get_account(
            session, organization_id=organization_id, account_id=payload.default_account_id
        )
        if acct is None or not acct.is_active:
            raise ConflictError(
                "Default account does not exist or is inactive in this organization."
            )

    existing_parties = await list_parties(session, organization_id=organization_id)
    dup_warnings = detect_potential_duplicate_parties(
        name=payload.name, gstin=norm_gstin, existing_parties=existing_parties
    )
    if dup_warnings and not payload.allow_potential_duplicate:
        raise ConflictError(
            "Potential duplicate party detected: "
            + " ".join(dup_warnings)
            + " Set allow_potential_duplicate=true to keep both under review."
        )

    now = utcnow()
    party_id = uuid4()
    norm_name = normalize_party_name(payload.name)
    try:
        row = (
            (
                await session.execute(
                    sa.insert(accounting_parties_table)
                    .values(
                        id=party_id,
                        organization_id=organization_id,
                        party_type=payload.party_type.value,
                        name=payload.name,
                        normalized_name=norm_name,
                        gstin=norm_gstin,
                        state_code=norm_state,
                        email=payload.email,
                        phone=payload.phone,
                        address=payload.address,
                        default_account_id=payload.default_account_id,
                        opening_balance=quantize_money(payload.opening_balance),
                        opening_balance_side=payload.opening_balance_side.value,
                        opening_balance_currency=payload.opening_balance_currency,
                        opening_balance_date=payload.opening_balance_date,
                        opening_balance_journal_id=None,
                        is_active=True,
                        created_at=now,
                        updated_at=now,
                    )
                    .returning(accounting_parties_table)
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError as exc:
        constraint = extract_pg_constraint_name(exc)
        if constraint == "uq_accounting_parties_org_gstin_not_null":
            raise ConflictError(f"A party with GSTIN '{norm_gstin}' already exists.") from exc
        raise

    party = _row_to_party(row, duplicate_warnings=dup_warnings)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="party.created",
        entity_type="accounting_party",
        entity_id=party.id,
        details={
            "party_type": party.party_type.value,
            "has_gstin": party.gstin is not None,
            "duplicate_warnings": dup_warnings,
        },
    )
    return party


async def get_party(
    session: AsyncSession, *, organization_id: UUID, party_id: UUID
) -> AccountingPartyOut | None:
    row = (
        (
            await session.execute(
                sa.select(accounting_parties_table).where(
                    accounting_parties_table.c.id == party_id,
                    accounting_parties_table.c.organization_id == organization_id,
                )
            )
        )
        .mappings()
        .first()
    )
    return _row_to_party(row) if row is not None else None


async def get_party_by_gstin(
    session: AsyncSession, *, organization_id: UUID, gstin: str
) -> AccountingPartyOut | None:
    row = (
        (
            await session.execute(
                sa.select(accounting_parties_table).where(
                    accounting_parties_table.c.organization_id == organization_id,
                    accounting_parties_table.c.gstin == gstin.strip().upper(),
                )
            )
        )
        .mappings()
        .first()
    )
    return _row_to_party(row) if row is not None else None


async def list_parties(
    session: AsyncSession,
    *,
    organization_id: UUID,
    party_type: PartyType | None = None,
    active_only: bool = False,
) -> list[AccountingPartyOut]:
    clauses = [accounting_parties_table.c.organization_id == organization_id]
    if party_type is not None:
        if party_type == PartyType.both:
            clauses.append(accounting_parties_table.c.party_type == PartyType.both.value)
        else:
            clauses.append(
                accounting_parties_table.c.party_type.in_((party_type.value, PartyType.both.value))
            )
    if active_only:
        clauses.append(accounting_parties_table.c.is_active.is_(True))
    rows = (
        (
            await session.execute(
                sa.select(accounting_parties_table)
                .where(*clauses)
                .order_by(accounting_parties_table.c.name.asc())
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_party(r) for r in rows]


async def update_party(
    session: AsyncSession,
    *,
    organization_id: UUID,
    party_id: UUID,
    payload: AccountingPartyUpdate,
    actor_user_id: UUID | None = None,
    actor_role: str | None = None,
) -> AccountingPartyOut:
    await acquire_org_advisory_lock(session, namespace="parties", organization_id=organization_id)
    row = (
        (
            await session.execute(
                sa.select(accounting_parties_table)
                .where(
                    accounting_parties_table.c.id == party_id,
                    accounting_parties_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Party {party_id} was not found.")

    updates: dict[str, Any] = {}
    if payload.party_type is not None:
        updates["party_type"] = payload.party_type.value
    if payload.name is not None:
        clean_name = payload.name.strip()
        if not clean_name:
            raise BadRequestError("Party name must not be blank.")
        updates["name"] = clean_name
        updates["normalized_name"] = normalize_party_name(clean_name)

    target_gstin = payload.gstin if payload.gstin is not None else row["gstin"]
    target_state = payload.state_code if payload.state_code is not None else row["state_code"]
    if payload.gstin is not None or payload.state_code is not None:
        try:
            norm_gstin, norm_state = validate_party_gstin_and_state(
                gstin=target_gstin, state_code=target_state
            )
        except ValueError as exc:
            raise BadRequestError(str(exc)) from exc
        updates["gstin"] = norm_gstin
        updates["state_code"] = norm_state

    for field in ("email", "phone", "address"):
        val = getattr(payload, field)
        if val is not None:
            updates[field] = val

    if payload.default_account_id is not None:
        acct = await get_account(
            session, organization_id=organization_id, account_id=payload.default_account_id
        )
        if acct is None or not acct.is_active:
            raise ConflictError("Default account does not exist or is inactive.")
        updates["default_account_id"] = payload.default_account_id

    if payload.is_active is not None:
        updates["is_active"] = payload.is_active

    if not updates:
        return _row_to_party(row)

    updates["updated_at"] = utcnow()
    try:
        updated = (
            (
                await session.execute(
                    sa.update(accounting_parties_table)
                    .where(
                        accounting_parties_table.c.id == party_id,
                        accounting_parties_table.c.organization_id == organization_id,
                    )
                    .values(**updates)
                    .returning(accounting_parties_table)
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError as exc:
        constraint = extract_pg_constraint_name(exc)
        if constraint == "uq_accounting_parties_org_gstin_not_null":
            raise ConflictError(
                "Another party in this organization already uses that GSTIN."
            ) from exc
        raise

    party = _row_to_party(updated)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        event_type="party.updated",
        entity_type="accounting_party",
        entity_id=party.id,
        details={"changed_fields": sorted(k for k in updates if k != "updated_at")},
    )
    return party


async def link_party_opening_balance_journal(
    session: AsyncSession,
    *,
    organization_id: UUID,
    party_id: UUID,
    journal_id: UUID,
) -> None:
    await session.execute(
        sa.update(accounting_parties_table)
        .where(
            accounting_parties_table.c.id == party_id,
            accounting_parties_table.c.organization_id == organization_id,
        )
        .values(opening_balance_journal_id=journal_id, updated_at=utcnow())
    )


# ---------------------------------------------------------------------------
# Bookkeeping Domain Review Queue
# ---------------------------------------------------------------------------


async def create_review_item(
    session: AsyncSession,
    *,
    organization_id: UUID,
    entity_type: str,
    entity_id: UUID,
    kind: str,
    summary: str,
    evidence: dict[str, Any],
    suggested_action: str,
    task_id: UUID | None = None,
) -> BookkeepingReviewItemOut:
    """Idempotently create or reuse a pending review item under org advisory lock.

    Lock order: acquires `2b: review_items` before inspecting `accounting_invoices` or
    `accounting_expenses` with `FOR SHARE`, ensuring deadlock freedom against journal
    posting (`2a: journal_write -> 2b: review_items -> FOR UPDATE`).

    Late post-posting policy (PostgreSQL READ COMMITTED):
    If an invoice or expense has already been posted (`posted_journal_id IS NOT NULL`)
    before a non-reversal review item is created, the review is NOT dropped silently;
    instead it is created and flagged as a post-posting anomaly (`posted_before_review=True`,
    `requires_journal_reversal_check=True`) with an explicit `review.flagged_after_posting`
    audit event so close readiness remains blocked until a reviewer inspects or reverses
    the posted journal.
    """
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    existing = (
        (
            await session.execute(
                sa.select(bookkeeping_review_items_table).where(
                    bookkeeping_review_items_table.c.organization_id == organization_id,
                    bookkeeping_review_items_table.c.entity_type == entity_type,
                    bookkeeping_review_items_table.c.entity_id == entity_id,
                    bookkeeping_review_items_table.c.kind == kind,
                    bookkeeping_review_items_table.c.status
                    == BookkeepingReviewStatus.pending.value,
                )
            )
        )
        .mappings()
        .first()
    )
    if existing is not None:
        return _row_to_review(existing)

    effective_evidence = dict(evidence)
    effective_suggested_action = suggested_action
    posted_journal_id: UUID | None = None
    if (
        entity_type in ("accounting_invoice", "accounting_expense")
        and kind != "journal_reversed_review"
    ):
        target_table = (
            accounting_invoices_table
            if entity_type == "accounting_invoice"
            else accounting_expenses_table
        )
        posted_row = (
            (
                await session.execute(
                    sa.select(
                        target_table.c.posted_journal_id,
                        target_table.c.workflow_status,
                    )
                    .where(
                        target_table.c.id == entity_id,
                        target_table.c.organization_id == organization_id,
                    )
                    .with_for_update(read=True)
                )
            )
            .mappings()
            .first()
        )
        if posted_row is not None and posted_row["posted_journal_id"] is not None:
            posted_journal_id = posted_row["posted_journal_id"]
            effective_evidence.update(
                {
                    "posted_before_review": True,
                    "posted_journal_id": str(posted_journal_id),
                    "requires_journal_reversal_check": True,
                }
            )
            prefix = "[POST-POSTING ANOMALY — verify posted journal and reverse if invalid] "
            if not effective_suggested_action.startswith(prefix):
                effective_suggested_action = f"{prefix}{effective_suggested_action}"

    now = utcnow()
    insert_stmt = (
        sa.insert(bookkeeping_review_items_table)
        .values(
            id=uuid4(),
            organization_id=organization_id,
            task_id=task_id,
            entity_type=entity_type,
            entity_id=entity_id,
            kind=kind,
            summary=summary,
            evidence=effective_evidence,
            suggested_action=effective_suggested_action,
            status=BookkeepingReviewStatus.pending.value,
            decision=None,
            decided_by=None,
            decided_at=None,
            created_at=now,
            updated_at=now,
        )
        .returning(bookkeeping_review_items_table)
    )
    try:
        if hasattr(session, "begin_nested"):
            async with session.begin_nested():
                row = (await session.execute(insert_stmt)).mappings().one()
        else:
            row = (await session.execute(insert_stmt)).mappings().one()
    except IntegrityError:
        winner = (
            (
                await session.execute(
                    sa.select(bookkeeping_review_items_table).where(
                        bookkeeping_review_items_table.c.organization_id == organization_id,
                        bookkeeping_review_items_table.c.entity_type == entity_type,
                        bookkeeping_review_items_table.c.entity_id == entity_id,
                        bookkeeping_review_items_table.c.kind == kind,
                        bookkeeping_review_items_table.c.status
                        == BookkeepingReviewStatus.pending.value,
                    )
                )
            )
            .mappings()
            .first()
        )
        if winner is not None:
            return _row_to_review(winner)
        raise
    out = _row_to_review(row)
    if posted_journal_id is not None:
        await record_audit_event(
            session,
            organization_id=organization_id,
            actor_user_id=None,
            actor_role=None,
            event_type="review.flagged_after_posting",
            entity_type=entity_type,
            entity_id=entity_id,
            details={
                "review_item_id": str(out.id),
                "kind": kind,
                "posted_journal_id": str(posted_journal_id),
                "requires_journal_reversal_check": True,
            },
        )
    return out


async def get_latest_review_for_entity_kind(
    session: AsyncSession,
    *,
    organization_id: UUID,
    entity_type: str,
    entity_id: UUID,
    kind: str,
) -> BookkeepingReviewItemOut | None:
    """Return the most recent review item (any status) for deterministic re-review gating."""
    row = (
        (
            await session.execute(
                sa.select(bookkeeping_review_items_table)
                .where(
                    bookkeeping_review_items_table.c.organization_id == organization_id,
                    bookkeeping_review_items_table.c.entity_type == entity_type,
                    bookkeeping_review_items_table.c.entity_id == entity_id,
                    bookkeeping_review_items_table.c.kind == kind,
                )
                .order_by(
                    bookkeeping_review_items_table.c.created_at.desc(),
                    bookkeeping_review_items_table.c.id.desc(),
                )
                .limit(1)
            )
        )
        .mappings()
        .first()
    )
    return _row_to_review(row) if row is not None else None


async def verify_active_actor_profile(
    session: AsyncSession,
    *,
    organization_id: UUID,
    actor_user_id: UUID | None,
    actor_role: str | None,
    action: str,
    require_staff: bool = True,
    for_share: bool = False,
) -> None:
    """Verify actor credentials against persisted user_profiles (never trust bare IDs/roles)."""
    if actor_user_id is None or actor_role is None:
        raise ForbiddenError(
            f"Authenticated actor_user_id and actor_role are required to {action}."
        )

    if require_staff:
        require_staff_role(actor_role, action, allow_none=False, allow_system=False)
    elif actor_role not in (Role.client.value, Role.reviewer.value, Role.admin.value):
        raise ForbiddenError(f"Role '{actor_role}' is not authorized to {action}.")

    stmt = sa.select(user_profiles_table).where(user_profiles_table.c.id == actor_user_id)
    if for_share and is_postgresql_session(session):
        stmt = stmt.with_for_update(read=True)
    profile = (await session.execute(stmt)).mappings().first()
    if profile is None or not bool(profile["is_active"]):
        raise ForbiddenError(f"Active user profile is required to {action}.")
    if profile["role"] != actor_role:
        raise ForbiddenError(f"Actor role does not match verified profile to {action}.")
    if profile["role"] == Role.client.value and profile["organization_id"] != organization_id:
        raise ForbiddenError("Client actor does not belong to the target organization.")


async def resolve_pending_reviews_for_entity(
    session: AsyncSession,
    *,
    organization_id: UUID,
    entity_type: str,
    entity_id: UUID,
    decided_by: UUID,
    resolution_notes: str,
    kind: str | None = None,
) -> None:
    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )
    now = utcnow()
    clauses = [
        bookkeeping_review_items_table.c.organization_id == organization_id,
        bookkeeping_review_items_table.c.entity_type == entity_type,
        bookkeeping_review_items_table.c.entity_id == entity_id,
        bookkeeping_review_items_table.c.status == BookkeepingReviewStatus.pending.value,
    ]
    if kind is not None:
        clauses.append(bookkeeping_review_items_table.c.kind == kind)
    await session.execute(
        sa.update(bookkeeping_review_items_table)
        .where(*clauses)
        .values(
            status=BookkeepingReviewStatus.approved.value,
            decision={"notes": resolution_notes},
            decided_by=decided_by,
            decided_at=now,
            updated_at=now,
        )
    )


async def get_review_item(
    session: AsyncSession, *, organization_id: UUID, review_id: UUID
) -> BookkeepingReviewItemOut | None:
    row = (
        (
            await session.execute(
                sa.select(bookkeeping_review_items_table).where(
                    bookkeeping_review_items_table.c.id == review_id,
                    bookkeeping_review_items_table.c.organization_id == organization_id,
                )
            )
        )
        .mappings()
        .first()
    )
    return _row_to_review(row) if row is not None else None


async def list_review_items(
    session: AsyncSession,
    *,
    organization_id: UUID,
    status: BookkeepingReviewStatus | None = None,
    entity_type: str | None = None,
    entity_id: UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[BookkeepingReviewItemOut], int]:
    clauses = [bookkeeping_review_items_table.c.organization_id == organization_id]
    if status is not None:
        clauses.append(bookkeeping_review_items_table.c.status == status.value)
    if entity_type is not None:
        clauses.append(bookkeeping_review_items_table.c.entity_type == entity_type)
    if entity_id is not None:
        clauses.append(bookkeeping_review_items_table.c.entity_id == entity_id)

    total = int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(bookkeeping_review_items_table)
                .where(*clauses)
            )
        ).scalar_one()
    )
    rows = (
        (
            await session.execute(
                sa.select(bookkeeping_review_items_table)
                .where(*clauses)
                .order_by(bookkeeping_review_items_table.c.created_at.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_review(r) for r in rows], total


async def list_review_items_keyset(
    session: AsyncSession,
    *,
    organization_id: UUID,
    status: BookkeepingReviewStatus | None = None,
    entity_type: str | None = None,
    entity_id: UUID | None = None,
    cursor_created_at: datetime | None = None,
    cursor_id: UUID | None = None,
    limit: int = 200,
) -> list[BookkeepingReviewItemOut]:
    """Cursor-paginated review item scan avoiding OFFSET pagination."""
    clauses: list[Any] = [bookkeeping_review_items_table.c.organization_id == organization_id]
    if status is not None:
        clauses.append(bookkeeping_review_items_table.c.status == status.value)
    if entity_type is not None:
        clauses.append(bookkeeping_review_items_table.c.entity_type == entity_type)
    if entity_id is not None:
        clauses.append(bookkeeping_review_items_table.c.entity_id == entity_id)
    if cursor_created_at is not None and cursor_id is not None:
        clauses.append(
            sa.or_(
                bookkeeping_review_items_table.c.created_at < cursor_created_at,
                sa.and_(
                    bookkeeping_review_items_table.c.created_at == cursor_created_at,
                    bookkeeping_review_items_table.c.id < cursor_id,
                ),
            )
        )
    capped_limit = min(max(limit, 1), 500)
    rows = (
        (
            await session.execute(
                sa.select(bookkeeping_review_items_table)
                .where(*clauses)
                .order_by(
                    bookkeeping_review_items_table.c.created_at.desc(),
                    bookkeeping_review_items_table.c.id.desc(),
                )
                .limit(capped_limit)
            )
        )
        .mappings()
        .all()
    )
    return [_row_to_review(r) for r in rows]


async def decide_review_item(
    session: AsyncSession,
    *,
    organization_id: UUID,
    review_id: UUID,
    decided_by: UUID,
    actor_role: str,
    payload: BookkeepingReviewDecisionRequest,
) -> BookkeepingReviewItemOut:
    from backend.db.runtime.tables import (
        acquire_runtime_advisory_lock,
        review_items_table,
        tasks_table,
    )
    from backend.schemas.shared.enums import ReviewStatus, TaskStatus
    from backend.schemas.shared.reviews import ReviewDecision

    await verify_active_actor_profile(
        session,
        organization_id=organization_id,
        actor_user_id=decided_by,
        actor_role=actor_role,
        action="decide bookkeeping review items",
        require_staff=True,
    )

    await acquire_runtime_advisory_lock(
        session, namespace="review_items", scope_key=str(organization_id)
    )

    linked_shared = (
        (
            await session.execute(
                sa.select(review_items_table.c.id)
                .where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.bookkeeping_review_item_id == review_id,
                    review_items_table.c.status.in_((ReviewStatus.pending.value, "claimed")),
                )
                .limit(1)
            )
        )
        .mappings()
        .first()
    )
    if linked_shared is not None:
        from backend.db.runtime.reviews import decide_review_item as decide_shared_review_item

        dec_dict: dict[str, Any] = {"notes": payload.notes, "edits": payload.edits}
        if payload.disposition is not None:
            dec_dict["disposition"] = payload.disposition
        await decide_shared_review_item(
            session,
            organization_id=organization_id,
            review_id=linked_shared["id"],
            decided_by=decided_by,
            actor_role=actor_role,
            decision=ReviewDecision(
                status=ReviewStatus(payload.status),
                decision=dec_dict,
            ),
        )
        synced = (
            (
                await session.execute(
                    sa.select(bookkeeping_review_items_table).where(
                        bookkeeping_review_items_table.c.id == review_id,
                        bookkeeping_review_items_table.c.organization_id == organization_id,
                    )
                )
            )
            .mappings()
            .one()
        )
        return _row_to_review(synced)

    await acquire_org_advisory_lock(
        session, namespace="review_items", organization_id=organization_id
    )

    row = (
        (
            await session.execute(
                sa.select(bookkeeping_review_items_table)
                .where(
                    bookkeeping_review_items_table.c.id == review_id,
                    bookkeeping_review_items_table.c.organization_id == organization_id,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Bookkeeping review item {review_id} was not found.")
    if row["status"] != BookkeepingReviewStatus.pending.value:
        raise ConflictError(f"Review item {review_id} has already been decided ({row['status']}).")

    bk_task_id: UUID | None = row.get("task_id")
    if bk_task_id is not None:
        t_row = (
            (
                await session.execute(
                    sa.select(tasks_table.c.status, tasks_table.c.cancel_requested)
                    .where(
                        tasks_table.c.id == bk_task_id,
                        tasks_table.c.organization_id == organization_id,
                    )
                    .with_for_update()
                )
            )
            .mappings()
            .first()
        )
        if (
            t_row is None
            or t_row["status"]
            in (
                TaskStatus.completed.value,
                TaskStatus.failed.value,
                TaskStatus.cancelled.value,
            )
            or bool(t_row["cancel_requested"])
        ):
            raise ConflictError(
                "Cannot decide bookkeeping review item because its parent task "
                "is cancelled or terminal."
            )

    now = utcnow()
    decision_payload: dict[str, Any] = {"notes": payload.notes, "edits": payload.edits}
    if payload.disposition is not None:
        decision_payload["disposition"] = payload.disposition
    updated = (
        (
            await session.execute(
                sa.update(bookkeeping_review_items_table)
                .where(
                    bookkeeping_review_items_table.c.id == review_id,
                    bookkeeping_review_items_table.c.organization_id == organization_id,
                )
                .values(
                    status=payload.status,
                    decision=decision_payload,
                    decided_by=decided_by,
                    decided_at=now,
                    updated_at=now,
                )
                .returning(bookkeeping_review_items_table)
            )
        )
        .mappings()
        .one()
    )
    item = _row_to_review(updated)
    await record_audit_event(
        session,
        organization_id=organization_id,
        actor_user_id=decided_by,
        actor_role=actor_role,
        event_type=f"review.{payload.status}",
        entity_type=item.entity_type,
        entity_id=item.entity_id,
        details={"review_item_id": str(item.id), "kind": item.kind, "notes": payload.notes},
    )
    return item


async def count_pending_reviews_for_entity(
    session: AsyncSession, *, organization_id: UUID, entity_type: str, entity_id: UUID
) -> int:
    return int(
        (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(bookkeeping_review_items_table)
                .where(
                    bookkeeping_review_items_table.c.organization_id == organization_id,
                    bookkeeping_review_items_table.c.entity_type == entity_type,
                    bookkeeping_review_items_table.c.entity_id == entity_id,
                    bookkeeping_review_items_table.c.status
                    == BookkeepingReviewStatus.pending.value,
                )
            )
        ).scalar_one()
    )
