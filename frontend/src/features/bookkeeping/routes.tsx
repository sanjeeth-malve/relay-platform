import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { BookkeepingWorkspacePage } from "./BookkeepingWorkspacePage";

export const featureNav: FeatureNavEntry = {
  id: "bookkeeping",
  label: "Books & Reports",
  path: "/bookkeeping",
  group: "services",
  order: 5,
  allowedRoles: ["client", "reviewer", "admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  { path: "/bookkeeping", element: <BookkeepingWorkspacePage /> },
  { path: "/bookkeeping/:tab", element: <BookkeepingWorkspacePage /> },
];
