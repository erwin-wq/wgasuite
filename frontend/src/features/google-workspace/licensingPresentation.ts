import { ApiError } from "../../api/client";
import type { GoogleWorkspaceLicenseProduct } from "../../types";
import { LICENSING_SCOPE } from "./scopes";

export const LICENSING_SCOPE_MESSAGE = `Licensing scope not granted. Add ${LICENSING_SCOPE} to this connector's Domain-Wide Delegation client in the Google Admin console and verify the delegated administrator can read licenses. WGASuite only reads licenses with this scope.`;

export function licensingErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "License information could not be loaded. Check the connection and try again.";
  }
  if (error.code === "licensing_scope_not_granted") return LICENSING_SCOPE_MESSAGE;
  if (error.code === "licensing_api_not_enabled") {
    return "The Enterprise License Manager API is not enabled in the service account's Google Cloud project. Enable it, then try again.";
  }
  if (error.code === "google_user_not_found") {
    return "Google no longer returns this user. Refresh the lookup.";
  }
  if (
    error.code === "missing_scope_or_permission" ||
    error.code === "delegation_rejected" ||
    error.code === "google_forbidden"
  ) {
    return "Google denied the Directory read WGASuite uses to verify the tenant before reading licenses. Verify the connector's read-only Directory scope and delegated administrator.";
  }
  if (error.code === "google_rate_limited") {
    return "Google rate-limited the license request. Wait a moment and try again.";
  }
  if (
    error.code === "google_service_unavailable" ||
    error.code === "google_network_error" ||
    error.code === "google_timeout"
  ) {
    return "Google is temporarily unavailable. Try again shortly.";
  }
  if (error.status === 409) {
    return "The Google Workspace connector is not ready. Complete and test the connection first.";
  }
  if (error.status === 403) {
    return "You do not have permission to view licenses for this customer.";
  }
  return "License information could not be loaded. Check the connection and try again.";
}

export function availabilityLabel(product: GoogleWorkspaceLicenseProduct): string {
  if (product.availability === "available") return "Available";
  if (product.availability === "incomplete") return "Incomplete";
  if (product.availability === "not_checked") return "Not checked";
  return product.unavailable_reason === "forbidden"
    ? "Not available or not permitted"
    : "Not available";
}
