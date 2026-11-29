import {
  useCallback,
  useEffect,
  useRef,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { Link } from "react-router";
import { useOptionalMotionPreference } from "../context/MotionPreferenceContext";

export interface DiscoverRelayCtaProps {
  /** Resolved entry destination (`/login` when unauthenticated, `/app` when signed in). */
  to: string;
  /** Visible button label. */
  label?: string;
  /** Explicit reduced-motion override; falls back to MotionPreferenceContext. */
  reducedMotion?: boolean;
  /** Optional wrapper classes. */
  className?: string;
}

interface PerimeterParticleSpec {
  readonly id: string;
  readonly style: {
    readonly left?: string;
    readonly right?: string;
    readonly top?: string;
    readonly bottom?: string;
    readonly width: string;
    readonly height: string;
    readonly "--p-dx": string;
    readonly "--p-dy": string;
    readonly "--p-delay": string;
    readonly "--p-opacity": string;
  };
}

/**
 * Fixed low-density perimeter particle constellation (zero runtime allocations).
 * Restrained mist/soft-sage filaments appearing briefly around the pill on hover.
 */
const CTA_PERIMETER_PARTICLES: readonly PerimeterParticleSpec[] = [
  {
    id: "p-nw",
    style: {
      left: "14%",
      top: "-5px",
      width: "3px",
      height: "3px",
      "--p-dx": "-6px",
      "--p-dy": "-9px",
      "--p-delay": "20ms",
      "--p-opacity": "0.52",
    },
  },
  {
    id: "p-n",
    style: {
      left: "48%",
      top: "-6px",
      width: "2.5px",
      height: "2.5px",
      "--p-dx": "2px",
      "--p-dy": "-10px",
      "--p-delay": "90ms",
      "--p-opacity": "0.42",
    },
  },
  {
    id: "p-ne",
    style: {
      right: "12%",
      top: "-4px",
      width: "3px",
      height: "3px",
      "--p-dx": "7px",
      "--p-dy": "-8px",
      "--p-delay": "50ms",
      "--p-opacity": "0.48",
    },
  },
  {
    id: "p-e",
    style: {
      right: "-6px",
      top: "46%",
      width: "2.5px",
      height: "2.5px",
      "--p-dx": "10px",
      "--p-dy": "-2px",
      "--p-delay": "110ms",
      "--p-opacity": "0.38",
    },
  },
  {
    id: "p-se",
    style: {
      right: "20%",
      bottom: "-5px",
      width: "3px",
      height: "3px",
      "--p-dx": "5px",
      "--p-dy": "8px",
      "--p-delay": "70ms",
      "--p-opacity": "0.44",
    },
  },
  {
    id: "p-sw",
    style: {
      left: "22%",
      bottom: "-5px",
      width: "2.5px",
      height: "2.5px",
      "--p-dx": "-7px",
      "--p-dy": "8px",
      "--p-delay": "130ms",
      "--p-opacity": "0.4",
    },
  },
] as const;

const MAGNETIC_MAX_X_PX = 5;
const MAGNETIC_MAX_Y_PX = 4;
const MAGNETIC_LERP_FACTOR = 0.18;
const MAGNETIC_EPSILON_PX = 0.04;

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

/**
 * Primary "Discover RELAY" interactive CTA pill.
 *
 * Uses refs, cached anchor geometry, and CSS custom properties to drive subtle
 * magnetic response, restrained pointer-origin sage ripple, and perimeter micro
 * particles with zero React state updates during pointer movement.
 */
export function DiscoverRelayCta({
  to,
  label = "Discover RELAY",
  reducedMotion: reducedMotionProp,
  className = "",
}: DiscoverRelayCtaProps) {
  const motionPreference = useOptionalMotionPreference();
  const reducedMotion =
    reducedMotionProp ?? motionPreference?.reducedMotion ?? false;

  const anchorRef = useRef<HTMLDivElement>(null);
  const linkRef = useRef<HTMLAnchorElement>(null);
  const rippleRef = useRef<HTMLSpanElement>(null);

  const anchorRectRef = useRef<DOMRect | null>(null);
  const currentOffsetRef = useRef({ x: 0, y: 0 });
  const targetOffsetRef = useRef({ x: 0, y: 0 });
  const magRafRef = useRef<number | null>(null);
  const rippleRafRef = useRef<number | null>(null);
  const isHoveredRef = useRef(false);

  const applyMagneticCssVars = useCallback((x: number, y: number) => {
    const link = linkRef.current;
    if (!link) return;
    link.style.setProperty("--cta-mag-x", `${x.toFixed(2)}px`);
    link.style.setProperty("--cta-mag-y", `${y.toFixed(2)}px`);
  }, []);

  const stopMagneticLoop = useCallback(() => {
    if (magRafRef.current !== null) {
      window.cancelAnimationFrame(magRafRef.current);
      magRafRef.current = null;
    }
  }, []);

  const stopRippleFrame = useCallback(() => {
    if (rippleRafRef.current !== null) {
      window.cancelAnimationFrame(rippleRafRef.current);
      rippleRafRef.current = null;
    }
  }, []);

  const stepMagneticLoop = useCallback(() => {
    magRafRef.current = null;
    const current = currentOffsetRef.current;
    const target = targetOffsetRef.current;

    const dx = target.x - current.x;
    const dy = target.y - current.y;

    if (
      Math.abs(dx) <= MAGNETIC_EPSILON_PX &&
      Math.abs(dy) <= MAGNETIC_EPSILON_PX
    ) {
      current.x = target.x;
      current.y = target.y;
      applyMagneticCssVars(current.x, current.y);
      return;
    }

    current.x += dx * MAGNETIC_LERP_FACTOR;
    current.y += dy * MAGNETIC_LERP_FACTOR;
    applyMagneticCssVars(current.x, current.y);
    magRafRef.current = window.requestAnimationFrame(stepMagneticLoop);
  }, [applyMagneticCssVars]);

  const scheduleMagneticLoop = useCallback(() => {
    if (magRafRef.current === null) {
      magRafRef.current = window.requestAnimationFrame(stepMagneticLoop);
    }
  }, [stepMagneticLoop]);

  const resetInteractionState = useCallback(() => {
    isHoveredRef.current = false;
    anchorRectRef.current = null;
    targetOffsetRef.current.x = 0;
    targetOffsetRef.current.y = 0;
    stopRippleFrame();

    if (anchorRef.current) {
      anchorRef.current.dataset.hovered = "false";
    }
    if (linkRef.current) {
      linkRef.current.dataset.hovered = "false";
    }
    if (rippleRef.current) {
      rippleRef.current.dataset.active = "false";
    }
  }, [stopRippleFrame]);

  useEffect(() => {
    if (!reducedMotion) return;
    stopMagneticLoop();
    resetInteractionState();
    currentOffsetRef.current.x = 0;
    currentOffsetRef.current.y = 0;
    applyMagneticCssVars(0, 0);
  }, [
    reducedMotion,
    applyMagneticCssVars,
    resetInteractionState,
    stopMagneticLoop,
  ]);

  useEffect(() => {
    const invalidateCachedRect = () => {
      anchorRectRef.current = null;
    };
    window.addEventListener("resize", invalidateCachedRect, { passive: true });
    return () => {
      window.removeEventListener("resize", invalidateCachedRect);
      stopMagneticLoop();
      stopRippleFrame();
    };
  }, [stopMagneticLoop, stopRippleFrame]);

  const updatePointerCssCoords = (clientX: number, clientY: number) => {
    const anchor = anchorRef.current;
    const link = linkRef.current;
    if (!anchor || !link) return null;

    if (!anchorRectRef.current) {
      anchorRectRef.current = anchor.getBoundingClientRect();
    }
    const rect = anchorRectRef.current;
    if (rect.width <= 0 || rect.height <= 0) return null;

    const localX = clamp(clientX - rect.left, 0, rect.width);
    const localY = clamp(clientY - rect.top, 0, rect.height);
    link.style.setProperty("--cta-ripple-x", `${localX.toFixed(1)}px`);
    link.style.setProperty("--cta-ripple-y", `${localY.toFixed(1)}px`);

    const normX = clamp((localX / rect.width - 0.5) * 2, -1, 1);
    const normY = clamp((localY / rect.height - 0.5) * 2, -1, 1);
    return { normX, normY };
  };

  const handlePointerEnter = (event: ReactPointerEvent<HTMLAnchorElement>) => {
    if (reducedMotion || event.pointerType === "touch") return;

    const anchor = anchorRef.current;
    const link = linkRef.current;
    const ripple = rippleRef.current;
    if (!anchor || !link) return;

    isHoveredRef.current = true;
    anchorRectRef.current = anchor.getBoundingClientRect();
    anchor.dataset.hovered = "true";
    link.dataset.hovered = "true";

    const normalized = updatePointerCssCoords(event.clientX, event.clientY);
    if (normalized) {
      targetOffsetRef.current.x = normalized.normX * MAGNETIC_MAX_X_PX;
      targetOffsetRef.current.y = normalized.normY * MAGNETIC_MAX_Y_PX;
      scheduleMagneticLoop();
    }

    if (ripple) {
      stopRippleFrame();
      ripple.dataset.active = "false";
      rippleRafRef.current = window.requestAnimationFrame(() => {
        rippleRafRef.current = null;
        if (rippleRef.current && isHoveredRef.current) {
          rippleRef.current.dataset.active = "true";
        }
      });
    }
  };

  const handlePointerMove = (event: ReactPointerEvent<HTMLAnchorElement>) => {
    if (
      reducedMotion ||
      !isHoveredRef.current ||
      event.pointerType === "touch"
    ) {
      return;
    }

    const normalized = updatePointerCssCoords(event.clientX, event.clientY);
    if (!normalized) return;

    targetOffsetRef.current.x = normalized.normX * MAGNETIC_MAX_X_PX;
    targetOffsetRef.current.y = normalized.normY * MAGNETIC_MAX_Y_PX;
    scheduleMagneticLoop();
  };

  const handlePointerLeave = () => {
    if (reducedMotion) return;
    resetInteractionState();
    scheduleMagneticLoop();
  };

  return (
    <div
      ref={anchorRef}
      data-hovered="false"
      className={`rl-cta-wrap pointer-events-auto ${className}`.trim()}
    >
      {!reducedMotion &&
        CTA_PERIMETER_PARTICLES.map((particle) => (
          <span
            key={particle.id}
            aria-hidden="true"
            className="rl-cta-particle"
            style={particle.style as React.CSSProperties}
          />
        ))}

      <Link
        ref={linkRef}
        to={to}
        data-hovered="false"
        onPointerEnter={handlePointerEnter}
        onPointerMove={handlePointerMove}
        onPointerLeave={handlePointerLeave}
        onPointerCancel={handlePointerLeave}
        className="rl-btn rl-btn--primary rl-btn--lg rl-cta-btn"
      >
        {!reducedMotion && (
          <>
            <span aria-hidden="true" className="rl-cta-wave">
              <svg
                className="h-full w-full"
                viewBox="0 0 220 50"
                preserveAspectRatio="none"
                fill="none"
              >
                <path
                  d="M 8 36 Q 68 29 112 34 T 212 31"
                  stroke="rgba(195, 207, 194, 0.24)"
                  strokeWidth="0.9"
                />
              </svg>
            </span>
            <span
              ref={rippleRef}
              aria-hidden="true"
              data-active="false"
              className="rl-cta-ripple"
            />
          </>
        )}

        <span className="relative z-10">{label}</span>
        <svg
          aria-hidden="true"
          className="rl-cta-btn__arrow h-4 w-4 shrink-0"
          viewBox="0 0 16 16"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.6"
        >
          <path d="M3 8h10" />
          <path d="M9.5 4.5L13 8l-3.5 3.5" />
        </svg>
      </Link>
    </div>
  );
}
