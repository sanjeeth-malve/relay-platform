import type {
  WorkflowTemplateId,
  WorkflowTemplateItem,
} from "../types/workspace";
import { StatusBadge } from "./StatusBadge";

export interface WorkflowTemplatesSectionProps {
  templates: readonly WorkflowTemplateItem[];
  selectedTemplateId: WorkflowTemplateId;
  onSelectTemplate: (template: WorkflowTemplateItem) => void;
}

/**
 * Workflow Templates Picker (#workflow-templates).
 * Preserves MVP guard keeping Sales Prospect Research active and Post-MVP templates clearly marked deferred.
 */
export function WorkflowTemplatesSection({
  templates,
  selectedTemplateId,
  onSelectTemplate,
}: WorkflowTemplatesSectionProps) {
  return (
    <section
      aria-label="Workflow Templates"
      className="flex flex-col gap-3 rounded-[8px] border border-border-default bg-surface-1 p-4 shadow-[var(--shadow-control)] sm:p-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-default pb-3">
        <div>
          <span className="font-mono text-[10px] font-medium uppercase tracking-[0.08em] text-text-metadata">
            Workflow Catalog
          </span>
          <h2 className="font-display text-[20px] font-medium leading-tight text-text-primary">
            Workflow Templates
          </h2>
        </div>
        <span className="font-mono text-[11px] text-text-metadata">
          Presets configure Supervisor graph &amp; allowed tools
        </span>
      </div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        {templates.map((template) => {
          const isSelected = selectedTemplateId === template.id;
          const isMvpAvailable = template.availableInMvp;

          return (
            <button
              key={template.id}
              type="button"
              disabled={!isMvpAvailable}
              aria-pressed={isSelected}
              onClick={() => {
                if (isMvpAvailable) onSelectTemplate(template);
              }}
              className={`flex flex-col justify-between rounded-[8px] border p-4 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                isSelected
                  ? "border-brand-forest bg-section-sage/55 shadow-[var(--shadow-control)]"
                  : isMvpAvailable
                    ? "border-border-default bg-surface-elevated hover:border-border-interactive"
                    : "cursor-not-allowed border-border-default/80 bg-surface-2/60 opacity-75"
              }`}
            >
              <div className="flex flex-col gap-2">
                <div className="flex items-start justify-between gap-2">
                  <span className="text-[14.5px] font-semibold leading-snug text-text-primary">
                    {template.title}
                  </span>
                  {isMvpAvailable ? (
                    <StatusBadge
                      tone="emerald"
                      label={isSelected ? "Active MVP" : "MVP Ready"}
                      showDot={isSelected}
                      className="shrink-0 text-[10px]"
                    />
                  ) : (
                    <StatusBadge
                      tone="neutral"
                      label="Post-MVP"
                      showDot={false}
                      className="shrink-0 text-[10px]"
                    />
                  )}
                </div>

                <p className="text-xs leading-relaxed text-text-secondary">
                  {template.description}
                </p>
              </div>

              <div
                className={`mt-3.5 flex items-center justify-between border-t border-border-default pt-2.5 font-mono text-[10.5px] ${
                  isSelected ? "font-medium text-brand-forest" : "text-text-metadata"
                }`}
              >
                <span>{template.workerCountLabel}</span>
                <span>
                  {isMvpAvailable ? template.durationLabel : "Deferred"}
                </span>
              </div>
            </button>
          );
        })}
      </div>
    </section>
  );
}
