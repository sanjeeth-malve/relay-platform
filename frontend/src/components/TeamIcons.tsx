import type { ExecutionWorkerStage } from "../types/execution";

interface IconProps {
  className?: string;
}

export function UsersIcon({ className = "h-4 w-4" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      aria-hidden="true"
    >
      <circle cx="6" cy="5.5" r="2.2" />
      <path d="M2.5 13c.4-2 1.8-3 3.5-3s3.1 1 3.5 3" />
      <circle cx="11.5" cy="6" r="1.7" />
      <path d="M10.5 10.3c1.4.2 2.5 1.1 2.9 2.7" />
    </svg>
  );
}

export function UserIcon({ className = "h-3.5 w-3.5" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      aria-hidden="true"
    >
      <circle cx="8" cy="5.5" r="2.5" />
      <path d="M3 13.5c.6-2.4 2.5-3.5 5-3.5s4.4 1.1 5 3.5" />
    </svg>
  );
}

export function ShieldCheckIcon({ className = "h-4 w-4" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      aria-hidden="true"
    >
      <path d="M8 2L3 4.2v3.6c0 3 2.1 5.4 5 6.2 2.9-.8 5-3.2 5-6.2V4.2L8 2z" />
      <path d="M5.7 8.1l1.6 1.6 3.1-3.3" />
    </svg>
  );
}

export function CpuIcon({ className = "h-4 w-4" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      aria-hidden="true"
    >
      <rect x="4.5" y="4.5" width="7" height="7" rx="1" />
      <path d="M6.5 2v2.5M9.5 2v2.5M6.5 11.5V14M9.5 11.5V14M2 6.5h2.5M2 9.5h2.5M11.5 6.5H14M11.5 9.5H14" />
    </svg>
  );
}

/**
 * Prospect Discovery specialist icon: targeting lens + focus node.
 */
export function DiscoveryIcon({ className = "h-4 w-4" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      aria-hidden="true"
    >
      <circle cx="7" cy="7" r="4.2" />
      <circle cx="7" cy="7" r="1.2" fill="currentColor" stroke="none" />
      <path d="M10.1 10.1L13.5 13.5" strokeLinecap="round" />
    </svg>
  );
}

/**
 * Firmographic Enrichment specialist icon: stacked data schema layers.
 */
export function EnrichmentIcon({ className = "h-4 w-4" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      aria-hidden="true"
    >
      <rect x="2.5" y="2.8" width="11" height="3.2" rx="0.8" />
      <path d="M2.5 8.5h11M2.5 11.8h6.5" strokeLinecap="round" />
      <path d="M12 9.8v3.6M10.2 11.6h3.6" strokeLinecap="round" />
    </svg>
  );
}

/**
 * Public Web Research specialist icon: web globe meridians.
 */
export function WebResearchIcon({ className = "h-4 w-4" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.45"
      aria-hidden="true"
    >
      <circle cx="8" cy="8" r="5.5" />
      <path d="M2.7 8h10.6" />
      <path d="M8 2.5c1.8 1.6 2.4 3.5 2.4 5.5S9.8 11.9 8 13.5M8 2.5C6.2 4.1 5.6 6 5.6 8s.6 3.9 2.4 5.5" />
    </svg>
  );
}

/**
 * Comparison Analysis specialist icon: structured rubric evaluation columns.
 */
export function AnalysisIcon({ className = "h-4 w-4" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      aria-hidden="true"
    >
      <path d="M2.5 13.2h11" strokeLinecap="round" />
      <path d="M4.5 10.8V7.5M8 10.8V3.8M11.5 10.8V5.8" strokeLinecap="round" />
    </svg>
  );
}

/**
 * Canonical icon selector shared across Workforce cards, Inspector Drawer,
 * React Flow DAG nodes, Stage Progression Rail, Overview readiness, and Workspace.
 */
export function WorkerIdentityIcon({
  stageId,
  className = "h-4 w-4 shrink-0",
}: {
  stageId: ExecutionWorkerStage;
  className?: string;
}) {
  switch (stageId) {
    case "supervisor":
      return <CpuIcon className={className} />;
    case "discovery":
      return <DiscoveryIcon className={className} />;
    case "enrichment":
      return <EnrichmentIcon className={className} />;
    case "research":
      return <WebResearchIcon className={className} />;
    case "analysis":
      return <AnalysisIcon className={className} />;
    case "verification":
      return <ShieldCheckIcon className={className} />;
  }
}

export function BotIcon({ className = "h-3.5 w-3.5" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      aria-hidden="true"
    >
      <path d="M8 2v2" />
      <rect x="2.5" y="4" width="11" height="9" rx="2" />
      <circle cx="6" cy="8.2" r="0.9" fill="currentColor" stroke="none" />
      <circle cx="10" cy="8.2" r="0.9" fill="currentColor" stroke="none" />
      <path d="M6 11h4" />
    </svg>
  );
}

export function WrenchIcon({ className = "h-3 w-3" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      aria-hidden="true"
    >
      <path d="M10.8 2.4a3.2 3.2 0 0 0-3.7 4.4L2.6 11.3a1.2 1.2 0 1 0 1.7 1.7l4.5-4.5a3.2 3.2 0 0 0 4.4-3.7l-1.9 1.9-1.5-1.5 1.9-1.9z" />
    </svg>
  );
}

export function PlusIcon({ className = "h-4 w-4" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      aria-hidden="true"
    >
      <path d="M8 3v10M3 8h10" />
    </svg>
  );
}

export function CloseIcon({ className = "h-4 w-4" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      aria-hidden="true"
    >
      <path d="M4 4l8 8M12 4l-8 8" />
    </svg>
  );
}

export function LockIcon({ className = "h-4 w-4" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.4"
      aria-hidden="true"
    >
      <rect x="3.2" y="7.2" width="9.6" height="6.6" rx="1.4" />
      <path d="M5.4 7.2V5.3a2.6 2.6 0 0 1 5.2 0v1.9" />
    </svg>
  );
}

export function HistoryIcon({ className = "h-4 w-4" }: IconProps) {
  return (
    <svg
      className={className}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.4"
      aria-hidden="true"
    >
      <path d="M3 4.5v3h3" />
      <path d="M3.3 7.5a5 5 0 1 1 .9 3.6" />
      <path d="M8 5.4V8l2 1.2" />
    </svg>
  );
}
