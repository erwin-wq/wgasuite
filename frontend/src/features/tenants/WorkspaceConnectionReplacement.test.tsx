import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../../api/client";
import type {
  WorkspaceConnectionCandidate,
  WorkspaceOnboardingManifest,
  WorkspaceTenant
} from "../../types";
import { WorkspaceConnectionReplacement } from "./WorkspaceConnectionReplacement";

vi.mock("../../api/client", () => ({
  cancelWorkspaceConnectionCandidate: vi.fn(),
  createWorkspaceConnectionCandidate: vi.fn(),
  importWorkspaceConnectionCandidateCredential: vi.fn(),
  listWorkspaceConnectionCandidates: vi.fn(),
  promoteWorkspaceConnectionCandidate: vi.fn(),
  retryWorkspaceConnectionCandidateCleanup: vi.fn(),
  selectWorkspaceConnectionCandidateExternalCredential: vi.fn(),
  updateWorkspaceConnectionCandidate: vi.fn(),
  verifyWorkspaceConnectionCandidateCapability: vi.fn(),
  verifyWorkspaceConnectionCandidateIdentity: vi.fn()
}));

const tenant: WorkspaceTenant = {
  id: "tenant-1",
  display_name: "Workspace",
  customer_id: "customer-1",
  customer_name: "Customer",
  customer_status: "active",
  organization_id: "organization-1",
  organization_name: "Organization",
  lifecycle_state: "active",
  connection_health: "healthy",
  identity_verification_status: "verified",
  configured_domain: null,
  verified_primary_domain: null,
  google_customer_id: "C-safe",
  service_account_client_id: "1234567890",
  delegated_administrator_configured: true,
  credential_ownership: "managed",
  last_successful_verification_at: "2026-12-01T10:00:00Z",
  last_failed_verification_at: null,
  last_error_code: null,
  connection_config_revision: 4,
  lifecycle_revision: 1,
  cleanup_status: "not_required",
  open_candidate_count: 0,
  pending_activity: [],
  capabilities: [
    {
      capability_key: "directory.users.read",
      status: "verified",
      checked_at: "2026-12-01T10:00:00Z",
      expires_at: null,
      current_revision: true,
      last_successful_at: "2026-12-01T10:00:00Z",
      last_failed_at: null,
      error_code: null,
      error_category: null,
      result_message: "Verified",
      probe_contract_version: "users-read-v1",
      api_method: "admin.directory_v1.users.get",
      required_scope: "scope",
      request_count: 1,
      in_progress: false,
      remediation_steps: []
    }
  ],
  available_actions: ["view_connection", "replace_connection"]
};

const manifest: WorkspaceOnboardingManifest = {
  capabilities: [
    {
      id: "directory.users.read",
      module_name: "Users",
      required_apis: ["Admin SDK API"],
      read_scopes: ["scope"],
      write_scopes: [],
      required_for_activation: true,
      verification_supported: true,
      verification_method: "Read one user",
      verification_api_method: "admin.directory_v1.users.get",
      probe_contract_version: "users-read-v1",
      required_admin_privileges: ["Users: Read"],
      verification_evidence: "Verified",
      verification_limitations: "Read only",
      max_google_requests: 1,
      documentation_url: "https://example.invalid"
    }
  ],
  required_read_scopes: ["scope"],
  optional_write_scopes: [],
  google_cloud_console_url: "https://example.invalid",
  domain_wide_delegation_url: "https://example.invalid",
  documentation_url: "https://example.invalid"
};

const draft: WorkspaceConnectionCandidate = {
  id: "candidate-1",
  connector_config_id: tenant.id,
  organization_id: tenant.organization_id,
  customer_id: tenant.customer_id,
  workflow: "credential_rotation",
  status: "draft",
  expected_active_revision: 4,
  revision: 1,
  credential_provider: "managed_file",
  credential_ownership: "managed",
  credentials_configured: true,
  service_account_email: "service@example.invalid",
  service_account_client_id: "1234567890",
  admin_subject_email: "admin@example.invalid",
  selected_capability_ids: ["directory.users.read"],
  identity_verification_status: "not_verified",
  verified_at: null,
  promoted_at: null,
  cancelled_at: null,
  promoted_active_revision: null,
  cleanup_status: null,
  evidence: [],
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z"
};

describe("WorkspaceConnectionReplacement", () => {
  beforeEach(() => {
    vi.mocked(api.listWorkspaceConnectionCandidates).mockResolvedValue([]);
    vi.mocked(api.createWorkspaceConnectionCandidate).mockResolvedValue(draft);
    vi.spyOn(window, "confirm").mockReturnValue(true);
  });

  it("creates an isolated candidate while explaining active continuity", async () => {
    const user = userEvent.setup();
    render(
      <WorkspaceConnectionReplacement
        tenant={tenant}
        manifest={manifest}
        onClose={vi.fn()}
        onChanged={vi.fn()}
      />
    );

    await user.click(screen.getByRole("button", { name: /Rotate credentials/ }));

    await waitFor(() =>
      expect(api.createWorkspaceConnectionCandidate).toHaveBeenCalledWith(
        tenant,
        "credential_rotation"
      )
    );
    expect(screen.getByText(/active connection remains unchanged/i)).toBeVisible();
    expect(screen.getByText(/isolated candidate for revision 4/i)).toBeVisible();
  });

  it("requires fresh identity and capability evidence before explicit promotion", async () => {
    const user = userEvent.setup();
    vi.mocked(api.listWorkspaceConnectionCandidates).mockResolvedValue([draft]);
    const verified: WorkspaceConnectionCandidate = {
      ...draft,
      status: "verified",
      identity_verification_status: "verified",
      verified_at: "2026-12-01T10:05:00Z",
      evidence: [
        {
          capability_key: "directory.users.read",
          status: "verified",
          current_revision: true,
          checked_at: "2026-12-01T10:05:00Z",
          error_code: null,
          result_message: "Verified",
          probe_contract_version: "users-read-v1",
          api_method: "admin.directory_v1.users.get",
          required_scope: "scope",
          request_count: 1
        }
      ]
    };
    vi.mocked(api.verifyWorkspaceConnectionCandidateIdentity).mockResolvedValue(verified);
    vi.mocked(api.promoteWorkspaceConnectionCandidate).mockResolvedValue({
      ...verified,
      status: "promoted",
      promoted_active_revision: 5,
      cleanup_status: "completed"
    });
    const onChanged = vi.fn().mockResolvedValue(undefined);
    render(
      <WorkspaceConnectionReplacement
        tenant={tenant}
        manifest={manifest}
        onClose={vi.fn()}
        onChanged={onChanged}
      />
    );

    expect(
      await screen.findByRole("button", { name: "Promote verified candidate" })
    ).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Verify tenant identity" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Promote verified candidate" })).toBeEnabled()
    );
    await user.click(screen.getByRole("button", { name: "Promote verified candidate" }));

    await waitFor(() => expect(api.promoteWorkspaceConnectionCandidate).toHaveBeenCalledOnce());
    expect(window.confirm).toHaveBeenCalledOnce();
    expect(onChanged).toHaveBeenCalledOnce();
  });
});
