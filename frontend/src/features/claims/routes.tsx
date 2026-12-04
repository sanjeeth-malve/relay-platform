import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { DomainPlaceholder } from "../../components/ui/DomainPlaceholder";

export const featureNav: FeatureNavEntry = {
  id: "claims",
  label: "Claims",
  path: "/claims",
  group: "services",
  order: 8,
  allowedRoles: ["client", "reviewer", "admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  {
    path: "/claims",
    element: (
      <DomainPlaceholder
        eyebrow="Service · Insurance Claims"
        title="Insurance Claims"
        description="Policy coverage checks, deductible and sum-insured arithmetic, claim packet preparation, and approval-gated simulated insurer submissions."
        emptyBadge="Phase 4 · Claims"
        emptyTitle="Claim packets and coverage checks will appear here"
        emptyDescription="Uploaded insurance policies, incident bills, deterministic benefit eligibility breakdowns, and simulated insurer submissions approved via the Review Queue will appear here."
      />
    ),
  },
];
