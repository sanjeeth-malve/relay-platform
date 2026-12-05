import { useState } from "react";
import type { AuthorizedToolInfo } from "../types/settings";
import { StatusBadge } from "./StatusBadge";

export function SettingsPoliciesPanel() {
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-text-metadata">
          Server-Enforced Approval &amp; Isolation Policies
        </h2>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-4 py-2.5 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge tone="emerald" label="Backend Enforced" showDot={false} />
          <span className="text-text-secondary">
            These invariants are enforced deterministically on every FastAPI route, Tool
            Executor call, and background worker task.
          </span>
        </div>
      </div>

      <div className="divide-y divide-border-default rounded-[var(--radius-control)] border border-border-default bg-surface-1">
        <div className="flex flex-col justify-between gap-3 p-4 sm:flex-row sm:items-center">
          <div className="min-w-0 space-y-0.5">
            <span className="block text-[13px] font-medium text-text-primary">
              Consequential Action Approval Gates
            </span>
            <p className="text-xs text-text-secondary">
              Posting approved invoices/expenses, closing financial periods, and
              submitting GSTR-1/GSTR-3B returns require reviewer approval in the Review
              Queue before finalization.
            </p>
          </div>
          <StatusBadge
            tone="emerald"
            label="Active"
            showDot={false}
            className="self-start sm:self-auto"
          />
        </div>

        <div className="flex flex-col justify-between gap-3 p-4 sm:flex-row sm:items-center">
          <div className="min-w-0 space-y-0.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[13px] font-medium text-text-primary">
                Centralized Tool Executor &amp; Tenant Isolation
              </span>
              <span className="rounded-[4px] border border-border-default bg-canvas px-1.5 py-0.5 font-mono text-[10px] text-text-metadata">
                LOCKED INVARIANT
              </span>
            </div>
            <p className="text-xs text-text-secondary">
              Authenticated clients remain locked to their PostgreSQL{" "}
              <code className="font-mono">organization_id</code>; staff switching requires
              verified <code className="font-mono">staff_organization_memberships</code>.
            </p>
          </div>
          <StatusBadge
            tone="emerald"
            label="Always Enforced"
            showDot={false}
            className="self-start sm:self-auto"
          />
        </div>

        <div className="flex flex-col justify-between gap-3 p-4 sm:flex-row sm:items-center">
          <div className="min-w-0 space-y-0.5">
            <span className="block text-[13px] font-medium text-text-primary">
              Permitted Domain Scope
            </span>
            <p className="text-xs text-text-secondary">
              Only Bookkeeping (<code className="font-mono">monthly_close</code>) and
              Indian GST Tax Filing (<code className="font-mono">gst_return_prep</code>)
              workflows are accepted by API routes, Supervisor, and worker claims.
            </p>
          </div>
          <StatusBadge
            tone="neutral"
            label="2 Active Domains"
            showDot={false}
            className="self-start sm:self-auto"
          />
        </div>
      </div>
    </div>
  );
}

export interface SettingsToolsPanelProps {
  tools: readonly AuthorizedToolInfo[];
}

export function SettingsToolsPanel({ tools }: SettingsToolsPanelProps) {
  const [expandedToolId, setExpandedToolId] = useState<string | null>(null);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-text-metadata">
          Authorized Bookkeeping &amp; Tax Tools (Runtime Inventory)
        </h2>
        <span className="font-mono text-[10px] text-text-metadata">
          No API keys or secrets are stored in the frontend
        </span>
      </div>

      <div className="divide-y divide-border-default overflow-hidden rounded-[var(--radius-control)] border border-border-default bg-surface-1">
        {tools.map((tool) => {
          const isExpanded = expandedToolId === tool.id;
          return (
            <div key={tool.id} className="p-4">
              <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">
                <div className="flex min-w-0 items-start gap-3">
                  <div
                    aria-hidden="true"
                    className="flex h-9 w-9 shrink-0 items-center justify-center rounded-[var(--radius-control)] border border-border-default bg-canvas font-mono text-xs font-semibold text-brand-forest"
                  >
                    {tool.shortCode}
                  </div>
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[13px] font-medium text-text-primary">
                        {tool.name}
                      </span>
                      <span className="font-mono text-[10px] text-text-metadata">
                        {tool.versionLabel}
                      </span>
                    </div>
                    <p className="text-xs text-text-secondary">{tool.purpose}</p>
                  </div>
                </div>

                <div className="flex shrink-0 flex-wrap items-center gap-2 self-start sm:self-auto">
                  <StatusBadge tone="emerald" label={tool.statusLabel} showDot={false} />
                  <button
                    type="button"
                    aria-expanded={isExpanded}
                    onClick={() => setExpandedToolId(isExpanded ? null : tool.id)}
                    className="inline-flex min-h-[28px] items-center rounded-[var(--radius-badge)] border border-border-interactive bg-surface-elevated px-2.5 py-0.5 font-mono text-[11px] font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                  >
                    {isExpanded ? "Hide Governance" : "Inspect"}
                  </button>
                </div>
              </div>

              {isExpanded && (
                <div className="mt-3 rounded-[var(--radius-badge)] border border-border-default bg-canvas p-3 text-xs">
                  <p className="text-text-secondary">{tool.governanceNote}</p>
                  <div className="mt-2 flex flex-wrap items-center gap-1.5">
                    <span className="font-mono text-[10px] uppercase tracking-wider text-text-metadata">
                      Tool Executor Scope:
                    </span>
                    {tool.allowedToolNames.map((toolName) => (
                      <code
                        key={toolName}
                        className="rounded-[4px] border border-border-default bg-surface-1 px-1.5 py-0.5 font-mono text-[10.5px] text-text-primary"
                      >
                        {toolName}
                      </code>
                    ))}
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
