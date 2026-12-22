import { ApiError } from "../../api/client";
import type { GoogleWorkspaceUserSecuritySection } from "../../types";
import { DIRECTORY_USER_SECURITY_SCOPE } from "./scopes";

export const USER_SECURITY_SCOPE_MESSAGE = `Scope not granted. Add ${DIRECTORY_USER_SECURITY_SCOPE} to this connector's Domain-Wide Delegation client in the Google Admin console. Google has no read-only variant of this scope; WGASuite reads with it and only writes through the guarded single-item revoke and delete actions.`;

export function securitySectionMessage(section: GoogleWorkspaceUserSecuritySection): string {
  switch (section.reason) {
    case "scope_missing":
      return USER_SECURITY_SCOPE_MESSAGE;
    case "forbidden":
      return "Google denied this read for the delegated administrator. Verify its administrator privileges for user security settings.";
    case "rate_limited":
      return "Google rate-limited this read. Wait a moment and refresh.";
    case "temporarily_unavailable":
      return "Google is temporarily unavailable. Refresh shortly.";
    case "invalid_response":
      return "Google returned a response WGASuite could not verify, so it is not shown.";
    default:
      return "This information could not be loaded. Refresh to try again.";
  }
}

export function userSecurityErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "Security information could not be loaded. Check the connection and try again.";
  }
  if (error.code === "google_user_not_found") return "Google no longer returns this user. Refresh the lookup.";
  if (
    error.code === "missing_scope_or_permission" ||
    error.code === "delegation_rejected" ||
    error.code === "google_forbidden"
  ) {
    return "Google denied the Directory read WGASuite uses to verify this user. Verify the connector's read-only Directory scope and delegated administrator.";
  }
  if (error.code === "google_rate_limited") return "Google rate-limited the request. Wait a moment and try again.";
  if (
    error.code === "google_service_unavailable" ||
    error.code === "google_network_error" ||
    error.code === "google_timeout"
  ) {
    return "Google is temporarily unavailable. Try again shortly.";
  }
  if (error.status === 409) return "The Google Workspace connector is not ready. Complete and test the connection first.";
  if (error.status === 403) return "You do not have permission to view security settings for this customer.";
  return "Security information could not be loaded. Check the connection and try again.";
}

/** DIR-001.5 guarded write errors: precise, never leaks Google response content. */
export function userSecurityWriteError(error: unknown): string {
  if (!(error instanceof ApiError)) return "The change could not be completed safely.";
  switch (error.code) {
    case "user_security_write_reauthentication_failed":
      return "Your WGASuite password was not accepted. Nothing was prepared.";
    case "user_security_write_item_not_found":
      return "Google no longer returns this item for the user. Nothing was sent; refresh the security panel.";
    case "user_security_write_target_protected":
      return "This user holds an administrator role. Only a WGASuite platform administrator can change administrator accounts here.";
    case "google_user_admin_protected":
      return "The connector's delegated administrator account is protected and cannot be changed here.";
    case "google_user_self_protected":
      return "You cannot change your own account here.";
    case "google_user_service_account_protected":
      return "The connector's service account is protected.";
    case "google_user_guest_protected":
      return "Guest accounts cannot be changed here.";
    case "google_user_archived":
    case "google_user_deleted":
      return "Archived and deleted users cannot be changed here.";
    case "user_security_write_privilege_required":
      return "This change requires the connector's delegated administrator to be a customer-wide super administrator.";
    case "user_security_write_rejected":
      return "Google refused the request. Nothing was retried; review the user's security settings in the Admin console.";
    case "user_security_write_unresolved":
      return "An earlier change to this item has an unknown outcome. Resolve it before a new change.";
    case "user_security_write_in_progress":
      return "Another administrator's preview or another change for this user is in progress. Try again after it has finished or expired.";
    case "user_security_write_typed_confirmation_invalid":
      return "The typed confirmation does not match. Nothing was sent to Google.";
    case "user_security_write_state_changed":
    case "user_security_write_confirmation_expired":
    case "user_security_write_confirmation_used":
    case "user_security_write_confirmation_invalid":
    case "user_security_write_reauthentication_required":
      return "The user, the item, the tenant connection, session or approval changed. Close this dialog, refresh and try again.";
    case "user_security_write_reconciliation_not_available":
      return "No unresolved change with this reference exists, or its Google request may still be running. Try again later.";
    case "missing_scope_or_permission":
    case "delegation_rejected":
      return "Google denied the request. Verify that the connector's Domain-Wide Delegation client has the user security scope.";
    case "google_rate_limited":
      return "Google rate-limited the request. Nothing was retried; wait a moment and try again.";
    case "google_service_unavailable":
    case "google_network_error":
    case "google_timeout":
      return "Google is temporarily unavailable. Try again shortly.";
    default:
      return error.message;
  }
}
