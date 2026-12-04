import { StatusBadge } from "./StatusBadge";

/**
 * Section D: Evidence Quality & Epistemic Verification Legend for Stage 2.4 Reports Library.
 * Clarifies Verified vs Verified w/ Gaps, Confidence Score boundaries, and Task-Report Integrity rules.
 */
export function ReportVerificationLegend() {
  return (
    <section
      aria-label="Evidence quality and verification guide"
      className="rounded-[8px] border border-border-default bg-surface-1 p-5 shadow-[var(--shadow-control)] sm:p-6"
    >
      <div className="flex flex-col justify-between gap-2 border-b border-border-default pb-4 sm:flex-row sm:items-end">
        <div className="space-y-1">
          <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-text-metadata">
            Verification Methodology · Epistemic Standards
          </span>
          <h2 className="font-display text-[21px] font-medium leading-tight text-text-primary">
            Evidence Quality &amp; Verification Status Guide
          </h2>
        </div>

        <span className="font-mono text-[10.5px] text-text-metadata">
          Claims separated from observed sources inside each report
        </span>
      </div>

      <div className="mt-4 grid grid-cols-1 gap-3.5 md:grid-cols-3">
        <div className="rounded-[8px] border border-border-default bg-surface-elevated p-4">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-[13.5px] font-semibold text-text-primary">
              Verified Deliverables
            </h3>
            <StatusBadge tone="emerald" label="Verified" showDot={false} />
          </div>
          <p className="mt-2 text-xs leading-relaxed text-text-secondary">
            Key company signals and metrics trace back to audited Crustdata or Olostep
            records with zero unresolved unverified citations.
          </p>
        </div>

        <div className="rounded-[8px] border border-border-default bg-surface-elevated p-4">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-[13.5px] font-semibold text-text-primary">
              Verified with Gaps
            </h3>
            <StatusBadge tone="amber" label="Verified w/ Gaps" showDot />
          </div>
          <p className="mt-2 text-xs leading-relaxed text-text-secondary">
            Core firmographics are audited, while unverified third-party estimates or
            private figures are explicitly quarantined under Section 08 (Information Gaps)
            with qualification guidance.
          </p>
        </div>

        <div className="rounded-[8px] border border-border-default bg-surface-elevated p-4">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-[13.5px] font-semibold text-text-primary">
              Coverage Score Caveat
            </h3>
            <StatusBadge tone="info" label="Not Certainty" showDot={false} />
          </div>
          <p className="mt-2 text-xs leading-relaxed text-text-secondary">
            Reported confidence/coverage percentages summarize verification pass ratios
            over audited rubric fields. They do{" "}
            <strong className="font-medium text-text-primary">not</strong> imply factual
            certainty or override unverified gaps.
          </p>
        </div>
      </div>
    </section>
  );
}
