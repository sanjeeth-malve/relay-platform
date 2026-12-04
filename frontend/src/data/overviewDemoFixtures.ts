import type {
  AccountingPeriodId,
  AccountingPeriodOption,
  BusinessDemoProfile,
  MonthlyCloseDemoSnapshot,
} from "../types/shell";

/**
 * Static demonstration fixtures for Stage 1 Overview & Shell design review.
 *
 * IMPORTANT: These figures are local visual placeholders only. They are NOT
 * fetched from a connected backend API or live database. Live data and
 * `/api/v1` endpoints will be wired in subsequent stages.
 */

export const DEMO_BUSINESS_PROFILE: BusinessDemoProfile = {
  organizationName: "Aarav Industrial Supplies Pvt. Ltd.",
  legalTypeLabel: "Private Limited",
  gstin: "29AABCA4812D1Z9",
  stateCode: "29",
  stateName: "Karnataka",
  filingFrequencyLabel: "Monthly GST",
  isDemoFixture: true,
};

export const ACCOUNTING_PERIOD_OPTIONS: readonly AccountingPeriodOption[] = [
  {
    id: "2026-11",
    label: "Nov 2026 (2026-11)",
    shortLabel: "Nov 2026",
    fiscalQuarterLabel: "FY 2026–27 · Q3",
  },
  {
    id: "2026-10",
    label: "Oct 2026 (2026-10)",
    shortLabel: "Oct 2026",
    fiscalQuarterLabel: "FY 2026–27 · Q3",
  },
  {
    id: "2026-09",
    label: "Sep 2026 (2026-09)",
    shortLabel: "Sep 2026",
    fiscalQuarterLabel: "FY 2026–27 · Q2",
  },
  {
    id: "2026-08",
    label: "Aug 2026 (2026-08) · Not Started",
    shortLabel: "Aug 2026",
    fiscalQuarterLabel: "FY 2026–27 · Q2",
  },
];

export const OVERVIEW_DEMO_SNAPSHOTS: Record<
  AccountingPeriodId,
  MonthlyCloseDemoSnapshot
> = {
  "2026-11": {
    periodId: "2026-11",
    periodDisplayName: "November 2026",
    hasData: true,
    closeStatus: "waiting_approval",
    closeStatusLabel: "Waiting Your Review",
    closeSummary:
      "34 invoices and 1 HDFC bank statement have been read and matched. 2 items require your confirmation before finalizing the November ledger.",
    lastUpdatedLabel: "Demo snapshot · Updated 30 Nov 2026",
    documentsProcessedCount: 35,
    documentsPendingCount: 2,
    pendingReviewCount: 2,
    steps: [
      {
        id: "documents",
        label: "1. Documents Uploaded",
        detail: "34 invoices & 1 statement received",
        state: "completed",
      },
      {
        id: "bookkeeping",
        label: "2. Bills Read & Checked",
        detail: "GSTINs & totals validated",
        state: "completed",
      },
      {
        id: "reconciliation",
        label: "3. Bank Reconciled",
        detail: "42 of 44 bank lines matched",
        state: "completed",
      },
      {
        id: "review",
        label: "4. Human Review",
        detail: "2 items awaiting decision",
        state: "waiting_review",
      },
      {
        id: "verified",
        label: "5. Books Closed",
        detail: "Pending review resolution",
        state: "pending",
      },
    ],
    metrics: [
      {
        id: "revenue",
        label: "Total Revenue",
        accountCodeLabel: "4010 Sales · 2026-11",
        amountInr: "1482500.00",
        supportingDetail: "Across 28 sales invoices (excl. GST)",
        tone: "neutral",
        targetPath: "/bookkeeping",
      },
      {
        id: "expenses",
        label: "Total Expenses",
        accountCodeLabel: "5010–5900 · 2026-11",
        amountInr: "1018450.00",
        supportingDetail: "Purchases, rent, utilities & payroll",
        tone: "neutral",
        targetPath: "/bookkeeping",
      },
      {
        id: "net_profit",
        label: "Net Profit (Provisional)",
        accountCodeLabel: "Before 2 pending reviews",
        amountInr: "464050.00",
        supportingDetail: "Subject to pending debit & bill confirmation",
        tone: "positive",
        targetPath: "/reports",
      },
      {
        id: "bank_balance",
        label: "Closing Bank Balance",
        accountCodeLabel: "1010 Bank · Statement Ref",
        amountInr: "642890.50",
        supportingDetail: "2 unmatched bank debits under review",
        tone: "forest",
        targetPath: "/bookkeeping",
      },
    ],
    attentionItems: [
      {
        id: "rev-demo-1",
        kindLabel: "Unmatched Debit",
        title: "Bank debit of ₹8,450.00 without a matching purchase bill",
        explanation:
          "HDFC narration 'UPI-BLINKIT COMMERCE-BLR' exceeds the ₹5,000.00 threshold. Confirm whether to post as Office Expense (5900) or Owner Drawings (3010).",
        amountInr: "8450.00",
        severity: "warning",
        actionLabel: "Review item",
        targetPath: "/reviews",
      },
      {
        id: "rev-demo-2",
        kindLabel: "Low Extraction Confidence",
        title: "Verify supplier GSTIN on Purchase Bill #KRS-402",
        explanation:
          "Faded thermal receipt scan scored 0.74 confidence (below 0.80 floor). Confirm vendor GSTIN and ₹1,620.00 CGST/SGST split.",
        amountInr: "10620.00",
        severity: "danger",
        actionLabel: "Inspect bill",
        targetPath: "/reviews",
      },
    ],
    recentActivity: [
      {
        id: "act-nov-1",
        timestampLabel: "11:42 IST",
        categoryLabel: "Review Required",
        description:
          "Monthly Close paused after flagging 1 unmatched debit (>= ₹5,000) and 1 faded purchase bill.",
        status: "waiting_approval",
      },
      {
        id: "act-nov-2",
        timestampLabel: "11:41 IST",
        categoryLabel: "Bank Matching",
        description:
          "Matched 42 HDFC Bank November entries against validated sales and vendor invoices.",
        status: "completed",
      },
      {
        id: "act-nov-3",
        timestampLabel: "11:40 IST",
        categoryLabel: "Bill Validation",
        description:
          "Checked GSTIN checksums and tax totals across 34 uploaded sales and purchase bills.",
        status: "completed",
      },
      {
        id: "act-nov-4",
        timestampLabel: "11:38 IST",
        categoryLabel: "Document Intake",
        description:
          "Sorted 34 invoices and 1 bank statement into the November 2026 close folder.",
        status: "completed",
      },
    ],
  },

  "2026-10": {
    periodId: "2026-10",
    periodDisplayName: "October 2026",
    hasData: true,
    closeStatus: "completed",
    closeStatusLabel: "Closed & Verified",
    closeSummary:
      "October 2026 books are balanced (`Debit == Credit`), verified by the independent Verifier check, and ready for reporting.",
    lastUpdatedLabel: "Demo snapshot · Closed 04 Nov 2026",
    documentsProcessedCount: 41,
    documentsPendingCount: 0,
    pendingReviewCount: 0,
    steps: [
      {
        id: "documents",
        label: "1. Documents Uploaded",
        detail: "40 invoices & 1 statement",
        state: "completed",
      },
      {
        id: "bookkeeping",
        label: "2. Bills Read & Checked",
        detail: "All totals & GSTINs valid",
        state: "completed",
      },
      {
        id: "reconciliation",
        label: "3. Bank Reconciled",
        detail: "51 of 51 bank lines matched",
        state: "completed",
      },
      {
        id: "review",
        label: "4. Human Review",
        detail: "1 item resolved on 04 Nov",
        state: "completed",
      },
      {
        id: "verified",
        label: "5. Books Closed",
        detail: "Double-entry ledger verified",
        state: "completed",
      },
    ],
    metrics: [
      {
        id: "revenue",
        label: "Total Revenue",
        accountCodeLabel: "4010 Sales · 2026-10",
        amountInr: "1624000.00",
        supportingDetail: "Across 31 verified sales invoices",
        tone: "neutral",
        targetPath: "/bookkeeping",
      },
      {
        id: "expenses",
        label: "Total Expenses",
        accountCodeLabel: "5010–5900 · 2026-10",
        amountInr: "1105200.00",
        supportingDetail: "All bills & bank debits categorized",
        tone: "neutral",
        targetPath: "/bookkeeping",
      },
      {
        id: "net_profit",
        label: "Net Profit (Verified)",
        accountCodeLabel: "Verified Monthly P&L · 2026-10",
        amountInr: "518800.00",
        supportingDetail: "Ledger journals balanced (Debit == Credit)",
        tone: "positive",
        targetPath: "/reports",
      },
      {
        id: "bank_balance",
        label: "Closing Bank Balance",
        accountCodeLabel: "1010 Bank · Reconciled",
        amountInr: "521400.25",
        supportingDetail: "All 51 bank lines reconciled cleanly",
        tone: "forest",
        targetPath: "/bookkeeping",
      },
    ],
    attentionItems: [],
    recentActivity: [
      {
        id: "act-oct-1",
        timestampLabel: "04 Nov · 16:10 IST",
        categoryLabel: "Monthly Close Verified",
        description:
          "Independent Verifier confirmed all 40 invoices match posted journal entries for October 2026.",
        status: "verifying",
      },
      {
        id: "act-oct-2",
        timestampLabel: "04 Nov · 15:52 IST",
        categoryLabel: "Review Resolved",
        description:
          "Reviewer approved classification of ₹12,400.00 landlord maintenance debit under Rent (5100).",
        status: "completed",
      },
    ],
  },

  "2026-09": {
    periodId: "2026-09",
    periodDisplayName: "September 2026",
    hasData: true,
    closeStatus: "completed",
    closeStatusLabel: "Closed & Verified",
    closeSummary:
      "September 2026 monthly close is finalized with zero open review items.",
    lastUpdatedLabel: "Demo snapshot · Closed 05 Oct 2026",
    documentsProcessedCount: 38,
    documentsPendingCount: 0,
    pendingReviewCount: 0,
    steps: [
      {
        id: "documents",
        label: "1. Documents Uploaded",
        detail: "37 invoices & 1 statement",
        state: "completed",
      },
      {
        id: "bookkeeping",
        label: "2. Bills Read & Checked",
        detail: "37 valid invoices posted",
        state: "completed",
      },
      {
        id: "reconciliation",
        label: "3. Bank Reconciled",
        detail: "39 of 39 lines matched",
        state: "completed",
      },
      {
        id: "review",
        label: "4. Human Review",
        detail: "No unresolved flags",
        state: "completed",
      },
      {
        id: "verified",
        label: "5. Books Closed",
        detail: "Final September P&L locked",
        state: "completed",
      },
    ],
    metrics: [
      {
        id: "revenue",
        label: "Total Revenue",
        accountCodeLabel: "4010 Sales · 2026-09",
        amountInr: "1390400.00",
        supportingDetail: "Across 26 verified sales invoices",
        tone: "neutral",
        targetPath: "/bookkeeping",
      },
      {
        id: "expenses",
        label: "Total Expenses",
        accountCodeLabel: "5010–5900 · 2026-09",
        amountInr: "984100.00",
        supportingDetail: "Direct purchases and operating overheads",
        tone: "neutral",
        targetPath: "/bookkeeping",
      },
      {
        id: "net_profit",
        label: "Net Profit (Verified)",
        accountCodeLabel: "Verified Monthly P&L · 2026-09",
        amountInr: "406300.00",
        supportingDetail: "Double-entry ledger complete",
        tone: "positive",
        targetPath: "/reports",
      },
      {
        id: "bank_balance",
        label: "Closing Bank Balance",
        accountCodeLabel: "1010 Bank · Reconciled",
        amountInr: "418760.00",
        supportingDetail: "Reconciled with September statement",
        tone: "forest",
        targetPath: "/bookkeeping",
      },
    ],
    attentionItems: [],
    recentActivity: [
      {
        id: "act-sep-1",
        timestampLabel: "05 Oct · 14:15 IST",
        categoryLabel: "Books Closed",
        description:
          "September 2026 Monthly Close completed cleanly with zero pending review items.",
        status: "completed",
      },
    ],
  },

  "2026-08": {
    periodId: "2026-08",
    periodDisplayName: "August 2026",
    hasData: false,
    closeStatus: "queued",
    closeStatusLabel: "Not Started",
    closeSummary:
      "No bills, invoices, or bank statements have been added for August 2026 yet.",
    lastUpdatedLabel: "Demo snapshot · Empty Period State",
    documentsProcessedCount: 0,
    documentsPendingCount: 0,
    pendingReviewCount: 0,
    steps: [
      {
        id: "documents",
        label: "1. Documents Uploaded",
        detail: "Waiting for bills & bank CSV",
        state: "pending",
      },
      {
        id: "bookkeeping",
        label: "2. Bills Read & Checked",
        detail: "Runs automatically after upload",
        state: "pending",
      },
      {
        id: "reconciliation",
        label: "3. Bank Reconciled",
        detail: "Matches statement lines",
        state: "pending",
      },
      {
        id: "review",
        label: "4. Human Review",
        detail: "Only flags exceptions",
        state: "pending",
      },
      {
        id: "verified",
        label: "5. Books Closed",
        detail: "Produces verified P&L",
        state: "pending",
      },
    ],
    metrics: [],
    attentionItems: [],
    recentActivity: [],
  },
};
