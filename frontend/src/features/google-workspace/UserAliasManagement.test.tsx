import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  executeGoogleWorkspaceUserAlias,
  getGoogleWorkspaceUserAliasInventory,
  previewGoogleWorkspaceUserAlias
} from "../../api/client";
import type { GoogleWorkspaceUser } from "../../types";
import { UserAliasManagement } from "./UserAliasManagement";

vi.mock("../../api/client", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../api/client")>();
  return {
    ...original,
    executeGoogleWorkspaceUserAlias: vi.fn(),
    getGoogleWorkspaceUserAliasInventory: vi.fn(),
    previewGoogleWorkspaceUserAlias: vi.fn(),
    reconcileGoogleWorkspaceUserAlias: vi.fn()
  };
});

const user: GoogleWorkspaceUser = {
  id: "user-1",
  full_name: "Casey Example",
  primary_email: "casey@example.test",
  aliases: ["casey.alias@example.test"],
  non_editable_aliases: ["casey@domain-alias.test"],
  suspended: false,
  archived: false,
  org_unit_path: "/",
  is_mailbox_setup: true,
  matched_by: "primary_email",
  is_super_admin: false,
  is_delegated_admin: false,
  is_guest_user: false,
  creation_time: null,
  last_login_time: null,
  suspension_reason: null,
  deletion_time: null,
  profile: undefined
};

const inventory = {
  target_google_id: "user-1",
  primary_email: "casey@example.test",
  editable_aliases: ["casey.alias@example.test"],
  non_editable_aliases: ["casey@domain-alias.test"],
  eligible_domains: ["example.test", "secondary.test"],
  alias_limit: 30,
  inventory_status: "available" as const
};

function renderAliases(onRefreshById = vi.fn().mockResolvedValue(undefined)) {
  vi.mocked(getGoogleWorkspaceUserAliasInventory).mockResolvedValue(inventory);
  render(
    <UserAliasManagement
      organizationId="organization-1"
      user={user}
      canMutate
      onRefreshById={onRefreshById}
    />
  );
  return onRefreshById;
}

describe("UserAliasManagement", () => {
  beforeEach(() => vi.clearAllMocks());

  it("renders authoritative editable and non-editable inventory", async () => {
    renderAliases();
    expect(await screen.findByText("1 of 30 editable aliases used")).toBeVisible();
    expect(screen.getByText("casey@example.test")).toBeVisible();
    expect(screen.getByText("casey.alias@example.test")).toBeVisible();
    expect(screen.getByText("casey@domain-alias.test")).toBeVisible();
    expect(screen.getByRole("button", { name: "Remove alias casey.alias@example.test" })).toBeVisible();
    expect(screen.queryByRole("button", { name: /Remove alias casey@domain-alias/ })).not.toBeInTheDocument();
  });

  it("adds one alias only after exact typed confirmation and refreshes by immutable ID", async () => {
    vi.mocked(previewGoogleWorkspaceUserAlias).mockResolvedValue({
      operation: "user_alias_add",
      target_google_id: "user-1",
      primary_email: user.primary_email,
      alias: "new.alias@secondary.test",
      editable_alias_count: 1,
      alias_limit: 30,
      typed_confirmation: "new.alias@secondary.test",
      confirmation_token: "add-token",
      expires_at: "2099-01-01T00:00:00Z",
      effect: "One editable alias will be added."
    });
    vi.mocked(executeGoogleWorkspaceUserAlias).mockResolvedValue({
      operation: "user_alias_add",
      target_google_id: "user-1",
      primary_email: user.primary_email,
      alias: "new.alias@secondary.test",
      outcome: "added",
      message: "Alias added."
    });
    const refresh = renderAliases();
    fireEvent.click(await screen.findByRole("button", { name: "Add alias" }));
    fireEvent.change(screen.getByLabelText("Alias local part"), { target: { value: "new.alias" } });
    fireEvent.change(screen.getByLabelText("Verified Workspace domain"), { target: { value: "secondary.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Review add" }));
    expect(await screen.findByText(/One editable alias will be added/)).toBeVisible();
    expect(previewGoogleWorkspaceUserAlias).toHaveBeenCalledWith(
      "organization-1",
      "add",
      "user-1",
      "new.alias@secondary.test"
    );
    const confirm = screen.getByRole("button", { name: "Confirm one add" });
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type new\.alias@secondary\.test/), {
      target: { value: "new.alias@secondary.test" }
    });
    fireEvent.click(confirm);
    await waitFor(() => expect(executeGoogleWorkspaceUserAlias).toHaveBeenCalledTimes(1));
    expect(refresh).toHaveBeenCalledWith("user-1");
  });

  it("removes only the selected editable alias after preview", async () => {
    vi.mocked(previewGoogleWorkspaceUserAlias).mockResolvedValue({
      operation: "user_alias_remove",
      target_google_id: "user-1",
      primary_email: user.primary_email,
      alias: "casey.alias@example.test",
      editable_alias_count: 1,
      alias_limit: 30,
      typed_confirmation: "casey.alias@example.test",
      confirmation_token: "remove-token",
      expires_at: "2099-01-01T00:00:00Z",
      effect: "Mail delivery can stop."
    });
    renderAliases();
    fireEvent.click(await screen.findByRole("button", { name: "Remove alias casey.alias@example.test" }));
    fireEvent.click(screen.getByRole("button", { name: "Review remove" }));
    expect(await screen.findByText(/Mail delivery can stop/)).toBeVisible();
    expect(previewGoogleWorkspaceUserAlias).toHaveBeenCalledWith(
      "organization-1",
      "remove",
      "user-1",
      "casey.alias@example.test"
    );
  });

  it("shows inventory without mutation controls to unauthorized viewers", () => {
    render(
      <UserAliasManagement
        organizationId="organization-1"
        user={user}
        canMutate={false}
        onRefreshById={vi.fn()}
      />
    );
    expect(screen.getByText("casey.alias@example.test")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Add alias" })).not.toBeInTheDocument();
    expect(getGoogleWorkspaceUserAliasInventory).not.toHaveBeenCalled();
  });

  it("keeps the success outcome after refreshing the same user and clears it for another user", async () => {
    vi.mocked(getGoogleWorkspaceUserAliasInventory).mockResolvedValue(inventory);
    vi.mocked(previewGoogleWorkspaceUserAlias).mockResolvedValue({
      operation: "user_alias_add",
      target_google_id: "user-1",
      primary_email: user.primary_email,
      alias: "kept.alias@example.test",
      editable_alias_count: 1,
      alias_limit: 30,
      typed_confirmation: "kept.alias@example.test",
      confirmation_token: "keep-token",
      expires_at: "2099-01-01T00:00:00Z",
      effect: "One editable alias will be added."
    });
    vi.mocked(executeGoogleWorkspaceUserAlias).mockResolvedValue({
      operation: "user_alias_add",
      target_google_id: "user-1",
      primary_email: user.primary_email,
      alias: "kept.alias@example.test",
      outcome: "added",
      message: "Alias added."
    });
    const props = { organizationId: "organization-1", canMutate: true, onRefreshById: vi.fn().mockResolvedValue(undefined) };
    const { rerender } = render(<UserAliasManagement {...props} user={user} />);
    fireEvent.click(await screen.findByRole("button", { name: "Add alias" }));
    fireEvent.change(screen.getByLabelText("Alias local part"), { target: { value: "kept.alias" } });
    fireEvent.click(screen.getByRole("button", { name: "Review add" }));
    fireEvent.change(await screen.findByLabelText(/Type kept\.alias@example\.test/), {
      target: { value: "kept.alias@example.test" }
    });
    fireEvent.click(screen.getByRole("button", { name: "Confirm one add" }));
    expect(await screen.findByText("Alias added.")).toBeVisible();

    // The parent refresh by immutable ID delivers a new object for the same user.
    rerender(<UserAliasManagement {...props} user={{ ...user, aliases: [...user.aliases, "kept.alias@example.test"] }} />);
    await waitFor(() => expect(getGoogleWorkspaceUserAliasInventory).toHaveBeenCalledTimes(3));
    expect(screen.getByText("Alias added.")).toBeVisible();

    rerender(<UserAliasManagement {...props} user={{ ...user, id: "user-2", primary_email: "other@example.test" }} />);
    await waitFor(() => expect(screen.queryByText("Alias added.")).not.toBeInTheDocument());
  });

  it("ignores a late inventory response after tenant switching", async () => {
    let resolveInventory: ((value: typeof inventory) => void) | undefined;
    vi.mocked(getGoogleWorkspaceUserAliasInventory).mockReturnValue(
      new Promise((resolve) => { resolveInventory = resolve; })
    );
    const { rerender } = render(
      <UserAliasManagement
        organizationId="organization-1"
        user={user}
        canMutate
        onRefreshById={vi.fn()}
      />
    );
    rerender(
      <UserAliasManagement
        organizationId="organization-2"
        user={{ ...user, aliases: [] }}
        canMutate={false}
        onRefreshById={vi.fn()}
      />
    );
    resolveInventory?.(inventory);
    await waitFor(() => expect(screen.queryByText("1 of 30 editable aliases used")).not.toBeInTheDocument());
  });
});
