import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { RequestDetailPage } from "./RequestDetailPage";
import { RequestsListPage } from "./RequestsListPage";

export const featureNav: FeatureNavEntry = {
  id: "requests",
  label: "Info Requests",
  path: "/requests",
  group: "workspace",
  order: 3.5,
  allowedRoles: ["client", "reviewer", "admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  { path: "/requests", element: <RequestsListPage /> },
  { path: "/requests/:reviewId", element: <RequestDetailPage /> },
];
