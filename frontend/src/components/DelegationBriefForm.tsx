import type { FormEvent } from "react";
import {
  WORKSPACE_DEPTH_OPTIONS,
  WORKSPACE_ENTITY_OPTIONS,
  WORKSPACE_REGION_OPTIONS,
  WORKSPACE_SOURCES_OPTIONS,
} from "../data/workspacePresets";
import type {
  DelegationBriefConfig,
  PrototypeSubmissionSummary,
  WorkspaceDepth,
  WorkspaceEntityCount,
  WorkspaceRegion,
  WorkspaceSources,
  WorkspaceValidationErrors,
} from "../types/workspace";
import { Button } from "./Button";
import { SelectDropdown } from "./SelectDropdown";
import { StatusBadge } from "./StatusBadge";

export interface DelegationBriefFormProps {
  workflowTitle: string;
  config: DelegationBriefConfig;
  errors: WorkspaceValidationErrors;
  prototypeSubmission: PrototypeSubmissionSummary | null;
  transferredFromOverview: boolean;
  onChange: <K extends keyof DelegationBriefConfig>(
    field: K,
    value: DelegationBriefConfig[K],
  ) => void;
  onClearObjective: () => void;
  onLoadSampleBrief: () => void;
  onDismissTransferNotice: () => void;
  onDismissPrototypeNotice: () => void;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
}

/**
 * Primary Task Briefing Studio Composer (Section 2 & Section 4).
 * Organizes Objective, Execution Constraints/Parameters, Pre-Delegation Review Summary,
 * and honest Prototype Submission Feedback into a tactile studio sheet.
 */
export function DelegationBriefForm({
  workflowTitle,
  config,
  errors,
  prototypeSubmission,
  transferredFromOverview,
  onChange,
  onClearObjective,
  onLoadSampleBrief,
  onDismissTransferNotice,
  onDismissPrototypeNotice,
  onSubmit,
}: DelegationBriefFormProps) {
  const trimmedLength = config.objective.trim().length;

  return (
    <section
      aria-label="Structured delegation brief studio"
      className="rounded-[8px] border border-section-sage-border bg-section-sage/35 p-1 shadow-[var(--shadow-surface)]"
    >
      <div className="rounded-[7px] border border-border-default bg-surface-elevated">
        <form onSubmit={onSubmit} noValidate>
          {/* Top Monospace Studio Strip */}
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-t-[6px] border-b border-border-default bg-surface-1 px-4 py-3 font-mono text-[11px] uppercase tracking-wider text-text-metadata sm:px-5">
            <div className="flex items-center gap-2">
              <span
                aria-hidden="true"
                className="inline-block h-2 w-2 shrink-0 rounded-full bg-brand-forest"
              />
              <span className="font-medium text-text-primary">
                01 · Delegation Brief Composer
              </span>
            </div>
            <div className="flex items-center gap-2">
              <span>Workflow:</span>
              <span className="rounded-[4px] border border-section-sage-border bg-section-sage/75 px-2 py-0.5 font-semibold text-brand-forest">
                {workflowTitle}
              </span>
            </div>
          </div>

          {/* Optional Overview-to-Workspace Brief Transfer Banner */}
          {transferredFromOverview && (
            <div
              role="status"
              className="flex flex-wrap items-center justify-between gap-2 border-b border-section-mist-border bg-section-mist/55 px-4 py-2 text-xs text-text-primary sm:px-5"
            >
              <span>
                <strong className="font-mono text-[10.5px] uppercase tracking-wider text-info">
                  Transferred Brief:
                </strong>{" "}
                Imported draft objective from Overview. Refine constraints and
                parameters below before delegating.
              </span>
              <button
                type="button"
                onClick={onDismissTransferNotice}
                className="font-mono text-[10.5px] text-text-secondary hover:text-text-primary focus-visible:outline-2 focus-visible:outline-focus-ring"
              >
                Dismiss
              </button>
            </div>
          )}

          {/* Step 1: Objective / Task Brief Writing Area */}
          <div className="space-y-3 p-4 sm:p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <label
                  htmlFor="brief-objective"
                  className="font-mono text-[11px] font-medium uppercase tracking-[0.07em] text-text-metadata"
                >
                  Business Objective &amp; Desired Outcome
                </label>
                <p className="mt-0.5 text-xs text-text-secondary">
                  Specify target companies, qualifying signals, comparison rubric
                  priorities, and evidence rigor.
                </p>
              </div>

              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={onLoadSampleBrief}
                  className="rounded-[4px] border border-border-default bg-surface-1 px-2 py-1 font-mono text-[10.5px] text-brand-forest transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-focus-ring"
                >
                  Use sample brief
                </button>
                {config.objective.length > 0 && (
                  <button
                    type="button"
                    onClick={onClearObjective}
                    className="rounded-[4px] border border-border-default bg-surface-1 px-2 py-1 font-mono text-[10.5px] text-text-secondary transition-colors hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-focus-ring"
                  >
                    Clear
                  </button>
                )}
              </div>
            </div>

            <textarea
              id="brief-objective"
              name="objective"
              rows={5}
              value={config.objective}
              onChange={(e) => onChange("objective", e.target.value)}
              placeholder="Describe target accounts, geography, criteria, constraints, and deliverable expectations..."
              aria-invalid={Boolean(errors.objective)}
              aria-describedby={
                errors.objective
                  ? "brief-objective-error"
                  : "brief-objective-help"
              }
              className={`w-full scroll-mt-[var(--relay-anchor-offset,120px)] resize-y rounded-[6px] border bg-canvas/55 px-4 py-3 text-[14.5px] leading-relaxed text-text-primary placeholder:text-text-metadata transition-colors focus:bg-surface-elevated focus:outline-none sm:text-[15px] ${
                errors.objective
                  ? "border-danger focus:border-danger"
                  : "border-border-default focus:border-focus-ring"
              }`}
            />

            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
              <p id="brief-objective-help" className="text-text-metadata">
                Minimum 12 characters required for structured Supervisor planning.
              </p>
              <span className="font-mono text-text-metadata tabular-nums">
                {trimmedLength} chars
              </span>
            </div>

            {errors.objective && (
              <p
                id="brief-objective-error"
                role="alert"
                className="rounded-[6px] border border-danger/35 bg-section-clay/55 px-3 py-2 text-xs font-medium text-danger"
              >
                {errors.objective}
              </p>
            )}
          </div>

          {/* Step 2: Structured Scope & Constraints Grid */}
          <div className="border-t border-border-default bg-surface-1/75 p-4 sm:p-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <span className="font-mono text-[11px] font-medium uppercase tracking-[0.07em] text-text-metadata">
                02 · Scope Constraints &amp; Data Boundaries
              </span>
              <span className="font-mono text-[10px] text-text-metadata">
                Updates Supervisor Plan live
              </span>
            </div>

            <div
              role="group"
              aria-label="Task configuration parameters"
              className="grid grid-cols-1 gap-3 sm:grid-cols-2"
            >
              <div className="rounded-[6px] border border-border-default bg-surface-elevated p-3">
                <label
                  htmlFor="param-region-trigger"
                  className="mb-1.5 block font-mono text-[10px] uppercase tracking-wider text-text-metadata"
                >
                  Target Region
                </label>
                <SelectDropdown<WorkspaceRegion>
                  id="param-region"
                  label="Region"
                  inlineLabel="Region"
                  value={config.region}
                  options={WORKSPACE_REGION_OPTIONS}
                  onChange={(val) => onChange("region", val)}
                  fullWidth
                />
              </div>

              <div className="rounded-[6px] border border-border-default bg-surface-elevated p-3">
                <label
                  htmlFor="param-entities-trigger"
                  className="mb-1.5 block font-mono text-[10px] uppercase tracking-wider text-text-metadata"
                >
                  Target Entity Count
                </label>
                <SelectDropdown<WorkspaceEntityCount>
                  id="param-entities"
                  label="Entities"
                  inlineLabel="Entities"
                  value={config.entities}
                  options={WORKSPACE_ENTITY_OPTIONS}
                  onChange={(val) => onChange("entities", val)}
                  fullWidth
                />
              </div>

              <div className="rounded-[6px] border border-border-default bg-surface-elevated p-3">
                <label
                  htmlFor="param-depth-trigger"
                  className="mb-1.5 block font-mono text-[10px] uppercase tracking-wider text-text-metadata"
                >
                  Research Depth
                </label>
                <SelectDropdown<WorkspaceDepth>
                  id="param-depth"
                  label="Depth"
                  inlineLabel="Depth"
                  value={config.depth}
                  options={WORKSPACE_DEPTH_OPTIONS}
                  onChange={(val) => onChange("depth", val)}
                  fullWidth
                />
              </div>

              <div className="rounded-[6px] border border-border-default bg-surface-elevated p-3">
                <label
                  htmlFor="param-sources-trigger"
                  className="mb-1.5 block font-mono text-[10px] uppercase tracking-wider text-text-metadata"
                >
                  Authorized Data Sources
                </label>
                <SelectDropdown<WorkspaceSources>
                  id="param-sources"
                  label="Sources"
                  inlineLabel="Sources"
                  value={config.sources}
                  options={WORKSPACE_SOURCES_OPTIONS}
                  onChange={(val) => onChange("sources", val)}
                  fullWidth
                />
              </div>
            </div>
          </div>

          {/* Step 3: Pre-Delegation Review Summary & Honest Action Bar */}
          <div className="border-t border-border-default bg-surface-1 px-4 py-4 sm:px-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-[6px] border border-border-default bg-surface-elevated px-3.5 py-2.5 text-xs">
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-text-metadata">
                  Review Summary:
                </span>
                <span className="font-medium text-text-primary">
                  {workflowTitle}
                </span>
                <span className="font-mono text-[11px] text-text-secondary">
                  {config.entities} accounts · {config.region} · {config.depth}{" "}
                  · {config.sources}
                </span>
              </div>
              <span className="font-mono text-[10px] text-text-metadata">
                Prototype UI validation only
              </span>
            </div>

            <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">
              <p className="text-[11.5px] leading-snug text-text-secondary">
                No backend execution starts until{" "}
                <code className="rounded-[3px] bg-surface-elevated px-1 font-mono text-[10.5px] text-text-primary">
                  POST /api/v1/tasks
                </code>{" "}
                is connected.
              </p>

              <Button
                type="submit"
                variant="primary"
                size="md"
                className="h-9 w-full shrink-0 font-semibold sm:w-auto"
              >
                <span>Delegate Task</span>
                <svg
                  aria-hidden="true"
                  className="h-3.5 w-3.5 shrink-0"
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                >
                  <path d="M3 8h10" />
                  <path d="M9.5 4.5L13 8l-3.5 3.5" />
                </svg>
              </Button>
            </div>
          </div>

          {/* Prototype Validation Review Notice (after valid local submission) */}
          {prototypeSubmission && (
            <div
              role="status"
              aria-live="polite"
              className="rounded-b-[6px] border-t border-warning-border/45 bg-section-ochre/45 px-4 py-3.5 sm:px-5"
            >
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <StatusBadge
                      tone="amber"
                      label="Frontend Prototype · Backend Pending"
                      showDot={false}
                    />
                    <span className="font-mono text-[11px] text-text-secondary">
                      Brief validated locally at{" "}
                      {prototypeSubmission.submittedAtLabel}
                    </span>
                  </div>
                  <p className="text-xs leading-relaxed text-text-secondary">
                    Prepared brief ({prototypeSubmission.workflowTitle} · Region:{" "}
                    <span className="font-mono font-medium text-text-primary">
                      {prototypeSubmission.config.region}
                    </span>
                    , Entities:{" "}
                    <span className="font-mono font-medium text-text-primary">
                      {prototypeSubmission.config.entities}
                    </span>
                    , Depth:{" "}
                    <span className="font-mono font-medium text-text-primary">
                      {prototypeSubmission.config.depth}
                    </span>
                    , Sources:{" "}
                    <span className="font-mono font-medium text-text-primary">
                      {prototypeSubmission.config.sources}
                    </span>
                    ) for{" "}
                    <code className="rounded-[3px] bg-surface-elevated px-1 font-mono text-[11px] text-brand-forest">
                      POST /api/v1/tasks
                    </code>
                    .{" "}
                    <strong className="font-medium text-text-primary">
                      No backend task execution was created.
                    </strong>
                  </p>
                </div>

                <button
                  type="button"
                  onClick={onDismissPrototypeNotice}
                  aria-label="Dismiss prototype status message"
                  className="shrink-0 rounded-[4px] border border-border-interactive bg-surface-elevated px-2.5 py-1 font-mono text-[11px] text-text-primary hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-focus-ring"
                >
                  Dismiss
                </button>
              </div>
            </div>
          )}
        </form>
      </div>
    </section>
  );
}
