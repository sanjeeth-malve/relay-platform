const TAB_INVITE_FLOW_STORAGE_KEY = "relay_tab_invite_flow_id_v1";
const INVITATION_ACCEPT_PATH = "/invitations/accept";
const FLOW_ID_PATTERN = /^[A-Za-z0-9_-]{16,256}$/;

/**
 * Validate an opaque server-issued `flow_id` (URL-safe base64/token characters only).
 */
export function isValidInviteFlowId(raw: unknown): raw is string {
  if (typeof raw !== "string") return false;
  const trimmed = raw.trim();
  return FLOW_ID_PATTERN.test(trimmed);
}

/**
 * Strictly validate an `/invitations/accept?invite_flow=<flow_id>` path.
 * Never accepts raw `token` parameters or external/arbitrary paths.
 */
export function sanitizeInvitationFlowReturnPath(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (
    !trimmed.startsWith(`${INVITATION_ACCEPT_PATH}?`) ||
    trimmed.startsWith("//") ||
    trimmed.includes("\\") ||
    [...trimmed].some((ch) => {
      const code = ch.charCodeAt(0);
      return code <= 0x1f || code === 0x7f;
    })
  ) {
    return null;
  }
  try {
    const parsed = new URL(trimmed, "https://relay.invalid");
    if (
      parsed.origin !== "https://relay.invalid" ||
      parsed.pathname !== INVITATION_ACCEPT_PATH ||
      parsed.hash !== ""
    ) {
      return null;
    }
    const keys = Array.from(parsed.searchParams.keys());
    if (keys.length !== 1 || keys[0] !== "invite_flow") {
      return null;
    }
    const values = parsed.searchParams.getAll("invite_flow");
    if (values.length !== 1) {
      return null;
    }
    const flowId = values[0].trim();
    if (!isValidInviteFlowId(flowId)) {
      return null;
    }
    return `${INVITATION_ACCEPT_PATH}?invite_flow=${encodeURIComponent(flowId)}`;
  } catch {
    return null;
  }
}

/**
 * Persist ONLY the opaque `flow_id` in tab-scoped `sessionStorage` for same-tab OAuth.
 * Never stores raw invitation tokens, passwords, or Supabase tokens.
 */
export function saveTabInviteFlowId(flowId: string): boolean {
  if (!isValidInviteFlowId(flowId) || typeof window === "undefined") {
    return false;
  }
  try {
    window.sessionStorage.setItem(TAB_INVITE_FLOW_STORAGE_KEY, flowId.trim());
    return true;
  } catch {
    return false;
  }
}

export function peekTabInviteFlowId(): string | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(TAB_INVITE_FLOW_STORAGE_KEY);
    if (!raw) return null;
    if (!isValidInviteFlowId(raw)) {
      clearTabInviteFlowId();
      return null;
    }
    return raw.trim();
  } catch {
    return null;
  }
}

export function clearTabInviteFlowId(): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.removeItem(TAB_INVITE_FLOW_STORAGE_KEY);
  } catch {
    // Ignore storage errors in restricted environments.
  }
}

export function consumeTabInviteFlowId(): string | null {
  const flowId = peekTabInviteFlowId();
  clearTabInviteFlowId();
  return flowId;
}
