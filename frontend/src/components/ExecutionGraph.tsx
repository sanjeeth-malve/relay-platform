import "@xyflow/react/dist/style.css";
import {
  Background,
  BackgroundVariant,
  Controls,
  MarkerType,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useNodesInitialized,
  useReactFlow,
  type Edge,
  type Node,
} from "@xyflow/react";
import { Fragment, useEffect, useMemo, useRef } from "react";
import { useMotionPreference } from "../context/MotionPreferenceContext";
import {
  NODE_STATUS_VISUALS,
  resolveEffectiveNodeStatus,
} from "../utils/executionStatus";
import type {
  ExecutionEdgeItem,
  ExecutionNodeItem,
  ExecutionWorkerStage,
} from "../types/execution";
import {
  ExecutionWorkerNode,
  type WorkerFlowNodeData,
} from "./ExecutionWorkerNode";
import { StageIdentityIcon } from "./ExecutionNodeCard";
import type { TaskStatus } from "./StatusBadge";
import {
  SupervisorNode,
  type SupervisorFlowNodeData,
} from "./SupervisorNode";

type ExecutionFlowNode =
  | Node<SupervisorFlowNodeData, "supervisor">
  | Node<WorkerFlowNodeData, "worker">;

const nodeTypes = {
  supervisor: SupervisorNode,
  worker: ExecutionWorkerNode,
};

const WORKER_HANDLE_LAYOUT: Record<
  Exclude<ExecutionWorkerStage, "supervisor">,
  {
    targetPosition: Position;
    sourcePosition: Position;
    showSourceHandle: boolean;
  }
> = {
  discovery: {
    targetPosition: Position.Left,
    sourcePosition: Position.Bottom,
    showSourceHandle: true,
  },
  enrichment: {
    targetPosition: Position.Top,
    sourcePosition: Position.Bottom,
    showSourceHandle: true,
  },
  research: {
    targetPosition: Position.Top,
    sourcePosition: Position.Bottom,
    showSourceHandle: true,
  },
  analysis: {
    targetPosition: Position.Top,
    sourcePosition: Position.Right,
    showSourceHandle: true,
  },
  verification: {
    targetPosition: Position.Left,
    sourcePosition: Position.Bottom,
    showSourceHandle: false,
  },
};

const CORE_LEGEND_STATUSES: readonly TaskStatus[] = [
  "completed",
  "running",
  "waiting_approval",
  "failed",
  "queued",
];

const EXTRA_LEGEND_STATUSES: readonly TaskStatus[] = [
  "planning",
  "verifying",
  "waiting_input",
  "cancelled",
];

export interface ExecutionGraphProps {
  taskId: string;
  taskStatus?: TaskStatus;
  nodes: readonly ExecutionNodeItem[];
  edges: readonly ExecutionEdgeItem[];
  selectedNodeId: ExecutionWorkerStage;
  onSelectNode: (nodeId: ExecutionWorkerStage) => void;
  onInspectStageMobile?: () => void;
}

function getEdgePresentation(
  edge: ExecutionEdgeItem,
  sourceNode: ExecutionNodeItem | undefined,
  targetNode: ExecutionNodeItem | undefined,
  taskStatus: TaskStatus | undefined,
  reducedMotion: boolean,
): {
  stroke: string;
  strokeWidth: number;
  dashArray?: string;
  animated: boolean;
} {
  const isTaskHaltedOrFinished =
    taskStatus === "completed" ||
    taskStatus === "failed" ||
    taskStatus === "cancelled";

  const sourceEffective = sourceNode
    ? resolveEffectiveNodeStatus(sourceNode, taskStatus)
    : undefined;
  const targetEffective = targetNode
    ? resolveEffectiveNodeStatus(targetNode, taskStatus)
    : undefined;

  if (taskStatus === "cancelled") {
    return {
      stroke: "#72776B",
      strokeWidth: 1.35,
      animated: false,
    };
  }

  // Active handoff into an actively running or verifying stage
  const isActiveRunning =
    !isTaskHaltedOrFinished &&
    Boolean(edge.active) &&
    targetEffective === "running" &&
    sourceEffective !== "failed" &&
    sourceEffective !== "queued";

  if (isActiveRunning) {
    return {
      stroke: "#24546B", // --color-info Slate-Blue matching Running
      strokeWidth: 2,
      animated: !reducedMotion,
    };
  }

  const isActiveVerifying =
    !isTaskHaltedOrFinished &&
    Boolean(edge.active) &&
    targetEffective === "verifying" &&
    sourceEffective !== "failed" &&
    sourceEffective !== "queued";

  if (isActiveVerifying) {
    return {
      stroke: "#243B35", // --color-brand-forest Deep Forest matching Verifying
      strokeWidth: 2,
      animated: !reducedMotion,
    };
  }

  // Governance approval wait: clear static dashed amber indicator, zero movement
  if (
    !isTaskHaltedOrFinished &&
    Boolean(edge.active) &&
    targetEffective === "waiting_approval"
  ) {
    return {
      stroke: "#A8650A",
      strokeWidth: 1.8,
      dashArray: "6 4",
      animated: false,
    };
  }

  // User clarification wait: static dotted Slate-Blue, distinct from waiting_approval
  if (
    !isTaskHaltedOrFinished &&
    Boolean(edge.active) &&
    targetEffective === "waiting_input"
  ) {
    return {
      stroke: "#24546B",
      strokeWidth: 1.8,
      dashArray: "3 3",
      animated: false,
    };
  }

  // Failed edge boundary
  if (taskStatus === "failed" && targetEffective === "failed") {
    return {
      stroke: "#A32824",
      strokeWidth: 1.75,
      dashArray: "4 3",
      animated: false,
    };
  }

  // Traversed completed handoff
  if (
    taskStatus === "completed" ||
    (targetEffective === "completed" && sourceEffective !== "queued")
  ) {
    return {
      stroke: "#235C48",
      strokeWidth: 1.6,
      animated: false,
    };
  }

  // Queued / inactive downstream dependency
  return {
    stroke: "#72776B",
    strokeWidth: 1.25,
    animated: false,
  };
}

function getRailStageStyle(
  status: TaskStatus,
  isSelected: boolean,
): string {
  const selectionRing = isSelected
    ? "ring-2 ring-brand-forest/35 shadow-[var(--shadow-control)] font-semibold"
    : "hover:border-border-strong";

  switch (status) {
    case "completed":
      return `border-success/45 bg-section-sage/60 text-success ${selectionRing}`;
    case "running":
      return `border-info/55 bg-section-mist text-info ${selectionRing}`;
    case "verifying":
      return `border-brand-forest/55 bg-section-sage text-brand-forest ${selectionRing}`;
    case "planning":
      return `border-dashed border-info/55 bg-section-mist/60 text-info ${selectionRing}`;
    case "waiting_input":
      return `border-info/45 bg-section-ochre/75 text-text-primary ${selectionRing}`;
    case "waiting_approval":
      return `border-warning-border/55 bg-section-clay/70 text-warning ${selectionRing}`;
    case "failed":
      return `border-danger/55 bg-section-clay text-danger ${selectionRing}`;
    case "cancelled":
      return `border-dashed border-border-interactive/70 bg-surface-2 text-text-secondary ${selectionRing}`;
    case "queued":
      return `border-border-default bg-surface-elevated text-text-secondary ${selectionRing}`;
  }
}

function ExecutionGraphCanvas({
  taskId,
  taskStatus,
  nodes,
  edges,
  selectedNodeId,
  onSelectNode,
  onInspectStageMobile,
}: ExecutionGraphProps) {
  const { reducedMotion } = useMotionPreference();
  const { fitView, zoomIn, zoomOut } = useReactFlow();
  const nodesInitialized = useNodesInitialized();
  const containerRef = useRef<HTMLDivElement>(null);
  const lastFitWidthRef = useRef<number>(0);
  const userInteractedRef = useRef<boolean>(false);

  const isTaskHaltedOrFinished =
    taskStatus === "completed" ||
    taskStatus === "failed" ||
    taskStatus === "cancelled";

  const nodeById = useMemo(
    () => new Map(nodes.map((node) => [node.id, node])),
    [nodes],
  );

  const selectedNode = useMemo(
    () => nodeById.get(selectedNodeId) ?? nodes[0],
    [nodeById, nodes, selectedNodeId],
  );

  const flowNodes = useMemo<ExecutionFlowNode[]>(
    () =>
      nodes.map((item) => {
        if (item.role === "supervisor" || item.id === "supervisor") {
          return {
            id: item.id,
            type: "supervisor",
            position: item.position,
            selected: item.id === selectedNodeId,
            draggable: false,
            connectable: false,
            data: {
              node: item,
              taskStatus,
              disableActivePulse: isTaskHaltedOrFinished || reducedMotion,
            },
          };
        }

        const handleConfig = WORKER_HANDLE_LAYOUT[item.id];
        return {
          id: item.id,
          type: "worker",
          position: item.position,
          selected: item.id === selectedNodeId,
          draggable: false,
          connectable: false,
          data: {
            node: item,
            taskStatus,
            ...handleConfig,
            disableActivePulse: isTaskHaltedOrFinished || reducedMotion,
          },
        };
      }),
    [nodes, selectedNodeId, taskStatus, isTaskHaltedOrFinished, reducedMotion],
  );

  const flowEdges = useMemo<Edge[]>(
    () =>
      edges.map((edge) => {
        const sourceNode = nodeById.get(edge.source);
        const targetNode = nodeById.get(edge.target);
        const presentation = getEdgePresentation(
          edge,
          sourceNode,
          targetNode,
          taskStatus,
          reducedMotion,
        );

        return {
          id: edge.id,
          source: edge.source,
          target: edge.target,
          type: "smoothstep",
          animated: presentation.animated,
          selectable: false,
          markerEnd: {
            type: MarkerType.ArrowClosed,
            color: presentation.stroke,
            width: 14,
            height: 14,
          },
          style: {
            stroke: presentation.stroke,
            strokeWidth: presentation.strokeWidth,
            ...(presentation.dashArray
              ? { strokeDasharray: presentation.dashArray }
              : {}),
          },
        };
      }),
    [edges, nodeById, taskStatus, reducedMotion],
  );

  // Fit on task switch and significant container width changes without clobbering manual zoom/pan
  useEffect(() => {
    userInteractedRef.current = false;
    lastFitWidthRef.current = 0;

    const runInitialFit = () => {
      if (containerRef.current) {
        lastFitWidthRef.current = Math.round(
          containerRef.current.getBoundingClientRect().width,
        );
      }
      void fitView({ padding: 0.14, duration: 0 });
    };

    const rafId = window.requestAnimationFrame(runInitialFit);
    const el = containerRef.current;
    if (!el || typeof ResizeObserver === "undefined") {
      return () => window.cancelAnimationFrame(rafId);
    }

    const observer = new ResizeObserver((entries) => {
      const nextWidth = Math.round(
        entries[0]?.contentRect.width ?? el.getBoundingClientRect().width,
      );
      if (
        !userInteractedRef.current &&
        nextWidth > 0 &&
        Math.abs(nextWidth - lastFitWidthRef.current) > 24
      ) {
        lastFitWidthRef.current = nextWidth;
        window.requestAnimationFrame(() => {
          void fitView({ padding: 0.14, duration: 0 });
        });
      }
    });
    observer.observe(el);

    return () => {
      window.cancelAnimationFrame(rafId);
      observer.disconnect();
    };
  }, [taskId, fitView]);

  // Refit once React Flow finishes measuring real node dimensions unless user zoomed/panned manually
  useEffect(() => {
    if (!nodesInitialized || userInteractedRef.current) return;
    const rafId = window.requestAnimationFrame(() => {
      if (containerRef.current) {
        lastFitWidthRef.current = Math.round(
          containerRef.current.getBoundingClientRect().width,
        );
      }
      void fitView({ padding: 0.14, duration: 0 });
    });
    return () => window.cancelAnimationFrame(rafId);
  }, [nodesInitialized, taskId, fitView]);

  const statusCounts = useMemo(() => {
    const counts: Record<TaskStatus, number> = {
      queued: 0,
      planning: 0,
      running: 0,
      waiting_input: 0,
      waiting_approval: 0,
      verifying: 0,
      completed: 0,
      failed: 0,
      cancelled: 0,
    };
    for (const node of nodes) {
      const effective = resolveEffectiveNodeStatus(node, taskStatus);
      counts[effective] += 1;
    }
    return counts;
  }, [nodes, taskStatus]);

  const visibleLegendStatuses = useMemo(
    () => [
      ...CORE_LEGEND_STATUSES,
      ...EXTRA_LEGEND_STATUSES.filter((s) => statusCounts[s] > 0),
    ],
    [statusCounts],
  );

  const supervisorNode = nodeById.get("supervisor");
  const discoveryNode = nodeById.get("discovery");
  const enrichmentNode = nodeById.get("enrichment");
  const researchNode = nodeById.get("research");
  const analysisNode = nodeById.get("analysis");
  const verificationNode = nodeById.get("verification");

  const renderRailStageButton = (node: ExecutionNodeItem | undefined) => {
    if (!node) return null;
    const effStatus = resolveEffectiveNodeStatus(node, taskStatus);
    const visual = NODE_STATUS_VISUALS[effStatus];
    const isSelected = node.id === selectedNodeId;
    const isSup = node.role === "supervisor" || node.id === "supervisor";
    const shortLabel = isSup
      ? "Supervisor"
      : `${node.stepBadge} ${node.name
          .replace("Company ", "")
          .replace("Web ", "")
          .replace("Comparison ", "")
          .replace("Report Generator / Verification", "Verify")}`;

    return (
      <button
        key={node.id}
        type="button"
        onClick={() => onSelectNode(node.id)}
        aria-pressed={isSelected}
        title={`${node.name} — ${visual.label}: ${visual.shortHint}`}
        className={`inline-flex h-7 shrink-0 items-center gap-1.5 rounded-[4px] border px-2 font-mono text-[10.5px] whitespace-nowrap transition-[border-color,background-color,box-shadow] duration-150 motion-reduce:transition-none focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-focus-ring ${getRailStageStyle(
          effStatus,
          isSelected,
        )}`}
      >
        <StageIdentityIcon node={node} className="h-3 w-3 shrink-0" />
        <span>{shortLabel}</span>
        <span
          aria-hidden="true"
          className={`h-1.5 w-1.5 shrink-0 rounded-full ${visual.dotClass}`}
        />
      </button>
    );
  };

  return (
    <div className="flex h-full min-w-0 flex-col bg-canvas">
      {/* Slim Non-Overlapping Graph Header Bar */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border-default bg-surface-1 px-4 py-2 font-mono text-[10px] uppercase tracking-wider">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-semibold text-text-secondary">
            Execution DAG · {nodes.length} Nodes
          </span>
          <span className="hidden text-border-strong sm:inline" aria-hidden="true">
            |
          </span>
          <span className="hidden text-text-metadata sm:inline">
            Orchestrator + Parallel Research Pipeline
          </span>
        </div>

        {/* Mobile (< 640px) non-overlapping zoom/fit toolbar */}
        <div
          role="group"
          aria-label="Mobile graph controls"
          className="inline-flex items-center gap-1.5 sm:hidden"
        >
          <button
            type="button"
            onClick={() => {
              userInteractedRef.current = true;
              void zoomIn({ duration: reducedMotion ? 0 : 150 });
            }}
            aria-label="Zoom in graph"
            className="inline-flex h-8 w-8 items-center justify-center rounded-[var(--radius-badge)] border border-border-default bg-surface-2 text-text-secondary transition-colors hover:border-border-interactive hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            <svg
              aria-hidden="true"
              className="h-3.5 w-3.5"
              viewBox="0 0 16 16"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.75"
            >
              <path d="M8 3v10M3 8h10" />
            </svg>
          </button>
          <button
            type="button"
            onClick={() => {
              userInteractedRef.current = true;
              void zoomOut({ duration: reducedMotion ? 0 : 150 });
            }}
            aria-label="Zoom out graph"
            className="inline-flex h-8 w-8 items-center justify-center rounded-[var(--radius-badge)] border border-border-default bg-surface-2 text-text-secondary transition-colors hover:border-border-interactive hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            <svg
              aria-hidden="true"
              className="h-3.5 w-3.5"
              viewBox="0 0 16 16"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.75"
            >
              <path d="M3 8h10" />
            </svg>
          </button>
          <button
            type="button"
            onClick={() => {
              userInteractedRef.current = false;
              void fitView({
                padding: 0.14,
                duration: reducedMotion ? 0 : 150,
              });
            }}
            aria-label="Fit graph to view"
            className="inline-flex h-8 items-center justify-center rounded-[var(--radius-badge)] border border-border-default bg-surface-2 px-2.5 text-[11px] font-medium text-text-secondary transition-colors hover:border-border-interactive hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            Fit
          </button>
        </div>

        <span className="hidden text-text-metadata sm:inline">
          Click node or stage chip to inspect
        </span>
      </div>

      {/* Topological Stage Progression & Handoff Selector Rail */}
      <nav
        aria-label="Execution stage progression"
        className="relay-subtle-scroll flex shrink-0 items-center gap-1.5 overflow-x-auto border-b border-border-default bg-canvas px-4 py-2"
      >
        {renderRailStageButton(supervisorNode)}
        {discoveryNode && (
          <Fragment>
            <span
              aria-hidden="true"
              className="font-mono text-[10px] text-text-metadata"
            >
              →
            </span>
            {renderRailStageButton(discoveryNode)}
          </Fragment>
        )}
        {(enrichmentNode || researchNode) && (
          <Fragment>
            <span
              aria-hidden="true"
              className="font-mono text-[10px] text-text-metadata"
            >
              →
            </span>
            <span
              aria-label="Parallel enrichment and web research stages"
              className="inline-flex shrink-0 items-center gap-1 rounded-[5px] border border-border-default bg-surface-1 px-1.5 py-0.5"
            >
              {renderRailStageButton(enrichmentNode)}
              <span
                aria-hidden="true"
                title="Parallel branch"
                className="font-mono text-[10px] font-semibold text-text-metadata"
              >
                ‖
              </span>
              {renderRailStageButton(researchNode)}
            </span>
          </Fragment>
        )}
        {analysisNode && (
          <Fragment>
            <span
              aria-hidden="true"
              className="font-mono text-[10px] text-text-metadata"
            >
              →
            </span>
            {renderRailStageButton(analysisNode)}
          </Fragment>
        )}
        {verificationNode && (
          <Fragment>
            <span
              aria-hidden="true"
              className="font-mono text-[10px] text-text-metadata"
            >
              →
            </span>
            {renderRailStageButton(verificationNode)}
          </Fragment>
        )}
      </nav>

      {/* React Flow Viewport */}
      <div
        ref={containerRef}
        className="relay-react-flow relative min-h-[300px] flex-1 bg-canvas"
      >
        <ReactFlow
          nodes={flowNodes}
          edges={flowEdges}
          nodeTypes={nodeTypes}
          fitView
          fitViewOptions={{ padding: 0.14 }}
          minZoom={0.45}
          maxZoom={1.4}
          nodesDraggable={false}
          nodesConnectable={false}
          nodesFocusable
          elementsSelectable
          panOnScroll
          zoomOnScroll
          onMoveStart={(event) => {
            if (event !== null) {
              userInteractedRef.current = true;
            }
          }}
          onNodeClick={(_, node) => {
            onSelectNode(node.id as ExecutionWorkerStage);
          }}
        >
          <Background
            variant={BackgroundVariant.Dots}
            gap={24}
            size={1.25}
            color="rgba(37, 39, 32, 0.18)"
          />
          <Controls
            position="bottom-left"
            showInteractive={false}
            onFitView={() => {
              userInteractedRef.current = false;
            }}
            className="!hidden sm:!flex"
          />
        </ReactFlow>
      </div>

      {/* Non-Overlapping DAG Status Legend & Mobile Quick-Inspect Footer */}
      <div
        aria-label="Execution graph status legend"
        className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-border-default bg-surface-1 px-4 py-2 font-mono text-[10px]"
      >
        <div className="flex flex-wrap items-center gap-x-3.5 gap-y-1">
          {visibleLegendStatuses.map((status) => {
            const visual = NODE_STATUS_VISUALS[status];
            const count = statusCounts[status];
            return (
              <span
                key={status}
                className={`inline-flex items-center gap-1.5 whitespace-nowrap ${
                  count > 0
                    ? "font-medium text-text-secondary"
                    : "text-text-metadata"
                }`}
              >
                <span
                  aria-hidden="true"
                  className={`h-1.5 w-1.5 rounded-full ${visual.dotClass}`}
                />
                <span>
                  {visual.label}
                  {count > 0 ? ` (${count})` : ""}
                </span>
              </span>
            );
          })}
        </div>

        {onInspectStageMobile && selectedNode && (
          <button
            type="button"
            onClick={onInspectStageMobile}
            className="inline-flex h-6 shrink-0 items-center gap-1 rounded-[4px] border border-brand-forest/35 bg-section-sage/60 px-2 font-mono text-[10px] font-medium text-brand-forest transition-colors hover:bg-section-sage focus-visible:outline-2 focus-visible:outline-focus-ring xl:hidden"
          >
            <span>Inspect {selectedNode.name}</span>
            <span aria-hidden="true">↓</span>
          </button>
        )}
      </div>
    </div>
  );
}

export function ExecutionGraph(props: ExecutionGraphProps) {
  return (
    <ReactFlowProvider>
      <ExecutionGraphCanvas {...props} />
    </ReactFlowProvider>
  );
}
