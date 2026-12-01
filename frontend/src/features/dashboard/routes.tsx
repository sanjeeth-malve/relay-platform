import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { DashboardFeaturePage } from "./DashboardFeaturePage";

export const featureNav: FeatureNavEntry = {
  id: "dashboard",
  label: "Dashboard",
  path: "/app",
  group: "workspace",
  order: 1,
  allowedRoles: ["client", "reviewer", "admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  { path: "/app", element: <DashboardFeaturePage /> },
  { path: "/dashboard", element: <DashboardFeaturePage /> },
];
