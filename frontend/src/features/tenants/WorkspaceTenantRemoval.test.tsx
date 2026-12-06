import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../../api/client";
import type { WorkspaceTenant, WorkspaceTenantRemovalPlan } from "../../types";
import { WorkspaceTenantRemoval } from "./WorkspaceTenantRemoval";

vi.mock("../../api/client", () => ({
  approveWorkspaceTenantRemoval: vi.fn(),
  createWorkspaceTenantRemovalPlan: vi.fn(),
  executeWorkspaceTenantRemoval: vi.fn(),
  getActiveWorkspaceTenantRemovalPlan: vi.fn(),
  reauthenticateWorkspaceTenantRemoval: vi.fn()
}));

const tenant: WorkspaceTenant = {
  id: "tenant-1",
  display_name: "Fictional Workspace",
  customer_id: "customer-1",
  customer_name: "Fictional Customer",
  customer_status: "active",
  organization_id: "organization-1",
  organization_name: "Fictional Organization",
  lifecycle_state: "disconnected",
  connection_health: "stale",
  identity_verification_status: "verified",
  configured_domain: "example.invalid",
  verified_primary_domain: null,
  google_customer_id: "C-fictional",
  service_account_client_id: null,
  delegated_administrator_configured: true,
  credential_ownership: "unconfigured",
  last_successful_verification_at: null,
  last_failed_verification_at: null,
  last_error_code: null,
  connection_config_revision: 2,
  lifecycle_revision: 2,
  cleanup_status: "completed",
  open_candidate_count: 0,
  pending_activity: [],
  capabilities: [],
  available_actions: ["view_connection", "reconnect", "permanent_remove"]
};

const plan: WorkspaceTenantRemovalPlan = {
  plan_id: "plan-1",
  manifest_digest: "a".repeat(64),
  variant: "connector_and_organization",
  status: "planned",
  target: {
    organization_name: "Fictional Organization",
    typed_confirmation: "REMOVE Fictional Organization CONNECTOR AND ORGANIZATION"
  },
  remove: { connector_configs: 1, organizations: 1 },
  retain: { customers: 1, assessments: 2 },
  historical_ownership_changes: { assessments: 2 },
  credential_cleanup: { managed_cleanup_required: false },
  identity_reservation: { resulting_state: "reserved" },
  blockers: [],
  required_approvals: 1,
  approval_count: 0,
  created_at: "2026-12-05T10:00:00Z",
  expires_at: "2026-12-05T10:10:00Z"
};

describe("WorkspaceTenantRemoval", () => {
  beforeEach(() => vi.clearAllMocks());

  it("requires backup recovery evidence before generating a server plan", async () => {
    const user = userEvent.setup();
    vi.mocked(api.createWorkspaceTenantRemovalPlan).mockResolvedValue(plan);
    render(<WorkspaceTenantRemoval tenant={tenant} onRemoved={vi.fn()} />);

    await user.click(screen.getByRole("button", { name: /permanently remove local tenant/i }));
    const generate = screen.getByRole("button", { name: "Generate impact plan" });
    expect(generate).toBeDisabled();
    await user.selectOptions(screen.getByLabelText("Removal scope"), "connector_and_organization");
    await user.type(screen.getByLabelText("Verified backup set ID"), "isolated-backup");
    await user.type(screen.getByLabelText("Backup attestation SHA-256"), "a".repeat(64));
    await user.click(screen.getByLabelText("Database recovery was verified"));
    await user.click(screen.getByLabelText("Credential recovery was verified"));
    await user.click(generate);

    expect(await screen.findByText("Server-generated impact manifest")).toBeVisible();
    expect(screen.getByText("Retained history")).toBeVisible();
    expect(api.createWorkspaceTenantRemovalPlan).toHaveBeenCalledWith(
      tenant.id,
      "connector_and_organization",
      expect.objectContaining({
        database_recovery_verified: true,
        credential_recovery_verified: true
      })
    );
  });

  it("reauthenticates, approves exact scope and executes only after a second password entry", async () => {
    const user = userEvent.setup();
    vi.mocked(api.getActiveWorkspaceTenantRemovalPlan).mockResolvedValue(plan);
    vi.mocked(api.reauthenticateWorkspaceTenantRemoval).mockResolvedValue({
      reauthentication_token: "private-one-time-token",
      expires_at: plan.expires_at
    });
    vi.mocked(api.approveWorkspaceTenantRemoval).mockResolvedValue({
      plan_id: plan.plan_id,
      manifest_digest: plan.manifest_digest,
      approval_count: 1,
      required_approvals: 1,
      ready_to_execute: true,
      expires_at: plan.expires_at
    });
    vi.mocked(api.executeWorkspaceTenantRemoval).mockResolvedValue({
      receipt_id: "receipt-1",
      manifest_digest: plan.manifest_digest,
      variant: plan.variant,
      customer_id: tenant.customer_id,
      original_organization_id: tenant.organization_id,
      original_connector_config_id: tenant.id,
      outcome: "database_removal_completed",
      cleanup_status: "not_required",
      removed_counts: plan.remove,
      retained_counts: plan.retain,
      external_revocation_performed: false,
      completed_at: "2026-12-05T10:04:00Z",
      idempotent_replay: false
    });
    const onRemoved = vi.fn().mockResolvedValue(undefined);
    render(<WorkspaceTenantRemoval tenant={tenant} onRemoved={onRemoved} />);

    await user.click(screen.getByRole("button", { name: /permanently remove local tenant/i }));
    await user.click(screen.getByRole("button", { name: /resume active plan/i }));
    const confirmation = "REMOVE Fictional Organization CONNECTOR AND ORGANIZATION";
    await user.type(screen.getByLabelText(`Type ${confirmation}`), confirmation);
    await user.type(screen.getByLabelText("Password for recent reauthentication"), "password");
    await user.click(screen.getByRole("button", { name: /approve manifest/i }));

    await waitFor(() => expect(api.approveWorkspaceTenantRemoval).toHaveBeenCalled());
    await user.type(screen.getByLabelText("Re-enter password to execute"), "password");
    await user.click(screen.getByRole("button", { name: /execute permanent local removal/i }));

    expect(await screen.findByText(/durable removal receipt recorded/i)).toBeVisible();
    expect(api.executeWorkspaceTenantRemoval).toHaveBeenCalledWith(plan, "password", confirmation);
    expect(onRemoved).toHaveBeenCalled();
  });

  it("renders blockers and prevents approval", async () => {
    const user = userEvent.setup();
    vi.mocked(api.getActiveWorkspaceTenantRemovalPlan).mockResolvedValue({
      ...plan,
      blockers: [{ code: "credential_cleanup_unresolved", message: "Resolve cleanup first." }]
    });
    render(<WorkspaceTenantRemoval tenant={tenant} onRemoved={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: /permanently remove local tenant/i }));
    await user.click(screen.getByRole("button", { name: /resume active plan/i }));
    expect(await screen.findByText("Resolve cleanup first.")).toBeVisible();
    expect(screen.getByRole("button", { name: /approve manifest/i })).toBeDisabled();
  });
});
