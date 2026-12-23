import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  executeGoogleWorkspaceUserOrgUnitMove,
  listGoogleWorkspaceOrganizationalUnits,
  previewGoogleWorkspaceUserOrgUnitMove,
  reconcileGoogleWorkspaceUserOrgUnitMove,
  resolveUnknownGoogleWorkspaceUserChange
} from "../../api/client";
import type {
  ConnectorConfig,
  GoogleWorkspaceOrganizationalUnitHierarchy,
  GoogleWorkspaceUser
} from "../../types";
import { UserOrgUnitMove } from "./UserOrgUnitMove";

vi.mock("../../api/client", async () => {
  const actual = await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return {
    ...actual,
    executeGoogleWorkspaceUserOrgUnitMove: vi.fn(),
    listGoogleWorkspaceOrganizationalUnits: vi.fn(),
    previewGoogleWorkspaceUserOrgUnitMove: vi.fn(),
    reconcileGoogleWorkspaceUserOrgUnitMove: vi.fn(),
    resolveUnknownGoogleWorkspaceUserChange: vi.fn()
  };
});

const connector = {
  id: "connector-1",
  organization_id: "organization-1",
  connector_type: "google_workspace",
  display_name: "Google Workspace",
  status: "connected",
  auth_method: "service_account_domain_wide_delegation",
  primary_domain: "example.test",
  admin_subject_email: "admin@example.test",
  service_account_email: "service@example.test"
} as ConnectorConfig;

const user: GoogleWorkspaceUser = {
  id: "user-1",
  full_name: "Example User",
  primary_email: "person@example.test",
  aliases: [],
  non_editable_aliases: [],
  suspended: false,
  archived: false,
  org_unit_path: "/",
  is_mailbox_setup: true,
  is_super_admin: false,
  is_delegated_admin: false,
  is_guest_user: false,
  creation_time: null,
  last_login_time: null,
  matched_by: "primary_email"
};

const hierarchy: GoogleWorkspaceOrganizationalUnitHierarchy = {
  total: 2,
  roots: [
    {
      id: "id:root",
      name: "Root",
      description: null,
      path: "/",
      parent_id: null,
      parent_path: null,
      read_only: true,
      user_move_protected: false,
      children: [
        {
          id: "id:engineering",
          name: "Engineering",
          description: null,
          path: "/Engineering",
          parent_id: "id:root",
          parent_path: "/",
          read_only: true,
          user_move_protected: false,
          children: []
        }
      ]
    }
  ]
};

describe("UserOrgUnitMove", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(listGoogleWorkspaceOrganizationalUnits).mockResolvedValue(hierarchy);
  });

  it("selects a valid destination, previews, confirms, and refreshes", async () => {
    const onRefresh = vi.fn().mockResolvedValue(undefined);
    vi.mocked(previewGoogleWorkspaceUserOrgUnitMove).mockResolvedValue({
      organization_id: "organization-1",
      customer_id: "customer-1",
      target_google_id: "user-1",
      target_primary_email: "person@example.test",
      source_org_unit_path: "/",
      destination_org_unit_id: "id:engineering",
      destination_org_unit_path: "/Engineering",
      confirmation_token: "confirmation-token-12345678901234567890",
      expires_at: new Date(Date.now() + 60_000).toISOString(),
      effect: "Applicable services and policies may change."
    });
    vi.mocked(executeGoogleWorkspaceUserOrgUnitMove).mockResolvedValue({
      target_google_id: "user-1",
      target_primary_email: "person@example.test",
      previous_org_unit_path: "/",
      org_unit_path: "/Engineering",
      outcome: "moved",
      message: "User moved."
    });

    render(
      <UserOrgUnitMove
        organizationId="organization-1"
        connectorConfig={connector}
        user={user}
        canMutate
        onRefresh={onRefresh}
        onChangeResolved={vi.fn()}
      />
    );
    const operator = userEvent.setup();
    await operator.click(screen.getByRole("button", { name: /move to organizational unit/i }));
    await operator.click(await screen.findByRole("treeitem", { name: /engineering/i }));
    await operator.click(screen.getByRole("button", { name: /review move/i }));
    expect(await screen.findByText(/applicable services and policies/i)).toBeInTheDocument();
    await operator.click(screen.getByRole("checkbox"));
    await operator.click(screen.getByRole("button", { name: /confirm move/i }));

    await waitFor(() => expect(onRefresh).toHaveBeenCalledTimes(1));
    expect(previewGoogleWorkspaceUserOrgUnitMove).toHaveBeenCalledWith(
      "organization-1",
      "user-1",
      "id:engineering",
      expect.any(AbortSignal)
    );
    expect(executeGoogleWorkspaceUserOrgUnitMove).toHaveBeenCalledTimes(1);
    expect(reconcileGoogleWorkspaceUserOrgUnitMove).not.toHaveBeenCalled();
  });

  it("disables the current unit and protects administrators", async () => {
    const view = render(
      <UserOrgUnitMove
        organizationId="organization-1"
        connectorConfig={connector}
        user={user}
        canMutate
        onRefresh={vi.fn()}
        onChangeResolved={vi.fn()}
      />
    );
    const operator = userEvent.setup();
    await operator.click(screen.getByRole("button", { name: /move to organizational unit/i }));
    expect(await screen.findByRole("treeitem", { name: /root.*current/i })).toBeDisabled();

    view.rerender(
      <UserOrgUnitMove
        organizationId="organization-1"
        connectorConfig={connector}
        user={{ ...user, is_super_admin: true }}
        canMutate
        onRefresh={vi.fn()}
        onChangeResolved={vi.fn()}
      />
    );
    expect(screen.queryByRole("button", { name: /move to organizational unit/i })).not.toBeInTheDocument();
    expect(screen.getByText(/administrator accounts are protected/i)).toBeInTheDocument();
  });

  it("disables Workspace Guests and explains the protected destination", async () => {
    vi.mocked(listGoogleWorkspaceOrganizationalUnits).mockResolvedValue({
      total: 2,
      roots: [
        {
          ...hierarchy.roots[0],
          children: [
            {
              id: "id:workspace-guests",
              name: "Workspace Guests",
              description: "Google-managed guest accounts",
              path: "/Workspace Guests",
              parent_id: "id:root",
              parent_path: "/",
              read_only: true,
              user_move_protected: true,
              children: []
            }
          ]
        }
      ]
    });
    render(
      <UserOrgUnitMove
        organizationId="organization-1"
        connectorConfig={connector}
        user={user}
        canMutate
        onRefresh={vi.fn()}
        onChangeResolved={vi.fn()}
      />
    );

    await userEvent.click(screen.getByRole("button", { name: /move to organizational unit/i }));

    const protectedUnit = await screen.findByRole("treeitem", {
      name: /workspace guests.*guest accounts only/i
    });
    expect(protectedUnit).toBeDisabled();
    expect(protectedUnit).toHaveAttribute(
      "title",
      "Reserved by Google for Workspace guest accounts"
    );
    expect(previewGoogleWorkspaceUserOrgUnitMove).not.toHaveBeenCalled();
  });

  it.each([
    [{ ...user, is_guest_user: true }, /guest accounts cannot be moved/i],
    [{ ...user, is_guest_user: null }, /guest-account status could not be verified/i]
  ])("fails closed when guest eligibility is unsafe", (unsafeUser, message) => {
    render(
      <UserOrgUnitMove
        organizationId="organization-1"
        connectorConfig={connector}
        user={unsafeUser}
        canMutate
        onRefresh={vi.fn()}
        onChangeResolved={vi.fn()}
      />
    );

    expect(screen.queryByRole("button", { name: /move to organizational unit/i })).not.toBeInTheDocument();
    expect(screen.getByText(message)).toBeInTheDocument();
  });

  it("clears the picker when the organization changes", async () => {
    const view = render(
      <UserOrgUnitMove
        organizationId="organization-1"
        connectorConfig={connector}
        user={user}
        canMutate
        onRefresh={vi.fn()}
        onChangeResolved={vi.fn()}
      />
    );
    await userEvent.click(screen.getByRole("button", { name: /move to organizational unit/i }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    view.rerender(
      <UserOrgUnitMove
        organizationId="organization-2"
        connectorConfig={{ ...connector, organization_id: "organization-2" }}
        user={user}
        canMutate
        onRefresh={vi.fn()}
        onChangeResolved={vi.fn()}
      />
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("supports keyboard focus navigation between available destinations", async () => {
    const nestedHierarchy: GoogleWorkspaceOrganizationalUnitHierarchy = {
      ...hierarchy,
      total: 3,
      roots: [
        {
          ...hierarchy.roots[0],
          children: [
            ...hierarchy.roots[0].children,
            {
              id: "id:sales",
              name: "Sales",
              description: null,
              path: "/Sales",
              parent_id: "id:root",
              parent_path: "/",
              read_only: true,
              user_move_protected: false,
              children: []
            }
          ]
        }
      ]
    };
    vi.mocked(listGoogleWorkspaceOrganizationalUnits).mockResolvedValue(nestedHierarchy);
    render(
      <UserOrgUnitMove
        organizationId="organization-1"
        connectorConfig={connector}
        user={user}
        canMutate
        onRefresh={vi.fn()}
        onChangeResolved={vi.fn()}
      />
    );
    const operator = userEvent.setup();
    await operator.click(screen.getByRole("button", { name: /move to organizational unit/i }));
    const engineering = await screen.findByRole("treeitem", { name: /engineering/i });
    const sales = screen.getByRole("treeitem", { name: /sales/i });
    engineering.focus();
    await operator.keyboard("{ArrowDown}");
    expect(sales).toHaveFocus();
    await operator.keyboard("{Home}");
    expect(engineering).toHaveFocus();
  });

  it("shows a safe preview failure and never enables a write", async () => {
    vi.mocked(previewGoogleWorkspaceUserOrgUnitMove).mockRejectedValue(
      new ApiError(
        "Google reported that the delegated account lacks the required scope or permission.",
        403,
        "missing_scope_or_permission"
      )
    );
    render(
      <UserOrgUnitMove
        organizationId="organization-1"
        connectorConfig={connector}
        user={user}
        canMutate
        onRefresh={vi.fn()}
        onChangeResolved={vi.fn()}
      />
    );
    const operator = userEvent.setup();
    await operator.click(screen.getByRole("button", { name: /move to organizational unit/i }));
    await operator.click(await screen.findByRole("treeitem", { name: /engineering/i }));
    await operator.click(screen.getByRole("button", { name: /review move/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/verify the directory user write scope/i);
    expect(screen.queryByRole("button", { name: /confirm move/i })).not.toBeInTheDocument();
    expect(executeGoogleWorkspaceUserOrgUnitMove).not.toHaveBeenCalled();
  });

  it("shows the admin coverage change in the preview without blocking confirmation", async () => {
    vi.mocked(previewGoogleWorkspaceUserOrgUnitMove).mockResolvedValue({
      organization_id: "organization-1",
      customer_id: "customer-1",
      target_google_id: "user-1",
      target_primary_email: "person@example.test",
      source_org_unit_path: "/",
      destination_org_unit_id: "id:engineering",
      destination_org_unit_path: "/Engineering",
      confirmation_token: "confirmation-token-12345678901234567890",
      expires_at: new Date(Date.now() + 60_000).toISOString(),
      effect: "Applicable services and policies may change.",
      admin_coverage: {
        status: "complete",
        unavailable_reason: null,
        gained: [
          {
            assignment_id: "301",
            role_id: "12",
            role_name: "Help Desk Admin",
            is_super_admin_role: false,
            assignee_type: "USER",
            assigned_to: "100000000000000000301",
            org_unit_id: "engineering",
            org_unit_path: "/Engineering"
          }
        ],
        lost: [],
        unchanged: [],
        customer_scope_assignment_count: 1
      }
    });
    render(
      <UserOrgUnitMove
        organizationId="organization-1"
        connectorConfig={connector}
        user={user}
        canMutate
        onRefresh={vi.fn()}
        onChangeResolved={vi.fn()}
      />
    );
    const operator = userEvent.setup();
    await operator.click(screen.getByRole("button", { name: /move to organizational unit/i }));
    await operator.click(await screen.findByRole("treeitem", { name: /engineering/i }));
    await operator.click(screen.getByRole("button", { name: /review move/i }));

    const coverage = await screen.findByRole("region", { name: "Admin coverage change" });
    expect(coverage).toHaveTextContent("Help Desk Admin");
    expect(coverage).toHaveTextContent("Gain administrative scope (1)");
    expect(coverage).toHaveTextContent("Customer-wide assignments (unchanged by a move): 1.");
    await operator.click(screen.getByRole("checkbox"));
    expect(screen.getByRole("button", { name: /confirm move/i })).toBeEnabled();
  });

  it("resolves a move whose confirmation expired without submitting a second move", async () => {
    const correlationId = "11111111-2222-4333-8444-555555555555";
    const onChangeResolved = vi.fn();
    vi.mocked(previewGoogleWorkspaceUserOrgUnitMove).mockResolvedValue({
      organization_id: "organization-1",
      customer_id: "customer-1",
      target_google_id: "user-1",
      target_primary_email: "person@example.test",
      source_org_unit_path: "/",
      destination_org_unit_id: "id:engineering",
      destination_org_unit_path: "/Engineering",
      confirmation_token: "confirmation-token-12345678901234567890",
      expires_at: new Date(Date.now() + 60_000).toISOString(),
      effect: "Applicable services and policies may change."
    });
    vi.mocked(executeGoogleWorkspaceUserOrgUnitMove).mockRejectedValue(
      new ApiError("private timeout", 504, "google_timeout", {
        correlationId,
        reconciliationAvailable: true
      })
    );
    vi.mocked(reconcileGoogleWorkspaceUserOrgUnitMove).mockRejectedValue(
      new ApiError("expired", 409, "google_orgunit_confirmation_expired")
    );
    const resolution = {
      correlation_id: correlationId,
      operation: "user_orgunit_move",
      target_google_id: "user-1",
      target_primary_email: "person@example.test",
      status: "observed_unattributed",
      observed_state: "requested_state",
      previous_status: "unknown",
      resolved_by_original_actor: true,
      message: "Google shows the requested Organizational Unit."
    } as const;
    vi.mocked(resolveUnknownGoogleWorkspaceUserChange).mockResolvedValue(resolution);

    render(
      <UserOrgUnitMove
        organizationId="organization-1"
        connectorConfig={connector}
        user={user}
        canMutate
        onRefresh={vi.fn()}
        onChangeResolved={onChangeResolved}
      />
    );
    const operator = userEvent.setup();
    await operator.click(screen.getByRole("button", { name: /move to organizational unit/i }));
    await operator.click(await screen.findByRole("treeitem", { name: /engineering/i }));
    await operator.click(screen.getByRole("button", { name: /review move/i }));
    await operator.click(await screen.findByRole("checkbox"));
    await operator.click(screen.getByRole("button", { name: /confirm move/i }));

    const panel = await screen.findByRole("region", { name: "Resolve the unknown Organizational Unit move" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(panel).toHaveTextContent(correlationId);
    await operator.type(screen.getByLabelText(/Type “ACKNOWLEDGE UNKNOWN”/), "ACKNOWLEDGE UNKNOWN");
    await operator.click(screen.getByRole("button", { name: "Check Google and resolve" }));

    await waitFor(() => expect(onChangeResolved).toHaveBeenCalledWith(resolution));
    expect(resolveUnknownGoogleWorkspaceUserChange).toHaveBeenCalledWith(
      "organization-1", correlationId, expect.any(AbortSignal)
    );
    expect(panel).not.toBeInTheDocument();
    expect(executeGoogleWorkspaceUserOrgUnitMove).toHaveBeenCalledTimes(1);
  });
});
