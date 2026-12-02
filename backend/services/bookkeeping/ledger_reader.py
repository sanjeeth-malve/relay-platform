"""Live LedgerReader implementation reading persisted Bookkeeping Phase 3 records."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.bookkeeping.accounting import (
    POSTED_LEDGER_STATUSES,
    fetch_verified_period_status,
    list_accounting_invoices_keyset,
)
from backend.db.bookkeeping.masters import list_parties
from backend.db.bookkeeping.tables import as_decimal, journal_entries_table, ledger_entries_table
from backend.db.document_extractions import get_client_identity
from backend.rules.bookkeeping.accounting_rules import quantize_money
from backend.schemas.accounting import (
    AccountingInvoiceOut,
    AccountingInvoiceWorkflowStatus,
    PeriodStatus,
)
from backend.schemas.bookkeeping import Invoice, LedgerEntry, PartyInfo


class LedgerReader(Protocol):
    """Cross-domain read-only contract defined in docs/DATA_CONTRACTS.md."""

    async def list_invoices(self, client_id: UUID, period: str) -> list[Invoice]: ...
    async def list_ledger_entries(self, client_id: UUID, period: str) -> list[LedgerEntry]: ...
    async def get_period_status(self, client_id: UUID, period: str) -> PeriodStatus: ...


class BookkeepingLedgerReader:
    """Async SQLAlchemy implementation of LedgerReader backed by live Bookkeeping tables."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_invoices(self, client_id: UUID, period: str) -> list[Invoice]:
        """Return currently active posted invoices for (client_id, period) via keyset paging.

        Invoices whose posting journal has been reversed are excluded from this active set
        because their `posted_journal_id` is cleared (`needs_review`) and original/reversal
        GL entries already net to zero in `list_ledger_entries`. Full posting and reversal
        lineage remains accessible via `list_invoice_posting_history`.
        """
        client_model = await get_client_identity(self._session, organization_id=client_id)
        client_party = PartyInfo(
            name=client_model.name if client_model else "Client Business",
            gstin=client_model.gstin if client_model else None,
            state_code=client_model.state_code if client_model else None,
        )

        active_posted_invoices = await list_accounting_invoices_keyset(
            self._session,
            organization_id=client_id,
            period=period,
            workflow_statuses=(
                AccountingInvoiceWorkflowStatus.posted.value,
                AccountingInvoiceWorkflowStatus.partially_paid.value,
                AccountingInvoiceWorkflowStatus.paid.value,
            ),
            only_active_posted_journal=True,
        )
        party_by_id: dict[UUID, PartyInfo] = {}
        needs_party_lookup = any(
            item.party_id is not None and not item.party_gstin for item in active_posted_invoices
        )
        if needs_party_lookup:
            all_parties = await list_parties(self._session, organization_id=client_id)
            party_by_id = {
                p.id: PartyInfo(name=p.name, gstin=p.gstin, state_code=p.state_code)
                for p in all_parties
            }

        results: list[Invoice] = []
        for item in active_posted_invoices:
            counterparty = PartyInfo(
                name=item.party_name,
                gstin=item.party_gstin,
                state_code=item.party_state_code,
            )
            if item.party_id is not None and not counterparty.gstin:
                cached = party_by_id.get(item.party_id)
                if cached is not None:
                    counterparty = cached

            supplier = client_party if item.direction == "sales" else counterparty
            buyer = counterparty if item.direction == "sales" else client_party
            results.append(
                Invoice(
                    id=item.id,
                    client_id=client_id,
                    document_id=item.document_id or item.id,
                    direction=item.direction,
                    invoice_number=item.invoice_number,
                    invoice_date=item.invoice_date,
                    period=item.period,
                    supplier=supplier,
                    buyer=buyer,
                    place_of_supply=item.place_of_supply,
                    lines=item.lines,
                    taxable_total=item.taxable_total,
                    cgst_total=item.cgst_total,
                    sgst_total=item.sgst_total,
                    igst_total=item.igst_total,
                    grand_total=item.grand_total,
                    field_confidence=item.field_confidence,
                    validation_status=item.validation_status,
                    validation_issues=item.validation_issues,
                )
            )
        return results

    async def list_invoice_posting_history(
        self,
        client_id: UUID,
        period: str,
        *,
        include_reversed: bool = True,
    ) -> list[AccountingInvoiceOut]:
        """Return historical invoice posting records (active and/or previously reversed)."""
        if include_reversed:
            return await list_accounting_invoices_keyset(
                self._session,
                organization_id=client_id,
                period=period,
                only_with_posting_or_reversal_history=True,
            )
        return await list_accounting_invoices_keyset(
            self._session,
            organization_id=client_id,
            period=period,
            workflow_statuses=(
                AccountingInvoiceWorkflowStatus.posted.value,
                AccountingInvoiceWorkflowStatus.partially_paid.value,
                AccountingInvoiceWorkflowStatus.paid.value,
            ),
            only_active_posted_journal=True,
        )

    async def list_ledger_entries(self, client_id: UUID, period: str) -> list[LedgerEntry]:
        """Return posted ledger lines for (client_id, period) excluding drafts."""
        le = ledger_entries_table
        je = journal_entries_table
        rows = (
            (
                await self._session.execute(
                    sa.select(le)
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
                        le.c.organization_id == client_id,
                        le.c.period == period,
                        je.c.status.in_(POSTED_LEDGER_STATUSES),
                    )
                    .order_by(le.c.entry_date.asc(), le.c.journal_id.asc(), le.c.line_no.asc())
                )
            )
            .mappings()
            .all()
        )
        return [
            LedgerEntry(
                id=row["id"],
                journal_id=row["journal_id"],
                client_id=row["organization_id"],
                entry_date=row["entry_date"],
                period=row["period"],
                account_code=row["account_code"],
                debit=quantize_money(as_decimal(row["debit"])),
                credit=quantize_money(as_decimal(row["credit"])),
                source_type=row["source_type"],
                source_id=row["source_id"],
                memo=row["memo"],
            )
            for row in rows
        ]

    async def get_period_status(self, client_id: UUID, period: str) -> PeriodStatus:
        """Summarize verification and close status for (client_id, period)."""
        return await fetch_verified_period_status(self._session, client_id=client_id, period=period)
