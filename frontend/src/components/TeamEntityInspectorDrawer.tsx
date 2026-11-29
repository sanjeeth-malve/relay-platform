import { AnimatePresence, motion } from "framer-motion";
import { useId, useRef } from "react";
import { Link } from "react-router";
import {
  ARCHITECTURAL_EASE,
  OVERLAY_DURATION_SEC,
  useMotionPreference,
} from "../context/MotionPreferenceContext";
import { useFocusTrapDialog } from "../hooks/useFocusTrapDialog";
import { TASK_EXECUTION_MOCKS } from "../data/taskExecutionMock";
import type { ExecutionNodeStatus } from "../types/execution";
import type {
  AiWorkerUnit,
  HumanTeamMember,
  SelectedTeamEntity,
} from "../types/team";
import { getWorkerIdentity } from "../utils/workerIdentity";
import {
  CloseIcon,
  HistoryIcon,
  LockIcon,
  ShieldCheckIcon,
  UserIcon,
  WorkerIdentityIcon,
  WrenchIcon,
} from "./TeamIcons";

export interface TeamEntityInspectorDrawerProps {
  selected: SelectedTeamEntity | null;
  onClose: () => void;
  onResendInvite: (memberId: string) => void;
}

function formatNodeStatusLabel(status: ExecutionNodeStatus): {
  label: string;
  className: string;
} {
  switch (status) {
    case "completed":
      return {
        label: "Completed",
        className: "border-success/35 bg-section-sage text-success",
      };
    case "running":
      return {
        label: "Running (Snapshot)",
        className: "border-info/35 bg-section-mist text-info",
      };
    case "waiting_approval":
      return {
        label: "Waiting Approval",
        className: "border-warning-border/45 bg-section-ochre text-warning",
      };
    case "failed":
      return {
        label: "Failed",
        className: "border-danger/35 bg-section-clay text-danger",
      };
    case "queued":
      return {
        label: "Queued",
        className: "border-border-default bg-surface-2 text-text-secondary",
      };
  }
}

function getObservedExecutionsForWorker(worker: AiWorkerUnit) {
  return Object.values(TASK_EXECUTION_MOCKS).flatMap((task) => {
    const node = task.nodes.find((n) => n.id === worker.stageId);
    if (!node) return [];
    return [
      {
        taskId: task.id,
        taskTitle: task.title,
        nodeStatus: node.status,
        progress: node.progress,
        elapsedLabel: node.elapsedLabel,
        activitySummary: node.activitySummary,
      },
    ];
  });
}

function HumanInspectorBody({
  member,
  onResendInvite,
  onClose,
}: {
  member: HumanTeamMember;
  onResendInvite: (memberId: string) => void;
  onClose: () => void;
}) {
  const isInvited = member.status === "invited";
  const activityLabel =
    member.status === "invited"
      ? member.lastActiveLabel
      : member.lastActiveLabel === "Online now"
        ? "Current session snapshot (static prototype)"
        : member.lastActiveLabel;

  return (
    <div className="space-y-5 p-5 sm:p-6">
      {/* Identity & Workspace Role */}
      <section className="rounded-[8px] border border-section-sage-border bg-surface-1 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-metadata">
            Human Account Summary
          </span>
          {isInvited ? (
            <span className="rounded-[4px] border border-warning-border/45 bg-section-ochre px-2 py-0.5 font-mono text-[10px] font-medium text-warning">
              Pending Invite
            </span>
          ) : (
            <span className="rounded-[4px] border border-success/35 bg-section-sage px-2 py-0.5 font-mono text-[10px] font-medium text-success">
              Active Member
            </span>
          )}
        </div>

        <dl className="mt-3 space-y-2.5 text-xs">
          <div className="flex flex-wrap justify-between gap-2 border-b border-border-default/70 pb-2">
            <dt className="text-text-metadata">Email</dt>
            <dd className="font-mono text-text-primary">{member.email}</dd>
          </div>
          <div className="flex flex-wrap justify-between gap-2 border-b border-border-default/70 pb-2">
            <dt className="text-text-metadata">Department</dt>
            <dd className="font-medium text-text-primary">
              {member.department}
            </dd>
          </div>
          <div className="flex flex-wrap justify-between gap-2 border-b border-border-default/70 pb-2">
            <dt className="text-text-metadata">Workspace Role</dt>
            <dd className="font-mono font-medium text-brand-forest">
              {member.role} · {member.rbacTierLabel}
            </dd>
          </div>
          <div className="flex flex-wrap justify-between gap-2">
            <dt className="text-text-metadata">Activity Snapshot</dt>
            <dd className="font-mono text-[11px] text-text-secondary">
              {activityLabel}
            </dd>
          </div>
        </dl>

        {isInvited && (
          <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-border-default pt-3">
            <span className="text-[11px] text-text-secondary">
              Invitation has not been accepted yet.
            </span>
            <button
              type="button"
              onClick={() => onResendInvite(member.id)}
              className="inline-flex h-8 items-center rounded-[6px] border border-warning-border/45 bg-surface-elevated px-3 font-mono text-[11px] font-medium text-warning transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Resend Invite (UI Only)
            </button>
          </div>
        )}
      </section>

      {/* Approval Authority & Capabilities */}
      <section className="rounded-[8px] border border-border-default bg-surface-1 p-4">
        <div className="flex items-center justify-between gap-2">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-metadata">
            Decision &amp; Approval Authority
          </span>
          {member.canApprove ? (
            <span className="inline-flex items-center gap-1 rounded-[4px] border border-success/35 bg-section-sage px-2 py-0.5 font-mono text-[10px] font-medium text-success">
              <ShieldCheckIcon className="h-3 w-3" />
              Approver · {member.authorityLabel}
            </span>
          ) : (
            <span className="rounded-[4px] border border-border-default bg-surface-2 px-2 py-0.5 font-mono text-[10px] font-medium text-text-secondary">
              {member.authorityLabel}
            </span>
          )}
        </div>

        <ul className="mt-3 space-y-1.5 text-xs text-text-primary">
          {member.capabilities.map((capability) => (
            <li key={capability} className="flex items-start gap-2">
              <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-brand-forest" />
              <span className="leading-relaxed text-text-secondary">
                {capability}
              </span>
            </li>
          ))}
        </ul>

        <div className="mt-3.5 flex items-start gap-2 rounded-[6px] border border-border-default bg-surface-elevated px-3 py-2.5 text-[11px] leading-relaxed text-text-secondary">
          <LockIcon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-text-metadata" />
          <span>
            Role membership and tenant isolation are validated on the backend
            via Supabase JWT membership and PostgreSQL RLS. Frontend controls do
            not grant or override backend permissions.
          </span>
        </div>
      </section>

      {/* Assigned & Delegated Tasks */}
      <section className="rounded-[8px] border border-border-default bg-surface-1 p-4">
        <div className="flex items-center justify-between gap-2">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-metadata">
            Assigned Tasks
          </span>
          <span className="font-mono text-[10px] text-text-metadata">
            {member.assignedTasks.length} linked
          </span>
        </div>

        {member.assignedTasks.length > 0 ? (
          <ul className="mt-3 space-y-2">
            {member.assignedTasks.map((task) => (
              <li key={task.id}>
                <Link
                  to={task.taskPath}
                  onClick={onClose}
                  className="flex items-center justify-between gap-3 rounded-[6px] border border-border-default bg-surface-elevated px-3 py-2.5 transition-colors hover:border-border-interactive hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                >
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-[11px] font-medium text-brand-forest">
                        {task.id}
                      </span>
                      <span className="font-mono text-[10px] text-text-metadata">
                        {task.status}
                      </span>
                    </div>
                    <p className="mt-0.5 truncate text-xs font-medium text-text-primary">
                      {task.title}
                    </p>
                    <p className="mt-0.5 truncate text-[11px] text-text-secondary">
                      {task.stageSummary}
                    </p>
                  </div>
                  <span className="shrink-0 font-mono text-[10.5px] text-text-metadata">
                    Open →
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-2.5 text-xs text-text-secondary">
            No delegated tasks are currently linked to this account in the local
            workspace snapshot.
          </p>
        )}
      </section>
    </div>
  );
}

function AiWorkerInspectorBody({
  worker,
  onClose,
}: {
  worker: AiWorkerUnit;
  onClose: () => void;
}) {
  const identity = getWorkerIdentity(worker.stageId);
  const isSupervisor = identity.isOrchestrator;
  const observedExecutions = getObservedExecutionsForWorker(worker);
  const hasTools = worker.allowedTools.length > 0;

  return (
    <div className="space-y-5 p-5 sm:p-6">
      {/* 1. Overview & Architecture Responsibility */}
      <section className="rounded-[8px] border border-border-default bg-surface-1 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-metadata">
            {isSupervisor ? "Orchestrator Scope" : "Unit Overview & Role"}
          </span>
          <div className="flex flex-wrap items-center gap-1.5">
            {!isSupervisor && (
              <span
                className={`rounded-[4px] border px-2 py-0.5 font-mono text-[10px] font-semibold ${identity.categoryBadgeClass}`}
              >
                {identity.categoryLabel}
              </span>
            )}
            <span className="rounded-[4px] border border-border-default bg-surface-elevated px-2 py-0.5 font-mono text-[10px] text-text-secondary">
              {identity.boundaryRole}
            </span>
          </div>
        </div>

        <p className="mt-2.5 text-[13px] font-medium leading-relaxed text-text-primary">
          {worker.specialization}
        </p>
        <p className="mt-1.5 text-xs leading-relaxed text-text-secondary">
          {worker.architectureRole}
        </p>

        <dl className="mt-3.5 grid grid-cols-2 gap-3 border-t border-border-default pt-3 text-xs">
          <div>
            <dt className="font-mono text-[10px] uppercase tracking-wider text-text-metadata">
              Observed State
            </dt>
            <dd className="mt-1 font-medium text-text-primary">
              {worker.statusLabel}
            </dd>
          </div>
          <div>
            <dt className="font-mono text-[10px] uppercase tracking-wider text-text-metadata">
              Snapshot Completions
            </dt>
            <dd className="mt-1 font-mono text-text-primary tabular-nums">
              {worker.completedRunsCount} runs
            </dd>
          </div>
        </dl>
      </section>

      {/* 2. Tool Allowlist & Tool Executor Guardrails */}
      <section className="rounded-[8px] border border-border-default bg-surface-1 p-4">
        <div className="flex items-center justify-between gap-2">
          <span className="inline-flex items-center gap-1.5 font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-metadata">
            <WrenchIcon className="h-3 w-3" />
            Tool Allowlist &amp; Tool Executor
          </span>
          <span className="font-mono text-[10px] text-text-metadata">
            Least-Privilege Scope
          </span>
        </div>

        {hasTools ? (
          <div className="mt-3 flex flex-wrap gap-1.5">
            {worker.allowedTools.map((toolName) => (
              <span
                key={toolName}
                className="rounded-[4px] border border-section-sage-border bg-surface-elevated px-2.5 py-1 font-mono text-[11px] font-medium text-brand-forest"
              >
                {toolName}
              </span>
            ))}
          </div>
        ) : (
          <div className="mt-3 rounded-[6px] border border-border-default bg-surface-2 px-3 py-2.5 text-xs text-text-secondary">
            No external API tool allowlist is assigned to this unit. Execution
            is restricted strictly to reasoning over workspace artifacts inside
            the LangGraph workflow.
          </div>
        )}

        <div className="mt-3 flex items-start gap-2 rounded-[6px] border border-section-sage-border bg-section-sage/45 px-3 py-2.5 text-[11.5px] leading-relaxed text-text-primary">
          <ShieldCheckIcon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-success" />
          <div>
            <p className="font-medium text-text-primary">
              {worker.guardrailNote}
            </p>
            <p className="mt-1 text-[11px] text-text-secondary">
              All external tool calls route exclusively through the centralized
              backend Tool Executor (
              <code className="rounded-[3px] bg-surface-elevated px-1 py-0.5 font-mono text-[10.5px] text-text-primary">
                backend/tools/
              </code>
              ). AI workers cannot modify execution context or self-approve
              gates.
            </p>
          </div>
        </div>
      </section>

      {/* 3. Observed Task Execution History (Grounded in TASK_EXECUTION_MOCKS) */}
      <section className="rounded-[8px] border border-border-default bg-surface-1 p-4">
        <div className="flex items-center justify-between gap-2">
          <span className="inline-flex items-center gap-1.5 font-mono text-[10px] font-medium uppercase tracking-[0.07em] text-text-metadata">
            <HistoryIcon className="h-3 w-3" />
            Observed Stage Executions
          </span>
          <span className="font-mono text-[10px] text-text-metadata">
            {observedExecutions.length} snapshot nodes
          </span>
        </div>

        {observedExecutions.length > 0 ? (
          <ul className="mt-3 space-y-2.5">
            {observedExecutions.map((exec) => {
              const badge = formatNodeStatusLabel(exec.nodeStatus);
              return (
                <li
                  key={exec.taskId}
                  className="rounded-[6px] border border-border-default bg-surface-elevated p-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <Link
                      to={`/tasks/${exec.taskId}`}
                      onClick={onClose}
                      className="font-mono text-[11px] font-medium text-brand-forest underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                    >
                      {exec.taskId} →
                    </Link>
                    <div className="flex items-center gap-1.5">
                      <span
                        className={`rounded-[4px] border px-1.5 py-0.5 font-mono text-[10px] font-medium ${badge.className}`}
                      >
                        {badge.label}
                      </span>
                      <span className="font-mono text-[10px] text-text-metadata tabular-nums">
                        {exec.progress}% · {exec.elapsedLabel}
                      </span>
                    </div>
                  </div>
                  <p className="mt-1 text-xs font-medium text-text-primary">
                    {exec.taskTitle}
                  </p>
                  <p className="mt-1 text-[11.5px] leading-relaxed text-text-secondary">
                    {exec.activitySummary}
                  </p>
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="mt-2.5 text-xs leading-relaxed text-text-secondary">
            Execution telemetry for this unit is not populated in the current
            local mock dataset. Detailed execution logs appear on individual
            task graphs when connected to the backend orchestrator.
          </p>
        )}
      </section>
    </div>
  );
}

/**
 * Slide-over Inspector Drawer for Human Workforce accounts and Controlled AI Units.
 * Domain-coded headers preserve Human Governance vs AI Execution clarity with full Escape & focus restoration.
 */
export function TeamEntityInspectorDrawer({
  selected,
  onClose,
  onResendInvite,
}: TeamEntityInspectorDrawerProps) {
  const { reducedMotion } = useMotionPreference();
  const titleId = useId();
  const drawerRef = useRef<HTMLElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);

  const isOpen = Boolean(selected);
  const drawerDuration = reducedMotion ? 0 : 0.2;
  const scrimDuration = reducedMotion ? 0 : OVERLAY_DURATION_SEC;

  useFocusTrapDialog({
    isOpen,
    containerRef: drawerRef,
    initialFocusRef: closeButtonRef,
    onClose,
  });

  const isHuman = selected?.kind === "human";

  return (
    <AnimatePresence>
      {selected && (
        <motion.div
          key="team-entity-drawer"
          className="fixed inset-0 z-50 flex justify-end"
          initial={false}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0, pointerEvents: "none" }}
          transition={{ duration: scrimDuration, ease: ARCHITECTURAL_EASE }}
        >
          {/* Editorial Scrim */}
          <motion.div
            aria-hidden="true"
            onClick={onClose}
            className="fixed inset-0 bg-scrim"
            initial={reducedMotion ? false : { opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: scrimDuration, ease: ARCHITECTURAL_EASE }}
          />

          {/* Slide-Over Panel */}
          <motion.aside
            ref={drawerRef}
            tabIndex={-1}
            role="dialog"
            aria-modal="true"
            aria-labelledby={titleId}
            initial={reducedMotion ? false : { opacity: 0, x: 28 }}
            animate={{ opacity: 1, x: 0 }}
            exit={
              reducedMotion
                ? { opacity: 0, transition: { duration: 0 } }
                : { opacity: 0, x: 24 }
            }
            transition={{ duration: drawerDuration, ease: ARCHITECTURAL_EASE }}
            className="relay-subtle-scroll relative z-10 flex h-full w-full max-w-[500px] flex-col overflow-y-auto border-l border-border-default bg-surface-overlay text-text-primary shadow-[var(--shadow-overlay)] focus:outline-none"
          >
            {/* Domain-Coded Drawer Header */}
            <header
              className={`sticky top-0 z-10 flex items-start justify-between gap-4 border-b px-5 py-4 sm:px-6 ${
                isHuman
                  ? "border-section-sage-border bg-section-sage text-text-primary"
                  : "border-border-deep bg-surface-deep text-on-deep"
              }`}
            >
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className={`inline-flex items-center gap-1 rounded-[4px] border px-2 py-0.5 font-mono text-[10px] font-medium uppercase tracking-[0.07em] ${
                      isHuman
                        ? "border-section-sage-border bg-surface-elevated text-brand-forest"
                        : "border-border-deep bg-[#1B2E29] text-on-deep"
                    }`}
                  >
                    {isHuman ? (
                      <UserIcon className="h-3 w-3" />
                    ) : (
                      <WorkerIdentityIcon
                        stageId={selected.worker.stageId}
                        className="h-3 w-3"
                      />
                    )}
                    {isHuman
                      ? "Human Organization Member"
                      : getWorkerIdentity(selected.worker.stageId).isOrchestrator
                        ? "Central Orchestrator · Non-Human"
                        : `Bounded AI Specialist · ${getWorkerIdentity(selected.worker.stageId).categoryLabel}`}
                  </span>
                </div>

                <h2
                  id={titleId}
                  className={`font-display text-[22px] font-medium leading-tight ${
                    isHuman ? "text-text-primary" : "text-on-deep"
                  }`}
                >
                  {selected.kind === "human"
                    ? selected.member.name
                    : selected.worker.name}
                </h2>

                <p
                  className={`font-mono text-[11px] ${
                    isHuman ? "text-text-secondary" : "text-on-deep-muted"
                  }`}
                >
                  {selected.kind === "human"
                    ? `${selected.member.role} · ${selected.member.department}`
                    : `${getWorkerIdentity(selected.worker.stageId).stageHeaderLabel} · ${selected.worker.statusLabel}`}
                </p>
              </div>

              <button
                ref={closeButtonRef}
                type="button"
                onClick={onClose}
                aria-label="Close inspector drawer"
                className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-[6px] border transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 ${
                  isHuman
                    ? "border-section-sage-border bg-surface-elevated text-text-primary hover:bg-surface-hover focus-visible:outline-focus-ring"
                    : "border-border-deep bg-[#1B2E29] text-on-deep hover:bg-surface-deep focus-visible:outline-on-deep"
                }`}
              >
                <CloseIcon className="h-4 w-4" />
              </button>
            </header>

            {/* Inspector Body */}
            <div className="flex-1">
              {selected.kind === "human" ? (
                <HumanInspectorBody
                  member={selected.member}
                  onResendInvite={onResendInvite}
                  onClose={onClose}
                />
              ) : (
                <AiWorkerInspectorBody
                  worker={selected.worker}
                  onClose={onClose}
                />
              )}
            </div>
          </motion.aside>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
