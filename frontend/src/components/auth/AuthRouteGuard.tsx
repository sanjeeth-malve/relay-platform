import type { ReactNode } from "react";
import { Link, Navigate, useLocation } from "react-router";
import { useAuthRole } from "../../app/roleContext";
import {
  resolveRequiredRolesForPath,
  resolveWorkspaceForRequiredRoles,
} from "../../app/workspaceNavigation";
import { OrganizationSelector } from "./OrganizationSelector";

function StatusShellCard({
  eyebrow,
  title,
  description,
  onRetry,
  onSignOut,
  children,
}: {
  eyebrow: string;
  title: string;
  description: string;
  onRetry?: () => void;
  onSignOut?: () => void;
  children?: ReactNode;
}) {
  return (
    <div className="flex min-h-screen w-full items-center justify-center bg-canvas px-4 py-10 text-text-primary">
      <div className="w-full max-w-lg rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-6 shadow-[var(--shadow-surface)] sm:p-8">
        <p className="font-mono text-[11px] font-semibold uppercase tracking-[0.08em] text-text-metadata">
          {eyebrow}
        </p>
        <h1 className="mt-2 text-xl font-semibold text-text-primary">{title}</h1>
        <p className="mt-2 text-sm leading-relaxed text-text-secondary">{description}</p>
        {children && <div className="mt-5">{children}</div>}
        {(onRetry || onSignOut) && (
          <div className="mt-6 flex flex-wrap items-center gap-2.5">
            {onRetry && (
              <button
                type="button"
                onClick={onRetry}
                className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-brand-forest bg-brand-forest px-4 text-xs font-medium text-on-deep transition-colors hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                Retry verification
              </button>
            )}
            {onSignOut && (
              <button
                type="button"
                onClick={onSignOut}
                className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-4 text-xs font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                Sign out
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

/**
 * Central protected-route boundary wrapping `AppShell`.
 * Never renders authenticated workspace chrome or domain pages until session
 * restoration and backend `/api/v1/auth/me` verification succeed.
 */
export function AuthRouteGuard({ children }: { children: ReactNode }) {
  const location = useLocation();
  const {
    hasAuthProvider,
    authStatus,
    authError,
    role,
    isLoadingUser,
    isDevOrMockMode,
    requiresOrganizationSelection,
    availableWorkspaces,
    switchWorkspace,
    refreshAuthMe,
    requestLogout,
  } = useAuthRole();

  if (!hasAuthProvider && authStatus === "idle") {
    return <>{children}</>;
  }

  if (authStatus === "initializing" || (isLoadingUser && authStatus === "idle")) {
    return (
      <StatusShellCard
        eyebrow="RELAY Session"
        title="Restoring your workspace session"
        description="Verifying authentication credentials and backend organization permissions..."
      />
    );
  }

  if (authStatus === "unauthenticated") {
    const returnTarget = `${location.pathname}${location.search}`;
    return <Navigate to="/login" state={{ from: returnTarget }} replace />;
  }

  if (authStatus === "email_verification_required") {
    return (
      <StatusShellCard
        eyebrow="Email Verification Required"
        title="Verify your email address"
        description={
          authError ||
          "Check your inbox for a confirmation link before accessing RELAY workspaces or creating an organization."
        }
        onRetry={() => void refreshAuthMe()}
        onSignOut={requestLogout}
      />
    );
  }

  if (authStatus === "onboarding_required") {
    return <Navigate to="/onboarding" replace />;
  }

  if (authStatus === "missing_profile") {
    return (
      <StatusShellCard
        eyebrow="Access Denied"
        title="RELAY profile not provisioned"
        description={
          authError ||
          "Your sign-in succeeded, but no RELAY user profile is provisioned for this account. Ask an administrator to provision your profile."
        }
        onRetry={() => void refreshAuthMe()}
        onSignOut={requestLogout}
      />
    );
  }

  if (authStatus === "inactive_account") {
    return (
      <StatusShellCard
        eyebrow="Account Inactive"
        title="Your RELAY account is deactivated"
        description={
          authError ||
          "Your user profile is currently marked inactive. Contact your RELAY administrator to restore access."
        }
        onSignOut={requestLogout}
      />
    );
  }

  if (authStatus === "no_organization_access") {
    return (
      <StatusShellCard
        eyebrow="Organization Access Pending"
        title="No active organization membership assigned"
        description={
          authError ||
          "Your RELAY staff account does not have any active client organizations assigned yet. Ask an administrator to assign an organization membership."
        }
        onRetry={() => void refreshAuthMe()}
        onSignOut={requestLogout}
      />
    );
  }

  if (authStatus === "prod_auth_unavailable") {
    return (
      <StatusShellCard
        eyebrow="Service Unavailable (503)"
        title="Authentication service temporarily unavailable"
        description={
          authError ||
          "Backend production authentication is unavailable or misconfigured. Please try again shortly."
        }
        onRetry={() => void refreshAuthMe()}
        onSignOut={requestLogout}
      />
    );
  }

  if (authStatus === "error") {
    return (
      <StatusShellCard
        eyebrow="Verification Error"
        title="Unable to verify workspace permissions"
        description={
          authError ||
          "We could not reach the RELAY backend to verify your account permissions."
        }
        onRetry={() => void refreshAuthMe()}
        onSignOut={requestLogout}
      />
    );
  }

  // Dev/mock fallback when auth is in explicit dev or mock mode works once resolved or idle in tests.
  const canEnterWorkspace =
    authStatus === "authenticated" ||
    authStatus === "mock" ||
    (isDevOrMockMode && authStatus === "idle");

  if (!canEnterWorkspace) {
    return <Navigate to="/login" replace />;
  }

  if (requiresOrganizationSelection) {
    return (
      <div className="min-h-screen w-full bg-canvas px-4 py-12 text-text-primary">
        <OrganizationSelector variant="picker" />
        <div className="mt-6 text-center">
          <button
            type="button"
            onClick={requestLogout}
            className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 px-4 text-xs font-medium text-text-secondary transition-colors hover:bg-surface-hover hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            Sign out
          </button>
        </div>
      </div>
    );
  }

  const requiredRoles = resolveRequiredRolesForPath(location.pathname);
  if (requiredRoles && !requiredRoles.includes(role)) {
    const targetWorkspace = resolveWorkspaceForRequiredRoles(requiredRoles);
    const canRecoverWorkspace =
      targetWorkspace !== null && availableWorkspaces.includes(targetWorkspace);
    const targetLabel = targetWorkspace === "review_work" ? "Review Work" : "My Business";

    return (
      <StatusShellCard
        eyebrow="Role Restricted"
        title="You do not have access to this workspace area"
        description={`The route ${location.pathname} requires ${requiredRoles.join(" or ")} permissions. Your active backend role is ${role}.`}
        onRetry={() => void refreshAuthMe()}
        onSignOut={requestLogout}
      >
        <div className="flex flex-wrap items-center gap-2.5">
          {canRecoverWorkspace && targetWorkspace && (
            <button
              type="button"
              onClick={() => {
                switchWorkspace(targetWorkspace);
              }}
              className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-brand-forest bg-brand-forest px-4 text-xs font-medium text-on-deep transition-colors hover:bg-brand-forest/90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
            >
              Switch to {targetLabel}
            </button>
          )}
          <Link
            to="/app"
            className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-4 text-xs font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            Return to Workspace
          </Link>
        </div>
      </StatusShellCard>
    );
  }

  return <>{children}</>;
}
