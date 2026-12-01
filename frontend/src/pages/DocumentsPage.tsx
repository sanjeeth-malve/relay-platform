import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type DragEvent,
} from "react";
import { Button } from "../components/Button";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { SkeletonRows } from "../components/LoadingSkeleton";
import { PageHeader } from "../components/PageHeader";
import { SectionHeader } from "../components/SectionHeader";
import { SelectDropdown } from "../components/SelectDropdown";
import { StatusBadge, type BadgeTone } from "../components/StatusBadge";
import { SurfaceCard } from "../components/SurfaceCard";
import { useWorkspaceShell } from "../context/WorkspaceShellContext";
import { ApiClientError } from "../services/apiClient";
import {
  getDocumentsServiceAvailability,
  listDocuments,
  uploadDocuments,
} from "../services/documentsService";
import {
  DOCUMENT_KIND_OPTIONS,
  type DocumentKind,
  type DocumentRecord,
  type DocumentStatus,
  type LocalQueuedFileItem,
} from "../types/documents";

function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function buildLocalFileId(file: File, index: number): string {
  return `${file.name}-${file.size}-${file.lastModified}-${index}-${Math.random()
    .toString(36)
    .slice(2, 7)}`;
}

const DOCUMENT_KIND_ORDER: readonly DocumentKind[] = [
  "invoice",
  "bank_statement",
  "other",
  "policy",
  "resume",
];

const ORDERED_KIND_OPTIONS = DOCUMENT_KIND_ORDER.map((kind) =>
  DOCUMENT_KIND_OPTIONS.find((opt) => opt.kind === kind),
).filter((opt): opt is (typeof DOCUMENT_KIND_OPTIONS)[number] => Boolean(opt));

const DOCUMENT_STATUS_BADGE: Record<
  DocumentStatus,
  { label: string; tone: BadgeTone }
> = {
  uploaded: { label: "uploaded", tone: "info" },
  processing: { label: "processing", tone: "planning" },
  processed: { label: "processed", tone: "success" },
  failed: { label: "failed", tone: "danger" },
};

const PROCESSING_LEGEND: ReadonlyArray<{
  stage: string;
  tone: BadgeTone;
  detail: string;
}> = [
  {
    stage: "Selected locally",
    tone: "neutral",
    detail: "Queued in browser only — not yet sent to server",
  },
  {
    stage: "Uploading",
    tone: "info",
    detail: "Transferring multipart request to POST /api/v1/documents",
  },
  {
    stage: "uploaded",
    tone: "info",
    detail: "Stored in Supabase Storage (201 Created); awaiting reading",
  },
  {
    stage: "processing",
    tone: "planning",
    detail: "Backend Intake / Bookkeeping worker reading contents",
  },
  {
    stage: "processed",
    tone: "success",
    detail: "Backend extraction & checks finished for this document",
  },
  {
    stage: "failed",
    tone: "danger",
    detail: "Backend reported an error while reading or validating file",
  },
];

interface FeedbackBannerState {
  tone: "success" | "danger" | "warning";
  title: string;
  message: string;
  code?: string;
}

/**
 * Documents Intake & Registry (`/documents`).
 *
 * Uses `POST /api/v1/documents` and `GET /api/v1/documents` via `documentsService`.
 * Never simulates fake uploads or substitutes mock rows when backend/auth are unavailable.
 */
export function DocumentsPage() {
  const { businessProfile, activePeriodOption } = useWorkspaceShell();
  const fileInputId = useId();
  const cameraInputId = useId();

  const fileInputRef = useRef<HTMLInputElement>(null);
  const cameraInputRef = useRef<HTMLInputElement>(null);
  const isUploadingRef = useRef(false);

  const serviceAvailability = useMemo(
    () => getDocumentsServiceAvailability(),
    [],
  );

  const [selectedKind, setSelectedKind] = useState<DocumentKind>("invoice");
  const [queuedFiles, setQueuedFiles] = useState<readonly LocalQueuedFileItem[]>(
    [],
  );
  const [isDragActive, setIsDragActive] = useState(false);
  const [isUploading, setIsUploading] = useState(false);
  const [uploadProgressPct, setUploadProgressPct] = useState<number | null>(null);
  const [feedback, setFeedback] = useState<FeedbackBannerState | null>(null);

  const [documents, setDocuments] = useState<readonly DocumentRecord[]>([]);
  const [isLoadingList, setIsLoadingList] = useState<boolean>(
    serviceAvailability.available,
  );
  const [listError, setListError] = useState<{
    code: string;
    message: string;
  } | null>(null);
  const [kindFilter, setKindFilter] = useState<"all" | DocumentKind>("all");

  const selectedKindOption = useMemo(
    () =>
      ORDERED_KIND_OPTIONS.find((opt) => opt.kind === selectedKind) ??
      ORDERED_KIND_OPTIONS[0],
    [selectedKind],
  );

  const kindOptionLabels = useMemo(
    () => ORDERED_KIND_OPTIONS.map((opt) => opt.label),
    [],
  );

  const kindOptionMeta = useMemo(() => {
    const firstActive = ORDERED_KIND_OPTIONS.find((opt) => opt.bookkeepingPrimary);
    const firstSecondary = ORDERED_KIND_OPTIONS.find(
      (opt) => !opt.bookkeepingPrimary,
    );
    const meta: Record<
      string,
      { groupLabelBefore?: string; dividerBefore?: boolean }
    > = {};
    if (firstActive) {
      meta[firstActive.label] = {
        groupLabelBefore: "Active · Bookkeeping",
      };
    }
    if (firstSecondary) {
      meta[firstSecondary.label] = {
        dividerBefore: true,
        groupLabelBefore: "Other & Upcoming Services",
      };
    }
    return meta;
  }, []);

  const handleKindLabelChange = (nextLabel: string) => {
    const matched = ORDERED_KIND_OPTIONS.find((opt) => opt.label === nextLabel);
    if (matched) {
      setSelectedKind(matched.kind);
    }
  };

  const fetchUploadedDocuments = useCallback(async () => {
    if (!serviceAvailability.available) {
      setIsLoadingList(false);
      return;
    }

    setIsLoadingList(true);
    setListError(null);
    try {
      const items = await listDocuments({
        limit: 50,
        offset: 0,
        kind: kindFilter === "all" ? undefined : kindFilter,
      });
      setDocuments(items);
    } catch (error) {
      if (error instanceof ApiClientError) {
        setListError({ code: error.code, message: error.message });
      } else {
        setListError({
          code: "LOAD_FAILED",
          message: "Unable to load documents from the backend API.",
        });
      }
    } finally {
      setIsLoadingList(false);
    }
  }, [serviceAvailability.available, kindFilter]);

  useEffect(() => {
    void fetchUploadedDocuments();
  }, [fetchUploadedDocuments]);

  const appendFiles = useCallback(
    (incomingList: FileList | readonly File[] | null) => {
      if (!incomingList || incomingList.length === 0) return;

      const filesArray = Array.from(incomingList);
      setQueuedFiles((prev) => {
        const next = [...prev];
        filesArray.forEach((file, idx) => {
          const isDuplicateLocal = next.some(
            (existing) =>
              existing.file.name === file.name &&
              existing.file.size === file.size &&
              existing.file.lastModified === file.lastModified,
          );
          if (!isDuplicateLocal) {
            next.push({
              localId: buildLocalFileId(file, idx),
              file,
              kind: selectedKind,
              state: "selected",
            });
          }
        });
        return next;
      });
      setFeedback(null);
    },
    [selectedKind],
  );

  const handleRemoveQueuedFile = (localId: string) => {
    if (isUploading) return;
    setQueuedFiles((prev) => prev.filter((item) => item.localId !== localId));
  };

  const handleDragOver = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    if (!isDragActive) setIsDragActive(true);
  };

  const handleDragLeave = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    const related = event.relatedTarget as Node | null;
    if (related && event.currentTarget.contains(related)) return;
    setIsDragActive(false);
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    setIsDragActive(false);
    if (isUploading) return;
    appendFiles(event.dataTransfer?.files ?? null);
  };

  const handleUploadSubmit = async () => {
    if (isUploadingRef.current || isUploading || queuedFiles.length === 0) {
      return;
    }

    isUploadingRef.current = true;
    setIsUploading(true);
    setUploadProgressPct(0);
    setFeedback(null);

    setQueuedFiles((prev) =>
      prev.map((item) => ({
        ...item,
        state: "uploading",
        errorMessage: undefined,
      })),
    );

    try {
      const groupedByKind = new Map<DocumentKind, File[]>();
      for (const item of queuedFiles) {
        const list = groupedByKind.get(item.kind) ?? [];
        list.push(item.file);
        groupedByKind.set(item.kind, list);
      }

      const uploadedResults: DocumentRecord[] = [];
      for (const [groupKind, groupFiles] of groupedByKind.entries()) {
        const confirmed = await uploadDocuments({
          files: groupFiles,
          kind: groupKind,
          onProgress: (pct) => setUploadProgressPct(pct),
        });
        uploadedResults.push(...confirmed);
      }

      setDocuments((prev) => [...uploadedResults, ...prev]);
      setQueuedFiles([]);
      setUploadProgressPct(100);
      setFeedback({
        tone: "success",
        title: "Documents uploaded",
        message: `${uploadedResults.length} document${
          uploadedResults.length === 1 ? "" : "s"
        } saved with server confirmation. Processing begins asynchronously once backend workers run.`,
      });
    } catch (error) {
      const apiErr =
        error instanceof ApiClientError
          ? error
          : new ApiClientError({
              status: 0,
              code: "UPLOAD_FAILED",
              message: "Document upload did not complete.",
            });

      setQueuedFiles((prev) =>
        prev.map((item) => ({
          ...item,
          state: "error",
          errorMessage: apiErr.message,
        })),
      );
      setUploadProgressPct(null);
      setFeedback({
        tone: apiErr.status === 401 || apiErr.status === 403 ? "warning" : "danger",
        title:
          apiErr.code === "API_NOT_CONFIGURED" ||
          apiErr.code === "AUTH_NOT_CONFIGURED"
            ? "Upload endpoint unavailable"
            : "Upload failed",
        code: apiErr.code,
        message: `${apiErr.message} Your selected files remain queued locally.`,
      });
    } finally {
      isUploadingRef.current = false;
      setIsUploading(false);
    }
  };

  return (
    <div className="mx-auto flex w-full max-w-[1280px] min-w-0 flex-col gap-6 pb-10 sm:gap-7">
      <PageHeader
        eyebrow={`Document Intake · ${activePeriodOption.label}`}
        title="Documents — Bills, Invoices & Bank Statements"
        description={`Upload purchase bills, sales invoices, and bank statements for ${businessProfile.organizationName.replace(/\.+$/, "")}. Files are stored via POST /api/v1/documents; reading and ledger posting run separately on backend workers.`}
        badge={
          <StatusBadge
            tone={serviceAvailability.available ? "success" : "warning"}
            label={
              serviceAvailability.available
                ? "API Ready"
                : "Backend Upload Pending"
            }
          />
        }
      />

      {/* Honest Availability Notice when Backend / Auth not configured */}
      {!serviceAvailability.available && (
        <ErrorBanner
          tone="warning"
          title="Backend upload service is not connected in this environment"
          code={
            serviceAvailability.reasonCode === "auth_not_configured"
              ? "AUTH_PENDING"
              : "BACKEND_UNCONFIGURED"
          }
          message={`${serviceAvailability.message} You can test document-kind selection, drag-and-drop, and file removal locally; live server uploads and document persistence stay disabled until backend FastAPI routes and authentication are running.`}
        />
      )}

      <div className="grid min-w-0 grid-cols-1 gap-6 lg:grid-cols-12 lg:items-start">
        {/* Left Column: Upload Dropzone & Local Queue */}
        <div className="flex min-w-0 flex-col gap-6 lg:col-span-7">
          <SurfaceCard
            title="Upload Documents"
            subtitle="Choose document kind, then drag files here or browse from your computer or phone camera."
            surface="elevated"
          >
            <div className="space-y-5">
              {/* Document Kind Selector */}
              <div className="space-y-1.5">
                <label
                  htmlFor="documents-kind-select-trigger"
                  className="block text-xs font-semibold text-text-primary"
                >
                  Document kind
                </label>
                <SelectDropdown
                  id="documents-kind-select"
                  label="Document kind"
                  value={selectedKindOption.label}
                  options={kindOptionLabels}
                  optionMeta={kindOptionMeta}
                  onChange={handleKindLabelChange}
                  menuClassName="w-full"
                  fullWidth
                />
                <p className="text-xs text-text-secondary">
                  {selectedKindOption.helper}
                  {!selectedKindOption.bookkeepingPrimary &&
                    " (Bookkeeping & Monthly Close uses invoice and bank_statement.)"}
                </p>
              </div>

              {/* Hidden Native File & Camera Inputs */}
              <input
                ref={fileInputRef}
                id={fileInputId}
                type="file"
                multiple
                onChange={(event) => {
                  appendFiles(event.target.files);
                  event.target.value = "";
                }}
                className="sr-only"
              />
              <input
                ref={cameraInputRef}
                id={cameraInputId}
                type="file"
                accept="image/*"
                capture="environment"
                onChange={(event) => {
                  appendFiles(event.target.files);
                  event.target.value = "";
                }}
                className="sr-only"
              />

              {/* Drag-and-Drop Zone */}
              <div
                role="region"
                aria-label="Document drag and drop zone"
                onDragEnter={handleDragOver}
                onDragOver={handleDragOver}
                onDragLeave={handleDragLeave}
                onDrop={handleDrop}
                className={`flex flex-col items-center justify-center rounded-[var(--radius-panel)] border-2 border-dashed px-4 py-8 text-center transition-colors sm:px-6 ${
                  isDragActive
                    ? "border-brand-forest bg-section-sage/45"
                    : "border-border-interactive/65 bg-surface-1"
                }`}
              >
                <div
                  aria-hidden="true"
                  className="mb-3 inline-flex h-11 w-11 items-center justify-center rounded-[var(--radius-panel)] border border-border-default bg-surface-elevated text-brand-forest shadow-[var(--shadow-control)]"
                >
                  <svg
                    className="h-5 w-5"
                    viewBox="0 0 20 20"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.6"
                  >
                    <path d="M10 13V3.5" />
                    <path d="M6.5 7L10 3.5 13.5 7" />
                    <path d="M3.5 14v1.5A1.5 1.5 0 005 17h10a1.5 1.5 0 001.5-1.5V14" />
                  </svg>
                </div>

                <p className="text-[13.5px] font-medium text-text-primary">
                  {isDragActive
                    ? "Drop files here to add to your upload queue"
                    : "Drag and drop bills, invoices, or bank statements here"}
                </p>
                <p className="mt-1 max-w-md text-xs text-text-secondary">
                  Supports selecting multiple files per{" "}
                  <code className="font-mono text-[11px] text-text-primary">
                    POST /api/v1/documents
                  </code>{" "}
                  contract. File format &amp; size limits are enforced by the
                  backend API when connected.
                </p>

                <div className="mt-4 flex flex-wrap items-center justify-center gap-2.5">
                  <Button
                    variant="secondary"
                    size="md"
                    disabled={isUploading}
                    onClick={() => fileInputRef.current?.click()}
                  >
                    Browse files
                  </Button>
                  <Button
                    variant="secondary"
                    size="md"
                    disabled={isUploading}
                    onClick={() => cameraInputRef.current?.click()}
                  >
                    Capture bill photo
                  </Button>
                </div>
              </div>

              {/* Upload Result / Error Feedback */}
              {feedback &&
                (feedback.tone === "success" ? (
                  <div
                    role="status"
                    className="rounded-[var(--radius-panel)] border border-success/40 bg-success/10 px-4 py-3 text-xs text-text-primary"
                  >
                    <p className="font-semibold text-success">
                      {feedback.title}
                    </p>
                    <p className="mt-0.5 leading-relaxed text-text-secondary">
                      {feedback.message}
                    </p>
                  </div>
                ) : (
                  <ErrorBanner
                    tone={feedback.tone === "warning" ? "warning" : "danger"}
                    title={feedback.title}
                    code={feedback.code}
                    message={feedback.message}
                    onDismiss={() => setFeedback(null)}
                  />
                ))}

              {/* Overall Upload Progress */}
              {isUploading && uploadProgressPct !== null && (
                <div
                  role="status"
                  aria-live="polite"
                  className="space-y-1.5 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3.5 py-2.5"
                >
                  <div className="flex items-center justify-between font-mono text-[11px] text-text-secondary">
                    <span>Uploading to POST /api/v1/documents...</span>
                    <span>{uploadProgressPct}%</span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-surface-2">
                    <div
                      className="h-full bg-brand-forest transition-all duration-150 motion-reduce:transition-none"
                      style={{ width: `${uploadProgressPct}%` }}
                    />
                  </div>
                </div>
              )}

              {/* Local Queued File List */}
              <div className="space-y-2.5">
                <SectionHeader
                  title="Selected Files (Local Queue)"
                  countLabel={`${queuedFiles.length} queued`}
                  action={
                    queuedFiles.length > 0 ? (
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={isUploading}
                        onClick={() => {
                          setQueuedFiles([]);
                          setFeedback(null);
                        }}
                      >
                        Clear queue
                      </Button>
                    ) : undefined
                  }
                />

                {queuedFiles.length === 0 ? (
                  <p className="rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3.5 py-3 text-xs text-text-secondary">
                    No files selected yet. Add files above to review their kind and
                    size before uploading.
                  </p>
                ) : (
                  <ul className="divide-y divide-border-default rounded-[var(--radius-panel)] border border-border-default bg-surface-1">
                    {queuedFiles.map((item) => {
                      const stateBadge =
                        item.state === "uploading"
                          ? { label: "Uploading", tone: "info" as const }
                          : item.state === "error"
                            ? { label: "Failed", tone: "danger" as const }
                            : {
                                label: "Selected locally",
                                tone: "neutral" as const,
                              };

                      return (
                        <li
                          key={item.localId}
                          className="flex flex-col justify-between gap-2.5 px-3.5 py-3 sm:flex-row sm:items-center"
                        >
                          <div className="min-w-0 space-y-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="truncate text-[13px] font-medium text-text-primary">
                                {item.file.name}
                              </span>
                              <StatusBadge
                                tone={stateBadge.tone}
                                label={stateBadge.label}
                              />
                            </div>
                            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 font-mono text-[11px] text-text-metadata">
                              <span>kind: {item.kind}</span>
                              <span aria-hidden="true">·</span>
                              <span>{item.file.type || "unknown type"}</span>
                              <span aria-hidden="true">·</span>
                              <span>{formatFileSize(item.file.size)}</span>
                            </div>
                            {item.errorMessage && (
                              <p className="text-[11.5px] text-danger">
                                {item.errorMessage}
                              </p>
                            )}
                          </div>

                          <Button
                            variant="ghost"
                            size="sm"
                            disabled={isUploading}
                            aria-label={`Remove ${item.file.name}`}
                            onClick={() => handleRemoveQueuedFile(item.localId)}
                            className="self-start sm:self-center"
                          >
                            Remove
                          </Button>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>

              {/* Primary Submit Button */}
              <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border-default pt-4">
                <p className="text-xs text-text-secondary">
                  Uploads require server confirmation (
                  <span className="font-mono text-[11px] text-text-primary">
                    201 Created
                  </span>
                  ) before clearing this queue.
                </p>
                <Button
                  variant="primary"
                  size="lg"
                  disabled={queuedFiles.length === 0 || isUploading}
                  aria-busy={isUploading}
                  onClick={() => void handleUploadSubmit()}
                  className="w-full sm:w-auto"
                >
                  {isUploading
                    ? "Uploading..."
                    : queuedFiles.length === 1
                      ? "Upload 1 document"
                      : `Upload ${queuedFiles.length} documents`}
                </Button>
              </div>
            </div>
          </SurfaceCard>
        </div>

        {/* Right Column: Uploaded Documents Registry & Lifecycle States */}
        <div className="flex min-w-0 flex-col gap-6 lg:col-span-5">
          <SurfaceCard
            title="Uploaded Documents"
            subtitle="Records returned by GET /api/v1/documents for your organization."
            surface={1}
            action={
              serviceAvailability.available ? (
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={isLoadingList}
                  onClick={() => void fetchUploadedDocuments()}
                >
                  Refresh
                </Button>
              ) : undefined
            }
          >
            <div className="space-y-4">
              {/* Filter Chips */}
              <div className="flex flex-wrap items-center gap-1.5">
                {(
                  [
                    { id: "all", label: "All" },
                    { id: "invoice", label: "Invoices" },
                    { id: "bank_statement", label: "Bank Statements" },
                    { id: "other", label: "Other" },
                  ] as const
                ).map((chip) => (
                  <button
                    key={chip.id}
                    type="button"
                    onClick={() => setKindFilter(chip.id)}
                    aria-pressed={kindFilter === chip.id}
                    className={`inline-flex min-h-[30px] items-center rounded-[var(--radius-badge)] border px-2.5 font-mono text-[11px] transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                      kindFilter === chip.id
                        ? "border-brand-forest bg-brand-forest text-on-deep"
                        : "border-border-default bg-surface-elevated text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                    }`}
                  >
                    {chip.label}
                  </button>
                ))}
              </div>

              {isLoadingList ? (
                <SkeletonRows rows={3} label="Loading uploaded documents" />
              ) : listError ? (
                <ErrorBanner
                  title="Could not load uploaded documents"
                  code={listError.code}
                  message={listError.message}
                  onRetry={() => void fetchUploadedDocuments()}
                />
              ) : !serviceAvailability.available ? (
                <EmptyState
                  badgeLabel="No Connected API"
                  title="Uploaded document history unavailable"
                  description="Once the backend FastAPI endpoints (GET /api/v1/documents) and authentication are connected, uploaded bills and bank statements will appear here with their live backend status."
                  className="py-7"
                />
              ) : documents.length === 0 ? (
                <EmptyState
                  badgeLabel="0 Documents"
                  title="No documents returned for this filter"
                  description="Upload invoices or a bank statement on the left to store them under your organization."
                  className="py-7"
                />
              ) : (
                <ul className="divide-y divide-border-default rounded-[var(--radius-panel)] border border-border-default bg-surface-elevated">
                  {documents.map((doc) => {
                    const badge = DOCUMENT_STATUS_BADGE[doc.status];
                    return (
                      <li key={doc.id} className="space-y-1 px-3.5 py-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="truncate text-[13px] font-medium text-text-primary">
                            {doc.filename || doc.storage_path}
                          </span>
                          <StatusBadge tone={badge.tone} label={badge.label} />
                        </div>
                        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 font-mono text-[10.5px] text-text-metadata">
                          <span>kind: {doc.kind}</span>
                          <span aria-hidden="true">·</span>
                          <span>id: {doc.id.slice(0, 8)}</span>
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          </SurfaceCard>

          <SurfaceCard
            title="Document Processing States"
            subtitle="Local transfer states are kept strictly separate from backend worker processing."
            surface={2}
          >
            <ul className="space-y-2 text-xs">
              {PROCESSING_LEGEND.map((item) => (
                <li
                  key={item.stage}
                  className="flex flex-col gap-1 rounded-[var(--radius-control)] border border-border-default bg-surface-1 px-3 py-2 sm:flex-row sm:items-center sm:justify-between"
                >
                  <StatusBadge tone={item.tone} label={item.stage} />
                  <span className="text-[11.5px] text-text-secondary sm:text-right">
                    {item.detail}
                  </span>
                </li>
              ))}
            </ul>
          </SurfaceCard>
        </div>
      </div>
    </div>
  );
}
