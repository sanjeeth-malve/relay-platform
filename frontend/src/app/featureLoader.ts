import {
  collectDiscoveredFeatures,
  registerDiscoveredFeatureModules,
  type DiscoveredFeaturesRegistry,
  type FeatureModuleExport,
} from "./featureRegistry";

/**
 * Vite-only build-time glob discovery matching `AGENTS.md` Section 5.
 * Kept isolated from modules loaded by standalone Node CJS unit tests.
 */
export function loadAutoDiscoveredFeatures(): DiscoveredFeaturesRegistry {
  const modules = import.meta.glob<FeatureModuleExport>("../features/*/routes.tsx", {
    eager: true,
  });
  registerDiscoveredFeatureModules(modules);
  return collectDiscoveredFeatures(modules);
}
