import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ComponentProps } from "react";

import {
  ApiError,
  executeGoogleWorkspaceUserUndelete,
  listGoogleWorkspaceOrganizationalUnits,
  previewGoogleWorkspaceUserUndelete,
  reauthenticateGoogleWorkspaceUserUndelete,
  reconcileGoogleWorkspaceUserUndelete
} from "../../api/client";
import type {
  GoogleWorkspaceDeletedUser,
  GoogleWorkspaceOrganizationalUnitTreeNode,
  GoogleWorkspaceUserUndeletePreview
} from "../../types";
import { UserRestore } from "./UserRestore";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return {
    ...actual,
    executeGoogleWorkspaceUserUndelete: vi.fn(),
    listGoogleWorkspaceOrganizationalUnits: vi.fn(),
    previewGoogleWorkspaceUserUndelete: vi.fn(),
    reauthenticateGoogleWorkspaceUserUndelete: vi.fn(),
    reconcileGoogleWorkspaceUserUndelete: vi.fn()
  };
});

const deleted: GoogleWorkspaceDeletedUser = {
  id: "deleted-user-1",
  primary_email: "casey@example.test",
  full_name: "Casey Example",
  org_unit_path: "/Leavers",
  deletion_time: "2099-12-01T12:00:00Z",
  restore_window_ends_at: "2099-12-21T12:00:00Z",
  within_estimated_restore_window: true,
  was_super_admin: false,
  was_delegated_admin: false
};

function unit(
  id: string,
  path: string,
  overrides: Partial<GoogleWorkspaceOrganizationalUnitTreeNode> = {}
): GoogleWorkspaceOrganizationalUnitTreeNode {
  return {
    id,
    name: path.split("/").pop() || "Root",
    description: null,
    path,
    parent_id: null,
    parent_path: path === "/" ? null : "/",
    read_only: true,
    user_move_protected: false,
    children: [],
    ...overrides
  };
}

const hierarchy = {
  roots: [
    unit("id:root", "/", {
      children: [
        unit("id:returners", "/Returners"),
        unit("id:guests", "/Workspace Guests", {
          user_move_protected: true,
          children: [unit("id:guest-child", "/Workspace Guests/Child")]
        })
      ]
    })
  ],
  total: 4
};

const preview: GoogleWorkspaceUserUndeletePreview = {
  operation: "user_undelete",
  target_google_id: deleted.id,
  primary_email: deleted.primary_email,
  full_name: deleted.full_name,
  previous_org_unit_path: "/Leavers",
  deletion_time: deleted.deletion_time as string,
  restore_window_ends_at: deleted.restore_window_ends_at as string,
  org_unit_id: "id:returners",
  org_unit_path: "/Returners",
  reason: "deleted_in_error",
  typed_confirmation: "RESTORE casey@example.test",
  confirmation_token: "confirmation-token-kept-only-in-memory-123456",
  expires_at: "2099-12-12T12:05:00Z",
  effect: "Ask Google to restore this account into /Returners with one users.undelete request.",
  former_administrator: "none",
  restore_warnings: ["WGASuite does not claim that data is fully restored."]
};

function renderRestore(overrides: Partial<ComponentProps<typeof UserRestore>> = {}) {
  const props = {
    organizationId: "organization-1",
    user: deleted,
    canMutate: true,
    onRestored: vi.fn(),
    ...overrides
  };
  return { ...render(<UserRestore {...props} />), props };
}

async function prepare(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: "Restore casey@example.test" }));
  const unitSelect = await screen.findByLabelText("Restore into organizational unit");
  await waitFor(() => expect(unitSelect).toBeEnabled());
  await user.selectOptions(unitSelect, "id:returners");
  await user.selectOptions(screen.getByLabelText("Approved reason"), "deleted_in_error");
  await user.click(screen.getByRole("checkbox", { name: /not necessarily all of its data/ }));
  await user.type(screen.getByLabelText("Your WGASuite password"), "local-auth-secret-marker");
  await user.click(screen.getByRole("button", { name: "Reauthenticate and review restore" }));
  await screen.findByText("One no-retry restore request");
}

describe("UserRestore", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(listGoogleWorkspaceOrganizationalUnits).mockResolvedValue(hierarchy);
    vi.mocked(reauthenticateGoogleWorkspaceUserUndelete).mockResolvedValue({
      reauthentication_token: "reauthentication-token-not-persisted-123456",
      expires_at: "2099-12-12T12:04:00Z"
    });
    vi.mocked(previewGoogleWorkspaceUserUndelete).mockResolvedValue(preview);
    vi.mocked(executeGoogleWorkspaceUserUndelete).mockResolvedValue({
      operation: "user_undelete",
      target_google_id: deleted.id,
      primary_email: deleted.primary_email,
      org_unit_path: "/Returners",
      outcome: "restore_accepted",
      message: "Google accepted the restore request for the account.",
      former_administrator: "none"
    });
  });

  it("offers only verified non-guest units and requires every gate before a server preview", async () => {
    const user = userEvent.setup();
    renderRestore();
    await user.click(screen.getByRole("button", { name: "Restore casey@example.test" }));
    const unitSelect = await screen.findByLabelText("Restore into organizational unit");
    await waitFor(() => expect(unitSelect).toBeEnabled());
    const options = within(unitSelect).getAllByRole("option").map((option) => option.textContent);
    expect(options).toEqual(["Select an organizational unit", "/", "/Returners"]);
    expect(screen.getByText(/not mean that mail, Drive files, licenses/)).toBeInTheDocument();

    const submit = screen.getByRole("button", { name: "Reauthenticate and review restore" });
    await user.selectOptions(unitSelect, "id:returners");
    await user.selectOptions(screen.getByLabelText("Approved reason"), "deleted_in_error");
    await user.type(screen.getByLabelText("Your WGASuite password"), "local-auth-secret-marker");
    expect(submit).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /not necessarily all of its data/ }));
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText("One no-retry restore request");

    expect(reauthenticateGoogleWorkspaceUserUndelete).toHaveBeenCalledWith(
      "organization-1",
      { target_google_id: deleted.id, primary_email: deleted.primary_email },
      "local-auth-secret-marker",
      expect.any(AbortSignal)
    );
    expect(previewGoogleWorkspaceUserUndelete).toHaveBeenCalledWith(
      "organization-1",
      {
        target_google_id: deleted.id,
        primary_email: deleted.primary_email,
        org_unit_id: "id:returners",
        reason: "deleted_in_error",
        restore_limits_acknowledged: true,
        reauthentication_token: "reauthentication-token-not-persisted-123456"
      },
      expect.any(AbortSignal)
    );
    expect(JSON.stringify(vi.mocked(previewGoogleWorkspaceUserUndelete).mock.calls)).not.toContain(
      "local-auth-secret-marker"
    );
  });

  it("executes once only after the exact typed restore confirmation", async () => {
    const user = userEvent.setup();
    const { props } = renderRestore();
    await prepare(user);
    const confirm = screen.getByRole("button", { name: "Restore account once" });
    expect(confirm).toBeDisabled();
    const typed = screen.getByLabelText(/Type “RESTORE casey@example\.test”/);
    await user.type(typed, "DELETE casey@example.test");
    expect(confirm).toBeDisabled();
    await user.clear(typed);
    await user.type(typed, "RESTORE casey@example.test");
    expect(confirm).toBeEnabled();
    await user.dblClick(confirm);

    await waitFor(() =>
      expect(props.onRestored).toHaveBeenCalledWith("Google accepted the restore request for the account.")
    );
    expect(executeGoogleWorkspaceUserUndelete).toHaveBeenCalledTimes(1);
    expect(executeGoogleWorkspaceUserUndelete).toHaveBeenCalledWith(
      "organization-1",
      {
        confirmation_token: preview.confirmation_token,
        typed_confirmation: "RESTORE casey@example.test",
        reason: "deleted_in_error",
        org_unit_id: "id:returners",
        restore_limits_acknowledged: true
      },
      expect.any(AbortSignal)
    );
  });

  it("reconciles an ambiguous restore read-only and never retries", async () => {
    vi.mocked(executeGoogleWorkspaceUserUndelete).mockRejectedValue(
      new ApiError("timeout", 504, "google_timeout", { reconciliationAvailable: true, correlationId: "c-1" })
    );
    vi.mocked(reconcileGoogleWorkspaceUserUndelete).mockResolvedValue({
      operation: "user_undelete",
      status: "unknown",
      target_google_id: deleted.id,
      observed_state: "deleted",
      observed_org_unit_path: null,
      attempts: 4,
      correlation_id: "c-1",
      message: "An active account was not observed. The outcome remains unknown; do not retry automatically."
    });
    const user = userEvent.setup();
    renderRestore();
    await prepare(user);
    await user.type(screen.getByLabelText(/Type “RESTORE/), "RESTORE casey@example.test");
    await user.click(screen.getByRole("button", { name: "Restore account once" }));

    expect(await screen.findByText("Outcome remains unknown")).toBeInTheDocument();
    expect(executeGoogleWorkspaceUserUndelete).toHaveBeenCalledTimes(1);
    expect(reconcileGoogleWorkspaceUserUndelete).toHaveBeenCalledWith(
      "organization-1",
      {
        confirmation_token: preview.confirmation_token,
        reason: "deleted_in_error",
        org_unit_id: "id:returners",
        restore_limits_acknowledged: true
      },
      expect.any(AbortSignal)
    );
    expect(screen.getByRole("button", { name: "Close without retrying" })).toBeInTheDocument();
  });

  it("reports a conclusive not-restored reconciliation as not applied, without success", async () => {
    const onRestored = vi.fn();
    vi.mocked(executeGoogleWorkspaceUserUndelete).mockRejectedValue(
      new ApiError("timeout", 504, "google_timeout", { reconciliationAvailable: true, correlationId: "c-3" })
    );
    vi.mocked(reconcileGoogleWorkspaceUserUndelete).mockResolvedValue({
      operation: "user_undelete",
      status: "observed_not_restored",
      target_google_id: deleted.id,
      observed_state: "deleted",
      observed_org_unit_path: null,
      attempts: 4,
      correlation_id: "c-3",
      message: "The account is not active, so the restore was not applied as far as WGASuite can observe."
    });
    const user = userEvent.setup();
    renderRestore({ onRestored });
    await prepare(user);
    await user.type(screen.getByLabelText(/Type “RESTORE/), "RESTORE casey@example.test");
    await user.click(screen.getByRole("button", { name: "Restore account once" }));

    expect(await screen.findByText("Restore was not applied")).toBeInTheDocument();
    expect(screen.getByText("c-3")).toBeInTheDocument();
    expect(onRestored).not.toHaveBeenCalled();
    expect(executeGoogleWorkspaceUserUndelete).toHaveBeenCalledTimes(1);
  });

  it("allows a confirmed retry after a failed restore with a fresh, empty confirmation", async () => {
    vi.mocked(executeGoogleWorkspaceUserUndelete)
      .mockRejectedValueOnce(new ApiError("rejected", 400, "google_api_error"))
      .mockResolvedValueOnce({
        operation: "user_undelete",
        target_google_id: deleted.id,
        primary_email: deleted.primary_email,
        org_unit_path: "/Returners",
        outcome: "restore_accepted",
        message: "Google accepted the restore request for the account.",
        former_administrator: "none"
      });
    const user = userEvent.setup();
    const { props } = renderRestore();
    await prepare(user);
    await user.type(screen.getByLabelText(/Type “RESTORE/), "RESTORE casey@example.test");
    await user.click(screen.getByRole("button", { name: "Restore account once" }));
    expect(await screen.findByText("rejected")).toBeInTheDocument();
    expect(screen.queryByText("One no-retry restore request")).not.toBeInTheDocument();

    await user.type(screen.getByLabelText("Your WGASuite password"), "local-auth-secret-marker");
    await user.click(screen.getByRole("button", { name: "Reauthenticate and review restore" }));
    await screen.findByText("One no-retry restore request");
    const confirmation = screen.getByLabelText(/Type “RESTORE/);
    expect(confirmation).toHaveValue("");
    expect(screen.getByRole("button", { name: "Restore account once" })).toBeDisabled();
    await user.type(confirmation, "RESTORE casey@example.test");
    await user.click(screen.getByRole("button", { name: "Restore account once" }));

    await waitFor(() =>
      expect(props.onRestored).toHaveBeenCalledWith("Google accepted the restore request for the account.")
    );
    expect(executeGoogleWorkspaceUserUndelete).toHaveBeenCalledTimes(2);
    expect(previewGoogleWorkspaceUserUndelete).toHaveBeenCalledTimes(2);
  });

  it("clears the typed restore confirmation when an expired preview is discarded", async () => {
    vi.mocked(previewGoogleWorkspaceUserUndelete)
      .mockResolvedValueOnce({ ...preview, expires_at: "2000-01-01T00:00:00Z" })
      .mockResolvedValueOnce(preview);
    const user = userEvent.setup();
    renderRestore();
    await prepare(user);
    await user.type(screen.getByLabelText(/Type “RESTORE/), "RESTORE casey@example.test");
    await user.click(screen.getByRole("button", { name: "Restore account once" }));
    expect(await screen.findByText(/protected preview expired/)).toBeInTheDocument();
    expect(executeGoogleWorkspaceUserUndelete).not.toHaveBeenCalled();

    await user.type(screen.getByLabelText("Your WGASuite password"), "local-auth-secret-marker");
    await user.click(screen.getByRole("button", { name: "Reauthenticate and review restore" }));
    await screen.findByText("One no-retry restore request");
    expect(screen.getByLabelText(/Type “RESTORE/)).toHaveValue("");
  });

  it("explains the super-administrator requirement", async () => {
    vi.mocked(reauthenticateGoogleWorkspaceUserUndelete).mockRejectedValue(
      new ApiError("forbidden", 403, "google_user_undelete_super_admin_required")
    );
    const user = userEvent.setup();
    renderRestore();
    await user.click(screen.getByRole("button", { name: "Restore casey@example.test" }));
    const unitSelect = await screen.findByLabelText("Restore into organizational unit");
    await waitFor(() => expect(unitSelect).toBeEnabled());
    await user.selectOptions(unitSelect, "id:returners");
    await user.selectOptions(screen.getByLabelText("Approved reason"), "deleted_in_error");
    await user.click(screen.getByRole("checkbox", { name: /not necessarily all of its data/ }));
    await user.type(screen.getByLabelText("Your WGASuite password"), "local-auth-secret-marker");
    await user.click(screen.getByRole("button", { name: "Reauthenticate and review restore" }));

    expect(await screen.findByText(/Only a Google super administrator can restore users/)).toBeInTheDocument();
    expect(previewGoogleWorkspaceUserUndelete).not.toHaveBeenCalled();
  });

  it("allows former administrators with an explicit privilege warning", async () => {
    vi.mocked(previewGoogleWorkspaceUserUndelete).mockResolvedValue({
      ...preview,
      former_administrator: "super_admin",
      restore_warnings: ["Its super-administrator privileges can return with the account.", ...preview.restore_warnings]
    });
    const user = userEvent.setup();
    renderRestore({ user: { ...deleted, was_super_admin: true } });
    const button = screen.getByRole("button", { name: "Restore casey@example.test" });
    expect(button).toBeEnabled();
    await user.click(button);
    expect(await screen.findByText("Former administrator")).toBeInTheDocument();
    expect(screen.getByText(/super-administrator privileges can return with the account/)).toBeInTheDocument();
  });

  it("treats unknown admin flags as a possible administrator", async () => {
    const user = userEvent.setup();
    renderRestore({ user: { ...deleted, was_delegated_admin: null } });
    await user.click(screen.getByRole("button", { name: "Restore casey@example.test" }));
    expect(await screen.findByText(/did not report whether this account was an administrator/)).toBeInTheDocument();
  });

  it("blocks expired records and hides the action without the platform administrator role", () => {
    const { rerender } = renderRestore({ user: { ...deleted, within_estimated_restore_window: null } });
    expect(screen.getByRole("button", { name: "Restore casey@example.test" })).toBeDisabled();
    rerender(
      <UserRestore
        organizationId="organization-1"
        user={{ ...deleted, within_estimated_restore_window: false }}
        canMutate
        onRestored={vi.fn()}
      />
    );
    expect(screen.getByRole("button", { name: "Restore casey@example.test" })).toBeDisabled();
    rerender(
      <UserRestore organizationId="organization-1" user={deleted} canMutate={false} onRestored={vi.fn()} />
    );
    expect(screen.queryByRole("button", { name: /Restore/ })).not.toBeInTheDocument();
  });

  it("discards an in-flight preview after a tenant switch", async () => {
    let resolvePreview!: (value: GoogleWorkspaceUserUndeletePreview) => void;
    vi.mocked(previewGoogleWorkspaceUserUndelete).mockImplementation(
      () => new Promise((resolve) => { resolvePreview = resolve; })
    );
    const user = userEvent.setup();
    const { rerender, props } = renderRestore();
    await user.click(screen.getByRole("button", { name: "Restore casey@example.test" }));
    const unitSelect = await screen.findByLabelText("Restore into organizational unit");
    await waitFor(() => expect(unitSelect).toBeEnabled());
    await user.selectOptions(unitSelect, "id:returners");
    await user.selectOptions(screen.getByLabelText("Approved reason"), "deleted_in_error");
    await user.click(screen.getByRole("checkbox", { name: /not necessarily all of its data/ }));
    await user.type(screen.getByLabelText("Your WGASuite password"), "local-auth-secret-marker");
    await user.click(screen.getByRole("button", { name: "Reauthenticate and review restore" }));
    await waitFor(() => expect(previewGoogleWorkspaceUserUndelete).toHaveBeenCalled());
    rerender(<UserRestore {...props} organizationId="organization-2" />);
    resolvePreview(preview);
    await waitFor(() => expect(screen.queryByText("One no-retry restore request")).not.toBeInTheDocument());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
