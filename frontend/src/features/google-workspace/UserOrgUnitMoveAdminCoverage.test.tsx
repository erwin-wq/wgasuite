import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type {
  GoogleWorkspaceUserOrgUnitMoveAdminCoverage,
  GoogleWorkspaceUserOrgUnitMoveCoverageAssignment
} from "../../types";
import { UserOrgUnitMoveAdminCoverage } from "./UserOrgUnitMoveAdminCoverage";

function assignment(
  id: string,
  path: string,
  overrides: Partial<GoogleWorkspaceUserOrgUnitMoveCoverageAssignment> = {}
): GoogleWorkspaceUserOrgUnitMoveCoverageAssignment {
  return {
    assignment_id: id,
    role_id: "12",
    role_name: "Help Desk Admin",
    is_super_admin_role: false,
    assignee_type: "USER",
    assigned_to: `10000000000000000000${id}`,
    org_unit_id: `ou-${id}`,
    org_unit_path: path,
    ...overrides
  };
}

const complete: GoogleWorkspaceUserOrgUnitMoveAdminCoverage = {
  status: "complete",
  unavailable_reason: null,
  gained: [assignment("1", "/Engineering", { assignee_type: "GROUP", role_name: null })],
  lost: [assignment("2", "/Sales"), assignment("3", "/Sales/North")],
  unchanged: [],
  customer_scope_assignment_count: 2
};

describe("UserOrgUnitMoveAdminCoverage", () => {
  it("lists gained, lost and unchanged OU-scoped assignments with the customer-wide count", () => {
    render(<UserOrgUnitMoveAdminCoverage coverage={complete} />);

    const region = screen.getByRole("region", { name: "Admin coverage change" });
    expect(within(region).getByRole("heading", { name: "Gain administrative scope (1)" })).toBeVisible();
    expect(within(region).getByRole("heading", { name: "Lose administrative scope (2)" })).toBeVisible();
    expect(within(region).getByRole("heading", { name: "Keep administrative scope (0)" })).toBeVisible();

    const gained = within(region).getByRole("list", { name: "Gain administrative scope" });
    expect(within(gained).getByText("Role 12")).toBeVisible();
    expect(within(gained).getByText("Scope: /Engineering")).toBeVisible();
    expect(within(gained).getByText(/GROUP/)).toBeVisible();

    const lost = within(region).getByRole("list", { name: "Lose administrative scope" });
    expect(within(lost).getAllByRole("listitem")).toHaveLength(2);
    expect(within(lost).getByText("Scope: /Sales/North")).toBeVisible();

    expect(within(region).getByText("No OU-scoped assignment covers both units.")).toBeVisible();
    expect(within(region).getByText(/Customer-wide assignments \(unchanged by a move\): 2\./)).toBeVisible();
  });

  it("shows admin coverage as unavailable with the error code", () => {
    render(
      <UserOrgUnitMoveAdminCoverage
        coverage={{
          status: "unavailable",
          unavailable_reason: "missing_scope_or_permission",
          gained: [],
          lost: [],
          unchanged: [],
          customer_scope_assignment_count: 0
        }}
      />
    );

    expect(screen.getByText("Admin coverage unavailable")).toBeVisible();
    expect(screen.getByText(/missing_scope_or_permission/)).toBeVisible();
    expect(screen.getByText(/can still be reviewed and confirmed/)).toBeVisible();
    expect(screen.queryByRole("list")).not.toBeInTheDocument();
  });
});
