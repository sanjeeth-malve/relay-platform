"""Tenant-scoped SQLAlchemy repository helpers for Phase 10 GST compliance."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError, NotFoundError, ValidationError
from backend.db.bookkeeping.tables import (
    acquire_org_advisory_lock,
    as_decimal,
    ensure_utc,
    utcnow,
)
from backend.db.tax.tables import (
    tax_discrepancies_table,
    tax_filing_attempts_table,
    tax_periods_table,
    tax_reconciliations_table,
    tax_return_drafts_table,
    tax_return_versions_table,
)
from backend.rules.gst.gst_compliance_rules import assert_regular_gst_filing_scheme
from backend.schemas.tax import (
    DiscrepancyResolutionStatus,
    DiscrepancySeverity,
    FilingAttemptStatus,
    FilingDispatchState,
    GstReturnType,
    GstValidationReport,
    TaxDiscrepancyOut,
    TaxFilingAttemptOut,
    TaxFilingWorkflowStatus,
    TaxPeriodOut,
    TaxReconciliationOut,
    TaxReturnDraftOut,
    TaxReturnVersionOut,
)


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    return {}


def row_to_tax_period(row: Mapping[str, Any]) -> TaxPeriodOut:
    return TaxPeriodOut(
        id=row["id"],
        organization_id=row["organization_id"],
        period=row["period"],
        financial_period_id=row.get("financial_period_id"),
        filing_frequency=row["filing_frequency"],
        status=TaxFilingWorkflowStatus(str(row["status"])),
        gstin_snapshot=row.get("gstin_snapshot"),
        readiness_snapshot=_as_dict(row.get("readiness_snapshot")),
        last_prepared_at=ensure_utc(row.get("last_prepared_at")),
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


def row_to_tax_return_draft(row: Mapping[str, Any]) -> TaxReturnDraftOut:
    report_raw = _as_dict(row.get("validation_report"))
    report = (
        GstValidationReport.model_validate(report_raw)
        if report_raw
        else GstValidationReport(
            rule_version=str(row["rule_version"]),
            is_ready_for_filing=True,
            blocking_error_count=0,
            warning_count=0,
            missing_fields=[],
            issues=[],
        )
    )
    return TaxReturnDraftOut(
        id=row["id"],
        organization_id=row["organization_id"],
        tax_period_id=row["tax_period_id"],
        period=row["period"],
        return_type=GstReturnType(str(row["return_type"])),
        status=TaxFilingWorkflowStatus(str(row["status"])),
        current_version=int(row["current_version"]),
        payload_hash=str(row["payload_hash"]),
        rule_version=str(row["rule_version"]),
        payload=_as_dict(row.get("payload")),
        validation_report=report,
        calculation_trace=_as_dict(row.get("calculation_trace")),
        review_item_id=row.get("review_item_id"),
        filed_acknowledgement_number=row.get("filed_acknowledgement_number"),
        filed_at=ensure_utc(row.get("filed_at")),
        provider_name=row.get("provider_name"),
        is_live_statutory_filing=row.get("is_live_statutory_filing") is True,
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


def row_to_tax_return_version(row: Mapping[str, Any]) -> TaxReturnVersionOut:
    return TaxReturnVersionOut(
        id=row["id"],
        organization_id=row["organization_id"],
        tax_return_draft_id=row["tax_return_draft_id"],
        version_number=int(row["version_number"]),
        payload_hash=str(row["payload_hash"]),
        rule_version=str(row["rule_version"]),
        change_reason=str(row["change_reason"]),
        created_by=row.get("created_by"),
        created_by_role=row.get("created_by_role"),
        created_at=ensure_utc(row["created_at"]) or utcnow(),
    )


def row_to_tax_discrepancy(row: Mapping[str, Any]) -> TaxDiscrepancyOut:
    return TaxDiscrepancyOut(
        id=row["id"],
        organization_id=row["organization_id"],
        reconciliation_id=row["reconciliation_id"],
        period=row["period"],
        source_record_type=row["source_record_type"],
        source_record_id=row.get("source_record_id"),
        category=row["category"],
        expected_value=row["expected_value"],
        actual_value=row["actual_value"],
        difference_amount=as_decimal(row["difference_amount"]),
        severity=DiscrepancySeverity(str(row["severity"])),
        explanation=row["explanation"],
        suggested_resolution=row["suggested_resolution"],
        resolution_status=DiscrepancyResolutionStatus(str(row["resolution_status"])),
        resolution_notes=row.get("resolution_notes"),
        resolved_by=row.get("resolved_by"),
        resolved_at=ensure_utc(row.get("resolved_at")),
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


def row_to_tax_reconciliation(
    row: Mapping[str, Any],
    *,
    discrepancies: list[TaxDiscrepancyOut] | None = None,
) -> TaxReconciliationOut:
    return TaxReconciliationOut(
        id=row["id"],
        organization_id=row["organization_id"],
        period=row["period"],
        status=row["status"],
        source_type=row["source_type"],
        rule_version=row["rule_version"],
        summary=_as_dict(row.get("summary")),
        discrepancy_count=int(row["discrepancy_count"]),
        critical_discrepancy_count=int(row["critical_discrepancy_count"]),
        discrepancies=list(discrepancies or []),
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


def row_to_tax_filing_attempt(row: Mapping[str, Any]) -> TaxFilingAttemptOut:
    raw_dispatch = row.get("dispatch_state")
    try:
        dispatch_state = (
            FilingDispatchState(str(raw_dispatch)) if raw_dispatch else FilingDispatchState.prepared
        )
    except ValueError:
        dispatch_state = FilingDispatchState.prepared
    return TaxFilingAttemptOut(
        id=row["id"],
        organization_id=row["organization_id"],
        tax_return_draft_id=row["tax_return_draft_id"],
        version_number=int(row["version_number"]),
        idempotency_key=row["idempotency_key"],
        provider_name=row["provider_name"],
        is_live_statutory_filing=row.get("is_live_statutory_filing") is True,
        status=FilingAttemptStatus(str(row["status"])),
        dispatch_state=dispatch_state,
        dispatch_intent_at=ensure_utc(row.get("dispatch_intent_at")),
        dispatched_at=ensure_utc(row.get("dispatched_at")),
        request_payload_hash=row["request_payload_hash"],
        request_metadata=_as_dict(row.get("request_metadata")),
        provider_reference_id=row.get("provider_reference_id"),
        provider_response=_as_dict(row.get("provider_response")),
        acknowledgement_number=row.get("acknowledgement_number"),
        acknowledged_at=ensure_utc(row.get("acknowledged_at")),
        error_code=row.get("error_code"),
        error_message=row.get("error_message"),
        review_item_id=row.get("review_item_id"),
        initiated_by=row["initiated_by"],
        created_at=ensure_utc(row["created_at"]) or utcnow(),
        updated_at=ensure_utc(row["updated_at"]) or utcnow(),
    )


async def upsert_tax_period(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
    financial_period_id: UUID | None = None,
    filing_frequency: str | None = None,
    status: TaxFilingWorkflowStatus | None = None,
    gstin_snapshot: str | None = None,
    readiness_snapshot: dict[str, Any] | None = None,
    last_prepared_at: datetime | None = None,
) -> TaxPeriodOut:
    """Create or update a tenant's GST period state."""
    await acquire_org_advisory_lock(
        session, namespace="tax_period", organization_id=organization_id
    )
    normalized_frequency: str | None = None
    if filing_frequency is not None:
        try:
            normalized_frequency = assert_regular_gst_filing_scheme(filing_frequency)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    now = utcnow()
    existing = (
        (
            await session.execute(
                sa.select(tax_periods_table).where(
                    tax_periods_table.c.organization_id == organization_id,
                    tax_periods_table.c.period == period,
                )
            )
        )
        .mappings()
        .first()
    )
    if existing is None:
        row = (
            (
                await session.execute(
                    sa.insert(tax_periods_table)
                    .values(
                        id=uuid4(),
                        organization_id=organization_id,
                        period=period,
                        financial_period_id=financial_period_id,
                        filing_frequency=normalized_frequency or "monthly",
                        status=(status or TaxFilingWorkflowStatus.draft).value,
                        gstin_snapshot=gstin_snapshot,
                        readiness_snapshot=dict(readiness_snapshot or {}),
                        last_prepared_at=last_prepared_at,
                        created_at=now,
                        updated_at=now,
                    )
                    .returning(tax_periods_table)
                )
            )
            .mappings()
            .one()
        )
        return row_to_tax_period(row)

    updates: dict[str, Any] = {"updated_at": now}
    if financial_period_id is not None:
        updates["financial_period_id"] = financial_period_id
    if normalized_frequency is not None:
        updates["filing_frequency"] = normalized_frequency
    if status is not None:
        updates["status"] = status.value
    if gstin_snapshot is not None:
        updates["gstin_snapshot"] = gstin_snapshot
    if readiness_snapshot is not None:
        updates["readiness_snapshot"] = dict(readiness_snapshot)
    if last_prepared_at is not None:
        updates["last_prepared_at"] = last_prepared_at

    updated = (
        (
            await session.execute(
                sa.update(tax_periods_table)
                .where(
                    tax_periods_table.c.id == existing["id"],
                    tax_periods_table.c.organization_id == organization_id,
                )
                .values(**updates)
                .returning(tax_periods_table)
            )
        )
        .mappings()
        .one()
    )
    return row_to_tax_period(updated)


async def get_tax_period(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
) -> TaxPeriodOut | None:
    row = (
        (
            await session.execute(
                sa.select(tax_periods_table).where(
                    tax_periods_table.c.organization_id == organization_id,
                    tax_periods_table.c.period == period,
                )
            )
        )
        .mappings()
        .first()
    )
    return row_to_tax_period(row) if row is not None else None


async def list_tax_periods(
    session: AsyncSession,
    *,
    organization_id: UUID,
    limit: int = 24,
) -> list[TaxPeriodOut]:
    rows = (
        (
            await session.execute(
                sa.select(tax_periods_table)
                .where(tax_periods_table.c.organization_id == organization_id)
                .order_by(tax_periods_table.c.period.desc())
                .limit(max(1, min(limit, 100)))
            )
        )
        .mappings()
        .all()
    )
    return [row_to_tax_period(r) for r in rows]


async def get_tax_return_draft_by_id(
    session: AsyncSession,
    *,
    organization_id: UUID,
    draft_id: UUID,
    for_update: bool = False,
) -> TaxReturnDraftOut:
    stmt = sa.select(tax_return_drafts_table).where(
        tax_return_drafts_table.c.id == draft_id,
        tax_return_drafts_table.c.organization_id == organization_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().first()
    if row is None:
        raise NotFoundError(f"Tax return draft {draft_id} was not found for this organization.")
    return row_to_tax_return_draft(row)


async def get_tax_return_draft_by_period(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
    return_type: GstReturnType,
) -> TaxReturnDraftOut | None:
    row = (
        (
            await session.execute(
                sa.select(tax_return_drafts_table).where(
                    tax_return_drafts_table.c.organization_id == organization_id,
                    tax_return_drafts_table.c.period == period,
                    tax_return_drafts_table.c.return_type == return_type.value,
                )
            )
        )
        .mappings()
        .first()
    )
    return row_to_tax_return_draft(row) if row is not None else None


async def list_tax_return_drafts(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str | None = None,
    return_type: GstReturnType | None = None,
) -> list[TaxReturnDraftOut]:
    stmt = sa.select(tax_return_drafts_table).where(
        tax_return_drafts_table.c.organization_id == organization_id
    )
    if period is not None:
        stmt = stmt.where(tax_return_drafts_table.c.period == period)
    if return_type is not None:
        stmt = stmt.where(tax_return_drafts_table.c.return_type == return_type.value)
    stmt = stmt.order_by(
        tax_return_drafts_table.c.period.desc(),
        tax_return_drafts_table.c.return_type.asc(),
    )
    rows = (await session.execute(stmt)).mappings().all()
    return [row_to_tax_return_draft(r) for r in rows]


async def save_versioned_tax_return_draft(
    session: AsyncSession,
    *,
    organization_id: UUID,
    tax_period_id: UUID,
    period: str,
    return_type: GstReturnType,
    status: TaxFilingWorkflowStatus,
    payload_hash: str,
    rule_version: str,
    payload: dict[str, Any],
    validation_report: dict[str, Any],
    calculation_trace: dict[str, Any],
    change_reason: str,
    actor_user_id: UUID | None,
    actor_role: str | None,
) -> tuple[TaxReturnDraftOut, bool]:
    """Create or version-bump a GST return draft cleanly.

    Refuses mutation once submitted or filed_and_acknowledged so statutory records
    stay immutable. Returns `(draft, version_bumped)`.
    """
    await acquire_org_advisory_lock(session, namespace="tax_draft", organization_id=organization_id)
    now = utcnow()
    existing = (
        (
            await session.execute(
                sa.select(tax_return_drafts_table)
                .where(
                    tax_return_drafts_table.c.organization_id == organization_id,
                    tax_return_drafts_table.c.period == period,
                    tax_return_drafts_table.c.return_type == return_type.value,
                )
                .with_for_update()
            )
        )
        .mappings()
        .first()
    )
    if existing is None:
        draft_id = uuid4()
        row = (
            (
                await session.execute(
                    sa.insert(tax_return_drafts_table)
                    .values(
                        id=draft_id,
                        organization_id=organization_id,
                        tax_period_id=tax_period_id,
                        period=period,
                        return_type=return_type.value,
                        status=status.value,
                        current_version=1,
                        payload_hash=payload_hash,
                        rule_version=rule_version,
                        payload=dict(payload),
                        validation_report=dict(validation_report),
                        calculation_trace=dict(calculation_trace),
                        review_item_id=None,
                        filed_acknowledgement_number=None,
                        filed_at=None,
                        provider_name=None,
                        created_by=actor_user_id,
                        created_at=now,
                        updated_at=now,
                    )
                    .returning(tax_return_drafts_table)
                )
            )
            .mappings()
            .one()
        )
        await session.execute(
            sa.insert(tax_return_versions_table).values(
                id=uuid4(),
                organization_id=organization_id,
                tax_return_draft_id=draft_id,
                version_number=1,
                payload_hash=payload_hash,
                rule_version=rule_version,
                payload=dict(payload),
                validation_report=dict(validation_report),
                calculation_trace=dict(calculation_trace),
                change_reason=change_reason.strip() or "Initial GST return draft generation",
                created_by=actor_user_id,
                created_by_role=actor_role,
                created_at=now,
            )
        )
        return row_to_tax_return_draft(row), True

    cur_status = str(existing["status"])
    if cur_status in (
        TaxFilingWorkflowStatus.submitted.value,
        TaxFilingWorkflowStatus.submission_pending.value,
        TaxFilingWorkflowStatus.filed_and_acknowledged.value,
    ):
        raise ConflictError(
            f"{return_type.value.upper()} draft for {period} is locked in status '{cur_status}' "
            "and cannot be regenerated or overwritten."
        )

    unchanged = (
        str(existing["payload_hash"]) == payload_hash
        and str(existing["rule_version"]) == rule_version
        and dict(existing["validation_report"] or {}) == dict(validation_report)
    )
    if unchanged and cur_status == status.value:
        return row_to_tax_return_draft(existing), False

    # If the payload hash changed while an approval/review existed, clear stale review link
    # (the service layer invalidates any unconsumed active review_item cleanly too).
    payload_changed = str(existing["payload_hash"]) != payload_hash
    next_version = int(existing["current_version"]) + (1 if payload_changed else 0)
    next_review_item_id = None if payload_changed else existing.get("review_item_id")

    updated = (
        (
            await session.execute(
                sa.update(tax_return_drafts_table)
                .where(
                    tax_return_drafts_table.c.id == existing["id"],
                    tax_return_drafts_table.c.organization_id == organization_id,
                )
                .values(
                    tax_period_id=tax_period_id,
                    status=status.value,
                    current_version=next_version,
                    payload_hash=payload_hash,
                    rule_version=rule_version,
                    payload=dict(payload),
                    validation_report=dict(validation_report),
                    calculation_trace=dict(calculation_trace),
                    review_item_id=next_review_item_id,
                    updated_at=now,
                )
                .returning(tax_return_drafts_table)
            )
        )
        .mappings()
        .one()
    )
    if payload_changed:
        await session.execute(
            sa.insert(tax_return_versions_table).values(
                id=uuid4(),
                organization_id=organization_id,
                tax_return_draft_id=existing["id"],
                version_number=next_version,
                payload_hash=payload_hash,
                rule_version=rule_version,
                payload=dict(payload),
                validation_report=dict(validation_report),
                calculation_trace=dict(calculation_trace),
                change_reason=change_reason.strip() or f"Regenerated version {next_version}",
                created_by=actor_user_id,
                created_by_role=actor_role,
                created_at=now,
            )
        )
    return row_to_tax_return_draft(updated), payload_changed


async def list_tax_return_versions(
    session: AsyncSession,
    *,
    organization_id: UUID,
    draft_id: UUID,
) -> list[TaxReturnVersionOut]:
    rows = (
        (
            await session.execute(
                sa.select(tax_return_versions_table)
                .where(
                    tax_return_versions_table.c.organization_id == organization_id,
                    tax_return_versions_table.c.tax_return_draft_id == draft_id,
                )
                .order_by(tax_return_versions_table.c.version_number.desc())
            )
        )
        .mappings()
        .all()
    )
    return [row_to_tax_return_version(r) for r in rows]


async def update_tax_return_draft_state(
    session: AsyncSession,
    *,
    organization_id: UUID,
    draft_id: UUID,
    status: TaxFilingWorkflowStatus,
    review_item_id: UUID | None = None,
    keep_existing_review_item: bool = True,
    filed_acknowledgement_number: str | None = None,
    filed_at: datetime | None = None,
    provider_name: str | None = None,
    is_live_statutory_filing: bool | None = None,
    validation_report: dict[str, Any] | None = None,
) -> TaxReturnDraftOut:
    now = utcnow()
    values: dict[str, Any] = {"status": status.value, "updated_at": now}
    if not keep_existing_review_item or review_item_id is not None:
        values["review_item_id"] = review_item_id
    if filed_acknowledgement_number is not None:
        values["filed_acknowledgement_number"] = filed_acknowledgement_number
    if filed_at is not None:
        values["filed_at"] = filed_at
    if provider_name is not None:
        values["provider_name"] = provider_name
    if is_live_statutory_filing is not None:
        values["is_live_statutory_filing"] = bool(is_live_statutory_filing is True)
    if validation_report is not None:
        values["validation_report"] = dict(validation_report)

    updated = (
        (
            await session.execute(
                sa.update(tax_return_drafts_table)
                .where(
                    tax_return_drafts_table.c.id == draft_id,
                    tax_return_drafts_table.c.organization_id == organization_id,
                )
                .values(**values)
                .returning(tax_return_drafts_table)
            )
        )
        .mappings()
        .first()
    )
    if updated is None:
        raise NotFoundError(f"Tax return draft {draft_id} was not found.")
    return row_to_tax_return_draft(updated)


async def create_tax_reconciliation_with_discrepancies(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
    source_type: str,
    rule_version: str,
    summary: dict[str, Any],
    portal_snapshot: dict[str, Any] | None,
    discrepancy_rows: list[dict[str, Any]],
    actor_user_id: UUID | None,
) -> TaxReconciliationOut:
    now = utcnow()
    recon_id = uuid4()
    crit_count = sum(
        1 for d in discrepancy_rows if d["severity"] == DiscrepancySeverity.critical.value
    )
    recon_row = (
        (
            await session.execute(
                sa.insert(tax_reconciliations_table)
                .values(
                    id=recon_id,
                    organization_id=organization_id,
                    period=period,
                    status="completed",
                    source_type=source_type,
                    rule_version=rule_version,
                    summary=dict(summary),
                    portal_snapshot=dict(portal_snapshot) if portal_snapshot is not None else None,
                    discrepancy_count=len(discrepancy_rows),
                    critical_discrepancy_count=crit_count,
                    created_by=actor_user_id,
                    created_at=now,
                    updated_at=now,
                )
                .returning(tax_reconciliations_table)
            )
        )
        .mappings()
        .one()
    )
    inserted_disc: list[TaxDiscrepancyOut] = []
    for item in discrepancy_rows:
        d_row = (
            (
                await session.execute(
                    sa.insert(tax_discrepancies_table)
                    .values(
                        id=uuid4(),
                        organization_id=organization_id,
                        reconciliation_id=recon_id,
                        period=period,
                        source_record_type=item["source_record_type"],
                        source_record_id=item.get("source_record_id"),
                        category=item["category"],
                        expected_value=item["expected_value"],
                        actual_value=item["actual_value"],
                        difference_amount=Decimal(str(item["difference_amount"])),
                        severity=item["severity"],
                        explanation=item["explanation"],
                        suggested_resolution=item["suggested_resolution"],
                        resolution_status=DiscrepancyResolutionStatus.open.value,
                        resolution_notes=None,
                        resolved_by=None,
                        resolved_at=None,
                        created_at=now,
                        updated_at=now,
                    )
                    .returning(tax_discrepancies_table)
                )
            )
            .mappings()
            .one()
        )
        inserted_disc.append(row_to_tax_discrepancy(d_row))
    return row_to_tax_reconciliation(recon_row, discrepancies=inserted_disc)


async def get_latest_tax_reconciliation(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
) -> TaxReconciliationOut | None:
    recon_row = (
        (
            await session.execute(
                sa.select(tax_reconciliations_table)
                .where(
                    tax_reconciliations_table.c.organization_id == organization_id,
                    tax_reconciliations_table.c.period == period,
                )
                .order_by(tax_reconciliations_table.c.created_at.desc())
                .limit(1)
            )
        )
        .mappings()
        .first()
    )
    if recon_row is None:
        return None
    d_rows = (
        (
            await session.execute(
                sa.select(tax_discrepancies_table)
                .where(
                    tax_discrepancies_table.c.organization_id == organization_id,
                    tax_discrepancies_table.c.reconciliation_id == recon_row["id"],
                )
                .order_by(
                    tax_discrepancies_table.c.severity.asc(),
                    tax_discrepancies_table.c.created_at.asc(),
                )
            )
        )
        .mappings()
        .all()
    )
    return row_to_tax_reconciliation(
        recon_row,
        discrepancies=[row_to_tax_discrepancy(r) for r in d_rows],
    )


async def list_tax_discrepancies(
    session: AsyncSession,
    *,
    organization_id: UUID,
    period: str,
    only_latest_reconciliation: bool = True,
) -> list[TaxDiscrepancyOut]:
    if only_latest_reconciliation:
        latest = await get_latest_tax_reconciliation(
            session, organization_id=organization_id, period=period
        )
        return latest.discrepancies if latest is not None else []
    rows = (
        (
            await session.execute(
                sa.select(tax_discrepancies_table)
                .where(
                    tax_discrepancies_table.c.organization_id == organization_id,
                    tax_discrepancies_table.c.period == period,
                )
                .order_by(tax_discrepancies_table.c.created_at.desc())
            )
        )
        .mappings()
        .all()
    )
    return [row_to_tax_discrepancy(r) for r in rows]


async def update_tax_discrepancy_resolution(
    session: AsyncSession,
    *,
    organization_id: UUID,
    discrepancy_id: UUID,
    resolution_status: DiscrepancyResolutionStatus,
    resolution_notes: str | None,
    resolved_by: UUID,
) -> TaxDiscrepancyOut:
    now = utcnow()
    row = (
        (
            await session.execute(
                sa.update(tax_discrepancies_table)
                .where(
                    tax_discrepancies_table.c.id == discrepancy_id,
                    tax_discrepancies_table.c.organization_id == organization_id,
                )
                .values(
                    resolution_status=resolution_status.value,
                    resolution_notes=resolution_notes,
                    resolved_by=resolved_by
                    if resolution_status != DiscrepancyResolutionStatus.open
                    else None,
                    resolved_at=now
                    if resolution_status != DiscrepancyResolutionStatus.open
                    else None,
                    updated_at=now,
                )
                .returning(tax_discrepancies_table)
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Tax discrepancy {discrepancy_id} was not found.")
    return row_to_tax_discrepancy(row)


async def get_filing_attempt_by_idempotency(
    session: AsyncSession,
    *,
    organization_id: UUID,
    idempotency_key: str,
) -> TaxFilingAttemptOut | None:
    row = (
        (
            await session.execute(
                sa.select(tax_filing_attempts_table).where(
                    tax_filing_attempts_table.c.organization_id == organization_id,
                    tax_filing_attempts_table.c.idempotency_key == idempotency_key,
                )
            )
        )
        .mappings()
        .first()
    )
    return row_to_tax_filing_attempt(row) if row is not None else None


async def get_filing_attempt_by_id(
    session: AsyncSession,
    *,
    organization_id: UUID,
    attempt_id: UUID,
    for_update: bool = False,
) -> TaxFilingAttemptOut:
    stmt = sa.select(tax_filing_attempts_table).where(
        tax_filing_attempts_table.c.organization_id == organization_id,
        tax_filing_attempts_table.c.id == attempt_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).mappings().first()
    if row is None:
        raise NotFoundError(f"Tax filing attempt {attempt_id} was not found.")
    return row_to_tax_filing_attempt(row)


async def list_filing_attempts_for_draft(
    session: AsyncSession,
    *,
    organization_id: UUID,
    draft_id: UUID | None = None,
) -> list[TaxFilingAttemptOut]:
    stmt = sa.select(tax_filing_attempts_table).where(
        tax_filing_attempts_table.c.organization_id == organization_id
    )
    if draft_id is not None:
        stmt = stmt.where(tax_filing_attempts_table.c.tax_return_draft_id == draft_id)
    stmt = stmt.order_by(tax_filing_attempts_table.c.created_at.desc())
    rows = (await session.execute(stmt)).mappings().all()
    return [row_to_tax_filing_attempt(r) for r in rows]


async def create_filing_attempt_record(
    session: AsyncSession,
    *,
    organization_id: UUID,
    draft_id: UUID,
    version_number: int,
    idempotency_key: str,
    provider_name: str,
    request_payload_hash: str,
    review_item_id: UUID | None,
    initiated_by: UUID,
    is_live_statutory_filing: bool = False,
    dispatch_state: FilingDispatchState = FilingDispatchState.intent_reserved,
    dispatch_intent_at: datetime | None = None,
    dispatched_at: datetime | None = None,
    request_metadata: dict[str, Any] | None = None,
) -> TaxFilingAttemptOut:
    now = utcnow()
    resolved_intent_at = dispatch_intent_at or now
    row = (
        (
            await session.execute(
                sa.insert(tax_filing_attempts_table)
                .values(
                    id=uuid4(),
                    organization_id=organization_id,
                    tax_return_draft_id=draft_id,
                    version_number=version_number,
                    idempotency_key=idempotency_key,
                    provider_name=provider_name,
                    is_live_statutory_filing=bool(is_live_statutory_filing is True),
                    status=FilingAttemptStatus.pending.value,
                    dispatch_state=dispatch_state.value,
                    dispatch_intent_at=resolved_intent_at,
                    dispatched_at=dispatched_at,
                    request_payload_hash=request_payload_hash,
                    request_metadata=dict(request_metadata or {}),
                    provider_reference_id=None,
                    provider_response={},
                    acknowledgement_number=None,
                    acknowledged_at=None,
                    error_code=None,
                    error_message=None,
                    review_item_id=review_item_id,
                    initiated_by=initiated_by,
                    created_at=now,
                    updated_at=now,
                )
                .returning(tax_filing_attempts_table)
            )
        )
        .mappings()
        .one()
    )
    return row_to_tax_filing_attempt(row)


async def update_filing_attempt_record(
    session: AsyncSession,
    *,
    organization_id: UUID,
    attempt_id: UUID,
    status: FilingAttemptStatus,
    dispatch_state: FilingDispatchState | None = None,
    dispatched_at: datetime | None = None,
    is_live_statutory_filing: bool | None = None,
    provider_reference_id: str | None = None,
    provider_response: dict[str, Any] | None = None,
    acknowledgement_number: str | None = None,
    acknowledged_at: datetime | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> TaxFilingAttemptOut:
    now = utcnow()
    values: dict[str, Any] = {"status": status.value, "updated_at": now}
    if dispatch_state is not None:
        values["dispatch_state"] = dispatch_state.value
    if dispatched_at is not None:
        values["dispatched_at"] = dispatched_at
    if is_live_statutory_filing is not None:
        values["is_live_statutory_filing"] = bool(is_live_statutory_filing is True)
    if provider_reference_id is not None:
        values["provider_reference_id"] = provider_reference_id
    if provider_response is not None:
        values["provider_response"] = dict(provider_response)
    if acknowledgement_number is not None:
        values["acknowledgement_number"] = acknowledgement_number
    if acknowledged_at is not None:
        values["acknowledged_at"] = acknowledged_at
    if error_code is not None or status == FilingAttemptStatus.acknowledged:
        values["error_code"] = error_code
    if error_message is not None or status == FilingAttemptStatus.acknowledged:
        values["error_message"] = error_message

    row = (
        (
            await session.execute(
                sa.update(tax_filing_attempts_table)
                .where(
                    tax_filing_attempts_table.c.id == attempt_id,
                    tax_filing_attempts_table.c.organization_id == organization_id,
                )
                .values(**values)
                .returning(tax_filing_attempts_table)
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError(f"Tax filing attempt {attempt_id} was not found.")
    return row_to_tax_filing_attempt(row)
