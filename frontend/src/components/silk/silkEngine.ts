import { LANDING_COLORS } from "../../styles/landingTokens.ts";

export type SilkHeroVariant = "hero" | "backdrop";
export type SilkTierName = "desktop" | "tablet" | "mobile";
export type SilkDepthLayer = 0 | 1 | 2;

export interface SilkTierConfig {
  name: SilkTierName;
  strandCount: number;
  segmentCount: number;
  branchCount: number;
  branchSegmentCount: number;
  hubCount: number;
  particleCount: number;
  intersectionNodeCount: number;
  networkEdgeCount: number;
  pointerEdgeCount: number;
  pulseCount: number;
  maxDpr: number;
  maxConnectionDist: number;
  maxHubBridgeDist: number;
  maxConnectionsPerParticle: number;
}

export interface SilkStrand {
  layer: SilkDepthLayer;
  ribbon: 0 | 1 | 2 | 3;
  bandCenter: number;
  color: string;
  baseAlpha: number;
  lineWidth: number;
  yStart: number;
  yEnd: number;
  arcAmp: number;
  freq1: number;
  freq2: number;
  freq3: number;
  speed1: number;
  speed2: number;
  speed3: number;
  phase1: number;
  phase2: number;
  phase3: number;
  ribbonPhase: number;
  amp1: number;
  amp2: number;
  amp3: number;
  ampX: number;
  depthWeight: number;
  xs: Float32Array;
  ys: Float32Array;
}

export interface SilkBranch {
  layer: SilkDepthLayer;
  srcStrandIndex: number;
  dstStrandIndex: number;
  uStart: number;
  uEnd: number;
  bowAmp: number;
  bowSign: -1 | 1;
  color: string;
  baseAlpha: number;
  minAlphaFactor: number;
  lineWidth: number;
  isTemporaryBridge: boolean;
  cycleDuration: number;
  cyclePhase: number;
  currentAlpha: number;
  xs: Float32Array;
  ys: Float32Array;
}

export interface SilkNetworkHub {
  id: number;
  layer: SilkDepthLayer;
  strandIndex: number;
  uAnchor: number;
  yTargetNorm: number;
  perpOffset: number;
  driftAmp: number;
  driftSpeed: number;
  driftPhase: number;
  baseRadius: number;
  targetConnections: number;
  activityPhase: number;
  activitySpeed: number;
  color: string;
  x: number;
  y: number;
  activity: number;
  boost: number;
}

export interface SilkParticle {
  strandIndex: number;
  hubIndex: number;
  isHubSatellite: boolean;
  uBase: number;
  uSpeed: number;
  perpOffset: number;
  driftAmp: number;
  driftSpeed: number;
  driftPhase: number;
  radius: number;
  color: string;
  baseAlpha: number;
  layer: SilkDepthLayer;
  x: number;
  y: number;
  boost: number;
}

export interface SilkIntersectionNode {
  strandAIndex: number;
  strandBIndex: number;
  uHint: number;
  radius: number;
  color: string;
  baseAlpha: number;
  layer: SilkDepthLayer;
  x: number;
  y: number;
  boost: number;
  clusterStrength: number;
}

export interface SilkNetworkNodeView {
  kind: "hub" | "particle" | "intersection";
  layer: SilkDepthLayer;
  hubIndex: number;
  x: number;
  y: number;
  boost: number;
}

export interface SilkNetworkEdge {
  active: boolean;
  isHubBridge: boolean;
  layer: SilkDepthLayer;
  nodeA: number;
  nodeB: number;
  age: number;
  lifetime: number;
  maxAlpha: number;
  lineWidth: number;
  curveSign: -1 | 1;
  curveOffset: number;
  color: string;
  currentAlpha: number;
  pulseBoost: number;
  cx: number;
  cy: number;
}

export interface SilkPointerEdge {
  active: boolean;
  nodeA: number;
  nodeB: number;
  alpha: number;
  cx: number;
  cy: number;
}

export interface SilkInformationPulse {
  edgeIndex: number;
  layer: SilkDepthLayer;
  t: number;
  speed: number;
  direction: 1 | -1;
  convoyCount: 1 | 2 | 3;
  convoySpacing: number;
  radius: number;
  baseAlpha: number;
  color: string;
  pointerBoost: number;
}

export interface SilkRipple {
  active: boolean;
  x: number;
  y: number;
  age: number;
  maxAge: number;
  maxRadius: number;
  strength: number;
}

export interface SilkPointerState {
  targetX: number;
  targetY: number;
  active: boolean;
  x: number;
  y: number;
  vx: number;
  vy: number;
  influence: number;
}

export interface SilkEngineState {
  width: number;
  height: number;
  dpr: number;
  variant: SilkHeroVariant;
  tier: SilkTierConfig;
  time: number;
  strands: SilkStrand[];
  branches: SilkBranch[];
  hubs: SilkNetworkHub[];
  particles: SilkParticle[];
  intersectionNodes: SilkIntersectionNode[];
  networkNodes: SilkNetworkNodeView[];
  networkEdges: SilkNetworkEdge[];
  pointerEdges: SilkPointerEdge[];
  pulses: SilkInformationPulse[];
  ripples: SilkRipple[];
  nextRippleSlot: number;
  edgeSeedCursor: number;
  pointer: SilkPointerState;
  ambientGlow: CanvasGradient | null;
  secondaryGlow: CanvasGradient | null;
  scratchNearestIndices: Int32Array;
  scratchNearestDistSq: Float32Array;
}

export const STATIC_REFERENCE_TIME = 7.4;
const MAX_RIPPLES = 6;
const TWO_PI = Math.PI * 2;
const MIN_EDGE_DIST_PX = 24;

const PALETTE = {
  background: LANDING_COLORS.bg.primary,
  sage: LANDING_COLORS.accent.sage,
  sageSoft: LANDING_COLORS.accent.sageSoft,
  sageMist: LANDING_COLORS.accent.sageMist,
  charcoal: LANDING_COLORS.text.primary,
  mutedGrey: LANDING_COLORS.grey.ornament,
} as const;

/**
 * Full-canvas asymmetric regional hub anchors: covers top-left, bottom-left,
 * upper-mid, top-right-center, lower-center, mid-right, top-right, and bottom-right
 * so there is no single central convergence point.
 */
const DISTRIBUTED_HUB_BLUEPRINTS: readonly {
  uAnchor: number;
  yNorm: number;
  layer: SilkDepthLayer;
  baseRadius: number;
  targetConnections: number;
}[] = [
  { uAnchor: 0.13, yNorm: 0.19, layer: 1, baseRadius: 2.6, targetConnections: 3 },
  { uAnchor: 0.17, yNorm: 0.81, layer: 1, baseRadius: 2.8, targetConnections: 4 },
  { uAnchor: 0.35, yNorm: 0.38, layer: 2, baseRadius: 2.6, targetConnections: 3 },
  { uAnchor: 0.54, yNorm: 0.16, layer: 0, baseRadius: 2.3, targetConnections: 3 },
  { uAnchor: 0.49, yNorm: 0.74, layer: 1, baseRadius: 2.9, targetConnections: 4 },
  { uAnchor: 0.69, yNorm: 0.47, layer: 2, baseRadius: 2.7, targetConnections: 4 },
  { uAnchor: 0.87, yNorm: 0.22, layer: 1, baseRadius: 2.5, targetConnections: 3 },
  { uAnchor: 0.83, yNorm: 0.82, layer: 1, baseRadius: 2.7, targetConnections: 4 },
];

const MOBILE_HUB_INDICES = [0, 1, 2, 6, 7] as const;
const TABLET_HUB_INDICES = [0, 1, 2, 5, 6, 7] as const;

/** Deterministic PRNG so initial silk & distributed network geometry stay balanced on every mount. */
function createSeededRandom(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function smoothstep01(t: number): number {
  const c = t < 0 ? 0 : t > 1 ? 1 : t;
  return c * c * (3 - 2 * c);
}

function clampNormY(y: number): number {
  return y < 0.06 ? 0.06 : y > 0.94 ? 0.94 : y;
}

/**
 * Selects responsive tier complexity across desktop, tablet, and mobile while
 * scaling connection thresholds cleanly to viewport dimensions and aspect ratios.
 */
export function getResponsiveSilkTier(
  width: number,
  devicePixelRatio = 1,
  height = Math.round(width * 0.65),
): SilkTierConfig {
  const safeDpr =
    Number.isFinite(devicePixelRatio) && devicePixelRatio > 0
      ? devicePixelRatio
      : 1;
  const safeW = Math.max(1, width);
  const safeH = Math.max(1, height);
  const diag = Math.hypot(safeW, safeH);
  const minDim = Math.min(safeW, safeH);

  if (safeW < 640) {
    return {
      name: "mobile",
      strandCount: 12,
      segmentCount: 24,
      branchCount: 5,
      branchSegmentCount: 12,
      hubCount: 5,
      particleCount: 14,
      intersectionNodeCount: 4,
      networkEdgeCount: 18,
      pointerEdgeCount: 3,
      pulseCount: 6,
      maxDpr: Math.min(safeDpr, 1.5),
      maxConnectionDist: Math.max(135, minDim * 0.36),
      maxHubBridgeDist: Math.max(280, diag * 0.44),
      maxConnectionsPerParticle: 2,
    };
  }

  if (safeW < 1024) {
    return {
      name: "tablet",
      strandCount: 16,
      segmentCount: 32,
      branchCount: 8,
      branchSegmentCount: 14,
      hubCount: 6,
      particleCount: 22,
      intersectionNodeCount: 6,
      networkEdgeCount: 30,
      pointerEdgeCount: 5,
      pulseCount: 10,
      maxDpr: Math.min(safeDpr, 1.75),
      maxConnectionDist: Math.max(185, minDim * 0.28),
      maxHubBridgeDist: Math.max(410, diag * 0.41),
      maxConnectionsPerParticle: 2,
    };
  }

  return {
    name: "desktop",
    strandCount: 24,
    segmentCount: 42,
    branchCount: 12,
    branchSegmentCount: 16,
    hubCount: 8,
    particleCount: 32,
    intersectionNodeCount: 9,
    networkEdgeCount: 48,
    pointerEdgeCount: 8,
    pulseCount: 16,
    maxDpr: Math.min(safeDpr, 2),
    maxConnectionDist: Math.max(220, minDim * 0.27),
    maxHubBridgeDist: Math.max(520, diag * 0.38),
    maxConnectionsPerParticle: 3,
  };
}

/**
 * Generates multi-strand flowing silk ribbons stratified uniformly across the full
 * viewport [0.06..0.94] so strands weave as luminous silk currents with no center focal point.
 */
function buildStrands(tier: SilkTierConfig): SilkStrand[] {
  const rand = createSeededRandom(0x52454c41);
  const strands: SilkStrand[] = new Array(tier.strandCount);
  const streamCount =
    tier.name === "desktop" ? 6 : tier.name === "tablet" ? 5 : 4;

  for (let i = 0; i < tier.strandCount; i++) {
    const streamIdx = Math.floor((i * streamCount) / tier.strandCount);
    const streamStart = Math.floor((streamIdx * tier.strandCount) / streamCount);
    const streamEnd = Math.floor(((streamIdx + 1) * tier.strandCount) / streamCount);
    const streamSize = Math.max(1, streamEnd - streamStart);
    const withinIdx = i - streamStart;
    const localFrac = streamSize > 1 ? withinIdx / (streamSize - 1) - 0.5 : 0;

    // Keep stratified uniform vertical coverage across [0.07..0.93] while harmonizing wave phases per ribbon stream
    const bandCenter = clampNormY(0.07 + ((i + 0.5) / tier.strandCount) * 0.86);

    const ribbon = ((streamIdx + (withinIdx % 2 === 0 ? 0 : 1)) % 4) as 0 | 1 | 2 | 3;

    let layer: SilkDepthLayer;
    let color: string;
    let baseAlpha: number;
    let lineWidth: number;
    let depthWeight: number;
    let speedScale: number;

    if (withinIdx % 4 === 0) {
      layer = 0;
      color = streamIdx % 2 === 0 ? PALETTE.sageMist : PALETTE.sageSoft;
      baseAlpha = 0.21 + rand() * 0.11;
      lineWidth = 1.45 + rand() * 0.6;
      depthWeight = 0.38;
      speedScale = 0.68;
    } else if (withinIdx % 3 === 2) {
      layer = 2;
      const isCharcoal = (streamIdx + withinIdx) % 2 === 0;
      color = isCharcoal ? PALETTE.charcoal : PALETTE.mutedGrey;
      baseAlpha = isCharcoal ? 0.16 + rand() * 0.09 : 0.21 + rand() * 0.1;
      lineWidth = isCharcoal ? 0.72 + rand() * 0.22 : 0.82 + rand() * 0.24;
      depthWeight = 1.0;
      speedScale = 1.15;
    } else {
      layer = 1;
      color = (streamIdx + withinIdx) % 3 === 0 ? PALETTE.sageSoft : PALETTE.sage;
      baseAlpha = 0.32 + rand() * 0.16;
      lineWidth = 1.0 + rand() * 0.42;
      depthWeight = 0.72;
      speedScale = 0.96;
    }

    let yStart = bandCenter;
    let yEnd = bandCenter;
    let arcAmp = 0;
    const jitter = (rand() - 0.5) * 0.028;

    if (ribbon === 0) {
      yStart = clampNormY(bandCenter - 0.035 + jitter);
      yEnd = clampNormY(bandCenter + 0.045 - jitter);
      arcAmp = (streamIdx % 2 === 0 ? 1 : -1) * (0.03 + rand() * 0.035);
    } else if (ribbon === 1) {
      const slope = 0.15 + rand() * 0.09;
      yStart = clampNormY(bandCenter + slope * 0.55 + jitter);
      yEnd = clampNormY(bandCenter - slope * 0.55 - jitter);
      arcAmp = (rand() - 0.5) * 0.055;
    } else if (ribbon === 2) {
      const slope = 0.15 + rand() * 0.09;
      yStart = clampNormY(bandCenter - slope * 0.55 + jitter);
      yEnd = clampNormY(bandCenter + slope * 0.55 - jitter);
      arcAmp = (rand() - 0.5) * 0.055;
    } else {
      yStart = clampNormY(bandCenter + (rand() - 0.5) * 0.06);
      yEnd = clampNormY(bandCenter + (rand() - 0.5) * 0.06);
      const bowDirection =
        bandCenter < 0.35 ? -1 : bandCenter > 0.65 ? 1 : streamIdx % 2 === 0 ? -1 : 1;
      arcAmp = bowDirection * (0.075 + rand() * 0.06);
      const midY = (yStart + yEnd) * 0.5 + arcAmp;
      if (midY < 0.055) arcAmp = 0.055 - (yStart + yEnd) * 0.5;
      if (midY > 0.945) arcAmp = 0.945 - (yStart + yEnd) * 0.5;
    }

    const baseFreq = ribbon === 3 ? 3.2 : 3.9;
    const streamBias = (streamIdx % 5) * 0.18;

    strands[i] = {
      layer,
      ribbon,
      bandCenter,
      color,
      baseAlpha,
      lineWidth,
      yStart,
      yEnd,
      arcAmp,
      freq1: baseFreq + streamBias + localFrac * 0.35 + rand() * 0.2,
      freq2: (baseFreq + streamBias) * 1.618 + rand() * 0.25,
      freq3: (baseFreq + streamBias) * 2.414 + rand() * 0.2,
      speed1: (ribbon === 2 ? -1 : 1) * (0.21 + rand() * 0.09) * speedScale,
      speed2: (ribbon === 1 ? 1 : -1) * (0.14 + rand() * 0.07) * speedScale,
      speed3: (0.1 + rand() * 0.06) * speedScale,
      phase1: streamIdx * 1.15 + withinIdx * 0.42 + rand() * 0.25,
      phase2: streamIdx * 0.85 + rand() * TWO_PI,
      phase3: rand() * TWO_PI,
      ribbonPhase: streamIdx * 1.1 + rand() * 0.6,
      amp1: 0.032 + rand() * 0.018,
      amp2: 0.016 + rand() * 0.009,
      amp3: 0.009 + rand() * 0.005,
      ampX: 0.01 + rand() * 0.008,
      depthWeight,
      xs: new Float32Array(tier.segmentCount),
      ys: new Float32Array(tier.segmentCount),
    };
  }

  strands.sort((a, b) => a.layer - b.layer);
  return strands;
}

function sampleBaseStrandY(strand: SilkStrand, u: number): number {
  const bow = Math.sin(Math.PI * u) * strand.arcAmp;
  return strand.yStart + (strand.yEnd - strand.yStart) * smoothstep01(u) + bow;
}

/**
 * Generates curved secondary branches spread across all horizontal & vertical regions
 * so branches split and reconnect in top, middle, bottom, left, center, and right zones.
 */
function buildBranches(
  tier: SilkTierConfig,
  strands: SilkStrand[],
): SilkBranch[] {
  const rand = createSeededRandom(0x4252414e);
  const branches: SilkBranch[] = new Array(tier.branchCount);

  for (let i = 0; i < tier.branchCount; i++) {
    // Stratify branch vertical placement evenly across top -> bottom
    const targetBand = 0.11 + ((i + 0.5) / tier.branchCount) * 0.78;
    // Wide horizontal spans keep branches flowing gracefully along the silk instead of diving steeply
    const uStart = Math.max(
      0.04,
      Math.min(0.64, 0.04 + (((i * 3) % tier.branchCount) / tier.branchCount) * 0.58),
    );
    const uSpan = 0.24 + rand() * 0.14;
    const uEnd = Math.min(0.96, uStart + uSpan);
    const uMid = (uStart + uEnd) * 0.5;

    // Pick source strand closest to targetBand at uStart
    let srcStrandIndex = 0;
    let bestSrcDist = 1e9;
    for (let sIdx = 0; sIdx < strands.length; sIdx++) {
      const d = Math.abs(sampleBaseStrandY(strands[sIdx], uStart) - targetBand);
      if (d < bestSrcDist) {
        bestSrcDist = d;
        srcStrandIndex = sIdx;
      }
    }

    // Pick destination strand from a different trajectory family with a gentle vertical step
    const srcRibbon = strands[srcStrandIndex].ribbon;
    const srcY = sampleBaseStrandY(strands[srcStrandIndex], uMid);
    let dstStrandIndex = (srcStrandIndex + 1) % strands.length;
    let bestDstScore = 1e9;

    for (let sIdx = 0; sIdx < strands.length; sIdx++) {
      if (sIdx === srcStrandIndex) continue;
      if (strands[sIdx].ribbon === srcRibbon) continue;
      const dstY = sampleBaseStrandY(strands[sIdx], uEnd);
      const dy = Math.abs(dstY - srcY);
      // Gentle local silk transition (0.04..0.14) avoids steep vertical jumps on portrait screens
      const score = Math.abs(dy - 0.085);
      if (dy >= 0.035 && score < bestDstScore) {
        bestDstScore = score;
        dstStrandIndex = sIdx;
      }
    }

    const layer: SilkDepthLayer =
      i % 4 === 0 ? 0 : i % 3 === 2 ? 2 : 1;
    const color =
      layer === 0
        ? PALETTE.sageMist
        : layer === 2
          ? i % 2 === 0
            ? PALETTE.charcoal
            : PALETTE.mutedGrey
          : i % 2 === 0
            ? PALETTE.sage
            : PALETTE.sageSoft;

    const isTemporaryBridge = i % 2 === 1;
    branches[i] = {
      layer,
      srcStrandIndex,
      dstStrandIndex,
      uStart,
      uEnd,
      bowAmp: 0.025 + rand() * 0.032,
      bowSign: i % 2 === 0 ? 1 : -1,
      color,
      baseAlpha: layer === 0 ? 0.18 : layer === 2 ? 0.2 : 0.27,
      minAlphaFactor: isTemporaryBridge ? 0.08 : 0.54,
      lineWidth: layer === 0 ? 1.05 : layer === 2 ? 0.65 : 0.85,
      isTemporaryBridge,
      cycleDuration: 8.5 + rand() * 6.5,
      cyclePhase: rand() * TWO_PI,
      currentAlpha: 0.2,
      xs: new Float32Array(tier.branchSegmentCount),
      ys: new Float32Array(tier.branchSegmentCount),
    };
  }

  return branches;
}

function buildHubs(
  tier: SilkTierConfig,
  strands: SilkStrand[],
): SilkNetworkHub[] {
  const rand = createSeededRandom(0x48554253);
  const count = Math.min(tier.hubCount, DISTRIBUTED_HUB_BLUEPRINTS.length);
  const hubs: SilkNetworkHub[] = new Array(count);

  for (let i = 0; i < count; i++) {
    const bpIdx =
      count === MOBILE_HUB_INDICES.length
        ? MOBILE_HUB_INDICES[i]
        : count === TABLET_HUB_INDICES.length
          ? TABLET_HUB_INDICES[i]
          : i;
    const bp = DISTRIBUTED_HUB_BLUEPRINTS[bpIdx];

    let bestStrand = 0;
    let bestDist = 1e9;
    for (let sIdx = 0; sIdx < strands.length; sIdx++) {
      const sy = sampleBaseStrandY(strands[sIdx], bp.uAnchor);
      const d = Math.abs(sy - bp.yNorm);
      if (d < bestDist) {
        bestDist = d;
        bestStrand = sIdx;
      }
    }

    const layer = bp.layer;
    const color =
      layer === 0
        ? PALETTE.sageSoft
        : layer === 2
          ? PALETTE.charcoal
          : PALETTE.sage;

    hubs[i] = {
      id: i,
      layer,
      strandIndex: bestStrand,
      uAnchor: bp.uAnchor,
      yTargetNorm: bp.yNorm,
      perpOffset: (rand() - 0.5) * 10,
      driftAmp: 3 + rand() * 4.5,
      driftSpeed: 0.22 + rand() * 0.2,
      driftPhase: rand() * TWO_PI,
      baseRadius: bp.baseRadius,
      targetConnections: bp.targetConnections,
      activityPhase: (i / Math.max(1, count)) * TWO_PI,
      activitySpeed: 0.28 + rand() * 0.22,
      color,
      x: 0,
      y: 0,
      activity: 0.7,
      boost: 0,
    };
  }

  return hubs;
}

function buildParticles(
  tier: SilkTierConfig,
  strands: SilkStrand[],
  hubs: SilkNetworkHub[],
): SilkParticle[] {
  const rand = createSeededRandom(0x494e5445);
  const particles: SilkParticle[] = new Array(tier.particleCount);
  const hubCount = Math.max(1, hubs.length);

  for (let i = 0; i < tier.particleCount; i++) {
    // Distribute satellites evenly around all distributed hubs across all regions,
    // plus long-range travelers across every vertical band
    const isHubSatellite = i % 3 !== 0;
    const hubIndex = i % hubCount;
    const hub = hubs[hubIndex];
    const strandIndex = isHubSatellite
      ? hub.strandIndex
      : i % strands.length;

    const uBase = isHubSatellite
      ? Math.max(0.05, Math.min(0.95, hub.uAnchor + (rand() - 0.5) * 0.14))
      : 0.06 + ((i + 0.35) / tier.particleCount) * 0.88;

    const uSpeed = isHubSatellite
      ? (i % 2 === 0 ? 1 : -1) * (0.002 + rand() * 0.004)
      : (i % 2 === 0 ? 1 : -1) * (0.011 + rand() * 0.012);

    const layer: SilkDepthLayer = isHubSatellite
      ? hub.layer
      : strands[strandIndex].layer;

    const colorRoll = i % 5;
    const color =
      layer === 2 && colorRoll === 0
        ? PALETTE.charcoal
        : layer === 0
          ? PALETTE.sageMist
          : colorRoll <= 2
            ? PALETTE.sage
            : colorRoll === 3
              ? PALETTE.mutedGrey
              : PALETTE.sageSoft;

    particles[i] = {
      strandIndex,
      hubIndex,
      isHubSatellite,
      uBase,
      uSpeed,
      perpOffset: isHubSatellite ? (rand() - 0.5) * 40 : (rand() - 0.5) * 18,
      driftAmp: isHubSatellite ? 6 + rand() * 9 : 4 + rand() * 7,
      driftSpeed: 0.3 + rand() * 0.35,
      driftPhase: rand() * TWO_PI,
      radius: layer === 2 ? 1.48 + rand() * 0.5 : 1.15 + rand() * 0.65,
      color,
      baseAlpha: layer === 0 ? 0.34 : layer === 2 ? 0.54 : 0.48,
      layer,
      x: 0,
      y: 0,
      boost: 0,
    };
  }

  return particles;
}

/**
 * Selects strand-crossing intersection pairs whose actual baseline crossings
 * distribute across left/center/right and top/middle/bottom regions.
 */
function buildIntersectionNodes(
  tier: SilkTierConfig,
  strands: SilkStrand[],
): SilkIntersectionNode[] {
  const rand = createSeededRandom(0x43524f53);
  const candidates: { a: number; b: number; u: number; y: number }[] = [];
  const samples = 24;

  for (let a = 0; a < strands.length; a++) {
    for (let b = a + 1; b < strands.length; b++) {
      if (strands[a].ribbon === strands[b].ribbon) continue;
      for (let k = 1; k < samples - 1; k++) {
        const u0 = 0.08 + (k / samples) * 0.84;
        const u1 = 0.08 + ((k + 1) / samples) * 0.84;
        const d0 = sampleBaseStrandY(strands[a], u0) - sampleBaseStrandY(strands[b], u0);
        const d1 = sampleBaseStrandY(strands[a], u1) - sampleBaseStrandY(strands[b], u1);
        if ((d0 <= 0 && d1 >= 0) || (d0 >= 0 && d1 <= 0)) {
          const frac = Math.abs(d0) / (Math.abs(d0) + Math.abs(d1) + 1e-6);
          const uCross = u0 + (u1 - u0) * frac;
          const yCross = sampleBaseStrandY(strands[a], uCross);
          candidates.push({ a, b, u: uCross, y: yCross });
          break;
        }
      }
    }
  }

  const count = Math.min(tier.intersectionNodeCount, Math.max(1, candidates.length));
  const nodes: SilkIntersectionNode[] = new Array(count);

  if (candidates.length === 0) {
    nodes[0] = {
      strandAIndex: 0,
      strandBIndex: Math.min(1, strands.length - 1),
      uHint: 0.5,
      radius: 1.7,
      color: PALETTE.sage,
      baseAlpha: 0.5,
      layer: 1,
      x: 0,
      y: 0,
      boost: 0,
      clusterStrength: 0,
    };
    return nodes;
  }

  // Greedy max-min dispersion selects crossings spread across the entire canvas
  const chosen: number[] = [0];
  while (chosen.length < count) {
    let bestIdx = 0;
    let bestMinDist = -1;
    for (let c = 0; c < candidates.length; c++) {
      if (chosen.includes(c)) continue;
      let minDist = 1e9;
      for (const prevIdx of chosen) {
        const dx = candidates[c].u - candidates[prevIdx].u;
        const dy = candidates[c].y - candidates[prevIdx].y;
        const d = dx * dx + dy * dy;
        if (d < minDist) minDist = d;
      }
      if (minDist > bestMinDist) {
        bestMinDist = minDist;
        bestIdx = c;
      }
    }
    chosen.push(bestIdx);
  }

  for (let i = 0; i < count; i++) {
    const pick = candidates[chosen[i % chosen.length]];
    const layer: SilkDepthLayer = i % 3 === 2 ? 2 : i % 4 === 0 ? 0 : 1;
    const isCharcoal = layer === 2 && i % 2 === 0;
    nodes[i] = {
      strandAIndex: pick.a,
      strandBIndex: pick.b,
      uHint: pick.u,
      radius: layer === 2 ? 1.8 + rand() * 0.35 : 1.55 + rand() * 0.45,
      color: isCharcoal
        ? PALETTE.charcoal
        : layer === 0
          ? PALETTE.sageSoft
          : i % 2 === 0
            ? PALETTE.sage
            : PALETTE.mutedGrey,
      baseAlpha: layer === 0 ? 0.36 : isCharcoal ? 0.5 : 0.54,
      layer,
      x: 0,
      y: 0,
      boost: 0,
      clusterStrength: 0,
    };
  }

  return nodes;
}

function buildNetworkNodeViews(
  hubs: SilkNetworkHub[],
  particles: SilkParticle[],
  intersectionNodes: SilkIntersectionNode[],
): SilkNetworkNodeView[] {
  const total = hubs.length + particles.length + intersectionNodes.length;
  const views: SilkNetworkNodeView[] = new Array(total);
  let idx = 0;

  for (let i = 0; i < hubs.length; i++) {
    views[idx++] = {
      kind: "hub",
      layer: hubs[i].layer,
      hubIndex: i,
      x: 0,
      y: 0,
      boost: 0,
    };
  }
  for (let i = 0; i < particles.length; i++) {
    views[idx++] = {
      kind: "particle",
      layer: particles[i].layer,
      hubIndex: particles[i].hubIndex,
      x: 0,
      y: 0,
      boost: 0,
    };
  }
  for (let i = 0; i < intersectionNodes.length; i++) {
    views[idx++] = {
      kind: "intersection",
      layer: intersectionNodes[i].layer,
      hubIndex: -1,
      x: 0,
      y: 0,
      boost: 0,
    };
  }
  return views;
}

function buildNetworkEdges(tier: SilkTierConfig): SilkNetworkEdge[] {
  const rand = createSeededRandom(0x4e455457);
  const edges: SilkNetworkEdge[] = new Array(tier.networkEdgeCount);
  const bridgeBudget = Math.max(
    tier.hubCount + 2,
    Math.floor(tier.networkEdgeCount * 0.34),
  );

  for (let i = 0; i < tier.networkEdgeCount; i++) {
    const isHubBridge = i < bridgeBudget;
    const lifetime = isHubBridge ? 7.4 + rand() * 5.6 : 4.8 + rand() * 4.8;
    const isStraightish = !isHubBridge && i % 3 === 0;
    const layer: SilkDepthLayer = isHubBridge
      ? i % 3 === 0
        ? 2
        : 1
      : i % 5 === 0
        ? 0
        : i % 4 === 3
          ? 2
          : 1;

    const color =
      layer === 0
        ? PALETTE.sageMist
        : layer === 2
          ? i % 2 === 0
            ? PALETTE.charcoal
            : PALETTE.mutedGrey
          : i % 3 === 0
            ? PALETTE.sageSoft
            : PALETTE.sage;

    edges[i] = {
      active: false,
      isHubBridge,
      layer,
      nodeA: 0,
      nodeB: 0,
      age: rand() * lifetime,
      lifetime,
      maxAlpha:
        layer === 0
          ? 0.09 + rand() * 0.05
          : isHubBridge
            ? 0.16 + rand() * 0.08
            : 0.13 + rand() * 0.09,
      lineWidth: layer === 0 ? 0.48 : layer === 2 ? 0.78 : 0.65,
      curveSign: i % 2 === 0 ? 1 : -1,
      curveOffset: isHubBridge
        ? 0.075 + rand() * 0.075
        : isStraightish
          ? 0.015 + rand() * 0.02
          : 0.055 + rand() * 0.07,
      color,
      currentAlpha: 0,
      pulseBoost: 0,
      cx: 0,
      cy: 0,
    };
  }

  return edges;
}

function buildPointerEdges(tier: SilkTierConfig): SilkPointerEdge[] {
  const edges: SilkPointerEdge[] = new Array(tier.pointerEdgeCount);
  for (let i = 0; i < tier.pointerEdgeCount; i++) {
    edges[i] = {
      active: false,
      nodeA: 0,
      nodeB: 0,
      alpha: 0,
      cx: 0,
      cy: 0,
    };
  }
  return edges;
}

function buildInformationPulses(
  tier: SilkTierConfig,
): SilkInformationPulse[] {
  const rand = createSeededRandom(0x50554c53);
  const pulses: SilkInformationPulse[] = new Array(tier.pulseCount);

  for (let i = 0; i < tier.pulseCount; i++) {
    const layer: SilkDepthLayer = i % 4 === 0 ? 2 : i % 5 === 4 ? 0 : 1;
    const convoyCount: 1 | 2 | 3 =
      i % 5 === 0 ? 3 : i % 2 === 0 ? 2 : 1;

    const color =
      layer === 2
        ? PALETTE.charcoal
        : layer === 0
          ? PALETTE.sageSoft
          : PALETTE.sage;

    pulses[i] = {
      edgeIndex: i % Math.max(1, tier.networkEdgeCount),
      layer,
      t: rand(),
      speed: (layer === 2 ? 0.24 : layer === 0 ? 0.14 : 0.19) + rand() * 0.13,
      direction: i % 2 === 0 ? 1 : -1,
      convoyCount,
      convoySpacing: 0.036 + rand() * 0.014,
      radius: layer === 2 ? 1.45 + rand() * 0.45 : 1.1 + rand() * 0.55,
      baseAlpha: layer === 0 ? 0.36 : layer === 2 ? 0.68 : 0.56,
      color,
      pointerBoost: 0,
    };
  }

  return pulses;
}

function createRipplePool(): SilkRipple[] {
  const pool: SilkRipple[] = new Array(MAX_RIPPLES);
  for (let i = 0; i < MAX_RIPPLES; i++) {
    pool[i] = {
      active: false,
      x: 0,
      y: 0,
      age: 0,
      maxAge: 1.8,
      maxRadius: 240,
      strength: 24,
    };
  }
  return pool;
}

function updateCachedGradients(
  state: SilkEngineState,
  ctx?: CanvasRenderingContext2D | null,
): void {
  if (!ctx || state.width <= 0 || state.height <= 0) {
    state.ambientGlow = null;
    state.secondaryGlow = null;
    return;
  }

  // Balanced off-center subtle paper washes so illumination spans the entire canvas evenly
  const r1 = Math.max(state.width, state.height) * 0.58;
  const g1 = ctx.createRadialGradient(
    state.width * 0.18,
    state.height * 0.24,
    0,
    state.width * 0.18,
    state.height * 0.24,
    r1,
  );
  g1.addColorStop(0, "rgba(195, 207, 194, 0.2)");
  g1.addColorStop(0.55, "rgba(229, 235, 226, 0.08)");
  g1.addColorStop(1, "rgba(245, 242, 234, 0)");
  state.ambientGlow = g1;

  const r2 = Math.max(state.width, state.height) * 0.58;
  const g2 = ctx.createRadialGradient(
    state.width * 0.82,
    state.height * 0.76,
    0,
    state.width * 0.82,
    state.height * 0.76,
    r2,
  );
  g2.addColorStop(0, "rgba(150, 168, 150, 0.14)");
  g2.addColorStop(0.6, "rgba(237, 233, 223, 0.08)");
  g2.addColorStop(1, "rgba(245, 242, 234, 0)");
  state.secondaryGlow = g2;
}

function edgePairAlreadyAssigned(
  edges: SilkNetworkEdge[],
  skipEdgeIndex: number,
  a: number,
  b: number,
): boolean {
  for (let i = 0; i < edges.length; i++) {
    if (i === skipEdgeIndex) continue;
    const e = edges[i];
    if (!e.active) continue;
    if ((e.nodeA === a && e.nodeB === b) || (e.nodeA === b && e.nodeB === a)) {
      return true;
    }
  }
  return false;
}

function assignNetworkEdgePair(
  state: SilkEngineState,
  edgeIndex: number,
): boolean {
  const { hubs, networkNodes, networkEdges, tier } = state;
  const nodeCount = networkNodes.length;
  const hubCount = hubs.length;
  if (nodeCount < 2) return false;

  const edge = networkEdges[edgeIndex];
  const minDistSq = MIN_EDGE_DIST_PX * MIN_EDGE_DIST_PX;

  // Mode A: Inter-hub bridges connecting neighboring hubs evenly across perimeter and interior
  if (edge.isHubBridge && hubCount >= 2) {
    const maxBridgeSq = tier.maxHubBridgeDist * tier.maxHubBridgeDist;
    const startHub = state.edgeSeedCursor % hubCount;
    state.edgeSeedCursor = (state.edgeSeedCursor + 3) % 1000003;

    let bestA = -1;
    let bestB = -1;
    let bestScore = -1e9;

    for (let stepA = 0; stepA < hubCount; stepA++) {
      const hA = (startHub + stepA) % hubCount;
      const a = networkNodes[hA];
      for (let hB = 0; hB < hubCount; hB++) {
        if (hB === hA) continue;
        const b = networkNodes[hB];
        const dx = a.x - b.x;
        const dy = a.y - b.y;
        const dSq = dx * dx + dy * dy;
        if (dSq < minDistSq || dSq > maxBridgeSq) continue;
        if (edgePairAlreadyAssigned(networkEdges, edgeIndex, hA, hB)) continue;

        // Flow bridges along horizontal/diagonal silk directions instead of vertical box edges
        const dist = Math.sqrt(dSq);
        const horizRatio = Math.abs(dx) / Math.max(1, dist);
        if (horizRatio < 0.35 && state.width >= state.height) continue;

        const distNorm = 1 - dist / tier.maxHubBridgeDist;
        const activityBonus = (hubs[hA].activity + hubs[hB].activity) * 0.15;
        const score = distNorm + horizRatio * 0.3 + activityBonus;
        if (score > bestScore) {
          bestScore = score;
          bestA = hA;
          bestB = hB;
        }
      }
      if (bestA >= 0) break;
    }

    if (bestA >= 0 && bestB >= 0) {
      edge.active = true;
      edge.nodeA = bestA;
      edge.nodeB = bestB;
      return true;
    }
  }

  // Mode B: Regional cluster connections spread uniformly across all nodes/hubs
  const maxDistSq = tier.maxConnectionDist * tier.maxConnectionDist;
  let bestA = -1;
  let bestB = -1;
  let bestScore = -1;

  const startOffset = state.edgeSeedCursor % nodeCount;
  state.edgeSeedCursor = (state.edgeSeedCursor + 5) % 1000003;

  const anchorSampleLimit = Math.min(nodeCount, 24);
  for (let stepA = 0; stepA < anchorSampleLimit; stepA++) {
    const aIdx = (startOffset + stepA) % nodeCount;
    const a = networkNodes[aIdx];

    for (let bIdx = 0; bIdx < nodeCount; bIdx++) {
      if (bIdx === aIdx) continue;
      const b = networkNodes[bIdx];
      const dx = a.x - b.x;
      const dy = a.y - b.y;
      const dSq = dx * dx + dy * dy;
      if (dSq < minDistSq || dSq > maxDistSq) continue;
      if (edgePairAlreadyAssigned(networkEdges, edgeIndex, aIdx, bIdx)) continue;

      const distNorm = 1 - Math.sqrt(dSq) / tier.maxConnectionDist;
      const sameClusterBonus =
        a.hubIndex >= 0 && a.hubIndex === b.hubIndex ? 0.35 : 0;
      const hubBonus =
        (a.kind === "hub" ? 0.35 : 0) + (b.kind === "hub" ? 0.35 : 0);

      const score = distNorm + sameClusterBonus + hubBonus;
      if (score > bestScore) {
        bestScore = score;
        bestA = aIdx;
        bestB = bIdx;
      }
    }

    if (bestScore > 0.9) break;
  }

  if (bestA >= 0 && bestB >= 0) {
    edge.active = true;
    edge.nodeA = bestA;
    edge.nodeB = bestB;
    return true;
  }

  edge.active = false;
  return false;
}

function seedInitialNetworkEdges(state: SilkEngineState): void {
  const { networkEdges, pulses } = state;
  for (let i = 0; i < networkEdges.length; i++) {
    assignNetworkEdgePair(state, i);
  }
  updateNetworkEdgeGeometry(state);

  for (let p = 0; p < pulses.length; p++) {
    const pulse = pulses[p];
    if (networkEdges.length === 0) continue;
    let assigned = pulse.edgeIndex % networkEdges.length;
    if (p < state.hubs.length && networkEdges[p]?.active) {
      assigned = p;
    } else if (!networkEdges[assigned].active) {
      for (let probe = 0; probe < networkEdges.length; probe++) {
        const candidate = (assigned + probe) % networkEdges.length;
        if (networkEdges[candidate].active) {
          assigned = candidate;
          break;
        }
      }
    }
    pulse.edgeIndex = assigned;
  }
}

export function createSilkEngine(
  width: number,
  height: number,
  devicePixelRatio = 1,
  variant: SilkHeroVariant = "hero",
  ctx?: CanvasRenderingContext2D | null,
): SilkEngineState {
  const safeW = Math.max(1, width);
  const safeH = Math.max(1, height);
  const tier = getResponsiveSilkTier(safeW, devicePixelRatio, safeH);
  const strands = buildStrands(tier);
  const branches = buildBranches(tier, strands);
  const hubs = buildHubs(tier, strands);
  const particles = buildParticles(tier, strands, hubs);
  const intersectionNodes = buildIntersectionNodes(tier, strands);
  const networkNodes = buildNetworkNodeViews(hubs, particles, intersectionNodes);
  const totalNodes = networkNodes.length;

  const state: SilkEngineState = {
    width: safeW,
    height: safeH,
    dpr: tier.maxDpr,
    variant,
    tier,
    time: STATIC_REFERENCE_TIME,
    strands,
    branches,
    hubs,
    particles,
    intersectionNodes,
    networkNodes,
    networkEdges: buildNetworkEdges(tier),
    pointerEdges: buildPointerEdges(tier),
    pulses: buildInformationPulses(tier),
    ripples: createRipplePool(),
    nextRippleSlot: 0,
    edgeSeedCursor: 0,
    pointer: {
      targetX: safeW * 0.5,
      targetY: safeH * 0.5,
      active: false,
      x: safeW * 0.5,
      y: safeH * 0.5,
      vx: 0,
      vy: 0,
      influence: 0,
    },
    ambientGlow: null,
    secondaryGlow: null,
    scratchNearestIndices: new Int32Array(Math.max(8, totalNodes)),
    scratchNearestDistSq: new Float32Array(Math.max(8, totalNodes)),
  };

  updateCachedGradients(state, ctx);
  computeGeometry(state);
  seedInitialNetworkEdges(state);
  return state;
}

export function resizeSilkEngine(
  state: SilkEngineState,
  width: number,
  height: number,
  devicePixelRatio = 1,
  ctx?: CanvasRenderingContext2D | null,
): void {
  const safeW = Math.max(1, width);
  const safeH = Math.max(1, height);
  const nextTier = getResponsiveSilkTier(safeW, devicePixelRatio, safeH);
  const tierChanged = nextTier.name !== state.tier.name;

  state.width = safeW;
  state.height = safeH;
  state.dpr = nextTier.maxDpr;
  state.tier = nextTier;

  if (tierChanged) {
    state.strands = buildStrands(nextTier);
    state.branches = buildBranches(nextTier, state.strands);
    state.hubs = buildHubs(nextTier, state.strands);
    state.particles = buildParticles(nextTier, state.strands, state.hubs);
    state.intersectionNodes = buildIntersectionNodes(nextTier, state.strands);
    state.networkNodes = buildNetworkNodeViews(
      state.hubs,
      state.particles,
      state.intersectionNodes,
    );
    state.networkEdges = buildNetworkEdges(nextTier);
    state.pointerEdges = buildPointerEdges(nextTier);
    state.pulses = buildInformationPulses(nextTier);
    state.scratchNearestIndices = new Int32Array(
      Math.max(8, state.networkNodes.length),
    );
    state.scratchNearestDistSq = new Float32Array(
      Math.max(8, state.networkNodes.length),
    );
  }

  updateCachedGradients(state, ctx);
  computeGeometry(state);
  if (tierChanged) {
    seedInitialNetworkEdges(state);
  } else {
    updateNetworkEdgeGeometry(state);
  }
}

export function setSilkPointer(
  state: SilkEngineState,
  x: number,
  y: number,
): void {
  const p = state.pointer;
  if (!p.active) {
    p.x = x;
    p.y = y;
    p.vx = 0;
    p.vy = 0;
  }
  p.targetX = x;
  p.targetY = y;
  p.active = true;
}

export function clearSilkPointer(state: SilkEngineState): void {
  state.pointer.active = false;
}

export function triggerSilkRipple(
  state: SilkEngineState,
  x: number,
  y: number,
): void {
  const ripple = state.ripples[state.nextRippleSlot];
  state.nextRippleSlot = (state.nextRippleSlot + 1) % MAX_RIPPLES;

  const minDim = Math.min(state.width, state.height);
  ripple.active = true;
  ripple.x = x;
  ripple.y = y;
  ripple.age = 0;
  ripple.maxAge = 1.9;
  ripple.maxRadius = Math.max(160, Math.min(340, minDim * 0.42));
  ripple.strength = state.tier.name === "mobile" ? 18 : 24;
}

export function resetSilkForReducedMotion(state: SilkEngineState): void {
  state.time = STATIC_REFERENCE_TIME;
  state.pointer.active = false;
  state.pointer.influence = 0;
  state.pointer.vx = 0;
  state.pointer.vy = 0;

  for (let i = 0; i < MAX_RIPPLES; i++) {
    state.ripples[i].active = false;
  }
  for (let i = 0; i < state.pointerEdges.length; i++) {
    state.pointerEdges[i].active = false;
    state.pointerEdges[i].alpha = 0;
  }
  for (let i = 0; i < state.networkEdges.length; i++) {
    state.networkEdges[i].pulseBoost = 0;
  }
  for (let i = 0; i < state.pulses.length; i++) {
    state.pulses[i].pointerBoost = 0;
  }

  computeGeometry(state);
  updateNetworkEdgeGeometry(state);

  let visibleEdges = 0;
  for (let i = 0; i < state.networkEdges.length; i++) {
    if (state.networkEdges[i].currentAlpha > 0.02) visibleEdges++;
  }
  if (visibleEdges < Math.floor(state.networkEdges.length * 0.45)) {
    seedInitialNetworkEdges(state);
  }
}

function updateNetworkEdgeGeometry(state: SilkEngineState): void {
  const { hubs, networkNodes, networkEdges, pointerEdges, pointer, tier } =
    state;
  const pCount = networkNodes.length;

  for (let i = 0; i < networkEdges.length; i++) {
    const e = networkEdges[i];
    if (!e.active || e.nodeA >= pCount || e.nodeB >= pCount) {
      e.currentAlpha = 0;
      continue;
    }

    const a = networkNodes[e.nodeA];
    const b = networkNodes[e.nodeB];
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const dist = Math.sqrt(dx * dx + dy * dy);
    const maxLimit = e.isHubBridge
      ? tier.maxHubBridgeDist * 1.28
      : tier.maxConnectionDist * 1.4;

    if (dist > maxLimit || dist < 6) {
      e.currentAlpha = 0;
      continue;
    }

    const progress = e.lifetime > 0 ? e.age / e.lifetime : 0.5;
    let envelope: number;
    if (progress < 0.22) {
      envelope = smoothstep01(progress / 0.22);
    } else if (progress <= 0.72) {
      envelope = 1;
    } else {
      envelope = smoothstep01((1 - progress) / 0.28);
    }

    const softStart = maxLimit * 0.65;
    const distAttenuation =
      dist <= softStart
        ? 1
        : 1 - (dist - softStart) / Math.max(1, maxLimit - softStart);
    const clampedAtten =
      distAttenuation < 0 ? 0 : distAttenuation > 1 ? 1 : distAttenuation;

    let hubActivityWeight = 1;
    if (a.kind === "hub") {
      hubActivityWeight *= 0.65 + 0.5 * hubs[a.hubIndex].activity;
    }
    if (b.kind === "hub") {
      hubActivityWeight *= 0.65 + 0.5 * hubs[b.hubIndex].activity;
    }

    const boostBonus = (a.boost + b.boost) * 0.14 + e.pulseBoost;
    const rawAlpha =
      e.maxAlpha * envelope * clampedAtten * hubActivityWeight + boostBonus;

    e.currentAlpha =
      envelope <= 0.02
        ? 0
        : rawAlpha > 0.34
          ? 0.34
          : rawAlpha;

    const invLen = 1 / dist;
    const nx = -dy * invLen;
    const ny = dx * invLen;
    const offset = dist * e.curveOffset * e.curveSign;
    e.cx = (a.x + b.x) * 0.5 + nx * offset;
    e.cy = (a.y + b.y) * 0.5 + ny * offset;
  }

  const hasPointer = pointer.influence > 0.015;
  if (!hasPointer || pCount < 2) {
    for (let i = 0; i < pointerEdges.length; i++) {
      pointerEdges[i].active = false;
      pointerEdges[i].alpha = 0;
    }
    return;
  }

  const cursorRadius = Math.max(
    130,
    Math.min(280, Math.min(state.width, state.height) * 0.3),
  );
  const cursorRadiusSq = cursorRadius * cursorRadius;
  const nearIdx = state.scratchNearestIndices;
  const nearDist = state.scratchNearestDistSq;
  let nearCount = 0;

  for (let i = 0; i < pCount; i++) {
    const n = networkNodes[i];
    const dx = n.x - pointer.x;
    const dy = n.y - pointer.y;
    const dSq = dx * dx + dy * dy;
    if (dSq <= cursorRadiusSq) {
      nearIdx[nearCount] = i;
      nearDist[nearCount] = dSq;
      nearCount++;
    }
  }

  const maxLocalNodes = Math.min(nearCount, pointerEdges.length + 2);
  for (let i = 0; i < maxLocalNodes; i++) {
    let minPos = i;
    for (let j = i + 1; j < nearCount; j++) {
      if (nearDist[j] < nearDist[minPos]) {
        minPos = j;
      }
    }
    if (minPos !== i) {
      const tmpI = nearIdx[i];
      nearIdx[i] = nearIdx[minPos];
      nearIdx[minPos] = tmpI;
      const tmpD = nearDist[i];
      nearDist[i] = nearDist[minPos];
      nearDist[minPos] = tmpD;
    }
  }

  let edgeSlot = 0;
  for (let i = 0; i < maxLocalNodes && edgeSlot < pointerEdges.length; i++) {
    for (
      let j = i + 1;
      j < maxLocalNodes && edgeSlot < pointerEdges.length;
      j++
    ) {
      const aIndex = nearIdx[i];
      const bIndex = nearIdx[j];
      const a = networkNodes[aIndex];
      const b = networkNodes[bIndex];
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const dist = Math.sqrt(dx * dx + dy * dy);
      if (dist < 18 || dist > cursorRadius * 1.45) continue;

      const pe = pointerEdges[edgeSlot];
      pe.active = true;
      pe.nodeA = aIndex;
      pe.nodeB = bIndex;
      const prox = 1 - dist / (cursorRadius * 1.45);
      pe.alpha = 0.18 * prox * pointer.influence;

      const invLen = 1 / dist;
      const nx = -dy * invLen;
      const ny = dx * invLen;
      const sign = (edgeSlot & 1) === 0 ? 1 : -1;
      pe.cx = (a.x + b.x) * 0.5 + nx * dist * 0.08 * sign;
      pe.cy = (a.y + b.y) * 0.5 + ny * dist * 0.08 * sign;
      edgeSlot++;
    }
  }

  for (let i = edgeSlot; i < pointerEdges.length; i++) {
    pointerEdges[i].active = false;
    pointerEdges[i].alpha = 0;
  }
}

function sampleStrandAtU(
  strand: SilkStrand,
  segCount: number,
  u: number,
): { x: number; y: number } {
  const clamped = u < 0 ? 0 : u > 1 ? 1 : u;
  const scaledIdx = clamped * (segCount - 1);
  const idx0 = Math.floor(scaledIdx);
  const idx1 = idx0 + 1 < segCount ? idx0 + 1 : idx0;
  const frac = scaledIdx - idx0;
  return {
    x: strand.xs[idx0] + (strand.xs[idx1] - strand.xs[idx0]) * frac,
    y: strand.ys[idx0] + (strand.ys[idx1] - strand.ys[idx0]) * frac,
  };
}

function computePointerAndRippleBoost(
  px: number,
  py: number,
  pointer: SilkPointerState,
  twoSigmaSq: number,
  hasPointer: boolean,
  ripples: SilkRipple[],
  hasActiveRipple: boolean,
): number {
  let boost = 0;
  if (hasPointer) {
    const dx = px - pointer.x;
    const dy = py - pointer.y;
    const distSq = dx * dx + dy * dy;
    if (distSq < twoSigmaSq * 2.5) {
      boost = Math.exp(-distSq / twoSigmaSq) * pointer.influence * 0.42;
    }
  }

  if (hasActiveRipple) {
    for (let r = 0; r < MAX_RIPPLES; r++) {
      const rp = ripples[r];
      if (!rp.active) continue;
      const progress = rp.age / rp.maxAge;
      const inv = 1 - progress;
      const ringRadius = rp.maxRadius * (1 - inv * inv * inv);
      const dist = Math.hypot(px - rp.x, py - rp.y);
      const band = Math.max(40, rp.maxRadius * 0.18);
      const delta = dist - ringRadius;
      if (Math.abs(delta) < band * 2.2) {
        boost += Math.exp(-(delta * delta) / (2 * band * band)) * inv * 0.36;
      }
    }
  }

  return boost > 0.48 ? 0.48 : boost;
}

function computeGeometry(state: SilkEngineState): void {
  const {
    width,
    height,
    time,
    strands,
    branches,
    hubs,
    particles,
    intersectionNodes,
    networkNodes,
    pointer,
    ripples,
  } = state;
  const segCount = state.tier.segmentCount;
  const branchSegCount = state.tier.branchSegmentCount;
  const minDim = Math.min(width, height);
  const pointerRadius = Math.max(150, Math.min(330, minDim * 0.34));
  const twoSigmaSq = 2 * pointerRadius * pointerRadius;
  const hasPointer = pointer.influence > 0.002;

  let hasActiveRipple = false;
  for (let r = 0; r < MAX_RIPPLES; r++) {
    if (ripples[r].active) {
      hasActiveRipple = true;
      break;
    }
  }

  // 1. Evaluate uniformly distributed silk strands
  for (let sIdx = 0; sIdx < strands.length; sIdx++) {
    const s = strands[sIdx];
    const xs = s.xs;
    const ys = s.ys;
    const invSeg = segCount > 1 ? 1 / (segCount - 1) : 1;

    for (let j = 0; j < segCount; j++) {
      const u = j * invSeg;
      const baseX = (-0.08 + 1.16 * u) * width;
      const baseY = sampleBaseStrandY(s, u) * height;

      const p1 = u * s.freq1 + time * s.speed1 + s.phase1;
      const p2 = u * s.freq2 - time * s.speed2 + s.phase2;
      const p3 = u * s.freq3 + time * s.speed3 + s.phase3;

      const fold =
        0.72 + 0.28 * Math.sin(u * Math.PI * 1.35 - time * 0.14 + s.ribbonPhase);

      let px = baseX + Math.sin(p2 * 0.8 + s.phase1) * s.ampX * width;
      let py =
        baseY +
        (Math.sin(p1) * s.amp1 +
          Math.sin(p2) * s.amp2 +
          Math.cos(p3) * s.amp3) *
          fold *
          height;

      if (hasPointer) {
        const dx = px - pointer.x;
        const dy = py - pointer.y;
        const distSq = dx * dx + dy * dy;
        if (distSq < twoSigmaSq * 3.2) {
          const w =
            Math.exp(-distSq / twoSigmaSq) * pointer.influence * s.depthWeight;
          const dist = Math.sqrt(distSq) + 1;
          px += ((dx / dist) * 11 + pointer.vx * 0.022) * w;
          py += ((dy / dist) * 28 + pointer.vy * 0.032) * w;
        }
      }

      if (hasActiveRipple) {
        for (let r = 0; r < MAX_RIPPLES; r++) {
          const rp = ripples[r];
          if (!rp.active) continue;

          const progress = rp.age / rp.maxAge;
          const inv = 1 - progress;
          const ringRadius = rp.maxRadius * (1 - inv * inv * inv);
          const ringFade = inv * inv;
          const dx = px - rp.x;
          const dy = py - rp.y;
          const dist = Math.sqrt(dx * dx + dy * dy);
          const band = Math.max(46, rp.maxRadius * 0.22);
          const delta = dist - ringRadius;

          if (Math.abs(delta) < band * 2.6) {
            const bandWeight = Math.exp(-(delta * delta) / (2 * band * band));
            const crest =
              Math.sin((delta / band) * Math.PI) *
              rp.strength *
              ringFade *
              bandWeight *
              s.depthWeight;
            const invDist = 1 / (dist + 1);
            px += dx * invDist * crest * 0.42;
            py += dy * invDist * crest;
          }
        }
      }

      xs[j] = px;
      ys[j] = py;
    }
  }

  // 2. Evaluate curved branching filaments distributed across all regions
  const invBranchSeg = branchSegCount > 1 ? 1 / (branchSegCount - 1) : 1;
  for (let bIdx = 0; bIdx < branches.length; bIdx++) {
    const br = branches[bIdx];
    const src = strands[br.srcStrandIndex % strands.length];
    const dst = strands[br.dstStrandIndex % strands.length];
    const bxs = br.xs;
    const bys = br.ys;

    const cycleT =
      0.5 + 0.5 * Math.sin((time / br.cycleDuration) * TWO_PI + br.cyclePhase);
    br.currentAlpha =
      br.baseAlpha * (br.minAlphaFactor + (1 - br.minAlphaFactor) * cycleT);

    for (let j = 0; j < branchSegCount; j++) {
      const t = j * invBranchSeg;
      const u = br.uStart + (br.uEnd - br.uStart) * t;
      const blend = smoothstep01(t);

      const scaledIdx = u * (segCount - 1);
      const i0 = Math.floor(scaledIdx);
      const i1 = i0 + 1 < segCount ? i0 + 1 : i0;
      const frac = scaledIdx - i0;

      const sx = src.xs[i0] + (src.xs[i1] - src.xs[i0]) * frac;
      const sy = src.ys[i0] + (src.ys[i1] - src.ys[i0]) * frac;
      const dxPos = dst.xs[i0] + (dst.xs[i1] - dst.xs[i0]) * frac;
      const dyPos = dst.ys[i0] + (dst.ys[i1] - dst.ys[i0]) * frac;

      const arch =
        Math.sin(Math.PI * t) * br.bowAmp * br.bowSign * height;

      bxs[j] = sx + (dxPos - sx) * blend;
      bys[j] = sy + (dyPos - sy) * blend + arch;
    }
  }

  // 3. Evaluate distributed hubs anchored firmly in their assigned viewport regions
  let nodeCursor = 0;
  for (let hIdx = 0; hIdx < hubs.length; hIdx++) {
    const hub = hubs[hIdx];
    const host = strands[hub.strandIndex % strands.length];
    const pos = sampleStrandAtU(host, segCount, hub.uAnchor);

    const driftY =
      Math.sin(time * hub.driftSpeed + hub.driftPhase) * hub.driftAmp;
    const driftX =
      Math.cos(time * hub.driftSpeed * 0.75 + hub.driftPhase) *
      hub.driftAmp *
      0.6;

    const targetY = hub.yTargetNorm * height;
    let hx = pos.x + driftX;
    let hy = pos.y * 0.55 + targetY * 0.45 + hub.perpOffset + driftY;

    const boost = computePointerAndRippleBoost(
      hx,
      hy,
      pointer,
      twoSigmaSq,
      hasPointer,
      ripples,
      hasActiveRipple,
    );

    if (hasPointer && boost > 0.01) {
      const dx = hx - pointer.x;
      const dy = hy - pointer.y;
      const dist = Math.sqrt(dx * dx + dy * dy) + 1;
      hx += (dx / dist) * 6 * boost;
      hy += (dy / dist) * 6 * boost;
    }

    hub.x = hx;
    hub.y = hy;
    hub.boost = boost;
    hub.activity =
      0.45 +
      0.55 *
        (0.5 + 0.5 * Math.sin(time * hub.activitySpeed + hub.activityPhase));

    const nv = networkNodes[nodeCursor++];
    nv.x = hx;
    nv.y = hy;
    nv.boost = boost;
  }

  // 4. Evaluate strand & distributed hub satellite particles
  for (let pIdx = 0; pIdx < particles.length; pIdx++) {
    const pt = particles[pIdx];
    const host = strands[pt.strandIndex % strands.length];
    let u = (pt.uBase + time * pt.uSpeed) % 1;
    if (u < 0) u += 1;

    if (pt.isHubSatellite && hubs.length > 0) {
      const hub = hubs[pt.hubIndex % hubs.length];
      u =
        hub.uAnchor +
        Math.sin(time * pt.driftSpeed * 0.45 + pt.driftPhase) * 0.075;
      if (u < 0.03) u = 0.03;
      if (u > 0.97) u = 0.97;
    }

    const sPos = sampleStrandAtU(host, segCount, u);
    const drift =
      Math.sin(time * pt.driftSpeed + pt.driftPhase) * pt.driftAmp;

    let px = sPos.x + Math.cos(pt.driftPhase + time * 0.18) * 5;
    let py = sPos.y + pt.perpOffset + drift;

    if (pt.isHubSatellite && hubs.length > 0) {
      const hub = hubs[pt.hubIndex % hubs.length];
      px = px * 0.65 + hub.x * 0.35 + Math.cos(pt.driftPhase + time * 0.24) * 18;
      py = py * 0.65 + hub.y * 0.35 + pt.perpOffset * 0.55;
    }

    const boost = computePointerAndRippleBoost(
      px,
      py,
      pointer,
      twoSigmaSq,
      hasPointer,
      ripples,
      hasActiveRipple,
    );

    if (hasPointer && boost > 0.01) {
      const dx = px - pointer.x;
      const dy = py - pointer.y;
      const dist = Math.sqrt(dx * dx + dy * dy) + 1;
      px += (dx / dist) * 5.5 * boost;
      py += (dy / dist) * 5.5 * boost;
    }

    pt.x = px;
    pt.y = py;
    pt.boost = boost;

    const nv = networkNodes[nodeCursor++];
    nv.x = px;
    nv.y = py;
    nv.boost = boost;
  }

  // 5. Evaluate dispersed strand-intersection nodes across all regions
  const invSeg = segCount > 1 ? 1 / (segCount - 1) : 1;
  for (let iIdx = 0; iIdx < intersectionNodes.length; iIdx++) {
    const inode = intersectionNodes[iIdx];
    const sA = strands[inode.strandAIndex % strands.length];
    const sB = strands[inode.strandBIndex % strands.length];
    const ysA = sA.ys;
    const ysB = sB.ys;
    const xsA = sA.xs;
    const xsB = sB.xs;

    let bestX = 0;
    let bestY = 0;
    let bestScore = 1e9;
    let foundCrossing = false;

    for (let j = 1; j < segCount - 2; j++) {
      const d0 = ysA[j] - ysB[j];
      const d1 = ysA[j + 1] - ysB[j + 1];
      if ((d0 <= 0 && d1 >= 0) || (d0 >= 0 && d1 <= 0)) {
        const denom = Math.abs(d0) + Math.abs(d1) + 1e-6;
        const frac = Math.abs(d0) / denom;
        const uCrossing = (j + frac) * invSeg;
        const distToHint = Math.abs(uCrossing - inode.uHint);
        if (distToHint < bestScore) {
          bestScore = distToHint;
          const ax = xsA[j] + (xsA[j + 1] - xsA[j]) * frac;
          const ay = ysA[j] + (ysA[j + 1] - ysA[j]) * frac;
          const bx = xsB[j] + (xsB[j + 1] - xsB[j]) * frac;
          const by = ysB[j] + (ysB[j + 1] - ysB[j]) * frac;
          bestX = (ax + bx) * 0.5;
          bestY = (ay + by) * 0.5;
          foundCrossing = true;
        }
      }
    }

    if (!foundCrossing) {
      const fallbackIdx = Math.max(
        0,
        Math.min(segCount - 1, Math.round(inode.uHint * (segCount - 1))),
      );
      bestX = (xsA[fallbackIdx] + xsB[fallbackIdx]) * 0.5;
      bestY = (ysA[fallbackIdx] + ysB[fallbackIdx]) * 0.5;
    }

    const boost = computePointerAndRippleBoost(
      bestX,
      bestY,
      pointer,
      twoSigmaSq,
      hasPointer,
      ripples,
      hasActiveRipple,
    );

    inode.x = bestX;
    inode.y = bestY;
    inode.boost = boost;

    const nv = networkNodes[nodeCursor++];
    nv.x = bestX;
    nv.y = bestY;
    nv.boost = boost;
  }

  const clusterRadiusSq = 105 * 105;
  for (let iIdx = 0; iIdx < intersectionNodes.length; iIdx++) {
    const inode = intersectionNodes[iIdx];
    let neighbors = 0;
    for (let nIdx = 0; nIdx < networkNodes.length; nIdx++) {
      const nv = networkNodes[nIdx];
      const dx = nv.x - inode.x;
      const dy = nv.y - inode.y;
      const dSq = dx * dx + dy * dy;
      if (dSq > 1 && dSq < clusterRadiusSq) {
        neighbors++;
      }
    }
    inode.clusterStrength = Math.min(1, neighbors / 5);
  }
}

function advanceNetworkEdgesAndPulses(
  state: SilkEngineState,
  dt: number,
): void {
  const { networkEdges, networkNodes, pulses, pointer, tier } = state;
  const decay = Math.exp(-5.5 * dt);

  for (let i = 0; i < networkEdges.length; i++) {
    const e = networkEdges[i];
    e.pulseBoost *= decay;
    if (e.pulseBoost < 0.002) e.pulseBoost = 0;

    let ageStep = dt;
    if (e.active) {
      const a = networkNodes[e.nodeA];
      const b = networkNodes[e.nodeB];
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const dSq = dx * dx + dy * dy;
      const maxSq = e.isHubBridge
        ? tier.maxHubBridgeDist * 1.28 * (tier.maxHubBridgeDist * 1.28)
        : tier.maxConnectionDist * 1.4 * (tier.maxConnectionDist * 1.4);
      if (dSq > maxSq) {
        ageStep = dt * 2.4;
      }
    }

    e.age += ageStep;
    if (e.age >= e.lifetime || !e.active) {
      e.age = 0;
      assignNetworkEdgePair(state, i);
    }
  }

  const edgeCount = networkEdges.length;
  if (edgeCount === 0) return;

  const cursorRadiusSq = 220 * 220;
  const hasPointer = pointer.influence > 0.01;

  for (let pIdx = 0; pIdx < pulses.length; pIdx++) {
    const pulse = pulses[pIdx];
    let host = networkEdges[pulse.edgeIndex % edgeCount];

    if (!host.active || host.currentAlpha <= 0.015) {
      for (let probe = 1; probe < edgeCount; probe++) {
        const candidateIdx = (pulse.edgeIndex + probe) % edgeCount;
        const cand = networkEdges[candidateIdx];
        if (cand.active && cand.currentAlpha > 0.025) {
          pulse.edgeIndex = candidateIdx;
          pulse.t = pulse.direction > 0 ? 0.02 : 0.98;
          host = cand;
          break;
        }
      }
    }

    let pBoost = 0;
    if (hasPointer && host.active) {
      const a = networkNodes[host.nodeA];
      const b = networkNodes[host.nodeB];
      const mx = (a.x + b.x) * 0.5 - pointer.x;
      const my = (a.y + b.y) * 0.5 - pointer.y;
      const dSq = mx * mx + my * my;
      if (dSq < cursorRadiusSq) {
        pBoost = (1 - Math.sqrt(dSq) / 220) * pointer.influence;
      }
    }
    pulse.pointerBoost = pBoost;

    const effectiveSpeed = pulse.speed * (1 + pBoost * 0.45);
    pulse.t += effectiveSpeed * pulse.direction * dt;

    if (host.active && pulse.t > 0.02 && pulse.t < 0.98) {
      const nextBoost = host.pulseBoost + dt * 0.24;
      host.pulseBoost = nextBoost > 0.095 ? 0.095 : nextBoost;
    }

    if (pulse.t >= 1 || pulse.t <= 0) {
      const arrivalNode = pulse.t >= 1 ? host.nodeB : host.nodeA;
      let hopped = false;

      for (let probe = 1; probe < edgeCount; probe++) {
        const candidateIdx = (pulse.edgeIndex + probe) % edgeCount;
        const cand = networkEdges[candidateIdx];
        if (!cand.active || cand.currentAlpha <= 0.02) continue;
        if (cand.nodeA === arrivalNode) {
          pulse.edgeIndex = candidateIdx;
          pulse.direction = 1;
          pulse.t = 0.01;
          hopped = true;
          break;
        }
        if (cand.nodeB === arrivalNode) {
          pulse.edgeIndex = candidateIdx;
          pulse.direction = -1;
          pulse.t = 0.99;
          hopped = true;
          break;
        }
      }

      if (!hopped) {
        pulse.direction = pulse.direction > 0 ? -1 : 1;
        pulse.t = pulse.t >= 1 ? 0.99 : 0.01;
      }
    }
  }
}

export function stepSilkEngine(state: SilkEngineState, rawDtSec: number): void {
  const dt = rawDtSec < 0 ? 0 : rawDtSec > 0.05 ? 0.05 : rawDtSec;
  state.time += dt;

  const p = state.pointer;
  const followAlpha = 1 - Math.exp(-9.5 * dt);
  const prevX = p.x;
  const prevY = p.y;

  if (p.active) {
    p.x += (p.targetX - p.x) * followAlpha;
    p.y += (p.targetY - p.y) * followAlpha;
    const invDt = dt > 0.001 ? 1 / dt : 60;
    const rawVx = (p.x - prevX) * invDt;
    const rawVy = (p.y - prevY) * invDt;
    const cappedVx = Math.max(-420, Math.min(420, rawVx));
    const cappedVy = Math.max(-420, Math.min(420, rawVy));
    p.vx += (cappedVx - p.vx) * (1 - Math.exp(-10 * dt));
    p.vy += (cappedVy - p.vy) * (1 - Math.exp(-10 * dt));
    p.influence += (1 - p.influence) * (1 - Math.exp(-7 * dt));
  } else {
    const decay = Math.exp(-3.4 * dt);
    p.vx *= decay;
    p.vy *= decay;
    p.influence *= decay;
    if (p.influence < 0.001) {
      p.influence = 0;
      p.vx = 0;
      p.vy = 0;
    }
  }

  for (let r = 0; r < MAX_RIPPLES; r++) {
    const rp = state.ripples[r];
    if (!rp.active) continue;
    rp.age += dt;
    if (rp.age >= rp.maxAge) {
      rp.active = false;
    }
  }

  computeGeometry(state);
  advanceNetworkEdgesAndPulses(state, dt);
  updateNetworkEdgeGeometry(state);
}

function drawSpline(
  ctx: CanvasRenderingContext2D,
  xs: Float32Array,
  ys: Float32Array,
  count: number,
): void {
  ctx.beginPath();
  ctx.moveTo(xs[0], ys[0]);
  for (let j = 1; j < count - 1; j++) {
    const midX = (xs[j] + xs[j + 1]) * 0.5;
    const midY = (ys[j] + ys[j + 1]) * 0.5;
    ctx.quadraticCurveTo(xs[j], ys[j], midX, midY);
  }
  ctx.lineTo(xs[count - 1], ys[count - 1]);
  ctx.stroke();
}

export function drawSilkEngine(
  ctx: CanvasRenderingContext2D,
  state: SilkEngineState,
): void {
  const {
    width,
    height,
    strands,
    branches,
    hubs,
    particles,
    intersectionNodes,
    networkNodes,
    networkEdges,
    pointerEdges,
    pulses,
    ripples,
    tier,
  } = state;
  const opacityScale = state.variant === "backdrop" ? 0.74 : 1;

  // 1. Warm Ivory background & subtle off-center paper/sage atmosphere
  ctx.globalAlpha = 1;
  ctx.fillStyle = PALETTE.background;
  ctx.fillRect(0, 0, width, height);

  if (state.ambientGlow) {
    ctx.globalAlpha = opacityScale;
    ctx.fillStyle = state.ambientGlow;
    ctx.fillRect(0, 0, width, height);
  }
  if (state.secondaryGlow) {
    ctx.globalAlpha = opacityScale;
    ctx.fillStyle = state.secondaryGlow;
    ctx.fillRect(0, 0, width, height);
  }

  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  const segCount = tier.segmentCount;
  const branchSegCount = tier.branchSegmentCount;

  // 2. Render strictly in 3 depth layers (0 = Background, 1 = Midground, 2 = Foreground)
  for (let layerIdx = 0; layerIdx < 3; layerIdx++) {
    const layer = layerIdx as SilkDepthLayer;

    // 2a. Silk strands at this depth layer
    for (let sIdx = 0; sIdx < strands.length; sIdx++) {
      const s = strands[sIdx];
      if (s.layer !== layer) continue;
      ctx.strokeStyle = s.color;
      ctx.lineWidth = s.lineWidth;
      ctx.globalAlpha = s.baseAlpha * opacityScale;
      drawSpline(ctx, s.xs, s.ys, segCount);
    }

    // 2b. Curved branching silk transitions at this depth layer
    for (let bIdx = 0; bIdx < branches.length; bIdx++) {
      const br = branches[bIdx];
      if (br.layer !== layer || br.currentAlpha <= 0.01) continue;
      ctx.strokeStyle = br.color;
      ctx.lineWidth = br.lineWidth;
      ctx.globalAlpha = br.currentAlpha * opacityScale;
      drawSpline(ctx, br.xs, br.ys, branchSegCount);
    }

    // 2c. Distributed network edges at this depth layer
    for (let eIdx = 0; eIdx < networkEdges.length; eIdx++) {
      const e = networkEdges[eIdx];
      if (e.layer !== layer || !e.active || e.currentAlpha <= 0.008) continue;
      const a = networkNodes[e.nodeA];
      const b = networkNodes[e.nodeB];
      ctx.strokeStyle = e.color;
      ctx.lineWidth = e.lineWidth;
      ctx.globalAlpha = e.currentAlpha * opacityScale;
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.quadraticCurveTo(e.cx, e.cy, b.x, b.y);
      ctx.stroke();
    }

    // 2d. Temporary pointer-proximity connections on Midground layer
    if (layer === 1) {
      ctx.strokeStyle = PALETTE.sage;
      ctx.lineWidth = 0.74;
      for (let i = 0; i < pointerEdges.length; i++) {
        const pe = pointerEdges[i];
        if (!pe.active || pe.alpha <= 0.008) continue;
        const a = networkNodes[pe.nodeA];
        const b = networkNodes[pe.nodeB];
        ctx.globalAlpha = pe.alpha * opacityScale;
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.quadraticCurveTo(pe.cx, pe.cy, b.x, b.y);
        ctx.stroke();
      }
    }

    // 2e. Information-flow pulses & small convoys travelling between hubs
    for (let pIdx = 0; pIdx < pulses.length; pIdx++) {
      const pulse = pulses[pIdx];
      if (pulse.layer !== layer) continue;
      const host = networkEdges[pulse.edgeIndex];
      if (!host || !host.active || host.currentAlpha <= 0.02) continue;

      const a = networkNodes[host.nodeA];
      const b = networkNodes[host.nodeB];
      const edgeFade = Math.min(
        1,
        host.currentAlpha / Math.max(0.05, host.maxAlpha),
      );

      const tailEnd = pulse.t - pulse.direction * 0.042;
      if (pulse.t > 0.04 && pulse.t < 0.96 && tailEnd > 0 && tailEnd < 1) {
        const inv0 = 1 - pulse.t;
        const x0 =
          inv0 * inv0 * a.x +
          2 * inv0 * pulse.t * host.cx +
          pulse.t * pulse.t * b.x;
        const y0 =
          inv0 * inv0 * a.y +
          2 * inv0 * pulse.t * host.cy +
          pulse.t * pulse.t * b.y;
        const inv1 = 1 - tailEnd;
        const x1 =
          inv1 * inv1 * a.x +
          2 * inv1 * tailEnd * host.cx +
          tailEnd * tailEnd * b.x;
        const y1 =
          inv1 * inv1 * a.y +
          2 * inv1 * tailEnd * host.cy +
          tailEnd * tailEnd * b.y;
        const wakeAlpha =
          (pulse.baseAlpha + pulse.pointerBoost * 0.14) *
          0.32 *
          edgeFade *
          Math.sin(Math.PI * pulse.t) *
          opacityScale;
        if (wakeAlpha > 0.015) {
          ctx.strokeStyle = pulse.color;
          ctx.lineWidth = pulse.radius * 0.72;
          ctx.globalAlpha = wakeAlpha;
          ctx.beginPath();
          ctx.moveTo(x1, y1);
          ctx.lineTo(x0, y0);
          ctx.stroke();
        }
      }

      for (let m = 0; m < pulse.convoyCount; m++) {
        const mt = pulse.t - pulse.direction * m * pulse.convoySpacing;
        if (mt <= 0 || mt >= 1) continue;

        const inv = 1 - mt;
        const px = inv * inv * a.x + 2 * inv * mt * host.cx + mt * mt * b.x;
        const py = inv * inv * a.y + 2 * inv * mt * host.cy + mt * mt * b.y;
        const endTaper = Math.sin(Math.PI * mt);
        const memberScale = m === 0 ? 1 : m === 1 ? 0.72 : 0.48;
        const alpha =
          (pulse.baseAlpha + pulse.pointerBoost * 0.16) *
          edgeFade *
          endTaper *
          memberScale *
          opacityScale;

        if (alpha <= 0.02) continue;
        ctx.globalAlpha = alpha > 0.85 ? 0.85 : alpha;
        ctx.fillStyle = pulse.color;
        ctx.beginPath();
        ctx.arc(
          px,
          py,
          pulse.radius * (m === 0 ? 1 : m === 1 ? 0.8 : 0.65),
          0,
          TWO_PI,
        );
        ctx.fill();
      }
    }

    // 2f. Strand & satellite nodes at this depth layer
    for (let i = 0; i < particles.length; i++) {
      const pt = particles[i];
      if (pt.layer !== layer) continue;
      const alpha = (pt.baseAlpha + pt.boost * 0.55) * opacityScale;
      ctx.globalAlpha = alpha > 0.85 ? 0.85 : alpha;
      ctx.fillStyle = pt.color;
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, pt.radius + pt.boost * 0.7, 0, TWO_PI);
      ctx.fill();
    }

    // 2g. Strand intersection nodes at this depth layer
    for (let i = 0; i < intersectionNodes.length; i++) {
      const inode = intersectionNodes[i];
      if (inode.layer !== layer) continue;
      const alpha =
        (inode.baseAlpha + inode.clusterStrength * 0.14 + inode.boost * 0.5) *
        opacityScale;
      const r = inode.radius + inode.boost * 0.65;

      ctx.globalAlpha = alpha > 0.85 ? 0.85 : alpha;
      ctx.fillStyle = inode.color;
      ctx.beginPath();
      ctx.arc(inode.x, inode.y, r, 0, TWO_PI);
      ctx.fill();

      const haloWeight = inode.clusterStrength * 0.15 + inode.boost * 0.24;
      if (haloWeight > 0.05) {
        ctx.globalAlpha = Math.min(0.24, haloWeight) * opacityScale;
        ctx.strokeStyle = PALETTE.sage;
        ctx.lineWidth = 0.65;
        ctx.beginPath();
        ctx.arc(inode.x, inode.y, r + 3.2, 0, TWO_PI);
        ctx.stroke();
      }
    }

    // 2h. Distributed regional hubs at this depth layer
    for (let hIdx = 0; hIdx < hubs.length; hIdx++) {
      const hub = hubs[hIdx];
      if (hub.layer !== layer) continue;
      const coreAlpha =
        (0.42 + hub.activity * 0.28 + hub.boost * 0.35) * opacityScale;
      const coreRadius = hub.baseRadius + hub.boost * 0.7;

      ctx.globalAlpha = coreAlpha > 0.88 ? 0.88 : coreAlpha;
      ctx.fillStyle = hub.color;
      ctx.beginPath();
      ctx.arc(hub.x, hub.y, coreRadius, 0, TWO_PI);
      ctx.fill();

      const ringAlpha =
        (0.14 + hub.activity * 0.14 + hub.boost * 0.22) * opacityScale;
      ctx.globalAlpha = ringAlpha > 0.36 ? 0.36 : ringAlpha;
      ctx.strokeStyle = PALETTE.sage;
      ctx.lineWidth = 0.72;
      ctx.beginPath();
      ctx.arc(hub.x, hub.y, coreRadius + 3.8 + hub.activity * 1.4, 0, TWO_PI);
      ctx.stroke();
    }
  }

  // 3. Soft expanding click/tap ripple rings
  for (let r = 0; r < MAX_RIPPLES; r++) {
    const rp = ripples[r];
    if (!rp.active) continue;

    const progress = rp.age / rp.maxAge;
    const inv = 1 - progress;
    const radius = rp.maxRadius * (1 - inv * inv * inv);
    const fade = inv * inv * opacityScale;

    ctx.strokeStyle = PALETTE.sage;
    ctx.lineWidth = 1.1;
    ctx.globalAlpha = 0.26 * fade;
    ctx.beginPath();
    ctx.arc(rp.x, rp.y, radius, 0, TWO_PI);
    ctx.stroke();

    if (radius > 16) {
      ctx.strokeStyle = PALETTE.sageMist;
      ctx.lineWidth = 0.9;
      ctx.globalAlpha = 0.2 * fade;
      ctx.beginPath();
      ctx.arc(rp.x, rp.y, radius * 0.68, 0, TWO_PI);
      ctx.stroke();
    }
  }

  ctx.globalAlpha = 1;
}
