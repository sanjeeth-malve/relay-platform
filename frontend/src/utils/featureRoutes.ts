import type { ReactNode } from "react";

export interface DiscoveredFeatureRoute {
  path: string;
  element: ReactNode;
}

export interface FeatureRoutesModule {
  featureRoutes?: readonly DiscoveredFeatureRoute[];
}

/**
 * Merge-safe feature route auto-discovery matching `AGENTS.md` Section 5.
 * Any domain module under `src/features/<domain>/routes.tsx` exporting
 * `featureRoutes` is picked up automatically without editing shared routers.
 */
export function getAutoDiscoveredFeatureRoutes(): readonly DiscoveredFeatureRoute[] {
  if (typeof import.meta.glob !== "function") {
    return [];
  }

  const modules = import.meta.glob<FeatureRoutesModule>(
    "../features/*/routes.tsx",
    { eager: true },
  );

  const routes: DiscoveredFeatureRoute[] = [];
  for (const mod of Object.values(modules)) {
    if (Array.isArray(mod.featureRoutes)) {
      routes.push(...mod.featureRoutes);
    }
  }
  return routes;
}
