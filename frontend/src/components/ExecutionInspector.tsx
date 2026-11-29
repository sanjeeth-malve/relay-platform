import { motion } from "framer-motion";
import { useMemo, useRef, useState, type KeyboardEvent } from "react";
import {
  ARCHITECTURAL_EASE,
  useMotionPreference,
} from "../context/MotionPreferenceContext";
import type {
  ExecutionEdgeItem,
  ExecutionEvidenceItem,
  ExecutionInspectorTab,
  ExecutionLogEntry,
  ExecutionNodeItem,
  ExecutionWorkerStage,
} from "../types/execution";
import {
  NODE_STATUS_VISUALS,
  resolveEffectiveNodeStatus,
} from "../utils/executionStatus";
import {
  getAiWorkforceUnitByStage,
  getWorkerIdentity,
} from "../utils/workerIdentity";
import { StageIdentityIcon } from "./ExecutionNodeCard";
import { ExecutionEvidenceTab } from "./ExecutionEvidenceTab";
import { ExecutionLogsTab } from "./ExecutionLogsTab";
import { ExecutionOutputTab } from "./ExecutionOutputTab";
import { StatusBadge, type TaskStatus } from "./StatusBadge";

export interface ExecutionInspectorProps {
  selectedNode: ExecutionNodeItem;
  allNodes: readonly ExecutionNodeItem[];
  edges: readonly ExecutionEdgeItem[];
  taskStatus: TaskStatus;
  logs: readonly ExecutionLogEntry[];
  evidence: readonly ExecutionEvidenceItem[];
  nodeOutput: unknown;
  taskOutputJson: Record<string, unknown>;
  activeTab?: ExecutionInspectorTab;
  onTabChange?: (tab: ExecutionInspectorTab) => void;
  onSelectNode?: (nodeId: ExecutionWorkerStage) => void;
  onJumpToGraph?: () => void;
}

const INSPECTOR_TABS: readonly {
  id: ExecutionInspectorTab;
  label: string;
}[] = [
  { id: "logs", label: "Logs" },
  { id: "evidence", label: "Evidence" },
  { id: "output", label: "Output" },
];

function formatCompactHandoffLabel(node: ExecutionNodeItem): string {
  if (node.role === "supervisor" || node.id === "supervisor") {
    return "SUP";
  }
  const shortName = node.name
    .replace("Report Generator / Verification", "Verify")
    .replace("Comparison ", "")
    .replace("Enrichment Worker", "Enrich")
    .replace("Web Research Worker", "Research")
    .replace("Discovery Worker", "Discovery");
  return `${node.stepBadge} ${shortName}`;
}

function extractOutputErrorCount(payload: unknown): number {
  if (
    typeof payload === "object" &&
    payload !== null &&
    "errors" in payload &&
    Array.isArray((payload as { errors?: unknown }).errors)
  ) {
    return (payload as { errors: unknown[] }).errors.length;
  }
  return 0;
}

export function ExecutionInspector({
  selectedNode,
  allNodes,
  edges,
  taskStatus,
  logs,
  evidence,
  nodeOutput,
  taskOutputJson,
  activeTab = "logs",
  onTabChange,
  onSelectNode,
  onJumpToGraph,
}: ExecutionInspectorProps) {
  const { reducedMotion } = useMotionPreference();
  const [filterLogsByNode, setFilterLogsByNode] = useState(true);
  const [filterEvidenceByNode, setFilterEvidenceByNode] = useState(true);
  const tabRefs = useRef<
    Partial<Record<ExecutionInspectorTab, HTMLButtonElement | null>>
  >({});

  const effectiveNodeStatus = resolveEffectiveNodeStatus(
    selectedNode,
    taskStatus,
  );
  const visual = NODE_STATUS_VISUALS[effectiveNodeStatus];
  const identity = getWorkerIdentity(selectedNode.id);
  const workforceUnit = getAiWorkforceUnitByStage(selectedNode.id);
  const isSupervisor =
    selectedNode.role === "supervisor" || identity.isOrchestrator;
  const isCancelled = effectiveNodeStatus === "cancelled";
  const progressValue = Math.max(
    0,
    Math.min(100, Math.round(selectedNode.progress)),
  );

  const nodeById = useMemo(() => {
    const map = new Map<ExecutionWorkerStage, ExecutionNodeItem>();
    for (const node of allNodes) {
      map.set(node.id, node);
    }
    return map;
  }, [allNodes]);

  const { upstreamNodes, downstreamNodes } = useMemo(() => {
    const upstream: ExecutionNodeItem[] = [];
    const downstream: ExecutionNodeItem[] = [];
    for (const edge of edges) {
      if (edge.target === selectedNode.id) {
        const src = nodeById.get(edge.source);
        if (src) upstream.push(src);
      }
      if (edge.source === selectedNode.id) {
        const dst = nodeById.get(edge.target);
        if (dst) downstream.push(dst);
      }
    }
    return { upstreamNodes: upstream, downstreamNodes: downstream };
  }, [edges, nodeById, selectedNode.id]);

  const nodeLogs = useMemo(
    () => logs.filter((entry) => entry.workerId === selectedNode.id),
    [logs, selectedNode.id],
  );

  const nodeEvidence = useMemo(
    () => evidence.filter((item) => item.workerId === selectedNode.id),
    [evidence, selectedNode.id],
  );

  const scopedLogs = filterLogsByNode ? nodeLogs : logs;
  const scopedEvidence = filterEvidenceByNode ? nodeEvidence : evidence;
  const nodeOutputErrors = extractOutputErrorCount(nodeOutput);

  const handleTabKeyDown = (
    event: KeyboardEvent<HTMLButtonElement>,
    currentIndex: number,
  ) => {
    let nextIndex = currentIndex;
    if (event.key === "ArrowRight") {
      nextIndex = (currentIndex + 1) % INSPECTOR_TABS.length;
    } else if (event.key === "ArrowLeft") {
      nextIndex =
        (currentIndex - 1 + INSPECTOR_TABS.length) % INSPECTOR_TABS.length;
    } else if (event.key === "Home") {
      nextIndex = 0;
    } else if (event.key === "End") {
      nextIndex = INSPECTOR_TABS.length - 1;
    } else {
      return;
    }

    event.preventDefault();
    const targetTab = INSPECTOR_TABS[nextIndex]?.id;
    if (!targetTab) return;
    onTabChange?.(targetTab);
    tabRefs.current[targetTab]?.focus();
  };

  return (
    <aside
      aria-label="Execution Inspector"
      className="flex h-full min-w-0 flex-col bg-surface-1"
    >
      {/* Selected Stage & Orchestrator Responsibility Header */}
      <div className="shrink-0 border-b border-border-default bg-surface-1 px-4 py-3">
        <div className="flex items-center justify-between gap-2 font-mono text-[10px] uppercase tracking-wider text-text-metadata">
          <span className="inline-flex min-w-0 items-center gap-1.5 font-semibold text-brand-forest">
            <StageIdentityIcon node={selectedNode} className="h-3.5 w-3.5 shrink-0" />
            <span className="truncate">{identity.boundaryRole}</span>
          </span>
          <span className="shrink-0 tabular-nums">{selectedNode.elapsedLabel}</span>
        </div>

        <div className="mt-1 flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <h2 className="truncate text-[14px] font-semibold leading-snug text-text-primary">
                {selectedNode.name}
              </h2>
              <span
                className={`rounded-[4px] border px-1.5 py-0 font-mono text-[9.5px] font-semibold uppercase tracking-wider ${identity.categoryBadgeClass}`}
              >
                {identity.categoryLabel}
              </span>
            </div>
            <p className="truncate text-[11px] leading-snug text-text-secondary">
              {selectedNode.workerSubtitle}
              {workforceUnit ? ` · ${workforceUnit.specialization}` : ""}
            </p>
          </div>
          <StatusBadge
            tone={visual.tone}
            label={visual.label}
            showDot
            className="shrink-0 text-[10px]"
          />
        </div>

        {/* Stage Progress & Activity Summary */}
        <div className="mt-2 rounded-[5px] border border-border-default bg-canvas/75 px-2.5 py-2">
          <p className="text-[11.5px] leading-relaxed text-text-secondary">
            {isCancelled
              ? `${selectedNode.activitySummary} Execution halted cleanly under local operator cancellation preview.`
              : selectedNode.activitySummary}
          </p>

          <div className="mt-1.5 flex items-center gap-2 font-mono text-[10px] text-text-metadata">
            <div
              role="progressbar"
              aria-label={`${selectedNode.name} stage completion`}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={progressValue}
              className="h-1 flex-1 overflow-hidden rounded-full bg-surface-2"
            >
              <div
                className={`h-full rounded-full transition-[width] duration-300 motion-reduce:transition-none ${visual.progressBarClass}`}
                style={{ width: `${progressValue}%` }}
              />
            </div>
            <span className="shrink-0 tabular-nums text-text-secondary">
              {progressValue}%
            </span>
          </div>
        </div>

        {/* Upstream -> Downstream Handoff Chain */}
        <div className="mt-2 flex flex-wrap items-center gap-1.5 font-mono text-[10px] text-text-metadata">
          <span className="shrink-0 uppercase tracking-wider">Handoff:</span>
          {upstreamNodes.length > 0 ? (
            upstreamNodes.map((src) =>
              onSelectNode ? (
                <button
                  key={`up-${src.id}`}
                  type="button"
                  onClick={() => onSelectNode(src.id)}
                  className="inline-flex items-center rounded-[4px] border border-border-default bg-surface-elevated px-1.5 py-0.5 text-text-secondary transition-colors hover:border-brand-forest hover:text-brand-forest focus-visible:outline-2 focus-visible:outline-focus-ring"
                  title={`Inspect upstream stage: ${src.name}`}
                >
                  {formatCompactHandoffLabel(src)}
                </button>
              ) : (
                <span
                  key={`up-${src.id}`}
                  className="rounded-[4px] border border-border-default bg-surface-2 px-1.5 py-0.5 text-text-secondary"
                >
                  {formatCompactHandoffLabel(src)}
                </span>
              ),
            )
          ) : (
            <span className="rounded-[4px] border border-border-default bg-surface-2 px-1.5 py-0.5 text-text-metadata">
              Task Intake
            </span>
          )}

          <span aria-hidden="true" className="text-border-strong">
            →
          </span>

          <span className="rounded-[4px] border border-brand-forest/35 bg-section-sage/60 px-1.5 py-0.5 font-semibold text-brand-forest">
            {formatCompactHandoffLabel(selectedNode)}
          </span>

          <span aria-hidden="true" className="text-border-strong">
            →
          </span>

          {downstreamNodes.length > 0 ? (
            downstreamNodes.map((dst) =>
              onSelectNode ? (
                <button
                  key={`down-${dst.id}`}
                  type="button"
                  onClick={() => onSelectNode(dst.id)}
                  className="inline-flex items-center rounded-[4px] border border-border-default bg-surface-elevated px-1.5 py-0.5 text-text-secondary transition-colors hover:border-brand-forest hover:text-brand-forest focus-visible:outline-2 focus-visible:outline-focus-ring"
                  title={`Inspect downstream stage: ${dst.name}`}
                >
                  {formatCompactHandoffLabel(dst)}
                </button>
              ) : (
                <span
                  key={`down-${dst.id}`}
                  className="rounded-[4px] border border-border-default bg-surface-2 px-1.5 py-0.5 text-text-secondary"
                >
                  {formatCompactHandoffLabel(dst)}
                </span>
              ),
            )
          ) : (
            <span className="rounded-[4px] border border-border-default bg-surface-2 px-1.5 py-0.5 text-text-metadata">
              Verified Deliverable
            </span>
          )}
        </div>

        {/* Least-privilege tool allowlist display */}
        <div className="mt-1.5 flex flex-wrap items-center gap-1.5 font-mono text-[10px] text-text-metadata">
          <span className="shrink-0 uppercase tracking-wider">Tools:</span>
          {selectedNode.allowedTools.length > 0 ? (
            selectedNode.allowedTools.map((tool) => (
              <span
                key={tool}
                className="rounded-[4px] border border-border-default bg-surface-2 px-1.5 py-0.5 text-text-secondary"
              >
                {tool}
              </span>
            ))
          ) : (
            <span className="text-text-secondary">
              {isSupervisor
                ? "Governance / routing only"
                : "Analysis / synthesis only (no external tools)"}
            </span>
          )}
        </div>
      </div>

      {/* Inline Inspector View Switcher + Mobile Graph Jump */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border-default bg-surface-1 px-3 py-1.5 sm:px-4">
        <div
          role="tablist"
          aria-label="Execution inspector views"
          className="inline-flex max-w-full items-center gap-0.5 rounded-[5px] border border-border-default bg-canvas p-0.5 font-mono text-[10.5px] sm:gap-1 sm:text-[11px]"
        >
          {INSPECTOR_TABS.map((tab, index) => {
            const isSelected = activeTab === tab.id;
            const badgeCount =
              tab.id === "logs"
                ? nodeLogs.length
                : tab.id === "evidence"
                  ? nodeEvidence.length
                  : nodeOutputErrors;

            return (
              <button
                key={tab.id}
                ref={(el) => {
                  tabRefs.current[tab.id] = el;
                }}
                id={`inspector-tab-${tab.id}`}
                type="button"
                role="tab"
                aria-selected={isSelected}
                aria-controls={`inspector-tabpanel-${tab.id}`}
                tabIndex={isSelected ? 0 : -1}
                onClick={() => onTabChange?.(tab.id)}
                onKeyDown={(e) => handleTabKeyDown(e, index)}
                className={`inline-flex h-7 items-center gap-1 rounded-[4px] px-2 whitespace-nowrap transition-colors focus-visible:outline-2 focus-visible:outline-focus-ring sm:gap-1.5 sm:px-2.5 ${
                  isSelected
                    ? "bg-surface-elevated font-semibold text-brand-forest shadow-[var(--shadow-control)]"
                    : "text-text-secondary hover:text-text-primary"
                }`}
              >
                <span>{tab.label}</span>
                {tab.id === "output" ? (
                  badgeCount > 0 ? (
                    <span className="rounded-[3px] bg-danger/12 px-1 py-0 text-[9.5px] font-semibold text-danger tabular-nums">
                      {badgeCount} err
                    </span>
                  ) : null
                ) : (
                  <span
                    className={`rounded-[3px] px-1 py-0 text-[9.5px] tabular-nums ${
                      isSelected
                        ? "bg-section-sage/80 text-brand-forest"
                        : "bg-surface-2 text-text-metadata"
                    }`}
                  >
                    {badgeCount}
                  </span>
                )}
              </button>
            );
          })}
        </div>

        {onJumpToGraph && (
          <button
            type="button"
            onClick={onJumpToGraph}
            className="inline-flex h-7 shrink-0 items-center gap-1 rounded-[4px] border border-border-default bg-surface-2 px-2 font-mono text-[10px] font-medium text-text-secondary transition-colors hover:border-border-interactive hover:text-text-primary focus-visible:outline-2 focus-visible:outline-focus-ring xl:hidden"
          >
            <span aria-hidden="true">↑</span>
            <span>Graph</span>
          </button>
        )}
      </div>

      {/* Active Inspector Panel */}
      <div
        role="tabpanel"
        id={`inspector-tabpanel-${activeTab}`}
        aria-labelledby={`inspector-tab-${activeTab}`}
        className="min-h-0 flex-1 overflow-hidden"
      >
        <motion.div
          key={`${selectedNode.id}-${activeTab}`}
          initial={reducedMotion ? false : { opacity: 0.72 }}
          animate={{ opacity: 1 }}
          transition={{
            duration: reducedMotion ? 0 : 0.14,
            ease: ARCHITECTURAL_EASE,
          }}
          className="h-full"
        >
          {activeTab === "logs" && (
            <ExecutionLogsTab
              logs={scopedLogs}
              totalCount={logs.length}
              selectedNode={selectedNode}
              effectiveNodeStatus={effectiveNodeStatus}
              filterByNode={filterLogsByNode}
              onToggleFilter={setFilterLogsByNode}
            />
          )}

          {activeTab === "evidence" && (
            <ExecutionEvidenceTab
              evidence={scopedEvidence}
              totalCount={evidence.length}
              selectedNode={selectedNode}
              filterByNode={filterEvidenceByNode}
              onToggleFilter={setFilterEvidenceByNode}
            />
          )}

          {activeTab === "output" && (
            <ExecutionOutputTab
              selectedNode={selectedNode}
              effectiveNodeStatus={effectiveNodeStatus}
              nodeOutput={nodeOutput}
              taskOutputJson={taskOutputJson}
            />
          )}
        </motion.div>
      </div>

      {/* Honest Telemetry Footer */}
      <footer className="flex min-h-9 shrink-0 flex-wrap items-center justify-between gap-x-3 gap-y-1 border-t border-border-default bg-surface-1 px-4 py-1.5 font-mono text-[10px]">
        <div className="flex items-center gap-2 whitespace-nowrap text-text-secondary">
          <span
            aria-hidden="true"
            className="h-1.5 w-1.5 shrink-0 rounded-full bg-warning"
          />
          <span className="font-semibold tracking-wider text-text-secondary">
            MOCK SNAPSHOT · SSE PENDING
          </span>
        </div>
        <span className="truncate text-text-metadata">
          SSE stream awaiting backend
        </span>
      </footer>
    </aside>
  );
}
