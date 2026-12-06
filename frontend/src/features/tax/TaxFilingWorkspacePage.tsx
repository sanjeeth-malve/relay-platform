import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { useAuthRole } from "../../app/roleContext";
import { ErrorBanner } from "../../components/ErrorBanner";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  PageHeader,
  Spinner,
} from "../../components/ui";
import { useUserProfile } from "../../hooks/useUserProfile";
import {
  CONTROL_INPUT_CLASS,
  CONTROL_SELECT_CLASS,
  CONTROL_TEXTAREA_CLASS,
  TabsBar,
} from "../../components/ui/FormPrimitives";
import {
  createIdempotencyKey,
  describeError,
  downloadGstReturnJson,
  getGstAcknowledgement,
  getGstPeriodSummary,
  isMockModeEnabled,
  listFinancialPeriods,
  listGstReturnVersions,
  listTaxPeriods,
  pollGstFilingStatus,
  prepareGstr1Return,
  prepareGstr3bReturn,
  requestGstReturnApproval,
  resolveGstDiscrepancy,
  runGstReconciliation,
  submitGstReturn,
  validateGstReturnDraft,
} from "../../lib/api";
import type {
  DiscrepancyResolutionStatus,
  ExternalGstr2bRecord,
  TaxAcknowledgementOut,
  TaxDiscrepancyOut,
  TaxReturnDraftOut,
  TaxSubmitReturnRequest,
} from "../../types/api";

type TaxWorkspaceTab = "overview" | "gstr1" | "gstr3b" | "reconciliation" | "filing";

const TAX_TABS: { id: TaxWorkspaceTab; label: string }[] = [
  { id: "overview", label: "Overview & Comparison" },
  { id: "gstr1", label: "GSTR-1" },
  { id: "gstr3b", label: "GSTR-3B" },
  { id: "reconciliation", label: "Reconciliation & GSTR-2B" },
  { id: "filing", label: "Approvals & Filings" },
];

import { useWorkspaceShell } from "../../context/WorkspaceShellContext";
import {
  getCurrentCalendarPeriodCode,
  getPeriodDateBounds,
  isValidPeriodCode,
} from "../../utils/periodUtils";

function formatFilingSchemeLabel(freq: string | undefined): string {
  switch ((freq ?? "").trim().toLowerCase()) {
    case "monthly":
      return "Monthly";
    case "quarterly":
    case "qrmp":
      return "Quarterly (QRMP)";
    case "composition":
      return "Composition Scheme (CMP-08 / GSTR-4)";
    case "none":
      return "Non-GST Registered";
    default:
      return freq || "Monthly";
  }
}

function formatInr(val: string | number | null | undefined): string {
  if (val === null || val === undefined || val === "") return "INR 0.00";
  return `INR ${String(val)}`;
}

function statusTone(
  status: string | undefined,
): "neutral" | "info" | "success" | "warning" | "danger" {
  switch (status) {
    case "filed_and_acknowledged":
    case "acknowledged":
    case "resolved":
    case "approved":
      return "success";
    case "awaiting_approval":
    case "submitted":
    case "submission_pending":
    case "validating":
      return "info";
    case "awaiting_information":
    case "warning":
    case "uncertain":
      return "warning";
    case "discrepancies_found":
    case "filing_failed":
    case "failed":
    case "critical":
    case "open":
      return "danger";
    default:
      return "neutral";
  }
}

function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.setTimeout(() => {
    URL.revokeObjectURL(url);
  }, 1000);
}

export function TaxFilingWorkspacePage() {
  const queryClient = useQueryClient();
  const { role, user, selectedOrganizationId } = useAuthRole();
  const { preferences } = useUserProfile();
  const organizationId = selectedOrganizationId ?? user?.organization_id ?? undefined;
  const isMockMode = isMockModeEnabled();
  const isStaff = role === "reviewer" || role === "admin";
  const preferredGstReturnView = preferences.default_gst_return_view;

  const {
    selectedPeriod: shellSelectedPeriod,
    setSelectedPeriod: setShellSelectedPeriod,
    periodsStatus,
  } = useWorkspaceShell();

  const [activeTab, setActiveTab] = useState<TaxWorkspaceTab>("overview");
  const [selectedPeriod, setSelectedPeriodState] = useState(() =>
    (periodsStatus === "ready" || periodsStatus === "empty") &&
    isValidPeriodCode(shellSelectedPeriod)
      ? shellSelectedPeriod
      : preferences.default_period && isValidPeriodCode(preferences.default_period)
        ? preferences.default_period
        : "",
  );
  const [hasCustomizedPeriod, setHasCustomizedPeriod] = useState(false);

  const setSelectedPeriod = (next: string) => {
    setHasCustomizedPeriod(true);
    setSelectedPeriodState(next);
    setShellSelectedPeriod(next);
  };

  useEffect(() => {
    if (
      (periodsStatus === "ready" || periodsStatus === "empty") &&
      isValidPeriodCode(shellSelectedPeriod) &&
      shellSelectedPeriod !== selectedPeriod
    ) {
      setSelectedPeriodState(shellSelectedPeriod);
    }
  }, [periodsStatus, shellSelectedPeriod, selectedPeriod]);

  useEffect(() => {
    if (
      !hasCustomizedPeriod &&
      preferences.default_period &&
      isValidPeriodCode(preferences.default_period) &&
      periodsStatus === "idle"
    ) {
      setSelectedPeriodState(preferences.default_period);
    }
  }, [hasCustomizedPeriod, periodsStatus, preferences.default_period]);
  const [gstr2bJsonText, setGstr2bJsonText] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [simScenario, setSimScenario] =
    useState<NonNullable<TaxSubmitReturnRequest["simulated_provider_mode"]>>("success");
  const [ackReceipt, setAckReceipt] = useState<TaxAcknowledgementOut | null>(null);
  const [discNotes, setDiscNotes] = useState<Record<string, string>>({});
  const [selectedDraftForVersions, setSelectedDraftForVersions] = useState<string | null>(
    null,
  );

  const periodsQuery = useQuery({
    queryKey: ["bookkeeping", "periods", organizationId],
    queryFn: () => listFinancialPeriods({ organizationId }),
    enabled: !isMockMode,
  });

  const taxPeriodsQuery = useQuery({
    queryKey: ["tax", "gst", "periods", organizationId],
    queryFn: async () => {
      try {
        return await listTaxPeriods({ organizationId });
      } catch {
        return { items: [], total: 0 };
      }
    },
    enabled: !isMockMode,
  });

  const availablePeriods = useMemo(() => {
    const finCodes = (Array.isArray(periodsQuery.data) ? periodsQuery.data : []).map(
      (p) => p.period_code,
    );
    const taxCodes = (taxPeriodsQuery.data?.items ?? []).map((tp) => tp.period);
    const merged = Array.from(new Set([...finCodes, ...taxCodes])).sort((a, b) =>
      b.localeCompare(a),
    );
    if (!merged.includes(selectedPeriod)) {
      return [selectedPeriod, ...merged];
    }
    return merged;
  }, [periodsQuery.data, taxPeriodsQuery.data, selectedPeriod]);

  useEffect(() => {
    const finCodes = (Array.isArray(periodsQuery.data) ? periodsQuery.data : []).map(
      (p) => p.period_code,
    );
    const taxCodes = (taxPeriodsQuery.data?.items ?? []).map((tp) => tp.period);
    const merged = Array.from(new Set([...finCodes, ...taxCodes])).sort((a, b) =>
      b.localeCompare(a),
    );
    if (
      merged.length > 0 &&
      !hasCustomizedPeriod &&
      (!selectedPeriod || !merged.includes(selectedPeriod))
    ) {
      setSelectedPeriodState(merged[0]);
      setShellSelectedPeriod(merged[0]);
    } else if (
      merged.length === 0 &&
      !selectedPeriod &&
      !periodsQuery.isLoading &&
      !taxPeriodsQuery.isLoading
    ) {
      const cal = getCurrentCalendarPeriodCode();
      setSelectedPeriodState(cal);
      setShellSelectedPeriod(cal);
    }
  }, [
    periodsQuery.data,
    periodsQuery.isLoading,
    taxPeriodsQuery.data,
    taxPeriodsQuery.isLoading,
    selectedPeriod,
    hasCustomizedPeriod,
    setShellSelectedPeriod,
  ]);

  const summaryQuery = useQuery({
    queryKey: ["tax", "gst", "summary", organizationId, selectedPeriod],
    queryFn: () => getGstPeriodSummary(selectedPeriod, { organizationId }),
    enabled: !isMockMode && Boolean(selectedPeriod),
  });

  const versionsQuery = useQuery({
    queryKey: ["tax", "gst", "versions", organizationId, selectedDraftForVersions],
    queryFn: () => listGstReturnVersions(selectedDraftForVersions!, { organizationId }),
    enabled: !isMockMode && Boolean(selectedDraftForVersions),
  });

  const invalidateTaxQueries = async () => {
    await queryClient.invalidateQueries({ queryKey: ["tax", "gst"] });
  };

  const prepareG1Mutation = useMutation({
    mutationFn: () =>
      prepareGstr1Return(
        { period: selectedPeriod, change_reason: "Prepared from Tax Workspace" },
        { organizationId },
      ),
    onSuccess: async (d) => {
      setActionError(null);
      setActionNotice(`Prepared GSTR-1 draft v${d.current_version} (${d.status}).`);
      await invalidateTaxQueries();
    },
    onError: (err) => setActionError(describeError(err).message),
  });

  const prepareG3bMutation = useMutation({
    mutationFn: () =>
      prepareGstr3bReturn(
        { period: selectedPeriod, change_reason: "Prepared from Tax Workspace" },
        { organizationId },
      ),
    onSuccess: async (d) => {
      setActionError(null);
      setActionNotice(`Prepared GSTR-3B draft v${d.current_version} (${d.status}).`);
      await invalidateTaxQueries();
    },
    onError: (err) => setActionError(describeError(err).message),
  });

  const reconcileMutation = useMutation({
    mutationFn: () => {
      let parsedRecords: ExternalGstr2bRecord[] = [];
      const trimmed = gstr2bJsonText.trim();
      if (trimmed) {
        const parsed = JSON.parse(trimmed);
        if (!Array.isArray(parsed)) {
          throw new Error(
            "GSTR-2B JSON input must be a JSON array of supplier invoice records.",
          );
        }
        parsedRecords = parsed as ExternalGstr2bRecord[];
      }
      return runGstReconciliation(selectedPeriod, parsedRecords, { organizationId });
    },
    onSuccess: async (recon) => {
      setActionError(null);
      setActionNotice(
        `Reconciliation completed (${recon.source_type}): ${recon.discrepancy_count} discrepancies (${recon.critical_discrepancy_count} critical).`,
      );
      await invalidateTaxQueries();
    },
    onError: (err) =>
      setActionError(err instanceof Error ? err.message : describeError(err).message),
  });

  const resolveDiscMutation = useMutation({
    mutationFn: (vars: {
      discrepancyId: string;
      status: DiscrepancyResolutionStatus;
      notes: string;
    }) =>
      resolveGstDiscrepancy(
        vars.discrepancyId,
        { resolution_status: vars.status, resolution_notes: vars.notes },
        { organizationId },
      ),
    onSuccess: async (disc) => {
      setActionError(null);
      setActionNotice(
        `Updated discrepancy (${disc.category}) to ${disc.resolution_status}.`,
      );
      await invalidateTaxQueries();
    },
    onError: (err) => setActionError(describeError(err).message),
  });

  const requestApprovalMutation = useMutation({
    mutationFn: (draft: TaxReturnDraftOut) =>
      requestGstReturnApproval(
        draft.id,
        `Approve ${draft.return_type.toUpperCase()} for ${draft.period} (v${draft.current_version})`,
        { organizationId },
      ),
    onSuccess: async (res) => {
      setActionError(null);
      setActionNotice(
        `Created HITL Review Item ${res.review_item_id} (${res.review_status}) for ${res.draft.return_type.toUpperCase()}.`,
      );
      await invalidateTaxQueries();
    },
    onError: (err) => setActionError(describeError(err).message),
  });

  const validateDraftMutation = useMutation({
    mutationFn: (draftId: string) => validateGstReturnDraft(draftId, { organizationId }),
    onSuccess: async (d) => {
      setActionError(null);
      setActionNotice(`Re-validated ${d.return_type.toUpperCase()} draft: ${d.status}.`);
      await invalidateTaxQueries();
    },
    onError: (err) => setActionError(describeError(err).message),
  });

  const submitMutation = useMutation({
    mutationFn: (draft: TaxReturnDraftOut) =>
      submitGstReturn(
        draft.id,
        {
          idempotency_key: createIdempotencyKey(
            `tax-${draft.return_type}-v${draft.current_version}`,
          ),
          review_item_id: draft.review_item_id ?? undefined,
          expected_version: draft.current_version,
          expected_payload_hash: draft.payload_hash,
          simulated_provider_mode: simScenario,
        },
        { organizationId },
      ),
    onSuccess: async (res) => {
      setActionError(null);
      setActionNotice(
        `Submission result (${res.attempt.provider_name}): attempt ${res.attempt.status}, draft ${res.draft.status}.`,
      );
      await invalidateTaxQueries();
    },
    onError: (err) => setActionError(describeError(err).message),
  });

  const pollMutation = useMutation({
    mutationFn: (attemptId: string) =>
      pollGstFilingStatus(attemptId, undefined, { organizationId }),
    onSuccess: async (res) => {
      setActionError(null);
      setActionNotice(
        `Polled filing status: attempt is now ${res.attempt.status}${res.attempt.acknowledgement_number ? ` (ARN ${res.attempt.acknowledgement_number})` : ""}.`,
      );
      await invalidateTaxQueries();
    },
    onError: (err) => setActionError(describeError(err).message),
  });

  const handleDownloadJson = async (draftId: string) => {
    try {
      const downloaded = await downloadGstReturnJson(draftId, { organizationId });
      triggerBlobDownload(downloaded.blob, downloaded.filename);
      setActionError(null);
      setActionNotice(`Downloaded ${downloaded.filename}.`);
    } catch (err) {
      setActionError(describeError(err).message);
    }
  };

  const handleLoadAck = async (draftId: string) => {
    try {
      const ack = await getGstAcknowledgement(draftId, { organizationId });
      setAckReceipt(ack);
      setActionError(null);
    } catch (err) {
      setActionError(describeError(err).message);
    }
  };

  const summary = summaryQuery.data;
  const readiness = summary?.readiness;
  const normalizedFilingScheme = (readiness?.filing_frequency ?? "").trim().toLowerCase();
  const isRegularGstrUnsupported =
    normalizedFilingScheme === "none" || normalizedFilingScheme === "composition";
  const g1Draft = summary?.gstr1_draft ?? null;
  const g3bDraft = summary?.gstr3b_draft ?? null;
  const g1Payload = summary?.gstr1_payload ?? null;
  const g3bPayload = summary?.gstr3b_payload ?? null;
  const latestRecon = summary?.latest_reconciliation ?? null;
  const attempts = summary?.filing_attempts ?? [];

  if (isMockMode) {
    return (
      <div className="space-y-6">
        <PageHeader
          eyebrow="Service · Goods & Services Tax"
          title="Tax Preparation & GST Returns"
          description="Deterministic Indian GST compliance (GSTR-1 & GSTR-3B) computed strictly from verified Bookkeeping & GL records, with HITL approval gates."
          badge={<Badge tone="warning" label="Mock Mode" />}
        />
        <Card className="p-6">
          <EmptyState
            title="Live Backend Required for Statutory GST Calculations"
            description="Mock mode intentionally does not fabricate GST returns, GSTIN validations, or filing acknowledgements. Switch off VITE_USE_MOCKS and connect the FastAPI backend to compute live GSTR-1 and GSTR-3B drafts."
          />
        </Card>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Service · Goods & Services Tax"
        title="Tax Preparation & GST Returns"
        description="Deterministic Indian GST compliance (GSTR-1, GSTR-3B, Section 17(5) blocked ITC, Rule 88A offset) backed by verified Bookkeeping ledgers and mandatory staff HITL approval."
        badge={
          <div className="flex flex-wrap items-center gap-2">
            <Badge
              tone={statusTone(summary?.tax_period?.status ?? "draft")}
              label={`GST Period ${selectedPeriod}: ${summary?.tax_period?.status ?? "draft"}`}
            />
            {readiness?.filing_frequency && (
              <Badge
                tone={isRegularGstrUnsupported ? "warning" : "neutral"}
                label={`Scheme: ${formatFilingSchemeLabel(readiness.filing_frequency)}`}
              />
            )}
            {readiness?.organization_gstin && (
              <Badge tone="neutral" label={`GSTIN ${readiness.organization_gstin}`} />
            )}
          </div>
        }
      />

      {actionError && <ErrorBanner title="Tax Action Failed" message={actionError} />}
      {summaryQuery.isError && (
        <ErrorBanner
          title="Unable to Load GST Workspace"
          message={describeError(summaryQuery.error).message}
        />
      )}
      {actionNotice && (
        <div
          role="status"
          className="rounded-[var(--radius-panel)] border border-success/40 bg-section-sage px-4 py-3 text-[13px] font-medium text-text-primary shadow-[var(--shadow-control)]"
        >
          {actionNotice}
        </div>
      )}

      {/* Period Control Bar */}
      <Card className="p-4">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex flex-wrap items-center gap-3">
            <label
              htmlFor="gst-period-select"
              className="text-[12.5px] font-medium text-text-secondary"
            >
              Tax Period
            </label>
            <select
              id="gst-period-select"
              value={selectedPeriod}
              onChange={(e) => {
                setHasCustomizedPeriod(true);
                setSelectedPeriod(e.target.value);
              }}
              className={`${CONTROL_SELECT_CLASS} w-auto min-w-[116px] font-mono`}
            >
              {availablePeriods.map((code) => (
                <option key={code} value={code}>
                  {code}
                </option>
              ))}
            </select>
            <input
              aria-label="Custom GST period"
              type="text"
              value={selectedPeriod}
              onChange={(e) => {
                setHasCustomizedPeriod(true);
                setSelectedPeriod(e.target.value);
              }}
              placeholder="YYYY-MM"
              className={`${CONTROL_INPUT_CLASS} w-28 font-mono`}
            />
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="secondary"
              disabled={
                !isStaff || isRegularGstrUnsupported || reconcileMutation.isPending
              }
              onClick={() => reconcileMutation.mutate()}
            >
              {reconcileMutation.isPending ? "Reconciling..." : "Run Reconciliation"}
            </Button>
            <Button
              variant={preferredGstReturnView === "gstr1" ? "primary" : "secondary"}
              disabled={
                !isStaff || isRegularGstrUnsupported || prepareG1Mutation.isPending
              }
              onClick={() => prepareG1Mutation.mutate()}
            >
              {prepareG1Mutation.isPending ? "Preparing GSTR-1..." : "Prepare GSTR-1"}
            </Button>
            <Button
              variant={preferredGstReturnView === "gstr3b" ? "primary" : "secondary"}
              disabled={
                !isStaff || isRegularGstrUnsupported || prepareG3bMutation.isPending
              }
              onClick={() => prepareG3bMutation.mutate()}
            >
              {prepareG3bMutation.isPending ? "Preparing GSTR-3B..." : "Prepare GSTR-3B"}
            </Button>
            <Button
              variant="secondary"
              onClick={() => setActiveTab(preferredGstReturnView)}
            >
              Open Preferred ({preferredGstReturnView.toUpperCase()})
            </Button>
          </div>
        </div>
        {isRegularGstrUnsupported && (
          <p className="mt-2.5 text-xs font-medium text-warning">
            {normalizedFilingScheme === "composition"
              ? "Composition Scheme taxpayers file CMP-08 / GSTR-4 rather than standard GSTR-1 and GSTR-3B returns."
              : "Non-GST organizations (filing frequency 'none') do not file GSTR-1 or GSTR-3B returns."}
          </p>
        )}
        {!isStaff && (
          <p className="mt-2.5 text-xs text-text-muted">
            Client read-only view: preparation, reconciliation, and return filing require
            reviewer or admin authorization.
          </p>
        )}
      </Card>

      {/* Navigation Tabs */}
      <TabsBar
        ariaLabel="Tax filing sections"
        tabs={TAX_TABS}
        activeTab={activeTab}
        onChange={setActiveTab}
      />

      {summaryQuery.isLoading ? (
        <div className="flex items-center justify-center py-12">
          <Spinner label="Loading GST compliance workspace..." />
        </div>
      ) : (
        <>
          {activeTab === "overview" && (
            <div className="space-y-6">
              {/* Readiness Card */}
              {readiness && (
                <Card className="space-y-4 p-5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h2 className="font-display text-lg font-medium text-text-primary">
                      Period Filing Readiness ({readiness.period})
                    </h2>
                    <div className="flex flex-wrap gap-2">
                      <Badge
                        tone={readiness.is_ready_for_preparation ? "success" : "danger"}
                        label={
                          readiness.is_ready_for_preparation
                            ? "Ready to Prepare"
                            : "Blocked by Validation Errors"
                        }
                      />
                      <Badge
                        tone={readiness.ready_to_approve ? "success" : "warning"}
                        label={
                          readiness.ready_to_approve
                            ? "Ready for HITL Approval"
                            : "Discrepancies / Blockers Open"
                        }
                      />
                    </div>
                  </div>
                  <div className="grid grid-cols-1 gap-3 text-sm sm:grid-cols-2 lg:grid-cols-4">
                    <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3.5 py-2.5">
                      <div className="font-mono text-[10.5px] uppercase tracking-wider text-text-metadata">
                        GSTIN / State
                      </div>
                      <div className="mt-1 font-mono text-[13px] font-medium text-text-primary">
                        {readiness.organization_gstin || "Missing"} (
                        {readiness.state_code})
                      </div>
                    </div>
                    <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3.5 py-2.5">
                      <div className="font-mono text-[10.5px] uppercase tracking-wider text-text-metadata">
                        Posted Sales / Purchases
                      </div>
                      <div className="rl-figure-tabular mt-1 text-[13px] font-medium text-text-primary">
                        {readiness.posted_sales_count} / {readiness.posted_purchase_count}{" "}
                        ({readiness.posted_expense_count} expenses)
                      </div>
                    </div>
                    <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3.5 py-2.5">
                      <div className="font-mono text-[10.5px] uppercase tracking-wider text-text-metadata">
                        Unposted Invoices / Expenses
                      </div>
                      <div className="rl-figure-tabular mt-1 text-[13px] font-medium text-text-primary">
                        {readiness.draft_or_unposted_invoice_count} /{" "}
                        {readiness.draft_or_unposted_expense_count}
                      </div>
                    </div>
                    <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3.5 py-2.5">
                      <div className="font-mono text-[10.5px] uppercase tracking-wider text-text-metadata">
                        Open Critical Discrepancies
                      </div>
                      <div className="rl-figure-tabular mt-1 text-[13px] font-medium text-text-primary">
                        {readiness.open_critical_discrepancies}
                      </div>
                    </div>
                  </div>
                  {(readiness.blockers?.length ?? 0) > 0 && (
                    <div className="rounded-[var(--radius-control)] border border-danger/45 bg-danger/8 p-3.5 text-[13px] text-danger">
                      <div className="font-semibold text-text-primary">
                        Blocking Validation Errors:
                      </div>
                      <ul className="mt-1.5 list-disc space-y-0.5 pl-5 text-text-secondary">
                        {(readiness.blockers ?? []).map((b, idx) => (
                          <li key={idx}>{b}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {(readiness.warnings?.length ?? 0) > 0 && (
                    <div className="rounded-[var(--radius-control)] border border-warning-border/60 bg-section-ochre/65 p-3.5 text-[13px] text-warning">
                      <div className="font-semibold text-text-primary">Warnings:</div>
                      <ul className="mt-1.5 list-disc space-y-0.5 pl-5 text-text-secondary">
                        {(readiness.warnings ?? []).map((w, idx) => (
                          <li key={idx}>{w}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                </Card>
              )}

              {/* GSTR-1 vs GSTR-3B Liability & Draft Comparison */}
              <div className="grid gap-4 md:grid-cols-2">
                <Card className="space-y-3 p-5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="font-display text-base font-medium text-text-primary">
                      GSTR-1 Summary
                    </h3>
                    <Badge
                      tone={statusTone(g1Draft?.status)}
                      label={
                        g1Draft
                          ? `${g1Draft.status} · v${g1Draft.current_version}`
                          : "Not Prepared"
                      }
                    />
                  </div>
                  {g1Payload ? (
                    <div className="space-y-1.5 text-[13px] text-text-secondary">
                      <div className="flex items-center justify-between gap-2">
                        <span>Outward Taxable Value</span>
                        <span className="rl-figure-tabular font-medium text-text-primary">
                          {formatInr(g1Payload.total_taxable_value)}
                        </span>
                      </div>
                      <div className="flex items-center justify-between gap-2">
                        <span>IGST</span>
                        <span className="rl-figure-tabular font-medium text-text-primary">
                          {formatInr(g1Payload.total_igst)}
                        </span>
                      </div>
                      <div className="flex items-center justify-between gap-2">
                        <span>CGST / SGST</span>
                        <span className="rl-figure-tabular font-medium text-text-primary">
                          {formatInr(g1Payload.total_cgst)} /{" "}
                          {formatInr(g1Payload.total_sgst)}
                        </span>
                      </div>
                      <div className="border-t border-border-subtle pt-2 font-mono text-[11px] text-text-metadata">
                        Hash: <code>{g1Draft?.payload_hash.slice(0, 16)}...</code>
                      </div>
                    </div>
                  ) : (
                    <p className="text-[13px] text-text-muted">
                      Click Prepare GSTR-1 to compute deterministic outward supply tables.
                    </p>
                  )}
                </Card>

                <Card className="space-y-3 p-5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="font-display text-base font-medium text-text-primary">
                      GSTR-3B Summary
                    </h3>
                    <Badge
                      tone={statusTone(g3bDraft?.status)}
                      label={
                        g3bDraft
                          ? `${g3bDraft.status} · v${g3bDraft.current_version}`
                          : "Not Prepared"
                      }
                    />
                  </div>
                  {g3bPayload ? (
                    <div className="space-y-1.5 text-[13px] text-text-secondary">
                      <div className="flex items-center justify-between gap-2">
                        <span>Outward Liability (3.1a+b)</span>
                        <span className="rl-figure-tabular font-medium text-text-primary">
                          {formatInr(g3bPayload.gst_return_draft_compat.output_tax.total)}
                        </span>
                      </div>
                      <div className="flex items-center justify-between gap-2">
                        <span>Eligible Net ITC (Table 4)</span>
                        <span className="rl-figure-tabular font-medium text-text-primary">
                          {formatInr(
                            g3bPayload.gst_return_draft_compat.itc_claimed.total,
                          )}
                        </span>
                      </div>
                      <div className="text-xs text-text-secondary">
                        Ineligible / Blocked ITC (4B):{" "}
                        <span className="rl-figure-tabular">
                          {formatInr(g3bPayload.table_4_b_ineligible_itc.taxable_value)}{" "}
                          taxable · IGST{" "}
                          {formatInr(g3bPayload.table_4_b_ineligible_itc.igst)} / CGST{" "}
                          {formatInr(g3bPayload.table_4_b_ineligible_itc.cgst)} / SGST{" "}
                          {formatInr(g3bPayload.table_4_b_ineligible_itc.sgst)}
                        </span>
                      </div>
                      <div className="rl-figure-tabular border-t border-border-subtle pt-2 font-semibold text-brand-forest">
                        Total Cash Payable:{" "}
                        {formatInr(g3bPayload.total_cash_liability?.total)}
                      </div>
                      <div className="font-mono text-[11px] text-text-metadata">
                        GSTR-1 Cross-Check Diff:{" "}
                        {formatInr(g3bPayload.gstr1_cross_check_diff)} · GL Diffs: Out{" "}
                        {formatInr(g3bPayload.gl_output_tax_diff)} / In{" "}
                        {formatInr(g3bPayload.gl_input_tax_diff)}
                      </div>
                    </div>
                  ) : (
                    <p className="text-[13px] text-text-muted">
                      Click Prepare GSTR-3B to compute ITC &amp; Rule 88A tax offset
                      liability.
                    </p>
                  )}
                </Card>
              </div>
            </div>
          )}

          {activeTab === "gstr1" && (
            <Card className="space-y-4 p-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="font-display text-lg font-medium text-text-primary">
                  GSTR-1 Outward Supplies
                </h2>
                {g1Draft && (
                  <div className="flex flex-wrap gap-2">
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => handleDownloadJson(g1Draft.id)}
                    >
                      Export GSTR-1 JSON
                    </Button>
                    {isStaff && (
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() => validateDraftMutation.mutate(g1Draft.id)}
                      >
                        Validate Draft
                      </Button>
                    )}
                  </div>
                )}
              </div>
              {!g1Payload ? (
                <EmptyState
                  title="No GSTR-1 draft prepared yet"
                  description="Run Prepare GSTR-1 to generate B2B, B2CL, B2CS, CDNR, Export, and HSN tables from posted sales invoices."
                />
              ) : (
                <div className="space-y-4 text-sm">
                  <div>
                    <h3 className="font-medium text-text-primary">
                      B2B Registered Invoices ({g1Payload.b2b?.length ?? 0}{" "}
                      counterparties)
                    </h3>
                    {(g1Payload.b2b ?? []).map((blk) => (
                      <div
                        key={blk.ctin}
                        className="mt-2 rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3.5"
                      >
                        <div className="font-mono text-xs font-semibold text-text-primary">
                          GSTIN: {blk.ctin}
                        </div>
                        <ul className="mt-1.5 space-y-1 text-xs text-text-secondary">
                          {(blk.inv ?? []).map((inv) => (
                            <li key={inv.source_invoice_id} className="rl-figure-tabular">
                              {inv.inum} ({inv.idt}) · Total {formatInr(inv.val)} · POS{" "}
                              {inv.pos ?? "-"} · RCM {inv.rchrg}
                            </li>
                          ))}
                        </ul>
                      </div>
                    ))}
                  </div>
                  <div>
                    <h3 className="font-medium text-text-primary">
                      B2CL ({g1Payload.b2cl?.length ?? 0}) &amp; B2CS (
                      {g1Payload.b2cs?.length ?? 0} buckets)
                    </h3>
                    {(g1Payload.b2cs ?? []).map((row, i) => (
                      <div
                        key={i}
                        className="rl-figure-tabular mt-1 text-xs text-text-secondary"
                      >
                        POS {row.pos} ({row.sply_ty}) @ {row.rt}% · Taxable{" "}
                        {formatInr(row.txval)} · IGST {formatInr(row.iamt)} / CGST{" "}
                        {formatInr(row.camt)} / SGST {formatInr(row.samt)}
                      </div>
                    ))}
                  </div>
                  <div>
                    <h3 className="font-medium text-text-primary">
                      HSN Summary ({g1Payload.hsn_summary?.length ?? 0})
                    </h3>
                    {(g1Payload.hsn_summary ?? []).map((h, i) => (
                      <div
                        key={i}
                        className="rl-figure-tabular mt-1 text-xs text-text-secondary"
                      >
                        HSN {h.hsn_sc} · Qty {h.qty} · Taxable {formatInr(h.txval)}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </Card>
          )}

          {activeTab === "gstr3b" && (
            <Card className="space-y-4 p-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="font-display text-lg font-medium text-text-primary">
                  GSTR-3B Monthly Summary &amp; Rule 88A Offset
                </h2>
                {g3bDraft && (
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => handleDownloadJson(g3bDraft.id)}
                  >
                    Export GSTR-3B JSON
                  </Button>
                )}
              </div>
              {!g3bPayload ? (
                <EmptyState
                  title="No GSTR-3B draft prepared yet"
                  description="Run Prepare GSTR-3B to calculate outward tax liability, Section 17(5) blocked ITC, RCM tax, and Rule 88A offset."
                />
              ) : (
                <div className="space-y-4 text-sm">
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3.5">
                      <div className="font-semibold text-text-primary">
                        3.1(a) Outward Taxable
                      </div>
                      <div className="rl-figure-tabular mt-1 text-[13px] text-text-secondary">
                        Taxable:{" "}
                        {formatInr(g3bPayload.table_3_1_a_outward_taxable?.taxable_value)}
                      </div>
                      <div className="rl-figure-tabular mt-0.5 text-xs text-text-metadata">
                        IGST {formatInr(g3bPayload.table_3_1_a_outward_taxable?.igst)} ·
                        CGST {formatInr(g3bPayload.table_3_1_a_outward_taxable?.cgst)} ·
                        SGST {formatInr(g3bPayload.table_3_1_a_outward_taxable?.sgst)}
                      </div>
                    </div>
                    <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3.5">
                      <div className="font-semibold text-text-primary">
                        3.1(d) Inward Reverse Charge
                      </div>
                      <div className="rl-figure-tabular mt-1 text-[13px] text-text-secondary">
                        Taxable:{" "}
                        {formatInr(g3bPayload.table_3_1_d_inward_rcm?.taxable_value)}
                      </div>
                      <div className="rl-figure-tabular mt-0.5 text-xs text-text-metadata">
                        RCM Cash Payable:{" "}
                        {formatInr(g3bPayload.rcm_cash_tax_payable?.total)}
                      </div>
                    </div>
                  </div>
                  <div className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3.5">
                    <div className="font-semibold text-text-primary">
                      Table 6 Tax Payable After Rule 88A Offset
                    </div>
                    <div className="rl-figure-tabular mt-1 text-[13px] text-text-secondary">
                      Regular Cash: IGST{" "}
                      {formatInr(g3bPayload.regular_tax_payable_after_itc?.igst)} · CGST{" "}
                      {formatInr(g3bPayload.regular_tax_payable_after_itc?.cgst)} · SGST{" "}
                      {formatInr(g3bPayload.regular_tax_payable_after_itc?.sgst)}
                    </div>
                    <div className="rl-figure-tabular mt-1.5 font-semibold text-text-primary">
                      Total Cash Liability:{" "}
                      {formatInr(g3bPayload.total_cash_liability?.total)} | Excess ITC
                      Carryforward: {formatInr(g3bPayload.excess_itc_carryforward?.total)}
                    </div>
                  </div>
                  {(g3bPayload.blocked_itc_items?.length ?? 0) > 0 && (
                    <div className="rounded-[var(--radius-control)] border border-warning-border/60 bg-section-ochre/65 p-3.5">
                      <div className="font-semibold text-warning">
                        Section 17(5) Blocked / Ineligible ITC Items
                      </div>
                      <ul className="mt-1.5 list-disc space-y-0.5 pl-5 text-[13px] text-text-primary">
                        {(g3bPayload.blocked_itc_items ?? []).map((item, idx) => (
                          <li key={idx} className="rl-figure-tabular">
                            Invoice {item.invoice_id}: {item.reason} (
                            {formatInr(item.amount)})
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}
            </Card>
          )}

          {activeTab === "reconciliation" && (
            <div className="space-y-4">
              <Card className="space-y-3 p-5">
                <h2 className="font-display text-lg font-medium text-text-primary">
                  Import External GSTR-2B Records &amp; Reconcile
                </h2>
                <p className="text-[13px] text-text-secondary">
                  Optionally paste JSON GSTR-2B supplier records to cross-verify books vs
                  portal ITC, or leave blank to run Books vs General Ledger
                  reconciliation.
                </p>
                <textarea
                  aria-label="GSTR-2B JSON input"
                  rows={4}
                  value={gstr2bJsonText}
                  onChange={(e) => setGstr2bJsonText(e.target.value)}
                  placeholder={`[{"supplier_gstin":"27AAACT1234A1Z5","invoice_number":"PINV-1","invoice_date":"${getPeriodDateBounds(selectedPeriod).defaultDate}","taxable_value":"10000.00","cgst":"900.00","sgst":"900.00","igst":"0.00","itc_available":"Y"}]`}
                  className={`${CONTROL_TEXTAREA_CLASS} font-mono text-xs`}
                />
                <div>
                  <Button
                    disabled={!isStaff || reconcileMutation.isPending}
                    onClick={() => reconcileMutation.mutate()}
                  >
                    {reconcileMutation.isPending
                      ? "Running Reconciliation..."
                      : "Run GSTR-2B Reconciliation"}
                  </Button>
                </div>
              </Card>

              <Card className="space-y-3 p-5">
                <h3 className="font-display text-base font-medium text-text-primary">
                  Discrepancy Queue ({latestRecon?.discrepancies?.length ?? 0})
                </h3>
                {(latestRecon?.discrepancies ?? []).length === 0 ? (
                  <p className="text-[13px] text-text-muted">
                    No reconciliation discrepancies currently recorded for{" "}
                    {selectedPeriod}.
                  </p>
                ) : (
                  <div className="space-y-3">
                    {(latestRecon?.discrepancies ?? []).map((disc: TaxDiscrepancyOut) => (
                      <div
                        key={disc.id}
                        className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-4 text-sm"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <Badge
                              tone={statusTone(disc.severity)}
                              label={disc.severity}
                            />
                            <span className="font-semibold text-text-primary">
                              {disc.category}
                            </span>
                            <Badge
                              tone={statusTone(disc.resolution_status)}
                              label={disc.resolution_status}
                            />
                          </div>
                          <span className="rl-figure-tabular font-medium text-text-primary">
                            Diff: {formatInr(disc.difference_amount)}
                          </span>
                        </div>
                        <p className="mt-1.5 text-[13px] text-text-secondary">
                          {disc.explanation}
                        </p>
                        <p className="mt-1 font-mono text-[11px] text-text-metadata">
                          Expected: {disc.expected_value} | Actual: {disc.actual_value} ·
                          Suggested: {disc.suggested_resolution}
                        </p>
                        {isStaff && disc.resolution_status === "open" && (
                          <div className="mt-3 flex flex-wrap items-center gap-2">
                            <input
                              type="text"
                              placeholder="Resolution audit notes..."
                              value={discNotes[disc.id] ?? ""}
                              onChange={(e) =>
                                setDiscNotes((prev) => ({
                                  ...prev,
                                  [disc.id]: e.target.value,
                                }))
                              }
                              className={`${CONTROL_INPUT_CLASS} min-w-0 flex-1 sm:min-w-[220px]`}
                            />
                            <Button
                              size="sm"
                              disabled={resolveDiscMutation.isPending}
                              onClick={() =>
                                resolveDiscMutation.mutate({
                                  discrepancyId: disc.id,
                                  status: "resolved",
                                  notes:
                                    discNotes[disc.id] ||
                                    "Verified and resolved by staff.",
                                })
                              }
                            >
                              Mark Resolved
                            </Button>
                            <Button
                              size="sm"
                              variant="secondary"
                              disabled={resolveDiscMutation.isPending}
                              onClick={() =>
                                resolveDiscMutation.mutate({
                                  discrepancyId: disc.id,
                                  status: "ignored",
                                  notes:
                                    discNotes[disc.id] ||
                                    "Acknowledged variance ignored.",
                                })
                              }
                            >
                              Ignore
                            </Button>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </Card>
            </div>
          )}

          {activeTab === "filing" && (
            <div className="space-y-5">
              <div className="rounded-[var(--radius-panel)] border border-warning-border/60 bg-section-ochre/65 p-3.5 text-[13px] leading-relaxed text-text-primary">
                <strong>Filing Channel Boundary:</strong> Submissions currently run
                against <code className="font-mono">deterministic_mock_gsp</code> sandbox
                (<code className="font-mono">is_live_statutory_filing = false</code>),
                persist durable filing attempts and{" "}
                <code className="font-mono">audit_events</code> (plus{" "}
                <code className="font-mono">simulated_actions</code> when executed via an
                agent/task workflow). Statutory live GSTN dispatch is fail-closed (`503`)
                unless authorized GSP credentials are configured.
              </div>

              <Card className="space-y-4 p-5">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <h2 className="font-display text-lg font-medium text-text-primary">
                    HITL Approval &amp; Submission Controls
                  </h2>
                  {isStaff && (
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <label
                        htmlFor="sim-scenario-select"
                        className="font-medium text-text-secondary"
                      >
                        Mock Provider Scenario:
                      </label>
                      <select
                        id="sim-scenario-select"
                        value={simScenario}
                        onChange={(e) =>
                          setSimScenario(
                            e.target.value as NonNullable<
                              TaxSubmitReturnRequest["simulated_provider_mode"]
                            >,
                          )
                        }
                        className={`${CONTROL_SELECT_CLASS} w-auto font-mono text-xs`}
                      >
                        <option value="success">success</option>
                        <option value="delayed_ack">delayed_ack</option>
                        <option value="timeout_uncertain">timeout_uncertain</option>
                        <option value="provider_rejected">provider_rejected</option>
                      </select>
                    </div>
                  )}
                </div>

                {[g1Draft, g3bDraft].filter(Boolean).map((draft) => {
                  const d = draft!;
                  return (
                    <div
                      key={d.id}
                      className="space-y-2.5 rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-4"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-semibold text-text-primary">
                            {d.return_type.toUpperCase()} ({d.period})
                          </span>
                          <Badge
                            tone={statusTone(d.status)}
                            label={`${d.status} · v${d.current_version}`}
                          />
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => setSelectedDraftForVersions(d.id)}
                          >
                            Versions
                          </Button>
                          {d.review_item_id && (
                            <Link
                              to={`/reviews/${d.review_item_id}`}
                              className="inline-flex h-8 items-center rounded-[var(--radius-control)] border border-border-default bg-surface-elevated px-2.5 text-xs font-medium text-text-primary hover:bg-surface-hover"
                            >
                              Open Review Item
                            </Link>
                          )}
                          {isStaff &&
                            (d.status === "draft" ||
                              d.status === "discrepancies_found" ||
                              d.status === "awaiting_information" ||
                              d.status === "filing_failed") && (
                              <Button
                                size="sm"
                                variant="secondary"
                                disabled={
                                  requestApprovalMutation.isPending ||
                                  readiness?.ready_to_approve === false ||
                                  d.validation_report?.is_ready_for_filing === false
                                }
                                title={
                                  readiness?.ready_to_approve === false ||
                                  d.validation_report?.is_ready_for_filing === false
                                    ? "Resolve open critical issues before requesting HITL approval."
                                    : undefined
                                }
                                onClick={() => requestApprovalMutation.mutate(d)}
                              >
                                {d.status === "filing_failed"
                                  ? "Request Fresh HITL Approval"
                                  : "Request HITL Approval"}
                              </Button>
                            )}
                          {isStaff && d.status === "awaiting_approval" && (
                            <span className="text-xs font-medium text-warning">
                              Awaiting HITL Review Decision
                            </span>
                          )}
                          {isStaff && d.status === "submission_pending" && (
                            <span className="text-xs font-medium text-info">
                              Submission Pending Reconciliation
                            </span>
                          )}
                          {isStaff &&
                            (d.status === "approved" ||
                              (d.status === "filing_failed" &&
                                Boolean(d.review_item_id))) && (
                              <Button
                                size="sm"
                                disabled={submitMutation.isPending}
                                onClick={() => submitMutation.mutate(d)}
                              >
                                {d.status === "filing_failed"
                                  ? "Retry Submit (Mock GSP)"
                                  : "Submit Return (Mock GSP)"}
                              </Button>
                            )}
                          {d.filed_acknowledgement_number && (
                            <Button size="sm" onClick={() => handleLoadAck(d.id)}>
                              View ARN Receipt
                            </Button>
                          )}
                        </div>
                      </div>
                      <div className="min-w-0 font-mono text-[11px] text-text-metadata">
                        Hash: <code className="break-all">{d.payload_hash}</code>
                        {d.filed_acknowledgement_number && (
                          <span className="ml-2 font-semibold text-success">
                            ARN: {d.filed_acknowledgement_number}
                          </span>
                        )}
                      </div>
                    </div>
                  );
                })}
              </Card>

              {ackReceipt && (
                <Card className="space-y-2 border-success/50 bg-section-sage p-5 text-sm">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="font-display text-base font-medium text-text-primary">
                      Acknowledgement Receipt ({ackReceipt.return_type.toUpperCase()})
                    </h3>
                    <Badge
                      tone={ackReceipt.is_live_statutory_filing ? "success" : "warning"}
                      label={
                        ackReceipt.is_live_statutory_filing
                          ? "Live GSTN"
                          : "Simulated Mock"
                      }
                    />
                  </div>
                  <div className="font-mono text-xs text-text-primary">
                    ARN: {ackReceipt.acknowledgement_number}
                  </div>
                  <div className="font-mono text-xs text-text-secondary">
                    Provider Reference: {ackReceipt.provider_reference_id ?? "-"}
                  </div>
                  <div className="text-xs text-text-muted">{ackReceipt.disclosure}</div>
                </Card>
              )}

              {versionsQuery.data && (
                <Card className="space-y-2 p-5 text-sm">
                  <h3 className="font-display text-base font-medium text-text-primary">
                    Return Draft Version History
                  </h3>
                  <ul className="space-y-1.5">
                    {(versionsQuery.data.items ?? []).map((v) => (
                      <li key={v.id} className="font-mono text-xs text-text-secondary">
                        v{v.version_number} ·{" "}
                        <code>{v.payload_hash.slice(0, 12)}...</code> · {v.change_reason}
                      </li>
                    ))}
                  </ul>
                </Card>
              )}

              <Card className="space-y-3 p-5">
                <h3 className="font-display text-base font-medium text-text-primary">
                  Filing Attempts &amp; Timeout Recovery ({attempts.length})
                </h3>
                {attempts.length === 0 ? (
                  <p className="text-[13px] text-text-muted">
                    No filing attempts recorded yet.
                  </p>
                ) : (
                  <div className="space-y-2.5 text-sm">
                    {attempts.map((a) => (
                      <div
                        key={a.id}
                        className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-control)] border border-border-default bg-surface-1 p-3.5"
                      >
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <Badge tone={statusTone(a.status)} label={a.status} />
                            <Badge
                              tone={a.is_live_statutory_filing ? "success" : "warning"}
                              label={
                                a.is_live_statutory_filing
                                  ? "Live GSTN"
                                  : "Simulated Mock"
                              }
                            />
                            <span className="font-mono text-xs font-medium text-text-primary">
                              v{a.version_number}
                            </span>
                            <span className="text-xs text-text-secondary">
                              {a.provider_name}
                            </span>
                            {a.dispatch_state && (
                              <span className="font-mono text-[11px] text-text-metadata">
                                ({a.dispatch_state})
                              </span>
                            )}
                          </div>
                          <div className="break-all font-mono text-[11px] text-text-metadata">
                            Key: <code>{a.idempotency_key}</code>
                            {a.provider_reference_id &&
                              ` · Ref: ${a.provider_reference_id}`}
                            {a.acknowledgement_number &&
                              ` · ARN: ${a.acknowledgement_number}`}
                            {a.error_message && ` · Error: ${a.error_message}`}
                          </div>
                        </div>
                        {isStaff &&
                          (a.status === "pending" ||
                            a.status === "uncertain" ||
                            a.status === "submitted") && (
                            <Button
                              size="sm"
                              variant="secondary"
                              disabled={pollMutation.isPending}
                              onClick={() => pollMutation.mutate(a.id)}
                            >
                              Poll Filing Status
                            </Button>
                          )}
                      </div>
                    ))}
                  </div>
                )}
              </Card>
            </div>
          )}
        </>
      )}
    </div>
  );
}
