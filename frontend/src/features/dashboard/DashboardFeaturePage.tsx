import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { useAuthRole } from "../../app/roleContext";
import { ErrorBanner } from "../../components/ErrorBanner";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  PageHeader,
  Spinner,
} from "../../components/ui";
import {
  AlertCircleIcon,
  ArrowRightIcon,
  BookkeepingIcon,
  DocumentsIcon,
  PlusUploadIcon,
  RequestsIcon,
  ReviewQueueIcon,
  TasksIcon,
  TaxGstIcon,
} from "../../components/ui/WorkspaceIcons";
import { useWorkspaceShell } from "../../context/WorkspaceShellContext";
import {
  createTask,
  describeError,
  getMonthlyCloseStatus,
  isMockModeEnabled,
  listBookkeepingReviews,
  listDocuments,
  listFinancialPeriods,
  listReviewQueue,
  listTasks,
} from "../../lib/api";
import type { TaskRecord } from "../../types/api";
import { formatInr } from "../../utils/inr";

export function DashboardFeaturePage() {
  const { role, user, selectedOrganizationId } = useAuthRole();
  const { snapshot, selectedPeriod } = useWorkspaceShell();
  const organizationId = selectedOrganizationId ?? user?.organization_id ?? undefined;
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const mockMode = isMockModeEnabled();
  const isStaff = role === "reviewer" || role === "admin";
  const [launchError, setLaunchError] = useState<unknown>(null);

  const tasksQuery = useQuery({
    queryKey: ["tasks", "dashboard", organizationId],
    queryFn: () => listTasks({ limit: 8 }),
  });

  const documentsQuery = useQuery({
    queryKey: ["documents", "dashboard", organizationId],
    queryFn: () => listDocuments({ limit: 8 }),
  });

  const infoRequestsQuery = useQuery({
    queryKey: ["reviews", "info_requested", "dashboard", organizationId],
    queryFn: () => listReviewQueue({ status: "information_requested", limit: 5 }),
  });

  const pendingReviewsQuery = useQuery({
    queryKey: ["reviews", "pending", "dashboard", organizationId],
    queryFn: () => listReviewQueue({ status: "pending", limit: 5 }),
  });

  const periodsQuery = useQuery({
    queryKey: ["bookkeeping", "periods", "dashboard", organizationId],
    queryFn: () => listFinancialPeriods({ organizationId }),
    enabled: !mockMode,
  });

  const activePeriod =
    periodsQuery.data?.find((period) => period.period_code === selectedPeriod) ??
    periodsQuery.data?.find((period) => period.status === "open") ??
    periodsQuery.data?.[0] ??
    null;

  const closeStatusQuery = useQuery({
    queryKey: ["bookkeeping", "close-status", activePeriod?.period_code, organizationId],
    queryFn: () =>
      getMonthlyCloseStatus(activePeriod!.period_code, {}, { organizationId }),
    enabled: !mockMode && Boolean(activePeriod?.period_code),
  });

  const bookkeepingReviewsQuery = useQuery({
    queryKey: ["bookkeeping", "reviews", "pending", "dashboard", organizationId],
    queryFn: () =>
      listBookkeepingReviews({ status: "pending", limit: 1 }, { organizationId }),
    enabled: !mockMode && !periodsQuery.isLoading && !activePeriod?.period_code,
  });

  const startMonthlyCloseMutation = useMutation({
    mutationFn: () =>
      createTask({
        type: "monthly_close",
        message: "Start monthly close workflow from workspace overview.",
      }),
    onSuccess: (created) => {
      setLaunchError(null);
      void queryClient.invalidateQueries({ queryKey: ["tasks"] });
      navigate(`/tasks/${created.id}`);
    },
    onError: (err) => {
      setLaunchError(err);
    },
  });

  const tasks: readonly TaskRecord[] = tasksQuery.data?.items ?? [];
  const waitingInputCount = tasks.filter((t) => t.status === "waiting_input").length;
  const waitingApprovalCount = tasks.filter(
    (t) => t.status === "waiting_approval",
  ).length;
  const failedCount = tasks.filter((t) => t.status === "failed").length;
  const activeCount = tasks.filter((t) =>
    ["queued", "planning", "running", "verifying"].includes(t.status),
  ).length;

  const pendingInfoRequests = infoRequestsQuery.data?.items ?? [];
  const pendingReviews = pendingReviewsQuery.data?.items ?? [];
  const approvalReviewTotal = pendingReviewsQuery.data?.total ?? pendingReviews.length;
  const bookkeepingReviewTotal = activePeriod?.period_code
    ? (closeStatusQuery.data?.pending_review_count ?? 0)
    : (bookkeepingReviewsQuery.data?.total ?? 0);
  const pendingReviewTotal = approvalReviewTotal + bookkeepingReviewTotal;
  const isPendingReviewsLoading =
    pendingReviewsQuery.isLoading ||
    (activePeriod?.period_code
      ? closeStatusQuery.isLoading
      : bookkeepingReviewsQuery.isLoading);

  const firstError =
    launchError ??
    tasksQuery.error ??
    documentsQuery.error ??
    infoRequestsQuery.error ??
    pendingReviewsQuery.error ??
    periodsQuery.error ??
    closeStatusQuery.error ??
    bookkeepingReviewsQuery.error;

  const errorBannerProps = firstError ? describeError(firstError) : null;

  return (
    <div className="space-y-6 pb-8">
      <PageHeader
        eyebrow={`Bookkeeping & GST Tax Filing · Period ${activePeriod?.period_code ?? selectedPeriod}`}
        title="Bookkeeping & GST Tax Control Center"
        description="Manage RELAY's two core workflows: Bookkeeping (invoice intake, ledger posting, bank reconciliation, monthly close) and GST Tax Filing (GSTR-1 & GSTR-3B preparation, GSTR-2B reconciliation, and approval-gated filing)."
        badge={
          <Badge
            tone={mockMode ? "warning" : "success"}
            label={mockMode ? "Mock Mode" : `Live Workspace · ${role}`}
          />
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Link
              to="/documents"
              className="inline-flex h-9 items-center gap-1.5 rounded-[var(--radius-control)] border border-border-default bg-surface-elevated px-3 text-xs font-medium text-text-primary shadow-[var(--shadow-control)] transition-colors hover:border-border-interactive hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring motion-reduce:transition-none"
            >
              <PlusUploadIcon size={14} />
              <span>Upload Documents</span>
            </Link>
            <Button
              variant="primary"
              disabled={startMonthlyCloseMutation.isPending}
              onClick={() => startMonthlyCloseMutation.mutate()}
            >
              {startMonthlyCloseMutation.isPending
                ? "Starting workflow..."
                : "Start monthly close"}
            </Button>
          </div>
        }
      />

      {errorBannerProps && (
        <ErrorBanner title="Workspace data notice" {...errorBannerProps} />
      )}

      {/* Priority Attention Band (Clarifications, HITL Gates & Failures) */}
      {(pendingInfoRequests.length > 0 ||
        (isStaff && pendingReviewTotal > 0) ||
        failedCount > 0) && (
        <section
          aria-label="Priority attention items"
          className="grid gap-3 md:grid-cols-2 xl:grid-cols-3"
        >
          {pendingInfoRequests.length > 0 && (
            <div
              role="region"
              aria-label="Open information requests"
              className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-panel)] border border-warning-border/70 bg-section-ochre/70 px-4 py-3 text-xs text-text-primary shadow-[var(--shadow-control)]"
            >
              <div className="flex min-w-0 items-start gap-2.5">
                <span className="mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-[var(--radius-control)] border border-warning-border/40 bg-surface-elevated text-warning">
                  <RequestsIcon size={15} />
                </span>
                <div className="min-w-0">
                  <div className="font-semibold text-text-primary">
                    {pendingInfoRequests.length} open information request
                    {pendingInfoRequests.length === 1 ? "" : "s"}
                  </div>
                  <p className="mt-0.5 text-[11.5px] leading-snug text-text-secondary">
                    Clarification or supporting files needed before paused workflows can
                    resume.
                  </p>
                </div>
              </div>
              <Link
                to="/requests"
                className="inline-flex h-8 shrink-0 items-center gap-1 rounded-[var(--radius-control)] border border-warning-border bg-surface-elevated px-3 font-medium text-text-primary hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                <span>Respond to requests</span>
                <ArrowRightIcon size={13} />
              </Link>
            </div>
          )}

          {isStaff && pendingReviewTotal > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-panel)] border border-border-interactive bg-section-sage px-4 py-3 text-xs text-text-primary shadow-[var(--shadow-control)]">
              <div className="flex min-w-0 items-start gap-2.5">
                <span className="mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-[var(--radius-control)] border border-brand-forest/30 bg-surface-elevated text-brand-forest">
                  <ReviewQueueIcon size={15} />
                </span>
                <div className="min-w-0">
                  <div className="font-semibold text-text-primary">
                    {pendingReviewTotal} pending HITL review
                    {pendingReviewTotal === 1 ? "" : "s"}
                  </div>
                  <p className="mt-0.5 text-[11.5px] leading-snug text-text-secondary">
                    Consequential postings or filings awaiting reviewer sign-off.
                  </p>
                </div>
              </div>
              <Link
                to="/reviews"
                className="inline-flex h-8 shrink-0 items-center gap-1 rounded-[var(--radius-control)] border border-brand-forest/35 bg-surface-elevated px-3 font-medium text-brand-forest hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                <span>Open Queue</span>
                <ArrowRightIcon size={13} />
              </Link>
            </div>
          )}

          {failedCount > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-panel)] border border-danger/45 bg-danger/8 px-4 py-3 text-xs text-text-primary shadow-[var(--shadow-control)]">
              <div className="flex min-w-0 items-start gap-2.5">
                <span className="mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-[var(--radius-control)] border border-danger/35 bg-surface-elevated text-danger">
                  <AlertCircleIcon size={15} />
                </span>
                <div className="min-w-0">
                  <div className="font-semibold text-text-primary">
                    {failedCount} failed workflow{failedCount === 1 ? "" : "s"}
                  </div>
                  <p className="mt-0.5 text-[11.5px] leading-snug text-text-secondary">
                    Inspect error details and execution steps before re-running.
                  </p>
                </div>
              </div>
              <Link
                to="/tasks"
                className="inline-flex h-8 shrink-0 items-center gap-1 rounded-[var(--radius-control)] border border-danger/40 bg-surface-elevated px-3 font-medium text-danger hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                <span>Inspect Tasks</span>
                <ArrowRightIcon size={13} />
              </Link>
            </div>
          )}
        </section>
      )}

      {/* Operational KPI & Readiness Grid */}
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Card
          title="Recent Tasks"
          subtitle="Total persisted workflows"
          surface={2}
          action={
            <span className="inline-flex h-7 w-7 items-center justify-center rounded-[var(--radius-control)] border border-border-default bg-surface-elevated text-brand-forest">
              <TasksIcon size={15} />
            </span>
          }
          className="transition-colors hover:border-border-interactive"
        >
          <div className="flex items-baseline justify-between gap-2">
            <span className="rl-figure-tabular font-display text-[30px] leading-none font-semibold text-text-primary">
              {tasksQuery.isLoading ? "..." : (tasksQuery.data?.total ?? tasks.length)}
            </span>
            <Link
              to="/tasks"
              className="inline-flex items-center gap-1 text-xs font-medium text-brand-forest hover:underline"
            >
              <span>View all</span>
              <ArrowRightIcon size={12} />
            </Link>
          </div>
          <p className="mt-2.5 text-[11.5px] text-text-secondary">
            {activeCount} running · {waitingInputCount} waiting input ·{" "}
            {waitingApprovalCount} waiting approval
          </p>
        </Card>

        <Card
          title="Source Documents"
          subtitle="Uploaded invoices & statements"
          surface={2}
          action={
            <span className="inline-flex h-7 w-7 items-center justify-center rounded-[var(--radius-control)] border border-border-default bg-surface-elevated text-brand-forest">
              <DocumentsIcon size={15} />
            </span>
          }
          className="transition-colors hover:border-border-interactive"
        >
          <div className="flex items-baseline justify-between gap-2">
            <span className="rl-figure-tabular font-display text-[30px] leading-none font-semibold text-text-primary">
              {documentsQuery.isLoading
                ? "..."
                : (documentsQuery.data?.total ?? documentsQuery.data?.items.length ?? 0)}
            </span>
            <Link
              to="/documents"
              className="inline-flex items-center gap-1 text-xs font-medium text-brand-forest hover:underline"
            >
              <span>Manage</span>
              <ArrowRightIcon size={12} />
            </Link>
          </div>
          <p className="mt-2.5 text-[11.5px] text-text-secondary">
            PDF, PNG, JPG &amp; XLSX verified intake (max 10 MiB)
          </p>
        </Card>

        <Card
          title="Pending Reviews"
          subtitle="HITL approvals & bookkeeping exceptions"
          surface={2}
          action={
            <span className="inline-flex h-7 w-7 items-center justify-center rounded-[var(--radius-control)] border border-border-default bg-surface-elevated text-brand-forest">
              <ReviewQueueIcon size={15} />
            </span>
          }
          className="transition-colors hover:border-border-interactive"
        >
          <div className="flex items-baseline justify-between gap-2">
            <span className="rl-figure-tabular font-display text-[30px] leading-none font-semibold text-text-primary">
              {isPendingReviewsLoading ? "..." : pendingReviewTotal}
            </span>
            {isStaff ? (
              <Link
                to="/reviews"
                className="inline-flex items-center gap-1 text-xs font-medium text-brand-forest hover:underline"
              >
                <span>Open Queue</span>
                <ArrowRightIcon size={12} />
              </Link>
            ) : (
              <Link
                to="/requests"
                className="inline-flex items-center gap-1 text-xs font-medium text-brand-forest hover:underline"
              >
                <span>Info Requests</span>
                <ArrowRightIcon size={12} />
              </Link>
            )}
          </div>
          <p className="mt-2.5 text-[11.5px] text-text-secondary">
            {approvalReviewTotal} HITL approval{approvalReviewTotal === 1 ? "" : "s"} ·{" "}
            {pendingInfoRequests.length} awaiting info
          </p>
          <p className="mt-1 text-[11.5px] text-text-secondary">
            <Link
              to="/bookkeeping/periods"
              className="font-medium text-brand-forest hover:underline"
            >
              {bookkeepingReviewTotal} bookkeeping review
              {bookkeepingReviewTotal === 1 ? "" : "s"}
            </Link>{" "}
            {activePeriod?.period_code
              ? `(${activePeriod.period_code})`
              : "(all periods)"}
          </p>
        </Card>

        <Card
          title="Active Financial Period"
          subtitle={
            activePeriod
              ? `${activePeriod.name} (${activePeriod.period_code})`
              : "Bookkeeping books"
          }
          surface={2}
          action={
            <span className="inline-flex h-7 w-7 items-center justify-center rounded-[var(--radius-control)] border border-border-default bg-surface-elevated text-brand-forest">
              <BookkeepingIcon size={15} />
            </span>
          }
          className="transition-colors hover:border-border-interactive"
        >
          {mockMode ? (
            <>
              <div className="flex items-baseline justify-between gap-2">
                <span className="font-display text-xl font-semibold text-text-primary">
                  Demo Snapshot
                </span>
                <Link
                  to="/bookkeeping"
                  className="inline-flex items-center gap-1 text-xs font-medium text-brand-forest hover:underline"
                >
                  <span>Open Books</span>
                  <ArrowRightIcon size={12} />
                </Link>
              </div>
              <p className="mt-2.5 text-[11.5px] text-text-secondary">
                {snapshot.metrics[0]?.label ?? "Revenue"}:{" "}
                <span className="rl-figure-tabular font-medium text-text-primary">
                  {snapshot.metrics[0]?.amountInr
                    ? formatInr(snapshot.metrics[0].amountInr)
                    : "—"}
                </span>{" "}
                (mock mode)
              </p>
            </>
          ) : periodsQuery.isLoading ? (
            <Spinner size="sm" label="Loading periods..." />
          ) : activePeriod ? (
            <>
              <div className="flex items-baseline justify-between gap-2">
                <Badge
                  tone={activePeriod.status === "open" ? "success" : "neutral"}
                  label={activePeriod.status}
                />
                <Link
                  to="/bookkeeping"
                  className="inline-flex items-center gap-1 text-xs font-medium text-brand-forest hover:underline"
                >
                  <span>Open Books</span>
                  <ArrowRightIcon size={12} />
                </Link>
              </div>
              <p className="mt-2.5 text-[11.5px] leading-relaxed text-text-secondary">
                {closeStatusQuery.data
                  ? `${closeStatusQuery.data.unposted_journals_count} unposted journals · ${closeStatusQuery.data.pending_review_count} bookkeeping review${closeStatusQuery.data.pending_review_count === 1 ? "" : "s"} · TB Debits ${formatInr(closeStatusQuery.data.trial_balance.total_debits)}`
                  : `Period ${activePeriod.start_date} to ${activePeriod.end_date}`}
              </p>
            </>
          ) : (
            <div className="text-xs text-text-secondary">
              No periods initialized yet.{" "}
              <Link
                to="/bookkeeping"
                className="font-medium text-brand-forest hover:underline"
              >
                Create period →
              </Link>
            </div>
          )}
        </Card>
      </div>

      {/* Main dual-column live workspace */}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card
          title="Recent Workflow Runs"
          subtitle="Live persisted tasks for Monthly Close (Bookkeeping) and GST Return Prep (GSTR-1 & GSTR-3B)"
          surface={1}
          action={
            <Link
              to="/tasks"
              className="inline-flex items-center gap-1 text-xs font-medium text-brand-forest hover:underline"
            >
              <span>All tasks</span>
              <ArrowRightIcon size={12} />
            </Link>
          }
        >
          {tasksQuery.isLoading ? (
            <div className="py-8">
              <Spinner label="Loading tasks..." />
            </div>
          ) : tasks.length === 0 ? (
            <EmptyState
              title="No workflow runs yet"
              description="Upload invoices or bank statements and start a monthly close task."
              actions={
                <Button size="sm" onClick={() => navigate("/tasks")}>
                  Launch a Task
                </Button>
              }
            />
          ) : (
            <ul className="divide-y divide-border-subtle">
              {tasks.map((task) => (
                <li
                  key={task.id}
                  className="-mx-2 flex items-center justify-between gap-3 rounded-[var(--radius-control)] px-2 py-3 transition-colors hover:bg-surface-hover/55 motion-reduce:transition-none"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <Link
                        to={`/tasks/${task.id}`}
                        className="truncate text-[13px] font-semibold text-text-primary hover:text-brand-forest hover:underline"
                      >
                        {task.type}
                      </Link>
                      {task.target_period && (
                        <span className="rounded-[var(--radius-badge)] border border-border-default bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-text-secondary">
                          {task.target_period}
                        </span>
                      )}
                    </div>
                    <p className="truncate text-[11.5px] text-text-secondary">
                      <span className="mr-1.5 font-mono text-[10.5px] text-text-metadata">
                        {task.id}
                      </span>
                      {task.summary ?? task.message ?? ""}
                    </p>
                  </div>
                  <div className="flex shrink-0 items-center gap-2">
                    <Badge status={task.status} />
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card
          title="Recent Source Documents & Actions"
          subtitle="Track uploaded evidence files or jump directly to accounting workflows"
          surface={1}
          action={
            <Link
              to="/documents"
              className="inline-flex items-center gap-1 text-xs font-medium text-brand-forest hover:underline"
            >
              <span>Document Intake</span>
              <ArrowRightIcon size={12} />
            </Link>
          }
        >
          {documentsQuery.isLoading ? (
            <div className="py-8">
              <Spinner label="Loading documents..." />
            </div>
          ) : (documentsQuery.data?.items.length ?? 0) === 0 ? (
            <EmptyState
              title="No documents uploaded"
              description="Upload purchase bills, sales invoices, or bank statements to run extraction."
              actions={
                <Link
                  to="/documents"
                  className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-2 px-3 text-xs font-medium text-text-primary hover:bg-surface-hover"
                >
                  Go to Documents
                </Link>
              }
            />
          ) : (
            <ul className="divide-y divide-border-subtle">
              {(documentsQuery.data?.items ?? []).map((doc) => (
                <li
                  key={doc.id}
                  className="-mx-2 flex items-center justify-between gap-3 rounded-[var(--radius-control)] px-2 py-3 transition-colors hover:bg-surface-hover/55 motion-reduce:transition-none"
                >
                  <div className="min-w-0 space-y-1">
                    <Link
                      to={`/documents/${doc.id}`}
                      className="block truncate text-[13px] font-medium text-text-primary hover:text-brand-forest hover:underline"
                    >
                      {doc.original_filename ?? doc.filename ?? doc.id.slice(0, 12)}
                    </Link>
                    <p className="font-mono text-[10.5px] text-text-metadata">
                      kind: {doc.kind} · uploaded{" "}
                      {doc.uploaded_at
                        ? new Date(doc.uploaded_at).toLocaleDateString("en-IN")
                        : "—"}
                    </p>
                  </div>
                  <Badge
                    tone={
                      doc.status === "processed"
                        ? "success"
                        : doc.status === "failed"
                          ? "danger"
                          : "info"
                    }
                    label={doc.status}
                  />
                </li>
              ))}
            </ul>
          )}

          <div className="mt-4 flex flex-wrap gap-2 border-t border-border-subtle pt-4">
            <Link
              to="/requests"
              className="flex min-w-[165px] flex-1 items-center justify-between gap-2 rounded-[var(--radius-control)] border border-border-default bg-surface-2 px-3 py-2.5 text-xs font-medium text-text-primary transition-colors hover:border-border-interactive hover:bg-surface-hover motion-reduce:transition-none"
            >
              <span className="whitespace-nowrap">Info Requests</span>
              <Badge
                tone={pendingInfoRequests.length > 0 ? "warning" : "neutral"}
                label={String(pendingInfoRequests.length)}
              />
            </Link>
            <Link
              to="/bookkeeping"
              className="flex min-w-[165px] flex-1 items-center justify-between gap-2 rounded-[var(--radius-control)] border border-border-default bg-surface-2 px-3 py-2.5 text-xs font-medium text-text-primary transition-colors hover:border-border-interactive hover:bg-surface-hover motion-reduce:transition-none"
            >
              <span className="whitespace-nowrap">Books &amp; TB</span>
              <Badge tone="success" label="Ledger" />
            </Link>
            <Link
              to="/tax"
              className="flex min-w-[165px] flex-1 items-center justify-between gap-2 rounded-[var(--radius-control)] border border-border-default bg-surface-2 px-3 py-2.5 text-xs font-medium text-text-primary transition-colors hover:border-border-interactive hover:bg-surface-hover motion-reduce:transition-none"
            >
              <span className="flex items-center gap-1.5 whitespace-nowrap">
                <TaxGstIcon size={14} className="text-brand-forest" />
                <span>Tax (GST)</span>
              </span>
              <Badge tone="info" label="Returns" />
            </Link>
          </div>
        </Card>
      </div>
    </div>
  );
}
