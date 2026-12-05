import { useRef, useState, type ChangeEvent } from "react";
import { Link } from "react-router";
import type { ClientBusiness, UserRole } from "../types/api";
import {
  ALLOWED_AVATAR_MIME_TYPES,
  MAX_AVATAR_UPLOAD_BYTES,
  type EditableProfileFormState,
  type ProfileValidationErrors,
} from "../types/profile";
import { Button } from "./Button";
import { SelectDropdown } from "./SelectDropdown";
import { StatusBadge } from "./StatusBadge";

export interface ProfileIdentitySectionProps {
  userId: string;
  email: string | null;
  emailVerified: boolean | null;
  role: UserRole;
  isActive: boolean;
  avatarUrl: string | null;
  hasAvatar: boolean;
  isUploadingAvatar: boolean;
  isRemovingAvatar: boolean;
  fields: EditableProfileFormState;
  errors: ProfileValidationErrors;
  authorizedOrganizations: readonly ClientBusiness[];
  activeOrganization: ClientBusiness | null;
  timezoneOptions: readonly string[];
  onFieldChange: <K extends keyof EditableProfileFormState>(
    key: K,
    value: EditableProfileFormState[K],
  ) => void;
  onSelectOrganization: (organizationId: string) => void;
  onUploadAvatar: (file: File) => Promise<void>;
  onRemoveAvatar: () => Promise<void>;
}

const ROLE_LABELS: Record<UserRole, string> = {
  client: "Business Client Owner",
  reviewer: "Firm Reviewer",
  admin: "Organization Admin",
};

function computeInitials(displayName: string): string {
  const words = displayName.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return "U";
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return `${words[0][0] ?? ""}${words[words.length - 1][0] ?? ""}`.toUpperCase();
}

export function ProfileIdentitySection({
  userId,
  email,
  emailVerified,
  role,
  isActive,
  avatarUrl,
  hasAvatar,
  isUploadingAvatar,
  isRemovingAvatar,
  fields,
  errors,
  authorizedOrganizations,
  activeOrganization,
  timezoneOptions,
  onFieldChange,
  onSelectOrganization,
  onUploadAvatar,
  onRemoveAvatar,
}: ProfileIdentitySectionProps) {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [avatarError, setAvatarError] = useState<string | null>(null);
  const isStaff = role === "reviewer" || role === "admin";
  const initials = computeInitials(fields.displayName || "Relay User");

  const formatTzLabel = (tz: string) =>
    tz === "Asia/Kolkata" ? "Asia/Kolkata (IST)" : tz;
  const tzLabels = timezoneOptions.map(formatTzLabel);
  const selectedTzLabel = formatTzLabel(fields.timezone);

  const formatOrgLabel = (org: ClientBusiness) => `${org.name} (${org.id.slice(0, 8)})`;
  const orgLabels = authorizedOrganizations.map(formatOrgLabel);
  const selectedOrgLabel = activeOrganization
    ? formatOrgLabel(activeOrganization)
    : "Select organization";

  const handleAvatarFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;

    setAvatarError(null);
    const normalizedType = file.type.trim().toLowerCase();
    const ext = file.name.split(".").pop()?.toLowerCase() ?? "";
    const validType =
      (normalizedType && ALLOWED_AVATAR_MIME_TYPES.has(normalizedType)) ||
      (!normalizedType && ["png", "jpg", "jpeg", "webp"].includes(ext));

    if (!validType) {
      setAvatarError("Please upload a valid PNG, JPEG, or WebP image.");
      return;
    }
    if (file.size === 0) {
      setAvatarError("Selected image file is empty (0 bytes).");
      return;
    }
    if (file.size > MAX_AVATAR_UPLOAD_BYTES) {
      setAvatarError("Profile photo must be 2 MiB or smaller.");
      return;
    }

    try {
      await onUploadAvatar(file);
    } catch (err) {
      setAvatarError(
        err instanceof Error ? err.message : "Failed to upload profile photo.",
      );
    }
  };

  const handleRemovePhoto = async () => {
    setAvatarError(null);
    try {
      await onRemoveAvatar();
    } catch (err) {
      setAvatarError(
        err instanceof Error ? err.message : "Failed to remove profile photo.",
      );
    }
  };

  return (
    <section aria-labelledby="profile-identity-heading" className="pt-6">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <h2
          id="profile-identity-heading"
          className="font-mono text-[11px] font-semibold uppercase tracking-wider text-text-metadata"
        >
          Identity &amp; Workspace Profile
        </h2>
        <span className="font-mono text-[10px] uppercase tracking-wider text-text-metadata">
          Member ID: {userId}
        </span>
      </div>

      {/* Avatar & Live Identity Card */}
      <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-5">
        <div className="flex flex-col justify-between gap-4 border-b border-border-default pb-5 sm:flex-row sm:items-center">
          <div className="flex items-center gap-3.5">
            {avatarUrl ? (
              <img
                src={avatarUrl}
                alt={`${fields.displayName || "User"} profile photo`}
                className="h-14 w-14 shrink-0 rounded-full border border-border-default object-cover bg-surface-elevated"
              />
            ) : (
              <div
                aria-hidden="true"
                className="flex h-14 w-14 shrink-0 items-center justify-center rounded-full border border-border-default bg-section-sage font-mono text-base font-semibold text-brand-forest"
              >
                {initials}
              </div>
            )}
            <div className="min-w-0 space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[14px] font-medium text-text-primary">
                  {fields.displayName.trim() || "Unnamed User"}
                </span>
                <StatusBadge
                  tone={isActive ? "emerald" : "danger"}
                  label={ROLE_LABELS[role]}
                  showDot={false}
                />
                {emailVerified === true && (
                  <StatusBadge tone="emerald" label="Email Verified" showDot={false} />
                )}
              </div>
              <p className="font-mono text-xs text-text-metadata">
                {email ?? "No email claim on account"} · Account Status:{" "}
                {isActive ? "Active" : "Inactive"}
              </p>
              {hasAvatar && !avatarUrl && (
                <p className="text-[11px] text-warning">
                  Photo saved in private storage (signed preview temporarily unavailable).
                </p>
              )}
            </div>
          </div>

          <div className="flex shrink-0 flex-wrap items-center gap-2 self-start sm:self-auto">
            <input
              ref={fileInputRef}
              type="file"
              accept="image/png,image/jpeg,image/webp"
              aria-label="Upload profile photo file"
              className="sr-only"
              onChange={(e) => void handleAvatarFileChange(e)}
            />
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={isUploadingAvatar || isRemovingAvatar}
              onClick={() => fileInputRef.current?.click()}
            >
              {isUploadingAvatar
                ? "Uploading..."
                : hasAvatar
                  ? "Replace Photo"
                  : "Upload Photo"}
            </Button>
            {hasAvatar && (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                disabled={isUploadingAvatar || isRemovingAvatar}
                onClick={() => void handleRemovePhoto()}
              >
                {isRemovingAvatar ? "Removing..." : "Remove Photo"}
              </Button>
            )}
            <span className="font-mono text-[10px] text-text-metadata">
              PNG/JPG/WEBP · max 2 MiB
            </span>
          </div>
        </div>

        {avatarError && (
          <div
            role="alert"
            className="mt-4 rounded-[var(--radius-badge)] border border-danger/40 bg-section-clay/60 px-3 py-2 text-xs text-danger"
          >
            {avatarError}
          </div>
        )}

        {/* Editable Personal Identity Fields */}
        <div className="mt-5 grid grid-cols-1 gap-4 sm:grid-cols-2">
          <div className="flex flex-col">
            <label
              htmlFor="profile-full-name"
              className="mb-1.5 text-xs font-medium text-text-secondary"
            >
              Full Name
            </label>
            <input
              id="profile-full-name"
              type="text"
              value={fields.displayName}
              onChange={(event) => onFieldChange("displayName", event.target.value)}
              aria-invalid={Boolean(errors.displayName)}
              aria-describedby={
                errors.displayName ? "profile-full-name-error" : undefined
              }
              className={`h-9 rounded-[var(--radius-control)] border bg-surface-elevated px-3 text-[13px] text-text-primary transition-colors focus:border-focus-ring focus:ring-2 focus:ring-focus-ring/15 focus:outline-none ${
                errors.displayName ? "border-danger" : "border-border-interactive"
              }`}
              placeholder="Enter full name"
            />
            {errors.displayName && (
              <span
                id="profile-full-name-error"
                role="alert"
                className="mt-1 text-xs text-danger"
              >
                {errors.displayName}
              </span>
            )}
          </div>

          <div className="flex flex-col">
            <label
              htmlFor="profile-email-readonly"
              className="mb-1.5 text-xs font-medium text-text-secondary"
            >
              Account Email (Auth-Managed)
            </label>
            <input
              id="profile-email-readonly"
              type="email"
              value={email ?? ""}
              placeholder="Not assigned"
              readOnly
              aria-readonly="true"
              className="h-9 cursor-not-allowed rounded-[var(--radius-control)] border border-border-default bg-canvas px-3 font-mono text-xs text-text-metadata focus:outline-none"
            />
          </div>

          <div className="flex flex-col">
            <label
              htmlFor="profile-job-title"
              className="mb-1.5 text-xs font-medium text-text-secondary"
            >
              Job Title / Designation (Optional)
            </label>
            <input
              id="profile-job-title"
              type="text"
              value={fields.jobTitle}
              onChange={(event) => onFieldChange("jobTitle", event.target.value)}
              aria-invalid={Boolean(errors.jobTitle)}
              aria-describedby={errors.jobTitle ? "profile-job-title-error" : undefined}
              className={`h-9 rounded-[var(--radius-control)] border bg-surface-elevated px-3 text-[13px] text-text-primary transition-colors focus:border-focus-ring focus:ring-2 focus:ring-focus-ring/15 focus:outline-none ${
                errors.jobTitle ? "border-danger" : "border-border-interactive"
              }`}
              placeholder="e.g. Finance Controller or Tax Partner"
            />
            {errors.jobTitle && (
              <span
                id="profile-job-title-error"
                role="alert"
                className="mt-1 text-xs text-danger"
              >
                {errors.jobTitle}
              </span>
            )}
          </div>

          <div className="flex flex-col">
            <label
              htmlFor="profile-timezone-trigger"
              className="mb-1.5 text-xs font-medium text-text-secondary"
            >
              Preferred Timezone
            </label>
            <SelectDropdown
              id="profile-timezone"
              label="Preferred timezone"
              value={selectedTzLabel}
              options={tzLabels}
              onChange={(label) => {
                const match = timezoneOptions.find((tz) => formatTzLabel(tz) === label);
                if (match) onFieldChange("timezone", match);
              }}
              fullWidth
              menuClassName="w-full min-w-full"
            />
          </div>
        </div>

        {/* Organization Identity & Server-Validated Tenant Scope */}
        <div className="mt-5 rounded-[var(--radius-control)] border border-border-default bg-canvas p-4">
          <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-start">
            <div className="min-w-0 space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-[10.5px] font-semibold uppercase tracking-wider text-text-metadata">
                  Organization &amp; Tenant Scope
                </span>
                <StatusBadge
                  tone={isStaff ? "emerald" : "neutral"}
                  label={
                    isStaff
                      ? "Staff Org Access · Server Verified"
                      : "Client Org Locked · Server Enforced"
                  }
                  showDot={false}
                />
              </div>

              {activeOrganization ? (
                <div className="space-y-1 text-xs text-text-secondary">
                  <p className="text-[13px] font-medium text-text-primary">
                    {activeOrganization.name}
                  </p>
                  <p className="font-mono text-[11px] text-text-metadata">
                    Org ID: {activeOrganization.id} · GSTIN:{" "}
                    {activeOrganization.gstin ?? "Unregistered"} · State:{" "}
                    {activeOrganization.state_code ?? "N/A"} · Filing:{" "}
                    {activeOrganization.filing_frequency}
                  </p>
                </div>
              ) : (
                <p className="text-xs text-warning">
                  {authorizedOrganizations.length === 0
                    ? "No active client organizations are assigned to this account yet."
                    : "Select an authorized client organization from the switcher to scope workspace requests."}
                </p>
              )}

              <p className="text-[11px] text-text-metadata">
                {isStaff
                  ? "Organization switching sends X-Organization-Id and is verified on every API call via staff_organization_memberships."
                  : "Client accounts remain strictly bound to their assigned PostgreSQL organization_id."}
              </p>
            </div>

            <div className="flex w-full shrink-0 flex-col items-stretch gap-2 sm:w-64">
              {isStaff && authorizedOrganizations.length > 0 ? (
                <>
                  <label
                    htmlFor="profile-active-org-trigger"
                    className="font-mono text-[10px] uppercase tracking-wider text-text-metadata"
                  >
                    Active Client Organization
                  </label>
                  <SelectDropdown
                    id="profile-active-org"
                    label="Active client organization"
                    value={selectedOrgLabel}
                    options={orgLabels}
                    onChange={(label) => {
                      const match = authorizedOrganizations.find(
                        (org) => formatOrgLabel(org) === label,
                      );
                      if (match) onSelectOrganization(match.id);
                    }}
                    fullWidth
                    menuClassName="right-0 left-auto min-w-full sm:min-w-[260px]"
                  />
                </>
              ) : (
                <div className="flex flex-col items-start gap-1.5 sm:items-end">
                  <span className="font-mono text-[10px] uppercase tracking-wider text-text-metadata">
                    Role Assignment (Read-Only)
                  </span>
                  <span className="rounded-[var(--radius-badge)] border border-border-default bg-surface-1 px-2.5 py-1 font-mono text-xs text-text-primary">
                    {role}
                  </span>
                  <Link
                    to="/settings#business-profile"
                    className="font-mono text-[10.5px] text-brand-forest hover:underline"
                  >
                    Edit Business Name → Settings
                  </Link>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
