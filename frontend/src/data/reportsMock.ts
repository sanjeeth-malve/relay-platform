import type {
  ReportDetailRecord,
  ReportSummaryItem,
  ReportTocItem,
} from "../types/reports";

export const STANDARD_REPORT_TOC: readonly ReportTocItem[] = [
  { id: "summary", number: "01", label: "Executive Summary" },
  { id: "company-profile", number: "02", label: "Company Profile" },
  { id: "company-information", number: "03", label: "Company Information" },
  { id: "business-overview", number: "04", label: "Business Overview" },
  { id: "potential-fit", number: "05", label: "Potential Fit" },
  { id: "comparison", number: "06", label: "Comparison" },
  { id: "research-evidence", number: "07", label: "Research Evidence" },
  { id: "information-gaps", number: "08", label: "Information Gaps" },
  { id: "final-analysis", number: "09", label: "Final Analysis" },
];

/**
 * Static mock reports dataset for `/reports` and `/reports/:reportId`.
 * Clearly marked as local prototype records until `/api/v1/reports*` endpoints are connected.
 */
export const REPORT_DETAILS_MOCK: Record<string, ReportDetailRecord> = {
  "RLY-104": {
    id: "RLY-104",
    taskId: "RLY-104",
    title: "Sales Prospect Research — Top 5 Indian B2B SaaS",
    workflowName: "Sales Prospect Research",
    publishStatus: "verified_with_gaps",
    completedLabel: "Mock · 2m ago",
    entitiesCount: 5,
    sourcesCheckedCount: 18,
    verifiedCount: 7,
    unverifiedCount: 2,
    confidenceScoreLabel: "99.1%",
    executiveSummaryFacts:
      "Crustdata registry records and Olostep deep-crawled pricing pages confirm five Series A–C Indian B2B SaaS firms expanding enterprise outbound across North America and EMEA, with +15% to +42% year-over-year technical and GTM headcount growth.",
    executiveSummaryAssessment:
      "Atlan and Sprinto represent the highest immediate enterprise ICP fit due to multi-region sales hiring, active SOC 2 Type II compliance postures, and established mid-to-enterprise contract ACV structures.",
    recommendations: [
      {
        id: "rec-104-1",
        title: "Prioritize Atlan and Sprinto for Wave-1 Outbound",
        detail:
          "Both exhibit verified US/EMEA GTM expansion (+18% and +24% hiring velocity) paired with documented enterprise compliance security tiers.",
        category: "ai_assessment",
        citationIds: ["EV-01", "EV-02", "EV-04"],
      },
      {
        id: "rec-104-2",
        title: "Verify Unconfirmed ARR Projections Before Executive Pitch",
        detail:
          "Third-party press syndication figures for Composio and Scrut Automation private contracts lack primary regulatory filings and are quarantined under Information Gaps.",
        category: "verified_fact",
        citationIds: ["EV-08", "EV-09"],
      },
    ],
    companies: [
      {
        id: "atlan",
        rank: "01",
        name: "Atlan",
        category: "Active Metadata Platform",
        stage: "Series C",
        hq: "Bengaluru / New York",
        targetIcp: "Enterprise Data Teams",
        keySignal: "14 open enterprise AE roles",
        fundingTotal: "Series C · $105M",
        estimatedArr: "$38M–$45M",
        headcount: "420 FTEs",
        hiringGrowth: "+18% YoY",
        businessSummary:
          "Collaborative data catalog and metadata control plane adopted by enterprise analytics organizations with documented SOC 2 Type II and multi-region SSO.",
        fitRationale:
          "Strongest enterprise maturity and distributed North America sales footprint; high readiness for governed workflow tooling.",
        fitScore: 94,
        verificationState: "verified",
        citationIds: ["EV-01", "EV-02", "EV-03"],
      },
      {
        id: "sprinto",
        rank: "02",
        name: "Sprinto",
        category: "Security Compliance Automation",
        stage: "Series B",
        hq: "Bengaluru / San Francisco",
        targetIcp: "Cloud SaaS & Fintech CISOs",
        keySignal: "Enterprise multi-entity tier",
        fundingTotal: "Series B · $20M",
        estimatedArr: "$14M–$18M",
        headcount: "285 FTEs",
        hiringGrowth: "+24% YoY",
        businessSummary:
          "Automated continuous control monitoring across SOC 2, ISO 27001, and HIPAA frameworks with rapid mid-market and enterprise penetration.",
        fitRationale:
          "Rapid commercial hiring velocity and direct domain overlap with audit-ready automated operations.",
        fitScore: 91,
        verificationState: "verified",
        citationIds: ["EV-04", "EV-05"],
      },
      {
        id: "atomicwork",
        rank: "03",
        name: "Atomicwork",
        category: "AI Service Management",
        stage: "Series A",
        hq: "Bengaluru / Palo Alto",
        targetIcp: "Mid-Market CIOs & IT Ops",
        keySignal: "+31% engineering hiring",
        fundingTotal: "Series A · $25M",
        estimatedArr: "$6M–$9M",
        headcount: "145 FTEs",
        hiringGrowth: "+31% YoY",
        businessSummary:
          "Conversational IT and employee workflow platform targeting modern Slack/Teams-first enterprises.",
        fitRationale:
          "High engineering acceleration and recent capital infusion create near-term scaling needs, though enterprise revenue base is younger.",
        fitScore: 84,
        verificationState: "verified",
        citationIds: ["EV-06"],
      },
      {
        id: "scrut",
        rank: "04",
        name: "Scrut Automation",
        category: "Risk & Governance SaaS",
        stage: "Series A",
        hq: "Gurugram / Delaware",
        targetIcp: "Infosec & Risk Teams",
        keySignal: "+15% YoY hiring",
        fundingTotal: "Series A · $17.5M",
        estimatedArr: "$10M–$13M",
        headcount: "210 FTEs",
        hiringGrowth: "+15% YoY",
        businessSummary:
          "Risk-centric governance and cloud security posture workspace serving distributed SaaS operators.",
        fitRationale:
          "Solid mid-market footprint; private enterprise ARR upper band relies on one unverified syndicated source.",
        fitScore: 79,
        verificationState: "unverified",
        citationIds: ["EV-07", "EV-08"],
      },
      {
        id: "composio",
        rank: "05",
        name: "Composio",
        category: "Agent Integration Tooling",
        stage: "Series A",
        hq: "Bengaluru / San Francisco",
        targetIcp: "AI Engineering Orgs",
        keySignal: "+42% YoY hiring",
        fundingTotal: "Series A · $25M",
        estimatedArr: "$5M–$8M",
        headcount: "88 FTEs",
        hiringGrowth: "+42% YoY",
        businessSummary:
          "Managed developer integration layer connecting tool execution runtimes with external SaaS connectors.",
        fitRationale:
          "Fastest engineering growth in cohort; product maturity sits closer to developer-led bottoms-up adoption than enterprise top-down buying.",
        fitScore: 76,
        verificationState: "unverified",
        citationIds: ["EV-09"],
      },
    ],
    rubricCriteria: [
      {
        id: "rubric-size",
        criterion: "Company Size & Funding Stability",
        weightPct: 25,
        measurementBasis: "Verified headcount tier, Series A–C capital reserves",
        topLeaderScore: "Atlan (24/25)",
      },
      {
        id: "rubric-growth",
        criterion: "Headcount & Hiring Velocity",
        weightPct: 25,
        measurementBasis: "12-month YoY net FTE additions and active AE openings",
        topLeaderScore: "Sprinto (23/25)",
      },
      {
        id: "rubric-compliance",
        criterion: "Enterprise Readiness & Compliance",
        weightPct: 30,
        measurementBasis: "Public SOC 2 Type II / SSO pricing & trust center proof",
        topLeaderScore: "Atlan (29/30)",
      },
      {
        id: "rubric-market",
        criterion: "US/EMEA Market Presence",
        weightPct: 20,
        measurementBasis: "Dual-hub leadership & cross-region enterprise accounts",
        topLeaderScore: "Atlan (19/20)",
      },
    ],
    citations: [
      {
        id: "EV-01",
        code: "EV-01",
        companyId: "atlan",
        companyName: "Atlan",
        sourceTag: "CRUSTDATA",
        sourceName: "Crustdata · Company Registry (Atlan)",
        url: "https://crustdata.com",
        summary:
          "Series C $105M round and +18% annualized headcount growth verified via structured company registry.",
        verificationState: "verified",
        collectedAt: "14:02 UTC",
        sectionIds: [
          "summary",
          "company-profile",
          "company-information",
          "comparison",
          "research-evidence",
        ],
      },
      {
        id: "EV-02",
        code: "EV-02",
        companyId: "atlan",
        companyName: "Atlan",
        sourceTag: "OLOSTEP",
        sourceName: "atlan.com · Pricing & Security Posture",
        url: "https://atlan.com/pricing",
        summary:
          "Confirmed enterprise governance tier, dedicated RBAC controls, and SOC 2 Type II attestations on vendor pricing & trust pages.",
        verificationState: "verified",
        collectedAt: "14:02 UTC",
        sectionIds: ["summary", "business-overview", "comparison", "research-evidence"],
      },
      {
        id: "EV-03",
        code: "EV-03",
        companyId: "atlan",
        companyName: "Atlan",
        sourceTag: "VERIFIER",
        sourceName: "Verification Engine · Cross-Source Signal Audit",
        url: "https://atlan.com",
        summary:
          "Three independent signals (Crustdata headcount, North America AE careers listings, enterprise pricing) reconciled with zero contradictions.",
        verificationState: "verified",
        collectedAt: "14:03 UTC",
        sectionIds: [
          "potential-fit",
          "comparison",
          "research-evidence",
          "final-analysis",
        ],
      },
      {
        id: "EV-04",
        code: "EV-04",
        companyId: "sprinto",
        companyName: "Sprinto",
        sourceTag: "OLOSTEP",
        sourceName: "sprinto.com · Enterprise Security & Pricing",
        url: "https://sprinto.com",
        summary:
          "Confirmed multi-entity SOC 2 / ISO 27001 continuous compliance automation and dedicated enterprise sales onboarding.",
        verificationState: "verified",
        collectedAt: "14:02 UTC",
        sectionIds: [
          "summary",
          "company-profile",
          "business-overview",
          "comparison",
          "research-evidence",
        ],
      },
      {
        id: "EV-05",
        code: "EV-05",
        companyId: "sprinto",
        companyName: "Sprinto",
        sourceTag: "CRUSTDATA",
        sourceName: "Crustdata · Series B & GTM Hiring Profile",
        url: "https://crustdata.com",
        summary:
          "Verified $20M Series B round, 285 employees, and +24% YoY GTM/engineering growth across Bengaluru and San Francisco.",
        verificationState: "verified",
        collectedAt: "14:02 UTC",
        sectionIds: [
          "company-information",
          "potential-fit",
          "comparison",
          "research-evidence",
        ],
      },
      {
        id: "EV-06",
        code: "EV-06",
        companyId: "atomicwork",
        companyName: "Atomicwork",
        sourceTag: "CRUSTDATA",
        sourceName: "Crustdata · Atomicwork Firmographic Profile",
        url: "https://atomicwork.com",
        summary:
          "Verified $25M Series A funding tranche and +31% YoY engineering expansion supporting modern ITSM rollout.",
        verificationState: "verified",
        collectedAt: "14:02 UTC",
        sectionIds: [
          "company-profile",
          "company-information",
          "comparison",
          "research-evidence",
        ],
      },
      {
        id: "EV-07",
        code: "EV-07",
        companyId: "scrut",
        companyName: "Scrut Automation",
        sourceTag: "OLOSTEP",
        sourceName: "scrut.io · Risk Platform Overview",
        url: "https://scrut.io",
        summary:
          "Confirmed compliance workflow product scope and +15% YoY steady engineering hiring baseline.",
        verificationState: "verified",
        collectedAt: "14:02 UTC",
        sectionIds: ["business-overview", "comparison", "research-evidence"],
      },
      {
        id: "EV-08",
        code: "EV-08",
        companyId: "scrut",
        companyName: "Scrut Automation",
        sourceTag: "UNVERIFIED",
        sourceName: "Syndicated Revenue Estimate · Unconfirmed Mirror",
        url: "https://example.com/unverified-scrut-arr",
        summary:
          "Secondary aggregator estimates $13M upper ARR bound; primary audited filing inaccessible (HTTP 403) and treated as unverified.",
        verificationState: "unverified",
        collectedAt: "14:02 UTC",
        sectionIds: [
          "summary",
          "company-information",
          "research-evidence",
          "information-gaps",
        ],
      },
      {
        id: "EV-09",
        code: "EV-09",
        companyId: "composio",
        companyName: "Composio",
        sourceTag: "UNVERIFIED",
        sourceName: "Press Archive Mirror · Restricted Source (HTTP 403)",
        url: "https://example.com/composio-enterprise-acv",
        summary:
          "Annual contract value figure from secondary blog recap could not be corroborated against primary pricing pages or statutory filings.",
        verificationState: "unverified",
        collectedAt: "14:02 UTC",
        sectionIds: ["summary", "research-evidence", "information-gaps"],
      },
    ],
    informationGaps: [
      {
        id: "gap-104-1",
        topic: "Scrut Automation — Audited Annual Recurring Revenue Breakdown",
        companyName: "Scrut Automation",
        reason:
          "Secondary blog estimates upper ARR band at $13M, but MCA/primary financial filings for FY26 remain private and archive mirror returned HTTP 403.",
        impact:
          "Treat revenue band as directional estimation rather than verified fact during commercial qualification.",
        relatedCitationId: "EV-08",
      },
      {
        id: "gap-104-2",
        topic: "Composio — Enterprise Seat Pricing & Custom SLA Thresholds",
        companyName: "Composio",
        reason:
          "Public pricing focuses on developer tiers; enterprise custom contract minimums require direct sales discovery.",
        impact:
          "Lower weight predictability in Enterprise Readiness criterion until corroborated via vendor discovery call.",
        relatedCitationId: "EV-09",
      },
    ],
    finalAnalysisVerdict:
      "Atlan (94/100) and Sprinto (91/100) emerge as Wave-1 enterprise outreach candidates based strictly on verified multi-region hiring velocity and public enterprise compliance postures. Atomicwork (84/100) warrants Q1 pipeline nurturing, while Scrut Automation (79/100) and Composio (76/100) carry disclosed revenue/pricing information gaps to resolve in discovery.",
    nextSteps: [
      "Initiate Wave-1 personalized executive outreach to Atlan and Sprinto VP Sales leadership citing SOC 2 / enterprise scale triggers.",
      "Schedule analyst follow-up on Scrut Automation and Composio once FY26 statutory filings publish.",
      "Preserve evidence links (EV-01 through EV-07) directly inside account CRM pre-call briefs.",
    ],
  },

  "RLY-099": {
    id: "RLY-099",
    taskId: "RLY-099",
    title: "SaaS Churn Benchmark Q3",
    workflowName: "Sales Prospect Research",
    publishStatus: "verified",
    completedLabel: "Mock · 2h ago",
    entitiesCount: 4,
    sourcesCheckedCount: 14,
    verifiedCount: 4,
    unverifiedCount: 0,
    confidenceScoreLabel: "98.4%",
    executiveSummaryFacts:
      "Public Q3 disclosures and Crustdata retention benchmarks across 4 mid-market SaaS vendors indicate net dollar retention stabilizing around 108%–114% for multi-product enterprise tiers.",
    executiveSummaryAssessment:
      "Vendors bundling automated governance and annual enterprise seat commitments maintain lower involuntary logo churn than monthly PLG cohorts.",
    recommendations: [
      {
        id: "rec-099-1",
        title: "Anchor ROI Messaging on Annual Multi-Workflow Retention",
        detail:
          "Accounts deploying 2+ governed workflows showed materially stronger verified renewal consistency across Q3 benchmarks.",
        category: "ai_assessment",
        citationIds: ["EV-99-1", "EV-99-2"],
      },
    ],
    companies: [
      {
        id: "chargebee",
        rank: "01",
        name: "Chargebee",
        category: "Subscription Billing SaaS",
        stage: "Late Stage",
        hq: "Chennai / San Francisco",
        targetIcp: "RevOps & SaaS Finance",
        keySignal: "Annual contract shift",
        fundingTotal: "Series G · $250M+",
        estimatedArr: "$100M+",
        headcount: "950 FTEs",
        hiringGrowth: "+8% YoY",
        businessSummary:
          "Subscription billing and retention workflow platform serving mid-market and enterprise recurring revenue businesses.",
        fitRationale:
          "Mature RevOps buyer base closely tracks net retention analytics and churn mitigation workflows.",
        fitScore: 90,
        verificationState: "verified",
        citationIds: ["EV-99-1"],
      },
      {
        id: "freshworks",
        rank: "02",
        name: "Freshworks",
        category: "Enterprise CX & ITSM",
        stage: "Public (NASDAQ)",
        hq: "Chennai / San Mateo",
        targetIcp: "Mid-Market CX & IT Leaders",
        keySignal: "106% Net Dollar Retention",
        fundingTotal: "Public",
        estimatedArr: "$700M+",
        headcount: "4,800 FTEs",
        hiringGrowth: "+6% YoY",
        businessSummary:
          "Publicly traded CRM and IT service suite reporting verified quarterly NDR and expansion benchmarks.",
        fitRationale:
          "Verified SEC earnings data provides high audit reliability for enterprise cohort comparisons.",
        fitScore: 88,
        verificationState: "verified",
        citationIds: ["EV-99-2"],
      },
    ],
    rubricCriteria: [
      {
        id: "rub-99-size",
        criterion: "Company Scale & Disclosure Quality",
        weightPct: 40,
        measurementBasis: "Verified revenue filings and institutional cohort records",
        topLeaderScore: "Freshworks (39/40)",
      },
      {
        id: "rub-99-ndr",
        criterion: "Retention Signal Clarity",
        weightPct: 60,
        measurementBasis: "Documented net retention and multi-product attach proof",
        topLeaderScore: "Chargebee (54/60)",
      },
    ],
    citations: [
      {
        id: "EV-99-1",
        code: "EV-99-1",
        companyId: "chargebee",
        companyName: "Chargebee",
        sourceTag: "OLOSTEP",
        sourceName: "chargebee.com · Q3 Subscription Retention Index",
        url: "https://chargebee.com",
        summary:
          "Published Q3 subscription retention cohorts showing mid-market churn normalization.",
        verificationState: "verified",
        collectedAt: "12:04 UTC",
        sectionIds: [
          "summary",
          "company-profile",
          "business-overview",
          "comparison",
          "research-evidence",
        ],
      },
      {
        id: "EV-99-2",
        code: "EV-99-2",
        companyId: "freshworks",
        companyName: "Freshworks",
        sourceTag: "VERIFIER",
        sourceName: "Public Q3 Investor Disclosure · SEC Filing Summary",
        url: "https://freshworks.com",
        summary:
          "Verified net dollar retention and enterprise customer cohort growth from Q3 earnings summary.",
        verificationState: "verified",
        collectedAt: "12:06 UTC",
        sectionIds: [
          "summary",
          "company-information",
          "comparison",
          "research-evidence",
          "final-analysis",
        ],
      },
    ],
    informationGaps: [
      {
        id: "gap-099-1",
        topic: "Private Sub-Segment Churn Splits",
        companyName: "Chargebee",
        reason:
          "Exact SMB vs Enterprise churn separation is aggregated in public benchmark summaries.",
        impact: "Use directional cohort ranges when comparing private vs public vendors.",
      },
    ],
    finalAnalysisVerdict:
      "Q3 SaaS benchmark evidence shows enterprise annual contracts insulating retention significantly better than monthly self-serve tiers, supporting top-down RevOps positioning.",
    nextSteps: [
      "Reference Freshworks public NDR metrics and Chargebee Q3 benchmark data in executive decks.",
    ],
  },

  "RLY-095": {
    id: "RLY-095",
    taskId: "RLY-095",
    title: "SOC-2 Compliance Cross-Audit",
    workflowName: "Sales Prospect Research",
    publishStatus: "verified",
    completedLabel: "Mock · 5h ago",
    entitiesCount: 3,
    sourcesCheckedCount: 11,
    verifiedCount: 3,
    unverifiedCount: 0,
    confidenceScoreLabel: "97.8%",
    executiveSummaryFacts:
      "Public trust centers and security portals across three target software vendors verify active SOC 2 Type II audit attestations and RBAC session controls.",
    executiveSummaryAssessment:
      "All three prospects meet baseline enterprise security procurement criteria with minimal integration governance friction.",
    recommendations: [
      {
        id: "rec-095-1",
        title: "Fast-Track Security Questionnaire Stage",
        detail:
          "Public trust portals provide downloadable attestation summaries to streamline vendor infosec review.",
        category: "verified_fact",
        citationIds: ["EV-95-1"],
      },
    ],
    companies: [
      {
        id: "vanta-peer",
        rank: "01",
        name: "Vanta",
        category: "Trust Management Platform",
        stage: "Series C",
        hq: "San Francisco",
        targetIcp: "Enterprise Security Teams",
        keySignal: "Continuous SOC 2 portal",
        fundingTotal: "Series C · $150M",
        estimatedArr: "$100M+",
        headcount: "700 FTEs",
        hiringGrowth: "+20% YoY",
        businessSummary:
          "Automated trust management platform with public continuous compliance posture.",
        fitRationale:
          "Direct alignment with audit automation and verifiable security posture requirements.",
        fitScore: 92,
        verificationState: "verified",
        citationIds: ["EV-95-1"],
      },
    ],
    rubricCriteria: [
      {
        id: "rub-95-trust",
        criterion: "Public Trust Center Evidence",
        weightPct: 100,
        measurementBasis: "Verified SOC 2 Type II, ISO 27001, and RBAC documentation",
        topLeaderScore: "Vanta (92/100)",
      },
    ],
    citations: [
      {
        id: "EV-95-1",
        code: "EV-95-1",
        companyId: "vanta-peer",
        companyName: "Vanta",
        sourceTag: "OLOSTEP",
        sourceName: "vanta.com · Security & Trust Center",
        url: "https://vanta.com/security",
        summary:
          "Verified SOC 2 Type II and encryption documentation published on vendor security portal.",
        verificationState: "verified",
        collectedAt: "09:14 UTC",
        sectionIds: [
          "summary",
          "company-profile",
          "business-overview",
          "comparison",
          "research-evidence",
        ],
      },
    ],
    informationGaps: [
      {
        id: "gap-095-1",
        topic: "Full Bridge Letter Dates Pending NDA",
        companyName: "Cohort-wide",
        reason:
          "Detailed audit observation window dates require NDA trust center request approval.",
        impact:
          "Request full SOC 2 Type II report under mutual NDA prior to final security sign-off.",
      },
    ],
    finalAnalysisVerdict:
      "Baseline SOC 2 Type II compliance verified across public trust documentation; final procurement step requires requesting NDA-gated bridge letters.",
    nextSteps: ["Request mutual-NDA trust center access ahead of procurement review."],
  },

  "RLY-091": {
    id: "RLY-091",
    taskId: "RLY-091",
    title: "Cybersecurity Vendor Matrix",
    workflowName: "Sales Prospect Research",
    publishStatus: "verified_with_gaps",
    completedLabel: "Mock · 1d ago",
    entitiesCount: 4,
    sourcesCheckedCount: 16,
    verifiedCount: 3,
    unverifiedCount: 1,
    confidenceScoreLabel: "94.5%",
    executiveSummaryFacts:
      "Enrichment and web research across four enterprise cybersecurity platforms confirm strong SAML/OIDC SSO standardization and expanding APAC commercial coverage.",
    executiveSummaryAssessment:
      "Two cloud-native vendors demonstrate clear displacement potential over legacy endpoint suites, subject to verifying undisclosed government sector contract shares.",
    recommendations: [
      {
        id: "rec-091-1",
        title: "Lead With Cloud Telemetry & Tenant Isolation Fit",
        detail:
          "Cloud-native vendors actively prioritize RBAC and multi-tenant isolation messaging in enterprise buyer guides.",
        category: "ai_assessment",
        citationIds: ["EV-91-1"],
      },
    ],
    companies: [
      {
        id: "sentinel-peer",
        rank: "01",
        name: "CloudSek",
        category: "Digital Risk Protection",
        stage: "Series A",
        hq: "Bengaluru",
        targetIcp: "Enterprise Threat Intel",
        keySignal: "APAC banking footprint",
        fundingTotal: "Series A · $10M",
        estimatedArr: "$8M–$11M",
        headcount: "160 FTEs",
        hiringGrowth: "+22% YoY",
        businessSummary:
          "AI-driven predictive cyber threat and attack surface monitoring platform for enterprise defenders.",
        fitRationale:
          "Strong Indian enterprise footprint and active international sales growth.",
        fitScore: 86,
        verificationState: "verified",
        citationIds: ["EV-91-1", "EV-91-2"],
      },
    ],
    rubricCriteria: [
      {
        id: "rub-91-sec",
        criterion: "Enterprise Architecture & Growth",
        weightPct: 100,
        measurementBasis:
          "Verified enterprise product capabilities and YoY headcount growth",
        topLeaderScore: "CloudSek (86/100)",
      },
    ],
    citations: [
      {
        id: "EV-91-1",
        code: "EV-91-1",
        companyId: "sentinel-peer",
        companyName: "CloudSek",
        sourceTag: "CRUSTDATA",
        sourceName: "Crustdata · CloudSek Profile",
        url: "https://crustdata.com",
        summary:
          "Verified Bengaluru headquarters, employee trajectory (+22% YoY), and Series A round details.",
        verificationState: "verified",
        collectedAt: "Yesterday UTC",
        sectionIds: [
          "summary",
          "company-profile",
          "company-information",
          "comparison",
          "research-evidence",
        ],
      },
      {
        id: "EV-91-2",
        code: "EV-91-2",
        companyId: "sentinel-peer",
        companyName: "CloudSek",
        sourceTag: "UNVERIFIED",
        sourceName: "Unverified Trade Interview Mention",
        url: "https://example.com/unverified-public-sector-share",
        summary:
          "Public sector revenue mix figure stems from an unverified panel transcript without corroboration.",
        verificationState: "unverified",
        collectedAt: "Yesterday UTC",
        sectionIds: ["research-evidence", "information-gaps"],
      },
    ],
    informationGaps: [
      {
        id: "gap-091-1",
        topic: "Public Sector Contract Breakdown",
        companyName: "CloudSek",
        reason: "Single panel transcript lacks audited geographic/vertical split.",
        impact:
          "Exclude vertical percentage claims from executive summary until confirmed.",
        relatedCitationId: "EV-91-2",
      },
    ],
    finalAnalysisVerdict:
      "CloudSek leads the Indian cybersecurity subset on verified hiring velocity and APAC enterprise traction, with public-sector revenue mix isolated as an open gap.",
    nextSteps: [
      "Validate commercial vs public-sector enterprise buying motion during discovery.",
    ],
  },
};

export const REPORTS_LIST_MOCK: readonly ReportSummaryItem[] = [
  {
    id: "RLY-104",
    taskId: "RLY-104",
    title: "Sales Prospect Research — Top 5 Indian B2B SaaS",
    workflowName: "Sales Prospect Research",
    publishStatus: "verified_with_gaps",
    entitiesCount: 5,
    sourcesCheckedCount: 18,
    confidenceScoreLabel: "99.1%",
    completedLabel: "Mock · 2m ago",
    hasLinkedTaskExecution: true,
  },
  {
    id: "RLY-099",
    taskId: "RLY-099",
    title: "SaaS Churn Benchmark Q3",
    workflowName: "Sales Prospect Research",
    publishStatus: "verified",
    entitiesCount: 4,
    sourcesCheckedCount: 14,
    confidenceScoreLabel: "98.4%",
    completedLabel: "Mock · 2h ago",
    hasLinkedTaskExecution: true,
  },
  {
    id: "RLY-095",
    taskId: "RLY-095",
    title: "SOC-2 Compliance Cross-Audit",
    workflowName: "Sales Prospect Research",
    publishStatus: "verified",
    entitiesCount: 3,
    sourcesCheckedCount: 11,
    confidenceScoreLabel: "97.8%",
    completedLabel: "Mock · 5h ago",
    hasLinkedTaskExecution: false,
  },
  {
    id: "RLY-091",
    taskId: "RLY-091",
    title: "Cybersecurity Vendor Matrix",
    workflowName: "Sales Prospect Research",
    publishStatus: "verified_with_gaps",
    entitiesCount: 4,
    sourcesCheckedCount: 16,
    confidenceScoreLabel: "94.5%",
    completedLabel: "Mock · 1d ago",
    hasLinkedTaskExecution: false,
  },
];
