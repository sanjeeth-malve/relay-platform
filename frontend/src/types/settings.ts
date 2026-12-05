import type {
  GstReturnViewPreference,
  ReportExportFormat,
  SupportedDocumentKind,
  UserPreferences,
} from "./api";

export type SettingsTabId = "general" | "notifications" | "policies" | "tools";

export interface EditableSettingsState {
  autoScrollSseLogs: boolean;
  compactDataDensity: boolean;
  reduceUiMotion: boolean;
  defaultPeriod: string;
  defaultDocumentKind: SupportedDocumentKind;
  defaultReportExportFormat: ReportExportFormat;
  defaultGstReturnView: GstReturnViewPreference;
  notifyApprovalRequired: boolean;
  notifyGstFilingUpdates: boolean;
}

export interface SettingsValidationErrors {
  defaultPeriod?: string;
}

export interface AuthorizedToolInfo {
  id: string;
  shortCode: string;
  name: string;
  versionLabel: string;
  purpose: string;
  statusLabel: string;
  allowedToolNames: readonly string[];
  governanceNote: string;
}

export function preferencesToSettingsState(
  prefs: UserPreferences,
): EditableSettingsState {
  return {
    autoScrollSseLogs: prefs.auto_scroll_sse_logs,
    compactDataDensity: prefs.compact_data_density,
    reduceUiMotion: prefs.reduce_ui_motion,
    defaultPeriod: prefs.default_period ?? "",
    defaultDocumentKind: prefs.default_document_kind,
    defaultReportExportFormat: prefs.default_report_export_format,
    defaultGstReturnView: prefs.default_gst_return_view,
    notifyApprovalRequired: prefs.notify_approval_required,
    notifyGstFilingUpdates: prefs.notify_gst_filing_updates,
  };
}
