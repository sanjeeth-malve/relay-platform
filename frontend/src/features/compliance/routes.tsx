import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { DomainPlaceholder } from "../../components/ui/DomainPlaceholder";

export const featureNav: FeatureNavEntry = {
  id: "compliance",
  label: "Compliance",
  path: "/compliance",
  group: "services",
  order: 7,
  allowedRoles: ["client", "reviewer", "admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  {
    path: "/compliance",
    element: (
      <DomainPlaceholder
        eyebrow="Service · Statutory Calendar & Notices"
        title="Compliance Tracker"
        description="Statutory Indian filing calendar (GSTR-1, GSTR-3B, TDS, advance tax, PF/ESI), deterministic due-date tracking, and notice reply escalation."
        emptyBadge="Phase 3 · Compliance"
        emptyTitle="Statutory obligations and deadlines will appear here"
        emptyDescription="Upcoming, due soon, overdue, and completed statutory obligations computed from backend compliance rules—alongside approval-gated government notice drafts—will populate here."
      />
    ),
  },
];
