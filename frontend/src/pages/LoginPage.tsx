import { motion } from "framer-motion";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { SilkHeroCanvas } from "../components/SilkHeroCanvas";
import {
  ARCHITECTURAL_EASE,
  useOptionalMotionPreference,
} from "../context/MotionPreferenceContext";
import { LANDING_MOTION } from "../styles/landingTokens";
import {
  hasVerifiedSession,
  isAuthServiceConfigured,
  requestWorkspaceSignIn,
  validateLoginCredentials,
  type LoginValidationErrors,
} from "../utils/authSession";

interface FormAlertState {
  kind: "auth_unavailable" | "error";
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
  const motionPreference = useOptionalMotionPreference();
  const reducedMotion = motionPreference?.reducedMotion ?? false;
  const timeline = LANDING_MOTION.loginEntranceSec;
  const authConfigured = isAuthServiceConfigured();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errors, setErrors] = useState<LoginValidationErrors>({});
  const [formAlert, setFormAlert] = useState<FormAlertState | null>(null);

  const emailInputRef = useRef<HTMLInputElement>(null);
  const passwordInputRef = useRef<HTMLInputElement>(null);
  const isMountedRef = useRef(true);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (isSubmitting) return;

    const validationErrors = validateLoginCredentials({ email, password });
    if (validationErrors.email || validationErrors.password) {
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

    try {
      const result = await requestWorkspaceSignIn({ email, password });
      if (!isMountedRef.current) return;

      if (result.status === "authenticated" && hasVerifiedSession()) {
        navigate("/app", { replace: true });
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
        <SilkHeroCanvas
          className="h-full w-full"
          interactive
          variant="backdrop"
        />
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
                Your business operations, in one place.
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
              {formAlert && (
                <div
                  role="alert"
                  aria-live="polite"
                  className={
                    formAlert.kind === "auth_unavailable"
                      ? "mb-5 rounded-[var(--rl-radius-md)] border border-[var(--rl-color-status-warning)]/30 bg-[var(--rl-color-status-warning-bg)] px-3.5 py-3 text-[13px] leading-relaxed text-[var(--rl-color-status-warning)]"
                      : "mb-5 rounded-[var(--rl-radius-md)] border border-[var(--rl-color-status-error)]/35 bg-[var(--rl-color-status-error-bg)] px-3.5 py-3 text-[13px] leading-relaxed text-[var(--rl-color-status-error)]"
                  }
                >
                  {formAlert.message}
                </div>
              )}

              <form onSubmit={handleSubmit} noValidate className="flex flex-col gap-5">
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
                    <p
                      id="login-email-error"
                      role="alert"
                      className="rl-field-error"
                    >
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
                    <p
                      id="login-password-error"
                      role="alert"
                      className="rl-field-error"
                    >
                      {errors.password}
                    </p>
                  )}
                </motion.div>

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
                    aria-busy={isSubmitting}
                    className="rl-btn rl-btn--forest rl-btn--lg w-full"
                  >
                    <span>{isSubmitting ? "Signing in..." : "Sign in"}</span>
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

              {/* Honest Pre-Auth Integration Readiness Footer */}
              <div className="mt-6 border-t border-[var(--rl-color-border-subtle)] pt-4">
                <p className="rl-type-mono">
                  {authConfigured
                    ? "AUTH STATUS · SUPABASE CONNECTED"
                    : "AUTH STATUS · SUPABASE AUTH PENDING"}
                </p>
                <p className="rl-field-help mt-1">
                  {authConfigured
                    ? "Sessions are verified by backend Supabase JWT checks."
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
