import { motion } from "framer-motion";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router";
import { useAuthRole } from "../app/roleContext";
import { SilkHeroCanvas } from "../components/SilkHeroCanvas";
import {
  ARCHITECTURAL_EASE,
  useOptionalMotionPreference,
} from "../context/MotionPreferenceContext";
import { extractOAuthCallbackError } from "../services/supabaseAuth";
import { LANDING_MOTION } from "../styles/landingTokens";
import {
  hasVerifiedSession,
  isAuthServiceConfigured,
  requestGoogleSignIn,
  requestPasswordReset,
  requestResendVerificationEmail,
  requestWorkspaceSignIn,
  requestWorkspaceSignUp,
  validateLoginCredentials,
  type LoginValidationErrors,
} from "../utils/authSession";
import {
  isValidInviteFlowId,
  peekTabInviteFlowId,
  saveTabInviteFlowId,
} from "../utils/invitationReturn";

function sanitizePostLoginDestination(rawFrom: unknown): string {
  if (typeof rawFrom !== "string") return "/app";
  const trimmed = rawFrom.trim();
  if (
    !trimmed.startsWith("/") ||
    trimmed.startsWith("//") ||
    trimmed.startsWith("/\\") ||
    trimmed.includes("\\") ||
    trimmed.startsWith("/login") ||
    [...trimmed].some((ch) => {
      const code = ch.charCodeAt(0);
      return code <= 0x1f || code === 0x7f;
    })
  ) {
    return "/app";
  }
  try {
    const parsed = new URL(trimmed, "https://relay.invalid");
    if (parsed.origin !== "https://relay.invalid") {
      return "/app";
    }
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return "/app";
  }
}

interface FormAlertState {
  kind: "auth_unavailable" | "error" | "success";
  message: string;
}

/**
 * Public RELAY Authentication Surface (`/login`) — Landing Page Redesign V1.0.
 *
 * Visually continues the public landing surface (`#F5F2EA` Warm Ivory, restrained
 * `SilkHeroCanvas` backdrop, Newsreader + IBM Plex Sans/Mono, Deep Forest action)
 * while maintaining strict honesty until Supabase Auth and backend JWT validation
 * are connected in `frontend/src/services/`.
 */
export function LoginPage() {
  const navigate = useNavigate();
  const location = useLocation();
  const {
    authStatus,
    authError,
    isSupabaseConfigured,
    sessionEmail,
    refreshAuthMe,
    requestLogout,
  } = useAuthRole();
  const motionPreference = useOptionalMotionPreference();
  const reducedMotion = motionPreference?.reducedMotion ?? false;
  const timeline = LANDING_MOTION.loginEntranceSec;
  const authConfigured = isAuthServiceConfigured();
  const locationState = location.state as {
    from?: unknown;
    inviteFlowId?: unknown;
  } | null;
  const inviteFlowId = isValidInviteFlowId(locationState?.inviteFlowId)
    ? locationState.inviteFlowId.trim()
    : peekTabInviteFlowId();
  const redirectDestination = sanitizePostLoginDestination(locationState?.from);

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fullName, setFullName] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [acceptedTerms, setAcceptedTerms] = useState(false);
  const [pendingVerificationEmail, setPendingVerificationEmail] = useState<string | null>(
    null,
  );
  const [authIntent, setAuthIntent] = useState<"signin" | "signup">("signin");
  const [showPassword, setShowPassword] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isResending, setIsResending] = useState(false);
  const [isResettingPassword, setIsResettingPassword] = useState(false);
  const [isOAuthSubmitting, setIsOAuthSubmitting] = useState(false);
  const [errors, setErrors] = useState<LoginValidationErrors>({});
  const [formAlert, setFormAlert] = useState<FormAlertState | null>(() => {
    const oauthErr = extractOAuthCallbackError(location.search, location.hash);
    if (oauthErr) {
      return { kind: "error", message: oauthErr };
    }
    if (authStatus === "unauthenticated" && authError) {
      return { kind: "error", message: authError };
    }
    return null;
  });

  const emailInputRef = useRef<HTMLInputElement>(null);
  const passwordInputRef = useRef<HTMLInputElement>(null);
  const isMountedRef = useRef(true);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (!isSupabaseConfigured) return;
    if (authStatus === "onboarding_required") {
      navigate("/onboarding", { replace: true });
      return;
    }
    if (
      authStatus === "authenticated" ||
      authStatus === "missing_profile" ||
      authStatus === "inactive_account" ||
      authStatus === "no_organization_access"
    ) {
      if (inviteFlowId) {
        saveTabInviteFlowId(inviteFlowId);
        navigate("/invitations/accept", {
          replace: true,
          state: { inviteFlowId },
        });
        return;
      }
      navigate(redirectDestination, { replace: true });
    }
  }, [authStatus, inviteFlowId, isSupabaseConfigured, navigate, redirectDestination]);

  const handleGoogleSignIn = async () => {
    if (isSubmitting || isOAuthSubmitting) return;
    setErrors({});
    setFormAlert(null);
    setIsOAuthSubmitting(true);
    if (inviteFlowId) {
      saveTabInviteFlowId(inviteFlowId);
    }

    try {
      const outcome = await requestGoogleSignIn(
        inviteFlowId ? { inviteFlowId } : undefined,
      );
      if (!isMountedRef.current) return;
      if (!outcome.ok) {
        setFormAlert({
          kind: outcome.kind === "auth_unavailable" ? "auth_unavailable" : "error",
          message: outcome.message,
        });
      }
    } catch {
      if (!isMountedRef.current) return;
      setFormAlert({
        kind: "error",
        message: "Unable to initiate Google sign-in right now. Please try again.",
      });
    } finally {
      if (isMountedRef.current) {
        setIsOAuthSubmitting(false);
      }
    }
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (isSubmitting) return;
    if (isOAuthSubmitting) return;

    const validationErrors = validateLoginCredentials({ email, password });
    if (authIntent === "signup") {
      if (fullName.trim().length < 2) {
        validationErrors.fullName = "Full name is required (at least 2 characters).";
      }
      if (password.length < 8) {
        validationErrors.password =
          validationErrors.password ?? "Password must be at least 8 characters.";
      }
      if (confirmPassword !== password) {
        validationErrors.confirmPassword = "Passwords do not match.";
      }
      if (!acceptedTerms) {
        validationErrors.acceptedTerms =
          "Accept the Terms of Service and Privacy Policy to continue.";
      }
    }
    if (
      validationErrors.email ||
      validationErrors.password ||
      validationErrors.fullName ||
      validationErrors.confirmPassword ||
      validationErrors.acceptedTerms
    ) {
      setErrors(validationErrors);
      setFormAlert(null);
      if (validationErrors.email) {
        emailInputRef.current?.focus();
      } else if (validationErrors.password) {
        passwordInputRef.current?.focus();
      }
      return;
    }

    setErrors({});
    setFormAlert(null);
    setIsSubmitting(true);
    if (inviteFlowId) {
      saveTabInviteFlowId(inviteFlowId);
    }

    try {
      const result =
        authIntent === "signup"
          ? await requestWorkspaceSignUp({
              email,
              password,
              fullName,
              inviteFlowId,
            })
          : await requestWorkspaceSignIn({ email, password });
      if (!isMountedRef.current) return;

      if (result.status === "authenticated" && hasVerifiedSession()) {
        setPendingVerificationEmail(null);
        const nextStatus = await refreshAuthMe();
        if (nextStatus === "onboarding_required") {
          navigate("/onboarding", { replace: true });
          return;
        }
        if (inviteFlowId) {
          saveTabInviteFlowId(inviteFlowId);
          navigate("/invitations/accept", {
            replace: true,
            state: { inviteFlowId },
          });
          return;
        }
        navigate(redirectDestination, { replace: true });
        return;
      }

      if (result.status === "verification_required") {
        setPendingVerificationEmail(email.trim());
        setFormAlert({
          kind: "success",
          message: result.message,
        });
        setAuthIntent("signin");
        return;
      }

      if (result.status === "auth_unavailable") {
        setFormAlert({
          kind: "auth_unavailable",
          message: result.message,
        });
        return;
      }

      setFormAlert({
        kind: "error",
        message:
          result.status === "error"
            ? result.message
            : "Unable to complete sign-in right now. Please try again.",
      });
    } catch {
      if (!isMountedRef.current) return;
      setFormAlert({
        kind: "error",
        message: "Unable to reach the authentication service. Please try again.",
      });
    } finally {
      if (isMountedRef.current) {
        setIsSubmitting(false);
      }
    }
  };

  return (
    <main
      data-relay-surface="landing"
      className="relay-landing relative isolate flex min-h-dvh w-full flex-col overflow-x-hidden"
    >
      {/* 0.12s: Quiet V4 silk network backdrop over Warm Ivory foundation */}
      <motion.div
        aria-hidden="true"
        className="absolute inset-0 z-0"
        initial={reducedMotion ? false : { opacity: 0 }}
        animate={{ opacity: 1 }}
        transition={
          reducedMotion
            ? { duration: 0 }
            : {
                duration: timeline.silkDuration,
                delay: timeline.silkDelay,
                ease: ARCHITECTURAL_EASE,
              }
        }
      >
        <SilkHeroCanvas className="h-full w-full" interactive variant="backdrop" />
      </motion.div>

      {/* Foreground composition stacked reliably above canvas */}
      <div className="pointer-events-none relative z-10 mx-auto flex min-h-dvh w-full max-w-[var(--rl-max-w-wide)] flex-col justify-between px-[var(--rl-gutter-x)] pb-8 sm:pb-10">
        {/* Top Bar: RELAY brand -> `/` and subtle secondary link back to `/` */}
        <header className="flex h-[var(--rl-nav-height-mobile)] shrink-0 items-center justify-between md:h-[var(--rl-nav-height)]">
          <motion.div
            initial={reducedMotion ? false : { opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            transition={
              reducedMotion
                ? { duration: 0 }
                : {
                    duration: timeline.brandDuration,
                    delay: timeline.brandDelay,
                    ease: ARCHITECTURAL_EASE,
                  }
            }
            className="pointer-events-auto"
          >
            <Link
              to="/"
              aria-label="RELAY Home — Return to landing page"
              className="rl-focus-ring inline-flex items-center gap-2.5 rounded-[var(--rl-radius-sm)] py-1 text-[var(--rl-color-text-primary)] no-underline"
            >
              <svg
                aria-hidden="true"
                className="h-4 w-4 shrink-0"
                viewBox="0 0 20 20"
                fill="none"
                xmlns="http://www.w3.org/2000/svg"
              >
                <rect
                  x="2"
                  y="2"
                  width="7"
                  height="7"
                  rx="1"
                  fill="var(--rl-color-accent-sage-deep)"
                />
                <rect
                  x="11"
                  y="2"
                  width="7"
                  height="7"
                  rx="1"
                  fill="var(--rl-color-accent-sage)"
                  fillOpacity="0.6"
                />
                <rect
                  x="2"
                  y="11"
                  width="7"
                  height="7"
                  rx="1"
                  fill="var(--rl-color-accent-sage)"
                  fillOpacity="0.6"
                />
                <rect
                  x="11"
                  y="11"
                  width="7"
                  height="7"
                  rx="1"
                  fill="var(--rl-color-text-primary)"
                />
              </svg>
              <span className="rl-type-wordmark">RELAY</span>
            </Link>
          </motion.div>

          <motion.nav
            aria-label="Public navigation"
            initial={reducedMotion ? false : { opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            transition={
              reducedMotion
                ? { duration: 0 }
                : {
                    duration: timeline.brandDuration,
                    delay: timeline.brandDelay + 0.08,
                    ease: ARCHITECTURAL_EASE,
                  }
            }
            className="pointer-events-auto"
          >
            <Link to="/" className="rl-nav-pill rl-nav-pill--back">
              <svg
                aria-hidden="true"
                className="rl-nav-pill__arrow"
                viewBox="0 0 14 14"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
              >
                <path d="M11.5 7H3" />
                <path d="M6.5 3.75L3 7l3.5 3.25" />
              </svg>
              <span>Back to overview</span>
            </Link>
          </motion.nav>
        </header>

        {/* Centered Editorial Sign-In Composition */}
        <section
          aria-labelledby="login-heading"
          className="my-auto flex w-full flex-col items-center py-6 sm:py-10"
        >
          <div className="w-full max-w-[var(--rl-max-w-form)]">
            {/* Editorial Intro Directly Over Warm Ivory */}
            <div className="mb-6 text-left">
              <motion.p
                initial={reducedMotion ? false : { opacity: 0, y: 6 }}
                animate={{ opacity: 1, y: 0 }}
                transition={
                  reducedMotion
                    ? { duration: 0 }
                    : {
                        duration: timeline.brandDuration,
                        delay: timeline.brandDelay + 0.06,
                        ease: ARCHITECTURAL_EASE,
                      }
                }
                className="rl-type-eyebrow mb-2"
              >
                RELAY Business Portal
              </motion.p>

              <h1
                id="login-heading"
                className="rl-type-headline text-[clamp(1.95rem,3vw,2.45rem)] font-normal"
                style={{
                  textShadow: "0 0 16px rgba(245, 242, 234, 0.72)",
                }}
              >
                <span className="block overflow-hidden px-[0.04em] -mx-[0.04em] pt-[0.06em] -mt-[0.06em] pb-[0.14em] -mb-[0.14em]">
                  <motion.span
                    className="block"
                    initial={reducedMotion ? false : { opacity: 0, y: "100%" }}
                    animate={{ opacity: 1, y: "0%" }}
                    transition={
                      reducedMotion
                        ? { duration: 0 }
                        : {
                            duration: timeline.headlineDuration,
                            delay: timeline.headlineDelay,
                            ease: ARCHITECTURAL_EASE,
                          }
                    }
                  >
                    Your Business Workspace
                  </motion.span>
                </span>
              </h1>

              <motion.p
                initial={reducedMotion ? false : { opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                transition={
                  reducedMotion
                    ? { duration: 0 }
                    : {
                        duration: timeline.supportingDuration,
                        delay: timeline.supportingDelay,
                        ease: ARCHITECTURAL_EASE,
                      }
                }
                className="rl-type-body mt-2"
                style={{
                  textShadow: "0 0 14px rgba(245, 242, 234, 0.72)",
                }}
              >
                Your bookkeeping and GST tax filing, in one place.
              </motion.p>
            </div>

            {/* Solid Warm Parchment Form Surface (Zero Glassmorphism) */}
            <motion.div
              initial={reducedMotion ? false : { opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              transition={
                reducedMotion
                  ? { duration: 0 }
                  : {
                      duration: timeline.panelDuration,
                      delay: timeline.panelDelay,
                      ease: ARCHITECTURAL_EASE,
                    }
              }
              className="rl-surface rl-surface--elevated pointer-events-auto p-6 sm:p-8"
            >
              {authConfigured && (
                <div
                  role="tablist"
                  aria-label="Account access mode"
                  className="mb-5 grid grid-cols-2 rounded-[var(--rl-radius-md)] border border-[var(--rl-color-border-subtle)] bg-[var(--rl-color-bg-subtle)] p-1"
                >
                  <button
                    type="button"
                    role="tab"
                    aria-selected={authIntent === "signin"}
                    onClick={() => {
                      setAuthIntent("signin");
                      setFormAlert(null);
                    }}
                    className={`h-8 rounded-[var(--rl-radius-sm)] text-xs font-medium transition-colors ${
                      authIntent === "signin"
                        ? "bg-[var(--rl-color-bg-elevated)] text-[var(--rl-color-text-primary)] shadow-xs"
                        : "text-[var(--rl-color-text-muted)] hover:text-[var(--rl-color-text-primary)]"
                    }`}
                  >
                    Sign in
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={authIntent === "signup"}
                    onClick={() => {
                      setAuthIntent("signup");
                      setFormAlert(null);
                    }}
                    className={`h-8 rounded-[var(--rl-radius-sm)] text-xs font-medium transition-colors ${
                      authIntent === "signup"
                        ? "bg-[var(--rl-color-bg-elevated)] text-[var(--rl-color-text-primary)] shadow-xs"
                        : "text-[var(--rl-color-text-muted)] hover:text-[var(--rl-color-text-primary)]"
                    }`}
                  >
                    Create account
                  </button>
                </div>
              )}

              {(formAlert ||
                (isSupabaseConfigured &&
                  authStatus === "email_verification_required")) && (
                <div
                  role="alert"
                  aria-live="polite"
                  className={
                    formAlert?.kind === "auth_unavailable" ||
                    (!formAlert && authStatus === "email_verification_required")
                      ? "mb-5 rounded-[var(--rl-radius-md)] border border-[var(--rl-color-status-warning)]/30 bg-[var(--rl-color-status-warning-bg)] px-3.5 py-3 text-[13px] leading-relaxed text-[var(--rl-color-status-warning)]"
                      : formAlert?.kind === "success"
                        ? "mb-5 rounded-[var(--rl-radius-md)] border border-[var(--rl-color-accent-sage)]/40 bg-[var(--rl-color-accent-sage)]/10 px-3.5 py-3 text-[13px] leading-relaxed text-[var(--rl-color-text-primary)]"
                        : "mb-5 rounded-[var(--rl-radius-md)] border border-[var(--rl-color-status-error)]/35 bg-[var(--rl-color-status-error-bg)] px-3.5 py-3 text-[13px] leading-relaxed text-[var(--rl-color-status-error)]"
                  }
                >
                  <p>
                    {formAlert?.message ??
                      authError ??
                      `Verify your email address${sessionEmail ? ` (${sessionEmail})` : ""} before accessing RELAY workspaces.`}
                  </p>
                  {(pendingVerificationEmail ??
                    (authStatus === "email_verification_required"
                      ? (sessionEmail ?? (email.trim() || null))
                      : null)) && (
                    <div className="mt-2.5 flex flex-wrap items-center gap-3">
                      <button
                        type="button"
                        disabled={isResending}
                        onClick={async () => {
                          const targetEmail =
                            pendingVerificationEmail ??
                            sessionEmail ??
                            (email.trim() || null);
                          if (isResending || !targetEmail) return;
                          setIsResending(true);
                          const res = await requestResendVerificationEmail(
                            targetEmail,
                            inviteFlowId ? { inviteFlowId } : undefined,
                          );
                          if (!isMountedRef.current) return;
                          setIsResending(false);
                          setFormAlert({
                            kind: res.ok ? "success" : "error",
                            message: res.message,
                          });
                        }}
                        className="text-xs font-medium text-[var(--rl-color-brand-primary)] underline underline-offset-2 disabled:opacity-60"
                      >
                        {isResending ? "Sending..." : "Resend verification email"}
                      </button>
                      {authStatus === "email_verification_required" && (
                        <>
                          <button
                            type="button"
                            onClick={() => void refreshAuthMe()}
                            className="text-xs font-medium text-[var(--rl-color-text-primary)] underline underline-offset-2"
                          >
                            Refresh verification status
                          </button>
                          <button
                            type="button"
                            onClick={() => requestLogout()}
                            className="text-xs font-medium text-[var(--rl-color-text-muted)] underline underline-offset-2"
                          >
                            Sign out
                          </button>
                        </>
                      )}
                    </div>
                  )}
                </div>
              )}

              <form onSubmit={handleSubmit} noValidate className="flex flex-col gap-5">
                {authIntent === "signup" && (
                  <div className="flex flex-col gap-1.5">
                    <label htmlFor="login-full-name" className="rl-label">
                      Full name
                    </label>
                    <input
                      id="login-full-name"
                      name="fullName"
                      type="text"
                      autoComplete="name"
                      required
                      value={fullName}
                      onChange={(event) => {
                        setFullName(event.target.value);
                        if (errors.fullName) {
                          setErrors((prev) => ({ ...prev, fullName: undefined }));
                        }
                      }}
                      placeholder="Meera Deshmukh"
                      aria-invalid={Boolean(errors.fullName)}
                      className={`rl-input ${errors.fullName ? "is-error" : ""}`}
                    />
                    {errors.fullName && (
                      <p role="alert" className="rl-field-error">
                        {errors.fullName}
                      </p>
                    )}
                  </div>
                )}
                {/* Work Email */}
                <motion.div
                  initial={reducedMotion ? false : { opacity: 0, y: 8 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={
                    reducedMotion
                      ? { duration: 0 }
                      : {
                          duration: timeline.fieldDuration,
                          delay: timeline.emailDelay,
                          ease: ARCHITECTURAL_EASE,
                        }
                  }
                  className="flex flex-col gap-1.5"
                >
                  <label htmlFor="login-email" className="rl-label">
                    Work email
                  </label>
                  <input
                    ref={emailInputRef}
                    id="login-email"
                    name="email"
                    type="email"
                    inputMode="email"
                    autoComplete="email"
                    required
                    value={email}
                    onChange={(event) => {
                      setEmail(event.target.value);
                      if (errors.email) {
                        setErrors((prev) => ({ ...prev, email: undefined }));
                      }
                      if (formAlert) {
                        setFormAlert(null);
                      }
                    }}
                    placeholder="name@company.com"
                    aria-invalid={Boolean(errors.email)}
                    aria-describedby={errors.email ? "login-email-error" : undefined}
                    className={`rl-input ${errors.email ? "is-error" : ""}`}
                  />
                  {errors.email && (
                    <p id="login-email-error" role="alert" className="rl-field-error">
                      {errors.email}
                    </p>
                  )}
                </motion.div>

                {/* Password */}
                <motion.div
                  initial={reducedMotion ? false : { opacity: 0, y: 8 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={
                    reducedMotion
                      ? { duration: 0 }
                      : {
                          duration: timeline.fieldDuration,
                          delay: timeline.passwordDelay,
                          ease: ARCHITECTURAL_EASE,
                        }
                  }
                  className="flex flex-col gap-1.5"
                >
                  <label htmlFor="login-password" className="rl-label">
                    Password
                  </label>
                  <div className="relative flex items-center">
                    <input
                      ref={passwordInputRef}
                      id="login-password"
                      name="password"
                      type={showPassword ? "text" : "password"}
                      autoComplete="current-password"
                      required
                      value={password}
                      onChange={(event) => {
                        setPassword(event.target.value);
                        if (errors.password) {
                          setErrors((prev) => ({ ...prev, password: undefined }));
                        }
                        if (formAlert) {
                          setFormAlert(null);
                        }
                      }}
                      placeholder="Enter your password"
                      aria-invalid={Boolean(errors.password)}
                      aria-describedby={
                        errors.password ? "login-password-error" : undefined
                      }
                      className={`rl-input pr-11 ${errors.password ? "is-error" : ""}`}
                    />
                    <button
                      type="button"
                      onClick={() => setShowPassword((prev) => !prev)}
                      aria-label={showPassword ? "Hide password" : "Show password"}
                      aria-pressed={showPassword}
                      className="rl-focus-ring absolute right-1.5 inline-flex h-9 w-9 items-center justify-center rounded-[var(--rl-radius-sm)] text-[var(--rl-color-text-muted)] transition-colors hover:text-[var(--rl-color-text-primary)]"
                    >
                      {showPassword ? (
                        <svg
                          className="h-4 w-4"
                          viewBox="0 0 16 16"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="1.5"
                          aria-hidden="true"
                        >
                          <path d="M2 2l12 12" />
                          <path d="M6.6 6.6a2 2 0 002.8 2.8" />
                          <path d="M9.9 12.1A7.4 7.4 0 018 12.5c-3.5 0-6-3-6.7-4.5a7.8 7.8 0 012.2-2.8M6.2 3.7A7.2 7.2 0 018 3.5c3.5 0 6 3 6.7 4.5a8 8 0 01-1.6 2.2" />
                        </svg>
                      ) : (
                        <svg
                          className="h-4 w-4"
                          viewBox="0 0 16 16"
                          fill="none"
                          stroke="currentColor"
                          strokeWidth="1.5"
                          aria-hidden="true"
                        >
                          <path d="M1.3 8C2 6.5 4.5 3.5 8 3.5s6 3 6.7 4.5c-.7 1.5-3.2 4.5-6.7 4.5S2 9.5 1.3 8z" />
                          <circle cx="8" cy="8" r="2" />
                        </svg>
                      )}
                    </button>
                  </div>
                  {errors.password && (
                    <p id="login-password-error" role="alert" className="rl-field-error">
                      {errors.password}
                    </p>
                  )}
                  {authIntent === "signin" && authConfigured && (
                    <div className="flex justify-end">
                      <button
                        type="button"
                        disabled={isResettingPassword}
                        onClick={async () => {
                          if (isResettingPassword) return;
                          setIsResettingPassword(true);
                          const res = await requestPasswordReset(email);
                          if (!isMountedRef.current) return;
                          setIsResettingPassword(false);
                          setFormAlert({
                            kind: res.ok ? "success" : "error",
                            message: res.message,
                          });
                        }}
                        className="text-xs text-[var(--rl-color-text-muted)] underline-offset-2 hover:text-[var(--rl-color-text-primary)] hover:underline disabled:opacity-60"
                      >
                        {isResettingPassword ? "Sending reset..." : "Forgot password?"}
                      </button>
                    </div>
                  )}
                </motion.div>

                {authIntent === "signup" && (
                  <>
                    <div className="flex flex-col gap-1.5">
                      <label htmlFor="login-confirm-password" className="rl-label">
                        Confirm password
                      </label>
                      <input
                        id="login-confirm-password"
                        name="confirmPassword"
                        type={showPassword ? "text" : "password"}
                        autoComplete="new-password"
                        required
                        value={confirmPassword}
                        onChange={(event) => {
                          setConfirmPassword(event.target.value);
                          if (errors.confirmPassword) {
                            setErrors((prev) => ({
                              ...prev,
                              confirmPassword: undefined,
                            }));
                          }
                        }}
                        placeholder="Re-enter your password"
                        aria-invalid={Boolean(errors.confirmPassword)}
                        className={`rl-input ${errors.confirmPassword ? "is-error" : ""}`}
                      />
                      {errors.confirmPassword && (
                        <p role="alert" className="rl-field-error">
                          {errors.confirmPassword}
                        </p>
                      )}
                    </div>

                    <div className="flex flex-col gap-1">
                      <label className="flex items-start gap-2.5 text-xs leading-relaxed text-[var(--rl-color-text-secondary)]">
                        <input
                          id="login-accept-terms"
                          type="checkbox"
                          checked={acceptedTerms}
                          onChange={(event) => {
                            setAcceptedTerms(event.target.checked);
                            if (errors.acceptedTerms) {
                              setErrors((prev) => ({
                                ...prev,
                                acceptedTerms: undefined,
                              }));
                            }
                          }}
                          className="mt-0.5 h-4 w-4 rounded border-[var(--rl-color-border-strong)]"
                        />
                        <span>
                          I agree to the RELAY Terms of Service and Privacy Policy. Public
                          registration creates a Client business owner account.
                        </span>
                      </label>
                      {errors.acceptedTerms && (
                        <p role="alert" className="rl-field-error">
                          {errors.acceptedTerms}
                        </p>
                      )}
                    </div>
                  </>
                )}

                {/* Primary Sign in Action — Deep Forest #243B35 */}
                <motion.div
                  initial={reducedMotion ? false : { opacity: 0, y: 8 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={
                    reducedMotion
                      ? { duration: 0 }
                      : {
                          duration: timeline.submitDuration,
                          delay: timeline.submitDelay,
                          ease: ARCHITECTURAL_EASE,
                        }
                  }
                  className="pt-1"
                >
                  <button
                    type="submit"
                    disabled={isSubmitting}
                    aria-disabled={isOAuthSubmitting}
                    aria-busy={isSubmitting}
                    className="rl-btn rl-btn--forest rl-btn--lg w-full"
                  >
                    <span>
                      {isSubmitting
                        ? authIntent === "signup"
                          ? "Creating account..."
                          : "Signing in..."
                        : authIntent === "signup"
                          ? "Create account"
                          : "Sign in"}
                    </span>
                    {!isSubmitting && (
                      <svg
                        aria-hidden="true"
                        className="h-4 w-4 shrink-0"
                        viewBox="0 0 16 16"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="1.6"
                      >
                        <path d="M3 8h10" />
                        <path d="M9.5 4.5L13 8l-3.5 3.5" />
                      </svg>
                    )}
                  </button>
                </motion.div>
              </form>

              <div className="my-5 flex items-center gap-3">
                <div
                  aria-hidden="true"
                  className="h-px flex-1 bg-[var(--rl-color-border-subtle)]"
                />
                <span className="rl-type-mono text-[10px]">OR</span>
                <div
                  aria-hidden="true"
                  className="h-px flex-1 bg-[var(--rl-color-border-subtle)]"
                />
              </div>

              <button
                type="button"
                onClick={handleGoogleSignIn}
                disabled={isSubmitting || isOAuthSubmitting}
                aria-busy={isOAuthSubmitting}
                className="rl-btn rl-btn--lg rl-btn--rect w-full border border-[var(--rl-color-border-default)] bg-[var(--rl-color-bg-elevated)] text-[var(--rl-color-text-primary)] hover:border-[var(--rl-color-interactive-forest)] hover:bg-[var(--rl-color-bg-subtle)]"
              >
                <svg
                  aria-hidden="true"
                  className="h-4 w-4 shrink-0"
                  viewBox="0 0 18 18"
                  fill="none"
                >
                  <path
                    fill="#4285F4"
                    d="M17.64 9.2c0-.64-.06-1.25-.16-1.84H9v3.48h4.84a4.14 4.14 0 0 1-1.8 2.72v2.26h2.92c1.71-1.57 2.68-3.89 2.68-6.62Z"
                  />
                  <path
                    fill="#34A853"
                    d="M9 18c2.43 0 4.47-.8 5.96-2.18l-2.92-2.26c-.8.54-1.83.86-3.04.86-2.34 0-4.33-1.58-5.04-3.7H.95v2.33A9 9 0 0 0 9 18Z"
                  />
                  <path
                    fill="#FBBC05"
                    d="M3.96 10.72a5.41 5.41 0 0 1 0-3.44V4.95H.95a9 9 0 0 0 0 8.1l3.01-2.33Z"
                  />
                  <path
                    fill="#EA4335"
                    d="M9 3.58c1.32 0 2.5.45 3.44 1.35l2.58-2.58C13.46.89 11.43 0 9 0A9 9 0 0 0 .95 4.95l3.01 2.33C4.67 5.16 6.66 3.58 9 3.58Z"
                  />
                </svg>
                <span>
                  {isOAuthSubmitting
                    ? "Redirecting to Google..."
                    : "Continue with Google"}
                </span>
              </button>

              {/* Access & Auth Readiness Footer */}
              <div className="mt-6 border-t border-[var(--rl-color-border-subtle)] pt-4">
                <p className="rl-type-mono">
                  {authConfigured
                    ? "AUTH STATUS · SUPABASE CONNECTED"
                    : "AUTH STATUS · SUPABASE AUTH PENDING"}
                </p>
                <p className="rl-field-help mt-1">
                  {authConfigured
                    ? "Self-service business owners can create an account or sign in with Google to register one business workspace. Firm staff use assigned invitations."
                    : "Credentials are validated locally. Live workspace sessions require Supabase Auth integration."}
                </p>
              </div>
            </motion.div>
          </div>
        </section>

        {/* Quiet Editorial Footer */}
        <footer className="flex flex-wrap items-center justify-between gap-3 pt-4">
          <p className="rl-type-mono">Secure access to your RELAY workspace.</p>
          <Link to="/" className="rl-text-link pointer-events-auto text-xs">
            Return to RELAY
          </Link>
        </footer>
      </div>
    </main>
  );
}
