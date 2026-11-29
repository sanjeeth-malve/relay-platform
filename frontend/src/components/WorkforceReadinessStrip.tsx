import { Link } from "react-router";
import { AI_WORKFORCE_UNITS } from "../data/teamMock";
import { getWorkerIdentity } from "../utils/workerIdentity";
import { WorkerIdentityIcon } from "./TeamIcons";

/**
 * Section B — Workforce Readiness (`/`).
 * Framed in Soft Sage (#DCE5D7) to show RELAY's coordinated AI specialist stages
 * derived strictly from AI_WORKFORCE_UNITS (no invented workers or live availability).
 */
export function WorkforceReadinessStrip() {
  const supervisor = AI_WORKFORCE_UNITS.find(
    (unit) => unit.stageId === "supervisor",
  );
  const workerStages = AI_WORKFORCE_UNITS.filter(
    (unit) => unit.stageId !== "supervisor",
  );

  return (
    <section
      aria-labelledby="workforce-readiness-heading"
      className="overflow-hidden rounded-[var(--radius-panel)] border border-section-sage-border bg-section-sage shadow-[var(--shadow-control)]"
    >
      {/* Band Header */}
      <div className="flex flex-col gap-3 border-b border-section-sage-border px-4 py-4 sm:flex-row sm:items-end sm:justify-between sm:px-6">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] font-medium uppercase tracking-[0.12em] text-text-metadata">
            <span>Workforce Readiness</span>
            {supervisor && (
              <>
                <span aria-hidden="true">·</span>
                <span className="inline-flex items-center gap-1 text-brand-forest">
                  <WorkerIdentityIcon
                    stageId={supervisor.stageId}
                    className="h-3 w-3"
                  />
                  <span>{supervisor.name}</span>
                </span>
              </>
            )}
          </div>
          <h2
            id="workforce-readiness-heading"
            className="mt-1 font-serif text-[22px] leading-snug tracking-[-0.01em] text-text-primary sm:text-[24px]"
          >
            Specialized AI Workers in Coordinated Sequence
          </h2>
          {supervisor && (
            <p className="mt-1 max-w-2xl text-xs leading-relaxed text-text-secondary">
              {supervisor.architectureRole}
            </p>
          )}
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-3 font-mono text-[11px]">
          <Link
            to="/team"
            className="rounded-[var(--radius-badge)] font-medium text-accent-sage transition-colors hover:text-accent-sage-hover hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring whitespace-nowrap"
          >
            Workforce directory →
          </Link>
        </div>
      </div>

      {/* Connected Capability Tiles */}
      <ol className="grid grid-cols-1 gap-3 p-4 sm:grid-cols-2 sm:p-5 lg:grid-cols-5">
        {workerStages.map((unit) => {
          const identity = getWorkerIdentity(unit.stageId);
          return (
            <li key={unit.id} className="min-w-0">
              <Link
                to="/team#ai-workforce-units"
                className={`group flex h-full flex-col justify-between gap-3 rounded-[var(--radius-control)] border border-section-sage-border bg-surface-elevated p-3.5 shadow-[var(--shadow-control)] transition-[border-color,box-shadow,transform] duration-150 hover:border-border-strong hover:shadow-[var(--shadow-surface)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring motion-reduce:transition-none ${identity.topRuleClass}`}
              >
                <div>
                  <div className="flex flex-wrap items-center justify-between gap-1.5 font-mono text-[10px]">
                    <span className="inline-flex items-center gap-1 font-semibold tracking-wider text-accent-sage">
                      <WorkerIdentityIcon
                        stageId={unit.stageId}
                        className="h-3 w-3 shrink-0"
                      />
                      <span>{unit.stageCode}</span>
                    </span>
                    <span
                      className={`rounded-[var(--radius-badge)] border px-1.5 py-0.5 tabular-nums whitespace-nowrap ${
                        unit.isActiveNow
                          ? "border-info/30 bg-info/10 text-info"
                          : unit.hasWaitingApproval
                            ? "border-warning-border/40 bg-warning/10 text-warning"
                            : "border-border-default bg-surface-1 text-text-metadata"
                      }`}
                    >
                      {unit.statusLabel}
                    </span>
                  </div>

                  <div className="mt-2.5 flex items-center justify-between gap-1.5">
                    <h3 className="text-[13px] font-semibold leading-snug text-text-primary transition-colors group-hover:text-accent-sage">
                      {identity.canonicalName}
                    </h3>
                  </div>

                  <span
                    className={`mt-1 inline-block rounded-[3px] border px-1.5 py-0 font-mono text-[9.5px] font-medium uppercase tracking-wider ${identity.categoryBadgeClass}`}
                  >
                    {identity.categoryLabel}
                  </span>

                  <p className="mt-1.5 text-xs leading-relaxed text-text-secondary">
                    {unit.specialization}
                  </p>
                </div>

                <div className="border-t border-border-default pt-2 font-mono text-[10px] text-text-metadata">
                  {unit.allowedTools.length > 0 ? (
                    <span className="block truncate text-text-secondary">
                      {unit.allowedTools.join(" · ")}
                    </span>
                  ) : (
                    <span>Internal rubric / audit only</span>
                  )}
                </div>
              </Link>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
