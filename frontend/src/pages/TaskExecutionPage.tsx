import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { Button } from "../components/Button";
import { ExecutionGraph } from "../components/ExecutionGraph";
import { ExecutionInspector } from "../components/ExecutionInspector";
import { StatusBadge } from "../components/StatusBadge";
import { useMotionPreference } from "../context/MotionPreferenceContext";
import {
  TASK_EXECUTION_MOCKS,
  TASK_MOCK_SWITCHER_LINKS,
} from "../data/taskExecutionMock";
import type {
  ExecutionInspectorTab,
  ExecutionWorkerStage,
} from "../types/execution";
import { NODE_STATUS_VISUALS } from "../utils/executionStatus";

const CANCELLABLE_STATUSES = new Set([
  "queued",
  "planning",
  "running",
  "waiting_input",
  "waiting_approval",
  "verifying",
]);

export function TaskExecutionPage() {
  const { taskId = "RLY-104" } = useParams<{ taskId?: string }>();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { reducedMotion } = useMotionPreference();

  const dagSectionRef = useRef<HTMLElement | null>(null);
  const inspectorSectionRef = useRef<HTMLDivElement | null>(null);

  const rawTab = searchParams.get("tab");
  const activeTab: ExecutionInspectorTab =
    rawTab === "evidence" || rawTab === "output" ? rawTab : "logs";

  const handleInspectorTabChange = useCallback(
    (nextTab: ExecutionInspectorTab) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          next.set("tab", nextTab);
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  const scrollToSection = useCallback(
    (element: HTMLElement | null) => {
      if (!element) return;
      element.scrollIntoView({
        behavior: reducedMotion ? "auto" : "smooth",
        block: "start",
      });
    },
    [reducedMotion],
  );

  const task = TASK_EXECUTION_MOCKS[taskId];

  const [selectedNodeId, setSelectedNodeId] = useState<ExecutionWorkerStage>(
    task?.defaultSelectedNodeId ?? "research",
  );
  const [isLocalCancelled, setIsLocalCancelled] = useState(false);

  useEffect(() => {
    if (task) {
      setSelectedNodeId(task.defaultSelectedNodeId);
    }
    setIsLocalCancelled(false);
  }, [task]);

  const selectedNode = useMemo(() => {
    if (!task) return undefined;
    return (
      task.nodes.find((node) => node.id === selectedNodeId) ?? task.nodes[0]
    );
  }, [task, selectedNodeId]);

  const primaryFailedNode = useMemo(
    () =>
      task?.nodes.find(
        (node) => node.role === "worker" && node.status === "failed",
      ) ?? task?.nodes.find((node) => node.status === "failed"),
    [task],
  );

  if (!task || !selectedNode) {
    return (
      <div className="mx-auto flex w-full max-w-[960px] flex-col gap-4">
        <div className="flex items-center justify-between gap-3">
          <Link
            to="/tasks"
            className="inline-flex items-center gap-1.5 rounded-[4px] font-mono text-xs text-text-secondary transition-colors hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            <span aria-hidden="true">←</span>
            <span>Back to My Tasks</span>
          </Link>
        </div>

        <section
          aria-label="Task Not Found"
          className="rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-6 shadow-[var(--shadow-surface)]"
        >
          <div className="flex flex-wrap items-center gap-2.5">
            <StatusBadge tone="danger" label="Not Found in Mock Registry" />
            <span className="font-mono text-xs text-text-metadata">
              ID: {taskId}
            </span>
          </div>
          <h1 className="mt-3 font-display text-xl font-medium text-text-primary">
            Task execution record unavailable locally
          </h1>
          <p className="mt-1.5 max-w-2xl text-sm leading-relaxed text-text-secondary">
            Task <span className="font-mono text-text-primary">{taskId}</span>{" "}
            is not present in the local mock snapshot registry, and{" "}
            <span className="font-mono font-semibold text-brand-forest">
              GET /api/v1/tasks/{taskId}
            </span>{" "}
            is not yet connected. Open one of the seeded mock tasks below to
            inspect the execution graph.
          </p>

          <div className="mt-5 flex flex-wrap items-center gap-2.5">
            <Button
              variant="primary"
              onClick={() => navigate("/tasks/RLY-104")}
            >
              Inspect RLY-104 Demo
            </Button>
            <Button variant="secondary" onClick={() => navigate("/tasks")}>
              Back to My Tasks
            </Button>
          </div>
        </section>
      </div>
    );
  }

  const effectiveStatus = isLocalCancelled ? "cancelled" : task.status;
  const statusVisual = NODE_STATUS_VISUALS[effectiveStatus];
  const canCancel = CANCELLABLE_STATUSES.has(effectiveStatus);

  return (
    <div className="mx-auto flex w-full max-w-[1600px] min-w-0 flex-col gap-3.5">
      {/* Task Execution Header Bar */}
      <header className="rounded-[var(--radius-panel)] border border-border-default bg-surface-1 px-4 py-3 shadow-[var(--shadow-surface)]">
        <div className="flex flex-wrap items-center justify-between gap-3">
          {/* Left Identity & Overall Task Status */}
          <div className="flex min-w-0 flex-wrap items-center gap-2.5">
            <Link
              to="/tasks"
              className="inline-flex min-h-[30px] items-center gap-1 rounded-[var(--radius-badge)] border border-border-default bg-surface-2 px-2 py-1 font-mono text-[11px] text-text-secondary transition-colors hover:border-border-interactive hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring whitespace-nowrap"
            >
              <span aria-hidden="true">←</span>
              <span>My Tasks</span>
            </Link>

            <span className="rounded-[4px] border border-section-sage-border bg-section-sage/65 px-2 py-1 font-mono text-xs font-semibold text-brand-forest whitespace-nowrap">
              {task.id}
            </span>

            <h1 className="min-w-0 font-display text-[19px] font-medium leading-tight tracking-[-0.015em] text-text-primary sm:text-[21px]">
              {task.title}
            </h1>

            <StatusBadge
              status={effectiveStatus}
              label={`${statusVisual.label} · ${task.stageSummary}`}
            />

            <span className="hidden font-mono text-[10.5px] text-text-metadata lg:inline">
              {statusVisual.shortHint}
            </span>
          </div>

          {/* Right Mock Telemetry Timings & Honest Actions */}
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-[6px] border border-border-default bg-canvas px-2.5 py-1 font-mono text-[11px] text-text-secondary tabular-nums whitespace-nowrap">
              {task.createdAtLabel}
            </span>
            <span className="rounded-[6px] border border-border-default bg-canvas px-2.5 py-1 font-mono text-[11px] text-text-primary tabular-nums whitespace-nowrap">
              Elapsed (Mock): {task.elapsedLabel}
            </span>

            {effectiveStatus === "waiting_approval" && task.approvalPrompt && (
              <Button
                variant="primary"
                size="sm"
                onClick={() => navigate(task.approvalPrompt!.reviewPath)}
                className="h-8 border-warning-border bg-warning text-on-accent hover:brightness-110 font-semibold"
              >
                Review Approval
              </Button>
            )}

            {effectiveStatus === "completed" && task.reportPath && (
              <Button
                variant="secondary"
                size="sm"
                onClick={() => navigate(task.reportPath!)}
                className="h-8"
              >
                View Report
              </Button>
            )}

            {canCancel && (
              <Button
                variant="danger"
                size="sm"
                onClick={() => setIsLocalCancelled(true)}
                className="h-8"
              >
                Cancel Task
              </Button>
            )}
          </div>
        </div>

        {/* Delegated Objective + Static Seed Switcher Strip */}
        <div className="mt-2.5 flex flex-col gap-2.5 border-t border-border-default pt-2.5 text-xs xl:flex-row xl:items-center xl:justify-between">
          <p className="min-w-0 leading-relaxed text-text-secondary xl:flex-1">
            {task.objective}
          </p>

          <nav
            aria-label="Mock execution snapshots"
            className="flex shrink-0 flex-wrap items-center gap-1.5 font-mono text-[10px]"
          >
            <span className="uppercase tracking-wider text-text-metadata">
              Mock Snapshots:
            </span>
            {TASK_MOCK_SWITCHER_LINKS.map((item) => {
              const isCurrent = item.id === task.id;
              return (
                <Link
                  key={item.id}
                  to={`/tasks/${item.id}`}
                  aria-current={isCurrent ? "page" : undefined}
                  className={`inline-flex min-h-[28px] items-center rounded-[var(--radius-badge)] border px-2 py-0.5 transition-colors whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                    isCurrent
                      ? "border-brand-forest bg-section-sage/75 font-semibold text-brand-forest shadow-[var(--shadow-control)]"
                      : "border-border-default bg-surface-2 text-text-secondary hover:border-border-interactive hover:text-text-primary"
                  }`}
                >
                  {item.label}
                </Link>
              );
            })}
          </nav>
        </div>

        {/* Approval Intervention Banner (when task is paused awaiting approval) */}
        {effectiveStatus === "waiting_approval" && task.approvalPrompt && (
          <div
            role="region"
            aria-label="Approval required notice"
            className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-[6px] border border-warning-border/45 bg-section-clay/50 px-3 py-2 text-xs"
          >
            <div className="min-w-0">
              <span className="font-mono text-[11px] font-semibold uppercase tracking-wider text-warning">
                {task.approvalPrompt.title}:
              </span>{" "}
              <span className="text-text-primary">
                {task.approvalPrompt.summary}
              </span>
            </div>
            <Link
              to={task.approvalPrompt.reviewPath}
              className="rounded-[var(--radius-badge)] font-mono text-[11px] font-semibold text-warning underline-offset-2 hover:underline whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Open Approvals Queue →
            </Link>
          </div>
        )}

        {/* Verification Audit Notice (distinguishes verifying stage from active tool execution) */}
        {effectiveStatus === "verifying" && (
          <div
            role="status"
            className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-[6px] border border-section-sage-border bg-section-sage/45 px-3 py-2 text-xs"
          >
            <div className="min-w-0">
              <span className="font-mono text-[11px] font-semibold uppercase tracking-wider text-brand-forest">
                Verification Gate Active:
              </span>{" "}
              <span className="text-text-primary">
                Report Generator / Verification is auditing claims against collected evidence before publishing the final deliverable.
              </span>
            </div>
          </div>
        )}

        {/* Failure Diagnostic Banner (surfaces failed worker + quick log jump) */}
        {effectiveStatus === "failed" && primaryFailedNode && (
          <div
            role="region"
            aria-label="Execution failure diagnostic"
            className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-[6px] border border-danger/35 bg-danger/10 px-3 py-2 text-xs"
          >
            <div className="min-w-0">
              <span className="font-mono text-[11px] font-semibold uppercase tracking-wider text-danger">
                Execution Halted · Stage {primaryFailedNode.stepBadge} (
                {primaryFailedNode.name}):
              </span>{" "}
              <span className="text-text-primary">
                {primaryFailedNode.activitySummary}
              </span>
            </div>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => {
                setSelectedNodeId(primaryFailedNode.id);
                handleInspectorTabChange("logs");
                if (
                  typeof window !== "undefined" &&
                  window.matchMedia("(max-width: 1279px)").matches
                ) {
                  window.requestAnimationFrame(() =>
                    scrollToSection(inspectorSectionRef.current),
                  );
                }
              }}
              className="h-7 shrink-0 border-danger/40 px-2.5 font-mono text-[11px] text-danger hover:bg-danger/10"
            >
              Focus Error Logs
            </Button>
          </div>
        )}

        {/* Local Cancel Prototype Notice */}
        {isLocalCancelled && (
          <div
            role="status"
            className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-[6px] border border-border-interactive bg-surface-2 px-3 py-2 text-xs"
          >
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge tone="cancelled" label="Local Prototype Action" />
              <span className="text-text-secondary">
                Marked cancelled in local UI preview only.{" "}
                <span className="font-mono font-semibold text-brand-forest">
                  POST /api/v1/tasks/{task.id}/cancel
                </span>{" "}
                is not connected.
              </span>
            </div>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setIsLocalCancelled(false)}
              className="h-7 px-2 font-mono text-[11px]"
            >
              Restore Snapshot
            </Button>
          </div>
        )}
      </header>

      {/* Main 64 / 36 Responsive Execution Split Pane */}
      <div className="flex min-w-0 flex-col overflow-hidden rounded-[var(--radius-panel)] border border-border-default bg-surface-1 shadow-[var(--shadow-surface)] xl:h-[clamp(510px,calc(100vh-320px),720px)] xl:flex-row">
        {/* Left Panel (64% on xl+): React Flow Execution DAG */}
        <section
          ref={dagSectionRef}
          id="execution-dag"
          aria-label="Task execution DAG"
          className="h-[480px] w-full min-w-0 scroll-mt-[var(--relay-anchor-offset,120px)] border-b border-border-default sm:h-[540px] xl:h-full xl:w-[64%] xl:border-r xl:border-b-0"
        >
          <ExecutionGraph
            taskId={task.id}
            taskStatus={effectiveStatus}
            nodes={task.nodes}
            edges={task.edges}
            selectedNodeId={selectedNode.id}
            onSelectNode={setSelectedNodeId}
            onInspectStageMobile={() =>
              scrollToSection(inspectorSectionRef.current)
            }
          />
        </section>

        {/* Right Panel (36% on xl+): Telemetry, Evidence & Output Inspector */}
        <div
          ref={inspectorSectionRef}
          id="execution-inspector"
          className="h-[580px] w-full min-w-0 scroll-mt-[var(--relay-anchor-offset,120px)] xl:h-full xl:w-[36%]"
        >
          <ExecutionInspector
            key={task.id}
            selectedNode={selectedNode}
            allNodes={task.nodes}
            edges={task.edges}
            taskStatus={effectiveStatus}
            logs={task.logs}
            evidence={task.evidence}
            nodeOutput={task.outputByNode[selectedNode.id]}
            taskOutputJson={task.taskOutputJson}
            activeTab={activeTab}
            onTabChange={handleInspectorTabChange}
            onSelectNode={setSelectedNodeId}
            onJumpToGraph={() => scrollToSection(dagSectionRef.current)}
          />
        </div>
      </div>
    </div>
  );
}
