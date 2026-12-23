import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type {
  GoogleWorkspaceUser,
  GoogleWorkspaceUserGroupMembership,
  GoogleWorkspaceUserGroupMembershipResult,
  GroupMembershipMutationResult,
  GroupMembershipPreview,
  GroupMembershipReconciliationResult
} from "../../types";
import { UserGroupRemoval } from "./UserGroupRemoval";

const api = vi.hoisted(() => ({
  listGoogleWorkspaceUserGroupMemberships: vi.fn(),
  previewGroupMembershipChange: vi.fn(),
  executeGroupMembershipChange: vi.fn(),
  reconcileGroupMembershipChange: vi.fn()
}));

vi.mock("../../api/client", async () => {
  const actual = await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return { ...actual, ...api };
});

const target: GoogleWorkspaceUser = {
  id: "user-1",
  full_name: "Example User",
  primary_email: "person@primary.example",
  aliases: [],
  non_editable_aliases: [],
  suspended: true,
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

function membership(
  name: string,
  role: GoogleWorkspaceUserGroupMembership["role"] = "MEMBER"
): GoogleWorkspaceUserGroupMembership {
  return {
    group_id: `id-${name}`,
    group_name: name,
    group_primary_email: `${name}@primary.example`,
    role,
    member_type: "USER",
    status: "SUSPENDED"
  };
}

function listing(
  memberships: GoogleWorkspaceUserGroupMembership[],
  overrides: Partial<GoogleWorkspaceUserGroupMembershipResult> = {}
): GoogleWorkspaceUserGroupMembershipResult {
  return {
    user_id: target.id,
    user_primary_email: target.primary_email,
    matched_by: "primary_email",
    memberships,
    next_page_token: null,
    verification_complete: true,
    candidates_examined: memberships.length,
    omitted_external_count: 0,
    omitted_indirect_count: 0,
    ...overrides
  };
}

const preview: GroupMembershipPreview = {
  operation: "remove",
  group_primary_email: "sales@primary.example",
  member_primary_email: target.primary_email,
  member_role: "MEMBER",
  confirmation_token: "confirmation-token-with-enough-characters-123",
  expires_at: "2099-10-11T12:00:00Z",
  effect: "The user's direct MEMBER membership will be removed from this group."
};

const removed: GroupMembershipMutationResult = {
  operation: "remove",
  group_primary_email: preview.group_primary_email,
  member_primary_email: target.primary_email,
  outcome: "removed",
  message: "person@primary.example was removed from sales@primary.example."
};

function reconciliation(status: "verified" | "unknown"): GroupMembershipReconciliationResult {
  return {
    operation: "remove",
    group_primary_email: preview.group_primary_email,
    member_primary_email: target.primary_email,
    status,
    observed_state: status === "verified" ? "absent" : "present",
    attempts: 1,
    correlation_id: "correlation-1",
    message: status === "verified" ? "The requested state is now visible." : "The state was not observed."
  };
}

const ambiguous = new ApiError("private upstream", 504, "google_timeout", {
  reconciliationAvailable: true
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function setup(props: Partial<Parameters<typeof UserGroupRemoval>[0]> = {}) {
  const onChanged = vi.fn();
  const element = (next: Partial<Parameters<typeof UserGroupRemoval>[0]> = {}) => (
    <UserGroupRemoval
      organizationId="organization-1"
      user={target}
      canMutate
      onChanged={onChanged}
      {...props}
      {...next}
    />
  );
  const view = render(element());
  return {
    onChanged,
    interaction: userEvent.setup(),
    unmount: view.unmount,
    update: (next: Partial<Parameters<typeof UserGroupRemoval>[0]>) => view.rerender(element(next))
  };
}

const removeSales = () => screen.findByRole("button", { name: "Remove from sales@primary.example" });

async function confirmSales(interaction: ReturnType<typeof userEvent.setup>) {
  await interaction.click(await removeSales());
  await interaction.click(await screen.findByRole("button", { name: "Confirm remove" }));
}

beforeEach(() => {
  vi.resetAllMocks();
  api.listGoogleWorkspaceUserGroupMemberships.mockResolvedValue(
    listing([membership("sales"), membership("support", "MANAGER")])
  );
  api.previewGroupMembershipChange.mockResolvedValue(preview);
  api.executeGroupMembershipChange.mockResolvedValue(removed);
  api.reconcileGroupMembershipChange.mockResolvedValue(reconciliation("verified"));
});

describe("UserGroupRemoval", () => {
  it("removes one membership after review and confirmation, then reads the list again", async () => {
    const { interaction, onChanged } = setup();
    await interaction.click(await removeSales());

    const dialog = await screen.findByRole("dialog", { name: "Confirm membership remove" });
    expect(within(dialog).getByText("sales@primary.example")).toBeVisible();
    expect(api.previewGroupMembershipChange).toHaveBeenCalledWith(
      "organization-1",
      "remove",
      "sales@primary.example",
      "person@primary.example"
    );
    expect(api.executeGroupMembershipChange).not.toHaveBeenCalled();
    expect(onChanged).not.toHaveBeenCalled();

    api.listGoogleWorkspaceUserGroupMemberships.mockResolvedValue(listing([membership("support")]));
    await interaction.click(within(dialog).getByRole("button", { name: "Confirm remove" }));

    expect(await screen.findByText(removed.message)).toBeVisible();
    expect(await screen.findByText("support@primary.example")).toBeVisible();
    expect(screen.queryByText("sales@primary.example")).not.toBeInTheDocument();
    expect(api.executeGroupMembershipChange).toHaveBeenCalledWith(
      "organization-1",
      "remove",
      preview.confirmation_token
    );
    expect(api.listGoogleWorkspaceUserGroupMemberships).toHaveBeenCalledTimes(2);
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("does not report a change for a cancelled review", async () => {
    const { interaction, onChanged } = setup();
    await interaction.click(await removeSales());
    await interaction.click(await screen.findByRole("button", { name: "Cancel" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(await removeSales()).toHaveFocus();
    expect(api.executeGroupMembershipChange).not.toHaveBeenCalled();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("sends one preview and one removal when buttons are double-clicked", async () => {
    const execution = deferred<GroupMembershipMutationResult>();
    api.executeGroupMembershipChange.mockReturnValue(execution.promise);
    const { onChanged } = setup();
    const button = await removeSales();
    act(() => {
      button.click();
      button.click();
    });
    const confirm = await screen.findByRole("button", { name: "Confirm remove" });
    act(() => {
      confirm.click();
      confirm.click();
    });
    await act(async () => execution.resolve(removed));

    expect(await screen.findByText(removed.message)).toBeVisible();
    expect(api.previewGroupMembershipChange).toHaveBeenCalledTimes(1);
    expect(api.executeGroupMembershipChange).toHaveBeenCalledTimes(1);
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("offers no removal for owners and explains the way out", async () => {
    api.listGoogleWorkspaceUserGroupMemberships.mockResolvedValue(listing([membership("board", "OWNER")]));
    setup();

    expect(await screen.findByText("Change the role first")).toBeVisible();
    expect(screen.getByText(/The last direct owner is protected/)).toBeVisible();
    expect(screen.queryByRole("button", { name: /Remove from/ })).not.toBeInTheDocument();
  });

  it.each([
    ["group_owner_protected", /sales@primary\.example: .*First change this user's role/],
    ["group_membership_unsupported", /sales@primary\.example: .*Google Admin console/],
    ["group_confirmation_used", /sales@primary\.example: .*may still be unresolved/],
    ["group_member_not_found", /sales@primary\.example: .*no longer exists/]
  ])("shows the preview refusal %s without a write", async (code, expected) => {
    api.previewGroupMembershipChange.mockRejectedValue(new ApiError("private upstream", 409, code));
    const { interaction, onChanged } = setup();
    await interaction.click(await removeSales());

    expect(await screen.findByRole("alert")).toHaveTextContent(expected);
    expect(api.executeGroupMembershipChange).not.toHaveBeenCalled();
    expect(onChanged).not.toHaveBeenCalled();
    expect(await removeSales()).toBeEnabled();
  });

  it("reads the list again after a refused removal, without reporting a change", async () => {
    api.executeGroupMembershipChange.mockRejectedValue(
      new ApiError("private upstream", 409, "group_confirmation_expired")
    );
    const { interaction, onChanged } = setup();
    await confirmSales(interaction);

    expect(await screen.findByRole("alert")).toHaveTextContent(/confirmation expired/);
    expect(api.listGoogleWorkspaceUserGroupMemberships).toHaveBeenCalledTimes(2);
    expect(api.reconcileGroupMembershipChange).not.toHaveBeenCalled();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("does not call a removal without an answer a failure", async () => {
    api.executeGroupMembershipChange.mockRejectedValue(new TypeError("Failed to fetch"));
    const { interaction, onChanged } = setup();
    await confirmSales(interaction);

    expect(await screen.findByRole("alert")).toHaveTextContent(/may or may not have been applied/);
    expect(api.listGoogleWorkspaceUserGroupMemberships).toHaveBeenCalledTimes(2);
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("verifies an ambiguous removal without resubmitting and reports it once", async () => {
    api.executeGroupMembershipChange.mockRejectedValue(ambiguous);
    const { interaction, onChanged } = setup();
    await confirmSales(interaction);

    expect(await screen.findByText("The requested state is now visible.")).toBeVisible();
    expect(screen.queryByText(/Outcome still unknown/)).not.toBeInTheDocument();
    expect(api.reconcileGroupMembershipChange).toHaveBeenCalledWith(
      "organization-1",
      "remove",
      preview.confirmation_token
    );
    expect(api.executeGroupMembershipChange).toHaveBeenCalledTimes(1);
    expect(api.listGoogleWorkspaceUserGroupMemberships).toHaveBeenCalledTimes(2);
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("keeps an unknown removal and its token through refreshes, paging and equal user objects", async () => {
    api.listGoogleWorkspaceUserGroupMemberships.mockResolvedValue(
      listing([membership("sales"), membership("support")], { next_page_token: "next" })
    );
    api.executeGroupMembershipChange.mockRejectedValue(ambiguous);
    api.reconcileGroupMembershipChange.mockResolvedValue(reconciliation("unknown"));
    const { interaction, onChanged, update } = setup();
    await confirmSales(interaction);

    expect(await screen.findByText("Outcome still unknown: sales@primary.example")).toBeVisible();
    expect(screen.getByText("The state was not observed.")).toBeVisible();
    expect(screen.getByText("Removal not confirmed")).toBeVisible();
    const other = () => screen.findByRole("button", { name: "Remove from support@primary.example" });
    expect(await other()).toBeDisabled();

    await interaction.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await other()).toBeDisabled();
    await interaction.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Page 2")).toBeVisible();
    update({ user: { ...target, suspended: false, aliases: ["new@primary.example"] } });
    update({ user: { ...target, primary_email: "renamed@primary.example" } });
    expect(await other()).toBeDisabled();
    expect(onChanged).not.toHaveBeenCalled();

    api.reconcileGroupMembershipChange.mockResolvedValue(reconciliation("verified"));
    const check = screen.getByRole("button", { name: "Check current state" });
    act(() => {
      check.click();
      check.click();
    });
    expect(await screen.findByText("The requested state is now visible.")).toBeVisible();
    expect(api.reconcileGroupMembershipChange).toHaveBeenCalledTimes(2);
    expect(api.reconcileGroupMembershipChange).toHaveBeenLastCalledWith(
      "organization-1",
      "remove",
      preview.confirmation_token
    );
    expect(await other()).toBeEnabled();
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("releases an unknown removal only when its token can no longer be checked", async () => {
    api.executeGroupMembershipChange.mockRejectedValue(ambiguous);
    api.reconcileGroupMembershipChange
      .mockRejectedValueOnce(new ApiError("busy", 503, "google_service_unavailable"))
      .mockRejectedValueOnce(new ApiError("Window expired.", 409, "group_reconciliation_expired"));
    const { interaction, onChanged } = setup();
    await confirmSales(interaction);

    await interaction.click(await screen.findByRole("button", { name: "Check current state" }));
    const stop = await screen.findByRole("button", { name: "Stop checking and refresh" });
    expect(screen.queryByRole("button", { name: "Check current state" })).not.toBeInTheDocument();
    await interaction.click(stop);

    expect(screen.getByText(/The removal was never confirmed/)).toBeVisible();
    expect(await removeSales()).toBeEnabled();
    expect(api.executeGroupMembershipChange).toHaveBeenCalledTimes(1);
    expect(onChanged).not.toHaveBeenCalled();
  });

  it.each<[string, Partial<Parameters<typeof UserGroupRemoval>[0]>]>([
    ["user", { user: { ...target, id: "user-2", primary_email: "second@primary.example" } }],
    ["organization", { organizationId: "organization-2" }]
  ])("resets on another %s and ignores the late removal", async (_label, next) => {
    const execution = deferred<GroupMembershipMutationResult>();
    api.executeGroupMembershipChange.mockReturnValue(execution.promise);
    const { interaction, onChanged, update } = setup();
    await confirmSales(interaction);

    api.listGoogleWorkspaceUserGroupMemberships.mockResolvedValue(
      listing([membership("support")], { user_id: next.user?.id ?? target.id })
    );
    update(next);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    const other = await screen.findByRole("button", { name: "Remove from support@primary.example" });
    await act(async () => execution.resolve(removed));

    expect(screen.queryByText(removed.message)).not.toBeInTheDocument();
    expect(other).toBeEnabled();
    expect(api.listGoogleWorkspaceUserGroupMemberships).toHaveBeenCalledTimes(2);
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("ignores a late preview and a late ambiguous failure of a previous user", async () => {
    const latePreview = deferred<GroupMembershipPreview>();
    api.previewGroupMembershipChange.mockReturnValueOnce(latePreview.promise);
    const second = { ...target, id: "user-2", primary_email: "second@primary.example" };
    const { interaction, update } = setup();
    await interaction.click(await removeSales());
    update({ user: second });
    await act(async () => latePreview.resolve(preview));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    const execution = deferred<GroupMembershipMutationResult>();
    api.executeGroupMembershipChange.mockReturnValue(execution.promise);
    update({ user: target });
    await confirmSales(interaction);
    update({ user: second });
    await act(async () => execution.reject(ambiguous));
    expect(api.reconcileGroupMembershipChange).not.toHaveBeenCalled();
    expect(screen.queryByText(/Outcome still unknown/)).not.toBeInTheDocument();
  });

  it("does not report a change after it was unmounted", async () => {
    const execution = deferred<GroupMembershipMutationResult>();
    api.executeGroupMembershipChange.mockReturnValue(execution.promise);
    const { interaction, onChanged, unmount } = setup();
    await confirmSales(interaction);
    unmount();
    await act(async () => execution.resolve(removed));
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("ignores a late list of a previous user", async () => {
    const late = deferred<GoogleWorkspaceUserGroupMembershipResult>();
    api.listGoogleWorkspaceUserGroupMemberships
      .mockReturnValueOnce(late.promise)
      .mockResolvedValue(listing([membership("support")], { user_id: "user-2" }));
    const { update } = setup();
    update({ user: { ...target, id: "user-2", primary_email: "second@primary.example" } });
    expect(await screen.findByText("support@primary.example")).toBeVisible();
    await act(async () => late.resolve(listing([membership("sales")])));
    expect(screen.queryByText("sales@primary.example")).not.toBeInTheDocument();
  });

  it("refuses a list that belongs to another account", async () => {
    api.listGoogleWorkspaceUserGroupMemberships.mockResolvedValue(
      listing([membership("sales")], { user_id: "someone-else" })
    );
    setup();
    expect(await screen.findByRole("alert")).toHaveTextContent(/now belongs to another account/);
    expect(screen.queryByText("sales@primary.example")).not.toBeInTheDocument();
  });

  it("pages forward and back, shows omitted counts and restarts after an expired page", async () => {
    api.listGoogleWorkspaceUserGroupMemberships.mockResolvedValue(
      listing([], { next_page_token: "next", omitted_external_count: 2, omitted_indirect_count: 1 })
    );
    const { interaction } = setup();
    expect(await screen.findByText(/more groups still have to be checked/)).toBeVisible();
    expect(screen.getByText(/2 outside this\s+customer and 1 indirect or unavailable/)).toBeVisible();

    const lastToken = () => api.listGoogleWorkspaceUserGroupMemberships.mock.lastCall?.[3];
    await interaction.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("Page 2");
    expect(lastToken()).toBe("next");
    await waitFor(() => expect(screen.getByRole("button", { name: "Previous" })).toBeEnabled());
    await interaction.click(screen.getByRole("button", { name: "Previous" }));
    expect(lastToken()).toBeNull();

    api.listGoogleWorkspaceUserGroupMemberships.mockRejectedValueOnce(
      new ApiError("private upstream", 400, "google_page_token_invalid")
    );
    await waitFor(() => expect(screen.getByRole("button", { name: "Next" })).toBeEnabled());
    await interaction.click(screen.getByRole("button", { name: "Next" }));
    await interaction.click(await screen.findByRole("button", { name: "Try again" }));
    expect(lastToken()).toBeNull();
    expect(await screen.findByText("Page 1")).toBeVisible();

    fireEvent.change(screen.getByLabelText("Rows per page"), { target: { value: "25" } });
    await waitFor(() =>
      expect(api.listGoogleWorkspaceUserGroupMemberships.mock.lastCall?.slice(2, 4)).toEqual([25, null])
    );
  });

  it("is read-only without administrator access", async () => {
    setup({ canMutate: false });
    expect(await removeSales()).toBeDisabled();
    expect(screen.getByText(/Only customer administrators/)).toBeVisible();
  });

  it("reads the current address after a removal that was running during a rename", async () => {
    const execution = deferred<GroupMembershipMutationResult>();
    api.executeGroupMembershipChange.mockReturnValue(execution.promise);
    const { interaction, update } = setup();
    await confirmSales(interaction);
    update({ user: { ...target, primary_email: "renamed@primary.example" } });
    await act(async () => execution.resolve(removed));
    expect(await screen.findByText(removed.message)).toBeVisible();
    expect(api.listGoogleWorkspaceUserGroupMemberships.mock.lastCall?.[1]).toBe("renamed@primary.example");
  });
});
