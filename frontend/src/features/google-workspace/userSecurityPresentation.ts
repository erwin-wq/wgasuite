import { ApiError } from "../../api/client";
import type { GoogleWorkspaceUserSecuritySection } from "../../types";
import { DIRECTORY_USER_SECURITY_SCOPE } from "./scopes";

export const USER_SECURITY_SCOPE_MESSAGE = `Scope not granted. Add ${DIRECTORY_USER_SECURITY_SCOPE} to this connector's Domain-Wide Delegation client in the Google Admin console. Google has no read-only variant of this scope; WGASuite only reads with it.`;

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
