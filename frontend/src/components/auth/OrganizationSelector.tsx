import { useAuthRole } from "../../app/roleContext";

export interface OrganizationSelectorProps {
  variant?: "header" | "picker";
}

/**
 * Staff-only client organization selector backed strictly by backend `/api/v1/auth/me`
 * `authorized_organizations`. Hidden from client users, who remain locked to their DB org.
 */
export function OrganizationSelector({ variant = "header" }: OrganizationSelectorProps) {
  const {
    role,
    user,
    authorizedOrganizations,
    reviewerOrganizations,
    selectedOrganizationId,
    selectedOrganization,
    selectOrganization,
  } = useAuthRole();

  const selectableOrgs =
    user?.role === "admin"
      ? authorizedOrganizations
      : reviewerOrganizations.length > 0
        ? reviewerOrganizations
        : authorizedOrganizations;

  if (role === "client" || selectableOrgs.length === 0) {
    return null;
  }

  if (variant === "picker") {
    return (
      <div className="mx-auto max-w-xl rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-6 shadow-[var(--shadow-surface)]">
        <p className="font-mono text-[11px] font-semibold uppercase tracking-[0.08em] text-text-metadata">
          Organization Context Required
        </p>
        <h1 className="mt-2 text-lg font-semibold text-text-primary">
          Select a client organization to continue
        </h1>
        <p className="mt-1.5 text-sm leading-relaxed text-text-secondary">
          Your {role} account has access to multiple client workspaces. Choose which
          organization context to send via{" "}
          <code className="rounded bg-surface-2 px-1 py-0.5 font-mono text-xs text-text-primary">
            X-Organization-Id
          </code>
          .
        </p>

        <ul className="mt-5 space-y-2.5" aria-label="Authorized organizations">
          {selectableOrgs.map((org) => {
            const isSelected = selectedOrganizationId === org.id;
            return (
              <li key={org.id}>
                <button
                  type="button"
                  onClick={() => selectOrganization(org.id)}
                  className={`flex w-full items-center justify-between gap-3 rounded-[var(--radius-control)] border px-4 py-3 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                    isSelected
                      ? "border-brand-forest bg-brand-forest/10 text-text-primary"
                      : "border-border-default bg-surface-elevated text-text-primary hover:border-border-interactive hover:bg-surface-hover"
                  }`}
                >
                  <span className="min-w-0">
                    <span className="block truncate text-sm font-semibold">
                      {org.name}
                    </span>
                    <span className="mt-0.5 block font-mono text-xs text-text-metadata">
                      GSTIN {org.gstin} · {org.filing_frequency}
                    </span>
                  </span>
                  <span className="shrink-0 rounded-[var(--radius-badge)] border border-border-default bg-surface-1 px-2.5 py-1 text-xs font-medium text-brand-forest">
                    Open workspace
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      </div>
    );
  }

  return (
    <div className="flex min-w-0 items-center gap-2">
      <label htmlFor="workspace-organization-selector" className="sr-only">
        Active client organization
      </label>
      <select
        id="workspace-organization-selector"
        aria-label="Active client organization"
        value={selectedOrganizationId ?? ""}
        onChange={(event) => {
          const nextId = event.target.value;
          if (nextId) {
            selectOrganization(nextId);
          }
        }}
        className="h-9 max-w-[130px] truncate rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 px-2.5 text-xs font-medium text-text-primary shadow-[var(--shadow-control)] transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring sm:max-w-[200px] lg:max-w-[175px] xl:max-w-[225px]"
      >
        {selectedOrganizationId === null && (
          <option value="" disabled>
            Select client organization...
          </option>
        )}
        {selectableOrgs.map((org) => (
          <option key={org.id} value={org.id}>
            {org.name} ({org.gstin})
          </option>
        ))}
      </select>
      {selectedOrganization && (
        <span className="hidden font-mono text-[11px] text-text-metadata xl:inline">
          {selectedOrganization.state_code}
        </span>
      )}
    </div>
  );
}
