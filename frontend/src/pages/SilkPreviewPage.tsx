import { useState } from "react";
import { SilkHeroCanvas } from "../components/SilkHeroCanvas";
import { useOptionalMotionPreference } from "../context/MotionPreferenceContext";

type PreviewMotionMode = "auto" | "reduced" | "live";

/**
 * Temporary isolated preview route (`/silk-preview`) for visually testing
 * `SilkHeroCanvas` without modifying `/`, `AppShell`, `/login`, or workspace routes.
 */
export function SilkPreviewPage() {
  const [motionMode, setMotionMode] = useState<PreviewMotionMode>("auto");
  const motionPreference = useOptionalMotionPreference();

  const contextReduced = motionPreference?.reducedMotion ?? false;
  const reducedMotionOverride =
    motionMode === "auto" ? undefined : motionMode === "reduced";
  const isEffectiveReduced = reducedMotionOverride ?? contextReduced;

  return (
    <main
      data-relay-surface="landing"
      className="relay-landing relative h-dvh min-h-screen w-full overflow-hidden"
    >
      <SilkHeroCanvas
        className="absolute inset-0 h-full w-full"
        interactive
        variant="hero"
        reducedMotion={reducedMotionOverride}
      />

      {/* Non-blocking preview header so pointer and click events reach the canvas */}
      <header className="pointer-events-none absolute inset-x-0 top-0 z-10 flex flex-wrap items-start justify-between gap-3 p-4 sm:p-6">
        <div
          className="rounded-[var(--rl-radius-md)] border border-[var(--rl-color-border-subtle)] px-3.5 py-2.5 backdrop-blur-[6px]"
          style={{ backgroundColor: "var(--rl-color-bg-backdrop)" }}
        >
          <h1 className="rl-type-subheadline leading-tight">
            RELAY Silk Hero Preview
          </h1>
          <p className="rl-type-mono mt-1">
            Temporary visual test · Move pointer or click/tap to ripple
          </p>
        </div>

        <div
          className="pointer-events-auto flex flex-wrap items-center gap-2.5 rounded-[var(--rl-radius-md)] border border-[var(--rl-color-border-default)] px-3 py-2 shadow-[var(--rl-shadow-subtle)] backdrop-blur-[6px]"
          style={{ backgroundColor: "var(--rl-color-bg-backdrop)" }}
        >
          <span className="rl-type-mono">
            Motion: {isEffectiveReduced ? "Reduced (Static)" : "Live"}
          </span>

          <div
            role="group"
            aria-label="Preview reduced-motion mode"
            className="inline-flex items-center gap-1 rounded-[var(--rl-radius-pill)] border border-[var(--rl-color-border-default)] bg-[var(--rl-color-bg-elevated)] p-0.5"
          >
            {(
              [
                { id: "auto", label: "Auto" },
                { id: "reduced", label: "Reduced" },
                { id: "live", label: "Live" },
              ] as const
            ).map((option) => {
              const active = motionMode === option.id;
              return (
                <button
                  key={option.id}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setMotionMode(option.id)}
                  className={`rl-focus-ring rounded-[var(--rl-radius-pill)] px-2.5 py-1 font-sans text-xs font-medium transition-colors ${
                    active
                      ? "bg-[var(--rl-color-interactive-primary)] text-[var(--rl-color-text-on-dark)]"
                      : "text-[var(--rl-color-text-secondary)] hover:text-[var(--rl-color-text-primary)]"
                  }`}
                >
                  {option.label}
                </button>
              );
            })}
          </div>
        </div>
      </header>
    </main>
  );
}
