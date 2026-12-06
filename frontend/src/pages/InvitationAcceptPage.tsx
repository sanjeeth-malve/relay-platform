import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import { useAuthRole } from "../app/roleContext";
import { ErrorBanner } from "../components/ErrorBanner";
import { RelayMark } from "../components/RelayMark";
import { Badge, Button, Card, Spinner } from "../components/ui";
import {
  acceptInvitation,
  ApiError,
  createInvitationAuthFlow,
  describeError,
  inspectInvitation,
  redeemInvitationAuthFlow,
} from "../lib/api";
import type {
  InvitationAcceptOut,
  InvitationAuthFlowRedeemOut,
  InvitationStatus,
} from "../types/api";
import { requestResendVerificationEmail } from "../utils/authSession";
import {
  clearTabInviteFlowId,
  consumeTabInviteFlowId,
  isValidInviteFlowId,
  saveTabInviteFlowId,
} from "../utils/invitationReturn";

const STATUS_BADGE_TONE: Record<
  InvitationStatus,
  "info" | "success" | "neutral" | "warning"
> = {
  pending: "info",
  accepted: "success",
  cancelled: "neutral",
  expired: "warning",
};

function formatExpiry(value: string): string {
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

/**
 * Public Reviewer Invitation Acceptance Route (`/invitations/accept?token=...`).
 *
 * Security invariants:
 * - Captures raw `token` (or opaque `invite_flow`) in memory and immediately scrubs it from the URL.
 * - Never writes raw invitation tokens to `localStorage` or `sessionStorage`.
 * - Exchanges raw token for an opaque `flow_id` (`POST /api/v1/invitations/auth-flow`) before OAuth/sign-up.
 * - Redeems `flow_id` once after auth (`POST /api/v1/invitations/auth-flow/redeem`) without auto-accepting.
 * - Requires explicit user confirmation to call `POST /api/v1/invitations/accept`.
 */
export function InvitationAcceptPage() {
  const [searchParams] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const {
    authStatus,
    user,
    sessionEmail,
    sessionMetadata,
    isLoadingUser,
    refreshAuthMe,
    logout,
    availableWorkspaces,
    switchWorkspace,
    selectOrganization,
  } = useAuthRole();

  const [token] = useState<string>(() => searchParams.get("token")?.trim() ?? "");
  const [flowId] = useState<string>(() => {
    const paramFlow = searchParams.get("invite_flow")?.trim() ?? "";
    if (isValidInviteFlowId(paramFlow)) {
      return paramFlow;
    }
    const stateFlow = (location.state as { inviteFlowId?: unknown } | null)?.inviteFlowId;
    if (isValidInviteFlowId(stateFlow)) {
      return stateFlow.trim();
    }
    return consumeTabInviteFlowId() ?? "";
  });

  useEffect(() => {
    if (typeof window === "undefined") return;
    try {
      const currentUrl = new URL(window.location.href);
      let dirty = false;
      for (const param of ["token", "invite_flow"]) {
        if (currentUrl.searchParams.has(param)) {
          currentUrl.searchParams.delete(param);
          dirty = true;
        }
      }
      if (dirty) {
        const cleanSearch = currentUrl.searchParams.toString();
        const nextUrl = `${currentUrl.pathname}${cleanSearch ? `?${cleanSearch}` : ""}${currentUrl.hash}`;
        window.history.replaceState(window.history.state, "", nextUrl);
      }
    } catch {
      // Best-effort URL scrubbing.
    }
  }, []);

  const [acceptedResult, setAcceptedResult] = useState<InvitationAcceptOut | null>(null);
  const [redeemedContext, setRedeemedContext] =
    useState<InvitationAuthFlowRedeemOut | null>(null);
  const [verificationFeedback, setVerificationFeedback] = useState<string | null>(null);
  const [isResendingVerification, setIsResendingVerification] = useState(false);

  const inspectQuery = useQuery({
    queryKey: ["invitation-inspect", token],
    enabled: token.length > 0 && flowId.length === 0,
    retry: false,
    queryFn: () => inspectInvitation(token),
  });

  const authFlowMutation = useMutation({
    mutationFn: (rawToken: string) => createInvitationAuthFlow(rawToken),
    onSuccess: (created) => {
      saveTabInviteFlowId(created.flow_id);
      navigate("/login", {
        state: { inviteFlowId: created.flow_id },
      });
    },
  });

  const isEmailUnverified =
    authStatus === "email_verification_required" ||
    (Boolean(sessionEmail) && sessionMetadata?.emailVerified === false) ||
    user?.email_verified === false;

  const hasSession =
    Boolean(sessionEmail || user) &&
    authStatus !== "unauthenticated" &&
    authStatus !== "idle";

  const redeemQuery = useQuery({
    queryKey: ["invitation-flow-redeem", flowId],
    enabled:
      flowId.length > 0 &&
      token.length === 0 &&
      hasSession &&
      !isEmailUnverified &&
      !isLoadingUser &&
      authStatus !== "initializing" &&
      redeemedContext === null &&
      acceptedResult === null,
    retry: false,
    queryFn: async () => {
      const redeemed = await redeemInvitationAuthFlow(flowId);
      clearTabInviteFlowId();
      setRedeemedContext(redeemed);
      return redeemed;
    },
  });

  const acceptMutation = useMutation({
    mutationFn: (payload: { token?: string; accept_proof?: string }) =>
      acceptInvitation(payload),
    onSuccess: async (result) => {
      clearTabInviteFlowId();
      setAcceptedResult(result);
      await refreshAuthMe();
    },
  });

  const activeError = acceptMutation.error ?? redeemQuery.error;
  const isEmailMismatchError =
    activeError instanceof ApiError &&
    activeError.status === 403 &&
    activeError.message.toLowerCase().includes("email");

  const handleResendVerification = async () => {
    const email = sessionEmail ?? user?.email;
    if (!email || isResendingVerification) return;
    setIsResendingVerification(true);
    setVerificationFeedback(null);
    try {
      const result = await requestResendVerificationEmail(
        email,
        flowId ? { inviteFlowId: flowId } : undefined,
      );
      setVerificationFeedback(result.message);
    } finally {
      setIsResendingVerification(false);
    }
  };

  const inspect = inspectQuery.data;
  const preview = redeemedContext ?? inspect;
  const hasEntryCredential = token.length > 0 || flowId.length > 0;

  return (
    <div className="flex min-h-screen w-full flex-col items-center justify-center bg-canvas px-4 py-10 text-text-primary">
      <div className="w-full max-w-lg space-y-5">
        <div className="flex items-center justify-between">
          <Link
            to="/"
            className="inline-flex items-center gap-2 text-sm font-semibold text-text-primary"
          >
            <RelayMark />
            <span>RELAY</span>
          </Link>
          <span className="font-mono text-[11px] uppercase tracking-[0.08em] text-text-metadata">
            Reviewer Invitation
          </span>
        </div>

        <Card className="p-6 sm:p-8">
          {!hasEntryCredential ? (
            <div className="space-y-4">
              <Badge tone="warning" label="Missing token" />
              <h1 className="text-xl font-semibold text-text-primary">
                Invitation link is incomplete
              </h1>
              <p className="text-sm text-text-secondary">
                Open the full invitation link from your email, or sign in to your existing
                RELAY account. Public Reviewer self-registration is not available.
              </p>
              <div className="pt-2">
                <Link
                  to="/login"
                  className="inline-flex h-10 items-center rounded-[var(--radius-control)] bg-brand-forest px-4 text-sm font-medium text-on-deep transition-colors hover:bg-brand-forest/90"
                >
                  Go to Sign in
                </Link>
              </div>
            </div>
          ) : inspectQuery.isLoading || redeemQuery.isLoading ? (
            <div className="flex items-center gap-3 py-8 text-sm text-text-secondary">
              <Spinner />
              <span>Verifying invitation details...</span>
            </div>
          ) : inspectQuery.isError ? (
            <div className="space-y-4">
              <Badge tone="danger" label="Invalid invitation" />
              <h1 className="text-xl font-semibold text-text-primary">
                This invitation could not be verified
              </h1>
              <ErrorBanner
                title="Invitation lookup failed"
                message={describeError(inspectQuery.error).message}
                code={describeError(inspectQuery.error).code}
              />
              <div className="pt-2">
                <Link
                  to="/login"
                  className="inline-flex h-10 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-4 text-sm font-medium text-text-primary hover:bg-surface-hover"
                >
                  Return to Sign in
                </Link>
              </div>
            </div>
          ) : redeemQuery.isError ? (
            <div className="space-y-4">
              <Badge tone="danger" label="Invitation flow error" />
              <h1 className="text-xl font-semibold text-text-primary">
                {isEmailMismatchError
                  ? "Signed in with a different email"
                  : "Unable to restore invitation"}
              </h1>
              <ErrorBanner
                title="Invitation flow could not be redeemed"
                message={describeError(redeemQuery.error).message}
                code={describeError(redeemQuery.error).code}
              />
              <div className="flex flex-wrap items-center gap-2.5 pt-2">
                {isEmailMismatchError ? (
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={() => {
                      saveTabInviteFlowId(flowId);
                      void logout();
                    }}
                  >
                    Sign out & switch account
                  </Button>
                ) : (
                  <Link
                    to="/login"
                    className="inline-flex h-10 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-4 text-sm font-medium text-text-primary hover:bg-surface-hover"
                  >
                    Return to Sign in
                  </Link>
                )}
              </div>
            </div>
          ) : acceptedResult ? (
            <div className="space-y-4">
              <Badge tone="success" label="Invitation accepted" />
              <h1 className="text-xl font-semibold text-text-primary">
                You have joined {preview?.organization_name ?? "the organization"}
              </h1>
              <p className="text-sm text-text-secondary">
                Your <code className="font-mono text-xs">reviewer</code> membership is now
                active. You can open the Review Queue to start reviewing tasks and items
                for this organization.
              </p>
              <div className="flex flex-wrap items-center gap-3 pt-2">
                <Button
                  type="button"
                  variant="primary"
                  onClick={() => {
                    switchWorkspace("review_work");
                    const joinedOrgId =
                      acceptedResult.membership.organization_id ||
                      acceptedResult.invitation.organization_id;
                    if (joinedOrgId) {
                      selectOrganization(joinedOrgId);
                    }
                    navigate("/reviews", { replace: true });
                  }}
                >
                  Open Review Queue
                </Button>
                {availableWorkspaces.includes("my_business") && (
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={() => {
                      switchWorkspace("my_business");
                      navigate("/app", { replace: true });
                    }}
                  >
                    Go to My Business
                  </Button>
                )}
              </div>
            </div>
          ) : preview ? (
            <div className="space-y-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="font-mono text-[11px] font-semibold uppercase tracking-[0.08em] text-text-metadata">
                  Organization Invitation
                </p>
                <Badge
                  tone={
                    "is_expired" in preview &&
                    preview.is_expired &&
                    preview.status === "pending"
                      ? "warning"
                      : STATUS_BADGE_TONE[preview.status]
                  }
                  label={
                    "is_expired" in preview &&
                    preview.is_expired &&
                    preview.status === "pending"
                      ? "expired"
                      : preview.status
                  }
                />
              </div>

              <div>
                <h1 className="text-xl font-semibold text-text-primary">
                  Join {preview.organization_name} as a Reviewer
                </h1>
                <p className="mt-1.5 text-sm text-text-secondary">
                  Invited email:{" "}
                  <span className="font-mono text-text-primary">
                    {preview.invited_email_masked}
                  </span>{" "}
                  · Role:{" "}
                  <span className="font-mono text-text-primary">
                    {preview.invited_role}
                  </span>
                </p>
                <p className="mt-1 text-xs text-text-metadata">
                  Expires {formatExpiry(preview.expires_at)}
                </p>
              </div>

              {!preview.can_accept ? (
                <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-4 text-sm text-text-secondary">
                  {preview.status === "accepted" ? (
                    <p>
                      This invitation has already been accepted. Sign in with the invited
                      account to access the workspace.
                    </p>
                  ) : preview.status === "cancelled" ? (
                    <p>
                      This invitation was cancelled by the organization owner and can no
                      longer be accepted.
                    </p>
                  ) : (
                    <p>
                      This invitation has expired. Ask the organization owner to send you
                      a fresh invitation.
                    </p>
                  )}
                  <div className="mt-4">
                    <Link
                      to="/login"
                      className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3.5 text-xs font-medium text-text-primary hover:bg-surface-hover"
                    >
                      Go to Sign in
                    </Link>
                  </div>
                </div>
              ) : isLoadingUser || authStatus === "initializing" ? (
                <div className="flex items-center gap-2 py-4 text-sm text-text-secondary">
                  <Spinner />
                  <span>Checking your session...</span>
                </div>
              ) : !hasSession ? (
                <div className="space-y-4 rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-4">
                  <p className="text-sm text-text-secondary">
                    Sign in or create an account with{" "}
                    <span className="font-mono text-text-primary">
                      {preview.invited_email_masked}
                    </span>{" "}
                    to accept this invitation. Public Reviewer registration is disabled.
                  </p>
                  {authFlowMutation.error !== null && (
                    <ErrorBanner
                      title="Unable to start authentication flow"
                      message={describeError(authFlowMutation.error).message}
                      code={describeError(authFlowMutation.error).code}
                    />
                  )}
                  <div className="flex flex-wrap items-center gap-2.5">
                    <Button
                      type="button"
                      variant="primary"
                      disabled={authFlowMutation.isPending}
                      onClick={() => {
                        if (token) {
                          authFlowMutation.mutate(token);
                        }
                      }}
                    >
                      {authFlowMutation.isPending
                        ? "Preparing sign-in..."
                        : "Sign in or create account"}
                    </Button>
                  </div>
                </div>
              ) : isEmailUnverified ? (
                <div className="space-y-4 rounded-[var(--radius-control)] border border-warning/30 bg-warning/10 p-4">
                  <h2 className="text-sm font-semibold text-text-primary">
                    Verify your email address first
                  </h2>
                  <p className="text-sm text-text-secondary">
                    Signed in as{" "}
                    <span className="font-mono text-text-primary">
                      {sessionEmail ?? user?.email}
                    </span>
                    . Email verification is required before accepting an organization
                    invitation.
                  </p>
                  {verificationFeedback && (
                    <p className="text-xs font-medium text-text-primary">
                      {verificationFeedback}
                    </p>
                  )}
                  <div className="flex flex-wrap items-center gap-2.5">
                    <Button
                      type="button"
                      variant="primary"
                      size="sm"
                      disabled={isResendingVerification}
                      onClick={() => void handleResendVerification()}
                    >
                      {isResendingVerification
                        ? "Sending..."
                        : "Resend verification email"}
                    </Button>
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => void refreshAuthMe()}
                    >
                      I verified my email
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => void logout()}
                    >
                      Sign out
                    </Button>
                  </div>
                </div>
              ) : (
                <div className="space-y-4">
                  <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-4 py-3 text-xs text-text-secondary">
                    Signed in as{" "}
                    <span className="font-mono font-medium text-text-primary">
                      {sessionEmail ?? user?.email}
                    </span>
                  </div>

                  {acceptMutation.error !== null && (
                    <ErrorBanner
                      title="Could not accept invitation"
                      message={describeError(acceptMutation.error).message}
                      code={describeError(acceptMutation.error).code}
                    />
                  )}

                  <div className="flex flex-wrap items-center gap-3">
                    <Button
                      type="button"
                      variant="primary"
                      disabled={acceptMutation.isPending}
                      onClick={() => {
                        if (redeemedContext?.accept_proof) {
                          acceptMutation.mutate({
                            accept_proof: redeemedContext.accept_proof,
                          });
                        } else if (token) {
                          acceptMutation.mutate({ token });
                        }
                      }}
                    >
                      {acceptMutation.isPending
                        ? "Accepting invitation..."
                        : `Accept Invitation to ${preview.organization_name}`}
                    </Button>
                    <Button
                      type="button"
                      variant={isEmailMismatchError ? "secondary" : "ghost"}
                      disabled={acceptMutation.isPending}
                      onClick={() => {
                        clearTabInviteFlowId();
                        void logout();
                      }}
                    >
                      {isEmailMismatchError ? "Sign out & switch account" : "Sign out"}
                    </Button>
                  </div>
                </div>
              )}
            </div>
          ) : flowId.length > 0 && !hasSession ? (
            <div className="space-y-4">
              <Badge tone="info" label="Sign in required" />
              <h1 className="text-xl font-semibold text-text-primary">
                Sign in to continue your invitation
              </h1>
              <p className="text-sm text-text-secondary">
                Sign in or verify your email with the invited address to restore and
                accept your organization invitation.
              </p>
              <Button
                type="button"
                variant="primary"
                onClick={() => {
                  saveTabInviteFlowId(flowId);
                  navigate("/login", { state: { inviteFlowId: flowId } });
                }}
              >
                Go to Sign in
              </Button>
            </div>
          ) : flowId.length > 0 && isEmailUnverified ? (
            <div className="space-y-4">
              <Badge tone="warning" label="Email verification required" />
              <h1 className="text-xl font-semibold text-text-primary">
                Verify your email address first
              </h1>
              <p className="text-sm text-text-secondary">
                Signed in as{" "}
                <span className="font-mono text-text-primary">
                  {sessionEmail ?? user?.email}
                </span>
                . Complete email verification before continuing.
              </p>
              {verificationFeedback && (
                <p className="text-xs font-medium text-text-primary">
                  {verificationFeedback}
                </p>
              )}
              <div className="flex flex-wrap items-center gap-2.5">
                <Button
                  type="button"
                  variant="primary"
                  size="sm"
                  disabled={isResendingVerification}
                  onClick={() => void handleResendVerification()}
                >
                  {isResendingVerification ? "Sending..." : "Resend verification email"}
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => void refreshAuthMe()}
                >
                  I verified my email
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    clearTabInviteFlowId();
                    void logout();
                  }}
                >
                  Sign out
                </Button>
              </div>
            </div>
          ) : null}
        </Card>
      </div>
    </div>
  );
}
