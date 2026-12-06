import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../../api/client";
import type {
  Customer,
  Organization,
  User,
  WorkspaceOnboardingDraft,
  WorkspaceOnboardingManifest
} from "../../types";
import { WorkspaceTenantOnboarding } from "./WorkspaceTenantOnboarding";

vi.mock("../../api/client", () => ({
  activateWorkspaceOnboardingDraft: vi.fn(),
  cancelWorkspaceOnboardingDraft: vi.fn(),
  createWorkspaceOnboardingDraft: vi.fn(),
  getWorkspaceOnboardingManifest: vi.fn(),
  importWorkspaceOnboardingCredential: vi.fn(),
  listWorkspaceOnboardingDrafts: vi.fn(),
  selectWorkspaceOnboardingExternalCredential: vi.fn(),
  updateWorkspaceOnboardingDraft: vi.fn(),
  verifyWorkspaceOnboardingDraft: vi.fn()
}));

const user: User = {
  id: "user-1",
  email: "operator@example.invalid",
  full_name: "Platform operator",
  role: "platform_admin",
  is_active: true,
  created_at: "2026-11-30T09:00:00Z",
  customer_memberships: []
};
const customers: Customer[] = [
  {
    id: "customer-1",
    name: "Example customer",
    slug: "example-customer",
    contact_name: null,
    contact_email: null,
    status: "active",
    notes: null,
    created_at: "2026-11-30T09:00:00Z",
    updated_at: "2026-11-30T09:00:00Z"
  }
];
const organizations: Organization[] = [
  {
    id: "organization-1",
    customer_id: "customer-1",
    name: "Example organization",
    description: null,
    created_at: "2026-11-30T09:00:00Z",
    updated_at: "2026-11-30T09:00:00Z"
  }
];
const manifest: WorkspaceOnboardingManifest = {
  capabilities: [],
  required_read_scopes: ["https://www.googleapis.com/auth/admin.directory.user.readonly"],
  optional_write_scopes: ["https://www.googleapis.com/auth/admin.directory.user"],
  google_cloud_console_url: "https://console.cloud.google.com/iam-admin/serviceaccounts",
  domain_wide_delegation_url: "https://admin.google.com/ac/owl/domainwidedelegation",
  documentation_url: "https://developers.google.com/workspace/guides/create-credentials"
};
const draft: WorkspaceOnboardingDraft = {
  id: "draft-1",
  status: "draft",
  setup_path: "guided",
  revision: 3,
  customer_id: "customer-1",
  customer_name: "Example customer",
  organization_id: "organization-1",
  organization_name: "Example organization",
  display_name: "Google Workspace",
  primary_domain: "example.invalid",
  admin_subject_email: "admin@example.invalid",
  credential_provider: "managed_file",
  credentials_configured: true,
  service_account_email: "service@example.iam.gserviceaccount.com",
  service_account_client_id: "123456789012345678901",
  dwd_acknowledged: false,
  optional_scope_ids: [],
  verification_status: "not_verified",
  verified_google_customer_id: null,
  reregistration_required: false,
  identity_reservation_revision: null,
  verified_at: null,
  expires_at: null,
  activated_connector_id: null,
  created_at: "2026-11-30T09:00:00Z",
  updated_at: "2026-11-30T09:10:00Z"
};

describe("WorkspaceTenantOnboarding", () => {
  beforeEach(() => {
    vi.mocked(api.getWorkspaceOnboardingManifest).mockResolvedValue(manifest);
    vi.mocked(api.listWorkspaceOnboardingDrafts).mockResolvedValue([]);
  });

  it("creates the guided path inside an authorized existing customer", async () => {
    const browser = userEvent.setup();
    vi.mocked(api.createWorkspaceOnboardingDraft).mockResolvedValue(draft);
    render(
      <WorkspaceTenantOnboarding
        currentUser={user}
        customers={customers}
        organizations={organizations}
        onComplete={vi.fn()}
        onExit={vi.fn()}
      />
    );

    await browser.click(screen.getByText("Guided setup"));
    await browser.selectOptions(screen.getByLabelText("Customer"), "customer-1");
    await browser.selectOptions(screen.getByLabelText("Organization"), "organization-1");
    await browser.click(screen.getByRole("button", { name: /Continue/ }));

    await waitFor(() =>
      expect(api.createWorkspaceOnboardingDraft).toHaveBeenCalledWith({
        setup_path: "guided",
        customer_id: "customer-1",
        organization_id: "organization-1"
      })
    );
    expect(screen.getByText("Google Cloud and credentials")).toBeVisible();
    expect(screen.getByText("Enable the Admin SDK API. Enable Gmail API only if Gmail delegation is required.")).toBeVisible();
  });

  it("resumes an owner draft and presents truthful scope guidance", async () => {
    const browser = userEvent.setup();
    vi.mocked(api.listWorkspaceOnboardingDrafts).mockResolvedValue([draft]);
    render(
      <WorkspaceTenantOnboarding
        currentUser={user}
        customers={customers}
        organizations={organizations}
        onComplete={vi.fn()}
        onExit={vi.fn()}
      />
    );

    await browser.click(await screen.findByRole("button", { name: /Example organization/ }));

    expect(screen.getByText("Authorize Domain-Wide Delegation")).toBeVisible();
    expect(screen.getByText(manifest.required_read_scopes[0])).toBeVisible();
    expect(screen.getByText(manifest.optional_write_scopes[0])).toBeVisible();
    expect(screen.getByText(/Acknowledgment does not prove access/)).toBeVisible();
    expect(screen.getByRole("button", { name: /Continue to verification/ })).toBeDisabled();
  });

  it("cancels a resumed draft explicitly and returns to the first step", async () => {
    const browser = userEvent.setup();
    vi.mocked(api.listWorkspaceOnboardingDrafts).mockResolvedValue([draft]);
    vi.mocked(api.cancelWorkspaceOnboardingDraft).mockResolvedValue({
      ...draft,
      status: "cancelled",
      revision: 4
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    render(
      <WorkspaceTenantOnboarding
        currentUser={user}
        customers={customers}
        organizations={organizations}
        onComplete={vi.fn()}
        onExit={vi.fn()}
      />
    );

    await browser.click(await screen.findByRole("button", { name: /Example organization/ }));
    await browser.click(screen.getByRole("button", { name: "Cancel setup" }));

    await waitFor(() => expect(api.cancelWorkspaceOnboardingDraft).toHaveBeenCalledWith(draft));
    expect(screen.getByText("Workspace information")).toBeVisible();
    expect(screen.getByText("Onboarding draft cancelled.")).toBeVisible();
  });

  it("requires exact typed authorization for a reserved identity", async () => {
    const browser = userEvent.setup();
    const reserved = {
      ...draft,
      dwd_acknowledged: true,
      verification_status: "verified" as const,
      verified_google_customer_id: "C-reserved-tenant",
      verified_at: "2026-11-30T09:15:00Z",
      reregistration_required: true,
      identity_reservation_revision: 4
    };
    vi.mocked(api.listWorkspaceOnboardingDrafts).mockResolvedValue([reserved]);
    vi.mocked(api.verifyWorkspaceOnboardingDraft).mockResolvedValue({
      draft: reserved,
      message: "Verified",
      verified_capability_ids: ["directory.users.read"]
    });
    vi.mocked(api.activateWorkspaceOnboardingDraft).mockResolvedValue({
      draft: { ...reserved, status: "activated" },
      connector_id: "connector-2",
      organization_id: "organization-1",
      customer_id: "customer-1",
      lifecycle_state: "active",
      connection_health: "healthy"
    });
    render(
      <WorkspaceTenantOnboarding
        currentUser={user}
        customers={customers}
        organizations={organizations}
        onComplete={vi.fn()}
        onExit={vi.fn()}
      />
    );

    await browser.click(await screen.findByRole("button", { name: /Example organization/ }));
    await browser.click(screen.getByRole("button", { name: /Verify read-only access/ }));
    const activate = await screen.findByRole("button", { name: /Activate tenant/ });
    expect(activate).toBeDisabled();
    await browser.type(
      screen.getByLabelText("Re-registration confirmation"),
      "REREGISTER C-reserved-tenant"
    );
    await browser.click(activate);

    await waitFor(() =>
      expect(api.activateWorkspaceOnboardingDraft).toHaveBeenCalledWith(
        reserved,
        "REREGISTER C-reserved-tenant"
      )
    );
  });
});
