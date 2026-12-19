import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ComponentProps } from "react";

import {
  ApiError,
  executeGoogleWorkspaceUserDelete,
  previewGoogleWorkspaceUserDelete,
  reauthenticateGoogleWorkspaceUserDelete,
  reconcileGoogleWorkspaceUserDelete
} from "../../api/client";
import type { GoogleWorkspaceUser, GoogleWorkspaceUserDeletePreview } from "../../types";
import { UserDeletion } from "./UserDeletion";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return {
    ...actual,
    executeGoogleWorkspaceUserDelete: vi.fn(),
    previewGoogleWorkspaceUserDelete: vi.fn(),
    reauthenticateGoogleWorkspaceUserDelete: vi.fn(),
    reconcileGoogleWorkspaceUserDelete: vi.fn()
  };
});

const target: GoogleWorkspaceUser = {
  id: "google-user-1",
  full_name: "Casey Example",
  primary_email: "casey@example.test",
  aliases: ["alias@example.test"],
  non_editable_aliases: [],
  suspended: true,
  archived: false,
  org_unit_path: "/Leavers",
  is_mailbox_setup: true,
  is_super_admin: false,
  is_delegated_admin: false,
  is_guest_user: false,
  creation_time: null,
  last_login_time: null,
  matched_by: "immutable_id"
};

const preview: GoogleWorkspaceUserDeletePreview = {
  operation: "user_delete",
  target_google_id: target.id,
  primary_email: target.primary_email,
  full_name: target.full_name,
  org_unit_path: "/Leavers",
  suspended: true,
  alias_count: 1,
  last_login_time: null,
  reason: "offboarding",
  typed_confirmation: "DELETE casey@example.test",
  confirmation_token: "confirmation-token-kept-only-in-memory-123456",
  expires_at: "2099-12-12T12:05:00Z",
  effect: "Delete this Google Workspace account with one users.delete request.",
  impact_warnings: ["Drive files are not transferred by WGASuite.", "Restore window is about 20 days."]
};

function renderDeletion(overrides: Partial<ComponentProps<typeof UserDeletion>> = {}) {
  const props = {
    organizationId: "organization-1",
    user: target,
    canMutate: true,
    onDeleted: vi.fn(),
    ...overrides
  };
  return { ...render(<UserDeletion {...props} />), props };
}

async function prepare(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: "Delete user" }));
  await user.selectOptions(screen.getByLabelText("Approved reason"), "offboarding");
  await user.click(screen.getByRole("checkbox", { name: /required data was transferred/ }));
  await user.type(screen.getByLabelText("Your WGASuite password"), "local-auth-secret-marker");
  await user.click(screen.getByRole("button", { name: "Reauthenticate and review deletion" }));
  await screen.findByText("One no-retry deletion");
}

describe("UserDeletion", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(reauthenticateGoogleWorkspaceUserDelete).mockResolvedValue({
      reauthentication_token: "reauthentication-token-not-persisted-123456",
      expires_at: "2099-12-12T12:04:00Z"
    });
    vi.mocked(previewGoogleWorkspaceUserDelete).mockResolvedValue(preview);
    vi.mocked(executeGoogleWorkspaceUserDelete).mockResolvedValue({
      operation: "user_delete",
      target_google_id: target.id,
      primary_email: target.primary_email,
      outcome: "deleted",
      message: "Google accepted the deletion request."
    });
  });

  it("requires reason, data acknowledgement and reauthentication before a server preview", async () => {
    const user = userEvent.setup();
    renderDeletion();
    await user.click(screen.getByRole("button", { name: "Delete user" }));
    const submit = screen.getByRole("button", { name: "Reauthenticate and review deletion" });
    expect(submit).toBeDisabled();
    expect(screen.getByText(/WGASuite does not transfer Drive files/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Approved reason"), "offboarding");
    await user.type(screen.getByLabelText("Your WGASuite password"), "local-auth-secret-marker");
    expect(submit).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /required data was transferred/ }));
    expect(submit).toBeEnabled();
    await user.click(submit);
    await screen.findByText("One no-retry deletion");

    expect(reauthenticateGoogleWorkspaceUserDelete).toHaveBeenCalledWith(
      "organization-1",
      target.id,
      "local-auth-secret-marker",
      expect.any(AbortSignal)
    );
    expect(previewGoogleWorkspaceUserDelete).toHaveBeenCalledWith(
      "organization-1",
      {
        target_google_id: target.id,
        reason: "offboarding",
        data_impact_acknowledged: true,
        reauthentication_token: "reauthentication-token-not-persisted-123456"
      },
      expect.any(AbortSignal)
    );
    expect(JSON.stringify(vi.mocked(previewGoogleWorkspaceUserDelete).mock.calls)).not.toContain(
      "local-auth-secret-marker"
    );
    expect(screen.getByText("Drive files are not transferred by WGASuite.")).toBeInTheDocument();
  });

  it("enables the single execution only after the exact typed confirmation", async () => {
    const user = userEvent.setup();
    const { props } = renderDeletion();
    await prepare(user);
    const confirm = screen.getByRole("button", { name: "Delete account once" });
    expect(confirm).toBeDisabled();
    await user.type(screen.getByLabelText(/Type “DELETE casey@example\.test”/), "casey@example.test");
    expect(confirm).toBeDisabled();
    await user.clear(screen.getByLabelText(/Type “DELETE casey@example\.test”/));
    await user.type(screen.getByLabelText(/Type “DELETE casey@example\.test”/), "DELETE casey@example.test");
    expect(confirm).toBeEnabled();
    await user.dblClick(confirm);

    await waitFor(() => expect(props.onDeleted).toHaveBeenCalledWith("Google accepted the deletion request."));
    expect(executeGoogleWorkspaceUserDelete).toHaveBeenCalledTimes(1);
    expect(executeGoogleWorkspaceUserDelete).toHaveBeenCalledWith(
      "organization-1",
      {
        confirmation_token: preview.confirmation_token,
        typed_confirmation: "DELETE casey@example.test",
        reason: "offboarding",
        data_impact_acknowledged: true
      },
      expect.any(AbortSignal)
    );
  });

  it("reconciles an ambiguous result read-only and never retries", async () => {
    vi.mocked(executeGoogleWorkspaceUserDelete).mockRejectedValue(
      new ApiError("timeout", 504, "google_timeout", { reconciliationAvailable: true, correlationId: "c-1" })
    );
    vi.mocked(reconcileGoogleWorkspaceUserDelete).mockResolvedValue({
      operation: "user_delete",
      status: "unknown",
      target_google_id: target.id,
      observed_state: "active",
      attempts: 4,
      correlation_id: "c-1",
      message: "Deletion was not observed. The outcome remains unknown; do not retry automatically."
    });
    const user = userEvent.setup();
    renderDeletion();
    await prepare(user);
    await user.type(screen.getByLabelText(/Type “DELETE/), "DELETE casey@example.test");
    await user.click(screen.getByRole("button", { name: "Delete account once" }));

    expect(await screen.findByText("Outcome remains unknown")).toBeInTheDocument();
    expect(executeGoogleWorkspaceUserDelete).toHaveBeenCalledTimes(1);
    expect(reconcileGoogleWorkspaceUserDelete).toHaveBeenCalledWith(
      "organization-1",
      {
        confirmation_token: preview.confirmation_token,
        reason: "offboarding",
        data_impact_acknowledged: true
      },
      expect.any(AbortSignal)
    );
    expect(screen.getByRole("button", { name: "Close without retrying" })).toBeInTheDocument();
  });

  it("reports a conclusive not-deleted reconciliation as not applied, without success", async () => {
    const onDeleted = vi.fn();
    vi.mocked(executeGoogleWorkspaceUserDelete).mockRejectedValue(
      new ApiError("timeout", 504, "google_timeout", { reconciliationAvailable: true, correlationId: "c-2" })
    );
    vi.mocked(reconcileGoogleWorkspaceUserDelete).mockResolvedValue({
      operation: "user_delete",
      status: "observed_not_deleted",
      target_google_id: target.id,
      observed_state: "active",
      attempts: 4,
      correlation_id: "c-2",
      message: "The account is still active, so the deletion was not applied as far as WGASuite can observe."
    });
    const user = userEvent.setup();
    renderDeletion({ onDeleted });
    await prepare(user);
    await user.type(screen.getByLabelText(/Type “DELETE/), "DELETE casey@example.test");
    await user.click(screen.getByRole("button", { name: "Delete account once" }));

    expect(await screen.findByText("Deletion was not applied")).toBeInTheDocument();
    expect(screen.getByText("c-2")).toBeInTheDocument();
    expect(onDeleted).not.toHaveBeenCalled();
    expect(executeGoogleWorkspaceUserDelete).toHaveBeenCalledTimes(1);
  });

  it("allows a confirmed retry after a failed execution with a fresh, empty confirmation", async () => {
    vi.mocked(executeGoogleWorkspaceUserDelete)
      .mockRejectedValueOnce(new ApiError("rejected", 400, "google_api_error"))
      .mockResolvedValueOnce({
        operation: "user_delete",
        target_google_id: target.id,
        primary_email: target.primary_email,
        outcome: "deleted",
        message: "Google accepted the deletion request."
      });
    const user = userEvent.setup();
    const { props } = renderDeletion();
    await prepare(user);
    await user.type(screen.getByLabelText(/Type “DELETE/), "DELETE casey@example.test");
    await user.click(screen.getByRole("button", { name: "Delete account once" }));
    expect(await screen.findByText("rejected")).toBeInTheDocument();
    expect(screen.queryByText("One no-retry deletion")).not.toBeInTheDocument();

    // Review a new deletion: reason and acknowledgement remain, the password is required again.
    await user.type(screen.getByLabelText("Your WGASuite password"), "local-auth-secret-marker");
    await user.click(screen.getByRole("button", { name: "Reauthenticate and review deletion" }));
    await screen.findByText("One no-retry deletion");
    const confirmation = screen.getByLabelText(/Type “DELETE/);
    expect(confirmation).toHaveValue("");
    expect(screen.getByRole("button", { name: "Delete account once" })).toBeDisabled();
    await user.type(confirmation, "DELETE casey@example.test");
    await user.click(screen.getByRole("button", { name: "Delete account once" }));

    await waitFor(() => expect(props.onDeleted).toHaveBeenCalledWith("Google accepted the deletion request."));
    expect(executeGoogleWorkspaceUserDelete).toHaveBeenCalledTimes(2);
    expect(previewGoogleWorkspaceUserDelete).toHaveBeenCalledTimes(2);
  });

  it("clears the typed confirmation when an expired preview is discarded", async () => {
    vi.mocked(previewGoogleWorkspaceUserDelete)
      .mockResolvedValueOnce({ ...preview, expires_at: "2000-01-01T00:00:00Z" })
      .mockResolvedValueOnce(preview);
    const user = userEvent.setup();
    renderDeletion();
    await prepare(user);
    await user.type(screen.getByLabelText(/Type “DELETE/), "DELETE casey@example.test");
    await user.click(screen.getByRole("button", { name: "Delete account once" }));
    expect(await screen.findByText(/protected preview expired/)).toBeInTheDocument();
    expect(executeGoogleWorkspaceUserDelete).not.toHaveBeenCalled();

    await user.type(screen.getByLabelText("Your WGASuite password"), "local-auth-secret-marker");
    await user.click(screen.getByRole("button", { name: "Reauthenticate and review deletion" }));
    await screen.findByText("One no-retry deletion");
    expect(screen.getByLabelText(/Type “DELETE/)).toHaveValue("");
  });

  it("names the restore role requirements accurately", () => {
    renderDeletion();
    expect(
      screen.getByText(/requires the WGASuite platform administrator role\s+and a Google super administrator/)
    ).toBeInTheDocument();
    expect(screen.queryByText(/super-administrator workflow/)).not.toBeInTheDocument();
  });

  it("shows a safe message when the state changed", async () => {
    vi.mocked(executeGoogleWorkspaceUserDelete).mockRejectedValue(
      new ApiError("changed", 409, "google_user_delete_state_changed")
    );
    const user = userEvent.setup();
    renderDeletion();
    await prepare(user);
    await user.type(screen.getByLabelText(/Type “DELETE/), "DELETE casey@example.test");
    await user.click(screen.getByRole("button", { name: "Delete account once" }));
    expect(await screen.findByText(/approval changed/)).toBeInTheDocument();
    expect(reconcileGoogleWorkspaceUserDelete).not.toHaveBeenCalled();
  });

  it("protects administrators and hides the action without mutation access", () => {
    const { rerender } = renderDeletion({ user: { ...target, is_delegated_admin: true } });
    expect(screen.getByRole("button", { name: "Delete user" })).toBeDisabled();
    expect(screen.getByText(/Administrator accounts are protected/)).toBeInTheDocument();
    rerender(<UserDeletion organizationId="organization-1" user={target} canMutate={false} onDeleted={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Delete user" })).not.toBeInTheDocument();
  });

  it("discards an in-flight preview after a tenant switch", async () => {
    let resolvePreview!: (value: GoogleWorkspaceUserDeletePreview) => void;
    vi.mocked(previewGoogleWorkspaceUserDelete).mockImplementation(
      () => new Promise((resolve) => { resolvePreview = resolve; })
    );
    const user = userEvent.setup();
    const { rerender, props } = renderDeletion();
    await user.click(screen.getByRole("button", { name: "Delete user" }));
    await user.selectOptions(screen.getByLabelText("Approved reason"), "offboarding");
    await user.click(screen.getByRole("checkbox", { name: /required data was transferred/ }));
    await user.type(screen.getByLabelText("Your WGASuite password"), "local-auth-secret-marker");
    await user.click(screen.getByRole("button", { name: "Reauthenticate and review deletion" }));
    await waitFor(() => expect(previewGoogleWorkspaceUserDelete).toHaveBeenCalled());
    rerender(<UserDeletion {...props} organizationId="organization-2" />);
    resolvePreview(preview);
    await waitFor(() => expect(screen.queryByText("One no-retry deletion")).not.toBeInTheDocument());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
