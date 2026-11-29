import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { useOptionalMotionPreference } from "../context/MotionPreferenceContext";
import { LANDING_COLORS } from "../styles/landingTokens";
import {
  clearSilkPointer,
  createSilkEngine,
  drawSilkEngine,
  resetSilkForReducedMotion,
  resizeSilkEngine,
  setSilkPointer,
  stepSilkEngine,
  triggerSilkRipple,
  type SilkEngineState,
  type SilkHeroVariant,
} from "./silk/silkEngine";

export interface SilkHeroCanvasProps {
  /** Additional classes for sizing/positioning inside parent layout containers. */
  className?: string;
  /** Enables pointer hover fluid deflection and click/tap ripples. Defaults to true. */
  interactive?: boolean;
  /** Visual density preset: "hero" (landing) or "backdrop" (quiet login/surface). */
  variant?: SilkHeroVariant;
  /** Explicit reduced-motion override for tests/previews; defaults to OS + Settings preference. */
  reducedMotion?: boolean;
}

interface PendingTap {
  pointerId: number;
  x: number;
  y: number;
  timeMs: number;
}

const TAP_MAX_DISTANCE_PX = 10;
const TAP_MAX_DURATION_MS = 380;

function readOsReducedMotion(): boolean {
  if (
    typeof window === "undefined" ||
    typeof window.matchMedia !== "function"
  ) {
    return false;
  }
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/**
 * Interactive Canvas 2D flowing silk hero for RELAY's public landing and login surfaces.
 *
 * Isolates all animation state outside React renders, caps DPR and strand density by
 * viewport tier, pauses automatically when tab-hidden or off-screen, preserves native
 * vertical touch scrolling (`touch-action: pan-y`), and renders a static balanced
 * composition when reduced motion is active via OS or Settings preferences.
 */
export function SilkHeroCanvas({
  className = "",
  interactive = true,
  variant = "hero",
  reducedMotion: reducedMotionProp,
}: SilkHeroCanvasProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const engineRef = useRef<SilkEngineState | null>(null);
  const rafIdRef = useRef<number | null>(null);
  const lastTimestampRef = useRef<number | null>(null);
  const isTabVisibleRef = useRef<boolean>(
    typeof document === "undefined"
      ? true
      : document.visibilityState !== "hidden",
  );
  const isInViewportRef = useRef<boolean>(true);
  const pendingTapRef = useRef<PendingTap | null>(null);

  const motionContext = useOptionalMotionPreference();
  const [osReducedMotion, setOsReducedMotion] = useState<boolean>(
    readOsReducedMotion,
  );

  useEffect(() => {
    if (motionContext !== null) return;
    if (
      typeof window === "undefined" ||
      typeof window.matchMedia !== "function"
    ) {
      return;
    }

    const mediaQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
    const handleChange = (event: MediaQueryListEvent) => {
      setOsReducedMotion(event.matches);
    };

    setOsReducedMotion(mediaQuery.matches);
    mediaQuery.addEventListener("change", handleChange);
    return () => mediaQuery.removeEventListener("change", handleChange);
  }, [motionContext]);

  const effectiveReducedMotion =
    reducedMotionProp ??
    (motionContext ? motionContext.reducedMotion : osReducedMotion);

  const reducedMotionRef = useRef(effectiveReducedMotion);
  reducedMotionRef.current = effectiveReducedMotion;

  const stopLoop = useCallback(() => {
    if (rafIdRef.current !== null) {
      window.cancelAnimationFrame(rafIdRef.current);
      rafIdRef.current = null;
    }
    lastTimestampRef.current = null;
  }, []);

  const drawSingleFrame = useCallback(() => {
    const canvas = canvasRef.current;
    const engine = engineRef.current;
    if (!canvas || !engine) return;
    const ctx = canvas.getContext("2d", { alpha: false });
    if (!ctx) return;
    drawSilkEngine(ctx, engine);
  }, []);

  const startLoopIfAllowed = useCallback(() => {
    if (rafIdRef.current !== null) return;
    if (
      reducedMotionRef.current ||
      !isTabVisibleRef.current ||
      !isInViewportRef.current
    ) {
      return;
    }

    const tick = (timestamp: number) => {
      if (
        reducedMotionRef.current ||
        !isTabVisibleRef.current ||
        !isInViewportRef.current
      ) {
        rafIdRef.current = null;
        lastTimestampRef.current = null;
        return;
      }

      const canvas = canvasRef.current;
      const engine = engineRef.current;
      if (!canvas || !engine) {
        rafIdRef.current = null;
        return;
      }

      const ctx = canvas.getContext("2d", { alpha: false });
      if (!ctx) {
        rafIdRef.current = null;
        return;
      }

      const last = lastTimestampRef.current;
      const dtSec = last === null ? 1 / 60 : (timestamp - last) / 1000;
      lastTimestampRef.current = timestamp;

      stepSilkEngine(engine, dtSec);
      drawSilkEngine(ctx, engine);

      rafIdRef.current = window.requestAnimationFrame(tick);
    };

    lastTimestampRef.current = null;
    rafIdRef.current = window.requestAnimationFrame(tick);
  }, []);

  // Initialize engine, sync canvas DPI/size, and bind visibility & viewport observers
  useEffect(() => {
    const container = containerRef.current;
    const canvas = canvasRef.current;
    if (!container || !canvas) return;

    const ctx = canvas.getContext("2d", { alpha: false });
    if (!ctx) return;

    const syncCanvasDimensions = () => {
      const rect = container.getBoundingClientRect();
      const cssWidth = Math.max(1, Math.round(rect.width));
      const cssHeight = Math.max(1, Math.round(rect.height));
      const rawDpr = window.devicePixelRatio || 1;

      if (!engineRef.current) {
        engineRef.current = createSilkEngine(
          cssWidth,
          cssHeight,
          rawDpr,
          variant,
          ctx,
        );
      } else {
        resizeSilkEngine(engineRef.current, cssWidth, cssHeight, rawDpr, ctx);
      }

      const effectiveDpr = engineRef.current.dpr;
      const backingWidth = Math.max(1, Math.round(cssWidth * effectiveDpr));
      const backingHeight = Math.max(1, Math.round(cssHeight * effectiveDpr));

      if (canvas.width !== backingWidth || canvas.height !== backingHeight) {
        canvas.width = backingWidth;
        canvas.height = backingHeight;
      }

      ctx.setTransform(effectiveDpr, 0, 0, effectiveDpr, 0, 0);

      if (reducedMotionRef.current) {
        resetSilkForReducedMotion(engineRef.current);
      }
      drawSilkEngine(ctx, engineRef.current);
    };

    syncCanvasDimensions();

    let resizeObserver: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      resizeObserver = new ResizeObserver(syncCanvasDimensions);
      resizeObserver.observe(container);
    } else {
      window.addEventListener("resize", syncCanvasDimensions, {
        passive: true,
      });
    }

    let intersectionObserver: IntersectionObserver | null = null;
    if (typeof IntersectionObserver !== "undefined") {
      intersectionObserver = new IntersectionObserver(
        (entries) => {
          const entry = entries[0];
          if (!entry) return;
          isInViewportRef.current = entry.isIntersecting;
          if (entry.isIntersecting) {
            startLoopIfAllowed();
          } else {
            stopLoop();
          }
        },
        { threshold: 0.01 },
      );
      intersectionObserver.observe(container);
    }

    const handleVisibilityChange = () => {
      isTabVisibleRef.current = document.visibilityState !== "hidden";
      if (isTabVisibleRef.current) {
        startLoopIfAllowed();
      } else {
        stopLoop();
      }
    };

    document.addEventListener("visibilitychange", handleVisibilityChange);
    startLoopIfAllowed();

    return () => {
      stopLoop();
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      if (resizeObserver) {
        resizeObserver.disconnect();
      } else {
        window.removeEventListener("resize", syncCanvasDimensions);
      }
      if (intersectionObserver) {
        intersectionObserver.disconnect();
      }
      engineRef.current = null;
      pendingTapRef.current = null;
    };
  }, [variant, startLoopIfAllowed, stopLoop]);

  // React immediately to runtime OS or Settings reduced-motion changes
  useEffect(() => {
    const engine = engineRef.current;
    if (!engine) return;

    if (effectiveReducedMotion) {
      stopLoop();
      resetSilkForReducedMotion(engine);
      drawSingleFrame();
    } else {
      startLoopIfAllowed();
    }
  }, [effectiveReducedMotion, drawSingleFrame, startLoopIfAllowed, stopLoop]);

  const toLocalCoords = (
    event: ReactPointerEvent<HTMLCanvasElement>,
  ): { x: number; y: number } | null => {
    const canvas = canvasRef.current;
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    return {
      x: event.clientX - rect.left,
      y: event.clientY - rect.top,
    };
  };

  const handlePointerMove = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (!interactive || effectiveReducedMotion || !event.isPrimary) return;
    const engine = engineRef.current;
    if (!engine) return;

    const coords = toLocalCoords(event);
    if (!coords) return;

    if (
      event.pointerType === "touch" &&
      pendingTapRef.current &&
      pendingTapRef.current.pointerId === event.pointerId
    ) {
      const moved = Math.hypot(
        coords.x - pendingTapRef.current.x,
        coords.y - pendingTapRef.current.y,
      );
      if (moved > TAP_MAX_DISTANCE_PX) {
        pendingTapRef.current = null;
      }
    }

    setSilkPointer(engine, coords.x, coords.y);
  };

  const handlePointerLeave = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (!event.isPrimary) return;
    if (
      pendingTapRef.current &&
      pendingTapRef.current.pointerId === event.pointerId
    ) {
      pendingTapRef.current = null;
    }
    const engine = engineRef.current;
    if (engine) {
      clearSilkPointer(engine);
    }
  };

  const handlePointerCancel = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    handlePointerLeave(event);
  };

  const handlePointerDown = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (!interactive || effectiveReducedMotion || !event.isPrimary) return;
    const engine = engineRef.current;
    if (!engine) return;

    const coords = toLocalCoords(event);
    if (!coords) return;

    if (event.pointerType === "mouse") {
      if (event.button !== 0) return;
      setSilkPointer(engine, coords.x, coords.y);
      triggerSilkRipple(engine, coords.x, coords.y);
      return;
    }

    // For touch/pen, defer ripple until pointerup so vertical page scrolls never spawn ripples
    pendingTapRef.current = {
      pointerId: event.pointerId,
      x: coords.x,
      y: coords.y,
      timeMs: performance.now(),
    };
    setSilkPointer(engine, coords.x, coords.y);
  };

  const handlePointerUp = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (!interactive || effectiveReducedMotion || !event.isPrimary) return;
    const engine = engineRef.current;
    if (!engine) return;

    if (event.pointerType === "mouse") return;

    const pending = pendingTapRef.current;
    pendingTapRef.current = null;
    if (pending && pending.pointerId === event.pointerId) {
      const coords = toLocalCoords(event);
      if (coords) {
        const moved = Math.hypot(coords.x - pending.x, coords.y - pending.y);
        const elapsed = performance.now() - pending.timeMs;
        if (moved <= TAP_MAX_DISTANCE_PX && elapsed <= TAP_MAX_DURATION_MS) {
          triggerSilkRipple(engine, coords.x, coords.y);
        }
      }
    }

    // Smoothly release touch influence so strands settle back naturally
    clearSilkPointer(engine);
  };

  const hasPositionClass =
    /(?:^|\s)(?:[a-z0-9-]+:)*(?:static|relative|absolute|fixed|sticky)(?=$|\s)/.test(
      className,
    );

  return (
    <div
      ref={containerRef}
      aria-hidden="true"
      className={`${hasPositionClass ? "" : "relative "}h-full w-full overflow-hidden select-none ${className}`.trim()}
      style={{
        backgroundColor: `var(--rl-color-bg-primary, ${LANDING_COLORS.bg.primary})`,
      }}
    >
      <canvas
        ref={canvasRef}
        onPointerMove={handlePointerMove}
        onPointerLeave={handlePointerLeave}
        onPointerCancel={handlePointerCancel}
        onPointerDown={handlePointerDown}
        onPointerUp={handlePointerUp}
        className="block h-full w-full"
        style={{ touchAction: "pan-y" }}
      />
    </div>
  );
}
