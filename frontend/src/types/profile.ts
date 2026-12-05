import type {
  GstReturnViewPreference,
  ReportExportFormat,
  SupportedDocumentKind,
} from "./api";

export const SUPPORTED_PROFILE_TIMEZONES: readonly string[] = [
  "Asia/Kolkata",
  "UTC",
  "Asia/Dubai",
  "Asia/Singapore",
  "Asia/Tokyo",
  "Asia/Bangkok",
  "Asia/Colombo",
  "Asia/Dhaka",
  "Asia/Kathmandu",
  "Europe/London",
  "Europe/Berlin",
  "Europe/Paris",
  "Europe/Zurich",
  "America/New_York",
  "America/Chicago",
  "America/Denver",
  "America/Los_Angeles",
  "America/Toronto",
  "Australia/Sydney",
  "Pacific/Auckland",
];

export const PROFILE_REPORT_FORMAT_OPTIONS: readonly {
  value: ReportExportFormat;
  label: string;
}[] = [
  { value: "pdf", label: "PDF Financial Statement (.pdf)" },
  { value: "xlsx", label: "Excel Workbook (.xlsx)" },
  { value: "csv", label: "Comma-Separated Values (.csv)" },
];

export const PROFILE_DOCUMENT_KIND_OPTIONS: readonly {
  value: SupportedDocumentKind;
  label: string;
}[] = [
  { value: "invoice", label: "Invoice or Bill (invoice)" },
  { value: "bank_statement", label: "Bank Statement (bank_statement)" },
  { value: "other", label: "Other Supporting Record (other)" },
];

export const PROFILE_GST_RETURN_VIEW_OPTIONS: readonly {
  value: GstReturnViewPreference;
  label: string;
}[] = [
  { value: "gstr1", label: "GSTR-1 (Outward Supplies)" },
  { value: "gstr3b", label: "GSTR-3B (Monthly Summary & ITC)" },
];

export const MAX_AVATAR_UPLOAD_BYTES = 2 * 1024 * 1024;
export const ALLOWED_AVATAR_MIME_TYPES: ReadonlySet<string> = new Set([
  "image/png",
  "image/jpeg",
  "image/jpg",
  "image/webp",
]);

export interface EditableProfileFormState {
  displayName: string;
  jobTitle: string;
  timezone: string;
  defaultPeriod: string;
  defaultDocumentKind: SupportedDocumentKind;
  defaultReportExportFormat: ReportExportFormat;
  defaultGstReturnView: GstReturnViewPreference;
}

export interface ProfileValidationErrors {
  displayName?: string;
  jobTitle?: string;
  defaultPeriod?: string;
}
