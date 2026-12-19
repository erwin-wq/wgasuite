import type { GoogleWorkspaceRoleAssignment } from "../../types";

/**
 * Human-readable OU scope for an OU-scoped role assignment. Paths come from the backend's
 * read-only OU lookup; an unmatched or unavailable lookup keeps the raw immutable ID visible.
 */
export function orgUnitScopeLabel(assignment: GoogleWorkspaceRoleAssignment): string | null {
  if (assignment.scope_type !== "ORG_UNIT") return null;
  const id = assignment.org_unit_id;
  if (assignment.org_unit_resolution === "resolved" && assignment.org_unit_path) {
    return assignment.org_unit_path;
  }
  if (!id) return "Unknown OU";
  if (assignment.org_unit_resolution === "unavailable") return `OU path unavailable (${id})`;
  return `Unknown OU (${id})`;
}
