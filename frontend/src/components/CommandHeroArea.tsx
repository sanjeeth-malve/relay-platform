import { useState, type FormEvent, type KeyboardEvent } from "react";
import { useNavigate } from "react-router";
import { DEFAULT_DELEGATION_BRIEF } from "../data/workspacePresets";

/**
 * Section A — Command Centre Hero (`/`).
 * Open, full-width Warm Chalk editorial composition with elevated off-white
 * composer and focused Deep Forest primary CTA.
 */
export function CommandHeroArea() {
  const navigate = useNavigate();
  const [brief, setBrief] = useState("");

  const trimmed = brief.trim();

  const submitToWorkspace = () => {
    navigate("/workspace", {
      state: trimmed ? { objectiveDraft: trimmed } : undefined,
    });
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    submitToWorkspace();
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault();
      submitToWorkspace();
    }
  };

  return (
    <section
      aria-labelledby="command-centre-heading"
      className="w-full pt-3 pb-1 sm:pt-7 sm:pb-2 lg:pt-9"
    >
      {/* 1. Small editorial label */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="inline-flex items-center gap-2 font-mono text-[10px] font-medium uppercase tracking-[0.14em] text-text-metadata">
          <span
            aria-hidden="true"
            className="h-1.5 w-1.5 rounded-full bg-brand-forest"
          />
          <span>AI Operations Command Centre</span>
        </div>
        <span className="font-mono text-[10px] uppercase tracking-wider text-text-metadata">
          Sales Prospect Research · MVP
        </span>
      </div>

      {/* 2. Large Newsreader headline with generous breathing room */}
      <h1
        id="command-centre-heading"
        className="mt-4 font-serif text-[36px] leading-[1.06] tracking-[-0.015em] text-text-primary sm:mt-5 sm:text-[48px] lg:text-[54px]"
      >
        What should we get moving?
      </h1>

      {/* 3. Supporting sentence */}
      <p className="mt-3 max-w-2xl font-sans text-[15px] leading-relaxed text-text-secondary sm:text-[16px]">
        Describe an outcome. RELAY coordinates the workforce to achieve it.
      </p>

      {/* 4. Full-width elevated off-white composer */}
      <form
        onSubmit={handleSubmit}
        className="mt-7 w-full overflow-hidden rounded-[var(--radius-panel)] border border-border-default bg-surface-elevated text-text-primary shadow-[var(--shadow-surface)] transition-[border-color,box-shadow] focus-within:border-border-interactive focus-within:shadow-[var(--shadow-elevated)] sm:mt-8"
      >
        <div className="flex items-center justify-between gap-2 border-b border-border-default bg-surface-1/75 px-4 py-2.5 sm:px-6">
          <label
            htmlFor="command-brief-input"
            className="font-mono text-[10px] font-semibold uppercase tracking-wider text-text-metadata"
          >
            Outcome Brief
          </label>

          {trimmed.length > 0 ? (
            <button
              type="button"
              onClick={() => setBrief("")}
              className="rounded-[var(--radius-badge)] px-2 py-0.5 font-mono text-[11px] text-text-metadata transition-colors hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-focus-ring"
            >
              Clear
            </button>
          ) : (
            <button
              type="button"
              onClick={() => setBrief(DEFAULT_DELEGATION_BRIEF.objective)}
              className="rounded-[var(--radius-badge)] px-2 py-0.5 font-mono text-[11px] font-medium text-accent-sage transition-colors hover:bg-surface-hover hover:text-accent-sage-hover focus-visible:outline-2 focus-visible:outline-focus-ring"
            >
              Use sample brief
            </button>
          )}
        </div>

        <div className="px-4 py-4 sm:px-6 sm:py-5">
          <textarea
            id="command-brief-input"
            name="outcomeBrief"
            rows={3}
            value={brief}
            onChange={(event) => setBrief(event.target.value)}
            onKeyDown={handleKeyDown}
            placeholder="Specify target companies, geography, research focus, or verification expectations..."
            aria-describedby="command-brief-note"
            className="min-h-[96px] w-full resize-y bg-transparent font-sans text-[15px] leading-relaxed text-text-primary placeholder:text-text-metadata/85 focus:outline-none sm:min-h-[112px] sm:text-[16px]"
          />
        </div>

        <div className="flex flex-col gap-3 border-t border-border-default bg-surface-1 px-4 py-3 sm:flex-row sm:items-center sm:justify-between sm:px-6">
          <span className="font-mono text-[11px] text-text-metadata">
            Workflow scope: Sales Prospect Research · Ctrl+Enter to continue
          </span>

          <button
            type="submit"
            className="inline-flex h-9 shrink-0 items-center justify-center gap-2 rounded-[var(--radius-control)] border border-accent-sage bg-accent-sage px-4 font-sans text-[13px] font-medium text-on-accent shadow-[var(--shadow-control)] transition-colors whitespace-nowrap hover:border-accent-sage-hover hover:bg-accent-sage-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring motion-reduce:transition-none"
          >
            <span>Delegate Task</span>
            <svg
              aria-hidden="true"
              className="h-3.5 w-3.5 shrink-0"
              viewBox="0 0 16 16"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.75"
            >
              <path d="M3 8h10" />
              <path d="M9.5 4.5L13 8l-3.5 3.5" />
            </svg>
          </button>
        </div>
      </form>

      {/* 5. Small explanatory line about delegation */}
      <p
        id="command-brief-note"
        className="mt-2.5 font-mono text-[11px] text-text-metadata"
      >
        Continues to AI Delegation (/workspace) to review parameters and the
        Supervisor execution plan — no task run begins until confirmed.
      </p>
    </section>
  );
}
