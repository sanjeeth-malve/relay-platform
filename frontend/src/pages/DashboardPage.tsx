import { useMemo } from "react";
import { CommandHeroArea } from "../components/CommandHeroArea";
import { OperationalSummaryBand } from "../components/OperationalSummaryBand";
import { PendingApprovalsPanel } from "../components/PendingApprovalsPanel";
import { RecentDeliverablesPanel } from "../components/RecentDeliverablesPanel";
import { WorkforceActivityPanel } from "../components/WorkforceActivityPanel";
import { WorkforceReadinessStrip } from "../components/WorkforceReadinessStrip";
import { APPROVALS_INITIAL_MOCK } from "../data/approvalsMock";
import { REPORTS_LIST_MOCK } from "../data/reportsMock";
import { MY_TASKS_LIST } from "../data/tasksList";

export function DashboardPage() {
  const {
    activeTasks,
    pausedTasksCount,
    haltedTasksCount,
    pendingApprovals,
    verifiedDeliverablesCount,
    withGapsDeliverablesCount,
  } = useMemo(() => {
    const active = MY_TASKS_LIST.filter(
      (task) =>
        task.status === "running" ||
        task.status === "verifying" ||
        task.status === "planning" ||
        task.status === "queued",
    );
    const paused = MY_TASKS_LIST.filter(
      (task) =>
        task.status === "waiting_approval" || task.status === "waiting_input",
    );
    const halted = MY_TASKS_LIST.filter(
      (task) => task.status === "failed" || task.status === "cancelled",
    );
    const pending = APPROVALS_INITIAL_MOCK.filter(
      (item) => item.status === "pending",
    );
    const verifiedReports = REPORTS_LIST_MOCK.filter(
      (report) => report.publishStatus === "verified",
    );
    const withGapsReports = REPORTS_LIST_MOCK.filter(
      (report) => report.publishStatus === "verified_with_gaps",
    );

    return {
      activeTasks: active,
      pausedTasksCount: paused.length,
      haltedTasksCount: halted.length,
      pendingApprovals: pending,
      verifiedDeliverablesCount: verifiedReports.length,
      withGapsDeliverablesCount: withGapsReports.length,
    };
  }, []);

  return (
    <div className="mx-auto flex w-full max-w-[1200px] min-w-0 flex-col gap-6 pb-10 sm:gap-7">
      {/* Section A: Full-Width Editorial Command Centre Hero */}
      <CommandHeroArea />

      {/* Section C: Integrated Operational Summary Ledger */}
      <OperationalSummaryBand
        activeRunsCount={activeTasks.length}
        waitingApprovalCount={pausedTasksCount}
        pendingApprovalsCount={pendingApprovals.length}
        deliverablesCount={REPORTS_LIST_MOCK.length}
        verifiedDeliverablesCount={verifiedDeliverablesCount}
        withGapsDeliverablesCount={withGapsDeliverablesCount}
      />

      {/* Section B: Soft Sage Coordinated AI Workforce Readiness */}
      <WorkforceReadinessStrip />

      {/* Sections D–F: Asymmetric Execution Stream & Governance/Deliverables Rail */}
      <div className="grid min-w-0 grid-cols-1 gap-6 lg:grid-cols-12 lg:items-start lg:gap-7">
        <div className="min-w-0 lg:col-span-7">
          <WorkforceActivityPanel
            items={activeTasks}
            totalTasksCount={MY_TASKS_LIST.length}
            pausedCount={pausedTasksCount}
            haltedCount={haltedTasksCount}
          />
        </div>

        <div className="flex min-w-0 flex-col gap-6 lg:col-span-5">
          <PendingApprovalsPanel items={pendingApprovals} />
          <RecentDeliverablesPanel items={REPORTS_LIST_MOCK} />
        </div>
      </div>
    </div>
  );
}
