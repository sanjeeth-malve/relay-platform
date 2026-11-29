import { MotionConfig } from "framer-motion";
import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { SETTINGS_INITIAL_STATE } from "../data/settingsMock";

export const ARCHITECTURAL_EASE: readonly [number, number, number, number] = [
  0.22, 1, 0.36, 1,
];

export const OVERLAY_DURATION_SEC = 0.18;
export const MENU_DURATION_SEC = 0.15;

export interface MotionPreferenceContextValue {
  /** Operating system `(prefers-reduced-motion: reduce)` match state. */
  osReducedMotion: boolean;
  /** In-app session setting from Settings -> Prefer Reduced Motion. */
  appReducedMotion: boolean;
  /** Effective reduced-motion flag: OS preference can never be overridden. */
  reducedMotion: boolean;
  setAppReducedMotion: (next: boolean) => void;
}

const MotionPreferenceContext =
  createContext<MotionPreferenceContextValue | null>(null);

function readOsReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return false;
  }
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

export function MotionPreferenceProvider({
  children,
}: {
  children: ReactNode;
}) {
  const [osReducedMotion, setOsReducedMotion] = useState<boolean>(
    readOsReducedMotion,
  );
  const [appReducedMotion, setAppReducedMotion] = useState<boolean>(
    SETTINGS_INITIAL_STATE.reduceUiMotion,
  );

  useEffect(() => {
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
  }, []);

  const reducedMotion = osReducedMotion || appReducedMotion;

  useEffect(() => {
    if (typeof document === "undefined") return;
    if (reducedMotion) {
      document.documentElement.setAttribute("data-reduce-motion", "true");
    } else {
      document.documentElement.removeAttribute("data-reduce-motion");
    }
  }, [reducedMotion]);

  const value = useMemo<MotionPreferenceContextValue>(
    () => ({
      osReducedMotion,
      appReducedMotion,
      reducedMotion,
      setAppReducedMotion,
    }),
    [osReducedMotion, appReducedMotion, reducedMotion],
  );

  return (
    <MotionPreferenceContext.Provider value={value}>
      <MotionConfig reducedMotion={reducedMotion ? "always" : "user"}>
        {children}
      </MotionConfig>
    </MotionPreferenceContext.Provider>
  );
}

export function useMotionPreference(): MotionPreferenceContextValue {
  const ctx = useContext(MotionPreferenceContext);
  if (!ctx) {
    throw new Error(
      "useMotionPreference must be used inside MotionPreferenceProvider",
    );
  }
  return ctx;
}

/** Non-throwing variant for standalone surfaces/tests outside MotionPreferenceProvider. */
export function useOptionalMotionPreference(): MotionPreferenceContextValue | null {
  return useContext(MotionPreferenceContext);
}
