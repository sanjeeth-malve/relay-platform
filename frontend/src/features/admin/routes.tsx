import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { AdminOperationsPage } from "./AdminOperationsPage";

export const featureNav: FeatureNavEntry = {
  id: "admin",
  label: "Admin Ops",
  path: "/admin",
  group: "governance",
  order: 11,
  allowedRoles: ["admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  { path: "/admin", element: <AdminOperationsPage /> },
];
