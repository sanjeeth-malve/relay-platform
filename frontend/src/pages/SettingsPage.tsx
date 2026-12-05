import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import { Link } from "react-router";
import { BusinessProfileCard } from "../components/BusinessProfileCard";
import { Button } from "../components/Button";
import { SelectDropdown } from "../components/SelectDropdown";
import { SettingsSwitchRow } from "../components/SettingsSwitchRow";
import {
  SettingsPoliciesPanel,
  SettingsToolsPanel,
} from "../components/SettingsToolsAndPolicies";
import { StatusBadge } from "../components/StatusBadge";
import { useMotionPreference } from "../context/MotionPreferenceContext";
import { AUTHORIZED_RUNTIME_TOOLS, SETTINGS_INITIAL_STATE } from "../data/settingsMock";
import { DEFAULT_USER_PREFERENCES, useUserProfile } from "../hooks/useUserProfile";
import { describeError, isMockModeEnabled } from "../lib/api";
import {
  PROFILE_DOCUMENT_KIND_OPTIONS,
  PROFILE_GST_RETURN_VIEW_OPTIONS,
  PROFILE_REPORT_FORMAT_OPTIONS,
} from "../types/profile";
import {
  preferencesToSettingsState,
  type EditableSettingsState,
  type SettingsTabId,
  type SettingsValidationErrors,
} from "../types/settings";

const PERIOD_REGEX = /^\d{4}-(0[1-9]|1[0-2])$/;

const SETTINGS_TABS: readonly {
  id: SettingsTabId;
  label: string;
  scope: "Personal" | "Org Governance";
}[] = [
  { id: "general", label: "General & Defaults", scope: "Personal" },
  { id: "notifications", label: "Notifications", scope: "Personal" },
  { id: "tools", label: "Authorized Tools", scope: "Org Governance" },
  { id: "policies", label: "Approval Policies", scope: "Org Governance" },
];

function validateSettings(state: EditableSettingsState): SettingsValidationErrors {
  const errors: SettingsValidationErrors = {};
  const trimmedPeriod = state.defaultPeriod.trim();
  if (trimmedPeriod.length > 0 && !PERIOD_REGEX.test(trimmedPeriod)) {
    errors.defaultPeriod =
      "Default period must use YYYY-MM format (e.g. 2026-11) or be left blank.";
  }
  return errors;
}

function areSettingsEqual(a: EditableSettingsState, b: EditableSettingsState): boolean {
  return (
    a.autoScrollSseLogs === b.autoScrollSseLogs &&
    a.compactDataDensity === b.compactDataDensity &&
    a.reduceUiMotion === b.reduceUiMotion &&
    a.defaultPeriod === b.defaultPeriod &&
    a.defaultDocumentKind === b.defaultDocumentKind &&
    a.defaultReportExportFormat === b.defaultReportExportFormat &&
    a.defaultGstReturnView === b.defaultGstReturnView &&
    a.notifyApprovalRequired === b.notifyApprovalRequired &&
    a.notifyGstFilingUpdates === b.notifyGstFilingUpdates
  );
}

export function SettingsPage() {
  const { appReducedMotion, osReducedMotion, setAppReducedMotion } =
    useMotionPreference();
  const isMockMode = isMockModeEnabled();
  const {
    profile,
    isLoading: isProfileLoading,
    isError: isProfileError,
    error: profileError,
    updateProfile,
    isUpdating,
  } = useUserProfile();

  const [activeTab, setActiveTab] = useState<SettingsTabId>("general");
  const tabRefs = useRef<Partial<Record<SettingsTabId, HTMLButtonElement | null>>>({});

  const initialFromHook = useMemo(
    () =>
      profile
        ? preferencesToSettingsState(profile.preferences ?? DEFAULT_USER_PREFERENCES)
        : { ...SETTINGS_INITIAL_STATE, reduceUiMotion: appReducedMotion },
    [profile, appReducedMotion],
  );

  const [savedSettings, setSavedSettings] =
    useState<EditableSettingsState>(initialFromHook);
  const [draftSettings, setDraftSettings] =
    useState<EditableSettingsState>(initialFromHook);
  const savedSettingsRef = useRef(savedSettings);
  const draftSettingsRef = useRef(draftSettings);
  savedSettingsRef.current = savedSettings;
  draftSettingsRef.current = draftSettings;
  const [errors, setErrors] = useState<SettingsValidationErrors>({});
  const [feedback, setFeedback] = useState<{
    tone: "emerald" | "neutral" | "danger";
    title: string;
    message: string;
  } | null>(null);

  useEffect(() => {
    if (!profile) return;
    const next = preferencesToSettingsState(
      profile.preferences ?? DEFAULT_USER_PREFERENCES,
    );
    if (areSettingsEqual(draftSettingsRef.current, savedSettingsRef.current)) {
      setDraftSettings(next);
    }
    setSavedSettings(next);
  }, [profile]);

  const isDirty = useMemo(
    () => !areSettingsEqual(draftSettings, savedSettings),
    [draftSettings, savedSettings],
  );

  const isDefaultDraft = useMemo(
    () => areSettingsEqual(draftSettings, SETTINGS_INITIAL_STATE),
    [draftSettings],
  );

  const updateField = <K extends keyof EditableSettingsState>(
    key: K,
    value: EditableSettingsState[K],
  ) => {
    setDraftSettings((prev) => ({ ...prev, [key]: value }));
    if (key === "defaultPeriod" && errors.defaultPeriod) {
      setErrors((prev) => ({ ...prev, defaultPeriod: undefined }));
    }
    if (feedback) {
      setFeedback(null);
    }
  };

  const handleCancel = () => {
    setDraftSettings(savedSettings);
    setErrors({});
    setFeedback({
      tone: "neutral",
      title: "Changes Reverted",
      message: "Restored personal workspace settings to your last saved configuration.",
    });
  };

  const handleRestoreDefaults = () => {
    setDraftSettings({
      ...SETTINGS_INITIAL_STATE,
      reduceUiMotion: osReducedMotion ? true : SETTINGS_INITIAL_STATE.reduceUiMotion,
    });
    setErrors({});
    setFeedback({
      tone: "neutral",
      title: "Defaults Loaded",
      message:
        "Loaded recommended defaults into the form. Click Save Preferences to persist.",
    });
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const validationErrors = validateSettings(draftSettings);
    if (Object.keys(validationErrors).length > 0) {
      setErrors(validationErrors);
      setActiveTab("general");
      setFeedback({
        tone: "danger",
        title: "Validation Error",
        message: "Fix the highlighted preference field before saving.",
      });
      setTimeout(() => {
        document.getElementById("settings-default-period")?.focus();
      }, 0);
      return;
    }

    const cleanPeriod = draftSettings.defaultPeriod.trim();
    try {
      const updated = await updateProfile({
        preferences: {
          default_period: cleanPeriod.length > 0 ? cleanPeriod : null,
          default_document_kind: draftSettings.defaultDocumentKind,
          default_report_export_format: draftSettings.defaultReportExportFormat,
          default_gst_return_view: draftSettings.defaultGstReturnView,
          notify_approval_required: draftSettings.notifyApprovalRequired,
          notify_gst_filing_updates: draftSettings.notifyGstFilingUpdates,
          auto_scroll_sse_logs: draftSettings.autoScrollSseLogs,
          compact_data_density: draftSettings.compactDataDensity,
          reduce_ui_motion: draftSettings.reduceUiMotion,
        },
      });
      const persistedState = preferencesToSettingsState(
        updated.preferences ?? DEFAULT_USER_PREFERENCES,
      );
      setSavedSettings(persistedState);
      setDraftSettings(persistedState);
      setAppReducedMotion(persistedState.reduceUiMotion);
      setErrors({});
      setFeedback({
        tone: "emerald",
        title: isMockMode ? "Saved in Preview Store" : "Preferences Saved",
        message: isMockMode
          ? "Updated personal workspace preferences in preview mode."
          : "Persisted your Bookkeeping, GST Tax Filing, and interface preferences to your user profile.",
      });
    } catch (err) {
      setFeedback({
        tone: "danger",
        title: "Save Failed",
        message: describeError(err).message,
      });
    }
  };

  const activeScope = SETTINGS_TABS.find((t) => t.id === activeTab)?.scope ?? "Personal";

  const handleSettingsTabKeyDown = (
    event: KeyboardEvent<HTMLButtonElement>,
    currentIndex: number,
  ) => {
    let nextIndex: number;
    if (event.key === "ArrowRight") {
      nextIndex = (currentIndex + 1) % SETTINGS_TABS.length;
    } else if (event.key === "ArrowLeft") {
      nextIndex = (currentIndex - 1 + SETTINGS_TABS.length) % SETTINGS_TABS.length;
    } else if (event.key === "Home") {
      nextIndex = 0;
    } else if (event.key === "End") {
      nextIndex = SETTINGS_TABS.length - 1;
    } else {
      return;
    }
    event.preventDefault();
    const targetId = SETTINGS_TABS[nextIndex]?.id;
    if (!targetId) return;
    setActiveTab(targetId);
    tabRefs.current[targetId]?.focus();
  };

  return (
    <div className="mx-auto flex w-full max-w-[820px] min-w-0 flex-col gap-6 pb-4">
      <BusinessProfileCard />

      <form
        onSubmit={(e) => void handleSubmit(e)}
        noValidate
        className="flex flex-col gap-6"
      >
        {/* Page Header Row */}
        <header className="flex flex-col justify-between gap-3 sm:flex-row sm:items-end">
          <div className="min-w-0 space-y-1.5">
            <span className="block font-mono text-[10.5px] font-medium uppercase tracking-[0.08em] text-text-metadata">
              Workspace &amp; Personal Configuration
            </span>
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="font-display text-[26px] font-medium leading-tight tracking-[-0.02em] text-text-primary sm:text-[30px]">
                Settings
              </h1>
              {isDirty ? (
                <StatusBadge
                  tone="amber"
                  label="Unsaved Changes"
                  showDot
                  className="text-[10px]"
                />
              ) : isProfileError ? (
                <StatusBadge
                  tone="amber"
                  label="Profile Sync Unavailable"
                  showDot={false}
                  className="text-[10px]"
                />
              ) : (
                <StatusBadge
                  tone={isMockMode ? "amber" : profile ? "emerald" : "neutral"}
                  label={
                    isMockMode
                      ? "Preview Mode (VITE_USE_MOCKS)"
                      : !profile || isProfileLoading
                        ? "Loading Preferences..."
                        : "Synced with Backend Profile"
                  }
                  showDot={false}
                  className="max-w-full !whitespace-normal text-left text-[10px] sm:!whitespace-nowrap"
                />
              )}
            </div>
            <p className="text-[13px] text-text-secondary">
              Configure personal Bookkeeping &amp; GST defaults, interface density, and
              review server-enforced tool and approval governance.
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
              disabled={!profile || isUpdating}
            >
              {isUpdating ? "Saving..." : "Save Preferences"}
            </Button>
          </div>
        </header>

        {/* Horizontal Tabs Bar */}
        <div
          role="tablist"
          aria-label="Settings configuration sections"
          className="flex gap-5 overflow-x-auto border-b border-border-default pb-px sm:gap-6"
        >
          {SETTINGS_TABS.map((tab, index) => {
            const isSelected = activeTab === tab.id;
            const tabHasError = tab.id === "general" && Boolean(errors.defaultPeriod);
            return (
              <button
                key={tab.id}
                ref={(el) => {
                  tabRefs.current[tab.id] = el;
                }}
                id={`settings-tab-${tab.id}`}
                type="button"
                role="tab"
                aria-selected={isSelected}
                aria-controls={`settings-panel-${tab.id}`}
                tabIndex={isSelected ? 0 : -1}
                onClick={() => setActiveTab(tab.id)}
                onKeyDown={(e) => handleSettingsTabKeyDown(e, index)}
                className={`relative flex h-11 shrink-0 items-center gap-1.5 text-[13px] font-medium transition-colors whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-focus-ring sm:h-10 ${
                  isSelected
                    ? "text-text-primary"
                    : "text-text-secondary hover:text-text-primary"
                }`}
              >
                <span>{tab.label}</span>
                <span
                  className={`rounded-[3px] border px-1 py-0 font-mono text-[9px] uppercase ${
                    tab.scope === "Org Governance"
                      ? "border-warning-border/35 bg-section-ochre/70 text-warning"
                      : "border-border-default bg-surface-1 text-text-metadata"
                  }`}
                >
                  {tab.scope === "Org Governance" ? "Runtime" : "User"}
                </span>
                {tabHasError && (
                  <span
                    role="img"
                    aria-label="Contains validation error"
                    className="h-1.5 w-1.5 rounded-full bg-danger"
                  />
                )}
                {isSelected && (
                  <span
                    aria-hidden="true"
                    className="absolute right-0 bottom-0 left-0 h-[2px] bg-brand-forest"
                  />
                )}
              </button>
            );
          })}
        </div>

        {/* Feedback Banner */}
        {feedback && (
          <div
            role={feedback.tone === "danger" ? "alert" : "status"}
            aria-live="polite"
            className={`flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-control)] border px-3.5 py-2.5 text-xs ${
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

        {isProfileError && !profile && (
          <div
            role="alert"
            className="rounded-[var(--radius-control)] border border-warning/40 bg-section-ochre/45 px-3.5 py-2.5 text-xs text-text-secondary"
          >
            User preferences sync unavailable ({describeError(profileError).message}).
            Business profile updates above remain independent.
          </div>
        )}

        {/* Tab Panel 1: General & Bookkeeping/GST Defaults */}
        {activeTab === "general" && (
          <div
            id="settings-panel-general"
            role="tabpanel"
            aria-labelledby="settings-tab-general"
            className="space-y-6"
          >
            <section aria-labelledby="settings-execution-heading" className="space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2
                  id="settings-execution-heading"
                  className="font-mono text-[11px] font-semibold uppercase tracking-wider text-text-metadata"
                >
                  Execution &amp; Interface Preferences
                </h2>
                <Link
                  to="/profile"
                  className="inline-flex min-h-[28px] items-center rounded-[var(--radius-badge)] px-1.5 font-mono text-[10px] text-brand-forest hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
                >
                  Personal Identity &amp; Avatar → Profile
                </Link>
              </div>

              <div className="divide-y divide-border-default overflow-hidden rounded-[var(--radius-control)] border border-border-default bg-surface-1">
                <SettingsSwitchRow
                  id="toggle-auto-scroll-logs"
                  label="Auto-scroll Live SSE Logs"
                  description="Automatically follow incoming worker log events inside the Task Execution inspector."
                  checked={draftSettings.autoScrollSseLogs}
                  onToggle={(val) => updateField("autoScrollSseLogs", val)}
                  scopeBadge="User Preference"
                />

                <SettingsSwitchRow
                  id="toggle-compact-density"
                  label="Compact Data Density"
                  description="Apply tighter row spacing across Bookkeeping ledgers and Tax reconciliation tables."
                  checked={draftSettings.compactDataDensity}
                  onToggle={(val) => updateField("compactDataDensity", val)}
                  scopeBadge="User Preference"
                />

                <SettingsSwitchRow
                  id="toggle-reduce-motion"
                  label="Prefer Reduced Motion"
                  description={
                    osReducedMotion
                      ? "Active via OS reduced-motion preference (cannot be overridden by app setting)."
                      : "Minimize UI overlay transitions, smooth scrolling, and subtle pulse indicators."
                  }
                  checked={osReducedMotion || draftSettings.reduceUiMotion}
                  disabled={osReducedMotion}
                  onToggle={(val) => updateField("reduceUiMotion", val)}
                  scopeBadge="Accessibility"
                />
              </div>
            </section>

            <section
              aria-labelledby="settings-domain-defaults-heading"
              className="space-y-2.5"
            >
              <h2
                id="settings-domain-defaults-heading"
                className="font-mono text-[11px] font-semibold uppercase tracking-wider text-text-metadata"
              >
                Bookkeeping &amp; GST Defaults
              </h2>

              <div className="grid grid-cols-1 gap-4 rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-4 sm:grid-cols-2">
                <div className="flex flex-col">
                  <label
                    htmlFor="settings-default-period"
                    className="mb-1.5 text-xs font-medium text-text-secondary"
                  >
                    Default Accounting Period (YYYY-MM)
                  </label>
                  <input
                    id="settings-default-period"
                    type="text"
                    value={draftSettings.defaultPeriod}
                    onChange={(event) => updateField("defaultPeriod", event.target.value)}
                    aria-invalid={Boolean(errors.defaultPeriod)}
                    placeholder="Auto (latest open period)"
                    className={`h-9 rounded-[var(--radius-control)] border bg-surface-elevated px-3 font-mono text-xs text-text-primary focus:border-focus-ring focus:ring-2 focus:ring-focus-ring/15 focus:outline-none ${
                      errors.defaultPeriod ? "border-danger" : "border-border-interactive"
                    }`}
                  />
                  {errors.defaultPeriod && (
                    <span role="alert" className="mt-1 text-xs text-danger">
                      {errors.defaultPeriod}
                    </span>
                  )}
                </div>

                <div className="flex flex-col">
                  <label
                    htmlFor="settings-document-kind-trigger"
                    className="mb-1.5 text-xs font-medium text-text-secondary"
                  >
                    Default Document Upload Kind
                  </label>
                  <SelectDropdown
                    id="settings-document-kind"
                    label="Default document upload kind"
                    value={
                      PROFILE_DOCUMENT_KIND_OPTIONS.find(
                        (o) => o.value === draftSettings.defaultDocumentKind,
                      )?.label ?? PROFILE_DOCUMENT_KIND_OPTIONS[0].label
                    }
                    options={PROFILE_DOCUMENT_KIND_OPTIONS.map((o) => o.label)}
                    onChange={(label) => {
                      const match = PROFILE_DOCUMENT_KIND_OPTIONS.find(
                        (o) => o.label === label,
                      );
                      if (match) updateField("defaultDocumentKind", match.value);
                    }}
                    fullWidth
                    menuClassName="w-full min-w-full"
                  />
                </div>

                <div className="flex flex-col">
                  <label
                    htmlFor="settings-export-format-trigger"
                    className="mb-1.5 text-xs font-medium text-text-secondary"
                  >
                    Default Report Export Format
                  </label>
                  <SelectDropdown
                    id="settings-export-format"
                    label="Default report export format"
                    value={
                      PROFILE_REPORT_FORMAT_OPTIONS.find(
                        (o) => o.value === draftSettings.defaultReportExportFormat,
                      )?.label ?? PROFILE_REPORT_FORMAT_OPTIONS[0].label
                    }
                    options={PROFILE_REPORT_FORMAT_OPTIONS.map((o) => o.label)}
                    onChange={(label) => {
                      const match = PROFILE_REPORT_FORMAT_OPTIONS.find(
                        (o) => o.label === label,
                      );
                      if (match) updateField("defaultReportExportFormat", match.value);
                    }}
                    fullWidth
                    menuClassName="w-full min-w-full"
                  />
                </div>

                <div className="flex flex-col">
                  <label
                    htmlFor="settings-gst-return-view-trigger"
                    className="mb-1.5 text-xs font-medium text-text-secondary"
                  >
                    Preferred GST Return Preparation View
                  </label>
                  <SelectDropdown
                    id="settings-gst-return-view"
                    label="Preferred GST return preparation view"
                    value={
                      PROFILE_GST_RETURN_VIEW_OPTIONS.find(
                        (o) => o.value === draftSettings.defaultGstReturnView,
                      )?.label ?? PROFILE_GST_RETURN_VIEW_OPTIONS[0].label
                    }
                    options={PROFILE_GST_RETURN_VIEW_OPTIONS.map((o) => o.label)}
                    onChange={(label) => {
                      const match = PROFILE_GST_RETURN_VIEW_OPTIONS.find(
                        (o) => o.label === label,
                      );
                      if (match) updateField("defaultGstReturnView", match.value);
                    }}
                    fullWidth
                    menuClassName="w-full min-w-full"
                  />
                </div>
              </div>
            </section>
          </div>
        )}

        {/* Tab Panel 2: Notifications */}
        {activeTab === "notifications" && (
          <div
            id="settings-panel-notifications"
            role="tabpanel"
            aria-labelledby="settings-tab-notifications"
            className="space-y-3"
          >
            <h2 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-text-metadata">
              Bookkeeping &amp; GST Notification Preferences
            </h2>

            <div className="divide-y divide-border-default overflow-hidden rounded-[var(--radius-control)] border border-border-default bg-surface-1">
              <SettingsSwitchRow
                id="toggle-notify-approval"
                label="Human-in-the-Loop Approval Alerts"
                description="Highlight review gates immediately when Monthly Close or GST submission awaits reviewer approval."
                checked={draftSettings.notifyApprovalRequired}
                onToggle={(val) => updateField("notifyApprovalRequired", val)}
                scopeBadge="Persisted Alert"
              />

              <SettingsSwitchRow
                id="toggle-notify-gst-filing"
                label="GST Reconciliation &amp; Return Ready"
                description="Track readiness notifications when GSTR-1, GSTR-3B, or GSTR-2B reconciliation completes."
                checked={draftSettings.notifyGstFilingUpdates}
                onToggle={(val) => updateField("notifyGstFilingUpdates", val)}
                scopeBadge="Persisted Alert"
              />
            </div>
          </div>
        )}

        {/* Tab Panel 3: Authorized Tools (Read-Only Inventory) */}
        {activeTab === "tools" && (
          <div
            id="settings-panel-tools"
            role="tabpanel"
            aria-labelledby="settings-tab-tools"
          >
            <SettingsToolsPanel tools={AUTHORIZED_RUNTIME_TOOLS} />
          </div>
        )}

        {/* Tab Panel 4: Approval Policies (Read-Only Server Invariants) */}
        {activeTab === "policies" && (
          <div
            id="settings-panel-policies"
            role="tabpanel"
            aria-labelledby="settings-tab-policies"
          >
            <SettingsPoliciesPanel />
          </div>
        )}

        {/* Footer Telemetry Strip */}
        <footer className="flex flex-col justify-between gap-2.5 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-4 py-3 sm:flex-row sm:items-center">
          <div className="flex min-w-0 items-center gap-2.5 text-xs text-text-secondary">
            <span>
              Viewing{" "}
              <strong className="font-medium text-text-primary">{activeScope}</strong>{" "}
              configuration ·{" "}
              {isMockMode
                ? "Running in preview mode (VITE_USE_MOCKS=true)."
                : "Personal preferences persist in PostgreSQL user_profiles."}
            </span>
          </div>

          <div className="flex shrink-0 flex-wrap items-center gap-2.5">
            {!isDefaultDraft && (
              <button
                type="button"
                onClick={handleRestoreDefaults}
                className="inline-flex min-h-[28px] items-center rounded-[var(--radius-badge)] border border-border-interactive bg-surface-elevated px-2.5 py-0.5 font-mono text-[10.5px] font-medium text-text-primary transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring"
              >
                Restore Defaults
              </button>
            )}
          </div>
        </footer>
      </form>
    </div>
  );
}
