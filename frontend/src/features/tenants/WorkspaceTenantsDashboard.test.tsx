import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../../api/client";
import type { WorkspaceOnboardingManifest, WorkspaceTenant } from "../../types";
import { WorkspaceTenantsDashboard } from "./WorkspaceTenantsDashboard";

vi.mock("../../api/client", () => ({
  getWorkspaceOnboardingManifest: vi.fn(),
  listWorkspaceTenants: vi.fn(),
  verifyWorkspaceTenantCapability: vi.fn()
}));

const manifest: WorkspaceOnboardingManifest = {
  capabilities: [
    {
      id: "directory.users.read",
      module_name: "Users",
      required_apis: ["Admin SDK API"],
      read_scopes: ["https://www.googleapis.com/auth/admin.directory.user.readonly"],
      write_scopes: ["https://www.googleapis.com/auth/admin.directory.user"],
      required_for_activation: true,
      verification_supported: true,
      verification_method: "Read the delegated administrator.",
      verification_api_method: "admin.directory_v1.users.get",
      probe_contract_version: "users-read-v1",
      required_admin_privileges: ["Users: Read"],
      verification_evidence: "The delegated administrator was read successfully.",
      verification_limitations: "Does not prove write access.",
      max_google_requests: 1,
      documentation_url: "https://developers.google.com/workspace/admin/directory/reference/rest/v1/users/get"
    },
    {
      id: "gmail.delegation.read",
      module_name: "Gmail delegations",
      required_apis: ["Gmail API"],
      read_scopes: ["https://www.googleapis.com/auth/gmail.settings.sharing"],
      write_scopes: [],
      required_for_activation: false,
      verification_supported: false,
      verification_method: null,
      verification_api_method: null,
      probe_contract_version: null,
      required_admin_privileges: [],
      verification_evidence: "No generic probe is performed.",
      verification_limitations: "An explicit mailbox owner is required.",
      max_google_requests: 0,
      documentation_url: "https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.settings.delegates/list"
    }
  ],
  required_read_scopes: ["https://www.googleapis.com/auth/admin.directory.user.readonly"],
  optional_write_scopes: ["https://www.googleapis.com/auth/admin.directory.user"],
  google_cloud_console_url: "https://console.cloud.google.com/iam-admin/serviceaccounts",
  domain_wide_delegation_url: "https://admin.google.com/ac/owl/domainwidedelegation",
  documentation_url: "https://developers.google.com/workspace/guides/create-credentials"
};

const verifiedTenant: WorkspaceTenant = {
  id: "tenant-1",
  display_name: "Primary Workspace",
  customer_id: "customer-1",
  customer_name: "Northstar",
  customer_status: "active",
  organization_id: "organization-1",
  organization_name: "Northstar Workspace",
  lifecycle_state: "active",
  connection_health: "healthy",
  identity_verification_status: "verified",
  configured_domain: "northstar.example",
  verified_primary_domain: null,
  google_customer_id: "C-safe",
  service_account_client_id: "1234567890",
  delegated_administrator_configured: true,
  credential_ownership: "managed",
  last_successful_verification_at: "2026-11-29T09:30:00Z",
  last_failed_verification_at: null,
  last_error_code: null,
  connection_config_revision: 3,
  lifecycle_revision: 1,
  cleanup_status: "not_required",
  open_candidate_count: 0,
  pending_activity: [],
  capabilities: [],
  available_actions: ["view_connection", "test_connection", "run_diagnostics"]
};

const unverifiedTenant: WorkspaceTenant = {
  ...verifiedTenant,
  id: "tenant-2",
  display_name: "Legacy Workspace",
  customer_id: "customer-2",
  customer_name: "Tailspin",
  organization_id: "organization-2",
  organization_name: "Tailspin Workspace",
  lifecycle_state: "draft",
  connection_health: "stale",
  identity_verification_status: "legacy_unverified",
  google_customer_id: null,
  last_successful_verification_at: null,
  available_actions: ["view_connection"]
};

describe("WorkspaceTenantsDashboard", () => {
  beforeEach(() => {
    vi.mocked(api.getWorkspaceOnboardingManifest).mockResolvedValue(manifest);
    vi.mocked(api.listWorkspaceTenants).mockResolvedValue([
      verifiedTenant,
      unverifiedTenant
    ]);
  });

  it("renders authoritative lifecycle summaries and filters local rows", async () => {
    const user = userEvent.setup();
    render(
      <WorkspaceTenantsDashboard
        onStartOnboarding={vi.fn()}
        onOpenConnection={vi.fn()}
        onTestConnection={vi.fn()}
        onTenantAvailabilityChanged={vi.fn()}
      />
    );

    expect(await screen.findByRole("table", { name: "Workspace tenants" })).toBeVisible();
    expect(screen.getByLabelText("Workspace tenant summary")).toHaveTextContent("Healthy1");
    expect(screen.getByLabelText("Workspace tenant summary")).toHaveTextContent(
      "Unverified identity1"
    );

    await user.type(screen.getByRole("searchbox", { name: "Search Workspace tenants" }), "legacy");
    expect(screen.getByText("Legacy Workspace")).toBeVisible();
    expect(screen.queryByText("Primary Workspace")).not.toBeInTheDocument();
  });

  it("shows sanitized details and exposes only server-authorized actions", async () => {
    const user = userEvent.setup();
    const openConnection = vi.fn();
    render(
      <WorkspaceTenantsDashboard
        onStartOnboarding={vi.fn()}
        onOpenConnection={openConnection}
        onTestConnection={vi.fn()}
        onTenantAvailabilityChanged={vi.fn()}
      />
    );

    await user.click(
      await screen.findByRole("button", { name: /^View details for Legacy Workspace/ })
    );
    const detail = screen.getByLabelText("Legacy Workspace details");
    expect(detail).toHaveTextContent("Restricted or unavailable");
    expect(detail).toHaveTextContent("Not tested");
    expect(detail).toHaveTextContent("Unsupported");
    expect(screen.queryByRole("button", { name: "Test connection" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "View connection" }));
    expect(openConnection).toHaveBeenCalledWith(unverifiedTenant);
  });

  it("runs one requested connection test and refreshes the local inventory", async () => {
    const user = userEvent.setup();
    const testConnection = vi.fn().mockResolvedValue(undefined);
    render(
      <WorkspaceTenantsDashboard
        onStartOnboarding={vi.fn()}
        onOpenConnection={vi.fn()}
        onTestConnection={testConnection}
        onTenantAvailabilityChanged={vi.fn()}
      />
    );

    await user.click(
      await screen.findByRole("button", { name: /^View details for Primary Workspace/ })
    );
    await user.click(screen.getByRole("button", { name: "Test connection" }));

    await waitFor(() => expect(testConnection).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(api.listWorkspaceTenants).toHaveBeenCalledTimes(2));
  });

  it("aborts its request when the tenant context remounts", () => {
    let capturedSignal: AbortSignal | undefined;
    vi.mocked(api.listWorkspaceTenants).mockImplementation((signal) => {
      capturedSignal = signal;
      return new Promise(() => undefined);
    });
    const { unmount } = render(
      <WorkspaceTenantsDashboard
        onStartOnboarding={vi.fn()}
        onOpenConnection={vi.fn()}
        onTestConnection={vi.fn()}
        onTenantAvailabilityChanged={vi.fn()}
      />
    );

    unmount();
    expect(capturedSignal?.aborted).toBe(true);
  });

  it("runs only the selected supported capability and refreshes evidence", async () => {
    const user = userEvent.setup();
    vi.mocked(api.verifyWorkspaceTenantCapability).mockResolvedValue({
      capability_key: "directory.users.read",
      status: "verified",
      checked_at: "2026-12-01T10:00:00Z",
      expires_at: null,
      current_revision: true,
      last_successful_at: "2026-12-01T10:00:00Z",
      last_failed_at: null,
      error_code: null,
      error_category: null,
      result_message: "Verified.",
      probe_contract_version: "users-read-v1",
      api_method: "admin.directory_v1.users.get",
      required_scope: manifest.capabilities[0].read_scopes[0],
      request_count: 1,
      in_progress: false,
      remediation_steps: []
    });
    render(
      <WorkspaceTenantsDashboard
        onStartOnboarding={vi.fn()}
        onOpenConnection={vi.fn()}
        onTestConnection={vi.fn()}
        onTenantAvailabilityChanged={vi.fn()}
      />
    );

    await user.click(await screen.findByRole("button", { name: /^View details for Primary Workspace/ }));
    expect(screen.getAllByRole("button", { name: "Run check" })).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Run check" }));

    await waitFor(() => expect(api.verifyWorkspaceTenantCapability).toHaveBeenCalledWith(
      "tenant-1",
      "directory.users.read",
      3,
      expect.any(AbortSignal)
    ));
  });
});
