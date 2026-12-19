import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, getGoogleWorkspaceLicenseSummary } from "../../api/client";
import type { ConnectorConfig, GoogleWorkspaceLicenseSummary } from "../../types";
import { LicensesInventory } from "./LicensesInventory";
import { LICENSING_SCOPE } from "./scopes";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, getGoogleWorkspaceLicenseSummary: vi.fn() };
});

const connectedConfig: ConnectorConfig = {
  id: "connector-1",
  organization_id: "organization-1",
  connector_type: "google_workspace",
  auth_method: "service_account_domain_wide_delegation",
  status: "connected",
  display_name: "Google Workspace",
  primary_domain: "example.test",
  admin_subject_email: "admin@example.test",
  credential_provider: "managed_file",
  credentials_configured: true,
  service_account_email: "service@example.test",
  service_account_client_id: "1234567890",
  notes: null,
  created_at: "2026-12-19T08:00:00Z",
  updated_at: "2026-12-19T08:00:00Z",
  last_tested_at: "2026-12-19T08:00:00Z",
  last_error_code: null,
  last_error: null
};

const summary: GoogleWorkspaceLicenseSummary = {
  products: [
    {
      product_id: "Google-Apps",
      product_name: "Google Workspace",
      availability: "available",
      unavailable_reason: null,
      assigned_count: 7,
      skus: [
        { sku_id: "1010020028", sku_name: "Google Workspace Business Standard", catalogued: true, assigned_count: 6 },
        { sku_id: "1010020027", sku_name: "Google Workspace Business Starter", catalogued: true, assigned_count: 0 },
        { sku_id: "9999999999", sku_name: "Future Edition", catalogued: false, assigned_count: 1 }
      ]
    },
    {
      product_id: "Google-Vault",
      product_name: "Google Vault",
      availability: "available",
      unavailable_reason: null,
      assigned_count: 0,
      skus: [{ sku_id: "Google-Vault", sku_name: "Google Vault", catalogued: true, assigned_count: 0 }]
    },
    {
      product_id: "101033",
      product_name: "Google Voice",
      availability: "not_available",
      unavailable_reason: "not_found",
      assigned_count: null,
      skus: []
    }
  ],
  incomplete: false,
  total_assigned_count: 7,
  available_product_count: 2,
  google_request_count: 3,
  read_only: true
};

function renderInventory(overrides = {}) {
  return render(
    <LicensesInventory
      organizationId="organization-1"
      organizationName="Example Workspace"
      connectorConfig={connectedConfig}
      canRead
      {...overrides}
    />
  );
}

describe("LicensesInventory", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getGoogleWorkspaceLicenseSummary).mockResolvedValue(summary);
  });

  it("loads on demand and shows per-SKU counts, unknown SKUs and unavailable products", async () => {
    const user = userEvent.setup();
    renderInventory();

    expect(screen.getByRole("heading", { name: "License summary not loaded" })).toBeVisible();
    expect(getGoogleWorkspaceLicenseSummary).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Load license summary" }));

    expect(
      await screen.findByRole("table", { name: "Google Workspace license assignments by product and SKU" })
    ).toBeVisible();
    expect(screen.getByText("Google Workspace Business Standard")).toBeVisible();
    expect(screen.queryByText("Google Workspace Business Starter")).not.toBeInTheDocument();
    expect(screen.getByText("Not in WGASuite's catalogue")).toBeVisible();
    expect(screen.getByText("No assignments")).toBeVisible();
    expect(screen.getAllByText("Not available")).toHaveLength(2);
    expect(screen.getByText("7", { selector: "strong" })).toBeVisible();
    expect(getGoogleWorkspaceLicenseSummary).toHaveBeenCalledWith("organization-1", expect.any(AbortSignal));
  });

  it("explains the read-only scope risk", () => {
    renderInventory();
    expect(screen.getByText(LICENSING_SCOPE)).toBeVisible();
    expect(screen.getByText(/does not assign, change or remove licenses/)).toBeVisible();
  });

  it("marks incomplete inventories and lower-bound counts", async () => {
    const user = userEvent.setup();
    vi.mocked(getGoogleWorkspaceLicenseSummary).mockResolvedValue({
      ...summary,
      incomplete: true,
      products: [{ ...summary.products[0], availability: "incomplete" }]
    });
    renderInventory();
    await user.click(screen.getByRole("button", { name: "Load license summary" }));

    expect(await screen.findByText("Incomplete inventory")).toBeVisible();
    expect(screen.getByText("At least 6")).toBeVisible();
  });

  it("shows a friendly message when the licensing scope is not granted", async () => {
    const user = userEvent.setup();
    vi.mocked(getGoogleWorkspaceLicenseSummary).mockRejectedValue(
      new ApiError("upstream detail", 403, "licensing_scope_not_granted")
    );
    renderInventory();
    await user.click(screen.getByRole("button", { name: "Load license summary" }));

    expect(await screen.findByRole("heading", { name: "License inventory unavailable" })).toBeVisible();
    expect(screen.getByText(/Licensing scope not granted/)).toHaveTextContent(LICENSING_SCOPE);
    expect(screen.queryByText("upstream detail")).not.toBeInTheDocument();
  });

  it("does not load before organization, access and connector preconditions pass", () => {
    const { rerender } = render(
      <LicensesInventory organizationId="" organizationName={null} connectorConfig={null} canRead />
    );
    expect(screen.getByRole("heading", { name: "Select an organization" })).toBeVisible();
    rerender(
      <LicensesInventory organizationId="organization-1" organizationName="Example" connectorConfig={connectedConfig} canRead={false} />
    );
    expect(screen.getByRole("heading", { name: "Access unavailable" })).toBeVisible();
    rerender(
      <LicensesInventory organizationId="organization-1" organizationName="Example" connectorConfig={{ ...connectedConfig, status: "configured" }} canRead />
    );
    expect(screen.getByRole("heading", { name: "Connect Google Workspace" })).toBeVisible();
    expect(getGoogleWorkspaceLicenseSummary).not.toHaveBeenCalled();
  });

  it("discards a stale response after the tenant changes", async () => {
    const user = userEvent.setup();
    let resolveFirst!: (value: GoogleWorkspaceLicenseSummary) => void;
    vi.mocked(getGoogleWorkspaceLicenseSummary).mockReturnValueOnce(
      new Promise((resolve) => { resolveFirst = resolve; })
    );
    const { rerender } = renderInventory();
    await user.click(screen.getByRole("button", { name: "Load license summary" }));
    rerender(
      <LicensesInventory organizationId="organization-2" organizationName="Other" connectorConfig={{ ...connectedConfig, organization_id: "organization-2" }} canRead />
    );
    resolveFirst(summary);
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "License summary not loaded" })).toBeVisible()
    );
    expect(screen.queryByText("Google Workspace Business Standard")).not.toBeInTheDocument();
  });
});
