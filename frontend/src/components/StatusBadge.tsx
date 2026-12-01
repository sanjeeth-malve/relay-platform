export type TaskStatus =
  | "queued"
  | "planning"
  | "running"
  | "waiting_input"
  | "waiting_approval"
  | "verifying"
  | "completed"
  | "failed"
  | "cancelled";

export type BadgeTone =
  | "neutral"
  | "info"
  | "cyan"
  | "success"
  | "emerald"
  | "warning"
  | "amber"
  | "danger"
  | "forest"
  | "planning"
  | "input"
  | "cancelled";

export interface StatusBadgeProps {
  status?: TaskStatus;
  label?: string;
  tone?: BadgeTone;
  showDot?: boolean;
  className?: string;
}

const statusConfig: Record<TaskStatus, { label: string; tone: BadgeTone }> = {
  queued: { label: "queued", tone: "neutral" },
  planning: { label: "planning", tone: "planning" },
  running: { label: "running", tone: "info" },
  waiting_input: { label: "waiting_input", tone: "input" },
  waiting_approval: { label: "waiting_approval", tone: "amber" },
  verifying: { label: "verifying", tone: "forest" },
  completed: { label: "completed", tone: "emerald" },
  failed: { label: "failed", tone: "danger" },
  cancelled: { label: "cancelled", tone: "cancelled" },
};

const toneClasses: Record<BadgeTone, string> = {
  neutral: "bg-surface-2 text-text-secondary border-border-default",
  planning: "bg-section-mist/75 text-info border-dashed border-info/55",
  info: "bg-info/10 text-info border-info/40",
  cyan: "bg-info/10 text-info border-info/40",
  forest: "bg-section-sage/85 text-brand-forest border-section-sage-border",
  input: "bg-section-ochre/85 text-text-primary border-info/45",
  success: "bg-success/10 text-success border-success/40",
  emerald: "bg-success/10 text-success border-success/40",
  warning: "bg-section-clay/75 text-warning border-warning-border/50",
  amber: "bg-section-clay/75 text-warning border-warning-border/50",
  danger: "bg-danger/10 text-danger border-danger/45",
  cancelled:
    "bg-surface-2/85 text-text-secondary border-dashed border-border-interactive/65",
};

const dotClasses: Record<BadgeTone, string> = {
  neutral: "bg-text-metadata",
  planning: "border-[1.5px] border-info bg-transparent",
  info: "bg-info",
  cyan: "bg-info",
  forest: "bg-brand-forest",
  input: "bg-info",
  success: "bg-success",
  emerald: "bg-success",
  warning: "bg-warning",
  amber: "bg-warning",
  danger: "bg-danger",
  cancelled: "bg-text-disabled",
};

export function StatusBadge({
  status,
  label,
  tone,
  showDot = true,
  className = "",
}: StatusBadgeProps) {
  const resolved = status ? statusConfig[status] : undefined;
  const finalTone = tone ?? resolved?.tone ?? "neutral";
  const finalLabel = label ?? resolved?.label ?? "unknown";

  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-[var(--radius-badge)] border px-2 py-0.5 font-mono text-[11px] leading-4 whitespace-nowrap ${toneClasses[finalTone]} ${className}`}
    >
      {showDot && (
        <span
          aria-hidden="true"
          className={`h-1.5 w-1.5 shrink-0 rounded-full ${dotClasses[finalTone]}`}
        />
      )}
      <span>{finalLabel}</span>
    </span>
  );
}
