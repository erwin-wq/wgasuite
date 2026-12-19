import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type {
  GoogleWorkspaceGroup,
  GoogleWorkspaceGroupMember,
  GoogleWorkspaceGroupMemberList,
  GroupMemberRolePreview
} from "../../types";
import { GroupManagement } from "./GroupManagement";

const api = vi.hoisted(() => ({
  searchGoogleWorkspaceGroups: vi.fn(),
  getGoogleWorkspaceGroup: vi.fn(),
  listGoogleWorkspaceGroupMembers: vi.fn(),
  previewGroupMembershipChange: vi.fn(),
  executeGroupMembershipChange: vi.fn(),
  reconcileGroupMembershipChange: vi.fn(),
  reauthenticateGroupMemberRoleChange: vi.fn(),
  previewGroupMemberRoleChange: vi.fn(),
  executeGroupMemberRoleChange: vi.fn(),
  reconcileGroupMemberRoleChange: vi.fn()
}));

vi.mock("../../api/client", async () => {
  const actual = await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return { ...actual, ...api };
});

const group: GoogleWorkspaceGroup = {
  id: "group-1",
  primary_email: "team@primary.example",
  name: "Team",
  description: null,
  aliases: [],
  non_editable_aliases: [],
  direct_members_count: 3,
  membership_mutable: true,
  restriction_reason: null
};

function member(overrides: Partial<GoogleWorkspaceGroupMember>): GoogleWorkspaceGroupMember {
  return {
    id: "user-1",
    email: "person@primary.example",
    type: "USER",
    role: "MEMBER",
    status: "ACTIVE",
    direct: true,
    mutation_supported: true,
    restriction_reason: null,
    role_change_supported: true,
    ...overrides
  };
}

const members: GoogleWorkspaceGroupMemberList = {
  group,
  members: [
    member({}),
    member({
      id: "owner-1",
      email: "owner@primary.example",
      role: "OWNER",
      mutation_supported: false,
      restriction_reason: "Owner memberships are protected from removal in WGASuite."
    }),
    member({
      id: "group-2",
      email: "nested@primary.example",
      type: "GROUP",
      mutation_supported: false,
      role_change_supported: false
    })
  ],
  next_page_token: null
};

function rolePreview(overrides: Partial<GroupMemberRolePreview>): GroupMemberRolePreview {
  return {
    group_primary_email: "team@primary.example",
    member_primary_email: "person@primary.example",
    current_role: "MEMBER",
    target_role: "MANAGER",
    owner_change: false,
    requires_reauthentication: false,
    typed_confirmation: null,
    confirmation_token: "role-confirmation-token-with-enough-characters",
    expires_at: new Date(Date.now() + 5 * 60_000).toISOString(),
    effect: "The direct MEMBER membership becomes MANAGER.",
    warnings: [],
    ...overrides
  };
}

async function openGroup() {
  const user = userEvent.setup();
  render(<GroupManagement organizationId="org-1" canSearch canMutate />);
  await user.click(await screen.findByRole("button", { name: /view members/i }));
  await screen.findByText("person@primary.example");
  return user;
}

beforeEach(() => {
  vi.clearAllMocks();
  api.searchGoogleWorkspaceGroups.mockResolvedValue({ groups: [group], next_page_token: null });
  api.listGoogleWorkspaceGroupMembers.mockResolvedValue(members);
  api.previewGroupMemberRoleChange.mockResolvedValue(rolePreview({}));
  api.executeGroupMemberRoleChange.mockResolvedValue({
    group_primary_email: "team@primary.example",
    member_primary_email: "person@primary.example",
    previous_role: "MEMBER",
    role: "MANAGER",
    outcome: "updated",
    message: "person@primary.example is now MANAGER of team@primary.example."
  });
});

describe("GroupMemberRoleChange", () => {
  it("disables role changes for nested groups and read-only administrators", async () => {
    await openGroup();
    expect(
      screen.getByRole("button", { name: "Change role for nested@primary.example" })
    ).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Change role for owner@primary.example" })
    ).toBeEnabled();
  });

  it("previews and confirms MEMBER to MANAGER without reauthentication", async () => {
    const user = await openGroup();
    await user.click(screen.getByRole("button", { name: "Change role for person@primary.example" }));
    const dialog = await screen.findByRole("dialog", { name: "Change group role" });
    const roleSelect = within(dialog).getByLabelText("New role");
    expect(within(roleSelect).queryByRole("option", { name: "MEMBER" })).toBeNull();
    await user.selectOptions(roleSelect, "MANAGER");
    expect(within(dialog).queryByLabelText("Your WGASuite password")).toBeNull();
    await user.click(within(dialog).getByRole("button", { name: "Review role change" }));

    expect(api.reauthenticateGroupMemberRoleChange).not.toHaveBeenCalled();
    expect(api.previewGroupMemberRoleChange).toHaveBeenCalledWith(
      "org-1",
      {
        group_email: "team@primary.example",
        member_email: "person@primary.example",
        target_role: "MANAGER",
        reauthentication_token: null
      },
      expect.any(AbortSignal)
    );
    await user.click(await within(dialog).findByRole("button", { name: "Change role to MANAGER" }));

    expect(api.executeGroupMemberRoleChange).toHaveBeenCalledTimes(1);
    expect(api.executeGroupMemberRoleChange).toHaveBeenCalledWith("org-1", {
      confirmation_token: "role-confirmation-token-with-enough-characters",
      target_role: "MANAGER",
      typed_confirmation: null
    });
    expect(
      await screen.findAllByText("person@primary.example is now MANAGER of team@primary.example.")
    ).not.toHaveLength(0);
    expect(screen.queryByRole("dialog", { name: "Change group role" })).toBeNull();
    await waitFor(() => expect(api.listGoogleWorkspaceGroupMembers).toHaveBeenCalledTimes(2));
  });

  it("requires reauthentication and typed confirmation for ownership and clears the password", async () => {
    api.reauthenticateGroupMemberRoleChange.mockResolvedValue({
      reauthentication_token: "grant-token-with-enough-characters-1234567",
      expires_at: new Date(Date.now() + 60_000).toISOString()
    });
    api.previewGroupMemberRoleChange.mockResolvedValue(
      rolePreview({
        target_role: "OWNER",
        owner_change: true,
        requires_reauthentication: true,
        typed_confirmation: "person@primary.example",
        warnings: ["Ownership is a privileged group role."]
      })
    );
    const user = await openGroup();
    await user.click(screen.getByRole("button", { name: "Change role for person@primary.example" }));
    const dialog = await screen.findByRole("dialog", { name: "Change group role" });
    await user.selectOptions(within(dialog).getByLabelText("New role"), "OWNER");
    const review = within(dialog).getByRole("button", { name: "Review role change" });
    expect(review).toBeDisabled();
    await user.type(within(dialog).getByLabelText("Your WGASuite password"), "local-secret");
    await user.click(review);

    expect(api.reauthenticateGroupMemberRoleChange).toHaveBeenCalledWith(
      "org-1",
      {
        group_email: "team@primary.example",
        member_email: "person@primary.example",
        target_role: "OWNER",
        password: "local-secret"
      },
      expect.any(AbortSignal)
    );
    expect(api.previewGroupMemberRoleChange.mock.calls[0][1].reauthentication_token).toBe(
      "grant-token-with-enough-characters-1234567"
    );
    expect(await within(dialog).findByText("Ownership is a privileged group role.")).toBeInTheDocument();
    expect(dialog.textContent).not.toContain("local-secret");
    const confirm = within(dialog).getByRole("button", { name: "Change role to OWNER" });
    expect(confirm).toBeDisabled();
    await user.type(
      within(dialog).getByLabelText("Type person@primary.example to confirm"),
      "person@primary.example"
    );
    await user.click(confirm);
    expect(api.executeGroupMemberRoleChange).toHaveBeenCalledWith("org-1", {
      confirmation_token: "role-confirmation-token-with-enough-characters",
      target_role: "OWNER",
      typed_confirmation: "person@primary.example"
    });
  });

  it("reports a state change without retrying the write", async () => {
    api.executeGroupMemberRoleChange.mockRejectedValue(
      new ApiError("changed", 409, "group_role_state_changed")
    );
    const user = await openGroup();
    await user.click(screen.getByRole("button", { name: "Change role for person@primary.example" }));
    const dialog = await screen.findByRole("dialog", { name: "Change group role" });
    await user.selectOptions(within(dialog).getByLabelText("New role"), "MANAGER");
    await user.click(within(dialog).getByRole("button", { name: "Review role change" }));
    await user.click(await within(dialog).findByRole("button", { name: "Change role to MANAGER" }));

    expect(await within(dialog).findByText(/changed after review/i)).toBeInTheDocument();
    expect(api.executeGroupMemberRoleChange).toHaveBeenCalledTimes(1);
    expect(api.reconcileGroupMemberRoleChange).not.toHaveBeenCalled();
  });

  it("reconciles an ambiguous outcome read-only and keeps it unknown when unobserved", async () => {
    api.executeGroupMemberRoleChange.mockRejectedValue(
      new ApiError("timeout", 502, "google_timeout", {
        correlationId: "correlation-1",
        reconciliationAvailable: true
      })
    );
    api.reconcileGroupMemberRoleChange.mockResolvedValue({
      group_primary_email: "team@primary.example",
      member_primary_email: "person@primary.example",
      target_role: "MANAGER",
      status: "unknown",
      observed_role: "MEMBER",
      attempts: 4,
      correlation_id: "correlation-1",
      message: "The requested role was not observed within the bounded check."
    });
    const user = await openGroup();
    await user.click(screen.getByRole("button", { name: "Change role for person@primary.example" }));
    const dialog = await screen.findByRole("dialog", { name: "Change group role" });
    await user.selectOptions(within(dialog).getByLabelText("New role"), "MANAGER");
    await user.click(within(dialog).getByRole("button", { name: "Review role change" }));
    await user.click(await within(dialog).findByRole("button", { name: "Change role to MANAGER" }));

    expect(
      await within(dialog).findByText(/not observed within the bounded check/i)
    ).toBeInTheDocument();
    expect(api.reconcileGroupMemberRoleChange).toHaveBeenCalledWith(
      "org-1",
      "role-confirmation-token-with-enough-characters",
      "MANAGER"
    );
    expect(api.executeGroupMemberRoleChange).toHaveBeenCalledTimes(1);
    expect(within(dialog).getByRole("button", { name: "Check current role" })).toBeEnabled();
  });

  it("never carries a typed confirmation into the next ownership preview", async () => {
    api.reauthenticateGroupMemberRoleChange.mockResolvedValue({
      reauthentication_token: "grant-token-with-enough-characters-1234567",
      expires_at: new Date(Date.now() + 60_000).toISOString()
    });
    api.previewGroupMemberRoleChange.mockResolvedValue(
      rolePreview({
        target_role: "OWNER",
        owner_change: true,
        requires_reauthentication: true,
        typed_confirmation: "person@primary.example"
      })
    );
    api.executeGroupMemberRoleChange.mockRejectedValueOnce(
      new ApiError("changed", 409, "group_role_state_changed")
    );
    const user = await openGroup();
    await user.click(screen.getByRole("button", { name: "Change role for person@primary.example" }));
    const dialog = await screen.findByRole("dialog", { name: "Change group role" });
    await user.selectOptions(within(dialog).getByLabelText("New role"), "OWNER");
    await user.type(within(dialog).getByLabelText("Your WGASuite password"), "local-secret");
    await user.click(within(dialog).getByRole("button", { name: "Review role change" }));
    await user.type(
      await within(dialog).findByLabelText("Type person@primary.example to confirm"),
      "person@primary.example"
    );
    await user.click(within(dialog).getByRole("button", { name: "Change role to OWNER" }));
    expect(await within(dialog).findByText(/changed after review/i)).toBeInTheDocument();

    await user.type(within(dialog).getByLabelText("Your WGASuite password"), "local-secret");
    await user.click(within(dialog).getByRole("button", { name: "Review role change" }));
    const typed = await within(dialog).findByLabelText("Type person@primary.example to confirm");
    expect(typed).toHaveValue("");
    expect(within(dialog).getByRole("button", { name: "Change role to OWNER" })).toBeDisabled();
    expect(api.executeGroupMemberRoleChange).toHaveBeenCalledTimes(1);
  });

  it("shows the last-owner protection message from preview", async () => {
    api.previewGroupMemberRoleChange.mockRejectedValue(
      new ApiError("protected", 409, "group_role_last_owner_protected")
    );
    api.reauthenticateGroupMemberRoleChange.mockRejectedValue(
      new ApiError("protected", 409, "group_role_last_owner_protected")
    );
    const user = await openGroup();
    await user.click(screen.getByRole("button", { name: "Change role for owner@primary.example" }));
    const dialog = await screen.findByRole("dialog", { name: "Change group role" });
    await user.selectOptions(within(dialog).getByLabelText("New role"), "MANAGER");
    await user.type(within(dialog).getByLabelText("Your WGASuite password"), "local-secret");
    await user.click(within(dialog).getByRole("button", { name: "Review role change" }));

    expect(await within(dialog).findByText(/last direct owner cannot be demoted/i)).toBeInTheDocument();
    expect(api.executeGroupMemberRoleChange).not.toHaveBeenCalled();
  });
});
