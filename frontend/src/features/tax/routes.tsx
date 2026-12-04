import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { TaxFilingWorkspacePage } from "./TaxFilingWorkspacePage";

export const featureNav: FeatureNavEntry = {
  id: "tax",
  label: "Tax (GST)",
  path: "/tax",
  group: "services",
  order: 6,
  allowedRoles: ["client", "reviewer", "admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  {
    path: "/tax",
    element: <TaxFilingWorkspacePage />,
  },
];
