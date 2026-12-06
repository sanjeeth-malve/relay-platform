import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useMemo, useState, type FormEvent } from "react";
import { useAuthRole } from "../app/roleContext";
import { ErrorBanner } from "../components/ErrorBanner";
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  EmptyState,
  PageHeader,
  Spinner,
} from "../components/ui";
import {
  cancelInvitation,
  createInvitation,
  describeError,
  isMockModeEnabled,
  listInvitations,
  resendInvitation,
} from "../lib/api";
import type {
  InvitationDeliveryStatus,
  InvitationStatus,
  OrganizationInvitationOut,
} from "../types/api";

const STATUS_FILTER_OPTIONS: ReadonlyArray<{
  value: "all" | InvitationStatus;
  label: string;
}> = [
  { value: "all", label: "All" },
  { value: "pending", label: "Pending" },
  { value: "accepted", label: "Accepted" },
  { value: "cancelled", label: "Cancelled" },
  { value: "expired", label: "Expired" },
];

const EXPIRY_OPTIONS: ReadonlyArray<{ value: number; label: string }> = [
  { value: 24, label: "24 hours" },
  { value: 72, label: "72 hours (3 days)" },
  { value: 168, label: "7 days" },
  { value: 336, label: "14 days" },
];

const INVITATION_STATUS_TONE: Record<
  InvitationStatus,
  "info" | "success" | "neutral" | "warning"
> = {
  pending: "info",
  accepted: "success",
  cancelled: "neutral",
  expired: "warning",
};

const DELIVERY_STATUS_TONE: Record<
  InvitationDeliveryStatus,
  "planning" | "success" | "warning" | "neutral" | "danger"
> = {
  queued: "planning",
  sent: "success",
  uncertain: "warning",
  not_configured: "neutral",
  failed: "danger",
  skipped: "neutral",
};

const DELIVERY_STATUS_LABEL: Record<InvitationDeliveryStatus, string> = {
  queued: "Email queued",
  sent: "Email sent",
  uncertain: "Delivery uncertain",
  not_configured: "Email not configured",
  failed: "Delivery failed",
  skipped: "Email skipped",
};

function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function isValidEmailAddress(value: string): boolean {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value.trim());
}

/**
 * Team & Access Workspace (`/team`).
 *
 * Allows the active Client owner to invite external Reviewers to their organization,
 * inspect invitation lifecycle + email outbox delivery status, resend pending
 * invitations, and cancel pending invitations.
 */
export function TeamPage() {
  const queryClient = useQueryClient();
  const { role, user, isOwner, selectedOrganization, selectedOrganizationId } =
    useAuthRole();
  const isMock = isMockModeEnabled();

  const organizationId = selectedOrganizationId ?? user?.organization_id ?? undefined;
  const organizationName =
    selectedOrganization?.name ?? user?.client?.name ?? "Your Business";
  const canManageInvitations = role === "client" && isOwner && !isMock;
  const isClientOwnerView = role === "client" && (isOwner || isMock);

  const emailInputId = useId();
  const expirySelectId = useId();

  const [inviteEmail, setInviteEmail] = useState("");
  const [expiresInHours, setExpiresInHours] = useState<number>(72);
  const [statusFilter, setStatusFilter] = useState<"all" | InvitationStatus>("all");
  const [formError, setFormError] = useState<string | null>(null);
  const [actionFeedback, setActionFeedback] = useState<string | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);
  const [pendingActionId, setPendingActionId] = useState<string | null>(null);
  const [cancelTarget, setCancelTarget] = useState<OrganizationInvitationOut | null>(
    null,
  );

  const invitationsQuery = useQuery({
    queryKey: ["invitations", organizationId],
    enabled: !isMock && isClientOwnerView && Boolean(organizationId),
    queryFn: () => listInvitations({}),
  });

  const createMutation = useMutation({
    mutationFn: (payload: { email: string; expires_in_hours: number }) =>
      createInvitation(payload),
    onSuccess: (created) => {
      setInviteEmail("");
      setFormError(null);
      setActionError(null);
      setActionFeedback(
        `Invitation created for ${created.invited_email} (${DELIVERY_STATUS_LABEL[created.delivery_status]}).`,
      );
      void queryClient.invalidateQueries({ queryKey: ["invitations"] });
    },
    onError: (err) => {
      setActionFeedback(null);
      setActionError(err);
    },
  });

  const resendMutation = useMutation({
    mutationFn: (invitationId: string) => resendInvitation(invitationId),
    onMutate: (invitationId) => {
      setPendingActionId(invitationId);
      setActionError(null);
    },
    onSuccess: (updated) => {
      setActionFeedback(
        `Invitation resent to ${updated.invited_email} (${DELIVERY_STATUS_LABEL[updated.delivery_status]}).`,
      );
      void queryClient.invalidateQueries({ queryKey: ["invitations"] });
    },
    onError: (err) => {
      setActionFeedback(null);
      setActionError(err);
    },
    onSettled: () => {
      setPendingActionId(null);
    },
  });

  const cancelMutation = useMutation({
    mutationFn: (invitationId: string) => cancelInvitation(invitationId),
    onMutate: (invitationId) => {
      setPendingActionId(invitationId);
      setActionError(null);
    },
    onSuccess: (updated) => {
      setCancelTarget(null);
      setActionFeedback(`Invitation for ${updated.invited_email} was cancelled.`);
      void queryClient.invalidateQueries({ queryKey: ["invitations"] });
    },
    onError: (err) => {
      setCancelTarget(null);
      setActionFeedback(null);
      setActionError(err);
    },
    onSettled: () => {
      setPendingActionId(null);
    },
  });

  const allInvitations = useMemo(
    () => invitationsQuery.data?.invitations ?? [],
    [invitationsQuery.data?.invitations],
  );

  const invitations = useMemo(
    () =>
      statusFilter === "all"
        ? allInvitations
        : allInvitations.filter((inv) => inv.status === statusFilter),
    [allInvitations, statusFilter],
  );

  const summaryCounts = useMemo(() => {
    const counts = { pending: 0, accepted: 0, cancelled: 0, expired: 0 };
    for (const inv of allInvitations) {
      counts[inv.status] += 1;
    }
    return counts;
  }, [allInvitations]);

  const handleInviteSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setFormError(null);
    setActionError(null);
    setActionFeedback(null);

    const normalized = inviteEmail.trim().toLowerCase();
    if (!normalized) {
      setFormError("Enter the reviewer's email address.");
      return;
    }
    if (!isValidEmailAddress(normalized)) {
      setFormError("Enter a valid email address.");
      return;
    }
    if (createMutation.isPending || isMock) {
      return;
    }

    createMutation.mutate({
      email: normalized,
      expires_in_hours: expiresInHours,
    });
  };

  if (!isClientOwnerView) {
    return (
      <div className="space-y-6">
        <PageHeader
          eyebrow="Team & Access"
          title="Organization Access"
          description="Manage Reviewer invitations for your client organization."
        />
        <Card className="p-6">
          <Badge tone="warning" label="Owner access required" />
          <h2 className="mt-3 text-base font-semibold text-text-primary">
            Only the Client owner can manage Reviewer invitations
          </h2>
          <p className="mt-1.5 text-sm text-text-secondary">
            Switch to your My Business workspace as the active Client owner to invite,
            resend, or cancel Reviewer access for your organization.
          </p>
        </Card>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Team & Access"
        title="Team & Reviewer Invitations"
        description={`Manage external Reviewer access for ${organizationName}.`}
      />

      {isMock && (
        <Card className="border-info/30 bg-info/5 p-4">
          <p className="text-sm text-text-primary">
            Mock mode is active. Connect the RELAY backend API (`VITE_API_BASE_URL`) to
            create, resend, and cancel real Reviewer invitations.
          </p>
        </Card>
      )}

      {/* Owner Identity Card */}
      <Card className="p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="font-mono text-[11px] font-semibold uppercase tracking-[0.08em] text-text-metadata">
              Organization Owner
            </p>
            <p className="mt-1 text-base font-semibold text-text-primary">
              {user?.display_name ?? user?.email ?? "Client Owner"}
            </p>
            <p className="text-xs text-text-secondary">
              {user?.email ?? "Authenticated owner"} · {organizationName}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="success" label="Client Owner" />
            <Badge tone="neutral" label={`${allInvitations.length} invitations`} />
          </div>
        </div>
      </Card>

      {/* Invite Reviewer Form */}
      <Card className="p-5 sm:p-6">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold text-text-primary">
              Invite a Reviewer
            </h2>
            <p className="mt-1 text-sm text-text-secondary">
              Invited users receive a secure link to join {organizationName} with the{" "}
              <code className="rounded bg-surface-2 px-1 py-0.5 font-mono text-xs text-text-primary">
                reviewer
              </code>{" "}
              role. Email delivery is queued asynchronously via the RELAY outbox.
            </p>
          </div>
        </div>

        <form onSubmit={handleInviteSubmit} className="mt-4 space-y-4" noValidate>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <div className="sm:col-span-2">
              <label
                htmlFor={emailInputId}
                className="block text-xs font-semibold uppercase tracking-[0.06em] text-text-secondary"
              >
                Reviewer email
              </label>
              <input
                id={emailInputId}
                type="email"
                value={inviteEmail}
                onChange={(e) => {
                  setInviteEmail(e.target.value);
                  if (formError) setFormError(null);
                }}
                placeholder="reviewer@firm.in"
                disabled={!canManageInvitations || createMutation.isPending}
                className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm text-text-primary placeholder:text-text-metadata focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring disabled:opacity-60"
              />
            </div>

            <div>
              <label
                htmlFor={expirySelectId}
                className="block text-xs font-semibold uppercase tracking-[0.06em] text-text-secondary"
              >
                Expires in
              </label>
              <select
                id={expirySelectId}
                value={expiresInHours}
                onChange={(e) => setExpiresInHours(Number(e.target.value))}
                disabled={!canManageInvitations || createMutation.isPending}
                className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring disabled:opacity-60"
              >
                {EXPIRY_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {formError && (
            <p role="alert" className="text-xs font-medium text-danger">
              {formError}
            </p>
          )}

          {actionFeedback && (
            <div
              role="status"
              className="rounded-[var(--radius-control)] border border-success/30 bg-success/10 px-3 py-2 text-xs font-medium text-success"
            >
              {actionFeedback}
            </div>
          )}

          {actionError !== null && (
            <ErrorBanner
              title="Invitation action failed"
              message={describeError(actionError).message}
              code={describeError(actionError).code}
              onDismiss={() => setActionError(null)}
            />
          )}

          <div className="flex items-center justify-end gap-3">
            <Button
              type="submit"
              variant="primary"
              disabled={!canManageInvitations || createMutation.isPending}
            >
              {createMutation.isPending
                ? "Sending invitation..."
                : "Send Reviewer Invite"}
            </Button>
          </div>
        </form>
      </Card>

      {/* Invitations List */}
      <Card className="p-5 sm:p-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold text-text-primary">
              Invitations ({invitations.length})
            </h2>
            <p className="mt-0.5 text-xs text-text-secondary">
              Pending: {summaryCounts.pending} · Accepted: {summaryCounts.accepted} ·
              Cancelled: {summaryCounts.cancelled} · Expired: {summaryCounts.expired}
            </p>
          </div>

          <div
            role="group"
            aria-label="Filter invitations by status"
            className="flex flex-wrap items-center gap-1.5"
          >
            {STATUS_FILTER_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                type="button"
                aria-pressed={statusFilter === opt.value}
                onClick={() => setStatusFilter(opt.value)}
                className={`rounded-[var(--radius-control)] border px-2.5 py-1 text-xs font-medium transition-colors ${
                  statusFilter === opt.value
                    ? "border-brand-forest bg-brand-forest text-on-deep"
                    : "border-border-default bg-surface-elevated text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>

        {invitationsQuery.isLoading ? (
          <div className="flex items-center gap-2 py-10 text-sm text-text-secondary">
            <Spinner />
            <span>Loading invitations...</span>
          </div>
        ) : invitationsQuery.error ? (
          <div className="mt-4">
            <ErrorBanner
              title="Could not load invitations"
              message={describeError(invitationsQuery.error).message}
              code={describeError(invitationsQuery.error).code}
              onRetry={() => void invitationsQuery.refetch()}
            />
          </div>
        ) : invitations.length === 0 ? (
          <div className="mt-4">
            <EmptyState
              title="No invitations found"
              description={
                statusFilter === "all"
                  ? "Send a Reviewer invitation above to collaborate on reviews for this organization."
                  : `No ${statusFilter} invitations for ${organizationName}.`
              }
            />
          </div>
        ) : (
          <ul className="mt-4 divide-y divide-border-default">
            {invitations.map((inv) => {
              const isRowBusy = pendingActionId === inv.id;
              const isPending = inv.status === "pending";
              return (
                <li
                  key={inv.id}
                  className="flex flex-col gap-3 py-4 first:pt-2 last:pb-0 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="truncate text-sm font-semibold text-text-primary">
                        {inv.invited_email}
                      </span>
                      <Badge
                        tone={INVITATION_STATUS_TONE[inv.status]}
                        label={inv.status}
                      />
                      <Badge
                        tone={DELIVERY_STATUS_TONE[inv.delivery_status]}
                        label={DELIVERY_STATUS_LABEL[inv.delivery_status]}
                      />
                    </div>
                    <p className="text-xs text-text-secondary">
                      Role: <span className="font-mono">{inv.invited_role}</span> ·
                      Created {formatDateTime(inv.created_at)} · Expires{" "}
                      {formatDateTime(inv.expires_at)}
                      {inv.last_sent_at
                        ? ` · Last sent ${formatDateTime(inv.last_sent_at)}`
                        : ""}
                    </p>
                    {inv.delivery_error && (
                      <p className="text-xs text-danger">
                        Delivery note: {inv.delivery_error}
                      </p>
                    )}
                    {inv.accepted_at && (
                      <p className="text-xs text-success">
                        Accepted {formatDateTime(inv.accepted_at)}
                      </p>
                    )}
                    {inv.cancelled_at && (
                      <p className="text-xs text-text-metadata">
                        Cancelled {formatDateTime(inv.cancelled_at)}
                      </p>
                    )}
                  </div>

                  {isPending && canManageInvitations && (
                    <div className="flex shrink-0 items-center gap-2">
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        disabled={isRowBusy || resendMutation.isPending}
                        onClick={() => resendMutation.mutate(inv.id)}
                      >
                        {isRowBusy && resendMutation.isPending
                          ? "Resending..."
                          : "Resend"}
                      </Button>
                      <Button
                        type="button"
                        variant="danger"
                        size="sm"
                        disabled={isRowBusy || cancelMutation.isPending}
                        onClick={() => setCancelTarget(inv)}
                      >
                        Cancel
                      </Button>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </Card>

      <ConfirmDialog
        open={cancelTarget !== null}
        title="Cancel Reviewer invitation?"
        description={
          cancelTarget
            ? `Cancel the pending invitation for ${cancelTarget.invited_email}? They will no longer be able to accept this invitation link.`
            : ""
        }
        confirmLabel="Cancel invitation"
        confirmVariant="danger"
        pendingLabel="Cancelling..."
        isPending={cancelMutation.isPending}
        onCancel={() => setCancelTarget(null)}
        onConfirm={() => {
          if (cancelTarget) {
            cancelMutation.mutate(cancelTarget.id);
          }
        }}
      />
    </div>
  );
}
