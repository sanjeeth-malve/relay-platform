import type {
  InvitationAcceptOut,
  InvitationAuthFlowCreateOut,
  InvitationAuthFlowRedeemOut,
  InvitationCreateRequest,
  InvitationInspectOut,
  InvitationListOut,
  InvitationStatus,
  OrganizationInvitationOut,
} from "../../types/api";
import { apiFetchJson } from "./client";
import type { ApiCallOverrides } from "./endpoints";

export interface ListInvitationsQuery {
  status?: InvitationStatus | null;
}

/**
 * List Reviewer invitations for the active Client owner's organization.
 * Backend enforces active Client owner membership (`403` otherwise).
 */
export async function listInvitations(
  query: ListInvitationsQuery = {},
  overrides: ApiCallOverrides = {},
): Promise<InvitationListOut> {
  return apiFetchJson<InvitationListOut>({
    path: "/api/v1/invitations",
    method: "GET",
    query: query.status ? { status: query.status } : undefined,
    ...overrides,
  });
}

/**
 * Create a Reviewer invitation for the active Client owner's organization.
 * Backend enqueues email delivery transactionally into `email_outbox`.
 */
export async function createInvitation(
  payload: Pick<InvitationCreateRequest, "email"> & { expires_in_hours?: number },
  overrides: ApiCallOverrides = {},
): Promise<OrganizationInvitationOut> {
  return apiFetchJson<OrganizationInvitationOut>({
    path: "/api/v1/invitations",
    method: "POST",
    body: {
      email: payload.email.trim(),
      expires_in_hours: payload.expires_in_hours ?? 72,
    },
    ...overrides,
  });
}

/**
 * Resend a pending Reviewer invitation (rotates token and enqueues fresh delivery).
 */
export async function resendInvitation(
  invitationId: string,
  overrides: ApiCallOverrides = {},
): Promise<OrganizationInvitationOut> {
  return apiFetchJson<OrganizationInvitationOut>({
    path: `/api/v1/invitations/${encodeURIComponent(invitationId)}/resend`,
    method: "POST",
    ...overrides,
  });
}

/**
 * Cancel a pending Reviewer invitation.
 */
export async function cancelInvitation(
  invitationId: string,
  overrides: ApiCallOverrides = {},
): Promise<OrganizationInvitationOut> {
  return apiFetchJson<OrganizationInvitationOut>({
    path: `/api/v1/invitations/${encodeURIComponent(invitationId)}/cancel`,
    method: "POST",
    ...overrides,
  });
}

/**
 * Inspect an invitation token without requiring authentication.
 * Returns masked email, organization name, expiry, and `can_accept` state.
 */
export async function inspectInvitation(
  token: string,
  overrides: ApiCallOverrides = {},
): Promise<InvitationInspectOut> {
  return apiFetchJson<InvitationInspectOut>({
    path: "/api/v1/invitations/inspect",
    method: "POST",
    body: { token: token.trim() },
    skipUnauthorizedHandler: true,
    ...overrides,
  });
}

/**
 * Exchange a pending invitation token for a short-lived opaque auth flow handle.
 * Never persists raw invitation tokens in browser storage.
 */
export async function createInvitationAuthFlow(
  token: string,
  overrides: ApiCallOverrides = {},
): Promise<InvitationAuthFlowCreateOut> {
  return apiFetchJson<InvitationAuthFlowCreateOut>({
    path: "/api/v1/invitations/auth-flow",
    method: "POST",
    body: { token: token.trim() },
    skipUnauthorizedHandler: true,
    ...overrides,
  });
}

/**
 * Redeem an opaque invitation flow handle after Supabase authentication.
 * Validates email verification and recipient email match without granting membership yet.
 */
export async function redeemInvitationAuthFlow(
  flowId: string,
  overrides: ApiCallOverrides = {},
): Promise<InvitationAuthFlowRedeemOut> {
  return apiFetchJson<InvitationAuthFlowRedeemOut>({
    path: "/api/v1/invitations/auth-flow/redeem",
    method: "POST",
    body: { flow_id: flowId.trim() },
    ...overrides,
  });
}

/**
 * Accept an invitation as the authenticated, email-verified user matching the invited email.
 * Accepts either the in-memory raw token or a redeemed `accept_proof`.
 */
export async function acceptInvitation(
  payload: string | { token?: string; accept_proof?: string },
  overrides: ApiCallOverrides = {},
): Promise<InvitationAcceptOut> {
  const body =
    typeof payload === "string"
      ? { token: payload.trim() }
      : payload.accept_proof
        ? { accept_proof: payload.accept_proof.trim() }
        : { token: (payload.token ?? "").trim() };
  return apiFetchJson<InvitationAcceptOut>({
    path: "/api/v1/invitations/accept",
    method: "POST",
    body,
    ...overrides,
  });
}
