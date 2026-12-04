/**
 * Deterministic client-side Indian onboarding rules (GSTIN Mod-36, PAN, PIN, mobile, FY).
 * Mirrors `backend/rules/gst/onboarding_rules.py` without performing authoritative checks
 * or treating format validation as proof of government registration.
 */

import type {
  OnboardingAccountingBasis,
  OnboardingBusinessConstitution,
  OnboardingBusinessType,
  OnboardingFilingFrequency,
} from "../types/api";

export interface IndianStateOption {
  code: string;
  name: string;
}

export const INDIAN_STATES_AND_UTS: readonly IndianStateOption[] = [
  { code: "01", name: "Jammu and Kashmir" },
  { code: "02", name: "Himachal Pradesh" },
  { code: "03", name: "Punjab" },
  { code: "04", name: "Chandigarh" },
  { code: "05", name: "Uttarakhand" },
  { code: "06", name: "Haryana" },
  { code: "07", name: "Delhi" },
  { code: "08", name: "Rajasthan" },
  { code: "09", name: "Uttar Pradesh" },
  { code: "10", name: "Bihar" },
  { code: "11", name: "Sikkim" },
  { code: "12", name: "Arunachal Pradesh" },
  { code: "13", name: "Nagaland" },
  { code: "14", name: "Manipur" },
  { code: "15", name: "Mizoram" },
  { code: "16", name: "Tripura" },
  { code: "17", name: "Meghalaya" },
  { code: "18", name: "Assam" },
  { code: "19", name: "West Bengal" },
  { code: "20", name: "Jharkhand" },
  { code: "21", name: "Odisha" },
  { code: "22", name: "Chhattisgarh" },
  { code: "23", name: "Madhya Pradesh" },
  { code: "24", name: "Gujarat" },
  { code: "26", name: "Dadra and Nagar Haveli and Daman and Diu" },
  { code: "27", name: "Maharashtra" },
  { code: "29", name: "Karnataka" },
  { code: "30", name: "Goa" },
  { code: "31", name: "Lakshadweep" },
  { code: "32", name: "Kerala" },
  { code: "33", name: "Tamil Nadu" },
  { code: "34", name: "Puducherry" },
  { code: "35", name: "Andaman and Nicobar Islands" },
  { code: "36", name: "Telangana" },
  { code: "37", name: "Andhra Pradesh" },
  { code: "38", name: "Ladakh" },
  { code: "97", name: "Other Territory" },
] as const;

export const BUSINESS_TYPE_LABELS: ReadonlyArray<{
  value: OnboardingBusinessType;
  label: string;
}> = [
  { value: "retail_shop", label: "Retail shop" },
  { value: "wholesale_distribution", label: "Wholesale / distribution" },
  { value: "service_business", label: "Service business" },
  { value: "manufacturing", label: "Manufacturing" },
  { value: "professional_services", label: "Professional services" },
  { value: "other", label: "Other" },
];

export const BUSINESS_CONSTITUTION_LABELS: ReadonlyArray<{
  value: OnboardingBusinessConstitution;
  label: string;
}> = [
  { value: "sole_proprietorship", label: "Sole proprietorship" },
  { value: "partnership", label: "Partnership firm" },
  { value: "llp", label: "Limited Liability Partnership (LLP)" },
  { value: "private_limited", label: "Private Limited Company" },
  { value: "one_person_company", label: "One Person Company (OPC)" },
  { value: "public_limited", label: "Public Limited Company" },
  { value: "huf", label: "Hindu Undivided Family (HUF)" },
  { value: "trust_society", label: "Trust / Society" },
  { value: "other", label: "Other" },
];

export const ACCOUNTING_BASIS_OPTIONS: ReadonlyArray<{
  value: OnboardingAccountingBasis;
  label: string;
  description: string;
}> = [
  {
    value: "accrual",
    label: "Accrual basis (Recommended)",
    description: "Records invoices, bills, and GST obligations when earned or incurred.",
  },
  {
    value: "cash",
    label: "Cash basis",
    description: "Tracks income and expenses primarily when cash/bank settles.",
  },
];

export const FILING_FREQUENCY_OPTIONS: ReadonlyArray<{
  value: OnboardingFilingFrequency;
  label: string;
}> = [
  { value: "monthly", label: "Monthly GST returns (GSTR-1 & GSTR-3B)" },
  { value: "quarterly", label: "Quarterly (QRMP scheme)" },
  { value: "composition", label: "Composition scheme (CMP-08 / GSTR-4)" },
  { value: "none", label: "Not applicable (Non-GST business)" },
];

const MOD36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";
const GSTIN_REGEX = /^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/;
const PAN_REGEX = /^[A-Z]{5}[0-9]{4}[A-Z]$/;
const PAN_ENTITY_CODES = new Set(["A", "B", "C", "F", "G", "H", "J", "L", "P", "T"]);
const PIN_REGEX = /^[1-9][0-9]{5}$/;
const FY_REGEX = /^([0-9]{4})-([0-9]{2})$/;
const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export function findStateByCode(
  code: string | null | undefined,
): IndianStateOption | null {
  if (!code) return null;
  const trimmed = code.trim();
  return INDIAN_STATES_AND_UTS.find((s) => s.code === trimmed) ?? null;
}

export function validateIndianGstinFormat(rawGstin: string): {
  valid: boolean;
  normalized: string;
  stateCode: string | null;
  message: string | null;
} {
  const normalized = rawGstin.trim().toUpperCase();
  if (!normalized) {
    return {
      valid: false,
      normalized: "",
      stateCode: null,
      message: "Enter your 15-character GSTIN.",
    };
  }
  if (!GSTIN_REGEX.test(normalized)) {
    return {
      valid: false,
      normalized,
      stateCode: null,
      message: "GSTIN must match the 15-character Indian format (e.g. 29AABCS1429B1Z5).",
    };
  }
  const stateCode = normalized.slice(0, 2);
  if (!findStateByCode(stateCode)) {
    return {
      valid: false,
      normalized,
      stateCode,
      message: `GSTIN state code '${stateCode}' is not a valid CBIC state/UT code.`,
    };
  }

  let total = 0;
  for (let idx = 0; idx < 14; idx += 1) {
    const codePoint = MOD36.indexOf(normalized[idx]);
    const factor = idx % 2 ? 2 : 1;
    const product = codePoint * factor;
    total += Math.floor(product / 36) + (product % 36);
  }
  const expectedCheck = MOD36[(36 - (total % 36)) % 36];
  if (normalized[14] !== expectedCheck) {
    return {
      valid: false,
      normalized,
      stateCode,
      message: `GSTIN failed Mod-36 checksum verification (expected check digit '${expectedCheck}').`,
    };
  }

  return { valid: true, normalized, stateCode, message: null };
}

export function validateIndianMobileInput(raw: string): string | null {
  const digits = raw.trim().replace(/[\s\-()]+/g, "");
  let core = digits;
  if (core.startsWith("+91")) core = core.slice(3);
  else if (core.startsWith("91") && core.length === 12) core = core.slice(2);
  else if (core.startsWith("0") && core.length === 11) core = core.slice(1);
  if (!/^[6-9][0-9]{9}$/.test(core)) {
    return "Enter a valid 10-digit Indian mobile number starting with 6-9.";
  }
  return null;
}

export function validateIndianPanInput(raw: string): string | null {
  const clean = raw.trim().toUpperCase();
  if (!clean) return null;
  if (!PAN_REGEX.test(clean)) {
    return "PAN must be 10 characters (5 letters, 4 digits, 1 letter, e.g. ABCDE1234F).";
  }
  if (!PAN_ENTITY_CODES.has(clean[3])) {
    return `PAN fourth character '${clean[3]}' is not a recognized Indian entity code.`;
  }
  return null;
}

export function validatePinCodeInput(raw: string): string | null {
  const clean = raw.trim();
  if (!PIN_REGEX.test(clean)) {
    return "Enter a valid 6-digit Indian PIN code.";
  }
  return null;
}

export function validateEmailInput(raw: string): string | null {
  const clean = raw.trim();
  if (!clean) return "Contact email is required.";
  if (!EMAIL_REGEX.test(clean)) return "Enter a valid email address.";
  return null;
}

export function validateFinancialYearInput(raw: string): string | null {
  const clean = raw.trim();
  const match = FY_REGEX.exec(clean);
  if (!match) return "Financial year must use YYYY-YY format (e.g. 2026-27).";
  const start = Number(match[1]);
  const endSuffix = Number(match[2]);
  if (endSuffix !== (start + 1) % 100) {
    return `Financial year '${clean}' must be consecutive (expected ${start}-${String((start + 1) % 100).padStart(2, "0")}).`;
  }
  return null;
}

export function defaultIndianFinancialYear(): string {
  const now = new Date();
  const startYear =
    now.getUTCMonth() + 1 >= 4 ? now.getUTCFullYear() : now.getUTCFullYear() - 1;
  return `${startYear}-${String((startYear + 1) % 100).padStart(2, "0")}`;
}

export interface OnboardingAddressForm {
  line1: string;
  line2: string;
  city: string;
  state: string;
  state_code: string;
  pin_code: string;
  country: string;
}

export interface OnboardingFormState {
  owner_full_name: string;
  owner_email: string;
  owner_mobile: string;
  owner_designation: string;
  owner_alt_contact: string;
  business_display_name: string;
  legal_business_name: string;
  business_type: OnboardingBusinessType;
  industry_category: string;
  business_constitution: OnboardingBusinessConstitution;
  business_description: string;
  logo_storage_path: string;
  gst_registered: boolean;
  gstin: string;
  gst_state_code: string;
  composition_scheme: boolean;
  pan: string;
  pan_masked_saved: string | null;
  principal_address: OnboardingAddressForm;
  billing_same_as_principal: boolean;
  billing_address: OnboardingAddressForm;
  financial_year: string;
  accounting_basis: OnboardingAccountingBasis;
  base_currency: string;
  filing_frequency: OnboardingFilingFrequency;
  accuracy_confirmed: boolean;
  terms_accepted: boolean;
  privacy_acknowledged: boolean;
  consent_version: string;
}

export function validateOnboardingStep(
  step: number,
  form: OnboardingFormState,
): Record<string, string> {
  const errors: Record<string, string> = {};

  if (step === 1) {
    if (form.owner_full_name.trim().length < 2) {
      errors.owner_full_name = "Full legal name is required (at least 2 characters).";
    }
    const emailErr = validateEmailInput(form.owner_email);
    if (emailErr) errors.owner_email = emailErr;
    const mobileErr = validateIndianMobileInput(form.owner_mobile);
    if (mobileErr) errors.owner_mobile = mobileErr;
    if (form.owner_designation.trim().length < 2) {
      errors.owner_designation = "Designation or relationship to business is required.";
    }
    if (form.owner_alt_contact.trim()) {
      const altErr = validateIndianMobileInput(form.owner_alt_contact);
      if (altErr) errors.owner_alt_contact = altErr;
    }
  } else if (step === 2) {
    if (form.business_display_name.trim().length < 2) {
      errors.business_display_name = "Shop or business display name is required.";
    }
    if (
      form.business_constitution !== "sole_proprietorship" &&
      form.legal_business_name.trim().length < 2
    ) {
      errors.legal_business_name =
        "Legal registered business name is required for non-proprietorship entities.";
    }
    if (form.industry_category.trim().length < 2) {
      errors.industry_category = "Industry or business category is required.";
    }
  } else if (step === 3) {
    if (form.gst_registered) {
      const gstRes = validateIndianGstinFormat(form.gstin);
      if (!gstRes.valid) {
        errors.gstin = gstRes.message ?? "Valid GSTIN is required.";
      }
      if (!form.gst_state_code || !findStateByCode(form.gst_state_code)) {
        errors.gst_state_code = "Select a valid GST registration state.";
      } else if (gstRes.stateCode && gstRes.stateCode !== form.gst_state_code) {
        errors.gst_state_code = `GST registration state must match GSTIN prefix (${gstRes.stateCode}).`;
      }
    } else if (form.gstin.trim()) {
      errors.gstin = "Clear GSTIN or enable GST registered = Yes.";
    }
    if (form.pan.trim()) {
      const panErr = validateIndianPanInput(form.pan);
      if (panErr) {
        errors.pan = panErr;
      } else if (
        form.gst_registered &&
        validateIndianGstinFormat(form.gstin).valid &&
        form.gstin.trim().toUpperCase().slice(2, 12) !== form.pan.trim().toUpperCase()
      ) {
        errors.pan = "PAN must match characters 3–12 embedded inside the supplied GSTIN.";
      }
    }
  } else if (step === 4) {
    if (form.principal_address.line1.trim().length < 2) {
      errors.principal_line1 = "Principal address line 1 is required.";
    }
    if (form.principal_address.city.trim().length < 1) {
      errors.principal_city = "City or town is required.";
    }
    if (!findStateByCode(form.principal_address.state_code)) {
      errors.principal_state_code = "Select a valid Indian state or UT.";
    }
    const pinErr = validatePinCodeInput(form.principal_address.pin_code);
    if (pinErr) errors.principal_pin_code = pinErr;

    if (!form.billing_same_as_principal) {
      if (form.billing_address.line1.trim().length < 2) {
        errors.billing_line1 = "Billing address line 1 is required.";
      }
      if (form.billing_address.city.trim().length < 1) {
        errors.billing_city = "Billing city or town is required.";
      }
      if (!findStateByCode(form.billing_address.state_code)) {
        errors.billing_state_code = "Select a valid billing Indian state or UT.";
      }
      const billPinErr = validatePinCodeInput(form.billing_address.pin_code);
      if (billPinErr) errors.billing_pin_code = billPinErr;
    }
  } else if (step === 5) {
    const fyErr = validateFinancialYearInput(form.financial_year);
    if (fyErr) errors.financial_year = fyErr;
    if (form.base_currency.trim().toUpperCase() !== "INR") {
      errors.base_currency = "Base currency must be INR.";
    }
    if (form.gst_registered && form.filing_frequency === "none") {
      errors.filing_frequency =
        "Select Monthly, Quarterly, or Composition for GST filing.";
    }
    if (!form.gst_registered && form.filing_frequency !== "none") {
      errors.filing_frequency = "Non-GST businesses must use 'Not applicable'.";
    }
  } else if (step === 6) {
    if (!form.accuracy_confirmed) {
      errors.accuracy_confirmed =
        "Confirm that all registration information is accurate.";
    }
    if (!form.terms_accepted) {
      errors.terms_accepted = "Accept the Terms of Service to register your business.";
    }
    if (!form.privacy_acknowledged) {
      errors.privacy_acknowledged = "Acknowledge the Privacy Policy to proceed.";
    }
  }

  return errors;
}
