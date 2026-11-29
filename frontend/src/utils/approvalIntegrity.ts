import { TASK_EXECUTION_MOCKS } from "../data/taskExecutionMock";
import type { TaskStatus } from "../components/StatusBadge";
import type { ApprovalRecord } from "../types/approvals";
import type {
  ExecutionEvidenceItem,
  ExecutionLogEntry,
  ExecutionNodeItem,
} from "../types/execution";

export type GovernanceRoleLens = "reviewer_admin" | "viewer_analyst";

export interface ApprovalTaskContext {
  linkedTaskStatus?: TaskStatus;
  linkedTaskStage?: string;
  matchingStageNode?: ExecutionNodeItem;
  recentLogs: readonly ExecutionLogEntry[];
  evidenceItems: readonly ExecutionEvidenceItem[];
  stateConflictKind: "none" | "task_failed" | "task_not_paused";
  stateConflictNote: string | null;
}

/**
 * Pure read-only helper joining an ApprovalRecord with TASK_EXECUTION_MOCKS
 * to verify task execution status, stage context, recent logs, and inconsistencies.
 */
export function getApprovalTaskContext(
  record: ApprovalRecord,
): ApprovalTaskContext {
  const task = TASK_EXECUTION_MOCKS[record.taskId];
  if (!task) {
    return {
      recentLogs: [],
      evidenceItems: [],
      stateConflictKind: "none",
      stateConflictNote: null,
    };
  }

  const normalizedWorker = record.requestingWorker.toLowerCase();
  const matchingStageNode =
    task.nodes.find((n) => {
      if (normalizedWorker.includes("supervisor")) return n.id === "supervisor";
      if (normalizedWorker.includes("research")) return n.id === "research";
      if (normalizedWorker.includes("enrichment")) return n.id === "enrichment";
      if (normalizedWorker.includes("discovery")) return n.id === "discovery";
      return false;
    }) ?? task.nodes.find((n) => n.status === "waiting_approval");

  const recentLogs = (
    matchingStageNode
      ? task.logs.filter((l) => l.workerId === matchingStageNode.id)
      : task.logs
  ).slice(-3);

  const evidenceItems = (
    matchingStageNode
      ? task.evidence.filter((e) => e.workerId === matchingStageNode.id)
      : task.evidence
  ).slice(0, 3);

  let stateConflictKind: ApprovalTaskContext["stateConflictKind"] = "none";
  let stateConflictNote: string | null = null;

  if (record.status === "pending" && task.status === "failed") {
    stateConflictKind = "task_failed";
    stateConflictNote = `Task ${task.id} already terminated with status "failed" (${task.stageSummary}). Approving this mock quota buffer does not automatically restart a halted backend execution.`;
  } else if (
    record.status === "pending" &&
    task.status !== "waiting_approval" &&
    task.status !== "waiting_input"
  ) {
    stateConflictKind = "task_not_paused";
    stateConflictNote = `Linked task ${task.id} currently shows "${task.status}" (${task.stageSummary}) rather than "waiting_approval". Inspect execution telemetry before assuming the graph is paused.`;
  }

  return {
    linkedTaskStatus: task.status,
    linkedTaskStage: task.stageSummary,
    matchingStageNode,
    recentLogs: recentLogs.length > 0 ? recentLogs : task.logs.slice(-3),
    evidenceItems:
      evidenceItems.length > 0 ? evidenceItems : task.evidence.slice(0, 2),
    stateConflictKind,
    stateConflictNote,
  };
}
