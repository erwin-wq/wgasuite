import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type {
  ConnectorConfig,
  GoogleWorkspaceDeletedUser,
  GoogleWorkspaceDeletedUserInventory
} from "../../types";
import { DeletedUserInventory } from "./DeletedUserInventory";

const api = vi.hoisted(() => ({
  listGoogleWorkspaceDeletedUsers: vi.fn()
}));

vi.mock("../../api/client", async () => {
  const actual = await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return { ...actual, ...api };
});

const connectedConfig: ConnectorConfig = {
  id: "connector-1",
  organization_id: "organization-1",
  connector_type: "google_workspace",
  auth_method: "service_account_domain_wide_delegation",
  status: "connected",
  display_name: "Google Workspace",
  primary_domain: "primary.example",
  admin_subject_email: "admin@primary.example",
  credential_provider: "managed_file",
  credentials_configured: true,
  service_account_email: "synthetic@project.iam.gserviceaccount.com",
  service_account_client_id: "123456789012345678901",
  notes: null,
  created_at: "2026-10-10T08:00:00Z",
  updated_at: "2026-10-10T08:00:00Z",
  last_tested_at: "2026-10-10T08:01:00Z",
  last_error_code: null,
  last_error: null
};

const deletedUser: GoogleWorkspaceDeletedUser = {
  id: "deleted-1",
  primary_email: "former@primary.example",
  full_name: "Former Employee",
  org_unit_path: "/Sales",
  deletion_time: "2026-12-10T09:00:00Z",
  restore_window_ends_at: "2026-12-30T09:00:00Z",
  within_estimated_restore_window: true,
  was_super_admin: false,
  was_delegated_admin: false
};

const inventory: GoogleWorkspaceDeletedUserInventory = {
  users: [deletedUser, { ...deletedUser, id: "deleted-2", primary_email: "older@primary.example", within_estimated_restore_window: false }],
  next_page_token: "next-page",
  restore_window_notice: "Google documents a 20-day window. This is an estimate.",
  read_only: true
};

describe("DeletedUserInventory", () => {
  beforeEach(() => {
    api.listGoogleWorkspaceDeletedUsers.mockReset();
  });

  it("loads one read-only page and shows the estimated restore window", async () => {
    api.listGoogleWorkspaceDeletedUsers.mockResolvedValue(inventory);
    render(
      <DeletedUserInventory
        organizationId="organization-1"
        organizationName="Primary"
        connectorConfig={connectedConfig}
        canSearch
      />
    );

    expect(await screen.findByText("former@primary.example")).toBeInTheDocument();
    expect(api.listGoogleWorkspaceDeletedUsers).toHaveBeenCalledWith(
      "organization-1",
      { page_size: 50, page_token: null },
      expect.any(AbortSignal)
    );
    expect(screen.getByText("Within estimated window")).toBeInTheDocument();
    expect(screen.getByText("Estimated window passed")).toBeInTheDocument();
    expect(screen.getByText(/This is an estimate/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /restore/i })).not.toBeInTheDocument();
  });

  it("pages with the returned token", async () => {
    api.listGoogleWorkspaceDeletedUsers.mockResolvedValue(inventory);
    render(
      <DeletedUserInventory
        organizationId="organization-1"
        organizationName="Primary"
        connectorConfig={connectedConfig}
        canSearch
      />
    );
    await screen.findByText("former@primary.example");
    await userEvent.click(screen.getByRole("button", { name: /next/i }));
    await waitFor(() =>
      expect(api.listGoogleWorkspaceDeletedUsers).toHaveBeenLastCalledWith(
        "organization-1",
        { page_size: 50, page_token: "next-page" },
        expect.any(AbortSignal)
      )
    );
  });

  it("does not request data without access or a connected tenant", () => {
    const { rerender } = render(
      <DeletedUserInventory
        organizationId="organization-1"
        organizationName="Primary"
        connectorConfig={connectedConfig}
        canSearch={false}
      />
    );
    expect(screen.getByText("Customer administrator access is required.")).toBeInTheDocument();
    rerender(
      <DeletedUserInventory
        organizationId="organization-1"
        organizationName="Primary"
        connectorConfig={{ ...connectedConfig, status: "configured" }}
        canSearch
      />
    );
    expect(api.listGoogleWorkspaceDeletedUsers).not.toHaveBeenCalled();
  });

  it("shows a safe error message", async () => {
    api.listGoogleWorkspaceDeletedUsers.mockRejectedValue(
      new ApiError("upstream", 503, "google_service_unavailable")
    );
    render(
      <DeletedUserInventory
        organizationId="organization-1"
        organizationName="Primary"
        connectorConfig={connectedConfig}
        canSearch
      />
    );
    expect(
      await screen.findByText("Google Directory is temporarily unavailable. Try again shortly.")
    ).toBeInTheDocument();
  });

  it("discards stale results after a tenant switch", async () => {
    let resolveFirst!: (value: GoogleWorkspaceDeletedUserInventory) => void;
    api.listGoogleWorkspaceDeletedUsers
      .mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve; }))
      .mockResolvedValueOnce({ ...inventory, users: [{ ...deletedUser, id: "other", primary_email: "other@second.example" }], next_page_token: null });
    const { rerender } = render(
      <DeletedUserInventory
        organizationId="organization-1"
        organizationName="Primary"
        connectorConfig={connectedConfig}
        canSearch
      />
    );
    rerender(
      <DeletedUserInventory
        organizationId="organization-2"
        organizationName="Second"
        connectorConfig={connectedConfig}
        canSearch
      />
    );
    expect(await screen.findByText("other@second.example")).toBeInTheDocument();
    resolveFirst(inventory);
    await waitFor(() => expect(screen.queryByText("former@primary.example")).not.toBeInTheDocument());
  });

  it("shows a row action's completion notice and reloads the current page", async () => {
    api.listGoogleWorkspaceDeletedUsers.mockResolvedValue(inventory);
    const user = userEvent.setup();
    render(
      <DeletedUserInventory
        organizationId="organization-1"
        organizationName="Primary"
        connectorConfig={connectedConfig}
        canSearch
        renderRowAction={(row, actions) => (
          <button type="button" onClick={() => actions.completed(`Accepted for ${row.primary_email}`)}>
            Act on {row.primary_email}
          </button>
        )}
      />
    );

    await user.click(await screen.findByRole("button", { name: "Act on former@primary.example" }));

    expect(await screen.findByText("Accepted for former@primary.example")).toBeInTheDocument();
    await waitFor(() => expect(api.listGoogleWorkspaceDeletedUsers).toHaveBeenCalledTimes(2));
  });

  it("explains when the current role cannot use row actions", async () => {
    api.listGoogleWorkspaceDeletedUsers.mockResolvedValue(inventory);
    render(
      <DeletedUserInventory
        organizationId="organization-1"
        organizationName="Primary"
        connectorConfig={connectedConfig}
        canSearch
        actionRestriction="Restoring a deleted user requires the WGASuite platform administrator role."
      />
    );
    expect(await screen.findByText(/requires the WGASuite platform administrator role/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Restore/ })).not.toBeInTheDocument();
  });
});
