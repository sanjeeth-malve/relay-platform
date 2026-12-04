import { Link } from "react-router";
import { useAuthRole } from "../app/roleContext";
import { EmptyState } from "../components/EmptyState";
import { FinancialSummaryCard } from "../components/FinancialSummaryCard";
import { MoneyAmount } from "../components/MoneyAmount";
import { PageHeader } from "../components/PageHeader";
import { SectionHeader } from "../components/SectionHeader";
import { StatusBadge } from "../components/StatusBadge";
import { SurfaceCard } from "../components/SurfaceCard";
import { useWorkspaceShell } from "../context/WorkspaceShellContext";
import type { MonthlyCloseStepState } from "../types/shell";
import { findStateByCode } from "../utils/onboardingValidation";

const STEP_STYLE: Record<
  MonthlyCloseStepState,
  {
    container: string;
    marker: string;
    label: string;
  }
> = {
  completed: {
    container: "border-section-sage-border bg-section-sage/45",
    marker: "border-success bg-success text-on-accent",
    label: "text-text-primary",
  },
  in_progress: {
    container: "border-section-mist-border bg-section-mist/60",
    marker: "border-info bg-info text-on-accent",
    label: "text-text-primary",
  },
  waiting_review: {
    container: "border-warning-border/55 bg-section-clay/55",
    marker: "border-warning bg-warning text-on-accent",
    label: "text-text-primary",
  },
  pending: {
    container: "border-border-default bg-surface-1",
    marker: "border-border-interactive bg-surface-elevated text-text-metadata",
    label: "text-text-secondary",
  },
};

const CLOSE_BADGE_TONE = {
  waiting_approval: "warning",
  completed: "success",
  queued: "neutral",
} as const;

/**
 * Stage 1 Overview Dashboard (`/app`).
 *
 * Designed for small Indian business owners managing Monthly Close rather than
 * technical AI orchestration. Renders clearly labeled static demonstration
 * fixtures until Phase 1/2 backend APIs are connected.
 */
export function DashboardPage() {
  const {
    hasAuthProvider,
    authStatus,
    isDevOrMockMode,
    user,
    selectedOrganization,
    onboardingWelcomeMessage,
    dismissOnboardingWelcome,
  } = useAuthRole();
  const { businessProfile, activePeriodOption, snapshot } = useWorkspaceShell();

  const liveClient = selectedOrganization ?? user?.client ?? null;
  const isLiveAuthenticatedWorkspace =
    hasAuthProvider &&
    authStatus === "authenticated" &&
    !isDevOrMockMode &&
    liveClient !== null;

  if (isLiveAuthenticatedWorkspace && liveClient) {
    const stateLabel =
      findStateByCode(liveClient.state_code)?.name ?? liveClient.state_code;
    const taxBadgeLabel = liveClient.gstin
      ? `GSTIN ${liveClient.gstin}`
      : "Non-GST Business";

    return (
      <div className="mx-auto flex w-full max-w-[1280px] min-w-0 flex-col gap-6 pb-10 sm:gap-7">
        {onboardingWelcomeMessage && (
          <div
            role="status"
            className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-panel)] border border-success/35 bg-success/10 px-4 py-3 text-xs text-success"
          >
            <span className="font-medium">{onboardingWelcomeMessage}</span>
            <button
              type="button"
              onClick={dismissOnboardingWelcome}
              className="underline font-medium"
            >
              Dismiss
            </button>
          </div>
        )}

        <PageHeader
          eyebrow={`Workspace · ${activePeriodOption.label}`}
          title={liveClient.name}
          description={`Live business workspace (${stateLabel} · ${liveClient.business_type} · ${liveClient.filing_frequency}). Standard Chart of Accounts and your current period are initialized with zero transactions yet.`}
          badge={<StatusBadge tone="success" label={taxBadgeLabel} showDot={false} />}
          actions={
            <>
              <Link
                to="/bookkeeping"
                className="inline-flex h-10 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3.5 text-xs font-medium text-text-primary shadow-[var(--shadow-control)] transition-colors whitespace-nowrap hover:bg-surface-hover sm:h-9"
              >
                Open Bookkeeping
              </Link>
              <Link
                to="/documents"
                className="inline-flex h-10 items-center gap-1.5 rounded-[var(--radius-control)] border border-accent-sage bg-accent-sage px-3.5 text-xs font-medium text-on-accent shadow-[var(--shadow-control)] transition-colors whitespace-nowrap hover:border-accent-sage-hover hover:bg-accent-sage-hover sm:h-9"
              >
                <span>+ Upload Bills</span>
              </Link>
            </>
          }
        />

        <EmptyState
          badgeLabel="Newly Initialized Workspace · ₹0.00 Activity"
          title={`No invoices or bank transactions recorded yet for ${liveClient.name}`}
          description="Your business workspace is active with your default Indian Chart of Accounts and an open current period. Upload your first invoice, expense bill, or bank statement to start real bookkeeping."
          actions={
            <>
              <Link
                to="/documents"
                className="inline-flex h-10 items-center rounded-[var(--radius-control)] border border-accent-sage bg-accent-sage px-4 text-xs font-medium text-on-accent shadow-[var(--shadow-control)]"
              >
                Upload Bills &amp; Statements
              </Link>
              <Link
                to="/tax"
                className="inline-flex h-10 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-4 text-xs font-medium text-text-primary"
              >
                View Tax Workspace
              </Link>
            </>
          }
        />
      </div>
    );
  }

  const closeBadgeTone = CLOSE_BADGE_TONE[snapshot.closeStatus];

  return (
    <div className="mx-auto flex w-full max-w-[1280px] min-w-0 flex-col gap-6 pb-10 sm:gap-7">
      {/* Page Title, Accounting Period & Explicit Demonstration Boundary */}
      <PageHeader
        eyebrow={`Monthly Close · ${activePeriodOption.label}`}
        title={`${snapshot.periodDisplayName} Financial Overview`}
        description={`Bookkeeping progress, INR financial totals, and confirmation items for ${businessProfile.organizationName} (${businessProfile.stateName} · ${businessProfile.filingFrequencyLabel}).`}
        badge={
          <StatusBadge
            tone="neutral"
            label="Demonstration Fixture · Not Live API Data"
            showDot={false}
          />
        }
        actions={
          <>
            <Link
              to="/activity"
              className="inline-flex h-10 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3.5 text-xs font-medium text-text-primary shadow-[var(--shadow-control)] transition-colors whitespace-nowrap hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:h-9"
            >
              View Audit Trail
            </Link>
            <Link
              to="/documents"
              className="inline-flex h-10 items-center gap-1.5 rounded-[var(--radius-control)] border border-accent-sage bg-accent-sage px-3.5 text-xs font-medium text-on-accent shadow-[var(--shadow-control)] transition-colors whitespace-nowrap hover:border-accent-sage-hover hover:bg-accent-sage-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:h-9"
            >
              <span>+ Upload Bills</span>
            </Link>
          </>
        }
      />

      {/* Compact Fiscal & Snapshot Metadata Strip */}
      <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px] text-text-metadata">
        <span>
          {activePeriodOption.fiscalQuarterLabel} · {businessProfile.legalTypeLabel} ·
          State Code {businessProfile.stateCode}
        </span>
        <span>{snapshot.lastUpdatedLabel}</span>
      </div>

      {/* Monthly Close Status Section */}
      <SurfaceCard
        title="Monthly Close Status"
        subtitle={snapshot.closeSummary}
        surface={snapshot.closeStatus === "completed" ? "sage" : "mist"}
        titleAddon={
          <StatusBadge tone={closeBadgeTone} label={snapshot.closeStatusLabel} />
        }
        action={
          <Link
            to={snapshot.pendingReviewCount > 0 ? "/reviews" : "/activity"}
            className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 font-mono text-[11px] font-medium text-text-primary shadow-[var(--shadow-control)] transition-colors whitespace-nowrap hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            {snapshot.pendingReviewCount > 0
              ? `Resolve ${snapshot.pendingReviewCount} Reviews →`
              : "Close Timeline →"}
          </Link>
        }
      >
        <ol className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
          {snapshot.steps.map((step, index) => {
            const style = STEP_STYLE[step.state];
            return (
              <li
                key={step.id}
                className={`flex min-w-0 items-start gap-2.5 rounded-[var(--radius-control)] border p-3 ${style.container}`}
              >
                <span
                  aria-hidden="true"
                  className={`mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border font-mono text-[10px] font-semibold ${style.marker}`}
                >
                  {step.state === "completed" ? "✓" : index + 1}
                </span>
                <div className="min-w-0 space-y-0.5">
                  <p className={`text-xs font-semibold leading-snug ${style.label}`}>
                    {step.label}
                  </p>
                  <p className="text-[11.5px] leading-snug text-text-secondary">
                    {step.detail}
                  </p>
                </div>
              </li>
            );
          })}
        </ol>
      </SurfaceCard>

      {!snapshot.hasData ? (
        <EmptyState
          badgeLabel={`Period ${snapshot.periodId} · No Documents`}
          title={`No financial records added for ${snapshot.periodDisplayName}`}
          description="Upload supplier bills, sales invoices, or your monthly bank statement to start automated validation, matching, and monthly close preparation."
          actions={
            <>
              <Link
                to="/documents"
                className="inline-flex h-10 items-center rounded-[var(--radius-control)] border border-accent-sage bg-accent-sage px-4 text-xs font-medium text-on-accent shadow-[var(--shadow-control)] transition-colors hover:bg-accent-sage-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                Upload Bills &amp; Statements
              </Link>
              <Link
                to="/bookkeeping"
                className="inline-flex h-10 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-4 text-xs font-medium text-text-primary shadow-[var(--shadow-control)] transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                Open Bookkeeping
              </Link>
            </>
          }
        />
      ) : (
        <>
          {/* 4 INR Financial Summary Cards */}
          <section aria-labelledby="financial-summary-heading" className="space-y-3">
            <SectionHeader
              title="Financial Summary (INR)"
              description="Provisional and verified ledger totals formatted in Indian Rupees using tabular Decimal precision."
              countLabel="Demo Figures"
              action={
                <Link
                  to="/reports"
                  className="font-mono text-xs font-medium text-brand-forest hover:underline focus-visible:rounded-[3px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                >
                  Monthly P&amp;L →
                </Link>
              }
            />
            <h2 id="financial-summary-heading" className="sr-only">
              Financial Summary Cards
            </h2>

            <div className="grid min-w-0 grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
              {snapshot.metrics.map((metric) => (
                <FinancialSummaryCard key={metric.id} metric={metric} />
              ))}
            </div>
          </section>

          {/* Main Asymmetric Grid: Items Requiring Attention + Document Upload & Activity */}
          <div className="grid min-w-0 grid-cols-1 gap-6 lg:grid-cols-12 lg:items-start">
            {/* Left Column: Items Requiring Attention + Document Upload Entry */}
            <div className="flex min-w-0 flex-col gap-6 lg:col-span-7">
              <SurfaceCard
                title="Items Requiring Your Attention"
                subtitle="Judgment calls flagged by deterministic rules where human confirmation unblocks Monthly Close."
                surface={snapshot.attentionItems.length > 0 ? "clay" : 1}
                titleAddon={
                  <StatusBadge
                    tone={snapshot.attentionItems.length > 0 ? "warning" : "success"}
                    label={
                      snapshot.attentionItems.length > 0
                        ? `${snapshot.attentionItems.length} pending`
                        : "All clear"
                    }
                  />
                }
                action={
                  <Link
                    to="/reviews"
                    className="font-mono text-xs font-medium text-brand-forest hover:underline focus-visible:rounded-[3px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                  >
                    Open Review Queue →
                  </Link>
                }
              >
                {snapshot.attentionItems.length === 0 ? (
                  <EmptyState
                    badgeLabel="Zero Exceptions"
                    title="No pending review items for this period"
                    description={`All uploaded bills and bank entries for ${snapshot.periodDisplayName} passed deterministic validation and human checks.`}
                    className="py-6"
                  />
                ) : (
                  <ul className="space-y-3">
                    {snapshot.attentionItems.map((item) => (
                      <li
                        key={item.id}
                        className="flex flex-col justify-between gap-3 rounded-[var(--radius-control)] border border-border-default bg-surface-elevated p-3.5 shadow-[var(--shadow-control)] sm:flex-row sm:items-start"
                      >
                        <div className="min-w-0 space-y-1.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <StatusBadge
                              tone={item.severity === "danger" ? "danger" : "warning"}
                              label={item.kindLabel}
                            />
                            {item.amountInr && (
                              <MoneyAmount
                                amount={item.amountInr}
                                className="text-xs font-semibold"
                              />
                            )}
                          </div>
                          <h3 className="text-[13.5px] font-semibold leading-snug text-text-primary">
                            {item.title}
                          </h3>
                          <p className="text-xs leading-relaxed text-text-secondary">
                            {item.explanation}
                          </p>
                        </div>

                        <Link
                          to={item.targetPath}
                          className="inline-flex h-9 shrink-0 items-center justify-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 px-3 font-mono text-xs font-medium text-text-primary transition-colors whitespace-nowrap hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:self-center"
                        >
                          {item.actionLabel} →
                        </Link>
                      </li>
                    ))}
                  </ul>
                )}
              </SurfaceCard>

              {/* Dedicated Document Upload Entry Point */}
              <SurfaceCard
                title="Add Bills, Invoices & Bank Statements"
                subtitle="Send photos or PDFs directly to your monthly folder for reading, GSTIN verification, and ledger posting."
                surface="elevated"
              >
                <div className="flex flex-col justify-between gap-4 rounded-[var(--radius-control)] border border-dashed border-border-interactive/65 bg-surface-1 p-4 sm:flex-row sm:items-center">
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-text-metadata">
                      <span>Accepted: Invoice Photos · PDFs · Bank CSV/PDF</span>
                    </div>
                    <p className="text-[13px] font-medium text-text-primary">
                      {snapshot.documentsProcessedCount} documents recorded for{" "}
                      {snapshot.periodDisplayName}
                    </p>
                    <p className="text-xs text-text-secondary">
                      Direct multipart file upload (`POST /api/v1/documents`) will connect
                      in Stage 2.
                    </p>
                  </div>

                  <Link
                    to="/documents"
                    className="inline-flex h-10 shrink-0 items-center justify-center gap-1.5 rounded-[var(--radius-control)] border border-accent-sage bg-accent-sage px-4 text-xs font-medium text-on-accent shadow-[var(--shadow-control)] transition-colors whitespace-nowrap hover:bg-accent-sage-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                  >
                    <span>Go to Documents</span>
                    <span aria-hidden="true">→</span>
                  </Link>
                </div>
              </SurfaceCard>
            </div>

            {/* Right Column: Recent Activity & Services Rollout Boundary */}
            <div className="flex min-w-0 flex-col gap-6 lg:col-span-5">
              <SurfaceCard
                title="Recent Activity & Audit Log"
                subtitle="Chronological milestones recorded for this accounting period."
                surface={1}
                action={
                  <Link
                    to="/activity"
                    className="font-mono text-xs font-medium text-brand-forest hover:underline focus-visible:rounded-[3px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                  >
                    Full Log →
                  </Link>
                }
              >
                <ol className="divide-y divide-border-default">
                  {snapshot.recentActivity.map((entry) => (
                    <li key={entry.id} className="space-y-1.5 py-3 first:pt-0 last:pb-0">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <StatusBadge status={entry.status} label={entry.categoryLabel} />
                        <span className="font-mono text-[10.5px] text-text-metadata">
                          {entry.timestampLabel}
                        </span>
                      </div>
                      <p className="text-xs leading-relaxed text-text-primary">
                        {entry.description}
                      </p>
                    </li>
                  ))}
                </ol>
              </SurfaceCard>

              <SurfaceCard
                title="Firm Services Roadmap"
                subtitle="RELAY opens services sequentially from verified bookkeeping data."
                surface={2}
              >
                <ul className="space-y-2 text-xs">
                  <li className="flex items-center justify-between gap-2 rounded-[var(--radius-control)] border border-section-sage-border bg-surface-elevated px-3 py-2">
                    <span className="font-medium text-text-primary">
                      1. Bookkeeping &amp; Monthly Close
                    </span>
                    <StatusBadge tone="success" label="Active Focus" />
                  </li>
                  <li className="flex items-center justify-between gap-2 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 py-2 text-text-secondary">
                    <span>2–3. Tax Filing &amp; Compliance</span>
                    <span className="font-mono text-[10.5px] text-text-metadata">
                      Phase 3
                    </span>
                  </li>
                  <li className="flex items-center justify-between gap-2 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 py-2 text-text-secondary">
                    <span>4–6. Claims, Hiring &amp; Support</span>
                    <span className="font-mono text-[10.5px] text-text-metadata">
                      Phases 4–6
                    </span>
                  </li>
                </ul>
              </SurfaceCard>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
