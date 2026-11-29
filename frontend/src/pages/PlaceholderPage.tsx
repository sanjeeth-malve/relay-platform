import { Link, useLocation, useParams } from "react-router";
import { StatusBadge } from "../components/StatusBadge";
import { SurfaceCard } from "../components/SurfaceCard";

export interface PlaceholderPageProps {
  title: string;
  description: string;
  routePath: string;
  includeParamId?: boolean;
}

const APP_PREFIX_SUGGESTIONS: ReadonlyArray<{
  prefix: string;
  targetPath: string;
  label: string;
}> = [
  { prefix: "/app/profile", targetPath: "/profile", label: "Open Profile (/profile)" },
  { prefix: "/app/settings", targetPath: "/settings", label: "Open Settings (/settings)" },
  { prefix: "/app/approvals", targetPath: "/approvals", label: "Open Approvals (/approvals)" },
  { prefix: "/app/reports", targetPath: "/reports", label: "Open Reports (/reports)" },
  { prefix: "/app/tasks", targetPath: "/tasks", label: "Open Task Activity (/tasks)" },
  { prefix: "/app/team", targetPath: "/team", label: "Open Workforce (/team)" },
  { prefix: "/workforce", targetPath: "/team", label: "Open Workforce (/team)" },
  { prefix: "/app/workspace", targetPath: "/workspace", label: "Open AI Workspace (/workspace)" },
];

export function PlaceholderPage({
  title,
  description,
  routePath,
  includeParamId = false,
}: PlaceholderPageProps) {
  const { id } = useParams<{ id: string }>();
  const { pathname } = useLocation();
  const isCatchAllFallback = routePath === "*";
  const matchedAlias = isCatchAllFallback
    ? APP_PREFIX_SUGGESTIONS.find((item) => pathname.startsWith(item.prefix))
    : undefined;

  return (
    <div className="mx-auto flex w-full max-w-[960px] min-w-0 flex-col gap-5">
      <header className="flex flex-wrap items-end justify-between gap-3 border-b border-border-default pb-4">
        <div className="min-w-0 space-y-1.5">
          <span className="font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-text-metadata">
            {isCatchAllFallback
              ? "Route Recovery · Unmapped Workspace URL"
              : "Workspace Module · Prototype Shell"}
          </span>
          <h1 className="font-display text-[28px] font-medium leading-tight tracking-[-0.02em] text-text-primary sm:text-[32px]">
            {title}
            {includeParamId && id ? (
              <span className="ml-2 font-mono text-sm font-normal text-brand-forest">
                {id}
              </span>
            ) : null}
          </h1>
          <p className="max-w-2xl text-[13.5px] leading-relaxed text-text-secondary">
            {description}
          </p>
        </div>

        <StatusBadge
          label={isCatchAllFallback ? "Route Not Found" : "Shell Placeholder"}
          tone={isCatchAllFallback ? "amber" : "info"}
        />
      </header>

      <SurfaceCard
        title={isCatchAllFallback ? "Unmatched Workspace Path" : "Screen Placeholder"}
        subtitle={
          isCatchAllFallback
            ? "This address does not match an active frontend route. Use the verified workspace destinations below."
            : "Routing and AppShell layout are active; full module wiring is scheduled in upcoming tasks."
        }
      >
        <div className="space-y-4">
          <div className="grid gap-3 text-xs text-text-secondary sm:grid-cols-2">
            <div className="min-w-0 rounded-[var(--radius-control)] border border-border-default bg-surface-elevated p-3">
              <div className="font-mono text-[10.5px] uppercase tracking-wider text-text-metadata">
                {isCatchAllFallback ? "Requested Path" : "Route Pattern"}
              </div>
              <div className="mt-1 truncate font-mono text-xs font-medium text-text-primary">
                {isCatchAllFallback ? pathname : routePath}
              </div>
            </div>
            <div className="min-w-0 rounded-[var(--radius-control)] border border-border-default bg-surface-elevated p-3">
              <div className="font-mono text-[10.5px] uppercase tracking-wider text-text-metadata">
                Workspace Status
              </div>
              <div className="mt-1 truncate font-mono text-xs text-text-primary">
                {matchedAlias
                  ? `Active route available at ${matchedAlias.targetPath}`
                  : isCatchAllFallback
                    ? "No matching view registered in router"
                    : "Pending backend /api/v1 wiring"}
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 border-t border-border-default pt-4">
            {matchedAlias && (
              <Link
                to={matchedAlias.targetPath}
                className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-brand-forest bg-brand-forest px-3.5 font-mono text-xs font-medium text-on-deep transition-colors hover:bg-accent-sage-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                {matchedAlias.label}
              </Link>
            )}
            <Link
              to="/app"
              className={`inline-flex h-9 items-center rounded-[var(--radius-control)] border px-3.5 font-mono text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                matchedAlias
                  ? "border-border-interactive bg-surface-elevated text-text-primary hover:bg-surface-hover"
                  : "border-brand-forest bg-brand-forest text-on-deep hover:bg-accent-sage-hover"
              }`}
            >
              Return to Overview
            </Link>
            <Link
              to="/reports"
              className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3.5 font-mono text-xs font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Browse Reports
            </Link>
            <Link
              to="/tasks"
              className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3.5 font-mono text-xs font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Task Activity
            </Link>
          </div>
        </div>
      </SurfaceCard>
    </div>
  );
}
