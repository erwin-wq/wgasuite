import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  executeGoogleWorkspaceUserCreation,
  listGoogleWorkspaceDomains,
  listGoogleWorkspaceOrganizationalUnits,
  previewGoogleWorkspaceUserCreation,
  reconcileGoogleWorkspaceUserCreation
} from "../../api/client";
import type { ConnectorConfig } from "../../types";
import { DIRECTORY_USER_WRITE_SCOPE } from "./scopes";
import { UserCreation } from "./UserCreation";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return {
    ...actual,
    executeGoogleWorkspaceUserCreation: vi.fn(),
    listGoogleWorkspaceDomains: vi.fn(),
    listGoogleWorkspaceOrganizationalUnits: vi.fn(),
    previewGoogleWorkspaceUserCreation: vi.fn(),
    reconcileGoogleWorkspaceUserCreation: vi.fn()
  };
});

const connector = {
  id: "connector-1",
  organization_id: "organization-1",
  connector_type: "google_workspace",
  auth_method: "service_account_domain_wide_delegation",
  status: "connected",
  display_name: "Workspace",
  primary_domain: "example.test",
  admin_subject_email: "admin@example.test",
  credential_provider: "managed_file",
  credentials_configured: true,
  service_account_email: null,
  service_account_client_id: null,
  notes: null,
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  last_tested_at: "2026-12-01T00:00:00Z",
  last_error_code: null,
  last_error: null
} satisfies ConnectorConfig;

const preview = {
  primary_email: "casey@example.test",
  given_name: "Casey",
  family_name: "Example",
  domain_name: "example.test",
  org_unit_id: "id:root",
  org_unit_path: "/",
  change_password_at_next_login: true as const,
  domain_verified: true,
  collision_check: "no_directory_user_found" as const,
  confirmation_token: "confirmation-token-kept-only-in-memory-123456",
  expires_at: "2099-12-12T12:05:00Z",
  effect: "Tenant policy may assign licenses or billing."
};

describe("UserCreation", () => {
  const onCreated = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(listGoogleWorkspaceDomains).mockResolvedValue({
      domains: [
        { name: "example.test", kind: "primary", verified: true, creation_time: null },
        { name: "unverified.test", kind: "secondary", verified: false, creation_time: null }
      ],
      aliases: [{ name: "alias.test", parent_domain: "example.test", kind: "alias", verified: true, creation_time: null }],
      domain_count: 2,
      alias_count: 1,
      read_only: true
    });
    vi.mocked(listGoogleWorkspaceOrganizationalUnits).mockResolvedValue({
      roots: [{
        id: "id:root",
        name: "Root",
        description: null,
        path: "/",
        parent_id: null,
        parent_path: null,
        read_only: true,
        user_move_protected: false,
        children: [{
          id: "id:guests",
          name: "Workspace Guests",
          description: null,
          path: "/Workspace Guests",
          parent_id: "id:root",
          parent_path: "/",
          read_only: true,
          user_move_protected: true,
          children: []
        }]
      }],
      total: 2
    });
    vi.mocked(previewGoogleWorkspaceUserCreation).mockResolvedValue(preview);
    vi.mocked(executeGoogleWorkspaceUserCreation).mockResolvedValue({
      google_user_id: "google-user-1",
      primary_email: "casey@example.test",
      full_name: "Casey Example",
      org_unit_path: "/",
      change_password_at_next_login: true,
      outcome: "created",
      message: "casey@example.test was created and independently verified."
    });
  });

  it("is hidden from actors who cannot administer the tenant", () => {
    render(<UserCreation organizationId="organization-1" connectorConfig={connector} canCreate={false} onCreated={onCreated} />);
    expect(screen.queryByRole("button", { name: "Create user" })).not.toBeInTheDocument();
  });

  it("loads tenant-bound choices, previews without a password, and submits exactly once", async () => {
    const user = userEvent.setup();
    render(<UserCreation organizationId="organization-1" connectorConfig={connector} canCreate onCreated={onCreated} />);

    await user.click(screen.getByRole("button", { name: "Create user" }));
    await screen.findByLabelText("Given name");
    expect(screen.getByLabelText("Verified domain")).toHaveTextContent("example.test");
    expect(screen.getByLabelText("Verified domain")).not.toHaveTextContent("alias.test");
    expect(screen.getByLabelText("Organizational Unit")).not.toHaveTextContent("Workspace Guests");
    const generatedPassword = (screen.getByLabelText("One-time initial password") as HTMLInputElement).value;
    expect(generatedPassword).toHaveLength(24);

    await user.type(screen.getByLabelText("Given name"), "Casey");
    await user.type(screen.getByLabelText("Family name"), "Example");
    await user.type(screen.getByLabelText("Username"), "casey");
    await user.click(screen.getByRole("button", { name: "Review creation" }));

    expect(previewGoogleWorkspaceUserCreation).toHaveBeenCalledWith(
      "organization-1",
      expect.objectContaining({
        primary_email: "casey@example.test",
        change_password_at_next_login: true
      })
    );
    expect(JSON.stringify(vi.mocked(previewGoogleWorkspaceUserCreation).mock.calls)).not.toContain(generatedPassword);
    await user.click(screen.getByRole("button", { name: "Confirm and create once" }));

    await waitFor(() => expect(executeGoogleWorkspaceUserCreation).toHaveBeenCalledTimes(1));
    expect(executeGoogleWorkspaceUserCreation).toHaveBeenCalledWith(
      "organization-1",
      preview.confirmation_token,
      generatedPassword
    );
    expect(onCreated).toHaveBeenCalledWith("casey@example.test");
    expect(screen.queryByLabelText("One-time initial password")).not.toBeInTheDocument();
  });

  it("uses read-only reconciliation after an ambiguous response and never retries creation", async () => {
    vi.mocked(executeGoogleWorkspaceUserCreation).mockRejectedValue(
      new ApiError("Timed out", 504, "google_timeout", { reconciliationAvailable: true })
    );
    vi.mocked(reconcileGoogleWorkspaceUserCreation).mockResolvedValue({
      status: "not_observed",
      primary_email: "casey@example.test",
      observed_google_user_id: null,
      attempts: 4,
      correlation_id: "operation-1",
      message: "No account was observed; the outcome remains unknown. Do not retry."
    });
    const user = userEvent.setup();
    render(<UserCreation organizationId="organization-1" connectorConfig={connector} canCreate onCreated={onCreated} />);
    await user.click(screen.getByRole("button", { name: "Create user" }));
    await screen.findByLabelText("Given name");
    await user.type(screen.getByLabelText("Given name"), "Casey");
    await user.type(screen.getByLabelText("Family name"), "Example");
    await user.type(screen.getByLabelText("Username"), "casey");
    await user.click(screen.getByRole("button", { name: "Review creation" }));
    await user.click(screen.getByRole("button", { name: "Confirm and create once" }));

    expect(await screen.findByText(/outcome remains unknown/i)).toBeVisible();
    expect(executeGoogleWorkspaceUserCreation).toHaveBeenCalledTimes(1);
    expect(reconcileGoogleWorkspaceUserCreation).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Confirm and create once" })).toBeDisabled();
  });

  it("clears the generated secret and closes when the tenant changes", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<UserCreation organizationId="organization-1" connectorConfig={connector} canCreate onCreated={onCreated} />);
    await user.click(screen.getByRole("button", { name: "Create user" }));
    await screen.findByLabelText("One-time initial password");

    rerender(<UserCreation organizationId="organization-2" connectorConfig={{ ...connector, organization_id: "organization-2" }} canCreate onCreated={onCreated} />);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(executeGoogleWorkspaceUserCreation).not.toHaveBeenCalled();
  });

  it("shows sanitized permission guidance and never submits a write", async () => {
    vi.mocked(previewGoogleWorkspaceUserCreation).mockRejectedValue(
      new ApiError("private upstream detail", 403, "delegation_rejected")
    );
    const user = userEvent.setup();
    render(<UserCreation organizationId="organization-1" connectorConfig={connector} canCreate onCreated={onCreated} />);
    await user.click(screen.getByRole("button", { name: "Create user" }));
    await screen.findByLabelText("Given name");
    await user.type(screen.getByLabelText("Given name"), "Casey");
    await user.type(screen.getByLabelText("Family name"), "Example");
    await user.type(screen.getByLabelText("Username"), "casey");
    await user.click(screen.getByRole("button", { name: "Review creation" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(DIRECTORY_USER_WRITE_SCOPE);
    expect(alert).not.toHaveTextContent("private upstream detail");
    expect(executeGoogleWorkspaceUserCreation).not.toHaveBeenCalled();
  });
});
