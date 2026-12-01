import { motion } from "framer-motion";
import { Link } from "react-router";
import { DiscoverRelayCta } from "../components/DiscoverRelayCta";
import { SilkHeroCanvas } from "../components/SilkHeroCanvas";
import {
  ARCHITECTURAL_EASE,
  useOptionalMotionPreference,
} from "../context/MotionPreferenceContext";
import { LANDING_MOTION } from "../styles/landingTokens";
import { getLandingEntryDestination } from "../utils/authSession";

const HEADLINE_SECOND_LINE_WORDS = ["Powered", "by", "intelligence."] as const;

/**
 * Public RELAY Landing Page (`/`).
 *
 * Preserves the serene Warm Ivory (`#F5F2EA`) + interactive Canvas 2D silk composition
 * with a clean, centered editorial hero and direct entry actions.
 */
export function LandingPage() {
  const motionPreference = useOptionalMotionPreference();
  const reducedMotion = motionPreference?.reducedMotion ?? false;
  const startDestination = getLandingEntryDestination();
  const timeline = LANDING_MOTION.entranceSec;

  return (
    <main
      data-relay-surface="landing"
      className="relay-landing relative isolate min-h-dvh w-full overflow-x-hidden"
    >
      {/* 0.2s: Full-viewport interactive Canvas 2D silk backdrop over warm ivory */}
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
          variant="hero"
        />
      </motion.div>

      {/* Foreground composition stacked cleanly above silk canvas */}
      <div className="pointer-events-none relative z-10 mx-auto flex min-h-dvh w-full max-w-[var(--rl-max-w-wide)] flex-col px-[var(--rl-gutter-x)]">
        {/* Minimal Public Header */}
        <header className="flex h-[var(--rl-nav-height-mobile)] shrink-0 items-center justify-between md:h-[var(--rl-nav-height)]">
          {/* 0.8s: RELAY Logo & Wordmark */}
          <motion.div
            initial={reducedMotion ? false : { opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            transition={
              reducedMotion
                ? { duration: 0 }
                : {
                    duration: timeline.logoDuration,
                    delay: timeline.logoDelay,
                    ease: ARCHITECTURAL_EASE,
                  }
            }
            className="pointer-events-auto"
          >
            <Link
              to="/"
              aria-label="RELAY Home"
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

          {/* 1.1s: Compact Secondary Pill Sign in */}
          <motion.nav
            aria-label="Public navigation"
            initial={reducedMotion ? false : { opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            transition={
              reducedMotion
                ? { duration: 0 }
                : {
                    duration: timeline.signInDuration,
                    delay: timeline.signInDelay,
                    ease: ARCHITECTURAL_EASE,
                  }
            }
            className="pointer-events-auto"
          >
            <Link to="/login" className="rl-nav-pill">
              <span>Sign in</span>
              <svg
                aria-hidden="true"
                className="rl-nav-pill__arrow"
                viewBox="0 0 14 14"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
              >
                <path d="M2.5 7h8.5" />
                <path d="M7.5 3.75L11 7l-3.5 3.25" />
              </svg>
            </Link>
          </motion.nav>
        </header>

        {/* Centered Editorial Business Operations Hero */}
        <section
          aria-labelledby="landing-hero-heading"
          className="flex flex-1 flex-col items-center justify-center pb-14 pt-6 text-center md:pb-16 md:pt-8"
        >
          <motion.p
            initial={reducedMotion ? false : { opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            transition={
              reducedMotion
                ? { duration: 0 }
                : {
                    duration: timeline.logoDuration,
                    delay: timeline.signInDelay + 0.15,
                    ease: ARCHITECTURAL_EASE,
                  }
            }
            className="rl-type-eyebrow mb-4"
            style={{
              textShadow: "0 0 16px rgba(245, 242, 234, 0.8)",
            }}
          >
            AI-Run Business Services · Starting with Bookkeeping
          </motion.p>

          <h1
            id="landing-hero-heading"
            className="rl-type-display max-w-[19ch] text-balance"
            style={{
              textShadow: "0 0 18px rgba(245, 242, 234, 0.72)",
            }}
          >
            {/* 1.7s: Line 1 clip-mask reveal */}
            <span className="block overflow-hidden px-[0.04em] -mx-[0.04em] pt-[0.06em] -mt-[0.06em] pb-[0.14em] -mb-[0.14em]">
              <motion.span
                className="block"
                initial={reducedMotion ? false : { opacity: 0, y: "100%" }}
                animate={{ opacity: 1, y: "0%" }}
                transition={
                  reducedMotion
                    ? { duration: 0 }
                    : {
                        duration: timeline.headlineLine1Duration,
                        delay: timeline.headlineLine1Delay,
                        ease: ARCHITECTURAL_EASE,
                      }
                }
              >
                Your business. Better organized.
              </motion.span>
            </span>

            {/* 2.7s: Line 2 word-by-word clip-mask stagger */}
            <span className="block">
              {HEADLINE_SECOND_LINE_WORDS.map((word, idx) => (
                <span key={word}>
                  <span className="inline-block overflow-hidden align-bottom px-[0.04em] -mx-[0.04em] pt-[0.06em] -mt-[0.06em] pb-[0.14em] -mb-[0.14em]">
                    <motion.span
                      className="inline-block"
                      initial={
                        reducedMotion ? false : { opacity: 0, y: "100%" }
                      }
                      animate={{ opacity: 1, y: "0%" }}
                      transition={
                        reducedMotion
                          ? { duration: 0 }
                          : {
                              duration: timeline.headlineLine2WordDuration,
                              delay:
                                timeline.headlineLine2Delay +
                                idx * timeline.headlineLine2WordStagger,
                              ease: ARCHITECTURAL_EASE,
                            }
                      }
                    >
                      {word}
                    </motion.span>
                  </span>
                  {idx < HEADLINE_SECOND_LINE_WORDS.length - 1 ? " " : null}
                </span>
              ))}
            </span>
          </h1>

          <motion.p
            initial={reducedMotion ? false : { opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            transition={
              reducedMotion
                ? { duration: 0 }
                : {
                    duration: 0.7,
                    delay: timeline.headlineLine2Delay + 0.45,
                    ease: ARCHITECTURAL_EASE,
                  }
            }
            className="rl-type-body-lg mt-5 max-w-[54ch] text-balance"
            style={{
              textShadow: "0 0 18px rgba(245, 242, 234, 0.85)",
            }}
          >
            From bookkeeping and GST preparation to everyday business operations,
            RELAY helps keep your business moving.
          </motion.p>

          {/* 4.0s: Primary Centered Get Started CTA */}
          <motion.div
            initial={reducedMotion ? false : { opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            transition={
              reducedMotion
                ? { duration: 0 }
                : {
                    duration: timeline.ctaDuration,
                    delay: timeline.ctaDelay,
                    ease: ARCHITECTURAL_EASE,
                  }
            }
            className="pointer-events-auto mt-8 flex items-center justify-center sm:mt-9"
          >
            <DiscoverRelayCta
              to={startDestination}
              label="Get started"
              reducedMotion={reducedMotion}
            />
          </motion.div>
        </section>
      </div>
    </main>
  );
}
