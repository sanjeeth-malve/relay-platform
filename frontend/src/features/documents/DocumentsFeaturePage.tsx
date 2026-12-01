import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useMemo, useRef, useState, type DragEvent } from "react";
import { SelectDropdown } from "../../components/SelectDropdown";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  PageHeader,
  Spinner,
  Table,
  type TableColumn,
} from "../../components/ui";
import { ErrorBanner } from "../../components/ErrorBanner";
import { useWorkspaceShell } from "../../context/WorkspaceShellContext";
import {
  ApiError,
  getApiBaseUrl,
  isMockModeEnabled,
  listDocuments,
  uploadDocuments,
} from "../../lib/api";
import type { DocumentKind, DocumentResource } from "../../types/api";
import { DOCUMENT_KIND_OPTIONS } from "../../types/documents";

const DOC_STATUS_TONE = {
  uploaded: "info",
  processing: "planning",
  processed: "success",
  failed: "danger",
} as const;

interface QueuedLocalFile {
  id: string;
  file: File;
  kind: DocumentKind;
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function DocumentsFeaturePage() {
  const queryClient = useQueryClient();
  const { businessProfile, activePeriodOption } = useWorkspaceShell();
  const fileInputId = useId();
  const fileInputRef = useRef<HTMLInputElement>(null);

  const mockEnabled = isMockModeEnabled();
  const apiConfigured = getApiBaseUrl() !== null;
  const serviceReady = mockEnabled || apiConfigured;

  const [selectedKind, setSelectedKind] = useState<DocumentKind>("invoice");
  const [kindFilter, setKindFilter] = useState<"all" | DocumentKind>("all");
  const [queuedFiles, setQueuedFiles] = useState<readonly QueuedLocalFile[]>([]);
  const [isDragActive, setIsDragActive] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [uploadError, setUploadError] = useState<{
    code?: string;
    message: string;
  } | null>(null);
  const [uploadSuccessCount, setUploadSuccessCount] = useState<number | null>(null);

  const selectedKindOption = useMemo(
    () =>
      DOCUMENT_KIND_OPTIONS.find((opt) => opt.kind === selectedKind) ??
      DOCUMENT_KIND_OPTIONS[0],
    [selectedKind],
  );

  const documentsQuery = useQuery({
    queryKey: ["documents", { kind: kindFilter }],
    enabled: serviceReady,
    queryFn: () =>
      listDocuments({
        limit: 50,
        offset: 0,
        kind: kindFilter === "all" ? undefined : kindFilter,
      }),
  });

  const uploadMutation = useMutation({
    mutationFn: async (items: readonly QueuedLocalFile[]) => {
      const files = items.map((item) => item.file);
      return uploadDocuments({
        files,
        kind: items[0]?.kind ?? selectedKind,
        onProgress: (pct) => setUploadProgress(pct),
      });
    },
    onSuccess: (created) => {
      setUploadError(null);
      setUploadProgress(null);
      setUploadSuccessCount(created.length);
      setQueuedFiles([]);
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
    },
    onError: (err) => {
      setUploadProgress(null);
      setUploadSuccessCount(null);
      if (err instanceof ApiError) {
        setUploadError({ code: err.code, message: err.message });
      } else {
        setUploadError({
          message:
            err instanceof Error ? err.message : "Document upload failed unexpectedly.",
        });
      }
    },
  });

  const addFiles = (incoming: FileList | null) => {
    if (!incoming || incoming.length === 0) return;
    const filesArray = Array.from(incoming);
    setQueuedFiles((prev) => [
      ...prev,
      ...filesArray.map((file, idx) => ({
        id: `${file.name}-${file.size}-${idx}-${Date.now()}`,
        file,
        kind: selectedKind,
      })),
    ]);
    setUploadError(null);
    setUploadSuccessCount(null);
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    setIsDragActive(false);
    addFiles(event.dataTransfer.files);
  };

  const columns: readonly TableColumn<DocumentResource>[] = [
    {
      key: "filename",
      header: "Document",
      render: (doc) => (
        <div className="min-w-0">
          <div className="truncate font-medium text-text-primary">
            {doc.filename ?? doc.storage_path}
          </div>
          <div className="truncate font-mono text-[11px] text-text-metadata">
            {doc.storage_path}
          </div>
        </div>
      ),
    },
    {
      key: "kind",
      header: "Kind",
      render: (doc) => (
        <span className="font-mono text-xs text-text-secondary">{doc.kind}</span>
      ),
    },
    {
      key: "status",
      header: "Status",
      render: (doc) => <Badge tone={DOC_STATUS_TONE[doc.status]} label={doc.status} />,
    },
    {
      key: "size",
      header: "Size",
      align: "right",
      render: (doc) => (
        <span className="font-mono text-xs text-text-metadata">
          {typeof doc.size_bytes === "number" ? formatBytes(doc.size_bytes) : "—"}
        </span>
      ),
    },
  ];

  const docRows = documentsQuery.data?.items ?? [];

  return (
    <div className="mx-auto flex w-full max-w-[1280px] min-w-0 flex-col gap-6 pb-10">
      <PageHeader
        eyebrow={`Document Intake · ${activePeriodOption.label}`}
        title="Documents — Invoices, Bills & Bank Statements"
        description={`Upload invoice images/PDFs and bank statements for ${businessProfile.organizationName.replace(/\.+$/, "")}.`}
        badge={
          <Badge
            tone={mockEnabled ? "info" : apiConfigured ? "success" : "warning"}
            label={
              mockEnabled
                ? "Mock Adapter Active"
                : apiConfigured
                  ? "Live API Ready"
                  : "Backend API Unconfigured"
            }
          />
        }
      />

      {!serviceReady && (
        <ErrorBanner
          tone="warning"
          code="API_NOT_CONFIGURED"
          title="Backend upload API not configured"
          message="Set VITE_USE_MOCKS=true for mock mode or configure VITE_API_BASE_URL for live FastAPI uploads."
        />
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12 lg:items-start">
        <div className="lg:col-span-5">
          <Card
            title="Upload Documents"
            subtitle="Supports PDF invoices, bill photos (JPG/PNG), and CSV/PDF bank statements."
            surface="elevated"
          >
            <div className="space-y-4">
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
                  options={DOCUMENT_KIND_OPTIONS.map((opt) => opt.label)}
                  onChange={(nextLabel) => {
                    const matched = DOCUMENT_KIND_OPTIONS.find(
                      (o) => o.label === nextLabel,
                    );
                    if (matched) setSelectedKind(matched.kind);
                  }}
                  fullWidth
                  menuClassName="w-full"
                />
                <p className="text-xs text-text-secondary">{selectedKindOption.helper}</p>
              </div>

              <input
                ref={fileInputRef}
                id={fileInputId}
                type="file"
                multiple
                accept=".pdf,.png,.jpg,.jpeg,.webp,.csv,image/*,application/pdf,text/csv"
                onChange={(event) => {
                  addFiles(event.target.files);
                  event.target.value = "";
                }}
                className="sr-only"
              />

              <div
                aria-label="Document drag and drop zone"
                onDragOver={(e) => {
                  e.preventDefault();
                  setIsDragActive(true);
                }}
                onDragLeave={() => setIsDragActive(false)}
                onDrop={handleDrop}
                className={`flex flex-col items-center justify-center rounded-[var(--radius-panel)] border-2 border-dashed px-4 py-8 text-center transition-colors ${
                  isDragActive
                    ? "border-brand-forest bg-section-sage/35"
                    : "border-border-interactive/60 bg-surface-1"
                }`}
              >
                <p className="text-[13.5px] font-medium text-text-primary">
                  Drag and drop invoice images, PDFs, or bank statements here
                </p>
                <p className="mt-1 text-xs text-text-secondary">
                  Sent via POST /api/v1/documents with progress tracking.
                </p>
                <Button
                  variant="secondary"
                  size="md"
                  className="mt-4"
                  onClick={() => fileInputRef.current?.click()}
                >
                  Browse files
                </Button>
              </div>

              {uploadProgress !== null && (
                <div
                  role="progressbar"
                  aria-valuenow={uploadProgress}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  className="space-y-1"
                >
                  <div className="flex justify-between font-mono text-[11px] text-text-metadata">
                    <span>Uploading...</span>
                    <span>{uploadProgress}%</span>
                  </div>
                  <div className="h-2 w-full overflow-hidden rounded-full bg-surface-2">
                    <div
                      className="h-full bg-brand-forest transition-all"
                      style={{ width: `${uploadProgress}%` }}
                    />
                  </div>
                </div>
              )}

              {uploadError && (
                <ErrorBanner
                  title="Upload failed"
                  code={uploadError.code}
                  message={uploadError.message}
                  onDismiss={() => setUploadError(null)}
                />
              )}

              {uploadSuccessCount !== null && (
                <div
                  role="status"
                  className="rounded-[var(--radius-control)] border border-success/40 bg-success/10 px-3 py-2 text-xs text-success"
                >
                  Uploaded {uploadSuccessCount}{" "}
                  {uploadSuccessCount === 1 ? "document" : "documents"}.
                </div>
              )}

              {queuedFiles.length > 0 && (
                <ul className="divide-y divide-border-default rounded-[var(--radius-control)] border border-border-default bg-surface-1">
                  {queuedFiles.map((item) => (
                    <li
                      key={item.id}
                      className="flex items-center justify-between gap-2 px-3 py-2 text-xs"
                    >
                      <div className="min-w-0">
                        <div className="truncate font-medium text-text-primary">
                          {item.file.name}
                        </div>
                        <div className="font-mono text-[11px] text-text-metadata">
                          {item.kind} · {formatBytes(item.file.size)}
                        </div>
                      </div>
                      <Button
                        variant="ghost"
                        size="sm"
                        aria-label={`Remove ${item.file.name}`}
                        onClick={() =>
                          setQueuedFiles((prev) =>
                            prev.filter((entry) => entry.id !== item.id),
                          )
                        }
                      >
                        Remove
                      </Button>
                    </li>
                  ))}
                </ul>
              )}

              <Button
                variant="primary"
                size="lg"
                className="w-full"
                disabled={queuedFiles.length === 0 || uploadMutation.isPending}
                onClick={() => uploadMutation.mutate(queuedFiles)}
              >
                {uploadMutation.isPending
                  ? "Uploading..."
                  : `Upload ${queuedFiles.length || ""} ${queuedFiles.length === 1 ? "document" : "documents"}`}
              </Button>
            </div>
          </Card>
        </div>

        <div className="lg:col-span-7">
          <Card
            title="Uploaded Documents"
            subtitle="Documents scoped to the authenticated organization."
            surface={1}
          >
            <div className="space-y-4">
              <div className="flex flex-wrap gap-1.5">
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
                    aria-pressed={kindFilter === chip.id}
                    onClick={() => setKindFilter(chip.id)}
                    className={`rounded-[var(--radius-badge)] border px-2.5 py-1 font-mono text-[11px] transition-colors ${
                      kindFilter === chip.id
                        ? "border-brand-forest bg-brand-forest text-on-deep"
                        : "border-border-default bg-surface-elevated text-text-secondary hover:bg-surface-hover"
                    }`}
                  >
                    {chip.label}
                  </button>
                ))}
              </div>

              {!serviceReady ? (
                <EmptyState
                  badgeLabel="Backend Disconnected"
                  title="Document list unavailable"
                  description="Enable VITE_USE_MOCKS=true or connect VITE_API_BASE_URL to fetch GET /api/v1/documents."
                />
              ) : documentsQuery.isLoading ? (
                <div className="flex items-center gap-2 py-6 text-xs text-text-secondary">
                  <Spinner label="Loading documents" />
                  <span>Loading documents...</span>
                </div>
              ) : documentsQuery.isError ? (
                <ErrorBanner
                  title="Could not load documents"
                  message={
                    documentsQuery.error instanceof Error
                      ? documentsQuery.error.message
                      : "Failed to fetch document list."
                  }
                  onRetry={() => void documentsQuery.refetch()}
                />
              ) : (
                <Table
                  ariaLabel="Uploaded documents"
                  columns={columns}
                  rows={docRows}
                  getRowKey={(doc) => doc.id}
                  emptyMessage="No uploaded documents match this filter yet."
                />
              )}
            </div>
          </Card>
        </div>
      </div>
    </div>
  );
}
