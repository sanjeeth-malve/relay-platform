import { REPORT_DETAILS_MOCK } from "../data/reportsMock";
import { TASK_EXECUTION_MOCKS } from "../data/taskExecutionMock";
import type { TaskStatus } from "../components/StatusBadge";
import type { ReportDetailRecord, ReportSummaryItem } from "../types/reports";

export interface EnrichedReportEntry {
  summary: ReportSummaryItem;
  detail?: ReportDetailRecord;
  linkedTaskStatus?: TaskStatus;
  linkedTaskStage?: string;
  isLinkedTaskRunning: boolean;
  canLinkTaskExecution: boolean;
  entityNames: readonly string[];
  verifiedCitationsCount?: number;
  unverifiedGapsCount?: number;
  numericConfidence: number;
}

/**
 * Pure read-only consistency helper joining report mock summaries, full detail records,
 * and linked TASK_EXECUTION_MOCKS without modifying underlying mock files.
 */
export function enrichReportSummary(
  summary: ReportSummaryItem,
): EnrichedReportEntry {
  const detail = REPORT_DETAILS_MOCK[summary.id];
  const linkedTask = TASK_EXECUTION_MOCKS[summary.taskId];
  const isLinkedTaskRunning = Boolean(
    linkedTask && linkedTask.status !== "completed",
  );
  const parsedConfidence = Number.parseFloat(
    summary.confidenceScoreLabel.replace("%", ""),
  );

  return {
    summary,
    detail,
    linkedTaskStatus: linkedTask?.status,
    linkedTaskStage: linkedTask?.stageSummary,
    isLinkedTaskRunning,
    canLinkTaskExecution: Boolean(linkedTask) && summary.hasLinkedTaskExecution,
    entityNames: detail ? detail.companies.map((c) => c.name) : [],
    verifiedCitationsCount: detail?.verifiedCount,
    unverifiedGapsCount: detail?.unverifiedCount ?? detail?.informationGaps.length,
    numericConfidence: Number.isFinite(parsedConfidence) ? parsedConfidence : 0,
  };
}

/**
 * Computes live honest task association state for ReportDetailPage.
 */
export function getReportDetailIntegrity(report: ReportDetailRecord) {
  const linkedTask = TASK_EXECUTION_MOCKS[report.taskId];
  const isLinkedTaskRunning = Boolean(
    linkedTask && linkedTask.status !== "completed",
  );

  return {
    linkedTask,
    hasLinkedTask: Boolean(linkedTask),
    isLinkedTaskRunning,
  };
}
