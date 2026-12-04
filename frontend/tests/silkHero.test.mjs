import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  STATIC_REFERENCE_TIME,
  clearSilkPointer,
  createSilkEngine,
  drawSilkEngine,
  getResponsiveSilkTier,
  resetSilkForReducedMotion,
  resizeSilkEngine,
  setSilkPointer,
  stepSilkEngine,
  triggerSilkRipple,
} from "../src/components/silk/silkEngine.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SILK_COMPONENT_PATH = path.resolve(
  __dirname,
  "../src/components/SilkHeroCanvas.tsx",
);

function createMockCanvasContext() {
  const counts = {
    fillRect: 0,
    beginPath: 0,
    moveTo: 0,
    quadraticCurveTo: 0,
    lineTo: 0,
    arc: 0,
    stroke: 0,
    fill: 0,
    createRadialGradient: 0,
  };

  return {
    counts,
    globalAlpha: 1,
    fillStyle: "",
    strokeStyle: "",
    lineWidth: 1,
    lineCap: "butt",
    lineJoin: "miter",
    createRadialGradient() {
      counts.createRadialGradient++;
      return { addColorStop() {} };
    },
    fillRect() {
      counts.fillRect++;
    },
    beginPath() {
      counts.beginPath++;
    },
    moveTo() {
      counts.moveTo++;
    },
    quadraticCurveTo() {
      counts.quadraticCurveTo++;
    },
    lineTo() {
      counts.lineTo++;
    },
    arc() {
      counts.arc++;
    },
    stroke() {
      counts.stroke++;
    },
    fill() {
      counts.fill++;
    },
  };
}

/**
 * Measures normalized strand & network density across a 5x4 viewport grid.
 * Detects empty regions, central convergence spikes, and uneven row/col coverage.
 */
function measureSpatialDistribution(engine) {
  const cols = 5;
  const rows = 4;
  const strandSamplesPerCell = Array.from({ length: rows }, () => new Float64Array(cols));
  const uniqueStrandsPerCell = Array.from({ length: rows }, () =>
    Array.from({ length: cols }, () => new Set()),
  );
  const nodesPerCell = Array.from({ length: rows }, () => new Int32Array(cols));

  for (let sIdx = 0; sIdx < engine.strands.length; sIdx++) {
    const s = engine.strands[sIdx];
    for (let j = 0; j < s.xs.length; j++) {
      const nx = s.xs[j] / engine.width;
      const ny = s.ys[j] / engine.height;
      if (nx < 0 || nx >= 1 || ny < 0 || ny >= 1) continue;
      const c = Math.min(cols - 1, Math.max(0, Math.floor(nx * cols)));
      const r = Math.min(rows - 1, Math.max(0, Math.floor(ny * rows)));
      strandSamplesPerCell[r][c] += 1;
      uniqueStrandsPerCell[r][c].add(sIdx);
    }
  }

  for (const node of engine.networkNodes) {
    const nx = node.x / engine.width;
    const ny = node.y / engine.height;
    if (nx < 0 || nx >= 1 || ny < 0 || ny >= 1) continue;
    const c = Math.min(cols - 1, Math.max(0, Math.floor(nx * cols)));
    const r = Math.min(rows - 1, Math.max(0, Math.floor(ny * rows)));
    nodesPerCell[r][c] += 1;
  }

  let emptyCells = 0;
  let totalSamples = 0;
  let maxCellSamples = 0;
  const rowTotals = new Float64Array(rows);
  const colTotals = new Float64Array(cols);
  const uniqueCounts = [];

  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const count = strandSamplesPerCell[r][c];
      const uniq = uniqueStrandsPerCell[r][c].size;
      uniqueCounts.push(uniq);
      if (uniq === 0) emptyCells++;
      totalSamples += count;
      if (count > maxCellSamples) maxCellSamples = count;
      rowTotals[r] += count;
      colTotals[c] += count;
    }
  }

  const meanCellSamples = totalSamples / (rows * cols);
  // Central band: middle column (c=2) across middle rows (r=1,2)
  const centerCellMean = (strandSamplesPerCell[1][2] + strandSamplesPerCell[2][2]) / 2;
  const centerToMeanRatio = centerCellMean / Math.max(1, meanCellSamples);
  const maxToMeanRatio = maxCellSamples / Math.max(1, meanCellSamples);

  const minRowShare = Math.min(...rowTotals) / Math.max(1, totalSamples);
  const maxRowShare = Math.max(...rowTotals) / Math.max(1, totalSamples);
  const minColShare = Math.min(...colTotals) / Math.max(1, totalSamples);
  const maxColShare = Math.max(...colTotals) / Math.max(1, totalSamples);

  return {
    emptyCells,
    meanCellSamples,
    centerToMeanRatio,
    maxToMeanRatio,
    minRowShare,
    maxRowShare,
    minColShare,
    maxColShare,
    uniqueCounts,
    nodesPerCell,
  };
}

test("responsive tiers adapt strands, branches, hubs, nodes, edges, pulses, and DPR across all viewports", () => {
  const viewports = [
    { width: 1440, height: 900, rawDpr: 2, expectedTier: "desktop", expectedDpr: 2 },
    { width: 1366, height: 768, rawDpr: 1, expectedTier: "desktop", expectedDpr: 1 },
    { width: 768, height: 1024, rawDpr: 2, expectedTier: "tablet", expectedDpr: 1.75 },
    { width: 375, height: 812, rawDpr: 3, expectedTier: "mobile", expectedDpr: 1.5 },
    { width: 320, height: 700, rawDpr: 3, expectedTier: "mobile", expectedDpr: 1.5 },
  ];

  for (const vp of viewports) {
    const ctx = createMockCanvasContext();
    const engine = createSilkEngine(vp.width, vp.height, vp.rawDpr, "hero", ctx);

    assert.equal(engine.tier.name, vp.expectedTier);
    assert.equal(engine.dpr, vp.expectedDpr);
    assert.equal(engine.strands.length, engine.tier.strandCount);
    assert.equal(engine.branches.length, engine.tier.branchCount);
    assert.equal(engine.hubs.length, engine.tier.hubCount);
    assert.equal(engine.particles.length, engine.tier.particleCount);
    assert.equal(engine.intersectionNodes.length, engine.tier.intersectionNodeCount);
    assert.equal(
      engine.networkNodes.length,
      engine.tier.hubCount +
        engine.tier.particleCount +
        engine.tier.intersectionNodeCount,
    );

    drawSilkEngine(ctx, engine);
    assert.ok(ctx.counts.stroke >= engine.tier.strandCount);
    assert.ok(
      ctx.counts.fill >=
        engine.tier.hubCount +
          engine.tier.particleCount +
          engine.tier.intersectionNodeCount,
    );
  }

  const desktop = getResponsiveSilkTier(1440, 2, 900);
  const mobile = getResponsiveSilkTier(375, 3, 812);
  assert.ok(mobile.strandCount < desktop.strandCount);
  assert.ok(mobile.branchCount < desktop.branchCount);
  assert.ok(mobile.hubCount < desktop.hubCount);
  assert.ok(mobile.particleCount < desktop.particleCount);
  assert.ok(mobile.networkEdgeCount < desktop.networkEdgeCount);
  assert.ok(mobile.pulseCount < desktop.pulseCount);
  assert.ok(mobile.maxDpr < desktop.maxDpr);
});

test("V4 spatial distribution prevents center convergence and covers full 5x4 viewport grid uniformly across landscape & portrait", () => {
  const viewports = [
    { label: "desktop", width: 1440, height: 900, dpr: 2 },
    { label: "laptop", width: 1366, height: 768, dpr: 1 },
    { label: "tablet", width: 768, height: 1024, dpr: 2 },
    { label: "mobile", width: 375, height: 812, dpr: 3 },
  ];

  for (const vp of viewports) {
    const ctx = createMockCanvasContext();
    const engine = createSilkEngine(vp.width, vp.height, vp.dpr, "hero", ctx);

    // Check at initial state AND after 4 seconds of continuous motion
    for (const phaseLabel of ["initial", "animated"]) {
      if (phaseLabel === "animated") {
        for (let f = 0; f < 240; f++) {
          stepSilkEngine(engine, 1 / 60);
        }
      }

      const metrics = measureSpatialDistribution(engine);
      console.log(
        `[v4-grid] ${vp.label} (${vp.width}x${vp.height}, ${phaseLabel}): empty=${metrics.emptyCells}, centerRatio=${metrics.centerToMeanRatio.toFixed(2)}, maxRatio=${metrics.maxToMeanRatio.toFixed(2)}, rowShare=${(metrics.minRowShare * 100).toFixed(1)}-${(metrics.maxRowShare * 100).toFixed(1)}%`,
      );

      assert.equal(
        metrics.emptyCells,
        0,
        `${vp.label} (${phaseLabel}) must have zero empty cells in 5x4 grid`,
      );
      assert.ok(
        metrics.centerToMeanRatio <= 1.45,
        `${vp.label} (${phaseLabel}) center density ratio (${metrics.centerToMeanRatio.toFixed(2)}) must not excessively concentrate in middle`,
      );
      assert.ok(
        metrics.maxToMeanRatio <= 1.75,
        `${vp.label} (${phaseLabel}) peak cell density ratio (${metrics.maxToMeanRatio.toFixed(2)}) should stay balanced`,
      );
      assert.ok(
        metrics.minRowShare >= 0.14,
        `${vp.label} (${phaseLabel}) top/bottom vertical rows must keep meaningful strand share (${(metrics.minRowShare * 100).toFixed(1)}%)`,
      );
      assert.ok(
        metrics.minColShare >= 0.14,
        `${vp.label} (${phaseLabel}) left/center/right columns must keep meaningful strand share (${(metrics.minColShare * 100).toFixed(1)}%)`,
      );
    }

    // Verify distributed hubs occupy top, bottom, left, and right quadrants (not clustered at center)
    const topHalfHubs = engine.hubs.filter((h) => h.y < vp.height * 0.42).length;
    const bottomHalfHubs = engine.hubs.filter((h) => h.y > vp.height * 0.58).length;
    const leftThirdHubs = engine.hubs.filter((h) => h.x < vp.width * 0.33).length;
    const rightThirdHubs = engine.hubs.filter((h) => h.x > vp.width * 0.67).length;
    assert.ok(topHalfHubs >= 2, `${vp.label} needs hubs in upper canvas`);
    assert.ok(bottomHalfHubs >= 2, `${vp.label} needs hubs in lower canvas`);
    assert.ok(leftThirdHubs >= 2, `${vp.label} needs hubs in left region`);
    assert.ok(rightThirdHubs >= 2, `${vp.label} needs hubs in right region`);
  }
});

test("branching silk bridges distribute across top/mid/bottom and left/center/right without central convergence", () => {
  const ctx = createMockCanvasContext();
  const engine = createSilkEngine(1440, 900, 1, "hero", ctx);

  const strandLayers = new Set(engine.strands.map((s) => s.layer));
  const branchLayers = new Set(engine.branches.map((b) => b.layer));
  assert.equal(strandLayers.size, 3);
  assert.equal(branchLayers.size, 3);

  const branchMidYs = engine.branches.map(
    (b) => b.ys[Math.floor(b.ys.length / 2)] / engine.height,
  );
  const topBranches = branchMidYs.filter((y) => y < 0.35).length;
  const midBranches = branchMidYs.filter((y) => y >= 0.35 && y <= 0.65).length;
  const bottomBranches = branchMidYs.filter((y) => y > 0.65).length;
  assert.ok(topBranches >= 2 && midBranches >= 2 && bottomBranches >= 2);

  for (const branch of engine.branches) {
    assert.notEqual(
      engine.strands[branch.srcStrandIndex].ribbon,
      engine.strands[branch.dstStrandIndex].ribbon,
      "branches should bridge distinct strand families",
    );
  }
});

test("continuous motion advances strands, convoys, inter-hub flow, and subtle edge pass illumination", () => {
  const ctx = createMockCanvasContext();
  const engine = createSilkEngine(1440, 900, 1, "hero", ctx);
  const initialSnapshot = Float32Array.from(engine.strands[0].ys);
  const initialPulseTs = engine.pulses.map((p) => p.t);
  const initialEdgePairs = engine.networkEdges.map((e) => `${e.nodeA}:${e.nodeB}`);

  assert.ok(engine.pulses.some((p) => p.convoyCount > 1));

  let maxDeltaPerFrame = 0;
  let observedEdgeBoost = false;
  for (let f = 0; f < 360; f++) {
    const prevY = engine.strands[0].ys[20];
    stepSilkEngine(engine, 1 / 60);
    const nextY = engine.strands[0].ys[20];
    maxDeltaPerFrame = Math.max(maxDeltaPerFrame, Math.abs(nextY - prevY));
    if (engine.networkEdges.some((e) => e.pulseBoost > 0.01)) {
      observedEdgeBoost = true;
    }
  }

  let changedPoints = 0;
  for (let i = 0; i < initialSnapshot.length; i++) {
    if (Math.abs(engine.strands[0].ys[i] - initialSnapshot[i]) > 0.25) {
      changedPoints++;
    }
  }

  let movedPulses = 0;
  for (let i = 0; i < engine.pulses.length; i++) {
    if (Math.abs(engine.pulses[i].t - initialPulseTs[i]) > 0.01) {
      movedPulses++;
    }
  }

  let reformedEdges = 0;
  for (let i = 0; i < engine.networkEdges.length; i++) {
    const pair = `${engine.networkEdges[i].nodeA}:${engine.networkEdges[i].nodeB}`;
    if (pair !== initialEdgePairs[i]) {
      reformedEdges++;
    }
  }

  assert.ok(changedPoints > 10);
  assert.ok(maxDeltaPerFrame < 4);
  assert.ok(movedPulses > 6);
  assert.ok(observedEdgeBoost);
  assert.ok(reformedEdges > 0);
});

test("pointer interaction forms temporary local connections, activates nearby pulses, and recovers smoothly on leave", () => {
  const ctx = createMockCanvasContext();
  const engine = createSilkEngine(1280, 800, 1, "hero", ctx);

  const targetHub = engine.hubs[2];
  setSilkPointer(engine, targetHub.x, targetHub.y);
  for (let i = 0; i < 30; i++) {
    stepSilkEngine(engine, 1 / 60);
  }
  assert.ok(engine.pointer.influence > 0.9);
  assert.ok(targetHub.boost > 0.1);
  assert.ok(engine.pointerEdges.some((pe) => pe.active && pe.alpha > 0.02));
  assert.ok(engine.pulses.some((p) => p.pointerBoost > 0.05));

  clearSilkPointer(engine);
  for (let i = 0; i < 140; i++) {
    stepSilkEngine(engine, 1 / 60);
  }
  assert.equal(engine.pointer.influence, 0);
  assert.equal(
    engine.pointerEdges.some((pe) => pe.active),
    false,
  );
  assert.equal(
    engine.pulses.some((p) => p.pointerBoost > 0),
    false,
  );
});

test("click/tap ripples use fixed pre-allocated pool, interact with strands, and fade cleanly", () => {
  const ctx = createMockCanvasContext();
  const engine = createSilkEngine(1280, 800, 1, "hero", ctx);
  const poolSize = engine.ripples.length;

  for (let i = 0; i < 10; i++) {
    triggerSilkRipple(engine, 400 + i * 35, 380);
  }
  assert.equal(engine.ripples.length, poolSize);
  assert.equal(engine.ripples.filter((r) => r.active).length, poolSize);

  for (let i = 0; i < 120; i++) {
    stepSilkEngine(engine, 1 / 60);
  }
  assert.equal(
    engine.ripples.some((r) => r.active),
    false,
  );
});

test("resize updates dimensions, DPR, and network tier cleanly while dt clamping prevents tab-restore spikes", () => {
  const ctx = createMockCanvasContext();
  const engine = createSilkEngine(1440, 900, 2, "hero", ctx);
  assert.equal(engine.tier.name, "desktop");

  resizeSilkEngine(engine, 375, 812, 3, ctx);
  assert.equal(engine.tier.name, "mobile");
  assert.equal(engine.dpr, 1.5);
  assert.equal(engine.strands.length, 12);
  assert.equal(engine.branches.length, 5);
  assert.equal(engine.hubs.length, 5);

  const timeBefore = engine.time;
  stepSilkEngine(engine, 25);
  assert.ok(Math.abs(engine.time - timeBefore - 0.05) < 1e-12);
});

test("reduced motion resets to static composition and clears transient pointer & ripple state", () => {
  const ctx = createMockCanvasContext();
  const engine = createSilkEngine(1280, 800, 1, "hero", ctx);

  setSilkPointer(engine, 640, 400);
  triggerSilkRipple(engine, 640, 400);
  for (let i = 0; i < 60; i++) {
    stepSilkEngine(engine, 1 / 60);
  }

  resetSilkForReducedMotion(engine);
  assert.equal(engine.time, STATIC_REFERENCE_TIME);
  assert.equal(engine.pointer.active, false);
  assert.equal(engine.pointer.influence, 0);
  assert.equal(
    engine.ripples.some((r) => r.active),
    false,
  );
  assert.equal(
    engine.pointerEdges.some((pe) => pe.active),
    false,
  );
  assert.ok(engine.networkEdges.some((e) => e.active && e.currentAlpha > 0.02));

  drawSilkEngine(ctx, engine);
  assert.ok(ctx.counts.stroke >= engine.tier.strandCount);
});

test("SilkHeroCanvas component preserves touch scroll, visibility pause, reduced motion, and unmount cleanup", () => {
  const source = fs.readFileSync(SILK_COMPONENT_PATH, "utf8");
  assert.match(source, /touchAction:\s*"pan-y"/);
  assert.doesNotMatch(source, /preventDefault\(\)/);
  assert.match(source, /visibilitychange/);
  assert.match(source, /cancelAnimationFrame/);
  assert.match(source, /resizeObserver\.disconnect\(\)/);
  assert.match(source, /intersectionObserver\.disconnect\(\)/);
  assert.match(source, /prefers-reduced-motion:\s*reduce/);
  assert.match(source, /useOptionalMotionPreference/);
  assert.match(
    source,
    /hasPositionClass[\s\S]*static\|relative\|absolute\|fixed\|sticky/,
  );
});

test("simulation and mock Canvas 2D dispatch benchmark across desktop, tablet, and mobile", () => {
  for (const [label, w, h, dpr] of [
    ["desktop", 1440, 900, 2],
    ["tablet", 768, 1024, 2],
    ["mobile", 375, 812, 3],
  ]) {
    const ctx = createMockCanvasContext();
    const engine = createSilkEngine(w, h, dpr, "hero", ctx);
    setSilkPointer(engine, w * 0.48, h * 0.52);
    triggerSilkRipple(engine, w * 0.5, h * 0.5);

    const start = performance.now();
    for (let i = 0; i < 600; i++) {
      stepSilkEngine(engine, 1 / 60);
      drawSilkEngine(ctx, engine);
    }
    const elapsedMs = performance.now() - start;
    console.log(
      `[silk-bench] ${label} (${w}x${h}): 600 frames simulated+dispatched in ${elapsedMs.toFixed(2)}ms (${(elapsedMs / 600).toFixed(4)}ms/frame)`,
    );
    assert.ok(elapsedMs < 2000);
  }
});
