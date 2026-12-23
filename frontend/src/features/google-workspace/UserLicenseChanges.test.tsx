import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  executeGoogleWorkspaceLicenseChange,
  getGoogleWorkspaceLicenseChangeCatalogue,
  listGoogleWorkspaceUserLicenses,
  previewGoogleWorkspaceLicenseChange,
  reauthenticateGoogleWorkspaceLicenseChange,
  reconcileGoogleWorkspaceLicenseChange,
  resolveGoogleWorkspaceLicenseChangeUnknown
} from "../../api/client";
import type {
  GoogleWorkspaceLicenseChangePreview,
  GoogleWorkspaceUser,
  GoogleWorkspaceUserLicenseAssignment
} from "../../types";
import { LICENSE_RESOLVE_ACKNOWLEDGEMENT, UserLicenseChanges } from "./UserLicenseChanges";
import { UserLicenses } from "./UserLicenses";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return {
    ...actual,
    executeGoogleWorkspaceLicenseChange: vi.fn(),
    getGoogleWorkspaceLicenseChangeCatalogue: vi.fn(),
    listGoogleWorkspaceUserLicenses: vi.fn(),
    previewGoogleWorkspaceLicenseChange: vi.fn(),
    reauthenticateGoogleWorkspaceLicenseChange: vi.fn(),
    reconcileGoogleWorkspaceLicenseChange: vi.fn(),
    resolveGoogleWorkspaceLicenseChangeUnknown: vi.fn()
  };
});

const target: GoogleWorkspaceUser = {
  id: "109999999999999999999",
  full_name: "Synthetic User",
  primary_email: "synthetic@example.test",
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
  matched_by: "immutable_id"
};

const starter: GoogleWorkspaceUserLicenseAssignment = {
  product_id: "Google-Apps",
  product_name: "Google Workspace",
  sku_id: "1010020027",
  sku_name: "Google Workspace Business Starter"
};

const catalogue = {
  products: [
    {
      product_id: "Google-Apps",
      product_name: "Google Workspace",
      skus: [
        { sku_id: "1010020027", sku_name: "Google Workspace Business Starter" },
        { sku_id: "1010020028", sku_name: "Google Workspace Business Standard" }
      ]
    },
    {
      product_id: "Google-Vault",
      product_name: "Google Vault",
      skus: [{ sku_id: "Google-Vault", sku_name: "Google Vault" }]
    }
  ]
};

function preview(overrides: Partial<GoogleWorkspaceLicenseChangePreview> = {}): GoogleWorkspaceLicenseChangePreview {
  return {
    operation: "license_assign",
    product_id: "Google-Vault",
    sku_id: "Google-Vault",
    new_sku_id: null,
    target_google_id: target.id,
    primary_email: target.primary_email,
    full_name: target.full_name,
    product_name: "Google Vault",
    sku_name: "Google Vault",
    new_sku_name: null,
    current_sku_ids: [],
    requires_reauthentication: false,
    typed_confirmation: null,
    confirmation_token: "confirmation-token-kept-only-in-memory-123456",
    expires_at: "2099-12-12T12:05:00Z",
    effect: "Assign this license to the user with one licenseAssignments.insert request.",
    impact_warnings: ["Google may start billing for this license."],
    ...overrides
  };
}

function renderChanges(overrides: Partial<ComponentProps<typeof UserLicenseChanges>> = {}) {
  const props = {
    organizationId: "organization-1",
    user: target,
    assignments: [starter],
    canMutate: true,
    onChanged: vi.fn(),
    ...overrides
  };
  return { ...render(<UserLicenseChanges {...props} />), props };
}

describe("UserLicenseChanges", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getGoogleWorkspaceLicenseChangeCatalogue).mockResolvedValue(catalogue);
  });

  it("renders nothing for actors without customer-admin access", () => {
    const { container } = renderChanges({ canMutate: false });
    expect(container).toBeEmptyDOMElement();
    expect(getGoogleWorkspaceLicenseChangeCatalogue).not.toHaveBeenCalled();
  });

  it("assigns a license from the reviewed catalogue without reauthentication", async () => {
    const user = userEvent.setup();
    vi.mocked(previewGoogleWorkspaceLicenseChange).mockResolvedValue(preview());
    vi.mocked(executeGoogleWorkspaceLicenseChange).mockResolvedValue({
      operation: "license_assign",
      product_id: "Google-Vault",
      sku_id: "Google-Vault",
      new_sku_id: null,
      target_google_id: target.id,
      primary_email: target.primary_email,
      outcome: "assigned",
      message: "Google accepted the license assignment."
    });
    const { props } = renderChanges();

    const assign = screen.getByRole("button", { name: /Assign license/ });
    await waitFor(() => expect(assign).toBeEnabled());
    await user.click(assign);
    const product = screen.getByLabelText(/^Product/);
    // A product the user already holds is offered as a change, not as a new assignment.
    expect(screen.queryByRole("option", { name: "Google Workspace" })).not.toBeInTheDocument();
    await user.selectOptions(product, "Google-Vault");
    await user.selectOptions(screen.getByLabelText(/^License \(SKU\)/), "Google-Vault");
    expect(screen.queryByLabelText("Your WGASuite password")).not.toBeInTheDocument();
    const review = screen.getByRole("button", { name: "Review change" });
    expect(review).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /access, data and billing impact/ }));
    await user.click(review);

    await screen.findByText("One no-retry license request");
    expect(screen.getByText("Google may start billing for this license.")).toBeInTheDocument();
    expect(reauthenticateGoogleWorkspaceLicenseChange).not.toHaveBeenCalled();
    expect(previewGoogleWorkspaceLicenseChange).toHaveBeenCalledWith(
      "organization-1",
      {
        operation: "license_assign",
        product_id: "Google-Vault",
        sku_id: "Google-Vault",
        new_sku_id: null,
        target_google_id: target.id,
        impact_acknowledged: true,
        reauthentication_token: null
      },
      expect.any(AbortSignal)
    );
    await user.click(screen.getByRole("button", { name: "Assign license once" }));

    await waitFor(() => expect(props.onChanged).toHaveBeenCalledWith("Google accepted the license assignment."));
    expect(executeGoogleWorkspaceLicenseChange).toHaveBeenCalledTimes(1);
    expect(vi.mocked(executeGoogleWorkspaceLicenseChange).mock.calls[0][1]).toMatchObject({
      confirmation_token: "confirmation-token-kept-only-in-memory-123456",
      typed_confirmation: null
    });
  });

  it("removes a license only after reauthentication and the typed confirmation", async () => {
    const user = userEvent.setup();
    vi.mocked(reauthenticateGoogleWorkspaceLicenseChange).mockResolvedValue({
      reauthentication_token: "reauthentication-token-kept-in-memory-123456",
      expires_at: "2099-12-12T12:05:00Z"
    });
    vi.mocked(previewGoogleWorkspaceLicenseChange).mockResolvedValue(
      preview({
        operation: "license_remove",
        product_id: "Google-Apps",
        sku_id: starter.sku_id,
        product_name: "Google Workspace",
        sku_name: starter.sku_name,
        requires_reauthentication: true,
        typed_confirmation: `REMOVE LICENSE ${target.primary_email}`,
        effect: "Remove this license from the user with one licenseAssignments.delete request.",
        impact_warnings: ["The user loses access to Gmail, Drive, Calendar and Meet."]
      })
    );
    vi.mocked(executeGoogleWorkspaceLicenseChange).mockResolvedValue({
      operation: "license_remove",
      product_id: "Google-Apps",
      sku_id: starter.sku_id,
      new_sku_id: null,
      target_google_id: target.id,
      primary_email: target.primary_email,
      outcome: "removed",
      message: "Google accepted the license removal."
    });
    const { props } = renderChanges();

    const remove = screen.getByRole("button", { name: `Remove ${starter.sku_name}` });
    await waitFor(() => expect(remove).toBeEnabled());
    await user.click(remove);
    await user.click(screen.getByRole("checkbox", { name: /access, data and billing impact/ }));
    expect(screen.getByRole("button", { name: "Reauthenticate and review" })).toBeDisabled();
    await user.type(screen.getByLabelText("Your WGASuite password"), "local-password-marker");
    await user.click(screen.getByRole("button", { name: "Reauthenticate and review" }));

    await screen.findByText("One no-retry license request");
    expect(reauthenticateGoogleWorkspaceLicenseChange).toHaveBeenCalledWith(
      "organization-1",
      {
        operation: "license_remove",
        product_id: "Google-Apps",
        sku_id: starter.sku_id,
        new_sku_id: null,
        target_google_id: target.id,
        password: "local-password-marker"
      },
      expect.any(AbortSignal)
    );
    expect(vi.mocked(previewGoogleWorkspaceLicenseChange).mock.calls[0][1].reauthentication_token).toBe(
      "reauthentication-token-kept-in-memory-123456"
    );
    const confirm = screen.getByRole("button", { name: "Remove license once" });
    expect(confirm).toBeDisabled();
    await user.type(
      screen.getByLabelText(`Type “REMOVE LICENSE ${target.primary_email}” to confirm`),
      `REMOVE LICENSE ${target.primary_email}`
    );
    await user.click(confirm);

    await waitFor(() => expect(props.onChanged).toHaveBeenCalledWith("Google accepted the license removal."));
    expect(vi.mocked(executeGoogleWorkspaceLicenseChange).mock.calls[0][1].typed_confirmation).toBe(
      `REMOVE LICENSE ${target.primary_email}`
    );
  });

  it("protects administrator accounts from change and removal", async () => {
    renderChanges({ user: { ...target, is_super_admin: true } });
    await waitFor(() => expect(getGoogleWorkspaceLicenseChangeCatalogue).toHaveBeenCalled());
    expect(screen.getByRole("button", { name: `Remove ${starter.sku_name}` })).toBeDisabled();
    expect(screen.getByRole("button", { name: `Change ${starter.sku_name}` })).toBeDisabled();
    expect(screen.getByText(/Administrator accounts are protected/)).toBeInTheDocument();
  });

  it("explains seat shortages clearly", async () => {
    const user = userEvent.setup();
    vi.mocked(previewGoogleWorkspaceLicenseChange).mockResolvedValue(preview());
    vi.mocked(executeGoogleWorkspaceLicenseChange).mockRejectedValue(
      new ApiError("No seats.", 409, "license_seats_unavailable")
    );
    renderChanges({ assignments: [] });

    const assign = screen.getByRole("button", { name: /Assign license/ });
    await waitFor(() => expect(assign).toBeEnabled());
    await user.click(assign);
    await user.selectOptions(screen.getByLabelText(/^Product/), "Google-Vault");
    await user.selectOptions(screen.getByLabelText(/^License \(SKU\)/), "Google-Vault");
    await user.click(screen.getByRole("checkbox", { name: /access, data and billing impact/ }));
    await user.click(screen.getByRole("button", { name: "Review change" }));
    await user.click(await screen.findByRole("button", { name: "Assign license once" }));

    expect(await screen.findByText(/no license of this SKU is available/)).toBeInTheDocument();
    expect(reconcileGoogleWorkspaceLicenseChange).not.toHaveBeenCalled();
  });

  it("reconciles an unknown outcome read-only and resolves it by correlation ID", async () => {
    const user = userEvent.setup();
    vi.mocked(previewGoogleWorkspaceLicenseChange).mockResolvedValue(preview());
    vi.mocked(executeGoogleWorkspaceLicenseChange).mockRejectedValue(
      new ApiError("Timed out.", 504, "google_timeout", {
        correlationId: "11111111-2222-3333-4444-555555555555",
        reconciliationAvailable: true
      })
    );
    const unknownResult = {
      operation: "license_assign" as const,
      product_id: "Google-Vault",
      sku_id: "Google-Vault",
      new_sku_id: null,
      status: "unknown" as const,
      target_google_id: target.id,
      attempts: 4,
      correlation_id: "11111111-2222-3333-4444-555555555555",
      previous_status: "unknown" as const,
      resolved_by_original_actor: true,
      message: "No observation was possible."
    };
    vi.mocked(reconcileGoogleWorkspaceLicenseChange).mockResolvedValue(unknownResult);
    vi.mocked(resolveGoogleWorkspaceLicenseChangeUnknown).mockResolvedValue({
      ...unknownResult,
      status: "observed_applied_unattributed",
      message: "Google now shows the approved license state."
    });
    const { props } = renderChanges({ assignments: [] });

    const assign = screen.getByRole("button", { name: /Assign license/ });
    await waitFor(() => expect(assign).toBeEnabled());
    await user.click(assign);
    await user.selectOptions(screen.getByLabelText(/^Product/), "Google-Vault");
    await user.selectOptions(screen.getByLabelText(/^License \(SKU\)/), "Google-Vault");
    await user.click(screen.getByRole("checkbox", { name: /access, data and billing impact/ }));
    await user.click(screen.getByRole("button", { name: "Review change" }));
    await user.click(await screen.findByRole("button", { name: "Assign license once" }));

    expect(await screen.findByText("Outcome remains unknown")).toBeInTheDocument();
    expect(screen.getByText("11111111-2222-3333-4444-555555555555")).toBeInTheDocument();
    expect(executeGoogleWorkspaceLicenseChange).toHaveBeenCalledTimes(1);
    expect(reconcileGoogleWorkspaceLicenseChange).toHaveBeenCalledWith(
      "organization-1",
      "confirmation-token-kept-only-in-memory-123456",
      expect.any(AbortSignal)
    );
    const resolve = screen.getByRole("button", { name: "Check Google and resolve" });
    expect(resolve).toBeDisabled();
    await user.type(
      screen.getByLabelText(`Type “${LICENSE_RESOLVE_ACKNOWLEDGEMENT}” to confirm`),
      LICENSE_RESOLVE_ACKNOWLEDGEMENT
    );
    await user.click(resolve);

    await waitFor(() =>
      expect(props.onChanged).toHaveBeenCalledWith("Google now shows the approved license state.")
    );
    expect(resolveGoogleWorkspaceLicenseChangeUnknown).toHaveBeenCalledWith(
      "organization-1",
      "11111111-2222-3333-4444-555555555555",
      LICENSE_RESOLVE_ACKNOWLEDGEMENT,
      expect.any(AbortSignal)
    );
    expect(executeGoogleWorkspaceLicenseChange).toHaveBeenCalledTimes(1);
  });
});

describe("UserLicenses in the offboarding assistant", () => {
  const typed = `REMOVE LICENSE ${target.primary_email}`;
  const inventory = {
    user: { id: target.id, primary_email: target.primary_email, display_name: null },
    assignments: [starter],
    unavailable_product_ids: [],
    incomplete: false,
    unchecked_sku_count: 0,
    checked_product_count: 1,
    google_request_count: 1,
    read_only: true
  } as Awaited<ReturnType<typeof listGoogleWorkspaceUserLicenses>>;
  const ambiguous = new ApiError("Timed out.", 504, "google_timeout", {
    correlationId: "11111111-2222-3333-4444-555555555555",
    reconciliationAvailable: true
  });

  function observed(
    status: "observed_applied_unattributed" | "observed_not_applied" | "unknown",
    message: string
  ) {
    return {
      operation: "license_remove" as const,
      product_id: starter.product_id,
      sku_id: starter.sku_id,
      new_sku_id: null,
      status,
      target_google_id: target.id,
      attempts: 1,
      correlation_id: "11111111-2222-3333-4444-555555555555",
      previous_status: "unknown" as const,
      resolved_by_original_actor: true,
      message
    };
  }

  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(getGoogleWorkspaceLicenseChangeCatalogue).mockResolvedValue(catalogue);
    vi.mocked(listGoogleWorkspaceUserLicenses).mockResolvedValue(inventory);
    vi.mocked(reauthenticateGoogleWorkspaceLicenseChange).mockResolvedValue({
      reauthentication_token: "reauthentication-token-kept-in-memory-123456",
      expires_at: "2099-12-12T12:05:00Z"
    });
    vi.mocked(previewGoogleWorkspaceLicenseChange).mockResolvedValue(
      preview({
        operation: "license_remove",
        product_id: starter.product_id,
        sku_id: starter.sku_id,
        typed_confirmation: typed
      })
    );
  });

  async function removeStarter() {
    const user = userEvent.setup();
    const onChanged = vi.fn();
    const element = (organizationUser = target) => (
      <UserLicenses
        organizationId="organization-1"
        user={organizationUser}
        canMutate
        removeOnly
        onChanged={onChanged}
      />
    );
    const view = render(element());
    await user.click(screen.getByRole("button", { name: "Load licenses" }));
    const remove = await screen.findByRole("button", { name: `Remove ${starter.sku_name}` });
    await waitFor(() => expect(remove).toBeEnabled());
    expect(screen.queryByRole("button", { name: /Assign license/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Change / })).not.toBeInTheDocument();
    await user.click(remove);
    await user.click(screen.getByRole("checkbox", { name: /access, data and billing impact/ }));
    await user.type(screen.getByLabelText("Your WGASuite password"), "local-password-marker");
    await user.click(screen.getByRole("button", { name: "Reauthenticate and review" }));
    await user.type(await screen.findByLabelText(`Type “${typed}” to confirm`), typed);
    expect(onChanged).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Remove license once" }));
    return { user, onChanged, rerender: (next: GoogleWorkspaceUser) => view.rerender(element(next)) };
  }

  async function resolveUnknown(user: ReturnType<typeof userEvent.setup>) {
    await user.type(
      await screen.findByLabelText(`Type “${LICENSE_RESOLVE_ACKNOWLEDGEMENT}” to confirm`),
      LICENSE_RESOLVE_ACKNOWLEDGEMENT
    );
    await user.click(screen.getByRole("button", { name: "Check Google and resolve" }));
  }

  it("reports a removal once and keeps the message when the reload fails", async () => {
    vi.mocked(executeGoogleWorkspaceLicenseChange).mockImplementation(async () => {
      vi.mocked(listGoogleWorkspaceUserLicenses).mockRejectedValue(new Error("offline"));
      return { message: "Removal accepted." } as Awaited<
        ReturnType<typeof executeGoogleWorkspaceLicenseChange>
      >;
    });
    const { onChanged, rerender } = await removeStarter();

    expect(await screen.findByRole("heading", { name: "Licenses unavailable" })).toBeVisible();
    expect(screen.getByText("Removal accepted.")).toBeVisible();
    expect(onChanged).toHaveBeenCalledTimes(1);
    rerender({ ...target });
    expect(screen.getByText("Removal accepted.")).toBeVisible();
    rerender({ ...target, id: "another-user" });
    expect(screen.queryByText("Removal accepted.")).not.toBeInTheDocument();
  });

  it("reports a removal once when the reconciliation proves it", async () => {
    vi.mocked(executeGoogleWorkspaceLicenseChange).mockRejectedValue(ambiguous);
    vi.mocked(reconcileGoogleWorkspaceLicenseChange).mockResolvedValue(
      observed("observed_applied_unattributed", "Now removed.")
    );
    const { onChanged } = await removeStarter();
    expect(await screen.findByText("Now removed.")).toBeVisible();
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("keeps an unknown outcome through an equal user and reports it once when resolved", async () => {
    vi.mocked(executeGoogleWorkspaceLicenseChange).mockRejectedValue(ambiguous);
    vi.mocked(reconcileGoogleWorkspaceLicenseChange).mockResolvedValue(observed("unknown", "Not observed."));
    const { user, onChanged, rerender } = await removeStarter();
    expect(await screen.findByText("Outcome remains unknown")).toBeVisible();
    rerender({ ...target });
    expect(screen.getByText("Outcome remains unknown")).toBeVisible();
    expect(onChanged).not.toHaveBeenCalled();

    vi.mocked(resolveGoogleWorkspaceLicenseChangeUnknown).mockResolvedValue(
      observed("observed_applied_unattributed", "Resolved as removed.")
    );
    await resolveUnknown(user);
    expect(await screen.findByText("Resolved as removed.")).toBeVisible();
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("does not present a removal resolved as not applied as a change", async () => {
    vi.mocked(executeGoogleWorkspaceLicenseChange).mockRejectedValue(ambiguous);
    vi.mocked(reconcileGoogleWorkspaceLicenseChange).mockResolvedValue(observed("unknown", "Not observed."));
    vi.mocked(resolveGoogleWorkspaceLicenseChangeUnknown).mockResolvedValue(
      observed("observed_not_applied", "The license is still assigned.")
    );
    const { user, onChanged } = await removeStarter();
    await resolveUnknown(user);

    expect(await screen.findByText("License change was not applied")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Close without retrying" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("does not report a refused removal", async () => {
    vi.mocked(executeGoogleWorkspaceLicenseChange).mockRejectedValue(
      new ApiError("changed", 409, "license_change_state_changed")
    );
    const { onChanged } = await removeStarter();
    expect(await screen.findByText(/review the change again/)).toBeVisible();
    expect(onChanged).not.toHaveBeenCalled();
  });

  const reference = "11111111-2222-3333-4444-555555555555";

  async function parkUnknown(leave: (user: ReturnType<typeof userEvent.setup>) => Promise<void> | void) {
    vi.mocked(executeGoogleWorkspaceLicenseChange).mockRejectedValue(ambiguous);
    vi.mocked(reconcileGoogleWorkspaceLicenseChange).mockResolvedValue(observed("unknown", "Not observed."));
    const result = await removeStarter();
    await screen.findByText("Outcome remains unknown");
    await leave(result.user);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByText(reference)).toBeVisible();
    return result;
  }
  const leaveWithButton = (user: ReturnType<typeof userEvent.setup>) =>
    user.click(screen.getByRole("button", { name: "Leave unresolved" }));

  it.each([
    ["the button", leaveWithButton],
    ["Escape", (user: ReturnType<typeof userEvent.setup>) => user.keyboard("{Escape}")],
    ["an outside click", () => {
      fireEvent.mouseDown(document.querySelector(".ui-modal-backdrop")!);
    }]
  ])("keeps the reference after leaving with %s and reopens the same step", async (_label, leave) => {
    const { user, onChanged } = await parkUnknown(leave);
    const reopen = screen.getByRole("button", { name: "Resolve this change" });
    expect(reopen).toHaveFocus();
    expect(screen.getByRole("button", { name: `Remove ${starter.sku_name}` })).toBeDisabled();
    expect(onChanged).not.toHaveBeenCalled();

    await user.click(reopen);
    vi.mocked(resolveGoogleWorkspaceLicenseChangeUnknown).mockResolvedValue(
      observed("observed_applied_unattributed", "Resolved as removed.")
    );
    await resolveUnknown(user);
    expect(await screen.findByText("Resolved as removed.")).toBeVisible();
    expect(vi.mocked(resolveGoogleWorkspaceLicenseChangeUnknown).mock.calls[0][1]).toBe(reference);
    expect(screen.queryByText(reference)).not.toBeInTheDocument();
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("keeps the notice through repeated, failed and empty loads until the user changes", async () => {
    const { user, rerender } = await parkUnknown(leaveWithButton);
    let finish!: (value: typeof inventory) => void;
    vi.mocked(listGoogleWorkspaceUserLicenses).mockReturnValueOnce(
      new Promise((resolve) => { finish = resolve; })
    );
    await user.click(screen.getByRole("button", { name: "Refresh licenses" }));
    expect(screen.getByText("Loading licenses.")).toBeInTheDocument();
    expect(screen.getByText(reference)).toBeVisible();
    finish({ ...inventory, assignments: [] });
    expect(await screen.findByText(/no catalogued license assignment/)).toBeVisible();
    expect(screen.getByText(reference)).toBeVisible();

    vi.mocked(listGoogleWorkspaceUserLicenses).mockRejectedValueOnce(new Error("offline"));
    await user.click(screen.getByRole("button", { name: "Refresh licenses" }));
    expect(await screen.findByRole("heading", { name: "Licenses unavailable" })).toBeVisible();
    expect(screen.getByText(reference)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Resolve this change" }));
    expect(screen.getByText("Outcome remains unknown")).toBeVisible();
    await leaveWithButton(user);

    rerender({ ...target });
    expect(screen.getByText(reference)).toBeVisible();
    rerender({ ...target, id: "another-user" });
    expect(screen.queryByText(reference)).not.toBeInTheDocument();
  });

  it("can dismiss the reference only after WGASuite no longer accepts it", async () => {
    const { user, onChanged } = await parkUnknown(leaveWithButton);
    expect(screen.queryByRole("button", { name: "Dismiss reference" })).not.toBeInTheDocument();
    vi.mocked(resolveGoogleWorkspaceLicenseChangeUnknown).mockRejectedValue(
      new ApiError("private", 409, "license_change_reconciliation_not_available")
    );
    await user.click(screen.getByRole("button", { name: "Resolve this change" }));
    await resolveUnknown(user);
    expect(await screen.findByText(/No unresolved license change/)).toBeVisible();
    await leaveWithButton(user);
    await user.click(screen.getByRole("button", { name: "Dismiss reference" }));
    expect(screen.queryByText(reference)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: `Remove ${starter.sku_name}` })).toBeEnabled();
    expect(onChanged).not.toHaveBeenCalled();
  });
});
