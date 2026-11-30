import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "../../api/client";
import type { WorkspaceTenant } from "../../types";
import { WorkspaceTenantsDashboard } from "./WorkspaceTenantsDashboard";

vi.mock("../../api/client", () => ({
  listWorkspaceTenants: vi.fn()
}));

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
  delegated_administrator_configured: true,
  credential_ownership: "managed",
  last_successful_verification_at: "2026-11-29T09:30:00Z",
  last_failed_verification_at: null,
  last_error_code: null,
  capabilities: [],
  available_actions: ["view_connection", "test_connection"]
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
      />
    );

    await user.click(
      await screen.findByRole("button", { name: /^View details for Legacy Workspace/ })
    );
    const detail = screen.getByLabelText("Legacy Workspace details");
    expect(detail).toHaveTextContent("Restricted or unavailable");
    expect(detail).toHaveTextContent("No revision-bound capability evidence");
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
      />
    );

    unmount();
    expect(capturedSignal?.aborted).toBe(true);
  });
});
