import { Link } from "react-router";
import { EmptyState, PageHeader } from "./index";

export interface DomainPlaceholderProps {
  eyebrow: string;
  title: string;
  description: string;
  emptyBadge: string;
  emptyTitle: string;
  emptyDescription: string;
}

export function DomainPlaceholder({
  eyebrow,
  title,
  description,
  emptyBadge,
  emptyTitle,
  emptyDescription,
}: DomainPlaceholderProps) {
  return (
    <div className="mx-auto flex w-full max-w-[1040px] min-w-0 flex-col gap-6 pb-10">
      <PageHeader eyebrow={eyebrow} title={title} description={description} />
      <EmptyState
        badgeLabel={emptyBadge}
        title={emptyTitle}
        description={emptyDescription}
        actions={
          <Link
            to="/app"
            className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3.5 text-xs font-medium text-text-primary shadow-[var(--shadow-control)] hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            Return to Dashboard
          </Link>
        }
      />
    </div>
  );
}
