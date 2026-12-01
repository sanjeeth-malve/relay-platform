import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";
import { DomainPlaceholder } from "../../components/ui/DomainPlaceholder";

export const featureNav: FeatureNavEntry = {
  id: "hiring",
  label: "Hiring",
  path: "/hiring",
  group: "services",
  order: 9,
  allowedRoles: ["client", "reviewer", "admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  {
    path: "/hiring",
    element: (
      <DomainPlaceholder
        eyebrow="Service · Candidate Screening"
        title="Hiring & Shortlists"
        description="Structured resume screening, deterministic criteria scoring, ranked candidate shortlists, and approval-gated simulated offer preparation."
        emptyBadge="Phase 5 · Hiring"
        emptyTitle="Candidate shortlists and interview drafts will appear here"
        emptyDescription="Parsed candidate resumes scored against role rubrics, ranked shortlists released automatically, and simulated offer/interview dispatches approved by reviewers will appear here."
      />
    ),
  },
];
