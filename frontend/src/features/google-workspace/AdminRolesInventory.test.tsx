import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  getGoogleWorkspaceAdminRole,
  getGoogleWorkspaceRoleAssignment,
  listGoogleWorkspaceAdminPrivileges,
  listGoogleWorkspaceAdminRoles,
  resolveGoogleWorkspaceRoleAssignmentPrincipal
} from "../../api/client";
import type { ConnectorConfig, GoogleWorkspaceAdminRoleInventory } from "../../types";
import { AdminRolesInventory } from "./AdminRolesInventory";
import { DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE } from "./scopes";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return {
    ...actual,
    getGoogleWorkspaceAdminRole: vi.fn(),
    getGoogleWorkspaceRoleAssignment: vi.fn(),
    listGoogleWorkspaceAdminPrivileges: vi.fn(),
    listGoogleWorkspaceAdminRoles: vi.fn(),
    resolveGoogleWorkspaceRoleAssignmentPrincipal: vi.fn()
  };
});

const connectedConfig: ConnectorConfig = {
  id: "connector-1",
  organization_id: "organization-1",
  connector_type: "google_workspace",
  auth_method: "service_account_domain_wide_delegation",
  status: "connected",
  display_name: "Google Workspace",
  primary_domain: "example.test",
  admin_subject_email: "admin@example.test",
  credential_provider: "managed_file",
  credentials_configured: true,
  service_account_email: "service@example.test",
  service_account_client_id: "1234567890",
  notes: null,
  created_at: "2026-11-25T08:00:00Z",
  updated_at: "2026-11-25T08:00:00Z",
  last_tested_at: "2026-11-25T08:00:00Z",
  last_error_code: null,
  last_error: null
};

const inventory: GoogleWorkspaceAdminRoleInventory = {
  roles: [
    {
      role_id: "1001",
      name: "Help Desk",
      description: "Limited user support",
      is_system_role: true,
      is_super_admin_role: false,
      privileges: [{ service_id: "02", privilege_name: "USERS_RETRIEVE" }]
    },
    {
      role_id: "1002",
      name: "Custom Security Reader",
      description: null,
      is_system_role: false,
      is_super_admin_role: false,
      privileges: []
    }
  ],
  assignments: [
    {
      assignment_id: "2001",
      role_id: "1001",
      assigned_to: "109999999999999999999",
      assignee_type: "USER",
      scope_type: "ORG_UNIT",
      org_unit_id: "id:ou-1",
      condition: "securityGroup",
      expires_at: "2026-11-01T12:30:00Z",
      expired: true
    }
  ],
  role_count: 2,
  assignment_count: 1,
  direct_assignments_only: true,
  effective_permissions_included: false,
  read_only: true
};

function renderInventory(overrides = {}) {
  return render(
    <AdminRolesInventory
      organizationId="organization-1"
      organizationName="Example Workspace"
      connectorConfig={connectedConfig}
      canRead
      {...overrides}
    />
  );
}

describe("AdminRolesInventory", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(listGoogleWorkspaceAdminRoles).mockResolvedValue(inventory);
    vi.mocked(getGoogleWorkspaceAdminRole).mockResolvedValue({
      role: inventory.roles[0],
      read_only: true
    });
    vi.mocked(getGoogleWorkspaceRoleAssignment).mockResolvedValue({
      assignment: inventory.assignments[0],
      direct_assignment: true,
      effective_permissions_included: false,
      read_only: true
    });
    vi.mocked(resolveGoogleWorkspaceRoleAssignmentPrincipal).mockResolvedValue({
      assignment: inventory.assignments[0],
      principal: {
        outcome: "verified",
        identity_type: "USER",
        principal_id: inventory.assignments[0].assigned_to,
        primary_email: "admin@example.test",
        display_name: "Workspace Administrator",
        account_status: "ACTIVE",
        reason: null
      },
      direct_assignment: true,
      effective_permissions_included: false,
      read_only: true
    });
  });

  it("renders direct-only roles without claiming effective permissions", async () => {
    renderInventory();
    expect(await screen.findByRole("table", { name: "Administrator roles" })).toBeVisible();
    expect(screen.getByText("Direct assignments, not effective permissions")).toBeVisible();
    expect(screen.getByText("Help Desk")).toBeVisible();
    expect(screen.getByText("Custom role")).toBeVisible();
    expect(screen.queryByText(/effective access granted/i)).not.toBeInTheDocument();
    expect(listGoogleWorkspaceAdminRoles).toHaveBeenCalledWith(
      "organization-1",
      expect.any(AbortSignal)
    );
  });

  it("opens authoritative role and assignment details with opaque principal data", async () => {
    const user = userEvent.setup();
    renderInventory();
    await screen.findByText("Help Desk");
    await user.type(screen.getByRole("searchbox", { name: "Search roles" }), "help");
    expect(screen.queryByText("Custom Security Reader")).not.toBeInTheDocument();
    const button = screen.getByRole("button", { name: "View details for Help Desk" });
    button.focus();
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("heading", { name: "Help Desk", level: 3 })).toBeVisible();
    expect(await screen.findByText("USERS_RETRIEVE")).toBeVisible();
    expect(getGoogleWorkspaceAdminRole).toHaveBeenCalledWith(
      "organization-1",
      "1001",
      expect.any(AbortSignal)
    );
    await user.click(screen.getByRole("button", { name: "View assignment" }));
    expect(await screen.findByRole("heading", { name: "Direct assignment" })).toBeVisible();
    expect(screen.getByText("109999999999999999999")).toBeVisible();
    expect(screen.getAllByText("Unknown OU (id:ou-1)")).toHaveLength(2);
    expect(screen.getByText("securityGroup")).toBeVisible();
    expect(screen.getByText("Expired")).toBeVisible();
    expect(resolveGoogleWorkspaceRoleAssignmentPrincipal).toHaveBeenCalledWith(
      "organization-1",
      "2001",
      expect.any(AbortSignal)
    );
    expect(screen.getAllByText("Workspace Administrator")).toHaveLength(2);
    expect(screen.getAllByText("admin@example.test")).toHaveLength(2);
    expect(screen.getByText("ACTIVE")).toBeVisible();
  });

  it("renders absent optional assignment metadata without inferring effective access", async () => {
    const user = userEvent.setup();
    vi.mocked(resolveGoogleWorkspaceRoleAssignmentPrincipal).mockResolvedValue({
      assignment: {
        ...inventory.assignments[0],
        assignee_type: "UNKNOWN",
        scope_type: "UNKNOWN",
        org_unit_id: null,
        condition: null,
        expires_at: null,
        expired: false
      },
      principal: {
        outcome: "unresolved",
        identity_type: "UNKNOWN",
        principal_id: inventory.assignments[0].assigned_to,
        primary_email: null,
        display_name: null,
        account_status: null,
        reason: "principal_type_not_authoritative"
      },
      direct_assignment: true,
      effective_permissions_included: false,
      read_only: true
    });
    renderInventory();
    await screen.findByText("Help Desk");
    await user.click(screen.getByRole("button", { name: "View details for Help Desk" }));
    await user.click(await screen.findByRole("button", { name: "View assignment" }));
    expect(await screen.findByText("No condition returned")).toBeVisible();
    expect(screen.getByText("No expiration returned")).toBeVisible();
    expect(screen.getByText("Not OU-scoped")).toBeVisible();
    expect(screen.getByText("Unknown scope")).toBeVisible();
    expect(screen.getByText(/not a calculation of effective access/i)).toBeVisible();
  });

  it("distinguishes unavailable identity lookup from an absent principal", async () => {
    const user = userEvent.setup();
    vi.mocked(resolveGoogleWorkspaceRoleAssignmentPrincipal).mockResolvedValue({
      assignment: inventory.assignments[0],
      principal: {
        outcome: "lookup_unavailable",
        identity_type: "USER",
        principal_id: inventory.assignments[0].assigned_to,
        primary_email: null,
        display_name: null,
        account_status: null,
        reason: "identity_lookup_permission_unavailable"
      },
      direct_assignment: true,
      effective_permissions_included: false,
      read_only: true
    });
    renderInventory();
    await screen.findByText("Help Desk");
    await user.click(screen.getByRole("button", { name: "View details for Help Desk" }));
    await user.click(await screen.findByRole("button", { name: "View assignment" }));
    expect(await screen.findByText("lookup unavailable")).toBeVisible();
    expect(screen.getByText("identity lookup permission unavailable")).toBeVisible();
    expect(screen.getByText("Identity not authoritatively resolved")).toBeVisible();
  });

  it("deduplicates principal resolution for duplicate direct assignees", async () => {
    const user = userEvent.setup();
    const duplicateInventory: GoogleWorkspaceAdminRoleInventory = {
      ...inventory,
      assignments: [
        inventory.assignments[0],
        { ...inventory.assignments[0], assignment_id: "2002" }
      ],
      assignment_count: 2
    };
    vi.mocked(listGoogleWorkspaceAdminRoles).mockResolvedValue(duplicateInventory);
    vi.mocked(getGoogleWorkspaceRoleAssignment).mockResolvedValue({
      assignment: duplicateInventory.assignments[1],
      direct_assignment: true,
      effective_permissions_included: false,
      read_only: true
    });
    renderInventory();
    await screen.findByText("Help Desk");
    await user.click(screen.getByRole("button", { name: "View details for Help Desk" }));
    const buttons = await screen.findAllByRole("button", { name: "View assignment" });
    await user.click(buttons[0]);
    expect(await screen.findAllByText("Workspace Administrator")).toHaveLength(3);
    await user.click(screen.getByRole("button", { name: "View assignment" }));
    await waitFor(() => expect(getGoogleWorkspaceRoleAssignment).toHaveBeenCalledTimes(1));
    expect(resolveGoogleWorkspaceRoleAssignmentPrincipal).toHaveBeenCalledTimes(1);
  });

  it("renders detail loading, deletion and retry errors", async () => {
    const user = userEvent.setup();
    vi.mocked(getGoogleWorkspaceAdminRole).mockRejectedValue(
      new ApiError("Missing", 404, "google_admin_role_not_found")
    );
    renderInventory();
    await screen.findByText("Help Desk");
    await user.click(screen.getByRole("button", { name: "View details for Help Desk" }));
    expect(await screen.findByRole("heading", { name: "Role detail unavailable" })).toBeVisible();
    expect(screen.getByText(/no longer exists/i)).toBeVisible();
  });

  it("renders a custom role with no listed privileges faithfully", async () => {
    const user = userEvent.setup();
    vi.mocked(getGoogleWorkspaceAdminRole).mockResolvedValue({
      role: inventory.roles[1],
      read_only: true
    });
    renderInventory();
    await screen.findByText("Custom Security Reader");
    await user.click(
      screen.getByRole("button", { name: "View details for Custom Security Reader" })
    );
    expect(await screen.findByText("No privilege entries were returned.")).toBeVisible();
    expect(screen.getAllByText("Custom role")).toHaveLength(2);
  });

  it("filters by role type and direct-assignment presence", async () => {
    const user = userEvent.setup();
    renderInventory();
    await screen.findByText("Help Desk");
    await user.selectOptions(screen.getByLabelText("Role type"), "custom");
    expect(screen.getByText("Custom Security Reader")).toBeVisible();
    expect(screen.queryByText("Help Desk")).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Role type"), "all");
    await user.selectOptions(screen.getByLabelText("Direct assignments"), "assigned");
    expect(screen.getByText("Help Desk")).toBeVisible();
    expect(screen.queryByText("Custom Security Reader")).not.toBeInTheDocument();
  });

  it("explains the exact least-privilege scope on authorization failure", async () => {
    vi.mocked(listGoogleWorkspaceAdminRoles).mockRejectedValue(
      new ApiError("Denied", 403, "delegation_rejected")
    );
    renderInventory();
    expect(await screen.findByRole("heading", { name: "Admin roles unavailable" })).toBeVisible();
    expect(screen.getByText(new RegExp(DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE))).toBeVisible();
  });

  it("enforces tenant, connector and actor preconditions", () => {
    const { rerender } = render(
      <AdminRolesInventory organizationId="" organizationName={null} connectorConfig={null} canRead />
    );
    expect(screen.getByRole("heading", { name: "Select an organization" })).toBeVisible();
    rerender(<AdminRolesInventory organizationId="organization-1" organizationName="Example" connectorConfig={connectedConfig} canRead={false} />);
    expect(screen.getByRole("heading", { name: "Access unavailable" })).toBeVisible();
    rerender(<AdminRolesInventory organizationId="organization-1" organizationName="Example" connectorConfig={{ ...connectedConfig, status: "configured" }} canRead />);
    expect(screen.getByRole("heading", { name: "Connect Google Workspace" })).toBeVisible();
    expect(listGoogleWorkspaceAdminRoles).not.toHaveBeenCalled();
  });

  it("drops stale tenant responses", async () => {
    let resolveFirst!: (value: GoogleWorkspaceAdminRoleInventory) => void;
    const first = new Promise<GoogleWorkspaceAdminRoleInventory>((resolve) => { resolveFirst = resolve; });
    vi.mocked(listGoogleWorkspaceAdminRoles)
      .mockReturnValueOnce(first)
      .mockResolvedValueOnce({ ...inventory, roles: [{ ...inventory.roles[0], role_id: "3001", name: "Current tenant role" }] });
    const { rerender } = renderInventory();
    rerender(<AdminRolesInventory organizationId="organization-2" organizationName="Current" connectorConfig={{ ...connectedConfig, organization_id: "organization-2" }} canRead />);
    expect(await screen.findByText("Current tenant role")).toBeVisible();
    resolveFirst({ ...inventory, roles: [{ ...inventory.roles[0], role_id: "4001", name: "Stale tenant role" }] });
    await waitFor(() => expect(screen.queryByText("Stale tenant role")).not.toBeInTheDocument());
  });

  it("aborts and drops a stale role-detail response after tenant switching", async () => {
    const user = userEvent.setup();
    let resolveDetail!: (value: { role: typeof inventory.roles[0]; read_only: true }) => void;
    const detail = new Promise<{ role: typeof inventory.roles[0]; read_only: true }>(
      (resolve) => { resolveDetail = resolve; }
    );
    vi.mocked(getGoogleWorkspaceAdminRole).mockReturnValueOnce(detail);
    const { rerender } = renderInventory();
    await screen.findByText("Help Desk");
    await user.click(screen.getByRole("button", { name: "View details for Help Desk" }));
    const staleSignal = vi.mocked(getGoogleWorkspaceAdminRole).mock.calls[0][2];
    rerender(
      <AdminRolesInventory
        organizationId="organization-2"
        organizationName="Current"
        connectorConfig={{ ...connectedConfig, organization_id: "organization-2" }}
        canRead
      />
    );
    expect(staleSignal?.aborted).toBe(true);
    resolveDetail({
      role: { ...inventory.roles[0], name: "Stale authoritative detail" },
      read_only: true
    });
    await waitFor(() => {
      expect(screen.queryByText("Stale authoritative detail")).not.toBeInTheDocument();
    });
  });

  it("renders authoritative empty state", async () => {
    vi.mocked(listGoogleWorkspaceAdminRoles).mockResolvedValue({
      roles: [], assignments: [], role_count: 0, assignment_count: 0,
      direct_assignments_only: true, effective_permissions_included: false, read_only: true
    });
    renderInventory();
    expect(await screen.findByRole("heading", { name: "No roles returned" })).toBeVisible();
  });

  it("renders resolved OU paths for OU-scoped assignments with the immutable ID kept visible", async () => {
    const resolved = {
      ...inventory.assignments[0],
      org_unit_id: "03ph8a2z1sales",
      org_unit_path: "/Sales/EMEA",
      org_unit_resolution: "resolved" as const
    };
    vi.mocked(listGoogleWorkspaceAdminRoles).mockResolvedValue({ ...inventory, assignments: [resolved] });
    vi.mocked(resolveGoogleWorkspaceRoleAssignmentPrincipal).mockResolvedValue({
      assignment: resolved,
      principal: {
        outcome: "unresolved",
        identity_type: "USER",
        principal_id: resolved.assigned_to,
        primary_email: null,
        display_name: null,
        account_status: null,
        reason: "directory_user_not_found"
      },
      direct_assignment: true,
      effective_permissions_included: false,
      read_only: true
    });
    const user = userEvent.setup();
    renderInventory();
    await user.click(await screen.findByRole("button", { name: "View details for Help Desk" }));
    expect(await screen.findByText("/Sales/EMEA")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "View assignment" }));
    expect(await screen.findByRole("heading", { name: "Direct assignment" })).toBeVisible();
    expect(screen.getAllByText("/Sales/EMEA")).toHaveLength(2);
    expect(screen.getByText("03ph8a2z1sales")).toBeVisible();
  });

  it("labels an unavailable OU lookup without hiding the assignment", async () => {
    vi.mocked(listGoogleWorkspaceAdminRoles).mockResolvedValue({
      ...inventory,
      assignments: [{ ...inventory.assignments[0], org_unit_resolution: "unavailable" }]
    });
    const user = userEvent.setup();
    renderInventory();
    await user.click(await screen.findByRole("button", { name: "View details for Help Desk" }));
    expect(await screen.findByText("OU path unavailable (id:ou-1)")).toBeVisible();
  });

  it("loads the privilege catalogue on demand and uses readable service names", async () => {
    vi.mocked(listGoogleWorkspaceAdminPrivileges).mockResolvedValue({
      privileges: [
        {
          service_id: "02",
          service_name: "Users",
          privilege_name: "USERS_ALL",
          is_ou_scopable: true,
          parent_privilege_name: null,
          depth: 0
        },
        {
          service_id: "02",
          service_name: "Users",
          privilege_name: "USERS_RETRIEVE",
          is_ou_scopable: true,
          parent_privilege_name: "USERS_ALL",
          depth: 1
        },
        {
          service_id: "03",
          service_name: "Groups",
          privilege_name: "GROUPS_ALL",
          is_ou_scopable: false,
          parent_privilege_name: null,
          depth: 0
        }
      ],
      privilege_count: 3,
      service_count: 2,
      read_only: true
    });
    const user = userEvent.setup();
    renderInventory();
    await screen.findByText("Help Desk");
    expect(listGoogleWorkspaceAdminPrivileges).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Load catalogue" }));
    const table = await screen.findByRole("table", { name: "Privilege catalogue" });
    expect(table).toBeVisible();
    expect(listGoogleWorkspaceAdminPrivileges).toHaveBeenCalledWith(
      "organization-1",
      expect.any(AbortSignal)
    );
    expect(screen.getByText((_, element) => element?.classList.contains("admin-privilege-catalog__summary") ?? false)).toHaveTextContent("3 privileges across 2 services");
    expect(screen.getByText("Part of USERS_ALL")).toBeVisible();
    expect(screen.getByText("Customer-wide only")).toBeVisible();
    await user.type(screen.getByRole("searchbox", { name: "Search privileges" }), "groups");
    expect(screen.queryByText("USERS_RETRIEVE")).not.toBeInTheDocument();
    expect(screen.getByText("GROUPS_ALL")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "View details for Help Desk" }));
    expect(await screen.findByText("USERS_RETRIEVE")).toBeVisible();
    expect(screen.getAllByText("Users").length).toBeGreaterThan(0);
    expect(screen.queryByText("02")).not.toBeInTheDocument();
  });

  it("explains the least-privilege scope when the privilege catalogue is denied", async () => {
    vi.mocked(listGoogleWorkspaceAdminPrivileges).mockRejectedValue(
      new ApiError("Forbidden", 403, "missing_scope_or_permission")
    );
    const user = userEvent.setup();
    renderInventory();
    await screen.findByText("Help Desk");
    await user.click(screen.getByRole("button", { name: "Load catalogue" }));
    expect(await screen.findByText("Privilege catalogue unavailable")).toBeVisible();
    expect(screen.getByText(/read privileges/)).toHaveTextContent(DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE);
    expect(screen.getByRole("button", { name: "Refresh catalogue" })).toBeVisible();
  });

  it("drops the privilege catalogue when the tenant changes", async () => {
    vi.mocked(listGoogleWorkspaceAdminPrivileges).mockResolvedValue({
      privileges: [
        {
          service_id: "02",
          service_name: "Users",
          privilege_name: "USERS_ALL",
          is_ou_scopable: true,
          parent_privilege_name: null,
          depth: 0
        }
      ],
      privilege_count: 1,
      service_count: 1,
      read_only: true
    });
    const user = userEvent.setup();
    const { rerender } = renderInventory();
    await screen.findByText("Help Desk");
    await user.click(screen.getByRole("button", { name: "Load catalogue" }));
    expect(await screen.findByText("USERS_ALL")).toBeVisible();
    rerender(
      <AdminRolesInventory
        organizationId="organization-2"
        organizationName="Other Workspace"
        connectorConfig={connectedConfig}
        canRead
      />
    );
    expect(screen.queryByText("USERS_ALL")).not.toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Load catalogue" })).toBeVisible();
  });
});
