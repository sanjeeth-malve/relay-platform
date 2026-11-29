import { Link } from "react-router";
import { APPROVALS_INITIAL_MOCK } from "../data/approvalsMock";
import { TASK_EXECUTION_MOCKS } from "../data/taskExecutionMock";
import { WORKSPACE_ACCESS_TIERS } from "../data/teamMock";
import type { ApprovalRecord } from "../types/approvals";
import { HistoryIcon, LockIcon, ShieldCheckIcon } from "./TeamIcons";

function getApprovalStatusStyle(status: ApprovalRecord["status"]): {
  label: string;
  className: string;
} {
  switch (status) {
    case "pending":
      return {
        label: "Pending Review",
        className: "border-warning-border/45 bg-section-ochre text-warning",
      };
    case "approved":
      return {
        label: "Approved",
        className: "border-success/35 bg-section-sage text-success",
      };
    case "rejected":
      return {
        label: "Rejected",
        className: "border-danger/35 bg-section-clay text-danger",
      };
  }
}

/**
 * Governance Access Tiers (#access-tiers) and Verifiable Activity History (#activity-history)
 * for RELAY Stage 2.2 Workforce Page.
 * Strictly grounded in existing mock approval and task execution records with explicit backend caveats.
 */
export function WorkforceGovernanceAndActivity() {
  const recentApprovals = APPROVALS_INITIAL_MOCK;
  const recentTasks = Object.values(TASK_EXECUTION_MOCKS).slice(0, 4);

  return (
    <div className="space-y-6">
      {/* Section 3A: Workspace Access Tiers & Governance (#access-tiers) */}
      <section
        id="access-tiers"
        aria-label="Workspace access tiers and human governance"
        className="scroll-mt-[var(--relay-anchor-offset,120px)] rounded-[8px] border border-border-default bg-surface-1 p-5 shadow-[var(--shadow-control)] sm:p-6"
      >
        <div className="flex flex-col justify-between gap-3 border-b border-border-default pb-4 sm:flex-row sm:items-end">
          <div className="space-y-1">
            <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-text-metadata">
              Organization RBAC &amp; Approval Governance
            </span>
            <h2 className="font-display text-[21px] font-medium leading-tight tracking-[-0.015em] text-text-primary">
              Access Tiers &amp; Decision Authority
            </h2>
          </div>

          <div className="inline-flex items-center gap-1.5 rounded-[4px] border border-border-default bg-surface-elevated px-2.5 py-1 font-mono text-[10.5px] text-text-secondary">
            <LockIcon className="h-3 w-3 text-text-metadata" />
            <span>Enforced via backend JWT + PostgreSQL RLS</span>
          </div>
        </div>

        <div className="mt-4 grid grid-cols-1 gap-3.5 md:grid-cols-3">
          {WORKSPACE_ACCESS_TIERS.map((tier) => {
            const isAdmin = tier.id === "admin";
            const isLeadOps = tier.id === "lead_ops";

            return (
              <article
                key={tier.id}
                className="flex flex-col justify-between rounded-[8px] border border-border-default bg-surface-elevated p-4 shadow-[var(--shadow-control)]"
              >
                <div>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-[14.5px] font-semibold text-text-primary">
                      {tier.name}
                    </h3>
                    <span
                      className={`rounded-[4px] border px-2 py-0.5 font-mono text-[10px] font-medium ${
                        isAdmin
                          ? "border-brand-forest/30 bg-section-sage text-brand-forest"
                          : isLeadOps
                            ? "border-warning-border/45 bg-section-ochre/70 text-warning"
                            : "border-border-default bg-surface-2 text-text-secondary"
                      }`}
                    >
                      {tier.tierBadge}
                    </span>
                  </div>

                  <p className="mt-1 font-mono text-[10.5px] text-text-metadata">
                    {tier.rbacMapping}
                  </p>

                  <p className="mt-2.5 text-xs leading-relaxed text-text-secondary">
                    {tier.description}
                  </p>
                </div>

                <div className="mt-3.5 border-t border-border-default/80 pt-2.5 font-mono text-[10px] text-text-metadata">
                  {isAdmin
                    ? "Delegates tasks · Authorizes high-risk checkpoints · Administers member roles"
                    : isLeadOps
                      ? "Delegates tasks · Reviews & approves operational checkpoints"
                      : "Delegates research briefs · Cannot approve gated high-risk actions"}
                </div>
              </article>
            );
          })}
        </div>
      </section>

      {/* Section 3B: Verifiable Activity History (#activity-history) */}
      <section
        id="activity-history"
        aria-label="Verifiable workforce activity history"
        className="scroll-mt-[var(--relay-anchor-offset,120px)] rounded-[8px] border border-border-default bg-surface-1 p-5 shadow-[var(--shadow-control)] sm:p-6"
      >
        <div className="flex flex-col justify-between gap-3 border-b border-border-default pb-4 sm:flex-row sm:items-end">
          <div className="space-y-1">
            <div className="flex items-center gap-1.5 font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-text-metadata">
              <HistoryIcon className="h-3.5 w-3.5" />
              <span>Verifiable Activity Snapshot</span>
            </div>
            <h2 className="font-display text-[21px] font-medium leading-tight tracking-[-0.015em] text-text-primary">
              Recent Checkpoint Decisions &amp; Worker Runs
            </h2>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Link
              to="/approvals"
              className="inline-flex h-8 items-center rounded-[6px] border border-border-interactive bg-surface-elevated px-3 font-mono text-[11px] font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Open Approvals Queue
            </Link>
            <Link
              to="/tasks"
              className="inline-flex h-8 items-center rounded-[6px] border border-border-default bg-surface-elevated px-3 font-mono text-[11px] text-text-secondary transition-colors hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              All Task Activity →
            </Link>
          </div>
        </div>

        <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
          {/* Approval Checkpoints Column (Grounded in APPROVALS_INITIAL_MOCK) */}
          <div className="rounded-[8px] border border-border-default bg-surface-elevated p-4">
            <div className="flex items-center justify-between gap-2 border-b border-border-default/80 pb-2.5">
              <span className="inline-flex items-center gap-1.5 font-mono text-[10.5px] font-medium uppercase tracking-[0.07em] text-text-metadata">
                <ShieldCheckIcon className="h-3.5 w-3.5 text-success" />
                Approval Checkpoints ({recentApprovals.length})
              </span>
              <span className="font-mono text-[10px] text-text-metadata">
                Human-in-the-loop gates
              </span>
            </div>

            <ul className="mt-3 divide-y divide-border-default/70">
              {recentApprovals.map((item) => {
                const badge = getApprovalStatusStyle(item.status);
                return (
                  <li key={item.id} className="py-2.5 first:pt-0 last:pb-0">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-mono text-[11px] font-medium text-text-primary">
                          {item.id}
                        </span>
                        <span className="text-border-strong/50">·</span>
                        <Link
                          to={`/tasks/${item.taskId}`}
                          className="font-mono text-[11px] text-brand-forest underline-offset-4 hover:underline"
                        >
                          {item.taskId}
                        </Link>
                      </div>
                      <span
                        className={`rounded-[4px] border px-1.5 py-0.5 font-mono text-[10px] font-medium ${badge.className}`}
                      >
                        {badge.label}
                      </span>
                    </div>
                    <p className="mt-1 text-xs font-medium text-text-primary">
                      {item.requestedAction}
                    </p>
                    <p className="mt-0.5 text-[11px] text-text-secondary">
                      Requested by{" "}
                      <span className="font-medium text-text-primary">
                        {item.requestingWorker}
                      </span>{" "}
                      via{" "}
                      <span className="font-mono">{item.authorizedTool}</span>
                    </p>
                    <p className="mt-0.5 font-mono text-[10px] text-text-metadata">
                      {item.resolvedAtLabel
                        ? `${item.submittedAtLabel} · Decision recorded ${item.resolvedAtLabel}`
                        : `Submitted ${item.submittedAtLabel}`}
                    </p>
                  </li>
                );
              })}
            </ul>
          </div>

          {/* Delegated Task Executions Column (Grounded in TASK_EXECUTION_MOCKS) */}
          <div className="rounded-[8px] border border-border-default bg-surface-elevated p-4">
            <div className="flex items-center justify-between gap-2 border-b border-border-default/80 pb-2.5">
              <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.07em] text-text-metadata">
                Observed Workflow Snapshots ({recentTasks.length})
              </span>
              <span className="font-mono text-[10px] text-text-metadata">
                Mock dataset
              </span>
            </div>

            <ul className="mt-3 divide-y divide-border-default/70">
              {recentTasks.map((task) => (
                <li key={task.id} className="py-2.5 first:pt-0 last:pb-0">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <Link
                      to={`/tasks/${task.id}`}
                      className="font-mono text-[11px] font-medium text-brand-forest underline-offset-4 hover:underline"
                    >
                      {task.id} →
                    </Link>
                    <span className="rounded-[4px] border border-border-default bg-surface-1 px-2 py-0.5 font-mono text-[10px] text-text-secondary">
                      {task.status}
                    </span>
                  </div>
                  <p className="mt-1 text-xs font-medium text-text-primary">
                    {task.title}
                  </p>
                  <p className="mt-0.5 text-[11px] text-text-secondary">
                    {task.stageSummary}
                  </p>
                  <p className="mt-0.5 font-mono text-[10px] text-text-metadata">
                    Created {task.createdAtLabel} · Elapsed {task.elapsedLabel}
                  </p>
                </li>
              ))}
            </ul>
          </div>
        </div>

        <p className="mt-3.5 text-[11px] leading-relaxed text-text-metadata">
          Activity entries above reflect the current local approval and
          execution snapshots only. Persistent multi-tenant audit logs (
          <code className="rounded-[3px] bg-surface-elevated px-1 py-0.5 font-mono text-[10.5px] text-text-secondary">
            GET /api/v1/audit-events
          </code>
          ) are unavailable until backend API integration is connected.
        </p>
      </section>
    </div>
  );
}
