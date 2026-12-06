"""Durable checkpointed task workflow orchestrator (`execute_task`).

Note on orchestration engine:
  `langgraph` is not installed in this environment (`pyproject.toml`), so orchestration uses
  a deterministic async node-and-checkpoint state machine persisted in PostgreSQL
  `workflow_checkpoints`. Every node boundary commits an explicit checkpoint before
  advancing, enabling real crash/restart recovery without duplicating committed side effects.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, Literal
from uuid import UUID, uuid4

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.bookkeeping import AGENT as BOOKKEEPING_AGENT
from backend.agents.bookkeeping import BOOKKEEPING_ALLOWED_TOOL_NAMES
from backend.agents.framework import run_agent
from backend.agents.supervisor.planner import build_execution_plan, emit_supervisor_plan_event
from backend.agents.verifier.verifier import verify_task_execution
from backend.core.config import Settings, get_settings
from backend.core.errors import BadGatewayError, ForbiddenError, NotFoundError
from backend.core.events import (
    RuntimeEventSink,
    emit_runtime_event,
    sanitize_event_data,
    sanitize_text,
)
from backend.core.llm import (
    resolve_active_model_id,
    resolve_llm_provider,
    resolve_persisted_llm_mode,
)
from backend.db.bookkeeping.accounting import (
    get_accounting_expense,
    get_accounting_invoice,
)
from backend.db.bookkeeping.masters import (
    close_financial_period,
    get_financial_period_by_code,
)
from backend.db.bookkeeping.masters import (
    list_review_items as list_bk_review_items,
)
from backend.db.documents import documents_table, user_profiles_table
from backend.db.runtime.events import PersistentRuntimeEventSink
from backend.db.runtime.reviews import create_or_get_review_item
from backend.db.runtime.tables import review_items_table
from backend.db.runtime.tasks import (
    StaleTaskLeaseError,
    claim_direct_task_lease,
    get_latest_workflow_checkpoint,
    get_task_row,
    is_task_cancel_requested,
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
from backend.db.tenancy import get_client_summary_by_id, verify_staff_org_membership
from backend.rules.bookkeeping.monthly_close_rules import extract_extraction_period_hint
from backend.schemas.accounting import BookkeepingReviewStatus, FinancialPeriodStatus
from backend.schemas.bookkeeping import DocumentExtractionOut
from backend.schemas.shared.enums import (
    AgentResultStatus,
    EventType,
    Role,
    TaskStatus,
    TaskType,
)
from backend.services.document_extractors import resolve_document_extractor
from backend.tools.bookkeeping import use_bookkeeping_tool_deps
from backend.tools.bookkeeping.approval import (
    _expense_payload_snapshot,
    _invoice_payload_snapshot,
)
from backend.tools.framework import ExecutionContext, ToolExecutionStatus, execute_tool
from backend.workflows.gst_return_prep import execute_gst_return_prep_workflow
from backend.workflows.hitl_reprocessing import (
    evaluate_task_review_rows,
    reprocess_single_change_requested_review,
)

_BOOKKEEPING_STEP2_SAFE_TOOLS: frozenset[str] = frozenset(
    {
        "bookkeeping.get_document_extractions",
        "bookkeeping.list_accounts",
        "bookkeeping.list_parties",
        "bookkeeping.list_financial_periods",
        "bookkeeping.prepare_invoice_from_extraction",
        "bookkeeping.prepare_expense_from_extraction",
        "bookkeeping.list_invoices",
        "bookkeeping.list_expenses",
        "bookkeeping.get_invoice_validation_status",
        "bookkeeping.get_expense_validation_status",
        "bookkeeping.list_reviews",
        "bookkeeping.get_period_close_status",
    }
)


class TaskWorkflowOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: UUID
    status: TaskStatus
    paused_for_review: bool = False
    resumed_from_step: int | None = None
    review_item_ids: list[UUID] = Field(default_factory=list)
    summary_output: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None


class _SingleSessionFactory:
    """Wrap an already-open caller AsyncSession cleanly without closing it."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[AsyncSession]:
        yield self._session


async def _with_tx(
    session_factory: Callable[[], Any],
    fn: Callable[[AsyncSession], Awaitable[Any]],
) -> Any:
    async with session_factory() as session:
        if session.in_transaction():
            return await fn(session)
        async with session.begin():
            return await fn(session)


async def _without_tx(
    session_factory: Callable[[], Any],
    fn: Callable[[AsyncSession], Awaitable[Any]],
) -> Any:
    """Run tools declaring manages_own_transactions=True outside an active caller transaction."""
    async with session_factory() as session:
        return await fn(session)


async def _resolve_active_profile(
    session: AsyncSession,
    *,
    user_id: UUID,
    organization_id: UUID,
    auth_mode: Literal["dev", "prod"] = "dev",
) -> tuple[UUID, Role]:
    if auth_mode == "prod":
        client_obj = await get_client_summary_by_id(
            session, organization_id=organization_id, require_active=True
        )
        if client_obj is None:
            raise ForbiddenError("Target task organization does not exist or is inactive.")
    row = (
        (
            await session.execute(
                sa.select(user_profiles_table).where(user_profiles_table.c.id == user_id)
            )
        )
        .mappings()
        .first()
    )
    if row is None or not bool(row["is_active"]):
        raise ForbiddenError("Task initiating user profile is missing or inactive.")
    role = Role(row["role"])
    if role == Role.client and row["organization_id"] != organization_id:
        raise ForbiddenError("Client user does not belong to target task organization.")
    if role in (Role.reviewer, Role.admin):
        if row["organization_id"] is not None:
            raise ForbiddenError("Staff user profiles must remain organization-unscoped.")
        if auth_mode == "prod":
            await verify_staff_org_membership(
                session,
                user_id=user_id,
                expected_role=role,
                organization_id=organization_id,
            )
    return user_id, role


async def _resolve_staff_execution_actor(
    session: AsyncSession,
    *,
    organization_id: UUID,
    task_id: UUID,
    fallback_user_id: UUID,
    fallback_role: Role,
    auth_mode: Literal["dev", "prod"] = "dev",
) -> tuple[UUID, Role] | None:
    """Resolve an active staff (reviewer/admin) actor from approved reviews or staff initiator."""
    rev_rows = (
        (
            await session.execute(
                sa.select(review_items_table)
                .where(
                    review_items_table.c.organization_id == organization_id,
                    review_items_table.c.task_id == task_id,
                    review_items_table.c.status.in_(("approved", "modified")),
                    review_items_table.c.decided_by.is_not(None),
                )
                .order_by(review_items_table.c.decided_at.desc())
            )
        )
        .mappings()
        .all()
    )
    for r in rev_rows:
        approver_id = r["decided_by"]
        if approver_id is None:
            continue
        prof = (
            (
                await session.execute(
                    sa.select(user_profiles_table).where(user_profiles_table.c.id == approver_id)
                )
            )
            .mappings()
            .first()
        )
        if (
            prof is not None
            and bool(prof["is_active"])
            and prof["role"] in (Role.reviewer.value, Role.admin.value)
        ):
            approver_role = Role(prof["role"])
            if auth_mode == "prod":
                try:
                    await verify_staff_org_membership(
                        session,
                        user_id=prof["id"],
                        expected_role=approver_role,
                        organization_id=organization_id,
                    )
                except ForbiddenError:
                    continue
            return prof["id"], approver_role

    if fallback_role in (Role.reviewer, Role.admin):
        if auth_mode == "prod":
            try:
                await verify_staff_org_membership(
                    session,
                    user_id=fallback_user_id,
                    expected_role=fallback_role,
                    organization_id=organization_id,
                )
            except ForbiddenError:
                return None
        return fallback_user_id, fallback_role
    return None


async def execute_task(
    task_id: UUID,
    organization_id: UUID,
    user_id: UUID,
    task_type: TaskType | str,
    message: str | None,
    document_ids: list[UUID],
    *,
    worker_id: str | None = None,
    lease_fencing_token: int | None = None,
    session: AsyncSession | None = None,
    session_factory: Callable[[], Any] | None = None,
    settings: Settings | None = None,
    storage_client: Any = None,
    model_client: Any = None,
    extractor: Any = None,
    event_sink: RuntimeEventSink | None = None,
    fault_injector: Callable[[str], None] | None = None,
    stop_event: asyncio.Event | None = None,
    node_timeout_seconds: float = 360.0,
) -> TaskWorkflowOutcome:
    """Execute a queued/resumed task with checkpointed rules and injected LLM providers."""
    cfg = settings or get_settings()

    if session_factory is None:
        if session is None:
            raise NotFoundError("Either session or session_factory is required for execute_task.")
        factory: Callable[[], Any] = _SingleSessionFactory(session)
    else:
        factory = session_factory

    persistent_sink = PersistentRuntimeEventSink(
        session_factory=factory if session_factory is not None else None,
        session=session if session_factory is None else None,
        delegate=event_sink,
    )

    lease_holder: dict[str, Any] = {
        "worker_id": worker_id,
        "token": lease_fencing_token,
    }

    async def _abort_if_cancelled_or_rejected() -> TaskWorkflowOutcome | None:
        async def _check(s: AsyncSession) -> TaskWorkflowOutcome | None:
            w_id = lease_holder["worker_id"]
            f_tok = lease_holder["token"]
            if await is_task_cancel_requested(s, organization_id=organization_id, task_id=task_id):
                await update_task_progress(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    status=TaskStatus.cancelled,
                    expected_worker_id=w_id,
                    expected_fencing_token=f_tok,
                    clear_lock=True,
                )
                await save_workflow_checkpoint(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    workflow_name="monthly_close",
                    step_index=99,
                    node_name="cancelled",
                    state={"reason": "cancel_requested"},
                    status="cancelled",
                )
                await record_task_event(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    event_type=EventType.task_status,
                    event_subtype="task.cancelled",
                    data={"task_id": str(task_id), "status": TaskStatus.cancelled.value},
                )
                return TaskWorkflowOutcome(
                    task_id=task_id,
                    status=TaskStatus.cancelled,
                    summary_output={"status": "cancelled"},
                )

            all_reviews = (
                (
                    await s.execute(
                        sa.select(review_items_table).where(
                            review_items_table.c.organization_id == organization_id,
                            review_items_table.c.task_id == task_id,
                        )
                    )
                )
                .mappings()
                .all()
            )
            gate = evaluate_task_review_rows(list(all_reviews))
            rejected = gate.rejected_blockers
            if rejected:
                reasons = [f"{r['kind']} ({r['status']})" for r in rejected]
                err_msg = (
                    "Human review blocked execution without performing consequential actions: "
                    + "; ".join(reasons)
                )
                await update_task_progress(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    status=TaskStatus.failed,
                    expected_worker_id=w_id,
                    expected_fencing_token=f_tok,
                    error_code="REVIEW_REJECTED",
                    error_message=err_msg,
                    summary_output={"status": "failed", "rejected_reviews": reasons},
                    clear_lock=True,
                )
                await save_workflow_checkpoint(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    workflow_name="monthly_close",
                    step_index=98,
                    node_name="review_rejected",
                    state={"rejected_reviews": reasons},
                    status="failed",
                )
                await record_task_event(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    event_type=EventType.verification_completed,
                    event_subtype="verifier.failed",
                    data={"passed": False, "reason": err_msg},
                )
                await record_task_event(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    event_type=EventType.task_failed,
                    event_subtype="task.failed",
                    data={"error_code": "REVIEW_REJECTED", "error_message": err_msg},
                )
                return TaskWorkflowOutcome(
                    task_id=task_id,
                    status=TaskStatus.failed,
                    error_code="REVIEW_REJECTED",
                    error_message=err_msg,
                    summary_output={"status": "failed", "rejected_reviews": reasons},
                )
            return None

        return await _with_tx(factory, _check)

    # Initial pre-flight: load task + latest checkpoint + initiating actor
    async def _load_state(s: AsyncSession) -> dict[str, Any]:
        t_row = await get_task_row(s, task_id=task_id, organization_id=organization_id)
        if t_row is None:
            raise NotFoundError(f"Task {task_id} was not found in organization {organization_id}.")
        if lease_holder["worker_id"] is None and lease_holder["token"] is None:
            if t_row.get("locked_by") is not None:
                raise StaleTaskLeaseError(
                    f"Task {task_id} is leased by '{t_row.get('locked_by')}'; "
                    "cannot execute unfenced."
                )
            direct_wid = f"direct-{uuid4().hex[:8]}"
            direct_tok = await claim_direct_task_lease(
                s,
                organization_id=organization_id,
                task_id=task_id,
                worker_id=direct_wid,
            )
            lease_holder["worker_id"] = direct_wid
            lease_holder["token"] = direct_tok
            t_row = await get_task_row(s, task_id=task_id, organization_id=organization_id)
            assert t_row is not None
        elif (
            t_row.get("locked_by") != lease_holder["worker_id"]
            or int(t_row.get("lease_fencing_token", 0)) != lease_holder["token"]
        ):
            raise StaleTaskLeaseError(
                f"Worker '{lease_holder['worker_id']}' does not hold active lease "
                f"on task {task_id}."
            )
        actor_uid, actor_role = await _resolve_active_profile(
            s, user_id=user_id, organization_id=organization_id, auth_mode=cfg.AUTH_MODE
        )
        cp = await get_latest_workflow_checkpoint(
            s, organization_id=organization_id, task_id=task_id
        )
        docs = (
            (
                await s.execute(
                    sa.select(documents_table).where(
                        documents_table.c.organization_id == organization_id,
                        documents_table.c.id.in_(document_ids or []),
                    )
                )
            )
            .mappings()
            .all()
            if document_ids
            else []
        )
        return {
            "task": dict(t_row),
            "actor_uid": actor_uid,
            "actor_role": actor_role,
            "checkpoint": dict(cp) if cp is not None else None,
            "docs": [dict(d) for d in docs],
        }

    loaded = await _with_tx(factory, _load_state)
    early_stop = await _abort_if_cancelled_or_rejected()
    if early_stop is not None:
        return early_stop
    actor_uid: UUID = loaded["actor_uid"]
    actor_role: Role = loaded["actor_role"]
    cp_row = loaded["checkpoint"]
    last_step = int(cp_row["step_index"]) if cp_row is not None else -1
    state: dict[str, Any] = dict(cp_row["state_json"]) if cp_row is not None else {}
    target_period: str | None = state.get("target_period") or loaded["task"].get("target_period")
    effective_document_ids: list[UUID] = [
        d if isinstance(d, UUID) else UUID(str(d))
        for d in (loaded["task"].get("document_ids") or document_ids or [])
    ]

    # ------------------------------------------------------------------
    # Step 0: Supervisor Planning & Routing
    # ------------------------------------------------------------------
    raw_task_type = str(getattr(task_type, "value", task_type))
    if last_step < 0:
        plan = build_execution_plan(
            task_type=raw_task_type,
            message=message,
            document_ids=document_ids,
            documents_meta=loaded["docs"],
            target_period=target_period,
        )

        async def _save_plan(s: AsyncSession) -> None:
            sup_run = await create_agent_run(
                s,
                organization_id=organization_id,
                task_id=task_id,
                agent_name="supervisor",
                step_name="plan",
                llm_mode=resolve_persisted_llm_mode(cfg),
                model_id=resolve_active_model_id(cfg),
                input_summary={"type": raw_task_type, "document_count": len(document_ids)},
                secrets=cfg.secret_values(),
            )
            if not plan.supported:
                await complete_agent_run(
                    s,
                    organization_id=organization_id,
                    run_id=sup_run,
                    status="failed",
                    error_code="UNSUPPORTED_WORKFLOW_DOMAIN",
                    error_message=plan.rejection_reason,
                    confidence=0.0,
                    needs_review=False,
                    secrets=cfg.secret_values(),
                )
                await update_task_progress(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    status=TaskStatus.failed,
                    expected_worker_id=lease_holder["worker_id"],
                    expected_fencing_token=lease_holder["token"],
                    plan=plan.model_dump(mode="json"),
                    error_code="UNSUPPORTED_WORKFLOW_DOMAIN",
                    error_message=plan.rejection_reason,
                    clear_lock=True,
                )
                await record_task_event(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    event_type=EventType.task_failed,
                    event_subtype="task.failed",
                    data={
                        "error_code": "UNSUPPORTED_WORKFLOW_DOMAIN",
                        "error_message": plan.rejection_reason,
                    },
                )
                await record_runtime_audit_event(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    actor_user_id=None,
                    actor_role="system",
                    event_type="workflow.unsupported_task_rejected",
                    entity_type="task",
                    entity_id=task_id,
                    details={
                        "task_type": raw_task_type,
                        "error_code": "UNSUPPORTED_WORKFLOW_DOMAIN",
                    },
                )
                return

            await complete_agent_run(
                s,
                organization_id=organization_id,
                run_id=sup_run,
                status="completed",
                output_result=plan.model_dump(mode="json"),
                confidence=1.0,
                needs_review=False,
                secrets=cfg.secret_values(),
            )
            await update_task_progress(
                s,
                organization_id=organization_id,
                task_id=task_id,
                status=TaskStatus.planning,
                expected_worker_id=lease_holder["worker_id"],
                expected_fencing_token=lease_holder["token"],
                plan=plan.model_dump(mode="json"),
            )
            state["plan"] = plan.model_dump(mode="json")
            state["target_period"] = target_period
            await save_workflow_checkpoint(
                s,
                organization_id=organization_id,
                task_id=task_id,
                workflow_name="monthly_close",
                step_index=0,
                node_name="plan",
                state=state,
                status="active",
                secrets=cfg.secret_values(),
            )

        await _with_tx(factory, _save_plan)
        await emit_supervisor_plan_event(
            persistent_sink,
            organization_id=organization_id,
            task_id=task_id,
            plan=plan,
        )
        if not plan.supported:
            return TaskWorkflowOutcome(
                task_id=task_id,
                status=TaskStatus.failed,
                error_code="UNSUPPORTED_WORKFLOW_DOMAIN",
                error_message=plan.rejection_reason,
            )
        last_step = 0
        if fault_injector is not None:
            fault_injector("after_plan")

    if task_type == TaskType.gst_return_prep:
        return await execute_gst_return_prep_workflow(
            task_id=task_id,
            organization_id=organization_id,
            actor_uid=actor_uid,
            actor_role=actor_role,
            message=message,
            target_period=target_period,
            factory=factory,
            cfg=cfg,
            persistent_sink=persistent_sink,
            lease_holder=lease_holder,
            state=state,
            last_step=last_step,
            with_tx=_with_tx,
            abort_if_cancelled_or_rejected=_abort_if_cancelled_or_rejected,
            resolve_staff_execution_actor=_resolve_staff_execution_actor,
            model_client=model_client,
            fault_injector=fault_injector,
            stop_event=stop_event,
            node_timeout_seconds=node_timeout_seconds,
        )

    # ------------------------------------------------------------------
    # Step 1: Intake & Document Extraction (initial + newly linked info docs)
    # ------------------------------------------------------------------
    early_stop = await _abort_if_cancelled_or_rejected()
    if early_stop is not None:
        return early_stop

    existing_extractions: list[dict[str, Any]] = list(state.get("extractions") or [])
    extracted_doc_ids = {
        str(e["document_id"]) for e in existing_extractions if e.get("document_id")
    }
    docs_to_extract = (
        effective_document_ids
        if last_step < 1
        else [d for d in effective_document_ids if str(d) not in extracted_doc_ids]
    )
    newly_added_extractions: list[dict[str, Any]] = []

    if last_step < 1 or docs_to_extract:
        await _with_tx(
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
        intake_run_id = uuid4()
        await _with_tx(
            factory,
            lambda s: create_agent_run(
                s,
                run_id=intake_run_id,
                organization_id=organization_id,
                task_id=task_id,
                agent_name="intake",
                step_name="intake_and_extract",
                llm_mode=resolve_persisted_llm_mode(cfg),
                model_id=resolve_active_model_id(cfg),
                input_summary={"document_ids": [str(d) for d in docs_to_extract]},
                secrets=cfg.secret_values(),
            ),
        )
        await emit_runtime_event(
            persistent_sink,
            event_type=EventType.agent_started,
            organization_id=organization_id,
            sequence_id=1,
            task_id=task_id,
            agent_run_id=intake_run_id,
            agent_name="intake",
            data={"event_subtype": "agent.started", "step": "intake_and_extract"},
            settings=cfg,
        )

        intake_ctx = ExecutionContext(
            organization_id=organization_id,
            user_id=actor_uid,
            role=actor_role,
            task_id=task_id,
            agent_run_id=intake_run_id,
            agent_name="intake",
            allowed_tools=frozenset({"bookkeeping.extract_document"}),
            auth_mode=cfg.AUTH_MODE,
        )

        extractions: list[dict[str, Any]] = list(existing_extractions)
        known_ext_ids = {str(e.get("id")) for e in extractions if e.get("id")}

        async def _extract_docs(s: AsyncSession) -> None:
            nonlocal target_period
            async with AsyncExitStack() as ext_stack:
                active_extractor = extractor
                if active_extractor is None and resolve_llm_provider(cfg) != "fake":
                    resolved_ext, _mode, _mid, _pv = resolve_document_extractor(cfg)
                    if hasattr(resolved_ext, "__aenter__") and hasattr(resolved_ext, "__aexit__"):
                        active_extractor = await ext_stack.enter_async_context(resolved_ext)  # type: ignore[arg-type]
                    else:
                        active_extractor = resolved_ext
                with use_bookkeeping_tool_deps(
                    storage_client=storage_client,
                    extractor=active_extractor,
                    settings=cfg,
                ):
                    for doc_id in docs_to_extract:
                        if stop_event is not None and stop_event.is_set():
                            raise asyncio.CancelledError
                        res = await asyncio.wait_for(
                            execute_tool(
                                "bookkeeping.extract_document",
                                {
                                    "document_id": str(doc_id),
                                    "idempotency_key": f"task-{task_id}-extract-{doc_id}",
                                },
                                intake_ctx,
                                session=s,
                                event_sink=persistent_sink,
                                settings=cfg,
                            ),
                            timeout=node_timeout_seconds,
                        )
                        if res.status not in (
                            ToolExecutionStatus.succeeded,
                            ToolExecutionStatus.replayed,
                        ):
                            err_msg = sanitize_text(
                                f"Extraction failed for document {doc_id}: {res.error_message}",
                                settings=cfg,
                            )
                            if res.error_code in (
                                "BAD_GATEWAY",
                                "SERVICE_UNAVAILABLE",
                                "TIMEOUT",
                            ):
                                raise BadGatewayError(err_msg)
                            raise RuntimeError(err_msg)
                        ext = dict((res.output or {}).get("extraction") or {})
                        if ext and str(ext.get("id")) not in known_ext_ids:
                            known_ext_ids.add(str(ext.get("id")))
                            extractions.append(ext)
                            newly_added_extractions.append(ext)
                        if target_period is None and ext:
                            try:
                                ext_obj = DocumentExtractionOut.model_validate(ext)
                                hint = extract_extraction_period_hint(ext_obj)
                                if hint:
                                    target_period = hint
                            except Exception:
                                pass

        async def _commit_intake_cp(s: AsyncSession) -> None:
            await update_task_progress(
                s,
                organization_id=organization_id,
                task_id=task_id,
                status=TaskStatus.running,
                expected_worker_id=lease_holder["worker_id"],
                expected_fencing_token=lease_holder["token"],
            )
            state["extractions"] = extractions
            state["target_period"] = target_period
            cp_step = max(last_step, 1)
            await complete_agent_run(
                s,
                organization_id=organization_id,
                run_id=intake_run_id,
                status="completed",
                output_result={"extracted_count": len(extractions)},
                confidence=1.0,
                needs_review=False,
                secrets=cfg.secret_values(),
            )
            await save_workflow_checkpoint(
                s,
                organization_id=organization_id,
                task_id=task_id,
                workflow_name="monthly_close",
                step_index=cp_step,
                node_name="intake_and_extract",
                state=state,
                status="active",
                secrets=cfg.secret_values(),
            )

        await _without_tx(factory, _extract_docs)
        await _with_tx(factory, _commit_intake_cp)
        await emit_runtime_event(
            persistent_sink,
            event_type=EventType.agent_completed,
            organization_id=organization_id,
            sequence_id=1,
            task_id=task_id,
            agent_run_id=intake_run_id,
            agent_name="intake",
            data={"status": "completed", "extracted_count": len(extractions)},
            settings=cfg,
        )
        if last_step < 1:
            last_step = 1
        if fault_injector is not None:
            fault_injector("after_intake")

    # ------------------------------------------------------------------
    # Step 2: Bookkeeping Preparation & Bound Review Creation
    # ------------------------------------------------------------------
    if stop_event is not None and stop_event.is_set():
        raise asyncio.CancelledError
    early_stop = await _abort_if_cancelled_or_rejected()
    if early_stop is not None:
        return early_stop

    extractions_to_stage = (
        state.get("extractions") or [] if last_step < 2 else newly_added_extractions
    )
    if last_step < 2 or extractions_to_stage:
        bk_prep_run_id = uuid4()
        await _with_tx(
            factory,
            lambda s: create_agent_run(
                s,
                run_id=bk_prep_run_id,
                organization_id=organization_id,
                task_id=task_id,
                agent_name="bookkeeping",
                step_name="bookkeeping_prepare",
                llm_mode=resolve_persisted_llm_mode(cfg),
                model_id=resolve_active_model_id(cfg),
                input_summary={"extractions_count": len(state.get("extractions") or [])},
                secrets=cfg.secret_values(),
            ),
        )
        bk_ctx = ExecutionContext(
            organization_id=organization_id,
            user_id=actor_uid,
            role=actor_role,
            task_id=task_id,
            agent_run_id=bk_prep_run_id,
            agent_name="bookkeeping",
            allowed_tools=BOOKKEEPING_ALLOWED_TOOL_NAMES,
            auth_mode=cfg.AUTH_MODE,
        )

        prepared_invoices: list[dict[str, Any]] = []
        prepared_expenses: list[dict[str, Any]] = []
        created_review_ids: list[str] = []

        async def _prepare_tools() -> None:
            for ext in extractions_to_stage:
                ext_id = ext.get("id")
                doc_type = ext.get("doc_type")
                if not ext_id or not doc_type:
                    continue
                if doc_type in ("sales_invoice", "purchase_invoice", "credit_note", "debit_note"):
                    async with factory() as tool_s:
                        res = await execute_tool(
                            "bookkeeping.prepare_invoice_from_extraction",
                            {
                                "extraction_id": str(ext_id),
                                "idempotency_key": f"task-{task_id}-prep-inv-{ext_id}",
                            },
                            bk_ctx,
                            session=tool_s,
                            event_sink=persistent_sink,
                            settings=cfg,
                        )
                    if res.status not in (
                        ToolExecutionStatus.succeeded,
                        ToolExecutionStatus.replayed,
                    ):
                        raise RuntimeError(
                            f"prepare_invoice failed for extraction {ext_id}: {res.error_message}"
                        )
                    inv_dict = dict((res.output or {}).get("invoice") or {})
                    prepared_invoices.append(inv_dict)
                elif doc_type == "expense_receipt":
                    async with factory() as tool_s:
                        res = await execute_tool(
                            "bookkeeping.prepare_expense_from_extraction",
                            {
                                "extraction_id": str(ext_id),
                                "idempotency_key": f"task-{task_id}-prep-exp-{ext_id}",
                            },
                            bk_ctx,
                            session=tool_s,
                            event_sink=persistent_sink,
                            settings=cfg,
                        )
                    if res.status not in (
                        ToolExecutionStatus.succeeded,
                        ToolExecutionStatus.replayed,
                    ):
                        raise RuntimeError(
                            f"prepare_expense failed for extraction {ext_id}: {res.error_message}"
                        )
                    exp_dict = dict((res.output or {}).get("expense") or {})
                    prepared_expenses.append(exp_dict)

        # When LLM_MODE=real or an explicit model_client is injected, execute a bounded
        # Bookkeeping agent planning/staging turn with consequential posting tools stripped;
        # deterministic staging + mandatory HITL review creation remain authoritative below.
        if resolve_llm_provider(cfg) != "fake" or model_client is not None:
            bk_agent_ctx = ExecutionContext(
                organization_id=organization_id,
                user_id=actor_uid,
                role=actor_role,
                task_id=task_id,
                agent_name="bookkeeping",
                allowed_tools=_BOOKKEEPING_STEP2_SAFE_TOOLS,
                auth_mode=cfg.AUTH_MODE,
            )

            async def _run_bk_agent(agent_s: AsyncSession) -> Any:
                return await asyncio.wait_for(
                    run_agent(
                        BOOKKEEPING_AGENT,
                        task_input={
                            "message": message or "Analyze and stage bookkeeping documents.",
                            "period": target_period,
                            "document_ids": [str(d) for d in effective_document_ids],
                            "mode": "extract_and_stage"
                            if extractions_to_stage
                            else "monthly_close",
                        },
                        execution_context=bk_agent_ctx,
                        session=agent_s,
                        model_client=model_client,
                        event_sink=persistent_sink,
                        settings=cfg,
                        stop_event=stop_event,
                    ),
                    timeout=node_timeout_seconds,
                )

            bk_agent_result = await _without_tx(factory, _run_bk_agent)
            if bk_agent_result.status == AgentResultStatus.failed:
                safe_err = sanitize_text(
                    "; ".join(bk_agent_result.errors) or "Bookkeeping agent execution failed.",
                    settings=cfg,
                    max_len=300,
                )
                err_code = str(bk_agent_result.data.get("error_code") or "BOOKKEEPING_AGENT_FAILED")
                if bool(bk_agent_result.data.get("retryable")):
                    raise BadGatewayError(safe_err)

                async def _fail_bk_agent(s: AsyncSession) -> TaskWorkflowOutcome:
                    await complete_agent_run(
                        s,
                        organization_id=organization_id,
                        run_id=bk_prep_run_id,
                        status="failed",
                        error_code=err_code,
                        error_message=safe_err,
                        confidence=0.0,
                        needs_review=False,
                        secrets=cfg.secret_values(),
                    )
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
                        workflow_name="monthly_close",
                        step_index=max(last_step, 1),
                        node_name="bookkeeping_prepare_failed",
                        state={**state, "error_code": err_code},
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
                    return TaskWorkflowOutcome(
                        task_id=task_id,
                        status=TaskStatus.failed,
                        resumed_from_step=last_step,
                        error_code=err_code,
                        error_message=safe_err,
                    )

                return await _with_tx(factory, _fail_bk_agent)

        await _prepare_tools()

        async def _commit_prepare_cp(s: AsyncSession) -> None:
            for inv_dict in prepared_invoices:
                inv_uuid = UUID(str(inv_dict["id"]))
                inv_obj = await get_accounting_invoice(
                    s, organization_id=organization_id, invoice_id=inv_uuid
                )
                bk_pending, _ = await list_bk_review_items(
                    s,
                    organization_id=organization_id,
                    status=BookkeepingReviewStatus.pending,
                    entity_type="accounting_invoice",
                    entity_id=inv_uuid,
                    limit=1,
                )
                if inv_obj is not None and (
                    str(getattr(inv_obj.workflow_status, "value", inv_obj.workflow_status))
                    != "posted"
                ):
                    needs_gate = (
                        bk_pending or inv_obj.reviewed_by is None or actor_role == Role.client
                    )
                    if needs_gate:
                        val_status = str(
                            getattr(
                                inv_obj.validation_status,
                                "value",
                                inv_obj.validation_status,
                            )
                        )
                        rev_row, _ = await create_or_get_review_item(
                            s,
                            organization_id=organization_id,
                            action_type="bookkeeping.post_invoice",
                            entity_type="accounting_invoice",
                            entity_id=inv_obj.id,
                            kind=bk_pending[0].kind if bk_pending else "invoice_posting_approval",
                            summary=(
                                bk_pending[0].summary
                                if bk_pending
                                else (
                                    f"Approve GL posting for invoice {inv_obj.invoice_number} "
                                    f"(INR {inv_obj.grand_total})"
                                )
                            ),
                            evidence={
                                "invoice_id": str(inv_obj.id),
                                "invoice_number": inv_obj.invoice_number,
                                "grand_total": str(inv_obj.grand_total),
                                "validation_status": val_status,
                            },
                            suggested_action=(
                                bk_pending[0].suggested_action
                                if bk_pending
                                else (
                                    "Verify invoice tax & line totals, "
                                    "then approve to post to ledger."
                                )
                            ),
                            proposed_payload=_invoice_payload_snapshot(inv_obj),
                            requested_by=actor_uid,
                            task_id=task_id,
                            agent_run_id=bk_prep_run_id,
                            bookkeeping_review_item_id=bk_pending[0].id if bk_pending else None,
                        )
                        created_review_ids.append(str(rev_row["id"]))

            for exp_dict in prepared_expenses:
                exp_uuid = UUID(str(exp_dict["id"]))
                exp_obj = await get_accounting_expense(
                    s, organization_id=organization_id, expense_id=exp_uuid
                )
                bk_pending, _ = await list_bk_review_items(
                    s,
                    organization_id=organization_id,
                    status=BookkeepingReviewStatus.pending,
                    entity_type="accounting_expense",
                    entity_id=exp_uuid,
                    limit=1,
                )
                if exp_obj is not None and (
                    str(getattr(exp_obj.workflow_status, "value", exp_obj.workflow_status))
                    != "posted"
                ):
                    needs_gate = (
                        bk_pending
                        or str(getattr(exp_obj.workflow_status, "value", exp_obj.workflow_status))
                        != "approved"
                        or actor_role == Role.client
                    )
                    if needs_gate:
                        exp_cls = str(
                            getattr(
                                exp_obj.expense_classification,
                                "value",
                                exp_obj.expense_classification,
                            )
                        )
                        rev_row, _ = await create_or_get_review_item(
                            s,
                            organization_id=organization_id,
                            action_type="bookkeeping.post_expense",
                            entity_type="accounting_expense",
                            entity_id=exp_obj.id,
                            kind=bk_pending[0].kind if bk_pending else "expense_posting_approval",
                            summary=(
                                bk_pending[0].summary
                                if bk_pending
                                else (
                                    f"Approve expense posting for {exp_obj.vendor_name} "
                                    f"(INR {exp_obj.total_amount})"
                                )
                            ),
                            evidence={
                                "expense_id": str(exp_obj.id),
                                "vendor_name": exp_obj.vendor_name,
                                "total_amount": str(exp_obj.total_amount),
                                "classification": exp_cls,
                            },
                            suggested_action=(
                                bk_pending[0].suggested_action
                                if bk_pending
                                else ("Verify expense business classification and approve posting.")
                            ),
                            proposed_payload=_expense_payload_snapshot(exp_obj),
                            requested_by=actor_uid,
                            task_id=task_id,
                            agent_run_id=bk_prep_run_id,
                            bookkeeping_review_item_id=bk_pending[0].id if bk_pending else None,
                        )
                        created_review_ids.append(str(rev_row["id"]))

            state["prepared_invoices"] = list(
                dict.fromkeys(
                    list(state.get("prepared_invoices") or [])
                    + [str(i["id"]) for i in prepared_invoices if "id" in i]
                )
            )
            state["prepared_expenses"] = list(
                dict.fromkeys(
                    list(state.get("prepared_expenses") or [])
                    + [str(e["id"]) for e in prepared_expenses if "id" in e]
                )
            )
            state["review_item_ids"] = list(
                dict.fromkeys(list(state.get("review_item_ids") or []) + created_review_ids)
            )
            state["target_period"] = target_period
            await update_task_progress(
                s,
                organization_id=organization_id,
                task_id=task_id,
                status=TaskStatus.running,
                expected_worker_id=lease_holder["worker_id"],
                expected_fencing_token=lease_holder["token"],
            )
            await complete_agent_run(
                s,
                organization_id=organization_id,
                run_id=bk_prep_run_id,
                status="needs_review" if created_review_ids else "completed",
                output_result={
                    "prepared_invoices": len(prepared_invoices),
                    "prepared_expenses": len(prepared_expenses),
                    "created_reviews": len(created_review_ids),
                },
                confidence=0.85 if created_review_ids else 1.0,
                needs_review=bool(created_review_ids),
                secrets=cfg.secret_values(),
            )
            await save_workflow_checkpoint(
                s,
                organization_id=organization_id,
                task_id=task_id,
                workflow_name="monthly_close",
                step_index=max(last_step, 2),
                node_name="bookkeeping_prepare",
                state=state,
                status="active",
                secrets=cfg.secret_values(),
            )

        await _with_tx(factory, _commit_prepare_cp)
        last_step = max(last_step, 2)
        if fault_injector is not None:
            fault_injector("after_prepare")

    # ------------------------------------------------------------------
    # Step 2b: HITL Corrective Reprocessing (changes_requested -> v+1)
    # ------------------------------------------------------------------
    async def _find_change_requested_ids(s: AsyncSession) -> list[UUID]:
        return list(
            (
                await s.execute(
                    sa.select(review_items_table.c.id)
                    .where(
                        review_items_table.c.organization_id == organization_id,
                        review_items_table.c.task_id == task_id,
                        review_items_table.c.status == "changes_requested",
                    )
                    .order_by(review_items_table.c.created_at.asc(), review_items_table.c.id.asc())
                )
            )
            .scalars()
            .all()
        )

    change_req_ids = await _without_tx(factory, _find_change_requested_ids)
    if change_req_ids:
        reprocess_run_id = uuid4()
        await _with_tx(
            factory,
            lambda s: create_agent_run(
                s,
                run_id=reprocess_run_id,
                organization_id=organization_id,
                task_id=task_id,
                agent_name="bookkeeping",
                step_name="corrective_reprocessing",
                llm_mode=resolve_persisted_llm_mode(cfg),
                model_id=resolve_active_model_id(cfg),
                input_summary={"changes_requested_reviews": [str(x) for x in change_req_ids]},
                secrets=cfg.secret_values(),
            ),
        )
        new_version_ids: list[str] = []
        for ch_rev_id in change_req_ids:
            succ = await _with_tx(
                factory,
                lambda s, _rid=ch_rev_id: reprocess_single_change_requested_review(
                    s,
                    organization_id=organization_id,
                    review_id=_rid,
                    agent_run_id=reprocess_run_id,
                    settings=cfg,
                ),
            )
            new_version_ids.append(str(succ["id"]))

        async def _commit_reprocess_cp(s: AsyncSession) -> None:
            state["reprocessed_review_ids"] = list(
                dict.fromkeys(list(state.get("reprocessed_review_ids") or []) + new_version_ids)
            )
            await complete_agent_run(
                s,
                organization_id=organization_id,
                run_id=reprocess_run_id,
                status="needs_review",
                output_result={
                    "superseded_count": len(change_req_ids),
                    "new_review_ids": new_version_ids,
                },
                confidence=0.95,
                needs_review=True,
                secrets=cfg.secret_values(),
            )
            await save_workflow_checkpoint(
                s,
                organization_id=organization_id,
                task_id=task_id,
                workflow_name="monthly_close",
                step_index=max(last_step, 2),
                node_name="corrective_reprocessing",
                state=state,
                status="active",
                secrets=cfg.secret_values(),
            )

        await _with_tx(factory, _commit_reprocess_cp)

    # ------------------------------------------------------------------
    # Step 3: Human-in-the-Loop Review Gate
    # ------------------------------------------------------------------
    early_stop = await _abort_if_cancelled_or_rejected()
    if early_stop is not None:
        return early_stop

    async def _check_pending_reviews(
        s: AsyncSession,
    ) -> tuple[TaskStatus | None, list[UUID], list[dict[str, str]]]:
        all_rows = (
            (
                await s.execute(
                    sa.select(review_items_table).where(
                        review_items_table.c.organization_id == organization_id,
                        review_items_table.c.task_id == task_id,
                    )
                )
            )
            .mappings()
            .all()
        )
        gate = evaluate_task_review_rows(list(all_rows))
        if gate.info_requested:
            info_ids = [r["id"] for r in gate.info_requested]
            await update_task_progress(
                s,
                organization_id=organization_id,
                task_id=task_id,
                status=TaskStatus.waiting_input,
                expected_worker_id=lease_holder["worker_id"],
                expected_fencing_token=lease_holder["token"],
                clear_lock=True,
            )
            state["discarded_entities"] = gate.discarded_entities
            await save_workflow_checkpoint(
                s,
                organization_id=organization_id,
                task_id=task_id,
                workflow_name="monthly_close",
                step_index=max(last_step, 2),
                node_name="waiting_input",
                state=state,
                status="waiting_input",
                secrets=cfg.secret_values(),
            )
            await record_task_event(
                s,
                organization_id=organization_id,
                task_id=task_id,
                event_type=EventType.task_status,
                event_subtype="task.waiting_input",
                data={
                    "task_id": str(task_id),
                    "status": TaskStatus.waiting_input.value,
                    "information_review_ids": [str(r) for r in info_ids],
                },
            )
            return TaskStatus.waiting_input, info_ids, gate.discarded_entities

        open_blockers = [r["id"] for r in gate.open_pending] + [
            r["id"] for r in gate.changes_requested
        ]
        if open_blockers:
            await update_task_progress(
                s,
                organization_id=organization_id,
                task_id=task_id,
                status=TaskStatus.waiting_approval,
                expected_worker_id=lease_holder["worker_id"],
                expected_fencing_token=lease_holder["token"],
                clear_lock=True,
            )
            state["discarded_entities"] = gate.discarded_entities
            await save_workflow_checkpoint(
                s,
                organization_id=organization_id,
                task_id=task_id,
                workflow_name="monthly_close",
                step_index=max(last_step, 2),
                node_name="bookkeeping_prepare",
                state=state,
                status="waiting_approval",
                secrets=cfg.secret_values(),
            )
            await record_task_event(
                s,
                organization_id=organization_id,
                task_id=task_id,
                event_type=EventType.task_status,
                event_subtype="task.waiting_approval",
                data={
                    "task_id": str(task_id),
                    "status": TaskStatus.waiting_approval.value,
                    "pending_review_ids": [str(r) for r in open_blockers],
                },
            )
            return TaskStatus.waiting_approval, open_blockers, gate.discarded_entities

        state["discarded_entities"] = gate.discarded_entities
        return None, [], gate.discarded_entities

    pause_status, pending_ids, discarded_entities = await _with_tx(factory, _check_pending_reviews)
    state["discarded_entities"] = discarded_entities
    if pause_status is not None and pending_ids:
        return TaskWorkflowOutcome(
            task_id=task_id,
            status=pause_status,
            paused_for_review=True,
            resumed_from_step=last_step,
            review_item_ids=pending_ids,
            summary_output={
                "status": pause_status.value,
                "pending_review_ids": [str(r) for r in pending_ids],
            },
        )

    # ------------------------------------------------------------------
    # Step 4: Execute Approved Postings & Monthly Close
    # ------------------------------------------------------------------
    if stop_event is not None and stop_event.is_set():
        raise asyncio.CancelledError
    if last_step < 4:
        bk_exec_run_id = uuid4()
        posted_invoices: list[str] = []
        posted_expenses: list[str] = []
        staff_ctx_holder: dict[str, Any] = {}

        async def _start_execute_step(s: AsyncSession) -> TaskWorkflowOutcome | None:
            staff_actor = await _resolve_staff_execution_actor(
                s,
                organization_id=organization_id,
                task_id=task_id,
                fallback_user_id=actor_uid,
                fallback_role=actor_role,
                auth_mode=cfg.AUTH_MODE,
            )
            if staff_actor is None:
                blocker_rev, _ = await create_or_get_review_item(
                    s,
                    organization_id=organization_id,
                    action_type="bookkeeping.run_monthly_close",
                    entity_type="task",
                    entity_id=task_id,
                    kind="staff_execution_required",
                    summary=f"Staff review required to finalize {target_period or 'period'} close.",
                    evidence={"task_id": str(task_id), "period": target_period},
                    suggested_action="Approve to authorize firm staff execution.",
                    proposed_payload={"task_id": str(task_id), "period": target_period},
                    requested_by=actor_uid,
                    task_id=task_id,
                )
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
                    review_item_ids=[blocker_rev["id"]],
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
            await create_agent_run(
                s,
                run_id=bk_exec_run_id,
                organization_id=organization_id,
                task_id=task_id,
                agent_name="bookkeeping",
                step_name="bookkeeping_execute",
                llm_mode=resolve_persisted_llm_mode(cfg),
                model_id=resolve_active_model_id(cfg),
                input_summary={
                    "staff_actor": str(staff_uid),
                    "invoices": len(state.get("prepared_invoices") or []),
                    "expenses": len(state.get("prepared_expenses") or []),
                    "period": target_period,
                },
                secrets=cfg.secret_values(),
            )
            staff_ctx = ExecutionContext(
                organization_id=organization_id,
                user_id=staff_uid,
                role=staff_role,
                task_id=task_id,
                agent_run_id=bk_exec_run_id,
                agent_name="bookkeeping",
                allowed_tools=BOOKKEEPING_ALLOWED_TOOL_NAMES,
                auth_mode=cfg.AUTH_MODE,
            )
            staff_ctx_holder["ctx"] = staff_ctx
            staff_ctx_holder["uid"] = staff_uid
            staff_ctx_holder["role"] = staff_role
            return None

        async def _pause_on_approval(
            review_item_id: UUID | None, error_message: str | None
        ) -> TaskWorkflowOutcome:
            async def _pause_tx(s: AsyncSession) -> TaskWorkflowOutcome:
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
                    run_id=bk_exec_run_id,
                    status="needs_review",
                    error_message=error_message,
                    confidence=0.6,
                    needs_review=True,
                    secrets=cfg.secret_values(),
                )
                return TaskWorkflowOutcome(
                    task_id=task_id,
                    status=TaskStatus.waiting_approval,
                    paused_for_review=True,
                    review_item_ids=[review_item_id] if review_item_id else [],
                )

            return await _with_tx(factory, _pause_tx)

        pause_outcome = await _with_tx(factory, _start_execute_step)
        if pause_outcome is not None:
            return pause_outcome

        staff_ctx = staff_ctx_holder["ctx"]
        staff_uid = staff_ctx_holder["uid"]
        staff_role = staff_ctx_holder["role"]

        discarded_pairs = {
            (str(d.get("entity_type")), str(d.get("entity_id")))
            for d in (state.get("discarded_entities") or [])
        }

        # Run each consequential tool invocation outside any open tasks-locking tx so
        # PersistentRuntimeEventSink never contends on tasks(id) FK locks.
        for inv_id_str in state.get("prepared_invoices") or []:
            if ("accounting_invoice", inv_id_str) in discarded_pairs:
                continue

            async def _read_inv_status(s: AsyncSession, _inv_id: str = inv_id_str) -> str | None:
                inv_obj = await get_accounting_invoice(
                    s, organization_id=organization_id, invoice_id=UUID(_inv_id)
                )
                if inv_obj is None:
                    return None
                return str(getattr(inv_obj.workflow_status, "value", inv_obj.workflow_status))

            inv_wf_status = await _without_tx(factory, _read_inv_status)
            if inv_wf_status is not None and inv_wf_status not in ("posted", "voided"):
                async with factory() as tool_s:
                    res = await execute_tool(
                        "bookkeeping.post_approved_invoice",
                        {
                            "invoice_id": inv_id_str,
                            "idempotency_key": f"task-{task_id}-post-inv-{inv_id_str}",
                        },
                        staff_ctx,
                        session=tool_s,
                        event_sink=persistent_sink,
                        settings=cfg,
                    )
                if res.status == ToolExecutionStatus.approval_required:
                    return await _pause_on_approval(res.review_item_id, res.error_message)
                if res.status not in (
                    ToolExecutionStatus.succeeded,
                    ToolExecutionStatus.replayed,
                ):
                    raise RuntimeError(
                        f"post_approved_invoice failed for {inv_id_str}: {res.error_message}"
                    )
            posted_invoices.append(inv_id_str)

        for exp_id_str in state.get("prepared_expenses") or []:
            if ("accounting_expense", exp_id_str) in discarded_pairs:
                continue

            async def _read_exp_status(s: AsyncSession, _exp_id: str = exp_id_str) -> str | None:
                exp_obj = await get_accounting_expense(
                    s, organization_id=organization_id, expense_id=UUID(_exp_id)
                )
                if exp_obj is None:
                    return None
                return str(getattr(exp_obj.workflow_status, "value", exp_obj.workflow_status))

            exp_wf_status = await _without_tx(factory, _read_exp_status)
            if exp_wf_status is not None and exp_wf_status not in ("posted", "voided"):
                async with factory() as tool_s:
                    res = await execute_tool(
                        "bookkeeping.post_approved_expense",
                        {
                            "expense_id": exp_id_str,
                            "idempotency_key": f"task-{task_id}-post-exp-{exp_id_str}",
                        },
                        staff_ctx,
                        session=tool_s,
                        event_sink=persistent_sink,
                        settings=cfg,
                    )
                if res.status == ToolExecutionStatus.approval_required:
                    return await _pause_on_approval(res.review_item_id, res.error_message)
                if res.status not in (
                    ToolExecutionStatus.succeeded,
                    ToolExecutionStatus.replayed,
                ):
                    raise RuntimeError(
                        f"post_approved_expense failed for {exp_id_str}: {res.error_message}"
                    )
            posted_expenses.append(exp_id_str)

        close_summary: dict[str, Any] = {}

        if target_period is not None:

            async def _count_close_iter(s: AsyncSession) -> int:
                return int(
                    (
                        await s.execute(
                            sa.select(sa.func.count())
                            .select_from(review_items_table)
                            .where(
                                review_items_table.c.organization_id == organization_id,
                                review_items_table.c.action_type
                                == "bookkeeping.resolve_close_blockers",
                                review_items_table.c.entity_type == "task",
                                review_items_table.c.entity_id == task_id,
                                review_items_table.c.status.notin_(
                                    (
                                        "pending",
                                        "claimed",
                                        "information_requested",
                                        "info_submitted",
                                        "changes_requested",
                                    )
                                ),
                            )
                        )
                    ).scalar_one()
                )

            # Query close iteration in its own read session so `_run_close_uncommitted`
            # enters `execute_tool` without an autobegun transaction on `s`.
            close_iter = await _without_tx(factory, _count_close_iter)

            async def _run_close_uncommitted(s: AsyncSession) -> dict[str, Any]:
                with use_bookkeeping_tool_deps(storage_client=storage_client, settings=cfg):
                    close_res = await execute_tool(
                        "bookkeeping.run_monthly_close",
                        {
                            "period": target_period,
                            "document_ids": [str(d) for d in effective_document_ids],
                            "auto_post_eligible": False,
                            "idempotency_key": (
                                f"task-{task_id}-close-{target_period}-iter-{close_iter}"
                            ),
                        },
                        staff_ctx,
                        session=s,
                        event_sink=persistent_sink,
                        settings=cfg,
                    )
                if close_res.status not in (
                    ToolExecutionStatus.succeeded,
                    ToolExecutionStatus.replayed,
                ):
                    raise RuntimeError(
                        f"run_monthly_close failed for {target_period}: {close_res.error_message}"
                    )
                return dict(close_res.output or {})

            close_summary = await _without_tx(factory, _run_close_uncommitted)

        async def _commit_execute_cp(s: AsyncSession) -> TaskWorkflowOutcome | None:
            if target_period is not None:
                if (
                    close_summary.get("ready_for_period_close") is True
                    and close_summary.get("outcome_status") == "ready_to_close"
                ):
                    fp = await get_financial_period_by_code(
                        s, organization_id=organization_id, period_code=target_period
                    )
                    if fp is not None and fp.status != FinancialPeriodStatus.closed:
                        await close_financial_period(
                            s,
                            organization_id=organization_id,
                            period_id=fp.id,
                            actor_user_id=staff_uid,
                            actor_role=staff_role.value,
                        )
                    close_summary["period_closed"] = fp is not None
                elif close_summary.get(
                    "outcome_status"
                ) == "needs_review" and not close_summary.get("period_closed"):
                    blockers_list = list(close_summary.get("blocking_reasons") or [])
                    rev_blocker, _ = await create_or_get_review_item(
                        s,
                        organization_id=organization_id,
                        action_type="bookkeeping.resolve_close_blockers",
                        entity_type="task",
                        entity_id=task_id,
                        kind="monthly_close_blockers",
                        summary=(
                            f"Monthly close for {target_period} requires review: "
                            + (blockers_list[0] if blockers_list else "unresolved close blockers")
                        ),
                        evidence={
                            "period": target_period,
                            "blocking_reasons": blockers_list,
                            "close_summary": close_summary,
                        },
                        suggested_action=(
                            "Resolve unreconciled bank transactions, out-of-period docs, or "
                            "pending items before re-closing."
                        ),
                        proposed_payload={
                            "period": target_period,
                            "blocking_reasons": blockers_list,
                        },
                        requested_by=actor_uid,
                        task_id=task_id,
                        agent_run_id=bk_exec_run_id,
                    )
                    await update_task_progress(
                        s,
                        organization_id=organization_id,
                        task_id=task_id,
                        status=TaskStatus.waiting_approval,
                        expected_worker_id=lease_holder["worker_id"],
                        expected_fencing_token=lease_holder["token"],
                        summary_output={"close_summary": close_summary},
                        clear_lock=True,
                    )
                    await complete_agent_run(
                        s,
                        organization_id=organization_id,
                        run_id=bk_exec_run_id,
                        status="needs_review",
                        output_result={"close_summary": close_summary},
                        confidence=0.7,
                        needs_review=True,
                        secrets=cfg.secret_values(),
                    )
                    return TaskWorkflowOutcome(
                        task_id=task_id,
                        status=TaskStatus.waiting_approval,
                        paused_for_review=True,
                        review_item_ids=[rev_blocker["id"]],
                        summary_output={"close_summary": close_summary},
                    )

            await update_task_progress(
                s,
                organization_id=organization_id,
                task_id=task_id,
                status=TaskStatus.running,
                expected_worker_id=lease_holder["worker_id"],
                expected_fencing_token=lease_holder["token"],
            )
            state["posted_invoices"] = posted_invoices
            state["posted_expenses"] = posted_expenses
            state["close_summary"] = close_summary
            await complete_agent_run(
                s,
                organization_id=organization_id,
                run_id=bk_exec_run_id,
                status="completed",
                output_result={
                    "posted_invoices": len(posted_invoices),
                    "posted_expenses": len(posted_expenses),
                    "period_closed": close_summary.get("period_closed", False),
                },
                confidence=1.0,
                needs_review=False,
                secrets=cfg.secret_values(),
            )
            await save_workflow_checkpoint(
                s,
                organization_id=organization_id,
                task_id=task_id,
                workflow_name="monthly_close",
                step_index=4,
                node_name="bookkeeping_execute",
                state=state,
                status="active",
                secrets=cfg.secret_values(),
            )
            return None

        close_pause = await _with_tx(factory, _commit_execute_cp)
        if close_pause is not None:
            return close_pause
        last_step = 4
        if fault_injector is not None:
            fault_injector("after_execute")

    # ------------------------------------------------------------------
    # Step 5: Independent Verifier & Simulated Finalization
    # ------------------------------------------------------------------
    if stop_event is not None and stop_event.is_set():
        raise asyncio.CancelledError
    early_stop = await _abort_if_cancelled_or_rejected()
    if early_stop is not None:
        return early_stop

    async def _run_verify_and_finalize(s: AsyncSession) -> TaskWorkflowOutcome:
        await update_task_progress(
            s,
            organization_id=organization_id,
            task_id=task_id,
            status=TaskStatus.verifying,
            expected_worker_id=lease_holder["worker_id"],
            expected_fencing_token=lease_holder["token"],
        )
        await record_task_event(
            s,
            organization_id=organization_id,
            task_id=task_id,
            event_type=EventType.task_status,
            event_subtype="task.verifying",
            data={"task_id": str(task_id), "status": TaskStatus.verifying.value},
        )
        ver_run_id = await create_agent_run(
            s,
            organization_id=organization_id,
            task_id=task_id,
            agent_name="verifier",
            step_name="verify",
            llm_mode=resolve_persisted_llm_mode(cfg),
            model_id=None,
            input_summary={"period": target_period},
            secrets=cfg.secret_values(),
        )
        claimed_closed = bool((state.get("close_summary") or {}).get("period_closed", False))
        verdict = await verify_task_execution(
            s,
            organization_id=organization_id,
            task_id=task_id,
            target_period=target_period,
            document_ids=effective_document_ids,
            claimed_period_closed=claimed_closed,
        )
        await complete_agent_run(
            s,
            organization_id=organization_id,
            run_id=ver_run_id,
            status="completed"
            if verdict.passed
            else ("needs_review" if verdict.needs_review else "failed"),
            output_result=verdict.model_dump(mode="json"),
            confidence=1.0 if verdict.passed else 0.0,
            needs_review=verdict.needs_review,
            error_message=None if verdict.passed else verdict.summary,
            secrets=cfg.secret_values(),
        )
        await record_task_event(
            s,
            organization_id=organization_id,
            task_id=task_id,
            event_type=EventType.verification_completed,
            event_subtype="verifier.passed" if verdict.passed else "verifier.failed",
            data=sanitize_event_data(verdict.model_dump(mode="json"), settings=cfg),
        )

        if not verdict.passed:
            if verdict.needs_review:
                await update_task_progress(
                    s,
                    organization_id=organization_id,
                    task_id=task_id,
                    status=TaskStatus.waiting_approval,
                    expected_worker_id=lease_holder["worker_id"],
                    expected_fencing_token=lease_holder["token"],
                    summary_output={"verdict": verdict.model_dump(mode="json")},
                    clear_lock=True,
                )
                return TaskWorkflowOutcome(
                    task_id=task_id,
                    status=TaskStatus.waiting_approval,
                    paused_for_review=True,
                    resumed_from_step=last_step,
                    summary_output={"verdict": verdict.model_dump(mode="json")},
                )
            await update_task_progress(
                s,
                organization_id=organization_id,
                task_id=task_id,
                status=TaskStatus.failed,
                expected_worker_id=lease_holder["worker_id"],
                expected_fencing_token=lease_holder["token"],
                error_code="VERIFICATION_FAILED",
                error_message=verdict.summary,
                summary_output={"verdict": verdict.model_dump(mode="json")},
                clear_lock=True,
            )
            await save_workflow_checkpoint(
                s,
                organization_id=organization_id,
                task_id=task_id,
                workflow_name="monthly_close",
                step_index=5,
                node_name="verify",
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

        # Simulated external action (never calls external email/GST/WhatsApp APIs)
        sim_action = await record_simulated_action(
            s,
            organization_id=organization_id,
            task_id=task_id,
            kind="bookkeeping_workflow_summary",
            payload={
                "period": target_period,
                "posted_invoices": state.get("posted_invoices") or [],
                "posted_expenses": state.get("posted_expenses") or [],
                "period_closed": claimed_closed,
                "verifier_passed": True,
            },
            created_by=None,
            secrets=cfg.secret_values(),
        )
        summary_out = {
            "status": "completed",
            "target_period": target_period,
            "posted_invoices": state.get("posted_invoices") or [],
            "posted_expenses": state.get("posted_expenses") or [],
            "close_summary": state.get("close_summary") or {},
            "verifier": verdict.model_dump(mode="json"),
            "simulated_action_id": str(sim_action.id),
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
            workflow_name="monthly_close",
            step_index=5,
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
            details={"period": target_period, "simulated_action_id": str(sim_action.id)},
            secrets=cfg.secret_values(),
        )
        return TaskWorkflowOutcome(
            task_id=task_id,
            status=TaskStatus.completed,
            paused_for_review=False,
            resumed_from_step=last_step,
            summary_output=summary_out,
        )

    return await _with_tx(factory, _run_verify_and_finalize)
