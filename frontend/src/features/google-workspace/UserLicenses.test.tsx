import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, listGoogleWorkspaceUserLicenses } from "../../api/client";
import type { GoogleWorkspaceUser, GoogleWorkspaceUserLicenseInventory } from "../../types";
import { LICENSING_SCOPE } from "./scopes";
import { UserLicenses } from "./UserLicenses";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, listGoogleWorkspaceUserLicenses: vi.fn() };
});

const selectedUser: GoogleWorkspaceUser = {
  id: "109999999999999999999",
  full_name: "Selected User",
  primary_email: "selected@example.test",
  aliases: [],
  non_editable_aliases: [],
  suspended: false,
  archived: false,
  org_unit_path: "/",
  is_mailbox_setup: true,
  is_super_admin: false,
  is_delegated_admin: false,
  is_guest_user: false,
  creation_time: null,
  last_login_time: null,
  matched_by: "primary_email"
};

const inventory: GoogleWorkspaceUserLicenseInventory = {
  user: { id: selectedUser.id, primary_email: selectedUser.primary_email, display_name: "Selected User" },
  assignments: [
    {
      product_id: "Google-Apps",
      product_name: "Google Workspace",
      sku_id: "1010020028",
      sku_name: "Google Workspace Business Standard"
    }
  ],
  unavailable_product_ids: ["101033"],
  incomplete: false,
  unchecked_sku_count: 0,
  checked_product_count: 20,
  google_request_count: 60,
  read_only: true
};

describe("UserLicenses", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(listGoogleWorkspaceUserLicenses).mockResolvedValue(inventory);
  });

  it("loads the verified user's licenses on demand by immutable ID", async () => {
    const user = userEvent.setup();
    render(<UserLicenses organizationId="organization-1" user={selectedUser} />);

    expect(listGoogleWorkspaceUserLicenses).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Load licenses" }));

    expect(await screen.findByText("Google Workspace Business Standard")).toBeVisible();
    expect(screen.getByText(/1 products are not available/)).toBeVisible();
    expect(listGoogleWorkspaceUserLicenses).toHaveBeenCalledWith(
      "organization-1",
      selectedUser.id,
      expect.any(AbortSignal)
    );
    expect(screen.getByRole("button", { name: "Refresh licenses" })).toBeEnabled();
  });

  it("shows an empty state and an incomplete warning", async () => {
    const user = userEvent.setup();
    vi.mocked(listGoogleWorkspaceUserLicenses).mockResolvedValue({
      ...inventory,
      assignments: [],
      unavailable_product_ids: [],
      incomplete: true,
      unchecked_sku_count: 4
    });
    render(<UserLicenses organizationId="organization-1" user={selectedUser} />);
    await user.click(screen.getByRole("button", { name: "Load licenses" }));

    expect(await screen.findByText(/no catalogued license assignment/)).toBeVisible();
    expect(screen.getByText(/4 catalogued SKUs could not be checked/)).toBeVisible();
  });

  it("explains a missing licensing scope", async () => {
    const user = userEvent.setup();
    vi.mocked(listGoogleWorkspaceUserLicenses).mockRejectedValue(
      new ApiError("raw", 403, "licensing_scope_not_granted")
    );
    render(<UserLicenses organizationId="organization-1" user={selectedUser} />);
    await user.click(screen.getByRole("button", { name: "Load licenses" }));

    expect(await screen.findByRole("heading", { name: "Licenses unavailable" })).toBeVisible();
    expect(screen.getByText(/Licensing scope not granted/)).toHaveTextContent(LICENSING_SCOPE);
  });
});
