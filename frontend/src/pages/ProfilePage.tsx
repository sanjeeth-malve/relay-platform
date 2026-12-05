import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { useAuthRole } from "../app/roleContext";
import { Button } from "../components/Button";
import { ProfileIdentitySection } from "../components/ProfileIdentitySection";
import { ProfileSecuritySection } from "../components/ProfileSecuritySection";
import { SelectDropdown } from "../components/SelectDropdown";
import { StatusBadge } from "../components/StatusBadge";
import { Spinner } from "../components/ui";
import { DEFAULT_USER_PREFERENCES, useUserProfile } from "../hooks/useUserProfile";
import { describeError, isMockModeEnabled } from "../lib/api";
import type { UserProfileOut } from "../types/api";
import {
  PROFILE_DOCUMENT_KIND_OPTIONS,
  PROFILE_GST_RETURN_VIEW_OPTIONS,
  PROFILE_REPORT_FORMAT_OPTIONS,
  SUPPORTED_PROFILE_TIMEZONES,
  type EditableProfileFormState,
  type ProfileValidationErrors,
} from "../types/profile";

const PERIOD_REGEX = /^\d{4}-(0[1-9]|1[0-2])$/;

function profileToFormState(profile: UserProfileOut): EditableProfileFormState {
  const prefs = profile.preferences ?? DEFAULT_USER_PREFERENCES;
  return {
    displayName: profile.display_name,
    jobTitle: profile.job_title ?? "",
    timezone: profile.timezone || "Asia/Kolkata",
    defaultPeriod: prefs.default_period ?? "",
    defaultDocumentKind: prefs.default_document_kind ?? "invoice",
    defaultReportExportFormat: prefs.default_report_export_format ?? "pdf",
    defaultGstReturnView: prefs.default_gst_return_view ?? "gstr1",
  };
}

function validateFields(fields: EditableProfileFormState): ProfileValidationErrors {
  const errors: ProfileValidationErrors = {};
  const trimmedName = fields.displayName.trim();
  const trimmedRole = fields.jobTitle.trim();
  const trimmedPeriod = fields.defaultPeriod.trim();

  if (trimmedName.length < 2) {
    errors.displayName = "Full name must be at least 2 characters.";
  } else if (trimmedName.length > 80) {
    errors.displayName = "Full name cannot exceed 80 characters.";
  } else if (/[<>]/.test(trimmedName)) {
    errors.displayName = "Full name cannot contain '<' or '>' characters.";
  }

  if (trimmedRole.length > 0 && trimmedRole.length < 2) {
    errors.jobTitle = "Job title must be at least 2 characters or left blank.";
  } else if (trimmedRole.length > 80) {
    errors.jobTitle = "Job title cannot exceed 80 characters.";
  } else if (/[<>]/.test(trimmedRole)) {
    errors.jobTitle = "Job title cannot contain '<' or '>' characters.";
  }

  if (trimmedPeriod.length > 0 && !PERIOD_REGEX.test(trimmedPeriod)) {
    errors.defaultPeriod =
      "Default period must use YYYY-MM format (e.g. 2026-11) or be left blank.";
  }

  return errors;
}

function areFieldsEqual(
  a: EditableProfileFormState,
  b: EditableProfileFormState,
): boolean {
  return (
    a.displayName === b.displayName &&
    a.jobTitle === b.jobTitle &&
    a.timezone === b.timezone &&
    a.defaultPeriod === b.defaultPeriod &&
    a.defaultDocumentKind === b.defaultDocumentKind &&
    a.defaultReportExportFormat === b.defaultReportExportFormat &&
    a.defaultGstReturnView === b.defaultGstReturnView
  );
}

export function ProfilePage() {
  const {
    role,
    authStatus,
    sessionEmail,
    sessionMetadata,
    selectedOrganization,
    authorizedOrganizations,
    selectOrganization,
    requestLogout,
  } = useAuthRole();
  const isMockMode = isMockModeEnabled();

  const {
    profile,
    isLoading,
    isError,
    error,
    refetch,
    updateProfile,
    isUpdating,
    uploadAvatar,
    isUploadingAvatar,
    removeAvatar,
    isRemovingAvatar,
  } = useUserProfile();

  const [savedFields, setSavedFields] = useState<EditableProfileFormState | null>(null);
  const [draftFields, setDraftFields] = useState<EditableProfileFormState | null>(null);
  const savedFieldsRef = useRef<EditableProfileFormState | null>(null);
  const draftFieldsRef = useRef<EditableProfileFormState | null>(null);
  savedFieldsRef.current = savedFields;
  draftFieldsRef.current = draftFields;
  const [errors, setErrors] = useState<ProfileValidationErrors>({});
  const [feedback, setFeedback] = useState<{
    tone: "emerald" | "neutral" | "danger";
    title: string;
    message: string;
  } | null>(null);

  const serverFields = useMemo(
    () => (profile ? profileToFormState(profile) : null),
    [profile],
  );

  useEffect(() => {
    if (!serverFields) return;
    const prevSaved = savedFieldsRef.current;
    const prevDraft = draftFieldsRef.current;
    if (!prevSaved || !prevDraft || areFieldsEqual(prevDraft, prevSaved)) {
      setDraftFields(serverFields);
    }
    setSavedFields(serverFields);
  }, [serverFields]);

  const effectiveDraft = draftFields ?? serverFields;
  const effectiveSaved = savedFields ?? serverFields;

  const isDirty = useMemo(() => {
    if (!effectiveDraft || !effectiveSaved) return false;
    return !areFieldsEqual(effectiveDraft, effectiveSaved);
  }, [effectiveDraft, effectiveSaved]);

  const handleFieldChange = <K extends keyof EditableProfileFormState>(
    key: K,
    value: EditableProfileFormState[K],
  ) => {
    setDraftFields((prev) => {
      const base = prev ?? serverFields;
      return base ? { ...base, [key]: value } : null;
    });
    if (key === "displayName" && errors.displayName) {
      setErrors((prev) => ({ ...prev, displayName: undefined }));
    }
    if (key === "jobTitle" && errors.jobTitle) {
      setErrors((prev) => ({ ...prev, jobTitle: undefined }));
    }
    if (key === "defaultPeriod" && errors.defaultPeriod) {
      setErrors((prev) => ({ ...prev, defaultPeriod: undefined }));
    }
    if (feedback) {
      setFeedback(null);
    }
  };

  const handleCancel = () => {
    if (!effectiveSaved) return;
    setDraftFields(effectiveSaved);
    setErrors({});
    setFeedback({
      tone: "neutral",
      title: "Changes Reverted",
      message: "Restored fields to the saved backend profile snapshot.",
    });
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!effectiveDraft) return;

    const validationErrors = validateFields(effectiveDraft);
    if (Object.keys(validationErrors).length > 0) {
      setErrors(validationErrors);
      setFeedback({
        tone: "danger",
        title: "Validation Error",
        message: "Fix the highlighted profile field before saving.",
      });
      if (validationErrors.displayName) {
        document.getElementById("profile-full-name")?.focus();
      } else if (validationErrors.jobTitle) {
        document.getElementById("profile-job-title")?.focus();
      } else if (validationErrors.defaultPeriod) {
        document.getElementById("profile-default-period")?.focus();
      }
      return;
    }

    const cleanName = effectiveDraft.displayName.trim();
    const cleanJobTitle = effectiveDraft.jobTitle.trim();
    const cleanPeriod = effectiveDraft.defaultPeriod.trim();

    try {
      const updated = await updateProfile({
        display_name: cleanName,
        job_title: cleanJobTitle.length > 0 ? cleanJobTitle : null,
        timezone: effectiveDraft.timezone,
        preferences: {
          default_period: cleanPeriod.length > 0 ? cleanPeriod : null,
          default_document_kind: effectiveDraft.defaultDocumentKind,
          default_report_export_format: effectiveDraft.defaultReportExportFormat,
          default_gst_return_view: effectiveDraft.defaultGstReturnView,
        },
      });
      const refreshedState = profileToFormState(updated);
      setSavedFields(refreshedState);
      setDraftFields(refreshedState);
      setErrors({});
      setFeedback({
        tone: "emerald",
        title: isMockMode ? "Saved in Preview Store" : "Profile Saved",
        message: isMockMode
          ? "Updated preview profile state (VITE_USE_MOCKS=true)."
          : "Your profile identity and Bookkeeping/GST preferences are persisted in PostgreSQL.",
      });
    } catch (err) {
      setFeedback({
        tone: "danger",
        title: "Save Failed",
        message: describeError(err).message,
      });
    }
  };

  if (isLoading && !profile) {
    return (
      <div className="mx-auto flex w-full max-w-[820px] items-center justify-center gap-3 py-16 text-sm text-text-secondary">
        <Spinner />
        <span>Loading authenticated user profile...</span>
      </div>
    );
  }

  if (isError && !profile) {
    return (
      <div className="mx-auto flex w-full max-w-[820px] flex-col gap-4 py-8">
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-control)] border border-danger/40 bg-section-clay/65 p-4 text-xs"
        >
          <div className="space-y-1">
            <span className="font-mono text-[11px] font-semibold uppercase text-danger">
              Unable to Load Profile
            </span>
            <p className="text-text-secondary">{describeError(error).message}</p>
          </div>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() => void refetch()}
          >
            Retry
          </Button>
        </div>
      </div>
    );
  }

  if (!profile || !effectiveDraft) {
    return (
      <div className="mx-auto flex w-full max-w-[820px] flex-col gap-3 rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-6 text-sm text-text-secondary">
        <h1 className="font-display text-xl font-medium text-text-primary">Profile</h1>
        <p>
          Sign in to view and manage your authenticated RELAY profile and preferences.
        </p>
      </div>
    );
  }

  const authorizedOrgsFromProfile = profile?.authorized_organizations ?? [];
  const orgChoices =
    authorizedOrgsFromProfile.length > 0
      ? authorizedOrgsFromProfile
      : authorizedOrganizations;
  const activeOrg = profile?.client ?? selectedOrganization ?? null;

  return (
    <form
      onSubmit={(e) => void handleSubmit(e)}
      noValidate
      className="mx-auto flex w-full max-w-[820px] min-w-0 flex-col pb-6"
    >
      {/* Page Header Row */}
      <header className="flex flex-col justify-between gap-3 border-b border-border-default pb-4 sm:flex-row sm:items-end">
        <div className="min-w-0 space-y-1.5">
          <span className="block font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-text-metadata">
            Personal Account · Identity &amp; Workspace Defaults
          </span>
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="font-display text-[26px] font-medium leading-tight tracking-[-0.02em] text-text-primary sm:text-[30px]">
              Profile
            </h1>
            {isDirty ? (
              <StatusBadge
                tone="amber"
                label="Unsaved Edits"
                showDot
                className="text-[10px]"
              />
            ) : (
              <StatusBadge
                tone={isMockMode ? "amber" : "emerald"}
                label={
                  isMockMode
                    ? "Preview Mode (VITE_USE_MOCKS)"
                    : "Synced with Backend Profile"
                }
                showDot={false}
                className="max-w-full !whitespace-normal text-left text-[10px] sm:!whitespace-nowrap"
              />
            )}
          </div>
          <p className="text-[13px] text-text-secondary">
            Manage personal display details, verified session context, organization scope,
            and Bookkeeping &amp; GST workspace defaults.
          </p>
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-2 self-start sm:self-auto">
          <Button
            type="button"
            variant="secondary"
            size="md"
            disabled={!isDirty || isUpdating}
            onClick={handleCancel}
          >
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            size="md"
            disabled={!isDirty || isUpdating}
          >
            {isUpdating ? "Saving..." : "Save Changes"}
          </Button>
        </div>
      </header>

      {/* Validation Summary or Save/Cancel Feedback Banner */}
      {feedback && (
        <div
          role={feedback.tone === "danger" ? "alert" : "status"}
          aria-live="polite"
          className={`mt-4 flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-control)] border px-3.5 py-2.5 text-xs ${
            feedback.tone === "danger"
              ? "border-danger/40 bg-section-clay/65"
              : feedback.tone === "emerald"
                ? "border-section-sage-border bg-section-sage/45"
                : "border-border-interactive bg-surface-1"
          }`}
        >
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge tone={feedback.tone} label={feedback.title} showDot={false} />
            <span className="text-text-secondary">{feedback.message}</span>
          </div>
          <button
            type="button"
            onClick={() => setFeedback(null)}
            className="inline-flex min-h-[28px] items-center rounded-[var(--radius-badge)] px-2 font-mono text-[11px] text-text-metadata transition-colors hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Section 1: Identity, Avatar Upload, & Organization Scope */}
      <ProfileIdentitySection
        userId={profile.user_id}
        email={profile.email ?? sessionEmail}
        emailVerified={profile.email_verified ?? sessionMetadata?.emailVerified ?? null}
        role={profile.role ?? role}
        isActive={profile.is_active ?? true}
        avatarUrl={profile.avatar_url ?? null}
        hasAvatar={profile.has_avatar ?? false}
        isUploadingAvatar={isUploadingAvatar}
        isRemovingAvatar={isRemovingAvatar}
        fields={effectiveDraft}
        errors={errors}
        authorizedOrganizations={orgChoices}
        activeOrganization={activeOrg}
        timezoneOptions={SUPPORTED_PROFILE_TIMEZONES}
        onFieldChange={handleFieldChange}
        onSelectOrganization={selectOrganization}
        onUploadAvatar={async (file) => {
          await uploadAvatar({ file });
          setFeedback({
            tone: "emerald",
            title: "Photo Updated",
            message: "Profile photo stored securely in private Storage.",
          });
        }}
        onRemoveAvatar={async () => {
          await removeAvatar();
          setFeedback({
            tone: "neutral",
            title: "Photo Removed",
            message: "Removed saved profile photo.",
          });
        }}
      />

      {/* Sections 2 & 3: Real Authentication & Session Details */}
      <ProfileSecuritySection
        authMode={profile.auth_mode}
        authProvider={profile.auth_provider ?? null}
        authStatus={authStatus}
        emailVerified={profile.email_verified ?? sessionMetadata?.emailVerified ?? null}
        sessionEmail={profile.email ?? sessionEmail}
        sessionMetadata={sessionMetadata}
        isMockMode={isMockMode}
        onSignOut={requestLogout}
      />

      {/* Section 4: Persisted Bookkeeping & GST Filing Defaults */}
      <section aria-labelledby="profile-domain-defaults-heading" className="pt-6">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2
            id="profile-domain-defaults-heading"
            className="font-mono text-[11px] font-semibold uppercase tracking-wider text-text-metadata"
          >
            Bookkeeping &amp; GST Filing Defaults
          </h2>
          <Link
            to="/settings"
            className="font-mono text-[10.5px] text-brand-forest hover:underline"
          >
            Interface, Logs &amp; Notifications → Settings
          </Link>
        </div>

        <div className="grid grid-cols-1 gap-4 rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-4 sm:grid-cols-2">
          <div className="flex flex-col">
            <label
              htmlFor="profile-default-period"
              className="mb-1.5 text-xs font-medium text-text-secondary"
            >
              Default Accounting Period (YYYY-MM)
            </label>
            <input
              id="profile-default-period"
              type="text"
              value={effectiveDraft.defaultPeriod}
              onChange={(event) => handleFieldChange("defaultPeriod", event.target.value)}
              aria-invalid={Boolean(errors.defaultPeriod)}
              aria-describedby={
                errors.defaultPeriod
                  ? "profile-default-period-error"
                  : "profile-default-period-hint"
              }
              placeholder="Auto (latest open period)"
              className={`h-9 rounded-[var(--radius-control)] border bg-surface-elevated px-3 font-mono text-xs text-text-primary transition-colors focus:border-focus-ring focus:ring-2 focus:ring-focus-ring/15 focus:outline-none ${
                errors.defaultPeriod ? "border-danger" : "border-border-interactive"
              }`}
            />
            {errors.defaultPeriod ? (
              <span
                id="profile-default-period-error"
                role="alert"
                className="mt-1 text-xs text-danger"
              >
                {errors.defaultPeriod}
              </span>
            ) : (
              <span
                id="profile-default-period-hint"
                className="mt-1 text-[11px] text-text-metadata"
              >
                Pre-selects your working period across Bookkeeping and GST Tax Filing.
              </span>
            )}
          </div>

          <div className="flex flex-col">
            <label
              htmlFor="profile-default-document-kind-trigger"
              className="mb-1.5 text-xs font-medium text-text-secondary"
            >
              Default Document Upload Kind
            </label>
            <SelectDropdown
              id="profile-default-document-kind"
              label="Default document upload kind"
              value={
                PROFILE_DOCUMENT_KIND_OPTIONS.find(
                  (o) => o.value === effectiveDraft.defaultDocumentKind,
                )?.label ?? PROFILE_DOCUMENT_KIND_OPTIONS[0].label
              }
              options={PROFILE_DOCUMENT_KIND_OPTIONS.map((o) => o.label)}
              onChange={(label) => {
                const match = PROFILE_DOCUMENT_KIND_OPTIONS.find(
                  (o) => o.label === label,
                );
                if (match) handleFieldChange("defaultDocumentKind", match.value);
              }}
              fullWidth
              menuClassName="w-full min-w-full"
            />
          </div>

          <div className="flex flex-col">
            <label
              htmlFor="profile-default-report-format-trigger"
              className="mb-1.5 text-xs font-medium text-text-secondary"
            >
              Default Financial Report Export
            </label>
            <SelectDropdown
              id="profile-default-report-format"
              label="Default financial report export"
              value={
                PROFILE_REPORT_FORMAT_OPTIONS.find(
                  (o) => o.value === effectiveDraft.defaultReportExportFormat,
                )?.label ?? PROFILE_REPORT_FORMAT_OPTIONS[0].label
              }
              options={PROFILE_REPORT_FORMAT_OPTIONS.map((o) => o.label)}
              onChange={(label) => {
                const match = PROFILE_REPORT_FORMAT_OPTIONS.find(
                  (o) => o.label === label,
                );
                if (match) handleFieldChange("defaultReportExportFormat", match.value);
              }}
              fullWidth
              menuClassName="w-full min-w-full"
            />
          </div>

          <div className="flex flex-col">
            <label
              htmlFor="profile-default-gst-view-trigger"
              className="mb-1.5 text-xs font-medium text-text-secondary"
            >
              Preferred GST Return Preparation View
            </label>
            <SelectDropdown
              id="profile-default-gst-view"
              label="Preferred GST return view"
              value={
                PROFILE_GST_RETURN_VIEW_OPTIONS.find(
                  (o) => o.value === effectiveDraft.defaultGstReturnView,
                )?.label ?? PROFILE_GST_RETURN_VIEW_OPTIONS[0].label
              }
              options={PROFILE_GST_RETURN_VIEW_OPTIONS.map((o) => o.label)}
              onChange={(label) => {
                const match = PROFILE_GST_RETURN_VIEW_OPTIONS.find(
                  (o) => o.label === label,
                );
                if (match) handleFieldChange("defaultGstReturnView", match.value);
              }}
              fullWidth
              menuClassName="w-full min-w-full"
            />
          </div>
        </div>
      </section>
    </form>
  );
}
