import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Navigate, useNavigate } from "react-router";
import { useAuthRole } from "../app/roleContext";
import {
  ApiError,
  createIdempotencyKey,
  recoverOnboarding,
  saveOnboardingDraft,
  submitOnboardingRegistration,
  uploadOnboardingLogo,
} from "../lib/api";
import type {
  OnboardingRegistrationOut,
  OnboardingStatusOut,
  RegistrationDraftUpsertRequest,
  RegistrationSubmitRequest,
} from "../types/api";
import {
  ACCOUNTING_BASIS_OPTIONS,
  BUSINESS_CONSTITUTION_LABELS,
  BUSINESS_TYPE_LABELS,
  FILING_FREQUENCY_OPTIONS,
  INDIAN_STATES_AND_UTS,
  defaultIndianFinancialYear,
  findStateByCode,
  validateIndianGstinFormat,
  validateOnboardingStep,
  type OnboardingAddressForm,
  type OnboardingFormState,
} from "../utils/onboardingValidation";

const TOTAL_STEPS = 6;
const STEP_TITLES = [
  "Owner Info",
  "Business Identity",
  "GST & Tax",
  "Address",
  "Bookkeeping",
  "Review & Consent",
] as const;

const CONSENT_VERSION = "2026-12-v1";

function emptyAddress(): OnboardingAddressForm {
  return {
    line1: "",
    line2: "",
    city: "",
    state: "Karnataka",
    state_code: "29",
    pin_code: "",
    country: "IN",
  };
}

function hydrateAddress(
  raw: Record<string, unknown> | null | undefined,
): OnboardingAddressForm {
  const base = emptyAddress();
  if (!raw) return base;
  const code =
    typeof raw.state_code === "string" && findStateByCode(raw.state_code)
      ? raw.state_code
      : base.state_code;
  const stateMeta = findStateByCode(code);
  return {
    line1: typeof raw.line1 === "string" ? raw.line1 : "",
    line2: typeof raw.line2 === "string" ? raw.line2 : "",
    city: typeof raw.city === "string" ? raw.city : "",
    state:
      typeof raw.state === "string" && raw.state.trim()
        ? raw.state
        : (stateMeta?.name ?? base.state),
    state_code: code,
    pin_code: typeof raw.pin_code === "string" ? raw.pin_code : "",
    country: typeof raw.country === "string" && raw.country ? raw.country : "IN",
  };
}

function buildInitialForm(
  reg: OnboardingRegistrationOut | null | undefined,
  verifiedEmail: string | null | undefined,
  suggestedName: string | null | undefined,
): OnboardingFormState {
  const gstRegistered = reg?.gst_registered ?? true;
  const compositionScheme = Boolean(reg?.composition_scheme);
  const rawFreq = reg?.filing_frequency;
  const filingFreq =
    rawFreq === "monthly" ||
    rawFreq === "quarterly" ||
    rawFreq === "composition" ||
    rawFreq === "none"
      ? rawFreq
      : gstRegistered
        ? compositionScheme
          ? "composition"
          : "monthly"
        : "none";

  const principal = hydrateAddress(reg?.principal_address);

  return {
    owner_full_name: reg?.owner_full_name ?? suggestedName ?? "",
    owner_email: (verifiedEmail || reg?.owner_email) ?? "",
    owner_mobile: reg?.owner_mobile ?? "",
    owner_designation: reg?.owner_designation ?? "Founder & Owner",
    owner_alt_contact: reg?.owner_alt_contact ?? "",
    business_display_name: reg?.business_display_name ?? "",
    legal_business_name: reg?.legal_business_name ?? "",
    business_type:
      (reg?.business_type as OnboardingFormState["business_type"]) ?? "retail_shop",
    industry_category: reg?.industry_category ?? "",
    business_constitution:
      (reg?.business_constitution as OnboardingFormState["business_constitution"]) ??
      "sole_proprietorship",
    business_description: reg?.business_description ?? "",
    logo_storage_path: reg?.logo_storage_path ?? "",
    gst_registered: gstRegistered,
    gstin: reg?.gstin ?? "",
    gst_state_code: reg?.gst_state_code ?? principal.state_code,
    composition_scheme: compositionScheme,
    pan: "",
    pan_masked_saved: reg?.pan_masked ?? null,
    principal_address: principal,
    billing_same_as_principal: reg?.billing_same_as_principal ?? true,
    billing_address: hydrateAddress(reg?.billing_address),
    financial_year: reg?.financial_year ?? defaultIndianFinancialYear(),
    accounting_basis:
      (reg?.accounting_basis as OnboardingFormState["accounting_basis"]) ?? "accrual",
    base_currency: reg?.base_currency ?? "INR",
    filing_frequency: filingFreq,
    accuracy_confirmed: Boolean(reg?.accuracy_confirmed),
    terms_accepted: Boolean(reg?.terms_accepted),
    privacy_acknowledged: Boolean(reg?.privacy_acknowledged),
    consent_version: reg?.consent_version ?? CONSENT_VERSION,
  };
}

function toDraftPayload(form: OnboardingFormState): RegistrationDraftUpsertRequest {
  return {
    owner_full_name: form.owner_full_name.trim() || null,
    owner_email: form.owner_email.trim() || null,
    owner_mobile: form.owner_mobile.trim() || null,
    owner_designation: form.owner_designation.trim() || null,
    owner_alt_contact: form.owner_alt_contact.trim() || null,
    business_display_name: form.business_display_name.trim() || null,
    legal_business_name: form.legal_business_name.trim() || null,
    business_type: form.business_type,
    industry_category: form.industry_category.trim() || null,
    business_constitution: form.business_constitution,
    business_description: form.business_description.trim() || null,
    logo_storage_path: form.logo_storage_path.trim() || null,
    gst_registered: form.gst_registered,
    gstin: form.gst_registered ? form.gstin.trim().toUpperCase() || null : null,
    gst_state_code: form.gst_registered
      ? form.gst_state_code
      : form.principal_address.state_code,
    composition_scheme: form.gst_registered ? form.composition_scheme : false,
    ...(form.pan.trim() ? { pan: form.pan.trim().toUpperCase() } : {}),
    principal_address: {
      line1: form.principal_address.line1.trim() || null,
      line2: form.principal_address.line2.trim() || null,
      city: form.principal_address.city.trim() || null,
      state: form.principal_address.state.trim() || null,
      state_code: form.principal_address.state_code || null,
      pin_code: form.principal_address.pin_code.trim() || null,
      country: "IN",
    },
    billing_same_as_principal: form.billing_same_as_principal,
    billing_address: form.billing_same_as_principal
      ? null
      : {
          line1: form.billing_address.line1.trim() || null,
          line2: form.billing_address.line2.trim() || null,
          city: form.billing_address.city.trim() || null,
          state: form.billing_address.state.trim() || null,
          state_code: form.billing_address.state_code || null,
          pin_code: form.billing_address.pin_code.trim() || null,
          country: "IN",
        },
    financial_year: form.financial_year.trim() || null,
    accounting_basis: form.accounting_basis,
    base_currency: "INR",
    filing_frequency: form.filing_frequency,
    accuracy_confirmed: form.accuracy_confirmed,
    terms_accepted: form.terms_accepted,
    privacy_acknowledged: form.privacy_acknowledged,
    consent_version: form.consent_version || CONSENT_VERSION,
  };
}

function toSubmitPayload(
  form: OnboardingFormState,
  idempotencyKey: string,
): RegistrationSubmitRequest {
  return {
    idempotency_key: idempotencyKey,
    owner_full_name: form.owner_full_name.trim(),
    owner_email: form.owner_email.trim() || null,
    owner_mobile: form.owner_mobile.trim(),
    owner_designation: form.owner_designation.trim(),
    owner_alt_contact: form.owner_alt_contact.trim() || null,
    business_display_name: form.business_display_name.trim(),
    legal_business_name: form.legal_business_name.trim() || null,
    business_type: form.business_type,
    industry_category: form.industry_category.trim(),
    business_constitution: form.business_constitution,
    business_description: form.business_description.trim() || null,
    logo_storage_path: form.logo_storage_path.trim() || null,
    gst_registered: form.gst_registered,
    gstin: form.gst_registered ? form.gstin.trim().toUpperCase() : null,
    gst_state_code: form.gst_registered
      ? form.gst_state_code
      : form.principal_address.state_code,
    composition_scheme: form.gst_registered ? form.composition_scheme : false,
    pan: form.pan.trim() ? form.pan.trim().toUpperCase() : null,
    principal_address: {
      line1: form.principal_address.line1.trim(),
      line2: form.principal_address.line2.trim() || null,
      city: form.principal_address.city.trim(),
      state: form.principal_address.state.trim(),
      state_code: form.principal_address.state_code,
      pin_code: form.principal_address.pin_code.trim(),
      country: "IN",
    },
    billing_same_as_principal: form.billing_same_as_principal,
    billing_address: form.billing_same_as_principal
      ? null
      : {
          line1: form.billing_address.line1.trim(),
          line2: form.billing_address.line2.trim() || null,
          city: form.billing_address.city.trim(),
          state: form.billing_address.state.trim(),
          state_code: form.billing_address.state_code,
          pin_code: form.billing_address.pin_code.trim(),
          country: "IN",
        },
    financial_year: form.financial_year.trim(),
    accounting_basis: form.accounting_basis,
    base_currency: "INR",
    filing_frequency: form.filing_frequency,
    accuracy_confirmed: form.accuracy_confirmed,
    terms_accepted: form.terms_accepted,
    privacy_acknowledged: form.privacy_acknowledged,
    consent_version: form.consent_version || CONSENT_VERSION,
  };
}

/**
 * Phase 11D Self-Service Business Registration & Organization Provisioning Wizard (`/onboarding`).
 */
export function OnboardingPage() {
  const {
    authStatus,
    authError,
    onboardingStatus,
    sessionEmail,
    isLoadingUser,
    isDevOrMockMode,
    refreshAuthMe,
    refreshOnboardingStatus,
    completeOnboardingSession,
    requestLogout,
  } = useAuthRole();

  if (
    authStatus === "initializing" ||
    (isLoadingUser && authStatus !== "onboarding_required") ||
    (authStatus === "onboarding_required" && !onboardingStatus)
  ) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-canvas px-4 py-12 text-text-primary">
        <div className="w-full max-w-lg rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-6 shadow-[var(--shadow-surface)]">
          <p className="font-mono text-[11px] uppercase tracking-[0.08em] text-text-metadata">
            RELAY Onboarding
          </p>
          <h1 className="mt-2 text-xl font-semibold">Checking registration status</h1>
          <p className="mt-2 text-sm text-text-secondary">
            Loading your verified authentication context and saved business draft...
          </p>
        </div>
      </div>
    );
  }

  if (authStatus === "unauthenticated" || (authStatus === "idle" && !isDevOrMockMode)) {
    return <Navigate to="/login" state={{ from: "/onboarding" }} replace />;
  }

  if (authStatus === "authenticated" || authStatus === "mock") {
    return <Navigate to="/app" replace />;
  }

  if (
    authStatus === "inactive_account" ||
    authStatus === "missing_profile" ||
    authStatus === "prod_auth_unavailable" ||
    authStatus === "error" ||
    !onboardingStatus
  ) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-canvas px-4 py-12 text-text-primary">
        <div className="w-full max-w-lg rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-6 shadow-[var(--shadow-surface)] sm:p-8">
          <p className="font-mono text-[11px] uppercase tracking-[0.08em] text-text-metadata">
            RELAY Onboarding Access
          </p>
          <h1 className="mt-2 text-xl font-semibold">
            {authStatus === "inactive_account"
              ? "Account access restricted"
              : authStatus === "prod_auth_unavailable"
                ? "Authentication service unavailable"
                : "Unable to enter onboarding"}
          </h1>
          <p className="mt-2 text-sm leading-relaxed text-text-secondary">
            {authError ||
              "Your account could not enter self-service registration right now."}
          </p>
          <div className="mt-6 flex flex-wrap gap-3">
            <button
              type="button"
              onClick={() => void refreshAuthMe()}
              className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-brand-forest bg-brand-forest px-4 text-xs font-medium text-on-deep"
            >
              Retry check
            </button>
            <button
              type="button"
              onClick={requestLogout}
              className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-4 text-xs font-medium text-text-primary"
            >
              Sign out
            </button>
          </div>
        </div>
      </div>
    );
  }

  const wizardKey = `${onboardingStatus.user_id}:${onboardingStatus.registration?.id ?? "none"}`;
  return (
    <OnboardingWizardContent
      key={wizardKey}
      onboardingStatus={onboardingStatus}
      sessionEmail={sessionEmail}
      refreshOnboardingStatus={refreshOnboardingStatus}
      completeOnboardingSession={completeOnboardingSession}
      requestLogout={requestLogout}
    />
  );
}

interface OnboardingWizardContentProps {
  onboardingStatus: OnboardingStatusOut;
  sessionEmail: string | null;
  refreshOnboardingStatus: () => Promise<OnboardingStatusOut | null>;
  completeOnboardingSession: (welcomeMessage?: string) => Promise<void>;
  requestLogout: () => void;
}

function OnboardingWizardContent({
  onboardingStatus,
  sessionEmail,
  refreshOnboardingStatus,
  completeOnboardingSession,
  requestLogout,
}: OnboardingWizardContentProps) {
  const navigate = useNavigate();
  const [step, setStep] = useState(1);
  const [form, setForm] = useState<OnboardingFormState>(() =>
    buildInitialForm(
      onboardingStatus.registration,
      onboardingStatus.verified_email ?? sessionEmail,
      onboardingStatus.suggested_full_name,
    ),
  );
  const hydratedRegIdRef = useRef<string | null>(
    `${onboardingStatus.registration?.id ?? "none"}:${onboardingStatus.registration?.updated_at ?? "0"}`,
  );
  const submitKeyRef = useRef<string>(createIdempotencyKey("onboarding-submit"));

  const [stepErrors, setStepErrors] = useState<Record<string, string>>({});
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [bannerNotice, setBannerNotice] = useState<string | null>(null);
  const [isSavingDraft, setIsSavingDraft] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isRecovering, setIsRecovering] = useState(false);
  const [isUploadingLogo, setIsUploadingLogo] = useState(false);
  const [canRetrySubmit, setCanRetrySubmit] = useState(false);

  const verifiedEmailLocked = Boolean(
    onboardingStatus.email_verified && onboardingStatus.verified_email,
  );

  // Sync if recovery resets or updates the persisted draft after initial mount.
  useEffect(() => {
    const reg = onboardingStatus.registration;
    const hydrationKey = `${reg?.id ?? "none"}:${reg?.updated_at ?? "0"}`;
    if (hydratedRegIdRef.current === hydrationKey) return;
    hydratedRegIdRef.current = hydrationKey;
    setForm(
      buildInitialForm(
        reg,
        onboardingStatus.verified_email ?? sessionEmail,
        onboardingStatus.suggested_full_name,
      ),
    );
  }, [onboardingStatus, sessionEmail]);

  const gstCheck = useMemo(
    () =>
      form.gst_registered && form.gstin.trim().length > 0
        ? validateIndianGstinFormat(form.gstin)
        : null,
    [form.gst_registered, form.gstin],
  );

  const handleRecoverProvisioning = async () => {
    if (isRecovering) return;
    setBannerError(null);
    setBannerNotice(null);
    setIsRecovering(true);
    try {
      const recovery = await recoverOnboarding();
      if (recovery.lifecycle_state === "onboarding_completed" && recovery.client) {
        await completeOnboardingSession(
          `Welcome to ${recovery.client.name}. Your workspace was recovered cleanly.`,
        );
        navigate("/app", { replace: true });
        return;
      }
      if (recovery.registration) {
        hydratedRegIdRef.current = null;
        await refreshOnboardingStatus();
        setForm(
          buildInitialForm(
            recovery.registration,
            onboardingStatus?.verified_email ?? sessionEmail,
            onboardingStatus?.suggested_full_name,
          ),
        );
      }
      setBannerNotice(recovery.message);
    } catch (err) {
      setBannerError(
        err instanceof Error ? err.message : "Unable to reconcile onboarding state.",
      );
    } finally {
      setIsRecovering(false);
    }
  };

  if (onboardingStatus?.lifecycle_state === "onboarding_recovery_required") {
    return (
      <div className="flex min-h-screen items-center justify-center bg-canvas px-4 py-12 text-text-primary">
        <div className="w-full max-w-lg rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-6 shadow-[var(--shadow-surface)] sm:p-8">
          <p className="font-mono text-[11px] uppercase tracking-[0.08em] text-text-metadata">
            Onboarding Recovery Required
          </p>
          <h1 className="mt-2 text-xl font-semibold">
            Finalize your interrupted business registration
          </h1>
          <p className="mt-2 text-sm leading-relaxed text-text-secondary">
            {onboardingStatus.message}
          </p>
          {bannerError && (
            <div
              role="alert"
              className="mt-4 rounded-[var(--radius-control)] border border-danger/35 bg-danger/10 px-3 py-2 text-xs text-danger"
            >
              {bannerError}
            </div>
          )}
          <div className="mt-6 flex flex-wrap gap-3">
            <button
              type="button"
              disabled={isRecovering}
              onClick={() => void handleRecoverProvisioning()}
              className="inline-flex h-10 items-center rounded-[var(--radius-control)] border border-brand-forest bg-brand-forest px-4 text-xs font-medium text-on-deep disabled:opacity-60"
            >
              {isRecovering ? "Checking status..." : "Check & Resume Registration"}
            </button>
            <button
              type="button"
              onClick={requestLogout}
              className="inline-flex h-10 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-4 text-xs font-medium text-text-primary"
            >
              Sign out
            </button>
          </div>
        </div>
      </div>
    );
  }

  const updateForm = <K extends keyof OnboardingFormState>(
    key: K,
    value: OnboardingFormState[K],
  ) => {
    submitKeyRef.current = createIdempotencyKey("onboarding-submit");
    setCanRetrySubmit(false);
    setBannerError(null);
    setForm((prev) => ({ ...prev, [key]: value }));
  };

  const persistDraft = async (silent = false): Promise<boolean> => {
    setIsSavingDraft(true);
    try {
      const saved = await saveOnboardingDraft(toDraftPayload(form));
      if (saved.pan_masked) {
        setForm((prev) => ({
          ...prev,
          pan_masked_saved: saved.pan_masked ?? prev.pan_masked_saved,
        }));
      }
      if (!silent) {
        setBannerNotice("Registration draft saved securely to your account.");
      }
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.code === "ACCOUNT_ALREADY_OWNS_BUSINESS") {
        await completeOnboardingSession();
        navigate("/app", { replace: true });
        return false;
      }
      if (!silent) {
        setBannerError(
          err instanceof Error
            ? err.message
            : "Could not save onboarding draft right now.",
        );
      }
      return false;
    } finally {
      setIsSavingDraft(false);
    }
  };

  const handleNextStep = async () => {
    const errors = validateOnboardingStep(step, form);
    setStepErrors(errors);
    setBannerError(null);
    if (Object.keys(errors).length > 0) {
      return;
    }
    await persistDraft(true);
    setStep((prev) => Math.min(TOTAL_STEPS, prev + 1));
  };

  const handleBackStep = () => {
    setStepErrors({});
    setBannerError(null);
    setStep((prev) => Math.max(1, prev - 1));
  };

  const handleLogoChange = async (file: File | null) => {
    if (!file) return;
    setBannerError(null);
    setIsUploadingLogo(true);
    try {
      const uploaded = await uploadOnboardingLogo({ file });
      updateForm("logo_storage_path", uploaded.logo_storage_path);
      setBannerNotice("Business logo uploaded and validated.");
    } catch (err) {
      setBannerError(
        err instanceof Error
          ? err.message
          : "Logo upload failed. Use PNG, JPEG, or WebP <= 2 MiB.",
      );
    } finally {
      setIsUploadingLogo(false);
    }
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (isSubmitting) return;

    // Validate all steps 1..6 deterministically before submitting.
    for (let s = 1; s <= TOTAL_STEPS; s += 1) {
      const errs = validateOnboardingStep(s, form);
      if (Object.keys(errs).length > 0) {
        setStep(s);
        setStepErrors(errs);
        setBannerError(
          `Please complete required fields in Step ${s} (${STEP_TITLES[s - 1]}).`,
        );
        return;
      }
    }

    setStepErrors({});
    setBannerError(null);
    setBannerNotice(null);
    setIsSubmitting(true);

    try {
      const response = await submitOnboardingRegistration(
        toSubmitPayload(form, submitKeyRef.current),
      );
      await completeOnboardingSession(response.welcome_message);
      navigate("/app", { replace: true });
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.code === "ACCOUNT_ALREADY_OWNS_BUSINESS") {
          await completeOnboardingSession();
          navigate("/app", { replace: true });
          return;
        }
        if (err.code === "RECOVERY_REQUIRED") {
          await handleRecoverProvisioning();
          return;
        }
        setBannerError(err.message);
        if (err.status >= 500 || err.status === 0) {
          setCanRetrySubmit(true);
        }
      } else {
        setBannerError(
          "Provisioning request was interrupted or timed out. Retry safely without duplicating your business.",
        );
        setCanRetrySubmit(true);
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const stepSummaryState = findStateByCode(form.principal_address.state_code);
  const gstSummaryState = findStateByCode(form.gst_state_code);

  return (
    <div className="min-h-screen bg-canvas text-text-primary">
      <header className="border-b border-border-default bg-surface-elevated px-4 py-4 sm:px-8">
        <div className="mx-auto flex max-w-4xl flex-wrap items-center justify-between gap-3">
          <div>
            <p className="font-mono text-[11px] uppercase tracking-[0.08em] text-text-metadata">
              RELAY Business Onboarding
            </p>
            <h1 className="text-lg font-semibold text-text-primary sm:text-xl">
              Register your business workspace
            </h1>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {(sessionEmail || onboardingStatus?.verified_email) && (
              <span className="rounded-[var(--radius-badge)] border border-border-default bg-surface-1 px-2.5 py-1 font-mono text-[11px] text-text-secondary">
                {sessionEmail || onboardingStatus?.verified_email}
              </span>
            )}
            <button
              type="button"
              disabled={isSavingDraft || isSubmitting}
              onClick={() => void persistDraft(false)}
              className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-1 px-3 text-xs font-medium text-text-primary hover:bg-surface-hover disabled:opacity-60"
            >
              {isSavingDraft ? "Saving..." : "Save draft"}
            </button>
            <button
              type="button"
              onClick={requestLogout}
              className="inline-flex h-9 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 text-xs font-medium text-text-secondary hover:bg-surface-hover"
            >
              Sign out
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-4xl px-4 py-6 sm:px-8 sm:py-8">
        {/* Progress Indicator */}
        <nav aria-label="Registration steps" className="mb-6">
          <ol className="grid grid-cols-2 gap-2 sm:grid-cols-6">
            {STEP_TITLES.map((title, idx) => {
              const num = idx + 1;
              const isCurrent = num === step;
              const isCompleted = num < step;
              return (
                <li key={title}>
                  <button
                    type="button"
                    onClick={() => {
                      if (num <= step) {
                        setStepErrors({});
                        setBannerError(null);
                        setStep(num);
                      }
                    }}
                    disabled={num > step}
                    aria-current={isCurrent ? "step" : undefined}
                    className={`flex w-full items-center gap-2 rounded-[var(--radius-control)] border px-2.5 py-2 text-left text-xs transition-colors ${
                      isCurrent
                        ? "border-brand-forest bg-brand-forest/10 font-semibold text-text-primary"
                        : isCompleted
                          ? "border-border-interactive bg-surface-1 text-text-primary hover:bg-surface-hover"
                          : "border-border-default bg-surface-1/60 text-text-metadata"
                    }`}
                  >
                    <span className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-current font-mono text-[10px]">
                      {isCompleted ? "✓" : num}
                    </span>
                    <span className="truncate">{title}</span>
                  </button>
                </li>
              );
            })}
          </ol>
        </nav>

        {bannerError && (
          <div
            role="alert"
            className="mb-5 rounded-[var(--radius-control)] border border-danger/35 bg-danger/10 px-4 py-3 text-xs leading-relaxed text-danger"
          >
            <p>{bannerError}</p>
            {canRetrySubmit && (
              <div className="mt-2">
                <button
                  type="button"
                  onClick={() => void handleRecoverProvisioning()}
                  className="underline font-medium"
                >
                  Check if your workspace was already created
                </button>
              </div>
            )}
          </div>
        )}

        {bannerNotice && (
          <div
            role="status"
            className="mb-5 rounded-[var(--radius-control)] border border-success/35 bg-success/10 px-4 py-2.5 text-xs text-success"
          >
            {bannerNotice}
          </div>
        )}

        <form
          onSubmit={handleSubmit}
          noValidate
          className="rounded-[var(--radius-panel)] border border-border-default bg-surface-1 p-5 shadow-[var(--shadow-surface)] sm:p-8"
        >
          <div className="mb-5 border-b border-border-default pb-3">
            <p className="font-mono text-[11px] uppercase tracking-[0.06em] text-text-metadata">
              Step {step} of {TOTAL_STEPS} · One Account = One Business
            </p>
            <h2 className="mt-1 text-lg font-semibold text-text-primary">
              {STEP_TITLES[step - 1]}
            </h2>
          </div>

          {/* STEP 1 — OWNER INFORMATION */}
          {step === 1 && (
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div className="sm:col-span-2">
                <label htmlFor="owner-full-name" className="block text-xs font-medium">
                  Full legal name *
                </label>
                <input
                  id="owner-full-name"
                  type="text"
                  value={form.owner_full_name}
                  onChange={(e) => updateForm("owner_full_name", e.target.value)}
                  placeholder="e.g. Ananya Deshmukh"
                  className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                />
                {stepErrors.owner_full_name && (
                  <p className="mt-1 text-xs text-danger">{stepErrors.owner_full_name}</p>
                )}
              </div>

              <div className="sm:col-span-2">
                <label htmlFor="owner-email" className="block text-xs font-medium">
                  Contact email * {verifiedEmailLocked ? "(Verified)" : ""}
                </label>
                <input
                  id="owner-email"
                  type="email"
                  value={form.owner_email}
                  readOnly={verifiedEmailLocked}
                  aria-readonly={verifiedEmailLocked}
                  onChange={(e) => {
                    if (!verifiedEmailLocked) updateForm("owner_email", e.target.value);
                  }}
                  placeholder="owner@business.in"
                  className={`mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive px-3 text-sm ${
                    verifiedEmailLocked
                      ? "cursor-not-allowed bg-surface-2 text-text-secondary"
                      : "bg-surface-elevated"
                  }`}
                />
                <p className="mt-1 text-[11px] text-text-metadata">
                  {verifiedEmailLocked
                    ? "Prefilled and locked from your verified sign-in identity."
                    : "Primary contact email for business notifications and audit notices."}
                </p>
                {stepErrors.owner_email && (
                  <p className="mt-1 text-xs text-danger">{stepErrors.owner_email}</p>
                )}
              </div>

              <div>
                <label htmlFor="owner-mobile" className="block text-xs font-medium">
                  Mobile number *
                </label>
                <input
                  id="owner-mobile"
                  type="tel"
                  value={form.owner_mobile}
                  onChange={(e) => updateForm("owner_mobile", e.target.value)}
                  placeholder="+91 9876543210"
                  className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                />
                {stepErrors.owner_mobile && (
                  <p className="mt-1 text-xs text-danger">{stepErrors.owner_mobile}</p>
                )}
              </div>

              <div>
                <label htmlFor="owner-designation" className="block text-xs font-medium">
                  Designation / relationship *
                </label>
                <input
                  id="owner-designation"
                  type="text"
                  value={form.owner_designation}
                  onChange={(e) => updateForm("owner_designation", e.target.value)}
                  placeholder="Proprietor / Founder / Director"
                  className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                />
                {stepErrors.owner_designation && (
                  <p className="mt-1 text-xs text-danger">
                    {stepErrors.owner_designation}
                  </p>
                )}
              </div>

              <div className="sm:col-span-2">
                <label htmlFor="owner-alt-contact" className="block text-xs font-medium">
                  Alternate contact number (optional)
                </label>
                <input
                  id="owner-alt-contact"
                  type="tel"
                  value={form.owner_alt_contact}
                  onChange={(e) => updateForm("owner_alt_contact", e.target.value)}
                  placeholder="Optional secondary 10-digit mobile"
                  className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-default bg-surface-elevated px-3 text-sm"
                />
                {stepErrors.owner_alt_contact && (
                  <p className="mt-1 text-xs text-danger">
                    {stepErrors.owner_alt_contact}
                  </p>
                )}
              </div>
            </div>
          )}

          {/* STEP 2 — BUSINESS IDENTITY */}
          {step === 2 && (
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div className="sm:col-span-2">
                <label
                  htmlFor="business-display-name"
                  className="block text-xs font-medium"
                >
                  Shop / business display name *
                </label>
                <input
                  id="business-display-name"
                  type="text"
                  value={form.business_display_name}
                  onChange={(e) => updateForm("business_display_name", e.target.value)}
                  placeholder="e.g. Kaveri Electronics & Spares"
                  className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                />
                {stepErrors.business_display_name && (
                  <p className="mt-1 text-xs text-danger">
                    {stepErrors.business_display_name}
                  </p>
                )}
              </div>

              <div>
                <label
                  htmlFor="business-constitution"
                  className="block text-xs font-medium"
                >
                  Business constitution / legal structure *
                </label>
                <select
                  id="business-constitution"
                  value={form.business_constitution}
                  onChange={(e) =>
                    updateForm(
                      "business_constitution",
                      e.target.value as OnboardingFormState["business_constitution"],
                    )
                  }
                  className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                >
                  {BUSINESS_CONSTITUTION_LABELS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label
                  htmlFor="legal-business-name"
                  className="block text-xs font-medium"
                >
                  Legal business name{" "}
                  {form.business_constitution === "sole_proprietorship"
                    ? "(optional for proprietorship)"
                    : "*"}
                </label>
                <input
                  id="legal-business-name"
                  type="text"
                  value={form.legal_business_name}
                  onChange={(e) => updateForm("legal_business_name", e.target.value)}
                  placeholder="Registered entity name if applicable"
                  className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                />
                {stepErrors.legal_business_name && (
                  <p className="mt-1 text-xs text-danger">
                    {stepErrors.legal_business_name}
                  </p>
                )}
              </div>

              <div>
                <label htmlFor="business-type" className="block text-xs font-medium">
                  Business type *
                </label>
                <select
                  id="business-type"
                  value={form.business_type}
                  onChange={(e) =>
                    updateForm(
                      "business_type",
                      e.target.value as OnboardingFormState["business_type"],
                    )
                  }
                  className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                >
                  {BUSINESS_TYPE_LABELS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label htmlFor="industry-category" className="block text-xs font-medium">
                  Industry / category *
                </label>
                <input
                  id="industry-category"
                  type="text"
                  value={form.industry_category}
                  onChange={(e) => updateForm("industry_category", e.target.value)}
                  placeholder="e.g. Consumer Electronics, Textiles, IT Consulting"
                  className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                />
                {stepErrors.industry_category && (
                  <p className="mt-1 text-xs text-danger">
                    {stepErrors.industry_category}
                  </p>
                )}
              </div>

              <div className="sm:col-span-2">
                <label
                  htmlFor="business-description"
                  className="block text-xs font-medium"
                >
                  Business description (optional)
                </label>
                <textarea
                  id="business-description"
                  rows={2}
                  value={form.business_description}
                  onChange={(e) => updateForm("business_description", e.target.value)}
                  placeholder="Brief summary of goods sold or services provided"
                  className="mt-1.5 w-full rounded-[var(--radius-control)] border border-border-default bg-surface-elevated px-3 py-2 text-sm"
                />
              </div>

              <div className="sm:col-span-2">
                <label htmlFor="business-logo" className="block text-xs font-medium">
                  Business logo (optional · PNG, JPEG, or WebP max 2 MiB)
                </label>
                <div className="mt-1.5 flex flex-wrap items-center gap-3">
                  <input
                    id="business-logo"
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    disabled={isUploadingLogo}
                    onChange={(e) => void handleLogoChange(e.target.files?.[0] ?? null)}
                    className="text-xs"
                  />
                  {form.logo_storage_path && (
                    <span className="font-mono text-[11px] text-success">
                      Logo ready ({form.logo_storage_path.split("/").pop()})
                    </span>
                  )}
                </div>
              </div>
            </div>
          )}

          {/* STEP 3 — GST & TAX DETAILS */}
          {step === 3 && (
            <div className="space-y-4">
              <div>
                <p className="text-xs font-medium">Is this business GST-registered?</p>
                <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
                  <label className="flex cursor-pointer items-center gap-2 rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3.5 py-2.5 text-xs">
                    <input
                      type="radio"
                      name="gst-registered"
                      checked={form.gst_registered === true}
                      onChange={() => {
                        updateForm("gst_registered", true);
                        if (form.filing_frequency === "none") {
                          updateForm("filing_frequency", "monthly");
                        }
                      }}
                    />
                    <span>Yes, we hold an active GSTIN</span>
                  </label>
                  <label className="flex cursor-pointer items-center gap-2 rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3.5 py-2.5 text-xs">
                    <input
                      type="radio"
                      name="gst-registered"
                      checked={form.gst_registered === false}
                      onChange={() => {
                        setForm((prev) => ({
                          ...prev,
                          gst_registered: false,
                          gstin: "",
                          composition_scheme: false,
                          filing_frequency: "none",
                        }));
                      }}
                    />
                    <span>No, unregistered / Non-GST business</span>
                  </label>
                </div>
              </div>

              {form.gst_registered ? (
                <div className="grid grid-cols-1 gap-4 rounded-[var(--radius-control)] border border-border-default bg-surface-2/50 p-4 sm:grid-cols-2">
                  <div>
                    <label htmlFor="gstin-input" className="block text-xs font-medium">
                      GSTIN (15 characters) *
                    </label>
                    <input
                      id="gstin-input"
                      type="text"
                      maxLength={15}
                      value={form.gstin}
                      onChange={(e) => {
                        const val = e.target.value.toUpperCase();
                        const check = validateIndianGstinFormat(val);
                        setForm((prev) => ({
                          ...prev,
                          gstin: val,
                          gst_state_code: check.stateCode ?? prev.gst_state_code,
                        }));
                      }}
                      placeholder="29AABCS1429B1Z5"
                      className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 font-mono text-sm uppercase"
                    />
                    {gstCheck && gstCheck.valid && (
                      <p className="mt-1 text-[11px] text-success">
                        Format &amp; Mod-36 checksum valid (not an official GSTN portal
                        check).
                      </p>
                    )}
                    {stepErrors.gstin && (
                      <p className="mt-1 text-xs text-danger">{stepErrors.gstin}</p>
                    )}
                  </div>

                  <div>
                    <label htmlFor="gst-state-code" className="block text-xs font-medium">
                      GST registration state *
                    </label>
                    <select
                      id="gst-state-code"
                      value={form.gst_state_code}
                      onChange={(e) => updateForm("gst_state_code", e.target.value)}
                      className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                    >
                      {INDIAN_STATES_AND_UTS.map((s) => (
                        <option key={s.code} value={s.code}>
                          {s.code} — {s.name}
                        </option>
                      ))}
                    </select>
                    {stepErrors.gst_state_code && (
                      <p className="mt-1 text-xs text-danger">
                        {stepErrors.gst_state_code}
                      </p>
                    )}
                  </div>

                  <label className="flex items-center gap-2 text-xs sm:col-span-2">
                    <input
                      type="checkbox"
                      checked={form.composition_scheme}
                      onChange={(e) => {
                        const checked = e.target.checked;
                        setForm((prev) => ({
                          ...prev,
                          composition_scheme: checked,
                          filing_frequency: checked ? "composition" : "monthly",
                        }));
                      }}
                    />
                    <span>Registered under GST Composition Scheme (Section 10)</span>
                  </label>
                </div>
              ) : (
                <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-2/60 p-3.5 text-xs text-text-secondary">
                  Non-GST businesses are fully supported in RELAY. No GSTIN is required,
                  and state tax Jurisdiction will use your principal business address
                  state.
                </div>
              )}

              <div>
                <label htmlFor="business-pan" className="block text-xs font-medium">
                  PAN (optional — only when needed for TDS/statutory filings)
                </label>
                <input
                  id="business-pan"
                  type="text"
                  maxLength={10}
                  value={form.pan}
                  onChange={(e) => updateForm("pan", e.target.value.toUpperCase())}
                  placeholder={
                    form.pan_masked_saved
                      ? `Saved on draft (${form.pan_masked_saved}) — re-enter only to change`
                      : "Optional 10-character PAN (e.g. AABCS1429B)"
                  }
                  className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-default bg-surface-elevated px-3 font-mono text-sm uppercase"
                />
                <p className="mt-1 text-[11px] text-text-metadata">
                  Used solely for statutory taxpayer identification. Stored as masked
                  &amp; hashed identifiers; never displayed in plain text.
                </p>
                {stepErrors.pan && (
                  <p className="mt-1 text-xs text-danger">{stepErrors.pan}</p>
                )}
              </div>
            </div>
          )}

          {/* STEP 4 — BUSINESS ADDRESS */}
          {step === 4 && (
            <div className="space-y-5">
              <div>
                <h3 className="text-xs font-semibold uppercase tracking-[0.06em] text-text-secondary">
                  Principal place of business
                </h3>
                <div className="mt-3 grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <div className="sm:col-span-2">
                    <label
                      htmlFor="principal-line1"
                      className="block text-xs font-medium"
                    >
                      Address line 1 *
                    </label>
                    <input
                      id="principal-line1"
                      type="text"
                      value={form.principal_address.line1}
                      onChange={(e) =>
                        updateForm("principal_address", {
                          ...form.principal_address,
                          line1: e.target.value,
                        })
                      }
                      placeholder="Shop / Building number and street"
                      className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                    />
                    {stepErrors.principal_line1 && (
                      <p className="mt-1 text-xs text-danger">
                        {stepErrors.principal_line1}
                      </p>
                    )}
                  </div>

                  <div className="sm:col-span-2">
                    <label
                      htmlFor="principal-line2"
                      className="block text-xs font-medium"
                    >
                      Address line 2 (optional)
                    </label>
                    <input
                      id="principal-line2"
                      type="text"
                      value={form.principal_address.line2}
                      onChange={(e) =>
                        updateForm("principal_address", {
                          ...form.principal_address,
                          line2: e.target.value,
                        })
                      }
                      placeholder="Area, landmark, or industrial estate"
                      className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-default bg-surface-elevated px-3 text-sm"
                    />
                  </div>

                  <div>
                    <label htmlFor="principal-city" className="block text-xs font-medium">
                      City / town *
                    </label>
                    <input
                      id="principal-city"
                      type="text"
                      value={form.principal_address.city}
                      onChange={(e) =>
                        updateForm("principal_address", {
                          ...form.principal_address,
                          city: e.target.value,
                        })
                      }
                      className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                    />
                    {stepErrors.principal_city && (
                      <p className="mt-1 text-xs text-danger">
                        {stepErrors.principal_city}
                      </p>
                    )}
                  </div>

                  <div>
                    <label
                      htmlFor="principal-state"
                      className="block text-xs font-medium"
                    >
                      State / UT *
                    </label>
                    <select
                      id="principal-state"
                      value={form.principal_address.state_code}
                      onChange={(e) => {
                        const found = findStateByCode(e.target.value);
                        updateForm("principal_address", {
                          ...form.principal_address,
                          state_code: e.target.value,
                          state: found?.name ?? "",
                        });
                      }}
                      className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                    >
                      {INDIAN_STATES_AND_UTS.map((s) => (
                        <option key={s.code} value={s.code}>
                          {s.name} ({s.code})
                        </option>
                      ))}
                    </select>
                  </div>

                  <div>
                    <label htmlFor="principal-pin" className="block text-xs font-medium">
                      PIN code *
                    </label>
                    <input
                      id="principal-pin"
                      type="text"
                      maxLength={6}
                      inputMode="numeric"
                      value={form.principal_address.pin_code}
                      onChange={(e) =>
                        updateForm("principal_address", {
                          ...form.principal_address,
                          pin_code: e.target.value,
                        })
                      }
                      placeholder="560001"
                      className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 font-mono text-sm"
                    />
                    {stepErrors.principal_pin_code && (
                      <p className="mt-1 text-xs text-danger">
                        {stepErrors.principal_pin_code}
                      </p>
                    )}
                  </div>

                  <div>
                    <label
                      htmlFor="principal-country"
                      className="block text-xs font-medium"
                    >
                      Country
                    </label>
                    <input
                      id="principal-country"
                      type="text"
                      readOnly
                      value="India (IN)"
                      className="mt-1.5 h-10 w-full cursor-not-allowed rounded-[var(--radius-control)] border border-border-default bg-surface-2 px-3 text-sm text-text-secondary"
                    />
                  </div>
                </div>
              </div>

              <label className="flex items-center gap-2 text-xs font-medium">
                <input
                  type="checkbox"
                  checked={form.billing_same_as_principal}
                  onChange={(e) =>
                    updateForm("billing_same_as_principal", e.target.checked)
                  }
                />
                <span>Billing address is the same as principal place of business</span>
              </label>

              {!form.billing_same_as_principal && (
                <div className="grid grid-cols-1 gap-4 rounded-[var(--radius-control)] border border-border-default bg-surface-2/50 p-4 sm:grid-cols-2">
                  <div className="sm:col-span-2">
                    <label htmlFor="billing-line1" className="block text-xs font-medium">
                      Billing address line 1 *
                    </label>
                    <input
                      id="billing-line1"
                      type="text"
                      value={form.billing_address.line1}
                      onChange={(e) =>
                        updateForm("billing_address", {
                          ...form.billing_address,
                          line1: e.target.value,
                        })
                      }
                      className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                    />
                    {stepErrors.billing_line1 && (
                      <p className="mt-1 text-xs text-danger">
                        {stepErrors.billing_line1}
                      </p>
                    )}
                  </div>

                  <div>
                    <label htmlFor="billing-city" className="block text-xs font-medium">
                      Billing city *
                    </label>
                    <input
                      id="billing-city"
                      type="text"
                      value={form.billing_address.city}
                      onChange={(e) =>
                        updateForm("billing_address", {
                          ...form.billing_address,
                          city: e.target.value,
                        })
                      }
                      className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                    />
                    {stepErrors.billing_city && (
                      <p className="mt-1 text-xs text-danger">
                        {stepErrors.billing_city}
                      </p>
                    )}
                  </div>

                  <div>
                    <label htmlFor="billing-state" className="block text-xs font-medium">
                      Billing state / UT *
                    </label>
                    <select
                      id="billing-state"
                      value={form.billing_address.state_code}
                      onChange={(e) => {
                        const found = findStateByCode(e.target.value);
                        updateForm("billing_address", {
                          ...form.billing_address,
                          state_code: e.target.value,
                          state: found?.name ?? "",
                        });
                      }}
                      className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm"
                    >
                      {INDIAN_STATES_AND_UTS.map((s) => (
                        <option key={s.code} value={s.code}>
                          {s.name} ({s.code})
                        </option>
                      ))}
                    </select>
                  </div>

                  <div>
                    <label htmlFor="billing-pin" className="block text-xs font-medium">
                      Billing PIN code *
                    </label>
                    <input
                      id="billing-pin"
                      type="text"
                      maxLength={6}
                      inputMode="numeric"
                      value={form.billing_address.pin_code}
                      onChange={(e) =>
                        updateForm("billing_address", {
                          ...form.billing_address,
                          pin_code: e.target.value,
                        })
                      }
                      className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 font-mono text-sm"
                    />
                    {stepErrors.billing_pin_code && (
                      <p className="mt-1 text-xs text-danger">
                        {stepErrors.billing_pin_code}
                      </p>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* STEP 5 — BOOKKEEPING SETUP */}
          {step === 5 && (
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <div>
                  <label htmlFor="financial-year" className="block text-xs font-medium">
                    Financial year (Apr–Mar) *
                  </label>
                  <input
                    id="financial-year"
                    type="text"
                    value={form.financial_year}
                    onChange={(e) => updateForm("financial_year", e.target.value)}
                    placeholder="2026-27"
                    className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 font-mono text-sm"
                  />
                  {stepErrors.financial_year && (
                    <p className="mt-1 text-xs text-danger">
                      {stepErrors.financial_year}
                    </p>
                  )}
                </div>

                <div>
                  <label htmlFor="base-currency" className="block text-xs font-medium">
                    Base accounting currency
                  </label>
                  <input
                    id="base-currency"
                    type="text"
                    readOnly
                    value="INR"
                    className="mt-1.5 h-10 w-full cursor-not-allowed rounded-[var(--radius-control)] border border-border-default bg-surface-2 px-3 font-mono text-sm text-text-secondary"
                  />
                </div>
              </div>

              <div>
                <p className="text-xs font-medium">Accounting basis *</p>
                <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
                  {ACCOUNTING_BASIS_OPTIONS.map((opt) => (
                    <label
                      key={opt.value}
                      className="flex cursor-pointer flex-col gap-1 rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated p-3 text-xs"
                    >
                      <span className="flex items-center gap-2 font-medium">
                        <input
                          type="radio"
                          name="accounting-basis"
                          checked={form.accounting_basis === opt.value}
                          onChange={() => updateForm("accounting_basis", opt.value)}
                        />
                        {opt.label}
                      </span>
                      <span className="text-[11px] text-text-secondary">
                        {opt.description}
                      </span>
                    </label>
                  ))}
                </div>
              </div>

              <div>
                <label htmlFor="filing-frequency" className="block text-xs font-medium">
                  GST filing frequency
                </label>
                <select
                  id="filing-frequency"
                  disabled={!form.gst_registered}
                  value={form.filing_frequency}
                  onChange={(e) =>
                    updateForm(
                      "filing_frequency",
                      e.target.value as OnboardingFormState["filing_frequency"],
                    )
                  }
                  className="mt-1.5 h-10 w-full rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-3 text-sm disabled:cursor-not-allowed disabled:bg-surface-2"
                >
                  {FILING_FREQUENCY_OPTIONS.filter((opt) =>
                    form.gst_registered ? opt.value !== "none" : opt.value === "none",
                  ).map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
                {stepErrors.filing_frequency && (
                  <p className="mt-1 text-xs text-danger">
                    {stepErrors.filing_frequency}
                  </p>
                )}
              </div>

              <p className="rounded-[var(--radius-control)] border border-border-default bg-surface-2/60 p-3 text-xs text-text-secondary">
                Bank accounts and monthly statements are connected separately after
                onboarding inside the Bookkeeping workspace. Do not enter banking
                credentials here.
              </p>
            </div>
          )}

          {/* STEP 6 — REVIEW & CONSENT */}
          {step === 6 && (
            <div className="space-y-5">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <section className="rounded-[var(--radius-control)] border border-border-default bg-surface-2/45 p-3.5 text-xs">
                  <div className="flex items-center justify-between">
                    <h3 className="font-semibold">Owner details</h3>
                    <button
                      type="button"
                      onClick={() => setStep(1)}
                      className="text-text-link underline"
                    >
                      Edit
                    </button>
                  </div>
                  <dl className="mt-2 space-y-1 text-text-secondary">
                    <div>Name: {form.owner_full_name}</div>
                    <div>Email: {form.owner_email}</div>
                    <div>Mobile: {form.owner_mobile}</div>
                    <div>Role: {form.owner_designation}</div>
                  </dl>
                </section>

                <section className="rounded-[var(--radius-control)] border border-border-default bg-surface-2/45 p-3.5 text-xs">
                  <div className="flex items-center justify-between">
                    <h3 className="font-semibold">Business identity</h3>
                    <button
                      type="button"
                      onClick={() => setStep(2)}
                      className="text-text-link underline"
                    >
                      Edit
                    </button>
                  </div>
                  <dl className="mt-2 space-y-1 text-text-secondary">
                    <div>Business: {form.business_display_name}</div>
                    <div>
                      Structure:{" "}
                      {BUSINESS_CONSTITUTION_LABELS.find(
                        (c) => c.value === form.business_constitution,
                      )?.label ?? form.business_constitution}
                    </div>
                    <div>Industry: {form.industry_category}</div>
                  </dl>
                </section>

                <section className="rounded-[var(--radius-control)] border border-border-default bg-surface-2/45 p-3.5 text-xs">
                  <div className="flex items-center justify-between">
                    <h3 className="font-semibold">GST &amp; Tax</h3>
                    <button
                      type="button"
                      onClick={() => setStep(3)}
                      className="text-text-link underline"
                    >
                      Edit
                    </button>
                  </div>
                  <dl className="mt-2 space-y-1 text-text-secondary">
                    <div>
                      GST status:{" "}
                      {form.gst_registered
                        ? `Registered (${form.gstin})`
                        : "Unregistered (Non-GST)"}
                    </div>
                    {form.gst_registered && (
                      <div>
                        State: {gstSummaryState?.name ?? form.gst_state_code} (
                        {form.gst_state_code})
                      </div>
                    )}
                    <div>
                      PAN:{" "}
                      {form.pan.trim()
                        ? `${form.pan.trim().slice(0, 2)}******${form.pan.trim().slice(-2)}`
                        : (form.pan_masked_saved ?? "Not provided")}
                    </div>
                  </dl>
                </section>

                <section className="rounded-[var(--radius-control)] border border-border-default bg-surface-2/45 p-3.5 text-xs">
                  <div className="flex items-center justify-between">
                    <h3 className="font-semibold">Address &amp; Bookkeeping</h3>
                    <button
                      type="button"
                      onClick={() => setStep(4)}
                      className="text-text-link underline"
                    >
                      Edit
                    </button>
                  </div>
                  <dl className="mt-2 space-y-1 text-text-secondary">
                    <div>
                      {form.principal_address.line1}, {form.principal_address.city},{" "}
                      {stepSummaryState?.name ?? form.principal_address.state_code} -{" "}
                      {form.principal_address.pin_code}
                    </div>
                    <div>
                      FY {form.financial_year} · {form.accounting_basis} ·{" "}
                      {form.base_currency} · {form.filing_frequency}
                    </div>
                  </dl>
                </section>
              </div>

              <div className="space-y-2.5 rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated p-4 text-xs">
                <label className="flex items-start gap-2.5">
                  <input
                    type="checkbox"
                    checked={form.accuracy_confirmed}
                    onChange={(e) => updateForm("accuracy_confirmed", e.target.checked)}
                    className="mt-0.5"
                  />
                  <span>
                    I confirm the business and tax details above are accurate and belong
                    to my business entity (one RELAY account creates one business
                    workspace).
                  </span>
                </label>
                {stepErrors.accuracy_confirmed && (
                  <p className="text-xs text-danger">{stepErrors.accuracy_confirmed}</p>
                )}

                <label className="flex items-start gap-2.5">
                  <input
                    type="checkbox"
                    checked={form.terms_accepted}
                    onChange={(e) => updateForm("terms_accepted", e.target.checked)}
                    className="mt-0.5"
                  />
                  <span>
                    I accept the RELAY Business Terms of Service ({form.consent_version}).
                  </span>
                </label>
                {stepErrors.terms_accepted && (
                  <p className="text-xs text-danger">{stepErrors.terms_accepted}</p>
                )}

                <label className="flex items-start gap-2.5">
                  <input
                    type="checkbox"
                    checked={form.privacy_acknowledged}
                    onChange={(e) => updateForm("privacy_acknowledged", e.target.checked)}
                    className="mt-0.5"
                  />
                  <span>
                    I acknowledge the RELAY Privacy Policy governing accounting and
                    statutory records.
                  </span>
                </label>
                {stepErrors.privacy_acknowledged && (
                  <p className="text-xs text-danger">{stepErrors.privacy_acknowledged}</p>
                )}
              </div>
            </div>
          )}

          {/* Footer Navigation Controls */}
          <div className="mt-6 flex flex-wrap items-center justify-between gap-3 border-t border-border-default pt-4">
            <button
              type="button"
              onClick={handleBackStep}
              disabled={step === 1 || isSubmitting}
              className="inline-flex h-10 items-center rounded-[var(--radius-control)] border border-border-interactive bg-surface-elevated px-4 text-xs font-medium text-text-primary hover:bg-surface-hover disabled:opacity-45"
            >
              Back
            </button>

            {step < TOTAL_STEPS ? (
              <button
                type="button"
                disabled={isSavingDraft || isUploadingLogo}
                onClick={() => void handleNextStep()}
                className="inline-flex h-10 items-center rounded-[var(--radius-control)] border border-brand-forest bg-brand-forest px-5 text-xs font-medium text-on-deep hover:opacity-95 disabled:opacity-60"
              >
                Continue →
              </button>
            ) : (
              <button
                type="submit"
                disabled={isSubmitting}
                aria-busy={isSubmitting}
                className="inline-flex h-10 items-center rounded-[var(--radius-control)] border border-brand-forest bg-brand-forest px-5 text-xs font-medium text-on-deep hover:opacity-95 disabled:opacity-60"
              >
                {isSubmitting
                  ? "Creating your workspace..."
                  : "Create Business Workspace"}
              </button>
            )}
          </div>
        </form>
      </main>
    </div>
  );
}
