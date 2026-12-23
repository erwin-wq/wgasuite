import { ApiError } from "../../api/client";

const AMBIGUOUS_CODES = new Set([
  "google_timeout",
  "google_network_error",
  "google_service_unavailable"
]);

/** Google may have applied the change; only a read-only reconciliation may follow, never a resubmit. */
export function isAmbiguousGroupMembershipError(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.reconciliationAvailable &&
    AMBIGUOUS_CODES.has(error.code ?? "")
  );
}

/** User-facing text for group reads and direct membership changes. */
export function groupErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "The Google Groups request could not be completed. Check the connection and try again.";
  }
  const messages: Record<string, string> = {
    google_group_not_found: "This group no longer exists in the selected Workspace customer.",
    google_tenant_mismatch: "The group or user does not belong to the selected Workspace customer.",
    group_member_already_exists: "That user is already a direct member. Refresh the member list.",
    group_member_not_found: "That direct membership no longer exists. Refresh the member list.",
    group_member_unsupported: "Only direct, internal users can be changed. External and nested members are read-only.",
    group_owner_protected: "Owner memberships are protected. Manage ownership in Google Admin first.",
    group_membership_unsupported: "Google does not allow this group membership to be changed through the Directory API.",
    group_confirmation_invalid: "The confirmation is no longer valid. Review the operation again.",
    group_confirmation_expired: "The confirmation expired. Review the operation again.",
    group_confirmation_used: "This change was already submitted. Refresh members before continuing.",
    missing_scope_or_permission: "Authorize the Directory group scope and verify the delegated administrator's Groups privilege.",
    google_rate_limited: "Google rate-limited this request. Wait before trying again."
  };
  if (error.code && messages[error.code]) return messages[error.code];
  if (AMBIGUOUS_CODES.has(error.code ?? "")) {
    return "Google did not return a reliable result. The change was not retried.";
  }
  if (error.status === 403) return "Administrator access is required for this organization.";
  return error.message;
}

/** User-facing text for reading one user's direct group memberships. */
export function membershipsErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "Group memberships could not be loaded. Check the connection and try again.";
  }

  const messages: Record<string, string> = {
    google_operation_budget_exceeded:
      "This page exceeded the safe verification limit. Reduce the page size and try again.",
    google_page_token_invalid:
      "This result page expired. Refresh memberships to start again.",
    missing_scope_or_permission:
      "Google denied this request. Verify the read-only Directory group scope and delegated administrator privileges.",
    google_rate_limited: "Google rate-limited this request. Wait a moment and try again.",
    google_timeout: "Google timed out while verifying memberships. Try again shortly.",
    google_network_error: "Google could not be reached. Check the connection and try again.",
    google_service_unavailable: "Google is temporarily unavailable. Try again shortly."
  };
  if (error.code && messages[error.code]) return messages[error.code];
  if (error.status === 403) return "Administrator access is required for this organization.";
  return error.message;
}
