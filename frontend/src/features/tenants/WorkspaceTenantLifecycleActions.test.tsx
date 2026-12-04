import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../../api/client";
import type { WorkspaceTenant } from "../../types";
import { WorkspaceTenantLifecycleActions } from "./WorkspaceTenantLifecycleActions";

vi.mock("../../api/client", () => ({
  disableWorkspaceTenant: vi.fn(),
  resumeWorkspaceTenant: vi.fn(),
  disconnectWorkspaceTenant: vi.fn(),
  retryWorkspaceTenantLifecycleCleanup: vi.fn()
}));

const tenant: WorkspaceTenant = {
  id: "tenant-1",
  display_name: "Fixture Workspace",
  customer_id: "customer-1",
  customer_name: "Fixture Customer",
  customer_status: "active",
  organization_id: "organization-1",
  organization_name: "Fixture Organization",
  lifecycle_state: "active",
  connection_health: "healthy",
  identity_verification_status: "verified",
  configured_domain: null,
  verified_primary_domain: null,
  google_customer_id: "C-fixture",
  service_account_client_id: "1234567890",
  delegated_administrator_configured: true,
  credential_ownership: "managed",
  last_successful_verification_at: null,
  last_failed_verification_at: null,
  last_error_code: null,
  connection_config_revision: 4,
  lifecycle_revision: 2,
  cleanup_status: "not_required",
  open_candidate_count: 0,
  pending_activity: [],
  capabilities: [],
  available_actions: ["disable", "disconnect"]
};

const operation = {
  operation_id: "operation-1",
  operation: "disable" as const,
  lifecycle_state: "disabled" as const,
  connection_config_revision: 4,
  lifecycle_revision: 3,
  cleanup_status: "not_required" as const,
  google_requests: 0,
  idempotent_replay: false
};

describe("WorkspaceTenantLifecycleActions", () => {
  beforeEach(() => {
    vi.mocked(api.disableWorkspaceTenant).mockResolvedValue(operation);
    vi.mocked(api.disconnectWorkspaceTenant).mockResolvedValue({
      ...operation,
      operation: "disconnect",
      lifecycle_state: "disconnected"
    });
  });

  it("shows the impact summary and applies an authorized disable", async () => {
    const user = userEvent.setup();
    const changed = vi.fn().mockResolvedValue(undefined);
    render(
      <WorkspaceTenantLifecycleActions
        tenant={tenant}
        onChanged={changed}
        onReconnect={vi.fn()}
      />
    );

    await user.click(screen.getByRole("button", { name: "Disable" }));
    expect(screen.getByRole("dialog", { name: "Disable Workspace tenant" })).toHaveTextContent(
      "Configuration revision4"
    );
    await user.type(screen.getByLabelText("Reason (optional)"), "Planned maintenance");
    await user.click(screen.getByRole("button", { name: "Disable tenant" }));

    await waitFor(() =>
      expect(api.disableWorkspaceTenant).toHaveBeenCalledWith(tenant, "Planned maintenance")
    );
    expect(changed).toHaveBeenCalledTimes(1);
  });

  it("requires exact disconnect confirmation and presents manual revocation boundaries", async () => {
    const user = userEvent.setup();
    render(
      <WorkspaceTenantLifecycleActions
        tenant={tenant}
        onChanged={vi.fn().mockResolvedValue(undefined)}
        onReconnect={vi.fn()}
      />
    );

    await user.click(screen.getByRole("button", { name: "Disconnect" }));
    const submit = screen.getByRole("button", { name: "Disconnect tenant" });
    expect(submit).toBeDisabled();
    expect(screen.getByRole("dialog")).toHaveTextContent("does not revoke Google keys");
    await user.type(screen.getByLabelText("Type DISCONNECT to continue"), "DISCONNECT");
    expect(submit).toBeEnabled();
    await user.click(submit);

    await waitFor(() =>
      expect(api.disconnectWorkspaceTenant).toHaveBeenCalledWith(tenant, "")
    );
  });

  it("offers reconnect without exposing permanent removal", async () => {
    const user = userEvent.setup();
    const reconnect = vi.fn();
    render(
      <WorkspaceTenantLifecycleActions
        tenant={{
          ...tenant,
          lifecycle_state: "disconnected",
          available_actions: ["reconnect"]
        }}
        onChanged={vi.fn().mockResolvedValue(undefined)}
        onReconnect={reconnect}
      />
    );

    await user.click(screen.getByRole("button", { name: "Reconnect" }));
    expect(reconnect).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/permanent removal/i)).not.toBeInTheDocument();
  });
});
