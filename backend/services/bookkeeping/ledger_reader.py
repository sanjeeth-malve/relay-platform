"""Live LedgerReader implementation reading persisted Bookkeeping Phase 3 records."""

from __future__ import annotations

from decimal import Decimal
from typing import Protocol
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.bookkeeping.accounting import (
    POSTED_LEDGER_STATUSES,
    fetch_verified_period_status,
    list_accounting_expenses_keyset,
    list_accounting_invoices_keyset,
)
from backend.db.bookkeeping.masters import list_parties
from backend.db.bookkeeping.tables import (
    accounting_expenses_table,
    accounting_invoices_table,
    as_decimal,
    journal_entries_table,
    ledger_entries_table,
    reconciliation_sessions_table,
)
from backend.db.document_extractions import get_client_identity
from backend.rules.bookkeeping.accounting_rules import quantize_money
from backend.schemas.accounting import (
    AccountingInvoiceOut,
    AccountingInvoiceWorkflowStatus,
    ExpenseOut,
    ExpenseWorkflowStatus,
    PeriodStatus,
)
from backend.schemas.bookkeeping import Invoice, LedgerEntry, PartyInfo
from backend.schemas.tax import OrganizationTaxProfile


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

    async def get_organization_identity(self, client_id: UUID) -> OrganizationTaxProfile | None:
        """Read-only organization tax identity (GSTIN, state_code, filing frequency)."""
        client_model = await get_client_identity(self._session, organization_id=client_id)
        if client_model is None:
            return None
        return OrganizationTaxProfile(
            organization_id=client_model.id,
            name=client_model.name,
            gstin=client_model.gstin,
            state_code=client_model.state_code,
            business_type=client_model.business_type,
            filing_frequency=client_model.filing_frequency,
            is_active=True,
        )

    async def list_posted_invoices_for_tax(
        self, client_id: UUID, period: str
    ) -> list[AccountingInvoiceOut]:
        """Return full active posted sales/purchase invoices & credit/debit notes."""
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

    async def list_posted_expenses_for_tax(self, client_id: UUID, period: str) -> list[ExpenseOut]:
        """Return active posted expenses backed by non-reversed posted journals."""
        posted = await list_accounting_expenses_keyset(
            self._session,
            organization_id=client_id,
            period=period,
            workflow_status=ExpenseWorkflowStatus.posted,
        )
        if not posted:
            return []
        je = journal_entries_table
        journal_ids = [e.posted_journal_id for e in posted if e.posted_journal_id is not None]
        active_jids: set[UUID] = set()
        if journal_ids:
            rows = (
                await self._session.execute(
                    sa.select(je.c.id).where(
                        je.c.organization_id == client_id,
                        je.c.id.in_(journal_ids),
                        je.c.status.in_(POSTED_LEDGER_STATUSES),
                    )
                )
            ).all()
            active_jids = {r[0] for r in rows}
        return [
            e
            for e in posted
            if e.posted_journal_id is not None and e.posted_journal_id in active_jids
        ]

    async def get_financial_period_id(self, client_id: UUID, period: str) -> UUID | None:
        """Read-only lookup of the financial_periods.id for (client_id, period)."""
        from backend.db.bookkeeping.masters import get_financial_period_by_code

        fp = await get_financial_period_by_code(
            self._session, organization_id=client_id, period_code=period
        )
        return fp.id if fp is not None else None

    async def get_unposted_document_counts(self, client_id: UUID, period: str) -> tuple[int, int]:
        """Count unposted invoices and expenses excluded from tax return computation."""
        inv = accounting_invoices_table
        exp = accounting_expenses_table
        je = journal_entries_table

        active_inv_statuses = (
            AccountingInvoiceWorkflowStatus.posted.value,
            AccountingInvoiceWorkflowStatus.partially_paid.value,
            AccountingInvoiceWorkflowStatus.paid.value,
        )
        inv_unposted = int(
            (
                await self._session.execute(
                    sa.select(sa.func.count())
                    .select_from(
                        inv.outerjoin(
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
                        sa.or_(
                            inv.c.workflow_status.notin_(active_inv_statuses),
                            inv.c.posted_journal_id.is_(None),
                            je.c.status != "posted",
                        ),
                    )
                )
            ).scalar_one()
        )
        exp_unposted = int(
            (
                await self._session.execute(
                    sa.select(sa.func.count())
                    .select_from(
                        exp.outerjoin(
                            je,
                            sa.and_(
                                je.c.id == exp.c.posted_journal_id,
                                je.c.organization_id == exp.c.organization_id,
                            ),
                        )
                    )
                    .where(
                        exp.c.organization_id == client_id,
                        exp.c.period == period,
                        sa.or_(
                            exp.c.workflow_status != ExpenseWorkflowStatus.posted.value,
                            exp.c.posted_journal_id.is_(None),
                            je.c.status != "posted",
                        ),
                    )
                )
            ).scalar_one()
        )
        return inv_unposted, exp_unposted

    async def get_gst_tax_ledger_totals(self, client_id: UUID, period: str) -> dict[str, str]:
        """Compute net posted GL balances for Input GST (1200) and Output GST Payable (2100)."""
        entries = await self.list_ledger_entries(client_id, period)
        zero = Decimal("0.00")
        input_dr = quantize_money(sum((e.debit for e in entries if e.account_code == "1200"), zero))
        input_cr = quantize_money(
            sum((e.credit for e in entries if e.account_code == "1200"), zero)
        )
        output_cr = quantize_money(
            sum((e.credit for e in entries if e.account_code == "2100"), zero)
        )
        output_dr = quantize_money(
            sum((e.debit for e in entries if e.account_code == "2100"), zero)
        )
        return {
            "gl_net_input_gst": f"{quantize_money(input_dr - input_cr):.2f}",
            "gl_net_output_gst": f"{quantize_money(output_cr - output_dr):.2f}",
        }

    async def get_period_reconciliation_count(self, client_id: UUID, period: str) -> int:
        """Count completed bank reconciliation sessions for (client_id, period)."""
        rs = reconciliation_sessions_table
        return int(
            (
                await self._session.execute(
                    sa.select(sa.func.count())
                    .select_from(rs)
                    .where(
                        rs.c.organization_id == client_id,
                        rs.c.period == period,
                        rs.c.status == "completed",
                    )
                )
            ).scalar_one()
        )
