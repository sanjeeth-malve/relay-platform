import type { ReactNode } from "react";
import type { UserRole } from "../types/api";

export type FeatureNavGroup = "workspace" | "governance" | "services";

export interface FeatureNavEntry {
  id: string;
  label: string;
  path: string;
  group: FeatureNavGroup;
  order: number;
  allowedRoles?: readonly UserRole[];
  badge?: "pending_reviews";
}

export interface FeatureRouteDefinition {
  path: string;
  element: ReactNode;
  featureName?: string;
}

export interface FeatureModuleExport {
  featureRoutes?: readonly FeatureRouteDefinition[];
  featureNav?: FeatureNavEntry | readonly FeatureNavEntry[];
}

export interface DiscoveredFeaturesRegistry {
  routes: readonly (FeatureRouteDefinition & { featureName: string })[];
  navItems: readonly (FeatureNavEntry & { featureName: string })[];
}

let activeRegistry: DiscoveredFeaturesRegistry = {
  routes: [],
  navItems: [],
};

function extractFeatureName(modulePath: string): string {
  const match = /\/features\/([^/]+)\/routes\.tsx$/.exec(modulePath.replace(/\\/g, "/"));
  return match?.[1] ?? "unknown";
}

export function collectDiscoveredFeatures(
  modules: Record<string, FeatureModuleExport>,
): DiscoveredFeaturesRegistry {
  const routes: Array<FeatureRouteDefinition & { featureName: string }> = [];
  const navItems: Array<FeatureNavEntry & { featureName: string }> = [];

  for (const [modulePath, mod] of Object.entries(modules)) {
    const featureName = extractFeatureName(modulePath);

    if (Array.isArray(mod.featureRoutes)) {
      for (const route of mod.featureRoutes) {
        routes.push({
          ...route,
          featureName: route.featureName ?? featureName,
        });
      }
    }

    if (mod.featureNav) {
      const entries = Array.isArray(mod.featureNav) ? mod.featureNav : [mod.featureNav];
      for (const nav of entries) {
        navItems.push({ ...nav, featureName });
      }
    }
  }

  navItems.sort((a, b) => a.order - b.order);

  return { routes, navItems };
}

export function registerDiscoveredFeatureModules(
  modules: Record<string, FeatureModuleExport>,
): DiscoveredFeaturesRegistry {
  activeRegistry = collectDiscoveredFeatures(modules);
  return activeRegistry;
}

export function getRegisteredFeatures(): DiscoveredFeaturesRegistry {
  return activeRegistry;
}

export function isFeatureNavVisibleForRole(
  item: FeatureNavEntry,
  role: UserRole,
): boolean {
  if (!item.allowedRoles || item.allowedRoles.length === 0) {
    return true;
  }
  return item.allowedRoles.includes(role);
}
