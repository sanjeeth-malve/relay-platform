import { useEffect, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router";
import { useAuthRole } from "../app/roleContext";
import { SilkHeroCanvas } from "../components/SilkHeroCanvas";
import {
  exchangeOAuthCodeOnce,
  extractOAuthCallbackError,
  getSupabaseClient,
  isSupabaseAuthConfigured,
} from "../services/supabaseAuth";
import {
  isValidInviteFlowId,
  peekTabInviteFlowId,
  saveTabInviteFlowId,
} from "../utils/invitationReturn";
import { requestResendVerificationEmail } from "../utils/authSession";

function stripOAuthCallbackQueryParams(): void {
  if (typeof window === "undefined" || window.location.pathname !== "/auth/callback") {
    return;
  }
  try {
    const cleanUrl = new URL(window.location.href);
    let dirty = false;
    for (const param of [
      "code",
      "sb_flow_id",
      "invite_flow",
      "error",
      "error_description",
      "error_code",
    ]) {
      if (cleanUrl.searchParams.has(param)) {
        cleanUrl.searchParams.delete(param);
        dirty = true;
      }
    }
    if (dirty) {
      window.history.replaceState(window.history.state, "", cleanUrl.toString());
    }
  } catch {
    // Best-effort URL cleanup after callback completion.
  }
}

/**
 * Public Supabase OAuth callback handler (`/auth/callback`).
 * Exchanges the single-use PKCE authorization code once, restores the Supabase session,
 * and delegates role/organization resolution strictly to backend `/api/v1/auth/me`.
 */
export function OAuthCallbackPage() {
  const location = useLocation();
  const navigate = useNavigate();
  const {
    authStatus,
    authError,
    isLoadingUser,
    sessionEmail,
    refreshAuthMe,
    requestLogout,
  } = useAuthRole();
  const [resendNotice, setResendNotice] = useState<{
    ok: boolean;
    message: string;
  } | null>(null);
  const [isResending, setIsResending] = useState(false);
  const [callbackError, setCallbackError] = useState<string | null>(() =>
    extractOAuthCallbackError(location.search, location.hash),
  );
  const [checkedNoSession, setCheckedNoSession] = useState(false);
  const [exchangeSettledWithSession, setExchangeSettledWithSession] = useState(false);
  const [inviteFlowId] = useState<string | null>(() => {
    const params = new URLSearchParams(
      location.search.startsWith("?") ? location.search.slice(1) : location.search,
    );
    const paramFlow = params.get("invite_flow")?.trim() ?? "";
    if (isValidInviteFlowId(paramFlow)) {
      return paramFlow;
    }
    return peekTabInviteFlowId();
  });

  useEffect(() => {
    if (typeof window === "undefined" || window.location.pathname !== "/auth/callback") {
      return;
    }
    try {
      const cleanUrl = new URL(window.location.href);
      if (cleanUrl.searchParams.has("invite_flow")) {
        cleanUrl.searchParams.delete("invite_flow");
        window.history.replaceState(window.history.state, "", cleanUrl.toString());
      }
    } catch {
      // Best-effort invite_flow scrubbing.
    }
  }, []);

  useEffect(() => {
    const urlError = extractOAuthCallbackError(location.search, location.hash);
    if (urlError) {
      setCallbackError(urlError);
      return;
    }

    if (!isSupabaseAuthConfigured()) {
      setCallbackError("Supabase authentication is not configured in this environment.");
      return;
    }

    let cancelled = false;
    const params = new URLSearchParams(
      location.search.startsWith("?") ? location.search.slice(1) : location.search,
    );
    const code = params.get("code")?.trim() ?? "";

    async function completeCallback() {
      if (code) {
        const outcome = await exchangeOAuthCodeOnce(code);
        if (cancelled) return;
        if (!outcome.ok) {
          setCallbackError(outcome.message);
          return;
        }
        stripOAuthCallbackQueryParams();
        setExchangeSettledWithSession(true);
        await refreshAuthMe(outcome.session);
        return;
      }

      const client = getSupabaseClient();
      if (!client) return;

      const { data, error } = await client.auth.getSession();
      if (cancelled) return;
      if (error) {
        setCallbackError(
          error.message || "Unable to restore session after Google sign-in.",
        );
        return;
      }
      if (data?.session) {
        setExchangeSettledWithSession(true);
        await refreshAuthMe(data.session);
      } else {
        setCheckedNoSession(true);
      }
    }

    void completeCallback();
    return () => {
      cancelled = true;
    };
  }, [location.hash, location.search, refreshAuthMe]);

  useEffect(() => {
    if (callbackError) return;
    if (authStatus === "onboarding_required") {
      navigate("/onboarding", { replace: true });
      return;
    }
    if (
      authStatus === "authenticated" ||
      authStatus === "mock" ||
      authStatus === "missing_profile" ||
      authStatus === "inactive_account" ||
      authStatus === "no_organization_access" ||
      authStatus === "prod_auth_unavailable"
    ) {
      if (inviteFlowId) {
        saveTabInviteFlowId(inviteFlowId);
        navigate("/invitations/accept", {
          replace: true,
          state: { inviteFlowId },
        });
        return;
      }
      navigate("/app", { replace: true });
    }
  }, [authStatus, callbackError, inviteFlowId, navigate]);

  const isVerificationRequired =
    !callbackError && authStatus === "email_verification_required";

  const effectiveError = isVerificationRequired
    ? null
    : (callbackError ??
      (checkedNoSession && !isLoadingUser && authStatus === "unauthenticated"
        ? "Google sign-in returned without an active session. Please try signing in again."
        : null) ??
      (!isLoadingUser &&
      (authStatus === "error" ||
        (exchangeSettledWithSession && authStatus === "unauthenticated"))
        ? (authError ??
          "Unable to verify your RELAY workspace permissions. Please sign in again.")
        : null));

  const handleResendVerification = async () => {
    if (!sessionEmail || isResending) return;
    setIsResending(true);
    setResendNotice(null);
    const result = await requestResendVerificationEmail(
      sessionEmail,
      inviteFlowId ? { inviteFlowId } : undefined,
    );
    setIsResending(false);
    setResendNotice(result);
  };

  return (
    <main
      data-relay-surface="landing"
      className="relay-landing relative isolate flex min-h-dvh w-full flex-col overflow-x-hidden"
    >
      <div aria-hidden="true" className="absolute inset-0 z-0">
        <SilkHeroCanvas
          className="h-full w-full"
          interactive={false}
          variant="backdrop"
        />
      </div>

      <div className="relative z-10 mx-auto flex min-h-dvh w-full max-w-[var(--rl-max-w-narrow)] items-center justify-center px-[var(--rl-gutter-x)] py-12">
        <div className="rl-surface rl-surface--elevated w-full max-w-md p-6 sm:p-8">
          <p className="rl-type-eyebrow mb-2">RELAY Authentication</p>
          <h1 className="rl-type-headline text-2xl font-normal">
            {isVerificationRequired
              ? "Verify your email address"
              : effectiveError
                ? "Unable to complete Google sign-in"
                : "Completing sign-in"}
          </h1>
          <p className="rl-type-body mt-2 text-sm">
            {isVerificationRequired
              ? (authError ??
                `Verify your email address${sessionEmail ? ` (${sessionEmail})` : ""} before accessing RELAY workspaces.`)
              : effectiveError
                ? effectiveError
                : "Verifying your session and loading authorized RELAY workspace permissions..."}
          </p>

          {isVerificationRequired && (
            <div className="mt-5 space-y-4">
              {resendNotice && (
                <div
                  role="alert"
                  className={`rounded-[var(--rl-radius-md)] border px-3 py-2 text-xs leading-relaxed ${
                    resendNotice.ok
                      ? "border-[var(--rl-color-accent-sage)]/40 bg-[var(--rl-color-accent-sage)]/10 text-[var(--rl-color-text-primary)]"
                      : "border-[var(--rl-color-status-error)]/35 bg-[var(--rl-color-status-error-bg)] text-[var(--rl-color-status-error)]"
                  }`}
                >
                  {resendNotice.message}
                </div>
              )}
              <div className="flex flex-wrap items-center gap-3">
                {sessionEmail && (
                  <button
                    type="button"
                    disabled={isResending}
                    onClick={() => void handleResendVerification()}
                    className="rl-btn rl-btn--forest rl-btn--md"
                  >
                    {isResending ? "Sending..." : "Resend verification email"}
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => void refreshAuthMe()}
                  className="rl-btn rl-btn--ghost rl-btn--md"
                >
                  I have verified — Continue
                </button>
                <button
                  type="button"
                  onClick={() => {
                    requestLogout();
                    navigate("/login", { replace: true });
                  }}
                  className="rl-text-link text-xs"
                >
                  Sign out
                </button>
              </div>
            </div>
          )}

          {effectiveError && (
            <div className="mt-6 flex flex-wrap items-center gap-3">
              <Link to="/login" className="rl-btn rl-btn--forest rl-btn--md">
                Back to sign in
              </Link>
              <Link to="/" className="rl-text-link text-xs">
                Return to RELAY
              </Link>
            </div>
          )}
        </div>
      </div>
    </main>
  );
}
