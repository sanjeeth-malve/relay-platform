import { useEffect, useMemo, useRef } from "react";
import { StatusBadge } from "./StatusBadge";
import type { EvidenceSourceTag, ReportDetailRecord } from "../types/reports";
import { toSafeExternalUrl } from "../utils/executionStatus";

export interface ReportEvidencePanelProps {
  report: ReportDetailRecord;
  selectedCompanyId: string | null;
  selectedCitationId: string | null;
  onSelectCitation: (citationId: string) => void;
  onClearFilter: () => void;
}

const SOURCE_TAG_CLASSES: Record<EvidenceSourceTag, string> = {
  CRUSTDATA: "text-brand-forest border-brand-forest/30 bg-brand-forest/10",
  OLOSTEP: "text-text-primary border-border-interactive bg-surface-2",
  VERIFIER: "text-success border-success/30 bg-success/10",
  UNVERIFIED: "text-warning border-warning-border/45 bg-warning/10",
};

export function ReportEvidencePanel({
  report,
  selectedCompanyId,
  selectedCitationId,
  onSelectCitation,
  onClearFilter,
}: ReportEvidencePanelProps) {
  const selectedCitation = useMemo(
    () =>
      selectedCitationId
        ? (report.citations.find((c) => c.id === selectedCitationId) ?? null)
        : null,
    [report.citations, selectedCitationId],
  );

  const selectedCompany = useMemo(
    () =>
      selectedCompanyId
        ? (report.companies.find((c) => c.id === selectedCompanyId) ?? null)
        : null,
    [report.companies, selectedCompanyId],
  );

  const listRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    listRef.current?.scrollTo({ top: 0 });
  }, [selectedCitationId, selectedCompanyId]);

  const displayedCitations = useMemo(() => {
    if (selectedCitation) {
      const rest = report.citations.filter((c) => c.id !== selectedCitation.id);
      return [selectedCitation, ...rest];
    }
    if (selectedCompanyId) {
      return report.citations.filter(
        (c) => c.companyId === selectedCompanyId || c.companyId === "all",
      );
    }
    return report.citations;
  }, [report.citations, selectedCitation, selectedCompanyId]);

  const scopeTitle = selectedCitation
    ? `Citation ${selectedCitation.code} · ${selectedCitation.companyName}`
    : selectedCompany
      ? selectedCompany.name
      : "All Audited Sources";

  const hasActiveFilter = Boolean(selectedCitation || selectedCompany);

  return (
    <aside
      id="verification-evidence-panel"
      aria-label="Verification Evidence"
      className="flex w-full min-w-0 flex-col border-t border-border-default bg-surface-1 xl:h-[calc(100vh-195px)] xl:min-h-[500px] xl:max-h-[780px] xl:w-[320px] xl:shrink-0 xl:border-t-0 xl:border-l"
    >
      {/* Evidence Context Header */}
      <div className="shrink-0 border-b border-border-default p-4">
        <div className="flex items-center justify-between gap-2">
          <span className="font-mono text-[11px] font-semibold uppercase tracking-wider text-text-metadata">
            Verification Evidence
          </span>
          {hasActiveFilter && (
            <button
              type="button"
              onClick={onClearFilter}
              className="rounded-[var(--radius-badge)] font-mono text-[10px] text-brand-forest hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Show all ({report.citations.length})
            </button>
          )}
        </div>

        <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2">
          <h2 className="min-w-0 truncate text-[14px] font-semibold text-text-primary">
            {scopeTitle}
          </h2>
          {selectedCitation ? (
            <StatusBadge
              tone={
                selectedCitation.verificationState === "verified" ? "emerald" : "amber"
              }
              label={
                selectedCitation.verificationState === "verified"
                  ? "Verified"
                  : "Unverified"
              }
              showDot
              className="text-[10px]"
            />
          ) : selectedCompany ? (
            <StatusBadge
              tone={
                selectedCompany.verificationState === "verified" ? "emerald" : "amber"
              }
              label={
                selectedCompany.verificationState === "verified"
                  ? "Passed Audit ✓"
                  : "Has Open Gap"
              }
              showDot={false}
              className="text-[10px]"
            />
          ) : (
            <StatusBadge
              tone="neutral"
              label={`${report.verifiedCount} verified · ${report.unverifiedCount} unverified`}
              showDot={false}
              className="text-[10px]"
            />
          )}
        </div>
      </div>

      {/* Citations Stack */}
      <div
        ref={listRef}
        className="relay-subtle-scroll min-h-0 flex-1 space-y-3 overflow-y-auto p-4"
      >
        {displayedCitations.length === 0 ? (
          <div className="rounded-[var(--radius-control)] border border-border-default bg-canvas p-4 text-center">
            <p className="text-xs font-medium text-text-primary">
              No direct citations recorded for {selectedCompany?.name ?? "this filter"}.
            </p>
            <p className="mt-1 text-[11px] text-text-secondary">
              Cohort-wide records and other entity evidence remain available in the full
              set.
            </p>
            {hasActiveFilter && (
              <button
                type="button"
                onClick={onClearFilter}
                className="mt-3 inline-flex min-h-[30px] items-center rounded-[var(--radius-badge)] border border-border-interactive bg-surface-elevated px-2.5 py-1 font-mono text-[10.5px] font-medium text-brand-forest transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                Show all ({report.citations.length})
              </button>
            )}
          </div>
        ) : (
          displayedCitations.map((citation) => {
            const isSelected = citation.id === selectedCitationId;
            const isVerified = citation.verificationState === "verified";
            const safeUrl = toSafeExternalUrl(citation.url);

            return (
              <article
                key={citation.id}
                data-testid={`evidence-card-${citation.id}`}
                className={`rounded-[6px] border p-3 transition-colors ${
                  isSelected
                    ? "border-brand-forest bg-surface-2"
                    : isVerified
                      ? "border-border-default bg-canvas hover:border-border-interactive"
                      : "border-warning-border/45 bg-warning/5 hover:border-warning-border"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-1.5">
                  <div className="flex items-center gap-1.5">
                    <span
                      className={`rounded-[4px] border px-1.5 py-0 font-mono text-[10px] font-semibold tracking-wider ${SOURCE_TAG_CLASSES[citation.sourceTag]}`}
                    >
                      [{citation.sourceTag}]
                    </span>
                    <button
                      type="button"
                      onClick={() => onSelectCitation(citation.id)}
                      aria-pressed={isSelected}
                      className="rounded-[var(--radius-badge)] font-mono text-[10px] font-medium text-text-secondary hover:text-brand-forest focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                    >
                      {citation.code}
                    </button>
                  </div>

                  <StatusBadge
                    tone={isVerified ? "emerald" : "amber"}
                    label={isVerified ? "Verified" : "Unverified"}
                    showDot
                    className="px-1.5 py-0 text-[10px]"
                  />
                </div>

                <h3 className="mt-2 text-xs font-semibold leading-snug text-text-primary">
                  {citation.sourceName}
                </h3>

                <p className="mt-1 text-xs leading-relaxed text-text-secondary">
                  {citation.summary}
                </p>

                <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 border-t border-border-default pt-2 font-mono text-[10px]">
                  <span className="text-text-metadata tabular-nums">
                    {citation.companyName} · {citation.collectedAt}
                  </span>

                  {safeUrl ? (
                    <a
                      href={safeUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      aria-label={`Open ${citation.sourceName} in a new tab`}
                      className="inline-flex max-w-full items-center gap-1 text-brand-forest hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                    >
                      <span className="max-w-[140px] truncate">{safeUrl}</span>
                      <span aria-hidden="true">↗</span>
                    </a>
                  ) : (
                    <span className="text-text-metadata">Source URL omitted</span>
                  )}
                </div>
              </article>
            );
          })
        )}
      </div>

      {/* Audit Telemetry Footer */}
      <div className="mt-auto shrink-0 border-t border-border-default bg-surface-1 p-4">
        <div className="flex items-center justify-between gap-2">
          <span className="font-mono text-[11px] font-semibold uppercase tracking-wider text-text-metadata">
            Coverage Score
          </span>
          <div className="flex items-center gap-1.5 font-mono text-sm font-semibold text-success tabular-nums">
            <span aria-hidden="true" className="h-2 w-2 rounded-full bg-success" />
            <span>{report.confidenceScoreLabel}</span>
          </div>
        </div>
        <p className="mt-1 font-mono text-[10px] leading-relaxed text-text-metadata">
          Rubric citation coverage only (not certainty; inspect {report.unverifiedCount}{" "}
          open {report.unverifiedCount === 1 ? "gap" : "gaps"} above). GET
          /api/v1/reports/{"{id}"}/evidence pending.
        </p>
      </div>
    </aside>
  );
}
