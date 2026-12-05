import type { AuthSessionMetadata, AuthStatus } from "../app/roleContext";
import { Button } from "./Button";
import { StatusBadge } from "./StatusBadge";

export interface ProfileSecuritySectionProps {
  authMode: "dev" | "prod";
  authProvider: string | null;
  authStatus: AuthStatus;
  emailVerified: boolean | null;
  sessionEmail: string | null;
  sessionMetadata: AuthSessionMetadata | null;
  isMockMode: boolean;
  onSignOut: () => void;
}

function formatProviderLabel(
  authMode: "dev" | "prod",
  authProvider: string | null,
  isMockMode: boolean,
): string {
  if (isMockMode) return "Local Mock Preview (VITE_USE_MOCKS=true)";
  if (authMode === "dev" || authProvider === "dev") {
    return "Local Development Header (AUTH_MODE=dev)";
  }
  if (authProvider === "google") {
    return "Supabase Auth · Google OAuth (PKCE)";
  }
  if (authProvider === "email") {
    return "Supabase Auth · Email & Password";
  }
  return `Supabase Auth (${authProvider ?? "JWT"})`;
}

function formatTimestamp(iso: string | null): string {
  if (!iso) return "Unavailable";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return "Unavailable";
  return parsed.toLocaleString("en-IN", {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

export function ProfileSecuritySection({
  authMode,
  authProvider,
  authStatus,
  emailVerified,
  sessionEmail,
  sessionMetadata,
  isMockMode,
  onSignOut,
}: ProfileSecuritySectionProps) {
  const effectiveProvider = sessionMetadata?.provider ?? authProvider;
  const providerLabel = formatProviderLabel(authMode, effectiveProvider, isMockMode);
  const canSignOut = !isMockMode && authStatus === "authenticated";

  return (
    <section aria-labelledby="profile-security-heading" className="pt-6">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2
          id="profile-security-heading"
          className="font-mono text-[11px] font-semibold uppercase tracking-wider text-text-metadata"
        >
          Authentication &amp; Active Session
        </h2>
        <StatusBadge
          tone={
            isMockMode ? "amber" : authStatus === "authenticated" ? "emerald" : "neutral"
          }
          label={
            isMockMode
              ? "Preview Session"
              : authMode === "prod"
                ? "ES256 JWKS Verified"
                : "Dev Auth Mode"
          }
          showDot
        />
      </div>

      <div className="divide-y divide-border-default overflow-hidden rounded-[var(--radius-control)] border border-border-default bg-surface-1">
        {/* Provider & Verification */}
        <div className="flex flex-col justify-between gap-3 px-4 py-3.5 sm:flex-row sm:items-center">
          <div className="min-w-0 space-y-0.5">
            <span className="block text-[13px] font-medium text-text-primary">
              Authentication Provider
            </span>
            <p className="text-xs text-text-secondary">
              {providerLabel}
              {sessionEmail ? ` · ${sessionEmail}` : ""}
            </p>
          </div>
          <StatusBadge
            tone={emailVerified === true ? "emerald" : "neutral"}
            label={
              emailVerified === true
                ? "Verified Identity"
                : emailVerified === false
                  ? authMode === "prod"
                    ? "Email Unverified"
                    : "Dev Identity"
                  : "Verified by Backend"
            }
            showDot={false}
          />
        </div>

        {/* Current Browser Session Metadata */}
        <div className="flex flex-col justify-between gap-3 px-4 py-3.5 sm:flex-row sm:items-center">
          <div className="min-w-0 space-y-0.5">
            <span className="block text-[13px] font-medium text-text-primary">
              Current Browser Session
            </span>
            {sessionMetadata?.expiresAt || sessionMetadata?.lastSignInAt ? (
              <p className="font-mono text-[11px] text-text-secondary">
                {sessionMetadata.lastSignInAt
                  ? `Last sign-in: ${formatTimestamp(sessionMetadata.lastSignInAt)}`
                  : "Active Supabase session"}
                {sessionMetadata.expiresAt
                  ? ` · Access token expires: ${formatTimestamp(sessionMetadata.expiresAt)}`
                  : ""}
              </p>
            ) : (
              <p className="text-xs text-text-secondary">
                {isMockMode
                  ? "No Supabase session exists while running in VITE_USE_MOCKS=true preview."
                  : "Authenticated via backend development role mapping (no JWT expiry in dev mode)."}
              </p>
            )}
          </div>

          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={!canSignOut}
            onClick={onSignOut}
          >
            {canSignOut ? "Sign Out" : "Sign Out Unavailable"}
          </Button>
        </div>

        {/* Multi-Session & Enterprise SSO Reality */}
        <div className="flex flex-col justify-between gap-3 px-4 py-3.5 sm:flex-row sm:items-center">
          <div className="min-w-0 space-y-0.5">
            <span className="block text-[13px] font-medium text-text-primary">
              Multi-Device Sessions &amp; Enterprise SSO
            </span>
            <p className="text-xs text-text-secondary">
              Supabase client auth maintains the current browser session with PKCE and
              automatic token refresh. Cross-device session revocation and SAML SSO are
              not configured on this deployment.
            </p>
          </div>
          <StatusBadge tone="neutral" label="Single-Session Scope" showDot={false} />
        </div>

        {/* Server-Side Security Guarantees */}
        <div className="flex flex-col justify-between gap-3 px-4 py-3.5 sm:flex-row sm:items-center">
          <div className="min-w-0 space-y-0.5">
            <span className="block text-[13px] font-medium text-text-primary">
              Authorization &amp; Privilege Escalation Controls
            </span>
            <p className="text-xs text-text-secondary">
              Protected fields (<code className="font-mono">role</code>,{" "}
              <code className="font-mono">organization_id</code>,{" "}
              <code className="font-mono">is_active</code>) cannot be altered via profile
              updates, and private avatars use short-lived server-signed URLs.
            </p>
          </div>
          <StatusBadge tone="emerald" label="Server Enforced" showDot={false} />
        </div>
      </div>
    </section>
  );
}
