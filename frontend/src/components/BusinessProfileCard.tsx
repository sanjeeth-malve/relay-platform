import { useEffect, useState, type FormEvent } from "react";
import { useAuthRole } from "../app/roleContext";
import {
  ApiError,
  isDevAuthModeEnabled,
  isMockModeEnabled,
  updateBusinessProfile,
} from "../lib/api";
import type { ClientBusiness } from "../types/api";
import { findStateByCode } from "../utils/onboardingValidation";
import { Button } from "./Button";
import { StatusBadge } from "./StatusBadge";

function validateBusinessDisplayName(raw: string): {
  valid: boolean;
  normalized: string;
  error: string | null;
} {
  const trimmed = raw.trim();
  if (trimmed.length < 2) {
    return {
      valid: false,
      normalized: trimmed,
      error: "Business name must be at least 2 characters.",
    };
  }
  if (trimmed.length > 120) {
    return {
      valid: false,
      normalized: trimmed,
      error: "Business name must not exceed 120 characters.",
    };
  }
  for (let i = 0; i < trimmed.length; i += 1) {
    const code = trimmed.charCodeAt(i);
    if (code < 32 || code === 127 || (code >= 0x202a && code <= 0x202e)) {
      return {
        valid: false,
        normalized: trimmed,
        error: "Business name contains unsupported control characters.",
      };
    }
  }
  if (/[<>]/.test(trimmed)) {
    return {
      valid: false,
      normalized: trimmed,
      error: "Business name must not contain '<' or '>' characters.",
    };
  }
  return { valid: true, normalized: trimmed, error: null };
}

/**
 * Live canonical Business Profile card on `/settings#business-profile`.
 * Allows an authenticated client owner (or authorized org admin) to rename
 * the canonical `clients` organization record with optimistic concurrency.
 */
export function BusinessProfileCard() {
  const {
    hasAuthProvider,
    role,
    user,
    authStatus,
    selectedOrganization,
    selectedOrganizationId,
    applyUpdatedClientProfile,
    refreshAuthMe,
  } = useAuthRole();
  const isMock = isMockModeEnabled();
  const isDevAuth = isDevAuthModeEnabled();
  const activeClient = selectedOrganization ?? user?.client ?? null;
  const isLiveWritableSession =
    hasAuthProvider &&
    !isMock &&
    activeClient !== null &&
    (authStatus === "authenticated" || isDevAuth);
  const hasWritePermission = role === "client" || role === "admin";
  const canEdit = isLiveWritableSession && hasWritePermission;

  if (!activeClient || !canEdit) {
    const stateName = activeClient?.state_code
      ? findStateByCode(activeClient.state_code)?.name
      : undefined;
    return (
      <section
        id="business-profile"
        aria-labelledby="business-profile-heading"
        className="rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-5 shadow-[var(--shadow-surface)]"
      >
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <span className="block font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-text-metadata">
              Canonical Organization Record
            </span>
            <h2
              id="business-profile-heading"
              className="mt-1 font-display text-lg font-medium text-text-primary"
            >
              Business Profile
            </h2>
            <p className="mt-0.5 text-xs text-text-secondary">
              Manage your business display name across the Workspace Header, invoices, and
              reports. GSTIN, PAN, ownership, and staff roles remain read-only here.
            </p>
          </div>
          <StatusBadge
            tone="neutral"
            label={
              !hasAuthProvider || isMock
                ? "Read-Only Preview"
                : !hasWritePermission
                  ? "Read-Only Role"
                  : "No Active Org"
            }
            showDot={false}
          />
        </div>

        {activeClient ? (
          <div className="mt-4 space-y-4">
            <div className="grid grid-cols-1 gap-2.5 rounded-[var(--radius-control)] border border-border-default bg-surface-elevated p-3 text-xs sm:grid-cols-3">
              <div>
                <span className="block font-mono text-[10px] uppercase tracking-wider text-text-metadata">
                  GSTIN
                </span>
                <span className="mt-0.5 block font-mono font-medium text-text-primary">
                  {activeClient.gstin ?? "Non-GST Business"}
                </span>
              </div>
              <div>
                <span className="block font-mono text-[10px] uppercase tracking-wider text-text-metadata">
                  State Jurisdiction
                </span>
                <span className="mt-0.5 block font-medium text-text-primary">
                  {stateName
                    ? `${stateName} (${activeClient.state_code})`
                    : activeClient.state_code}
                </span>
              </div>
              <div>
                <span className="block font-mono text-[10px] uppercase tracking-wider text-text-metadata">
                  Filing &amp; Type
                </span>
                <span className="mt-0.5 block font-medium text-text-primary">
                  {activeClient.business_type} · {activeClient.filing_frequency}
                </span>
              </div>
            </div>
            <p className="rounded-[var(--radius-control)] border border-border-default bg-surface-2 px-3 py-2 text-xs text-text-secondary">
              {!hasWritePermission
                ? "Reviewer accounts have read-only access to client business identity. Only the business client owner or an authorized organization admin can update the business name."
                : "Editing the persisted organization name requires an active backend connection outside local mock mode."}
            </p>
          </div>
        ) : (
          <p className="mt-3 rounded-[var(--radius-control)] border border-border-default bg-surface-2 px-3 py-2 text-xs text-text-secondary">
            {!hasAuthProvider
              ? "Sign in with an active client workspace to view or rename your organization."
              : role !== "client"
                ? "Select a client organization from the organization selector to inspect or manage its business profile."
                : "No active business organization is loaded for this session."}
          </p>
        )}
      </section>
    );
  }

  return (
    <EditableBusinessProfileCard
      key={activeClient.id}
      activeClient={activeClient}
      role={role}
      authStatus={authStatus}
      selectedOrganizationId={selectedOrganizationId}
      applyUpdatedClientProfile={applyUpdatedClientProfile}
      refreshAuthMe={refreshAuthMe}
    />
  );
}

interface EditableBusinessProfileCardProps {
  activeClient: ClientBusiness;
  role: string;
  authStatus: string;
  selectedOrganizationId: string | null;
  applyUpdatedClientProfile: (updatedClient: ClientBusiness) => void;
  refreshAuthMe: () => Promise<unknown>;
}

function EditableBusinessProfileCard({
  activeClient,
  role,
  authStatus,
  selectedOrganizationId,
  applyUpdatedClientProfile,
  refreshAuthMe,
}: EditableBusinessProfileCardProps) {
  const [loadedServerName, setLoadedServerName] = useState<string>(activeClient.name);
  const [draftName, setDraftName] = useState<string>(activeClient.name);
  const [staleServerName, setStaleServerName] = useState<string | null>(null);
  const [validationError, setValidationError] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [feedback, setFeedback] = useState<{
    tone: "success" | "danger" | "warning";
    message: string;
  } | null>(null);

  const isDirty = draftName !== loadedServerName;

  useEffect(() => {
    if (activeClient.name !== loadedServerName) {
      if (!isDirty) {
        setLoadedServerName(activeClient.name);
        setDraftName(activeClient.name);
        setStaleServerName(null);
      } else {
        setStaleServerName(activeClient.name);
      }
    }
  }, [activeClient.name, isDirty, loadedServerName]);

  const handleLoadLatest = () => {
    const latest = activeClient.name ?? staleServerName ?? loadedServerName;
    setLoadedServerName(latest);
    setDraftName(latest);
    setStaleServerName(null);
    setValidationError(null);
    setFeedback(null);
  };

  const handleReset = () => {
    setDraftName(loadedServerName);
    setValidationError(null);
    setFeedback(null);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (isSaving) return;

    if (staleServerName && staleServerName !== loadedServerName) {
      setFeedback({
        tone: "warning",
        message:
          "A newer business name was loaded from the server. Click Load latest name before saving.",
      });
      return;
    }

    const check = validateBusinessDisplayName(draftName);
    if (!check.valid || check.error) {
      setValidationError(check.error ?? "Enter a valid business name.");
      setFeedback(null);
      document.getElementById("business-profile-name-input")?.focus();
      return;
    }

    setValidationError(null);
    setFeedback(null);
    setIsSaving(true);

    try {
      const result = await updateBusinessProfile(
        {
          name: check.normalized,
          expected_name: loadedServerName || null,
        },
        {
          organizationId: role === "admin" ? selectedOrganizationId : null,
        },
      );
      applyUpdatedClientProfile(result.client);
      setLoadedServerName(result.client.name);
      setDraftName(result.client.name);
      setStaleServerName(null);
      setFeedback({
        tone: "success",
        message: result.updated
          ? `Business name updated to "${result.client.name}".`
          : "Business name matches the saved record.",
      });
      if (authStatus === "authenticated") {
        void refreshAuthMe();
      }
    } catch (err) {
      if (err instanceof ApiError && err.code === "STALE_BUSINESS_PROFILE") {
        if (authStatus === "authenticated") {
          void refreshAuthMe();
        }
        setStaleServerName(activeClient.name);
        setFeedback({
          tone: "warning",
          message: err.message,
        });
      } else {
        setFeedback({
          tone: "danger",
          message:
            err instanceof Error
              ? err.message
              : "Could not update the business profile right now.",
        });
      }
    } finally {
      setIsSaving(false);
    }
  };

  const stateName = activeClient.state_code
    ? findStateByCode(activeClient.state_code)?.name
    : undefined;

  return (
    <section
      id="business-profile"
      aria-labelledby="business-profile-heading"
      className="rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-5 shadow-[var(--shadow-surface)]"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <span className="block font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-text-metadata">
            Canonical Organization Record
          </span>
          <h2
            id="business-profile-heading"
            className="mt-1 font-display text-lg font-medium text-text-primary"
          >
            Business Profile
          </h2>
          <p className="mt-0.5 text-xs text-text-secondary">
            Manage your business display name across the Workspace Header, invoices, and
            reports. GSTIN, PAN, ownership, and staff roles remain read-only here.
          </p>
        </div>
        <StatusBadge
          tone={isDirty ? "amber" : "success"}
          label={isDirty ? "Unsaved Name Change" : "Synced with Postgres"}
          showDot
        />
      </div>

      <div className="mt-4 space-y-4">
        <div className="grid grid-cols-1 gap-2.5 rounded-[var(--radius-control)] border border-border-default bg-surface-elevated p-3 text-xs sm:grid-cols-3">
          <div>
            <span className="block font-mono text-[10px] uppercase tracking-wider text-text-metadata">
              GSTIN
            </span>
            <span className="mt-0.5 block font-mono font-medium text-text-primary">
              {activeClient.gstin ?? "Non-GST Business"}
            </span>
          </div>
          <div>
            <span className="block font-mono text-[10px] uppercase tracking-wider text-text-metadata">
              State Jurisdiction
            </span>
            <span className="mt-0.5 block font-medium text-text-primary">
              {stateName
                ? `${stateName} (${activeClient.state_code})`
                : activeClient.state_code}
            </span>
          </div>
          <div>
            <span className="block font-mono text-[10px] uppercase tracking-wider text-text-metadata">
              Filing &amp; Type
            </span>
            <span className="mt-0.5 block font-medium text-text-primary">
              {activeClient.business_type} · {activeClient.filing_frequency}
            </span>
          </div>
        </div>

        <form onSubmit={(e) => void handleSubmit(e)} noValidate className="space-y-3">
          <div>
            <label
              htmlFor="business-profile-name-input"
              className="block text-xs font-medium text-text-primary"
            >
              Business display name
            </label>
            <div className="mt-1.5 flex flex-col gap-2 sm:flex-row sm:items-center">
              <input
                id="business-profile-name-input"
                type="text"
                maxLength={120}
                value={draftName}
                disabled={isSaving}
                onChange={(e) => {
                  setDraftName(e.target.value);
                  if (validationError) setValidationError(null);
                  if (feedback) setFeedback(null);
                }}
                aria-invalid={Boolean(validationError)}
                aria-describedby={
                  validationError
                    ? "business-profile-name-hint business-profile-name-error"
                    : "business-profile-name-hint"
                }
                className="h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm text-text-primary focus:border-brand-forest focus:outline-none focus:ring-2 focus:ring-focus-ring/20 disabled:opacity-60"
              />
              <div className="flex shrink-0 items-center gap-2">
                {isDirty && (
                  <Button
                    type="button"
                    variant="secondary"
                    size="md"
                    disabled={isSaving}
                    onClick={handleReset}
                  >
                    Reset
                  </Button>
                )}
                <Button
                  type="submit"
                  variant="primary"
                  size="md"
                  disabled={isSaving || !isDirty}
                >
                  {isSaving ? "Saving business name..." : "Save Business Name"}
                </Button>
              </div>
            </div>
            <p
              id="business-profile-name-hint"
              className="mt-1 text-[11px] text-text-metadata"
            >
              2–120 characters. Updates your canonical organization name without changing
              GSTIN, PAN, or ownership.
            </p>
            {validationError && (
              <p
                id="business-profile-name-error"
                role="alert"
                className="mt-1 text-xs font-medium text-danger"
              >
                {validationError}
              </p>
            )}
          </div>

          {staleServerName && (
            <div
              role="alert"
              className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-control)] border border-warning/35 bg-warning/10 px-3 py-2 text-xs text-warning"
            >
              <span>
                Newer server name detected: <strong>{staleServerName}</strong>. Load the
                latest name before saving to avoid overwriting newer changes.
              </span>
              <button
                type="button"
                onClick={handleLoadLatest}
                className="rounded-[var(--radius-badge)] border border-warning/40 bg-surface-elevated px-2.5 py-1 text-[11px] font-medium text-text-primary hover:bg-surface-hover"
              >
                Load latest name
              </button>
            </div>
          )}

          {feedback && (
            <div
              role={feedback.tone === "success" ? "status" : "alert"}
              className={`rounded-[var(--radius-control)] border px-3 py-2 text-xs ${
                feedback.tone === "success"
                  ? "border-success/35 bg-success/10 text-success"
                  : feedback.tone === "warning"
                    ? "border-warning/35 bg-warning/10 text-warning"
                    : "border-danger/35 bg-danger/10 text-danger"
              }`}
            >
              {feedback.message}
            </div>
          )}
        </form>
      </div>
    </section>
  );
}
