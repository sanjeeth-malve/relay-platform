import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useMemo, useRef, useState, type DragEvent } from "react";
import { Link, useNavigate } from "react-router";
import { useAuthRole } from "../../app/roleContext";
import { ErrorBanner } from "../../components/ErrorBanner";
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
import { useWorkspaceShell } from "../../context/WorkspaceShellContext";
import { useUserProfile } from "../../hooks/useUserProfile";
import {
  ApiError,
  createTask,
  getApiBaseUrl,
  isMockModeEnabled,
  listDocuments,
  uploadDocuments,
} from "../../lib/api";
import type { DocumentKind, DocumentResource, DocumentStatus } from "../../types/api";
import { DOCUMENT_KIND_OPTIONS, validateDocumentUploadFile } from "../../types/documents";

const DOC_STATUS_TONE = {
  uploaded: "info",
  processing: "planning",
  processed: "success",
  failed: "danger",
} as const;

const PAGE_LIMIT = 20;

interface QueuedLocalFile {
  id: string;
  file: File;
  kind: DocumentKind;
}

function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes) || bytes < 0) {
    return "—";
  }
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function DocumentsFeaturePage() {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const { user, selectedOrganizationId } = useAuthRole();
  const organizationId = selectedOrganizationId ?? user?.organization_id ?? undefined;
  const { businessProfile } = useWorkspaceShell();
  const { preferences } = useUserProfile();
  const fileInputId = useId();
  const fileInputRef = useRef<HTMLInputElement>(null);

  const mockEnabled = isMockModeEnabled();
  const apiConfigured = getApiBaseUrl() !== null;
  const serviceReady = mockEnabled || apiConfigured;

  const [selectedKind, setSelectedKind] = useState<DocumentKind>(
    () => preferences.default_document_kind ?? "invoice",
  );
  const [hasCustomizedKind, setHasCustomizedKind] = useState(false);

  useEffect(() => {
    if (!hasCustomizedKind && preferences.default_document_kind) {
      setSelectedKind(preferences.default_document_kind);
    }
  }, [hasCustomizedKind, preferences.default_document_kind]);
  const [kindFilter, setKindFilter] = useState<"all" | DocumentKind>("all");
  const [statusFilter, setStatusFilter] = useState<"all" | DocumentStatus>("all");
  const [offset, setOffset] = useState(0);
  const [queuedFiles, setQueuedFiles] = useState<readonly QueuedLocalFile[]>([]);
  const [selectedDocIds, setSelectedDocIds] = useState<readonly string[]>([]);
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
    queryKey: [
      "documents",
      organizationId,
      { kind: kindFilter, status: statusFilter, offset },
    ],
    enabled: serviceReady,
    queryFn: () =>
      listDocuments({
        limit: PAGE_LIMIT,
        offset,
        kind: kindFilter === "all" ? undefined : kindFilter,
        status: statusFilter === "all" ? undefined : statusFilter,
      }),
  });

  const uploadMutation = useMutation({
    mutationFn: async (items: readonly QueuedLocalFile[]) => {
      // Sequential per-file upload removes each succeeded item cleanly so partial
      // failures retain only failed/remaining files and never duplicate uploads.
      const createdAll: DocumentResource[] = [];
      let failedError: unknown = null;
      let failedFileName: string | null = null;

      for (let i = 0; i < items.length; i += 1) {
        const item = items[i];
        try {
          const [created] = await uploadDocuments({
            files: [item.file],
            kind: item.kind,
            onProgress: (pct) => {
              const overall = Math.round(((i + pct / 100) / items.length) * 100);
              setUploadProgress(Math.min(100, Math.max(0, overall)));
            },
          });
          if (created) {
            createdAll.push(created);
            setQueuedFiles((prev) => prev.filter((q) => q.id !== item.id));
            setSelectedDocIds((prev) =>
              prev.includes(created.id) ? prev : [created.id, ...prev],
            );
          }
        } catch (err) {
          failedError = err;
          failedFileName = item.file.name;
          break;
        }
      }

      if (createdAll.length > 0) {
        void queryClient.invalidateQueries({ queryKey: ["documents"] });
      }

      if (failedError) {
        if (createdAll.length > 0) {
          setUploadSuccessCount(createdAll.length);
        } else {
          setUploadSuccessCount(null);
        }
        const detail =
          failedError instanceof ApiError
            ? failedError.message
            : failedError instanceof Error
              ? failedError.message
              : "Document upload failed unexpectedly.";
        throw new ApiError({
          status: failedError instanceof ApiError ? failedError.status : 400,
          code: failedError instanceof ApiError ? failedError.code : "UPLOAD_FAILED",
          message:
            createdAll.length > 0
              ? `Uploaded ${createdAll.length} file(s), then failed on "${failedFileName}": ${detail}`
              : detail,
        });
      }

      return createdAll;
    },
    onSuccess: (created) => {
      setUploadError(null);
      setUploadProgress(null);
      setUploadSuccessCount(created.length);
      setQueuedFiles([]);
    },
    onError: (err) => {
      setUploadProgress(null);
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

  const startTaskMutation = useMutation({
    mutationFn: (docIds: readonly string[]) =>
      createTask({
        type: "monthly_close",
        document_ids: [...docIds],
        message: `Process ${docIds.length} selected document${docIds.length === 1 ? "" : "s"} for Monthly Close`,
      }),
    onSuccess: (created) => {
      void queryClient.invalidateQueries({ queryKey: ["tasks"] });
      navigate(`/tasks/${created.task_id}`);
    },
    onError: (err) => {
      setUploadError({
        code: err instanceof ApiError ? err.code : undefined,
        message: err instanceof Error ? err.message : "Could not queue workflow task.",
      });
    },
  });

  const addFiles = (incoming: FileList | null) => {
    if (!incoming || incoming.length === 0) return;
    const filesArray = Array.from(incoming);
    const errors: string[] = [];
    const validToAdd: QueuedLocalFile[] = [];

    filesArray.forEach((file, idx) => {
      const err = validateDocumentUploadFile(file);
      if (err) {
        errors.push(err);
        return;
      }
      const duplicate =
        queuedFiles.some(
          (existing) =>
            existing.file.name === file.name &&
            existing.file.size === file.size &&
            existing.file.lastModified === file.lastModified,
        ) ||
        validToAdd.some(
          (added) =>
            added.file.name === file.name &&
            added.file.size === file.size &&
            added.file.lastModified === file.lastModified,
        );
      if (duplicate) {
        errors.push(`"${file.name}" is already queued locally.`);
        return;
      }
      validToAdd.push({
        id: `${file.name}-${file.size}-${idx}-${Date.now()}`,
        file,
        kind: selectedKind,
      });
    });
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }

    if (validToAdd.length > 0) {
      setQueuedFiles((prev) => [...prev, ...validToAdd]);
    }
    setUploadError(
      errors.length > 0
        ? { code: "CLIENT_VALIDATION_WARNING", message: errors.join(" ") }
        : null,
    );
    setUploadSuccessCount(null);
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    setIsDragActive(false);
    addFiles(event.dataTransfer.files);
  };

  const toggleDocSelected = (id: string) => {
    setSelectedDocIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    );
  };

  const columns: readonly TableColumn<DocumentResource>[] = [
    {
      key: "select",
      header: "Task",
      render: (doc) => (
        <input
          type="checkbox"
          aria-label={`Select ${doc.original_filename ?? doc.filename ?? doc.id}`}
          checked={selectedDocIds.includes(doc.id)}
          onChange={() => toggleDocSelected(doc.id)}
          onClick={(e) => e.stopPropagation()}
        />
      ),
    },
    {
      key: "filename",
      header: "Document",
      render: (doc) => {
        const displayName =
          doc.original_filename ?? doc.filename ?? `Document ${doc.id.slice(0, 8)}`;
        return (
          <div className="min-w-0">
            <Link
              to={`/documents/${doc.id}`}
              className="block truncate font-medium text-brand-forest hover:underline"
            >
              {displayName}
            </Link>
            <div className="truncate font-mono text-[11px] text-text-metadata">
              ID: {doc.id.slice(0, 8)}… · {doc.content_type ?? "binary"}
            </div>
          </div>
        );
      },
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
        <span className="font-mono text-xs text-text-secondary">
          {formatBytes(doc.size_bytes)}
        </span>
      ),
    },
    {
      key: "actions",
      header: "Actions",
      align: "right",
      render: (doc) => (
        <div className="flex justify-end gap-2">
          <Link
            to={`/documents/${doc.id}`}
            className="font-mono text-[11px] font-medium text-brand-forest hover:underline"
          >
            Inspect & Extract →
          </Link>
        </div>
      ),
    },
  ];

  const docRows = documentsQuery.data?.items ?? [];
  const totalDocs = documentsQuery.data?.total ?? 0;

  return (
    <div className="mx-auto flex w-full max-w-[1280px] min-w-0 flex-col gap-6 pb-10">
      <PageHeader
        eyebrow="Document Intake & Extraction"
        title="Documents"
        description={`Upload invoices, bills, and bank statements for ${businessProfile.organizationName.replace(/\.+$/, "")} via POST /api/v1/documents (single-file multipart \`file\`), inspect extractions, and launch workflow tasks.`}
        badge={
          <Badge
            tone={serviceReady ? "success" : "warning"}
            label={
              mockEnabled ? "Mock Mode" : apiConfigured ? "API Connected" : "Disconnected"
            }
          />
        }
        actions={
          <div className="flex flex-wrap gap-2">
            <Button
              variant="secondary"
              size="sm"
              disabled={!serviceReady || documentsQuery.isFetching}
              onClick={() => void documentsQuery.refetch()}
            >
              {documentsQuery.isFetching ? "Refreshing..." : "Refresh"}
            </Button>
            {selectedDocIds.length > 0 && (
              <Button
                variant="primary"
                size="sm"
                disabled={startTaskMutation.isPending}
                onClick={() => startTaskMutation.mutate(selectedDocIds)}
              >
                {startTaskMutation.isPending
                  ? "Starting task..."
                  : `Start Monthly Close (${selectedDocIds.length})`}
              </Button>
            )}
          </div>
        }
      />

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12 lg:items-start">
        <div className="min-w-0 lg:col-span-5">
          <Card
            title="Upload Documents"
            subtitle="Multi-file local queue uploaded individually via POST /api/v1/documents."
            surface="elevated"
          >
            <div className="space-y-4">
              <SelectDropdown
                id="feature-doc-kind"
                label="Document Kind"
                value={selectedKindOption.label}
                options={DOCUMENT_KIND_OPTIONS.map((opt) => opt.label)}
                onChange={(nextLabel) => {
                  const found = DOCUMENT_KIND_OPTIONS.find(
                    (opt) => opt.label === nextLabel,
                  );
                  if (found) {
                    setHasCustomizedKind(true);
                    setSelectedKind(found.kind);
                  }
                }}
                fullWidth
              />

              <div
                role="button"
                tabIndex={0}
                aria-label="Document drag and drop zone"
                onClick={() => fileInputRef.current?.click()}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    fileInputRef.current?.click();
                  }
                }}
                onDragOver={(e) => {
                  e.preventDefault();
                  setIsDragActive(true);
                }}
                onDragLeave={() => setIsDragActive(false)}
                onDrop={handleDrop}
                className={`cursor-pointer rounded-[var(--radius-panel)] border-2 border-dashed p-5 text-center transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring ${
                  isDragActive
                    ? "border-brand-forest bg-brand-forest/5"
                    : "border-border-interactive bg-surface-1 hover:bg-surface-hover/50"
                }`}
              >
                <p className="text-xs font-medium text-text-primary">
                  Drop PDFs or bill images here, or click to select
                </p>
                <p className="mt-1 font-mono text-[11px] text-text-metadata">
                  Max 10 MiB/file (PDF, PNG, JPG, WEBP) · Field &quot;file&quot; · Kind:{" "}
                  {selectedKind}
                </p>
                <input
                  ref={fileInputRef}
                  id={fileInputId}
                  type="file"
                  multiple
                  accept=".pdf,.png,.jpg,.jpeg,.webp"
                  className="sr-only"
                  onChange={(e) => addFiles(e.target.files)}
                />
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
                  title="Upload attention"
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
                  {uploadSuccessCount === 1 ? "document" : "documents"}. Open a row to
                  inspect extraction or select documents to run a task.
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

        <div className="min-w-0 lg:col-span-7">
          <Card
            title="Uploaded Documents"
            subtitle={`Showing ${docRows.length} of ${totalDocs} organization documents.`}
            surface={1}
          >
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap gap-1.5" aria-label="Filter by kind">
                  {(
                    [
                      { id: "all", label: "All Kinds" },
                      { id: "invoice", label: "Invoices" },
                      { id: "bank_statement", label: "Bank Statements" },
                      { id: "other", label: "Other" },
                    ] as const
                  ).map((chip) => (
                    <button
                      key={chip.id}
                      type="button"
                      aria-pressed={kindFilter === chip.id}
                      onClick={() => {
                        setKindFilter(chip.id);
                        setOffset(0);
                      }}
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

                <div className="flex flex-wrap gap-1" aria-label="Filter by status">
                  {(
                    ["all", "uploaded", "processing", "processed", "failed"] as const
                  ).map((st) => (
                    <button
                      key={st}
                      type="button"
                      aria-pressed={statusFilter === st}
                      onClick={() => {
                        setStatusFilter(st);
                        setOffset(0);
                      }}
                      className={`rounded-[var(--radius-badge)] border px-2 py-0.5 font-mono text-[10.5px] ${
                        statusFilter === st
                          ? "border-brand-forest bg-brand-forest/15 text-brand-forest"
                          : "border-border-default bg-surface-1 text-text-metadata"
                      }`}
                    >
                      {st}
                    </button>
                  ))}
                </div>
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
                <>
                  <Table
                    ariaLabel="Uploaded documents"
                    columns={columns}
                    rows={docRows}
                    getRowKey={(doc) => doc.id}
                    emptyMessage="No uploaded documents match this filter yet."
                  />
                  {totalDocs > PAGE_LIMIT && (
                    <div className="flex items-center justify-between pt-2 text-xs text-text-secondary">
                      <span className="font-mono">
                        Page {Math.floor(offset / PAGE_LIMIT) + 1} · Total {totalDocs}
                      </span>
                      <div className="flex gap-2">
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={offset === 0}
                          onClick={() =>
                            setOffset((prev) => Math.max(0, prev - PAGE_LIMIT))
                          }
                        >
                          Previous
                        </Button>
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={offset + PAGE_LIMIT >= totalDocs}
                          onClick={() => setOffset((prev) => prev + PAGE_LIMIT)}
                        >
                          Next
                        </Button>
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>
          </Card>
        </div>
      </div>
    </div>
  );
}
