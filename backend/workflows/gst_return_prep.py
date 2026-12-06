"""Checkpointed durable workflow orchestration for `TaskType.gst_return_prep` (Phase 10)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.framework import run_agent
from backend.agents.tax import AGENT as TAX_AGENT
from backend.agents.tax import TAX_ALLOWED_TOOL_NAMES
from backend.agents.verifier.verifier import verify_gst_task_execution
from backend.core.config import Settings
from backend.core.errors import BadGatewayError, ConflictError, RelayError
from backend.core.events import RuntimeEventSink, sanitize_text
from backend.core.llm import resolve_active_model_id, resolve_persisted_llm_mode
from backend.db.runtime.reviews import (
    create_or_get_review_item,
    verify_and_consume_review_approval,
)
from backend.db.runtime.tables import review_items_table
from backend.db.runtime.tasks import (
    extract_target_period_from_message,
    record_task_event,
    save_workflow_checkpoint,
    update_task_progress,
)
from backend.db.runtime.tools import (
    complete_agent_run,
    create_agent_run,
    record_runtime_audit_event,
    record_simulated_action,
)
from backend.db.tax.gst_returns import (
    list_filing_attempts_for_draft,
    list_tax_discrepancies,
    list_tax_return_drafts,
)
from backend.integrations.gst_provider import UnconfiguredGSTProviderError
from backend.schemas.reviews import ReviewCategory, ReviewRiskLevel
from backend.schemas.shared.enums import AgentResultStatus, EventType, Role, TaskStatus
from backend.schemas.tax import (
    DiscrepancyResolutionStatus,
    DiscrepancySeverity,
    FilingAttemptStatus,
    GstReturnType,
    TaxFilingWorkflowStatus,
)
from backend.services.tax.gst_service import (
    TAX_RETURN_ACTION_TYPE,
    TAX_RETURN_ENTITY_TYPE,
    build_tax_review_payload,
    poll_gst_filing_status,
    request_gst_return_approval,
)
from backend.tools.framework import ExecutionContext, ToolExecutionStatus, execute_tool


async def execute_gst_return_prep_workflow(
    *,
    task_id: UUID,
    organization_id: UUID,
    actor_uid: UUID,
    actor_role: Role,
    message: str | None,
    target_period: str | None,
    factory: Callable[[], Any],
    cfg: Settings,
    persistent_sink: RuntimeEventSink,
    lease_holder: dict[str, Any],
    state: dict[str, Any],
    last_step: int,
    with_tx: Callable[
        [Callable[[], Any], Callable[[AsyncSession], Awaitable[Any]]], Awaitable[Any]
    ],
    abort_if_cancelled_or_rejected: Callable[[], Awaitable[Any]],
    resolve_staff_execution_actor: Callable[..., Awaitable[tuple[UUID, Role] | None]],
    model_client: Any = None,
    fault_injector: Callable[[str], None] | None = None,
    stop_event: asyncio.Event | None = None,
    node_timeout_seconds: float = 360.0,
) -> Any:
    """Execute checkpointed `gst_return_prep` lifecycle after Supervisor planning."""
    from backend.workflows.execute_task import TaskWorkflowOutcome

    resolved_period = target_period or extract_target_period_from_message(message)
    if not resolved_period:

        async def _fail_missing_period(s: AsyncSession) -> TaskWorkflowOutcome:
            err = "Target GST period (YYYY-MM) is required for gst_return_prep."
            await update_task_progress(
                s,
                organization_id=organization_id,
                task_id=task_id,
                status=TaskStatus.failed,
                expected_worker_id=lease_holder["worker_id"],
                expected_fencing_token=lease_holder["token"],
                error_code="VALIDATION_ERROR",
                error_message=err,
                clear_lock=True,
            )
            await record_task_event(
                s,
                organization_id=organization_id,
                task_id=task_id,
                event_type=EventType.task_failed,
                event_subtype="task.failed",
                data={"error_code": "VALIDATION_ERROR", "error_message": err},
            )
            return TaskWorkflowOutcome(
                task_id=task_id,
                status=TaskStatus.failed,
                error_code="VALIDATION_ERROR",
                error_message=err,
            )

        return await with_tx(factory, _fail_missing_period)

    state["target_period"] = resolved_period

    # ------------------------------------------------------------------
    # Step 1: TaxFilingAgent Readiness, Reconciliation & Draft Preparation
    # ------------------------------------------------------------------
    early_stop = await abort_if_cancelled_or_rejected()
    if early_stop is not None:
        return early_stop

    if last_step < 1:
        await with_tx(
            factory,
            lambda s: update_task_progress(
                s,
                organization_id=organization_id,
                task_id=task_id,
                status=TaskStatus.running,
                expected_worker_id=lease_holder["worker_id"],
                expected_fencing_token=lease_holder["token"],
            ),
        )

        async def _run_tax_prep(s: AsyncSession) -> dict[str, Any]:
            step1_tools = frozenset(TAX_ALLOWED_TOOL_NAMES - {"tax.submit_gst_return"})
            ctx = (
                ExecutionContext(
                    organization_id=organization_id,
                    user_id=actor_uid,
                    role=actor_role,
                    task_id=task_id,
                    agent_name="tax",
                    allowed_tools=step1_tools,
                    auth_mode=cfg.AUTH_MODE,
                )
                if actor_role in (Role.reviewer, Role.admin)
                else ExecutionContext.for_system(
                    organization_id=organization_id,
                    user_id=actor_uid,
                    agent_name="tax",
                    allowed_tools=step1_tools,
                    task_id=task_id,
                    settings=cfg,
                )
            )
            if stop_event is not None and stop_event.is_set():
                raise asyncio.CancelledError
            tax_result = await asyncio.wait_for(
                run_agent(
                    TAX_AGENT,
                    task_input={"period": resolved_period, "message": message or ""},
                    execution_context=ctx,
                    model_client=model_client,
                    session=s,
                    event_sink=persistent_sink,
                    settings=cfg,
                    stop_event=stop_event,
                ),
                timeout=node_timeout_seconds,
            )
            if tax_result.status == AgentResultStatus.failed:
                safe_err = sanitize_text(
                    "; ".join(tax_result.errors) or "Tax agent execution failed.",
                    settings=cfg,
                    max_len=300,
                )
                err_code = str(tax_result.data.get("error_code") or "TAX_AGENT_FAILED")
                if bool(tax_result.data.get("retryable")):
                    raise BadGatewayError(safe_err)
                await update_task_progress(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    status=TaskStatus.failed,
                    expected_worker_id=lease_holder["worker_id"],
                    expected_fencing_token=lease_holder["token"],
                    error_code=err_code,
                    error_message=safe_err,
                    summary_output={"status": "failed", "error_code": err_code},
                    clear_lock=True,
                )
                await save_workflow_checkpoint(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    workflow_name="gst_return_prep",
                    step_index=1,
                    node_name="tax_prepare_failed",
                    state={**state, "target_period": resolved_period, "error_code": err_code},
                    status="failed",
                    secrets=cfg.secret_values(),
                )
                await record_task_event(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    event_type=EventType.task_failed,
                    event_subtype="task.failed",
                    data={"error_code": err_code, "error_message": safe_err},
                )
                return {
                    "failed_outcome": TaskWorkflowOutcome(
                        task_id=task_id,
                        status=TaskStatus.failed,
                        resumed_from_step=last_step,
                        error_code=err_code,
                        error_message=safe_err,
                    )
                }
            drafts = await list_tax_return_drafts(
                s, organization_id=organization_id, period=resolved_period
            )
            open_crit = [
                d
                for d in await list_tax_discrepancies(
                    s, organization_id=organization_id, period=resolved_period
                )
                if d.severity == DiscrepancySeverity.critical
                and d.resolution_status == DiscrepancyResolutionStatus.open
            ]
            created_reviews: list[UUID] = []
            blocking_review_ids: list[UUID] = []

            has_blocking_validation = any(
                not d.validation_report.is_ready_for_filing
                or d.validation_report.blocking_error_count > 0
                for d in drafts
            )
            if has_blocking_validation or open_crit:
                disc_summary = (
                    f"GST readiness/reconciliation issues for {resolved_period} require human "
                    "resolution before return approval."
                )
                rev_row, _ = await create_or_get_review_item(
                    s,
                    organization_id=organization_id,
                    action_type="tax.resolve_gst_blocker",
                    entity_type="tax_period",
                    entity_id=drafts[0].tax_period_id if drafts else task_id,
                    kind="gst_reconciliation_discrepancy",
                    review_category=ReviewCategory.gst_reconciliation_discrepancy,
                    risk_level=ReviewRiskLevel.high,
                    title=disc_summary,
                    summary=disc_summary,
                    evidence={
                        "period": resolved_period,
                        "open_critical_discrepancies": len(open_crit),
                        "validation_errors": sum(
                            d.validation_report.blocking_error_count for d in drafts
                        ),
                    },
                    suggested_action=(
                        "Fix missing GSTIN/invoice errors in Bookkeeping or resolve GST "
                        "discrepancies, then approve."
                    ),
                    proposed_payload={
                        "period": resolved_period,
                        "drafts": [str(d.id) for d in drafts],
                    },
                    requested_by=actor_uid,
                    task_id=task_id,
                )
                blocking_review_ids.append(rev_row["id"])
            else:
                for d in drafts:
                    if d.status in (
                        TaxFilingWorkflowStatus.submitted,
                        TaxFilingWorkflowStatus.filed_and_acknowledged,
                    ):
                        continue
                    has_valid_existing_approval = False
                    if d.review_item_id is not None:
                        try:
                            await verify_and_consume_review_approval(
                                s,
                                organization_id=organization_id,
                                review_id=d.review_item_id,
                                expected_action_type=TAX_RETURN_ACTION_TYPE,
                                expected_entity_type=TAX_RETURN_ENTITY_TYPE,
                                expected_entity_id=d.id,
                                live_payload=build_tax_review_payload(d),
                                executing_actor_id=actor_uid,
                                consume=False,
                                expected_category=ReviewCategory.gst_return_approval,
                            )
                            has_valid_existing_approval = True
                        except (ConflictError, RelayError):
                            has_valid_existing_approval = False
                    if has_valid_existing_approval:
                        continue
                    _, rev = await request_gst_return_approval(
                        s,
                        organization_id=organization_id,
                        draft_id=d.id,
                        actor_user_id=actor_uid,
                        actor_role=actor_role.value,
                        task_id=task_id,
                    )
                    created_reviews.append(rev["id"])

            next_state = {
                **state,
                "target_period": resolved_period,
                "draft_ids": [str(d.id) for d in drafts],
                "review_item_ids": [str(rid) for rid in [*blocking_review_ids, *created_reviews]],
            }
            await save_workflow_checkpoint(
                s,
                organization_id=organization_id,
                task_id=task_id,
                workflow_name="gst_return_prep",
                step_index=1,
                node_name="tax_prepare",
                state=next_state,
                status="active",
                secrets=cfg.secret_values(),
            )
            return {
                "state": next_state,
                "pause_review_ids": [*blocking_review_ids, *created_reviews],
            }

        prep_out = await with_tx(factory, _run_tax_prep)
        if prep_out.get("failed_outcome") is not None:
            return prep_out["failed_outcome"]
        state = prep_out["state"]
        last_step = 1
        if fault_injector is not None:
            fault_injector("after_tax_prepare")

        pause_reviews = prep_out["pause_review_ids"]
        if pause_reviews:
            await with_tx(
                factory,
                lambda s: update_task_progress(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    status=TaskStatus.waiting_approval,
                    expected_worker_id=lease_holder["worker_id"],
                    expected_fencing_token=lease_holder["token"],
                    clear_lock=True,
                ),
            )
            return TaskWorkflowOutcome(
                task_id=task_id,
                status=TaskStatus.waiting_approval,
                paused_for_review=True,
                review_item_ids=pause_reviews,
                summary_output={
                    "status": "waiting_approval",
                    "period": resolved_period,
                    "draft_ids": state.get("draft_ids") or [],
                },
            )

    # ------------------------------------------------------------------
    # Step 2: Execute HITL-Approved GST Return Submissions via ToolExecutor
    # ------------------------------------------------------------------
    early_stop = await abort_if_cancelled_or_rejected()
    if early_stop is not None:
        return early_stop

    if last_step < 2:
        step2_holder: dict[str, Any] = {}

        async def _prepare_step2(s: AsyncSession) -> Any:
            staff_actor = await resolve_staff_execution_actor(
                s,
                organization_id=organization_id,
                task_id=task_id,
                fallback_user_id=actor_uid,
                fallback_role=actor_role,
                auth_mode=cfg.AUTH_MODE,
            )
            if staff_actor is None:
                rev_rows = (
                    (
                        await s.execute(
                            sa.select(review_items_table).where(
                                review_items_table.c.organization_id == organization_id,
                                review_items_table.c.task_id == task_id,
                                review_items_table.c.status.in_(
                                    (
                                        "pending",
                                        "claimed",
                                        "changes_requested",
                                        "information_requested",
                                    )
                                ),
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                pending_ids = [r["id"] for r in rev_rows]
                await update_task_progress(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    status=TaskStatus.waiting_approval,
                    expected_worker_id=lease_holder["worker_id"],
                    expected_fencing_token=lease_holder["token"],
                    clear_lock=True,
                )
                return TaskWorkflowOutcome(
                    task_id=task_id,
                    status=TaskStatus.waiting_approval,
                    paused_for_review=True,
                    review_item_ids=pending_ids,
                )

            staff_uid, staff_role = staff_actor
            await update_task_progress(
                s,
                organization_id=organization_id,
                task_id=task_id,
                status=TaskStatus.running,
                expected_worker_id=lease_holder["worker_id"],
                expected_fencing_token=lease_holder["token"],
            )
            exec_run_id = uuid4()
            await create_agent_run(
                s,
                run_id=exec_run_id,
                organization_id=organization_id,
                task_id=task_id,
                agent_name="tax",
                step_name="tax_execute_filing",
                llm_mode=resolve_persisted_llm_mode(cfg),
                model_id=resolve_active_model_id(cfg),
                input_summary={"period": resolved_period, "staff_actor": str(staff_uid)},
                secrets=cfg.secret_values(),
            )
            drafts = await list_tax_return_drafts(
                s, organization_id=organization_id, period=resolved_period
            )
            # Ensure returns are created/requested if paused earlier on blocker review only
            for d in drafts:
                if (
                    d.status == TaxFilingWorkflowStatus.draft
                    or d.status == TaxFilingWorkflowStatus.discrepancies_found
                ) and d.review_item_id is None:
                    await request_gst_return_approval(
                        s,
                        organization_id=organization_id,
                        draft_id=d.id,
                        actor_user_id=actor_uid,
                        actor_role=actor_role.value,
                        task_id=task_id,
                    )
            step2_holder["ctx"] = ExecutionContext(
                organization_id=organization_id,
                user_id=staff_uid,
                role=staff_role,
                task_id=task_id,
                agent_run_id=exec_run_id,
                agent_name="tax",
                allowed_tools=TAX_ALLOWED_TOOL_NAMES,
                auth_mode=cfg.AUTH_MODE,
            )
            step2_holder["run_id"] = exec_run_id
            step2_holder["drafts"] = await list_tax_return_drafts(
                s, organization_id=organization_id, period=resolved_period
            )
            return None

        pause_res = await with_tx(factory, _prepare_step2)
        if pause_res is not None:
            return pause_res

        staff_ctx: ExecutionContext = step2_holder["ctx"]
        exec_run_id: UUID = step2_holder["run_id"]
        drafts_to_file = step2_holder["drafts"]
        filed_drafts: list[dict[str, Any]] = []

        # Order GSTR-1 then GSTR-3B deterministically
        drafts_sorted = sorted(
            drafts_to_file,
            key=lambda d: 0 if d.return_type == GstReturnType.gstr_1 else 1,
        )
        for d in drafts_sorted:
            if d.status in (
                TaxFilingWorkflowStatus.submitted,
                TaxFilingWorkflowStatus.filed_and_acknowledged,
            ):
                filed_drafts.append(
                    {
                        "draft_id": str(d.id),
                        "return_type": d.return_type.value,
                        "status": d.status.value,
                        "acknowledgement_number": d.filed_acknowledgement_number,
                    }
                )
                continue

            if d.status == TaxFilingWorkflowStatus.submission_pending:
                async with factory() as lookup_sess:
                    pend_attempts = await list_filing_attempts_for_draft(
                        lookup_sess, organization_id=organization_id, draft_id=d.id
                    )
                reconcile_att = next(
                    (
                        a
                        for a in pend_attempts
                        if a.version_number == d.current_version
                        and a.status in (FilingAttemptStatus.pending, FilingAttemptStatus.uncertain)
                    ),
                    None,
                )
                if reconcile_att is not None:
                    async with factory() as poll_sess:
                        polled_att, polled_d = await poll_gst_filing_status(
                            poll_sess,
                            organization_id=organization_id,
                            attempt_id=reconcile_att.id,
                            actor_user_id=staff_ctx.user_id,
                            actor_role=staff_ctx.role.value,
                            provider_mode=state.get("provider_mode"),
                        )
                    if polled_d.status in (
                        TaxFilingWorkflowStatus.submitted,
                        TaxFilingWorkflowStatus.filed_and_acknowledged,
                    ):
                        filed_drafts.append(
                            {
                                "draft_id": str(polled_d.id),
                                "return_type": polled_d.return_type.value,
                                "status": polled_d.status.value,
                                "acknowledgement_number": polled_d.filed_acknowledgement_number,
                            }
                        )
                        continue
                    d = polled_d
                    if polled_att.status == FilingAttemptStatus.uncertain:
                        err_code = polled_att.error_code or "FILING_UNCERTAIN"
                        err_msg = (
                            polled_att.error_message
                            or "Previous filing attempt requires manual GST portal reconciliation."
                        )

                        async def _fail_uncertain(
                            s: AsyncSession,
                            _code: str = err_code,
                            _msg: str = err_msg,
                        ) -> TaskWorkflowOutcome:
                            await update_task_progress(
                                s,
                                organization_id=organization_id,
                                task_id=task_id,
                                status=TaskStatus.failed,
                                expected_worker_id=lease_holder["worker_id"],
                                expected_fencing_token=lease_holder["token"],
                                error_code=_code,
                                error_message=_msg,
                                clear_lock=True,
                            )
                            await complete_agent_run(
                                s,
                                organization_id=organization_id,
                                run_id=exec_run_id,
                                status="failed",
                                error_code=_code,
                                error_message=_msg,
                                secrets=cfg.secret_values(),
                            )
                            return TaskWorkflowOutcome(
                                task_id=task_id,
                                status=TaskStatus.failed,
                                error_code=_code,
                                error_message=_msg,
                            )

                        return await with_tx(factory, _fail_uncertain)

            async with factory() as att_sess:
                existing_attempts = await list_filing_attempts_for_draft(
                    att_sess,
                    organization_id=organization_id,
                    draft_id=d.id,
                )
            failed_for_ver = sum(
                1
                for att in existing_attempts
                if att.version_number == d.current_version
                and att.status == FilingAttemptStatus.failed
            )
            idem = (
                f"task-{task_id}-{d.id}-v{d.current_version}-retry-{failed_for_ver}"
                if failed_for_ver > 0
                else f"task-{task_id}-{d.id}-v{d.current_version}"
            )
            submit_args: dict[str, Any] = {
                "draft_id": str(d.id),
                "idempotency_key": idem,
                "expected_version": d.current_version,
                **({"review_id": str(d.review_item_id)} if d.review_item_id else {}),
            }
            if state.get("provider_mode") is not None:
                submit_args["provider_mode"] = state["provider_mode"]
            if state.get("simulated_provider_mode") is not None:
                submit_args["simulated_provider_mode"] = state["simulated_provider_mode"]
            try:
                async with factory() as tool_sess:
                    tool_res = await execute_tool(
                        tool_name="tax.submit_gst_return",
                        arguments=submit_args,
                        execution_context=staff_ctx,
                        session=tool_sess,
                        event_sink=persistent_sink,
                        settings=cfg,
                        idempotency_key=idem,
                        persist_db_audit=True,
                    )
            except UnconfiguredGSTProviderError as exc:
                err_code = exc.code
                err_msg = exc.message

                async def _fail_provider(
                    s: AsyncSession,
                    _code: str = err_code,
                    _msg: str = err_msg,
                ) -> TaskWorkflowOutcome:
                    await update_task_progress(
                        s,
                        organization_id=organization_id,
                        task_id=task_id,
                        status=TaskStatus.failed,
                        expected_worker_id=lease_holder["worker_id"],
                        expected_fencing_token=lease_holder["token"],
                        error_code=_code,
                        error_message=_msg,
                        clear_lock=True,
                    )
                    await complete_agent_run(
                        s,
                        organization_id=organization_id,
                        run_id=exec_run_id,
                        status="failed",
                        error_code=_code,
                        error_message=_msg,
                        secrets=cfg.secret_values(),
                    )
                    return TaskWorkflowOutcome(
                        task_id=task_id,
                        status=TaskStatus.failed,
                        error_code=_code,
                        error_message=_msg,
                    )

                return await with_tx(factory, _fail_provider)

            if tool_res.status == ToolExecutionStatus.approval_required:
                res_err_msg = tool_res.error_message
                res_rev_id = tool_res.review_item_id

                async def _pause_for_return_review(
                    s: AsyncSession,
                    _err_msg: str | None = res_err_msg,
                    _rev_id: UUID | None = res_rev_id,
                ) -> TaskWorkflowOutcome:
                    pending_rows = (
                        await s.execute(
                            sa.select(review_items_table.c.id).where(
                                review_items_table.c.organization_id == organization_id,
                                review_items_table.c.task_id == task_id,
                                review_items_table.c.status.in_(
                                    (
                                        "pending",
                                        "claimed",
                                        "changes_requested",
                                        "information_requested",
                                    )
                                ),
                            )
                        )
                    ).all()
                    pending_ids = [r[0] for r in pending_rows]
                    if not pending_ids and _rev_id is not None:
                        pending_ids = [_rev_id]
                    await update_task_progress(
                        s,
                        organization_id=organization_id,
                        task_id=task_id,
                        status=TaskStatus.waiting_approval,
                        expected_worker_id=lease_holder["worker_id"],
                        expected_fencing_token=lease_holder["token"],
                        clear_lock=True,
                    )
                    await complete_agent_run(
                        s,
                        organization_id=organization_id,
                        run_id=exec_run_id,
                        status="needs_review",
                        error_message=_err_msg,
                        needs_review=True,
                        secrets=cfg.secret_values(),
                    )
                    return TaskWorkflowOutcome(
                        task_id=task_id,
                        status=TaskStatus.waiting_approval,
                        paused_for_review=True,
                        review_item_ids=pending_ids,
                    )

                return await with_tx(factory, _pause_for_return_review)

            out = tool_res.output or {}
            if (
                tool_res.status
                not in (
                    ToolExecutionStatus.succeeded,
                    ToolExecutionStatus.replayed,
                )
                or out.get("status") == FilingAttemptStatus.failed.value
                or out.get("draft_status") == TaxFilingWorkflowStatus.filing_failed.value
            ):
                res_msg = tool_res.error_message or "GST filing tool execution failed."
                res_code = tool_res.error_code or "TAX_FILING_FAILED"

                async def _fail_submit(
                    s: AsyncSession,
                    _msg: str = res_msg,
                    _code: str = res_code,
                ) -> TaskWorkflowOutcome:
                    await update_task_progress(
                        s,
                        organization_id=organization_id,
                        task_id=task_id,
                        status=TaskStatus.failed,
                        expected_worker_id=lease_holder["worker_id"],
                        expected_fencing_token=lease_holder["token"],
                        error_code=_code,
                        error_message=_msg,
                        clear_lock=True,
                    )
                    await complete_agent_run(
                        s,
                        organization_id=organization_id,
                        run_id=exec_run_id,
                        status="failed",
                        error_code=_code,
                        error_message=_msg,
                        secrets=cfg.secret_values(),
                    )
                    return TaskWorkflowOutcome(
                        task_id=task_id,
                        status=TaskStatus.failed,
                        error_code=_code,
                        error_message=_msg,
                    )

                return await with_tx(factory, _fail_submit)

            filed_drafts.append(
                {
                    "draft_id": str(d.id),
                    "return_type": d.return_type.value,
                    "status": out.get("draft_status"),
                    "acknowledgement_number": out.get("acknowledgement_number"),
                }
            )

        async def _checkpoint_step2(s: AsyncSession) -> dict[str, Any]:
            await complete_agent_run(
                s,
                organization_id=organization_id,
                run_id=exec_run_id,
                status="completed",
                output_result={"filed_drafts": filed_drafts},
                confidence=1.0,
                needs_review=False,
                secrets=cfg.secret_values(),
            )
            nxt = {**state, "filed_drafts": filed_drafts}
            await save_workflow_checkpoint(
                s,
                organization_id=organization_id,
                task_id=task_id,
                workflow_name="gst_return_prep",
                step_index=2,
                node_name="tax_execute",
                state=nxt,
                status="active",
                secrets=cfg.secret_values(),
            )
            return nxt

        state = await with_tx(factory, _checkpoint_step2)
        last_step = 2

    # ------------------------------------------------------------------
    # Step 3: Independent Fail-Closed Verifier & Task Completion
    # ------------------------------------------------------------------
    async def _verify_and_finalize(s: AsyncSession) -> TaskWorkflowOutcome:
        verdict = await verify_gst_task_execution(
            s,
            organization_id=organization_id,
            task_id=task_id,
            target_period=resolved_period,
        )
        await record_task_event(
            s,
            organization_id=organization_id,
            task_id=task_id,
            event_type=EventType.verification_completed,
            event_subtype="verifier.passed" if verdict.passed else "verifier.failed",
            data=verdict.model_dump(mode="json"),
        )
        if not verdict.passed:
            await update_task_progress(
                s,
                organization_id=organization_id,
                task_id=task_id,
                status=TaskStatus.failed,
                expected_worker_id=lease_holder["worker_id"],
                expected_fencing_token=lease_holder["token"],
                error_code="VERIFICATION_FAILED",
                error_message=verdict.summary,
                summary_output={"status": "failed", "verifier": verdict.model_dump(mode="json")},
                clear_lock=True,
            )
            await save_workflow_checkpoint(
                s,
                organization_id=organization_id,
                task_id=task_id,
                workflow_name="gst_return_prep",
                step_index=3,
                node_name="verifier_failed",
                state={**state, "verdict": verdict.model_dump(mode="json")},
                status="failed",
                secrets=cfg.secret_values(),
            )
            await record_task_event(
                s,
                organization_id=organization_id,
                task_id=task_id,
                event_type=EventType.task_failed,
                event_subtype="task.failed",
                data={"error_code": "VERIFICATION_FAILED", "error_message": verdict.summary},
            )
            return TaskWorkflowOutcome(
                task_id=task_id,
                status=TaskStatus.failed,
                resumed_from_step=last_step,
                error_code="VERIFICATION_FAILED",
                error_message=verdict.summary,
            )

        sim = await record_simulated_action(
            s,
            organization_id=organization_id,
            task_id=task_id,
            kind="gst_compliance_workflow_summary",
            payload={
                "period": resolved_period,
                "filed_drafts": state.get("filed_drafts") or [],
                "verifier_passed": True,
            },
            created_by=actor_uid,
            secrets=cfg.secret_values(),
        )
        summary_out = {
            "status": "completed",
            "target_period": resolved_period,
            "filed_drafts": state.get("filed_drafts") or [],
            "verifier": verdict.model_dump(mode="json"),
            "simulated_action_id": str(sim.id),
        }
        await update_task_progress(
            s,
            organization_id=organization_id,
            task_id=task_id,
            status=TaskStatus.completed,
            expected_worker_id=lease_holder["worker_id"],
            expected_fencing_token=lease_holder["token"],
            summary_output=summary_out,
            clear_lock=True,
        )
        await save_workflow_checkpoint(
            s,
            organization_id=organization_id,
            task_id=task_id,
            workflow_name="gst_return_prep",
            step_index=3,
            node_name="finalize",
            state={**state, "verdict": verdict.model_dump(mode="json")},
            status="completed",
            secrets=cfg.secret_values(),
        )
        await record_task_event(
            s,
            organization_id=organization_id,
            task_id=task_id,
            event_type=EventType.output_ready,
            event_subtype="output.ready",
            data=summary_out,
        )
        await record_task_event(
            s,
            organization_id=organization_id,
            task_id=task_id,
            event_type=EventType.task_status,
            event_subtype="task.completed",
            data={"task_id": str(task_id), "status": TaskStatus.completed.value},
        )
        await record_runtime_audit_event(
            s,
            organization_id=organization_id,
            task_id=task_id,
            actor_user_id=actor_uid,
            actor_role=actor_role.value,
            event_type="task.completed",
            entity_type="task",
            entity_id=task_id,
            details={
                "task_type": "gst_return_prep",
                "period": resolved_period,
                "simulated_action_id": str(sim.id),
            },
            secrets=cfg.secret_values(),
        )
        return TaskWorkflowOutcome(
            task_id=task_id,
            status=TaskStatus.completed,
            paused_for_review=False,
            resumed_from_step=last_step,
            summary_output=summary_out,
        )

    return await with_tx(factory, _verify_and_finalize)
