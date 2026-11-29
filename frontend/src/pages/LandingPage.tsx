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

const HEADLINE_SECOND_LINE_WORDS = ["Intelligence", "works", "together."] as const;

/**
 * Public RELAY Landing Page (`/`) — Landing Page Redesign V1.0.
 *
 * Full-screen immersive Canvas 2D silk composition on Warm Ivory (`#F5F2EA`),
 * coordinated ~5s entrance choreography, minimal top navigation with secondary
 * Sign in pill control, centered Newsreader editorial display headline, and
 * bottom-center interactive "Discover RELAY" CTA.
 */
export function LandingPage() {
  const motionPreference = useOptionalMotionPreference();
  const reducedMotion = motionPreference?.reducedMotion ?? false;
  const discoverDestination = getLandingEntryDestination();
  const timeline = LANDING_MOTION.entranceSec;

  return (
    <main
      data-relay-surface="landing"
      className="relay-landing relative isolate h-dvh min-h-[540px] w-full overflow-hidden"
    >
      {/* 0.2s: Full-viewport interactive Canvas 2D silk backdrop fades over warm ivory */}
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

      {/* Non-blocking foreground composition stacked above silk */}
      <div className="pointer-events-none relative z-10 mx-auto flex h-full w-full max-w-[var(--rl-max-w-wide)] flex-col justify-between px-[var(--rl-gutter-x)] pb-[clamp(2rem,6vh,4.5rem)]">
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

        {/* Centered Editorial Headline */}
        <section
          aria-labelledby="landing-hero-heading"
          className="my-auto flex flex-col items-center justify-center py-6 text-center"
        >
          <h1
            id="landing-hero-heading"
            className="rl-type-display max-w-[18ch] text-balance"
            style={{
              textShadow: "0 0 18px rgba(245, 242, 234, 0.68)",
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
                Work moves forward.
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
        </section>

        {/* 4.0s: Bottom-Center Primary CTA */}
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
          className="flex shrink-0 justify-center pt-4"
        >
          <DiscoverRelayCta
            to={discoverDestination}
            label="Discover RELAY"
            reducedMotion={reducedMotion}
          />
        </motion.div>
      </div>
    </main>
  );
}
