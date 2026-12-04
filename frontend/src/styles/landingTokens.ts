/**
 * Typed read-only mirror of RELAY Landing Page Redesign V1.0 design tokens
 * (synced 1:1 with `frontend/src/styles/landing.css`).
 *
 * Primarily consumed by programmatic renderers such as the Task 2 Canvas 2D
 * interactive silk hero without introducing global CSS overrides or extra
 * runtime dependencies.
 */

export const LANDING_SCOPE_CLASS = "relay-landing";
export const LANDING_SCOPE_ATTR = "data-relay-surface";
export const LANDING_SCOPE_ATTR_VALUE = "landing";

export const LANDING_COLORS = {
  bg: {
    primary: "#F5F2EA",
    secondary: "#EDE9DF",
    elevated: "#FAF8F2",
    subtle: "#E6E1D5",
    sageTint: "#E5EBE2",
    backdrop: "rgba(245, 242, 234, 0.84)",
  },
  text: {
    primary: "#252720",
    secondary: "#4A4D44",
    muted: "#66695F",
    disabled: "#73766C",
    onDark: "#F5F2EA",
  },
  accent: {
    sage: "#788B78",
    sageSoft: "#96A896",
    sageMist: "#C3CFC2",
    sageAccessible: "#445847",
    sageDeep: "#364739",
  },
  grey: {
    muted: "#66695F",
    ornament: "#9A9B92",
  },
  border: {
    subtle: "#E3DFD4",
    default: "#D2CCC0",
    interactive: "#74786E",
    sage: "#B6C4B6",
  },
  interactive: {
    primary: "#252720",
    primaryHover: "#364739",
    primaryActive: "#2E3D31",
    forest: "#243B35",
    forestHover: "#1B2E29",
    forestActive: "#162521",
    secondaryBg: "#FAF8F2",
    secondaryHover: "#EDE9DF",
    focusRing: "#364739",
  },
  status: {
    error: "#9E2B25",
    errorBg: "#F7EBE9",
    warning: "#824B05",
    warningBg: "#F5EFE0",
    success: "#2C5942",
    successBg: "#E8F1EB",
  },
} as const;

export const LANDING_TYPOGRAPHY = {
  fonts: {
    serif: '"Newsreader", Georgia, "Times New Roman", serif',
    sans: '"IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
    mono: '"IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, monospace',
  },
  roles: {
    display: {
      fontFamily: "serif",
      weight: 400,
      size: "clamp(2.375rem, 4.6vw, 4.25rem)",
      lineHeight: 1.08,
      letterSpacing: "-0.025em",
    },
    headline: {
      fontFamily: "serif",
      weight: 500,
      size: "clamp(1.625rem, 2.5vw, 2.25rem)",
      lineHeight: 1.18,
      letterSpacing: "-0.018em",
    },
    subheadline: {
      fontFamily: "serif",
      weight: 400,
      size: "clamp(1.1875rem, 1.5vw, 1.375rem)",
      lineHeight: 1.3,
      letterSpacing: "-0.01em",
    },
    bodyLg: {
      fontFamily: "sans",
      weight: 400,
      size: "clamp(1rem, 1.15vw, 1.125rem)",
      lineHeight: 1.65,
      letterSpacing: "-0.005em",
    },
    body: {
      fontFamily: "sans",
      weight: 400,
      size: "0.9375rem",
      lineHeight: 1.62,
      letterSpacing: "0",
    },
    label: {
      fontFamily: "sans",
      weight: 500,
      size: "0.75rem",
      lineHeight: 1.35,
      letterSpacing: "0.02em",
    },
    nav: {
      fontFamily: "sans",
      weight: 500,
      size: "0.875rem",
      lineHeight: 1.2,
      letterSpacing: "0.01em",
    },
    mono: {
      fontFamily: "mono",
      weight: 400,
      size: "0.6875rem",
      lineHeight: 1.45,
      letterSpacing: "0.06em",
    },
  },
} as const;

export const LANDING_LAYOUT = {
  guttersPx: {
    mobile: 20,
    tablet: 40,
    desktop: 64,
  },
  maxWidthsPx: {
    form: 400,
    narrow: 640,
    content: 1088,
    wide: 1360,
  },
  navHeightPx: {
    mobile: 64,
    desktop: 72,
  },
  buttonHeightsPx: {
    sm: 36,
    md: 44,
    lg: 50,
  },
  inputHeightPx: 44,
  radiiPx: {
    sm: 4,
    md: 8,
    lg: 12,
    pill: 9999,
  },
} as const;

export const LANDING_MOTION = {
  easeEditorial: [0.22, 1, 0.36, 1] as const,
  durationsMs: {
    fast: 160,
    base: 260,
    slow: 480,
  },
  entranceSec: {
    backgroundStart: 0,
    silkDelay: 0.2,
    silkDuration: 1.0,
    logoDelay: 0.8,
    logoDuration: 0.6,
    signInDelay: 1.1,
    signInDuration: 0.6,
    headlineLine1Delay: 1.7,
    headlineLine1Duration: 0.85,
    headlineLine2Delay: 2.7,
    headlineLine2WordStagger: 0.18,
    headlineLine2WordDuration: 0.78,
    ctaDelay: 4.0,
    ctaDuration: 0.85,
    totalApproxDuration: 4.85,
  },
  loginEntranceSec: {
    backgroundStart: 0,
    silkDelay: 0.12,
    silkDuration: 0.75,
    brandDelay: 0.25,
    brandDuration: 0.45,
    headlineDelay: 0.45,
    headlineDuration: 0.65,
    supportingDelay: 0.75,
    supportingDuration: 0.55,
    panelDelay: 0.9,
    panelDuration: 0.55,
    emailDelay: 1.05,
    passwordDelay: 1.25,
    fieldDuration: 0.48,
    submitDelay: 1.5,
    submitDuration: 0.52,
    totalApproxDuration: 2.02,
  },
} as const;
