import { Link, useLocation, useParams } from "react-router";
import { PageHeader } from "../components/PageHeader";
import { StatusBadge } from "../components/StatusBadge";
import { SurfaceCard } from "../components/SurfaceCard";

export interface PlaceholderPageProps {
  title: string;
  description: string;
  routePath: string;
  includeParamId?: boolean;
  ownerNote?: string;
}

const APP_PREFIX_SUGGESTIONS: ReadonlyArray<{
  prefix: string;
  targetPath: string;
  label: string;
}> = [
  { prefix: "/app/profile", targetPath: "/profile", label: "Open Profile (/profile)" },
  {
    prefix: "/app/settings",
    targetPath: "/settings",
    label: "Open Settings (/settings)",
  },
  {
    prefix: "/app/approvals",
    targetPath: "/reviews",
    label: "Open Review Queue (/reviews)",
  },
  { prefix: "/app/reports", targetPath: "/reports", label: "Open Reports (/reports)" },
  {
    prefix: "/app/tasks",
    targetPath: "/activity",
    label: "Open Activity & Audit (/activity)",
  },
  {
    prefix: "/app/documents",
    targetPath: "/documents",
    label: "Open Documents (/documents)",
  },
  {
    prefix: "/app/bookkeeping",
    targetPath: "/bookkeeping",
    label: "Open Bookkeeping (/bookkeeping)",
  },
];

export function PlaceholderPage({
  title,
  description,
  routePath,
  includeParamId = false,
  ownerNote,
}: PlaceholderPageProps) {
  const { id } = useParams<{ id: string }>();
  const { pathname } = useLocation();
  const isCatchAllFallback = routePath === "*";
  const matchedAlias = isCatchAllFallback
    ? APP_PREFIX_SUGGESTIONS.find((item) => pathname.startsWith(item.prefix))
    : undefined;

  return (
    <div className="mx-auto flex w-full max-w-[960px] min-w-0 flex-col gap-5 pb-10">
      <PageHeader
        eyebrow={
          isCatchAllFallback
            ? "Route Recovery · Unmapped Path"
            : "RELAY Workspace · Stage 2 Module"
        }
        title={includeParamId && id ? `${title} · ${id}` : title}
        description={description}
        badge={
          <StatusBadge
            label={isCatchAllFallback ? "Route Not Found" : "Shell Placeholder"}
            tone={isCatchAllFallback ? "warning" : "info"}
          />
        }
      />

      <SurfaceCard
        title={isCatchAllFallback ? "Unmatched Workspace Path" : "Stage Boundary Status"}
        subtitle={
          isCatchAllFallback
            ? "This address does not match a registered RELAY route. Choose an active workspace destination below."
            : "The navigation shell, business identity context, and accounting period switcher are active. Full interactive screens are reserved for Stage 2 and domain phases."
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
                Module Status
              </div>
              <div className="mt-1 truncate font-mono text-xs text-text-primary">
                {matchedAlias
                  ? `Active route available at ${matchedAlias.targetPath}`
                  : isCatchAllFallback
                    ? "No matching view registered in router"
                    : (ownerNote ?? "Scheduled for Stage 2 / API & fixture wiring")}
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
              Monthly Reports
            </Link>
            <Link
              to="/activity"
              className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3.5 font-mono text-xs font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Activity &amp; Audit
            </Link>
          </div>
        </div>
      </SurfaceCard>
    </div>
  );
}
