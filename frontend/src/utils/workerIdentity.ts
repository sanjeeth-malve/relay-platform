import { AI_WORKFORCE_UNITS } from "../data/teamMock";
import type { ExecutionWorkerStage } from "../types/execution";
import type { AiWorkerUnit } from "../types/team";

export type WorkerDomainCategory =
  | "Orchestration"
  | "Discovery"
  | "Enrichment"
  | "Research"
  | "Analysis"
  | "Reporting";

export interface WorkerIdentityPresentation {
  stageId: ExecutionWorkerStage;
  isOrchestrator: boolean;
  categoryLabel: WorkerDomainCategory;
  shortCode: string;
  compactKicker: string;
  stageHeaderLabel: string;
  canonicalName: string;
  boundaryRole: string;
  shortDescription: string;
  /** Left structural accent rule for Workforce / Overview worker identity cards (never replaces DAG semantic status borders). */
  cardAccentRuleClass: string;
  /** Top strip surface tint matching approved Balanced Editorial section paper washes. */
  headerSurfaceClass: string;
  /** Framed icon badge styling reinforcing specialist domain identity. */
  iconContainerClass: string;
  /** Restrained role classification badge styling. */
  categoryBadgeClass: string;
  /** Subtle top hairline border for compact readiness tiles. */
  topRuleClass: string;
}

/**
 * Presentation and role-identity metadata mapped strictly 1:1 to RELAY's existing
 * Supervisor + 5 Sales MVP Specialist stages (`ExecutionWorkerStage`).
 * Tool allowlists, guardrail policies, and execution history remain sourced from `AI_WORKFORCE_UNITS`.
 */
export const WORKER_IDENTITY_BY_STAGE: Readonly<
  Record<ExecutionWorkerStage, WorkerIdentityPresentation>
> = {
  supervisor: {
    stageId: "supervisor",
    isOrchestrator: true,
    categoryLabel: "Orchestration",
    shortCode: "SUP",
    compactKicker: "ORCHESTRATOR",
    stageHeaderLabel: "SUPERVISOR · ORCHESTRATION CONTROL",
    canonicalName: "Supervisor & Planner",
    boundaryRole: "Central Orchestrator · Plan, Route & Gates",
    shortDescription:
      "Plans subtasks, manages checkpoints, and escalates approval gates without direct external tool keys.",
    cardAccentRuleClass: "border-border-deep",
    headerSurfaceClass: "bg-[#1B2E29]",
    iconContainerClass: "border-border-deep bg-surface-deep text-on-deep",
    categoryBadgeClass: "border-border-deep bg-surface-deep text-on-deep",
    topRuleClass: "border-t-2 border-t-brand-forest",
  },
  discovery: {
    stageId: "discovery",
    isOrchestrator: false,
    categoryLabel: "Discovery",
    shortCode: "01",
    compactKicker: "01 DISCOVERY",
    stageHeaderLabel: "STAGE 01 · PARALLEL UPSTREAM",
    canonicalName: "Company Discovery",
    boundaryRole: "Bounded Specialist · ICP Screening",
    shortDescription:
      "Identifies candidate software companies matching ICP geography and funding criteria.",
    cardAccentRuleClass: "border-l-[3px] border-l-brand-forest",
    headerSurfaceClass: "bg-section-sage/60",
    iconContainerClass:
      "border-section-sage-border bg-section-sage text-brand-forest",
    categoryBadgeClass:
      "border-section-sage-border bg-section-sage/85 text-brand-forest",
    topRuleClass: "border-t-2 border-t-brand-forest",
  },
  enrichment: {
    stageId: "enrichment",
    isOrchestrator: false,
    categoryLabel: "Enrichment",
    shortCode: "02",
    compactKicker: "02 ENRICHMENT",
    stageHeaderLabel: "STAGE 02 · PARALLEL BRANCH",
    canonicalName: "Company Enrichment",
    boundaryRole: "Bounded Specialist · Structured Profiles",
    shortDescription:
      "Populates firmographics, funding history, headcount velocity, and leadership profiles.",
    cardAccentRuleClass: "border-l-[3px] border-l-info",
    headerSurfaceClass: "bg-section-mist/60",
    iconContainerClass:
      "border-section-mist-border bg-section-mist text-info",
    categoryBadgeClass:
      "border-section-mist-border bg-section-mist/90 text-info",
    topRuleClass: "border-t-2 border-t-info",
  },
  research: {
    stageId: "research",
    isOrchestrator: false,
    categoryLabel: "Research",
    shortCode: "03",
    compactKicker: "03 RESEARCH",
    stageHeaderLabel: "STAGE 03 · PARALLEL BRANCH",
    canonicalName: "Web Research",
    boundaryRole: "Bounded Specialist · Evidence Retrieval",
    shortDescription:
      "Gathers public web evidence, pricing context, news, and hiring signals with citations.",
    cardAccentRuleClass: "border-l-[3px] border-l-warning-border",
    headerSurfaceClass: "bg-section-ochre/50",
    iconContainerClass:
      "border-section-ochre-border bg-section-ochre text-warning",
    categoryBadgeClass:
      "border-section-ochre-border bg-section-ochre/85 text-warning",
    topRuleClass: "border-t-2 border-t-warning-border",
  },
  analysis: {
    stageId: "analysis",
    isOrchestrator: false,
    categoryLabel: "Analysis",
    shortCode: "04",
    compactKicker: "04 ANALYSIS",
    stageHeaderLabel: "STAGE 04 · SEQUENTIAL RUBRIC",
    canonicalName: "Comparison Analyst",
    boundaryRole: "Bounded Specialist · Rubric Scoring Only",
    shortDescription:
      "Evaluates enriched prospects against a documented scoring rubric without external API calls.",
    cardAccentRuleClass: "border-l-[3px] border-l-border-deep",
    headerSurfaceClass: "bg-section-clay/45",
    iconContainerClass:
      "border-section-clay-border bg-section-clay text-text-primary",
    categoryBadgeClass:
      "border-section-clay-border bg-section-clay/85 text-text-primary",
    topRuleClass: "border-t-2 border-t-border-deep",
  },
  verification: {
    stageId: "verification",
    isOrchestrator: false,
    categoryLabel: "Reporting",
    shortCode: "05",
    compactKicker: "05 REPORTING",
    stageHeaderLabel: "STAGE 05 · AUDIT & REPORTING",
    canonicalName: "Report Generator / Verification",
    boundaryRole: "Bounded Specialist · Fact Audit & Synthesis",
    shortDescription:
      "Verifies claims against collected citations, surfaces gaps, and compiles the 9-section report.",
    cardAccentRuleClass: "border-l-[3px] border-l-success",
    headerSurfaceClass: "bg-section-sage/80",
    iconContainerClass:
      "border-success/35 bg-section-sage text-success",
    categoryBadgeClass:
      "border-success/35 bg-section-sage text-success",
    topRuleClass: "border-t-2 border-t-success",
  },
};

export function getWorkerIdentity(
  stageId: ExecutionWorkerStage,
): WorkerIdentityPresentation {
  return WORKER_IDENTITY_BY_STAGE[stageId];
}

export function getAiWorkforceUnitByStage(
  stageId: ExecutionWorkerStage,
): AiWorkerUnit | undefined {
  return AI_WORKFORCE_UNITS.find((unit) => unit.stageId === stageId);
}

export function stepNumberToStageId(
  stepNumber: string,
): ExecutionWorkerStage | null {
  switch (stepNumber) {
    case "01":
      return "discovery";
    case "02":
      return "enrichment";
    case "03":
      return "research";
    case "04":
      return "analysis";
    case "05":
      return "verification";
    default:
      return null;
  }
}
