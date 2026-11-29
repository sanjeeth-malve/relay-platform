import { useEffect, useState, type CSSProperties, type MouseEvent } from "react";
import {
  Link,
  matchPath,
  useLocation,
  useNavigate,
  useSearchParams,
} from "react-router";
import { useMotionPreference } from "../context/MotionPreferenceContext";
import { APPROVALS_INITIAL_MOCK } from "../data/approvalsMock";
import { REPORT_DETAILS_MOCK } from "../data/reportsMock";
import { TASK_EXECUTION_MOCKS } from "../data/taskExecutionMock";
import { MY_TASKS_LIST } from "../data/tasksList";

export interface ContextualBarProps {
  navRef?: React.RefObject<HTMLElement | null>;
  stickyTopOffsetPx?: number;
  anchorOffsetPx?: number;
}

const VALID_TASK_STATUS_FILTERS = new Set([
  "all",
  "active",
  "waiting_approval",
  "completed",
  "failed",
]);

const VALID_INSPECTOR_TABS = new Set(["logs", "evidence", "output"]);

const WORKFORCE_SECTIONS = [
  { id: "team-directory", label: "Human Directory" },
  { id: "ai-workforce-units", label: "AI Workforce Units" },
  { id: "access-tiers", label: "Access Tiers" },
  { id: "activity-history", label: "Activity History" },
] as const;

type WorkforceSectionId = (typeof WORKFORCE_SECTIONS)[number]["id"];

const STICKY_NAV_BAR_CLASS =
  "sticky z-30 shrink-0 border-b border-border-default bg-canvas shadow-[var(--shadow-control)]";

function scrollToTarget(id: string, reducedMotion: boolean) {
  const el = document.getElementById(id);
  if (!el) return;
  el.scrollIntoView({
    behavior: reducedMotion ? "auto" : "smooth",
    block: "start",
  });
  if (
    el instanceof HTMLInputElement ||
    el instanceof HTMLTextAreaElement ||
    el instanceof HTMLButtonElement
  ) {
    el.focus({ preventScroll: true });
  }
}

function pillClass(isActive: boolean): string {
  return `inline-flex h-8 shrink-0 items-center gap-1.5 rounded-[var(--radius-badge)] border px-2.5 font-mono text-[11px] leading-none transition-colors whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring sm:h-7 ${
    isActive
      ? "border-accent-sage/35 bg-surface-elevated font-medium text-accent-sage shadow-[var(--shadow-control)]"
      : "border-transparent text-text-secondary hover:bg-surface-hover hover:text-text-primary"
  }`;
}

export function ContextualBar({
  navRef,
  stickyTopOffsetPx,
  anchorOffsetPx = 118,
}: ContextualBarProps = {}) {
  const { reducedMotion } = useMotionPreference();
  const { pathname } = useLocation();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const [activeWorkforceSection, setActiveWorkforceSection] =
    useState<WorkforceSectionId>("team-directory");

  useEffect(() => {
    if (pathname !== "/team") return;

    const updateActiveSection = () => {
      const threshold = anchorOffsetPx + 24;
      let current: WorkforceSectionId = "team-directory";
      for (const section of WORKFORCE_SECTIONS) {
        const el = document.getElementById(section.id);
        if (!el) continue;
        if (el.getBoundingClientRect().top <= threshold) {
          current = section.id;
        }
      }
      setActiveWorkforceSection(current);
    };

    updateActiveSection();
    window.addEventListener("scroll", updateActiveSection, { passive: true });
    return () => window.removeEventListener("scroll", updateActiveSection);
  }, [pathname, anchorOffsetPx]);

  // Overview omits an extra secondary bar to keep the canvas restrained and spacious.
  if (pathname === "/" || pathname === "/app") {
    return null;
  }

  const stickyStyle: CSSProperties = {
    top:
      stickyTopOffsetPx !== undefined
        ? `${stickyTopOffsetPx}px`
        : "var(--relay-topbar-height, 57px)",
  };

  const pendingApprovalsCount = APPROVALS_INITIAL_MOCK.filter(
    (item) => item.status === "pending",
  ).length;

  // 1. AI Delegation (/workspace)
  if (pathname === "/workspace") {
    return (
      <nav
        ref={navRef}
        style={stickyStyle}
        aria-label="Delegation brief navigation"
        className={STICKY_NAV_BAR_CLASS}
      >
        <div className="relay-subtle-scroll mx-auto flex max-w-[1600px] items-center justify-between gap-2 overflow-x-auto overscroll-x-contain px-4 py-1.5 sm:flex-wrap sm:overflow-x-visible sm:px-6 sm:py-2 lg:px-8">
          <div className="flex shrink-0 items-center gap-1.5 sm:flex-wrap">
            <span className="mr-1 shrink-0 font-mono text-[10px] font-semibold uppercase tracking-wider text-text-metadata whitespace-nowrap">
              AI Delegation
            </span>
            <button
              type="button"
              onClick={() => scrollToTarget("brief-objective", reducedMotion)}
              className={pillClass(false)}
            >
              Focus Brief
            </button>
            <button
              type="button"
              onClick={() => scrollToTarget("supervisor-plan", reducedMotion)}
              className={pillClass(false)}
            >
              Supervisor Plan
            </button>
            <button
              type="button"
              onClick={() => scrollToTarget("workflow-templates", reducedMotion)}
              className={pillClass(false)}
            >
              Workflow Templates
            </button>
          </div>

          <Link to="/tasks" className={pillClass(false)}>
            <span>Execution Queue</span>
            <span aria-hidden="true">→</span>
          </Link>
        </div>
      </nav>
    );
  }

  // 2. Workforce (/team) — Sticky persistent anchor navigation directly beneath Topbar
  if (pathname === "/team") {
    const handleWorkforceSectionClick = (
      event: MouseEvent<HTMLButtonElement>,
      id: WorkforceSectionId,
    ) => {
      setActiveWorkforceSection(id);
      scrollToTarget(id, reducedMotion);
      event.currentTarget.scrollIntoView({
        behavior: reducedMotion ? "auto" : "smooth",
        inline: "nearest",
        block: "nearest",
      });
    };

    return (
      <nav
        ref={navRef}
        style={stickyStyle}
        aria-label="Workforce section navigation"
        className={STICKY_NAV_BAR_CLASS}
      >
        <div className="relay-subtle-scroll mx-auto flex max-w-[1600px] flex-nowrap items-center gap-1.5 overflow-x-auto overscroll-x-contain px-4 py-1.5 sm:px-6 md:flex-wrap md:overflow-x-visible md:py-2 lg:px-8">
          <span className="mr-1 shrink-0 font-mono text-[10px] font-semibold uppercase tracking-wider text-text-metadata whitespace-nowrap">
            Workforce
          </span>
          {WORKFORCE_SECTIONS.map((section) => {
            const isActive = activeWorkforceSection === section.id;
            return (
              <button
                key={section.id}
                type="button"
                aria-current={isActive ? "location" : undefined}
                onClick={(event) =>
                  handleWorkforceSectionClick(event, section.id)
                }
                className={pillClass(isActive)}
              >
                {section.label}
              </button>
            );
          })}
        </div>
      </nav>
    );
  }

  // 3. Activity (/tasks) and Approvals (/approvals)
  if (pathname === "/tasks" || pathname === "/approvals") {
    const rawStatus = searchParams.get("status") ?? "all";
    const activeStatus = VALID_TASK_STATUS_FILTERS.has(rawStatus)
      ? rawStatus
      : "all";
    const isTasksRoute = pathname === "/tasks";

    const runningCount = MY_TASKS_LIST.filter(
      (t) =>
        t.status === "running" ||
        t.status === "verifying" ||
        t.status === "planning" ||
        t.status === "queued",
    ).length;
    const waitingCount = MY_TASKS_LIST.filter(
      (t) => t.status === "waiting_approval" || t.status === "waiting_input",
    ).length;
    const completedCount = MY_TASKS_LIST.filter(
      (t) => t.status === "completed",
    ).length;
    const failedCount = MY_TASKS_LIST.filter(
      (t) => t.status === "failed" || t.status === "cancelled",
    ).length;

    const statusLinks = [
      {
        id: "all",
        label: `All tasks (${MY_TASKS_LIST.length})`,
        to: "/tasks",
      },
      {
        id: "active",
        label: `Running (${runningCount})`,
        to: "/tasks?status=active",
      },
      {
        id: "waiting_approval",
        label: `Waiting (${waitingCount})`,
        to: "/tasks?status=waiting_approval",
      },
      {
        id: "completed",
        label: `Completed (${completedCount})`,
        to: "/tasks?status=completed",
      },
      {
        id: "failed",
        label: `Failed (${failedCount})`,
        to: "/tasks?status=failed",
      },
    ] as const;

    return (
      <nav
        ref={navRef}
        style={stickyStyle}
        aria-label="Activity and governance navigation"
        className={STICKY_NAV_BAR_CLASS}
      >
        <div className="relay-subtle-scroll mx-auto flex max-w-[1600px] items-center gap-1 overflow-x-auto overscroll-x-contain px-4 py-1.5 sm:flex-wrap sm:overflow-x-visible sm:px-6 sm:py-2 lg:px-8">
          <span className="mr-1 shrink-0 font-mono text-[10px] font-semibold uppercase tracking-wider text-text-metadata whitespace-nowrap">
            Activity
          </span>
          {statusLinks.map((item) => (
            <Link
              key={item.id}
              to={item.to}
              aria-current={
                isTasksRoute && activeStatus === item.id ? "page" : undefined
              }
              className={pillClass(isTasksRoute && activeStatus === item.id)}
            >
              {item.label}
            </Link>
          ))}

          <span
            aria-hidden="true"
            className="mx-1 h-4 w-px shrink-0 bg-border-default"
          />

          <Link
            to="/approvals"
            aria-current={pathname === "/approvals" ? "page" : undefined}
            className={pillClass(pathname === "/approvals")}
          >
            <span>Approvals</span>
            {pendingApprovalsCount > 0 && (
              <span className="inline-flex h-4 min-w-[16px] items-center justify-center rounded-[3px] bg-warning/15 px-1 font-mono text-[10px] text-warning tabular-nums">
                {pendingApprovalsCount}
              </span>
            )}
          </Link>
        </div>
      </nav>
    );
  }

  // 4. Task Execution (/tasks/:taskId)
  const taskMatch = matchPath({ path: "/tasks/:taskId", end: true }, pathname);
  if (taskMatch?.params.taskId) {
    const taskId = taskMatch.params.taskId;
    const task = TASK_EXECUTION_MOCKS[taskId];
    const rawTab = searchParams.get("tab") ?? "logs";
    const activeTab = VALID_INSPECTOR_TABS.has(rawTab) ? rawTab : "logs";

    const selectInspectorTab = (tab: "logs" | "evidence" | "output") => {
      navigate(`/tasks/${taskId}?tab=${tab}`, { replace: true });
      if (
        typeof window !== "undefined" &&
        window.matchMedia("(max-width: 1279px)").matches
      ) {
        window.requestAnimationFrame(() => {
          scrollToTarget("execution-inspector", reducedMotion);
        });
      }
    };

    return (
      <nav
        ref={navRef}
        style={stickyStyle}
        aria-label="Task execution inspector navigation"
        className={STICKY_NAV_BAR_CLASS}
      >
        <div className="relay-subtle-scroll mx-auto flex max-w-[1600px] items-center justify-between gap-2 overflow-x-auto overscroll-x-contain px-4 py-1.5 sm:flex-wrap sm:overflow-x-visible sm:px-6 sm:py-2 lg:px-8">
          <div className="flex shrink-0 items-center gap-1 sm:flex-wrap">
            <Link to="/tasks" className={pillClass(false)}>
              <span aria-hidden="true">←</span>
              <span>Activity</span>
            </Link>
            <span
              aria-hidden="true"
              className="mx-1 h-4 w-px shrink-0 bg-border-default"
            />
            <span className="mr-1 shrink-0 font-mono text-[11px] font-semibold text-text-primary whitespace-nowrap">
              {taskId}
            </span>

            {task && (
              <>
                <button
                  type="button"
                  onClick={() => scrollToTarget("execution-dag", reducedMotion)}
                  className={pillClass(false)}
                >
                  Execution Graph
                </button>
                <button
                  type="button"
                  onClick={() => selectInspectorTab("logs")}
                  aria-current={activeTab === "logs" ? "page" : undefined}
                  className={pillClass(activeTab === "logs")}
                >
                  Live Logs ({task.logs.length})
                </button>
                <button
                  type="button"
                  onClick={() => selectInspectorTab("evidence")}
                  aria-current={activeTab === "evidence" ? "page" : undefined}
                  className={pillClass(activeTab === "evidence")}
                >
                  Evidence ({task.evidence.length})
                </button>
                <button
                  type="button"
                  onClick={() => selectInspectorTab("output")}
                  aria-current={activeTab === "output" ? "page" : undefined}
                  className={pillClass(activeTab === "output")}
                >
                  Output
                </button>
              </>
            )}
          </div>

          {task?.status === "completed" && task.reportPath && (
            <Link to={task.reportPath} className={pillClass(false)}>
              <span>View Report</span>
              <span aria-hidden="true">→</span>
            </Link>
          )}
        </div>
      </nav>
    );
  }

  // 5. Reports List (/reports)
  if (pathname === "/reports") {
    return (
      <nav
        ref={navRef}
        style={stickyStyle}
        aria-label="Reports navigation"
        className={STICKY_NAV_BAR_CLASS}
      >
        <div className="relay-subtle-scroll mx-auto flex max-w-[1600px] items-center justify-between gap-2 overflow-x-auto overscroll-x-contain px-4 py-1.5 sm:flex-wrap sm:overflow-x-visible sm:px-6 sm:py-2 lg:px-8">
          <div className="flex shrink-0 items-center gap-1.5 sm:flex-wrap">
            <span className="mr-1 shrink-0 font-mono text-[10px] font-semibold uppercase tracking-wider text-text-metadata whitespace-nowrap">
              Reports
            </span>
            <button
              type="button"
              onClick={() =>
                scrollToTarget("reports-search-input", reducedMotion)
              }
              className={pillClass(false)}
            >
              Focus Report Search
            </button>
            <Link to="/tasks" className={pillClass(false)}>
              Task Activity
            </Link>
          </div>

          <Link to="/workspace" className={pillClass(false)}>
            <span>Delegate Research</span>
            <span aria-hidden="true">→</span>
          </Link>
        </div>
      </nav>
    );
  }

  // 6. Report Detail (/reports/:reportId)
  const reportMatch = matchPath(
    { path: "/reports/:reportId", end: true },
    pathname,
  );
  if (reportMatch?.params.reportId) {
    const reportId = reportMatch.params.reportId;
    const report = REPORT_DETAILS_MOCK[reportId];
    const hasLinkedTask = Boolean(
      report && TASK_EXECUTION_MOCKS[report.taskId],
    );

    return (
      <nav
        ref={navRef}
        style={stickyStyle}
        aria-label="Report detail navigation"
        className={STICKY_NAV_BAR_CLASS}
      >
        <div className="relay-subtle-scroll mx-auto flex max-w-[1600px] items-center justify-between gap-2 overflow-x-auto overscroll-x-contain px-4 py-1.5 sm:flex-wrap sm:overflow-x-visible sm:px-6 sm:py-2 lg:px-8">
          <div className="flex shrink-0 items-center gap-1 sm:flex-wrap">
            <Link to="/reports" className={pillClass(false)}>
              <span aria-hidden="true">←</span>
              <span>All Reports</span>
            </Link>
            <span
              aria-hidden="true"
              className="mx-1 h-4 w-px shrink-0 bg-border-default"
            />
            <span className="mr-1 shrink-0 font-mono text-[11px] font-semibold text-text-primary whitespace-nowrap">
              {reportId}
            </span>
            {report && (
              <>
                <button
                  type="button"
                  onClick={() => scrollToTarget("summary", reducedMotion)}
                  className={pillClass(false)}
                >
                  Executive Summary
                </button>
                <button
                  type="button"
                  onClick={() =>
                    scrollToTarget("verification-evidence-panel", reducedMotion)
                  }
                  className={pillClass(false)}
                >
                  Verification Evidence
                </button>
              </>
            )}
          </div>

          {hasLinkedTask && report && (
            <Link to={`/tasks/${report.taskId}`} className={pillClass(false)}>
              <span>Inspect Execution</span>
              <span aria-hidden="true">→</span>
            </Link>
          )}
        </div>
      </nav>
    );
  }

  // 7. Profile & Settings (/profile, /settings)
  if (pathname === "/profile" || pathname === "/settings") {
    return (
      <nav
        ref={navRef}
        style={stickyStyle}
        aria-label="Account navigation"
        className={STICKY_NAV_BAR_CLASS}
      >
        <div className="relay-subtle-scroll mx-auto flex max-w-[1600px] items-center gap-1 overflow-x-auto overscroll-x-contain px-4 py-1.5 sm:flex-wrap sm:overflow-x-visible sm:px-6 sm:py-2 lg:px-8">
          <span className="mr-1 shrink-0 font-mono text-[10px] font-semibold uppercase tracking-wider text-text-metadata whitespace-nowrap">
            Account
          </span>
          <Link
            to="/profile"
            aria-current={pathname === "/profile" ? "page" : undefined}
            className={pillClass(pathname === "/profile")}
          >
            Profile
          </Link>
          <Link
            to="/settings"
            aria-current={pathname === "/settings" ? "page" : undefined}
            className={pillClass(pathname === "/settings")}
          >
            Settings
          </Link>
          <Link to="/team" className={pillClass(false)}>
            Team Administration
          </Link>
        </div>
      </nav>
    );
  }

  return null;
}
