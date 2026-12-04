import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { DocumentDetailPage } from "./DocumentDetailPage";
import { DocumentsFeaturePage } from "./DocumentsFeaturePage";

export const featureNav: FeatureNavEntry = {
  id: "documents",
  label: "Documents",
  path: "/documents",
  group: "workspace",
  order: 2,
  allowedRoles: ["client", "reviewer", "admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  { path: "/documents", element: <DocumentsFeaturePage /> },
  { path: "/documents/:documentId", element: <DocumentDetailPage /> },
];
