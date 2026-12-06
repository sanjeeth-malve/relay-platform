import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { TeamPage } from "../../pages/TeamPage";

export const featureNav: FeatureNavEntry = {
  id: "team",
  label: "Team & Access",
  path: "/team",
  group: "governance",
  order: 35,
  allowedRoles: ["client"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  {
    path: "/team",
    element: <TeamPage />,
  },
];
