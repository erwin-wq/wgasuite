import { ApiError } from "../../api/client";

export const GROUP_NAME_MAX_LENGTH = 73;
export const GROUP_DESCRIPTION_MAX_LENGTH = 4096;

const REVIEW_AGAIN_CODES = new Set([
  "group_change_state_changed",
  "group_change_confirmation_expired",
  "group_change_confirmation_invalid"
]);

/** User-facing text for DIR-002.2 group create/update failures. */
export function groupChangeError(error: unknown): string {
  if (!(error instanceof ApiError)) return "The group change could not be completed safely.";
  if (REVIEW_AGAIN_CODES.has(error.code ?? "")) {
    return "The group, the address, the connection or the protected preview changed. Nothing was sent to Google; review the change again.";
  }
  if (error.code === "group_change_reauthentication_failed") {
    return "Your WGASuite password was not accepted. No group change was prepared.";
  }
  if (error.code === "group_change_reauthentication_required") {
    return "Recent reauthentication for this exact group is required. Enter your password and review again.";
  }
  if (error.code === "group_change_unresolved" || error.code === "group_change_confirmation_used") {
    return `${error.message} If an earlier change was reported as unknown, resolve it with its reference first.`;
  }
  if (error.code === "group_change_resolution_too_early") {
    return "Google can take several minutes to show a new group. Wait at least 10 minutes after the creation was submitted, then resolve it again. The address stays reserved until then.";
  }
  if (error.code === "missing_scope_or_permission") {
    return "Authorize the Directory group scope and verify the delegated administrator's Groups privilege.";
  }
  if (error.status === 403) return "Only customer administrators can create or change groups.";
  return error.message;
}
