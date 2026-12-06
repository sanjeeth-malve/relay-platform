import { describe, expect, it } from "vitest";
import { loadAutoDiscoveredFeatures } from "../featureLoader";
import {
  collectDiscoveredFeatures,
  isFeatureNavVisibleForRole,
  type FeatureModuleExport,
} from "../featureRegistry";

describe("Feature auto-registration (AGENTS.md Section 5)", () => {
  it("auto-discovers only Bookkeeping, Tax Filing, and shared features via import.meta.glob", () => {
    const registry = loadAutoDiscoveredFeatures();
    const featureNames = Array.from(
      new Set(registry.routes.map((route) => route.featureName)),
    );

    expect(featureNames).toEqual(
      expect.arrayContaining([
        "dashboard",
        "documents",
        "tasks",
        "requests",
        "team",
        "reviews",
        "bookkeeping",
        "tax",
        "admin",
      ]),
    );
    expect(featureNames).not.toEqual(
      expect.arrayContaining(["compliance", "claims", "hiring", "support"]),
    );
    expect(registry.navItems.map((n) => n.path)).toEqual([
      "/app",
      "/documents",
      "/tasks",
      "/requests",
      "/reviews",
      "/bookkeeping",
      "/tax",
      "/admin",
      "/team",
    ]);
  });

  it("automatically registers any newly added feature folder without touching router files", () => {
    const simulatedGlobModules: Record<string, FeatureModuleExport> = {
      "../features/custom_audit/routes.tsx": {
        featureNav: {
          id: "custom_audit",
          label: "Custom Audit",
          path: "/custom-audit",
          group: "services",
          order: 99,
          allowedRoles: ["reviewer", "admin"],
        },
        featureRoutes: [
          {
            path: "/custom-audit",
            element: <div>Custom Audit Feature</div>,
          },
        ],
      },
    };

    const collected = collectDiscoveredFeatures(simulatedGlobModules);
    expect(collected.routes).toHaveLength(1);
    expect(collected.routes[0].path).toBe("/custom-audit");
    expect(collected.routes[0].featureName).toBe("custom_audit");
    expect(collected.navItems[0].label).toBe("Custom Audit");

    expect(isFeatureNavVisibleForRole(collected.navItems[0], "client")).toBe(false);
    expect(isFeatureNavVisibleForRole(collected.navItems[0], "reviewer")).toBe(true);
  });
});
