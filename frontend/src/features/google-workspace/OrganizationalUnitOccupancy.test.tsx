import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, getGoogleWorkspaceOrganizationalUnitOccupancy } from "../../api/client";
import type { GoogleWorkspaceOrganizationalUnitOccupancy } from "../../types";
import { OrganizationalUnitOccupancy } from "./OrganizationalUnitOccupancy";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, getGoogleWorkspaceOrganizationalUnitOccupancy: vi.fn() };
});

const unit = { id: "id:sales", name: "Sales", path: "/Sales" };

function occupancy(
  overrides: Partial<GoogleWorkspaceOrganizationalUnitOccupancy> = {}
): GoogleWorkspaceOrganizationalUnitOccupancy {
  return {
    org_unit_id: "id:sales",
    name: "Sales",
    path: "/Sales",
    child_org_unit_count: 2,
    descendant_org_unit_count: 5,
    users: {
      status: "complete",
      direct_user_count: 3,
      subtree_user_count: 11,
      excluded_user_count: 0,
      pages_read: 1,
      page_budget: 20,
      page_size: 500
    },
    admin_coverage: {
      status: "complete",
      unavailable_reason: null,
      assignments: [
        {
          assignment_id: "202",
          role_id: "12",
          role_name: "Help Desk Admin",
          is_super_admin_role: false,
          assignee_type: "USER",
          assigned_to: "100000000000000000002",
          org_unit_id: "root",
          org_unit_path: "/",
          inherited: true
        },
        {
          assignment_id: "203",
          role_id: "13",
          role_name: null,
          is_super_admin_role: false,
          assignee_type: "GROUP",
          assigned_to: "100000000000000000003",
          org_unit_id: "sales",
          org_unit_path: "/Sales",
          inherited: false
        }
      ],
      customer_scope_assignment_count: 1,
      descendant_scope_assignment_count: 4
    },
    read_only: true,
    ...overrides
  };
}

describe("OrganizationalUnitOccupancy", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("does not call Google until the user loads occupancy", async () => {
    const user = userEvent.setup();
    vi.mocked(getGoogleWorkspaceOrganizationalUnitOccupancy).mockResolvedValue(occupancy());
    render(<OrganizationalUnitOccupancy organizationId="organization-1" unit={unit} />);

    expect(screen.getByRole("heading", { name: "Occupancy and admin coverage" })).toBeVisible();
    expect(getGoogleWorkspaceOrganizationalUnitOccupancy).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Load occupancy" }));

    expect(await screen.findByText("Users directly in this unit")).toBeVisible();
    expect(screen.getByText("3")).toBeVisible();
    expect(screen.getByText("11")).toBeVisible();
    expect(screen.getByText("Help Desk Admin")).toBeVisible();
    expect(screen.getByText("Role 13")).toBeVisible();
    expect(screen.getByText("Inherited from parent")).toBeVisible();
    expect(screen.getByText("This unit")).toBeVisible();
    expect(screen.getByText(/Customer-wide assignments/)).toHaveTextContent(": 1.");
    expect(screen.getByRole("button", { name: "Refresh occupancy" })).toBeEnabled();
    expect(getGoogleWorkspaceOrganizationalUnitOccupancy).toHaveBeenCalledWith(
      "organization-1",
      "id:sales",
      expect.any(AbortSignal)
    );
  });

  it("marks counts as lower bounds when the read budget is exhausted", async () => {
    const user = userEvent.setup();
    vi.mocked(getGoogleWorkspaceOrganizationalUnitOccupancy).mockResolvedValue(
      occupancy({
        users: {
          status: "incomplete",
          direct_user_count: 9000,
          subtree_user_count: 10000,
          excluded_user_count: 0,
          pages_read: 20,
          page_budget: 20,
          page_size: 500
        }
      })
    );
    render(<OrganizationalUnitOccupancy organizationId="organization-1" unit={unit} />);

    await user.click(screen.getByRole("button", { name: "Load occupancy" }));

    expect(await screen.findByText("User count incomplete")).toBeVisible();
    expect(screen.getByText("at least 9000")).toBeVisible();
    expect(screen.getByText("at least 10000")).toBeVisible();
  });

  it("shows unavailable admin coverage without hiding user counts", async () => {
    const user = userEvent.setup();
    vi.mocked(getGoogleWorkspaceOrganizationalUnitOccupancy).mockResolvedValue(
      occupancy({
        admin_coverage: {
          status: "unavailable",
          unavailable_reason: "missing_scope_or_permission",
          assignments: [],
          customer_scope_assignment_count: 0,
          descendant_scope_assignment_count: 0
        }
      })
    );
    render(<OrganizationalUnitOccupancy organizationId="organization-1" unit={unit} />);

    await user.click(screen.getByRole("button", { name: "Load occupancy" }));

    expect(await screen.findByText("Admin coverage unavailable")).toBeVisible();
    expect(screen.getByText(/rolemanagement\.readonly/)).toBeVisible();
    expect(screen.getByText("11")).toBeVisible();
  });

  it("explains a missing scope error and allows retry", async () => {
    const user = userEvent.setup();
    vi.mocked(getGoogleWorkspaceOrganizationalUnitOccupancy).mockRejectedValueOnce(
      new ApiError("Denied", 403, "missing_scope_or_permission")
    );
    render(<OrganizationalUnitOccupancy organizationId="organization-1" unit={unit} />);

    await user.click(screen.getByRole("button", { name: "Load occupancy" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/user\.readonly/);
    expect(screen.getByRole("button", { name: "Load occupancy" })).toBeEnabled();
  });

  it("resets loaded counts when another unit is selected", async () => {
    const user = userEvent.setup();
    vi.mocked(getGoogleWorkspaceOrganizationalUnitOccupancy).mockResolvedValue(occupancy());
    const { rerender } = render(
      <OrganizationalUnitOccupancy organizationId="organization-1" unit={unit} />
    );
    await user.click(screen.getByRole("button", { name: "Load occupancy" }));
    expect(await screen.findByText("Users directly in this unit")).toBeVisible();

    rerender(
      <OrganizationalUnitOccupancy
        organizationId="organization-1"
        unit={{ id: "id:support", name: "Support", path: "/Support" }}
      />
    );

    expect(screen.queryByText("Users directly in this unit")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load occupancy" })).toBeVisible();
  });
});
