import { describe, expect, it } from "vitest";

import type { GoogleWorkspaceRoleAssignment } from "../../types";
import { orgUnitScopeLabel } from "./adminRoleScope";

const base: GoogleWorkspaceRoleAssignment = {
  assignment_id: "2001",
  role_id: "1001",
  assigned_to: "1",
  assignee_type: "USER",
  scope_type: "ORG_UNIT",
  org_unit_id: "03ph8a2z1sales",
  condition: null,
  expires_at: null,
  expired: false
};

describe("orgUnitScopeLabel", () => {
  it("returns null for customer-wide assignments", () => {
    expect(orgUnitScopeLabel({ ...base, scope_type: "CUSTOMER", org_unit_id: null })).toBeNull();
  });

  it("prefers a resolved path", () => {
    expect(
      orgUnitScopeLabel({ ...base, org_unit_path: "/Sales", org_unit_resolution: "resolved" })
    ).toBe("/Sales");
  });

  it("keeps the raw ID visible for unknown, unavailable and legacy responses", () => {
    expect(orgUnitScopeLabel({ ...base, org_unit_resolution: "unknown" })).toBe(
      "Unknown OU (03ph8a2z1sales)"
    );
    expect(orgUnitScopeLabel({ ...base, org_unit_resolution: "unavailable" })).toBe(
      "OU path unavailable (03ph8a2z1sales)"
    );
    expect(orgUnitScopeLabel(base)).toBe("Unknown OU (03ph8a2z1sales)");
    expect(orgUnitScopeLabel({ ...base, org_unit_id: null })).toBe("Unknown OU");
  });

  it("never trusts a path that is not marked resolved", () => {
    expect(
      orgUnitScopeLabel({ ...base, org_unit_path: "/Spoofed", org_unit_resolution: "unknown" })
    ).toBe("Unknown OU (03ph8a2z1sales)");
  });
});
