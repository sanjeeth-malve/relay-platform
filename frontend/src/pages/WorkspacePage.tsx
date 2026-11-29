import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useLocation } from "react-router";
import { DelegationBriefForm } from "../components/DelegationBriefForm";
import { SupervisorPlanPreview } from "../components/SupervisorPlanPreview";
import { WorkflowTemplatesSection } from "../components/WorkflowTemplatesSection";
import { WorkspaceWorkforceAwareness } from "../components/WorkspaceWorkforceAwareness";
import {
  DEFAULT_DELEGATION_BRIEF,
  WORKFLOW_TEMPLATES,
  buildSupervisorPlanStages,
  getEstimatedDurationLabel,
} from "../data/workspacePresets";
import type {
  DelegationBriefConfig,
  PrototypeSubmissionSummary,
  WorkflowTemplateItem,
  WorkspaceValidationErrors,
} from "../types/workspace";

/**
 * AI Workspace (/workspace — Stage 2.6).
 * Task briefing and delegation studio pairing an interactive Delegation Brief Composer
 * with live Supervisor orchestration awareness, tool allowlist boundaries, and template selection.
 */
export function WorkspacePage() {
  const location = useLocation();
  const initialDraft = (location.state as { objectiveDraft?: string } | null)
    ?.objectiveDraft;
  const trimmedInitialDraft = initialDraft?.trim() ?? "";

  const [config, setConfig] = useState<DelegationBriefConfig>(() => ({
    ...DEFAULT_DELEGATION_BRIEF,
    ...(trimmedInitialDraft.length > 0
      ? { objective: trimmedInitialDraft }
      : {}),
  }));
  const [transferredFromOverview, setTransferredFromOverview] = useState(
    () => trimmedInitialDraft.length > 0,
  );
  const [errors, setErrors] = useState<WorkspaceValidationErrors>({});
  const [prototypeSubmission, setPrototypeSubmission] =
    useState<PrototypeSubmissionSummary | null>(null);

  useEffect(() => {
    const incoming = (
      location.state as { objectiveDraft?: string } | null
    )?.objectiveDraft?.trim();
    if (incoming && incoming.length > 0) {
      setConfig((prev) => ({ ...prev, objective: incoming }));
      setTransferredFromOverview(true);
      setErrors({});
      setPrototypeSubmission(null);
    }
  }, [location.key, location.state]);

  const activeTemplate = useMemo(
    () =>
      WORKFLOW_TEMPLATES.find((t) => t.id === config.templateId) ??
      WORKFLOW_TEMPLATES[0],
    [config.templateId],
  );

  const planStages = useMemo(
    () =>
      buildSupervisorPlanStages({
        sources: config.sources,
        depth: config.depth,
      }),
    [config.sources, config.depth],
  );

  const estimatedDurationLabel = useMemo(
    () => getEstimatedDurationLabel(config.depth, config.entities),
    [config.depth, config.entities],
  );

  const handleFieldChange = <K extends keyof DelegationBriefConfig>(
    field: K,
    value: DelegationBriefConfig[K],
  ) => {
    setConfig((prev) => ({ ...prev, [field]: value }));
    if (field === "objective" && errors.objective) {
      setErrors({});
    }
    if (prototypeSubmission) {
      setPrototypeSubmission(null);
    }
  };

  const handleClearObjective = () => {
    setConfig((prev) => ({ ...prev, objective: "" }));
    setTransferredFromOverview(false);
    setErrors({});
    setPrototypeSubmission(null);
  };

  const handleLoadSampleBrief = () => {
    setConfig((prev) => ({
      ...prev,
      objective:
        activeTemplate.defaultObjective ?? DEFAULT_DELEGATION_BRIEF.objective,
    }));
    setTransferredFromOverview(false);
    setErrors({});
    setPrototypeSubmission(null);
  };

  const handleSelectTemplate = (template: WorkflowTemplateItem) => {
    if (!template.availableInMvp) return;
    setConfig((prev) => ({
      ...prev,
      templateId: template.id,
      objective:
        prev.objective.trim().length === 0 && template.defaultObjective
          ? template.defaultObjective
          : prev.objective,
    }));
    setErrors({});
    setPrototypeSubmission(null);
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = config.objective.trim();

    if (!trimmed) {
      setErrors({
        objective: "Enter a business objective before delegating a task.",
      });
      setPrototypeSubmission(null);
      return;
    }

    if (trimmed.length < 12) {
      setErrors({
        objective:
          "Provide at least 12 characters describing target accounts and report requirements.",
      });
      setPrototypeSubmission(null);
      return;
    }

    setErrors({});
    setPrototypeSubmission({
      workflowTitle: activeTemplate.title,
      config: { ...config, objective: trimmed },
      submittedAtLabel: new Date().toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
      }),
    });
  };

  return (
    <div className="mx-auto flex w-full max-w-[1280px] min-w-0 flex-col gap-6">
      {/* Studio Introduction Header */}
      <header className="flex flex-col justify-between gap-4 border-b border-border-default pb-5 sm:flex-row sm:items-end">
        <div className="min-w-0 max-w-2xl space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-brand-forest">
              AI Workspace · Structured Task Briefing
            </span>
            <span className="rounded-[4px] border border-border-default bg-surface-1 px-2 py-0.5 font-mono text-[10px] text-text-metadata">
              Prototype Delegation · POST /api/v1/tasks pending
            </span>
          </div>

          <h1 className="font-display text-[30px] font-medium leading-[1.15] tracking-[-0.02em] text-text-primary sm:text-[34px]">
            AI Workspace
          </h1>

          <p className="text-[13.5px] leading-relaxed text-text-secondary">
            Compose a research objective, define geographic and source
            boundaries, and review the Supervisor execution path and human
            approval checkpoints before delegating.
          </p>
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-2 self-start sm:self-auto">
          <Link
            to="/reports"
            className="inline-flex h-9 items-center rounded-[6px] border border-border-default bg-surface-elevated px-3 font-mono text-xs text-text-secondary transition-colors hover:border-border-interactive hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            Reports Library
          </Link>
          <Link
            to="/tasks"
            className="inline-flex h-9 items-center rounded-[6px] border border-border-interactive bg-surface-elevated px-3 font-mono text-xs font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            Execution Queue →
          </Link>
        </div>
      </header>

      {/* Primary Two-Column Briefing & Workforce Awareness Studio */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12 lg:items-start">
        <div className="min-w-0 lg:col-span-7 xl:col-span-8">
          <DelegationBriefForm
            workflowTitle={activeTemplate.title}
            config={config}
            errors={errors}
            prototypeSubmission={prototypeSubmission}
            transferredFromOverview={transferredFromOverview}
            onChange={handleFieldChange}
            onClearObjective={handleClearObjective}
            onLoadSampleBrief={handleLoadSampleBrief}
            onDismissTransferNotice={() => setTransferredFromOverview(false)}
            onDismissPrototypeNotice={() => setPrototypeSubmission(null)}
            onSubmit={handleSubmit}
          />
        </div>

        <div className="min-w-0 lg:col-span-5 xl:col-span-4">
          <WorkspaceWorkforceAwareness
            config={config}
            stages={planStages}
            estimatedDurationLabel={estimatedDurationLabel}
          />
        </div>
      </div>

      {/* Supervisor Execution Plan Preview */}
      <div
        id="supervisor-plan"
        className="scroll-mt-[var(--relay-anchor-offset,120px)]"
      >
        <SupervisorPlanPreview
          estimatedDurationLabel={estimatedDurationLabel}
          stages={planStages}
        />
      </div>

      {/* Workflow Templates Section */}
      <div
        id="workflow-templates"
        className="scroll-mt-[var(--relay-anchor-offset,120px)]"
      >
        <WorkflowTemplatesSection
          templates={WORKFLOW_TEMPLATES}
          selectedTemplateId={config.templateId}
          onSelectTemplate={handleSelectTemplate}
        />
      </div>
    </div>
  );
}
