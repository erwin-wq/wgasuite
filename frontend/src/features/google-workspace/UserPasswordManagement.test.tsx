import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ComponentProps } from "react";

import {
  acknowledgeUnknownGoogleWorkspaceUserPasswordReset,
  ApiError,
  executeGoogleWorkspaceUserPasswordReset,
  executeGoogleWorkspaceUserPasswordSetting,
  previewGoogleWorkspaceUserPassword,
  reauthenticateGoogleWorkspaceUserPassword,
  reconcileGoogleWorkspaceUserPassword
} from "../../api/client";
import type { GoogleWorkspaceUser, GoogleWorkspaceUserPasswordPreview } from "../../types";
import { UserPasswordManagement } from "./UserPasswordManagement";
import { generateWorkspacePassword } from "./passwordGenerator";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return {
    ...actual,
    acknowledgeUnknownGoogleWorkspaceUserPasswordReset: vi.fn(),
    executeGoogleWorkspaceUserPasswordReset: vi.fn(),
    executeGoogleWorkspaceUserPasswordSetting: vi.fn(),
    previewGoogleWorkspaceUserPassword: vi.fn(),
    reauthenticateGoogleWorkspaceUserPassword: vi.fn(),
    reconcileGoogleWorkspaceUserPassword: vi.fn()
  };
});

const target: GoogleWorkspaceUser = {
  id: "google-user-1",
  full_name: "Casey Example",
  primary_email: "casey@example.test",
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
  matched_by: "immutable_id",
  profile: {
    first_name: { status: "available", value: "Casey" },
    last_name: { status: "available", value: "Example" },
    display_name: { status: "available", value: "Casey Example" },
    employee_id: { status: "not_configured", value: null },
    department: { status: "not_configured", value: null },
    job_title: { status: "not_configured", value: null },
    manager: { status: "not_configured", value: null },
    organization_name: { status: "not_configured", value: null },
    organization_location: { status: "not_configured", value: null },
    work_phones: { status: "available", items: [] },
    work_emails: { status: "available", items: [] },
    recovery_email: { status: "withheld", value: null },
    recovery_phone: { status: "withheld", value: null },
    password_change_required: { status: "available", value: false }
  }
};

const resetPreview: GoogleWorkspaceUserPasswordPreview = {
  operation: "password_reset",
  target_google_id: target.id,
  primary_email: target.primary_email,
  current_change_password_at_next_login: false,
  proposed_change_password_at_next_login: true,
  reason: "account_recovery",
  typed_confirmation: "RESET casey@example.test",
  confirmation_token: "confirmation-token-kept-only-in-memory-123456",
  expires_at: "2099-12-12T12:05:00Z",
  effect: "Replace the Google password and set the next-login requirement.",
  external_sso_limitation: "External identity providers are unchanged."
};

function renderManagement(overrides: Partial<ComponentProps<typeof UserPasswordManagement>> = {}) {
  const props = {
    organizationId: "organization-1",
    user: target,
    canMutate: true,
    onRefreshById: vi.fn().mockResolvedValue(undefined),
    ...overrides
  };
  return { ...render(<UserPasswordManagement {...props} />), props };
}

async function prepareReset(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: "Reset password" }));
  const generated = (screen.getByLabelText("New temporary Google password") as HTMLInputElement).value;
  await user.selectOptions(screen.getByLabelText("Approved reason"), "account_recovery");
  await user.type(screen.getByLabelText("Your WGASuite password"), "local-auth-secret-marker");
  await user.click(screen.getByRole("button", { name: "Reauthenticate and review" }));
  await screen.findByText("One no-retry submission");
  return generated;
}

describe("UserPasswordManagement", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(reauthenticateGoogleWorkspaceUserPassword).mockResolvedValue({
      reauthentication_token: "reauthentication-token-not-persisted-123456",
      expires_at: "2099-12-12T12:04:00Z"
    });
    vi.mocked(previewGoogleWorkspaceUserPassword).mockResolvedValue(resetPreview);
    vi.mocked(executeGoogleWorkspaceUserPasswordReset).mockResolvedValue({
      operation: "password_reset",
      target_google_id: target.id,
      primary_email: target.primary_email,
      change_password_at_next_login: true,
      outcome: "updated",
      message: "Google accepted the password reset. The password value was not retained."
    });
  });

  it("is hidden without mutation access and fail-closes protected identities", () => {
    const { rerender } = render(
      <UserPasswordManagement
        organizationId="organization-1"
        user={target}
        canMutate={false}
        onRefreshById={vi.fn()}
      />
    );
    expect(screen.queryByRole("button", { name: "Reset password" })).not.toBeInTheDocument();

    rerender(
      <UserPasswordManagement
        organizationId="organization-1"
        user={{ ...target, is_super_admin: true }}
        canMutate
        onRefreshById={vi.fn()}
      />
    );
    expect(screen.getByRole("button", { name: "Reset password" })).toBeDisabled();
    expect(screen.getByText("Administrator accounts are protected.")).toBeVisible();
  });

  it("generates, reveals, and copies only after deliberate operator actions", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    renderManagement();

    await user.click(screen.getByRole("button", { name: "Reset password" }));
    const input = screen.getByLabelText("New temporary Google password") as HTMLInputElement;
    expect(input.type).toBe("password");
    expect(input.value).toHaveLength(24);
    expect(input.value).toMatch(/[A-Z]/);
    expect(input.value).toMatch(/[a-z]/);
    expect(input.value).toMatch(/[0-9]/);
    expect(input.value).toMatch(/[!@#$%&*+\-=?]/);

    await user.click(screen.getByRole("button", { name: "Reveal" }));
    expect(input.type).toBe("text");
    await user.click(screen.getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith(input.value);
  });

  it("keeps the Google password out of preview and submits it exactly once at execution", async () => {
    const user = userEvent.setup();
    const { props } = renderManagement();
    const generated = await prepareReset(user);

    expect(reauthenticateGoogleWorkspaceUserPassword).toHaveBeenCalledWith(
      "organization-1",
      target.id,
      "password_reset",
      "local-auth-secret-marker",
      expect.any(AbortSignal)
    );
    expect(JSON.stringify(vi.mocked(previewGoogleWorkspaceUserPassword).mock.calls)).not.toContain(generated);
    expect(screen.queryByDisplayValue("local-auth-secret-marker")).not.toBeInTheDocument();

    await user.type(
      screen.getByLabelText("Type “RESET casey@example.test” to confirm"),
      "RESET casey@example.test"
    );
    await user.click(screen.getByRole("button", { name: "Confirm and submit once" }));

    await waitFor(() => expect(executeGoogleWorkspaceUserPasswordReset).toHaveBeenCalledTimes(1));
    expect(executeGoogleWorkspaceUserPasswordReset).toHaveBeenCalledWith(
      "organization-1",
      expect.objectContaining({
        confirmation_token: resetPreview.confirmation_token,
        reason: "account_recovery",
        new_password: generated
      }),
      expect.any(AbortSignal)
    );
    expect(await screen.findByText(/password value was not retained/i)).toBeVisible();
    expect(props.onRefreshById).toHaveBeenCalledWith(target.id);
    expect(screen.queryByDisplayValue(generated)).not.toBeInTheDocument();
  });

  it("uses a separate password-free workflow for the next-login setting", async () => {
    const user = userEvent.setup();
    const settingPreview = {
      ...resetPreview,
      operation: "password_change_required" as const,
      typed_confirmation: target.primary_email
    };
    vi.mocked(previewGoogleWorkspaceUserPassword).mockResolvedValue(settingPreview);
    vi.mocked(executeGoogleWorkspaceUserPasswordSetting).mockResolvedValue({
      operation: "password_change_required",
      target_google_id: target.id,
      primary_email: target.primary_email,
      change_password_at_next_login: true,
      outcome: "updated",
      message: "Google accepted the next-login password-change setting."
    });
    renderManagement();

    await user.click(screen.getByRole("button", { name: "Change next-login setting" }));
    expect(screen.queryByLabelText("New temporary Google password")).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Approved reason"), "security_policy");
    await user.type(screen.getByLabelText("Your WGASuite password"), "local-password");
    await user.click(screen.getByRole("button", { name: "Reauthenticate and review" }));
    await screen.findByText("One no-retry submission");
    await user.type(screen.getByLabelText(`Type “${target.primary_email}” to confirm`), target.primary_email);
    await user.click(screen.getByRole("button", { name: "Confirm and submit once" }));

    await waitFor(() => expect(executeGoogleWorkspaceUserPasswordSetting).toHaveBeenCalledTimes(1));
    expect(JSON.stringify(vi.mocked(executeGoogleWorkspaceUserPasswordSetting).mock.calls)).not.toContain("new_password");
    expect(executeGoogleWorkspaceUserPasswordReset).not.toHaveBeenCalled();
  });

  it("never carries a typed confirmation into a replacement preview after a failed submission", async () => {
    const user = userEvent.setup();
    const settingPreview = {
      ...resetPreview,
      operation: "password_change_required" as const,
      typed_confirmation: target.primary_email
    };
    vi.mocked(previewGoogleWorkspaceUserPassword).mockResolvedValue(settingPreview);
    vi.mocked(executeGoogleWorkspaceUserPasswordSetting).mockRejectedValue(
      new ApiError("The target changed after preview.", 409, "google_user_password_state_changed")
    );
    renderManagement();

    await user.click(screen.getByRole("button", { name: "Change next-login setting" }));
    await user.selectOptions(screen.getByLabelText("Approved reason"), "security_policy");
    await user.type(screen.getByLabelText("Your WGASuite password"), "local-password");
    await user.click(screen.getByRole("button", { name: "Reauthenticate and review" }));
    await screen.findByText("One no-retry submission");
    await user.type(screen.getByLabelText(`Type “${target.primary_email}” to confirm`), target.primary_email);
    await user.click(screen.getByRole("button", { name: "Confirm and submit once" }));
    await screen.findByRole("button", { name: "Reauthenticate and review" });

    await user.type(screen.getByLabelText("Your WGASuite password"), "local-password");
    await user.click(screen.getByRole("button", { name: "Reauthenticate and review" }));
    await screen.findByText("One no-retry submission");

    expect(screen.getByLabelText(`Type “${target.primary_email}” to confirm`)).toHaveValue("");
    expect(screen.getByRole("button", { name: "Confirm and submit once" })).toBeDisabled();
    expect(executeGoogleWorkspaceUserPasswordSetting).toHaveBeenCalledTimes(1);
  });

  it("keeps an ambiguous reset unknown and requires an explicit non-success disposition", async () => {
    const user = userEvent.setup();
    vi.mocked(executeGoogleWorkspaceUserPasswordReset).mockRejectedValue(
      new ApiError("The result is uncertain.", 502, "google_timeout", {
        correlationId: "correlation-1",
        reconciliationAvailable: true
      })
    );
    vi.mocked(reconcileGoogleWorkspaceUserPassword).mockResolvedValue({
      operation: "password_reset",
      status: "unknown",
      target_google_id: target.id,
      observed_change_password_at_next_login: null,
      attempts: 0,
      correlation_id: "correlation-1",
      message: "Password-reset success cannot be established through read-only Directory data."
    });
    vi.mocked(acknowledgeUnknownGoogleWorkspaceUserPasswordReset).mockResolvedValue({
      operation: "password_reset",
      status: "acknowledged_unknown",
      target_google_id: target.id,
      message: "Unknown was acknowledged without claiming success."
    });
    renderManagement();
    await prepareReset(user);
    await user.type(
      screen.getByLabelText("Type “RESET casey@example.test” to confirm"),
      "RESET casey@example.test"
    );
    await user.click(screen.getByRole("button", { name: "Confirm and submit once" }));

    expect(await screen.findByText("Outcome remains unknown")).toBeVisible();
    expect(reconcileGoogleWorkspaceUserPassword).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/will not retry or authenticate as the user/i)).toBeVisible();
    await user.type(
      screen.getByLabelText("Type “ACKNOWLEDGE UNKNOWN” to record this disposition"),
      "ACKNOWLEDGE UNKNOWN"
    );
    await user.click(screen.getByRole("button", { name: "Acknowledge without claiming success" }));
    await waitFor(() => expect(acknowledgeUnknownGoogleWorkspaceUserPasswordReset).toHaveBeenCalledTimes(1));
  });

  it("clears transient secrets and ignores stale work on tenant switching", async () => {
    const user = userEvent.setup();
    const { rerender } = renderManagement();
    await user.click(screen.getByRole("button", { name: "Reset password" }));
    await user.clear(screen.getByLabelText("New temporary Google password"));
    await user.type(screen.getByLabelText("New temporary Google password"), "tenant-secret-marker");

    rerender(
      <UserPasswordManagement
        organizationId="organization-2"
        user={target}
        canMutate
        onRefreshById={vi.fn()}
      />
    );

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByDisplayValue("tenant-secret-marker")).not.toBeInTheDocument();
  });
});

describe("generateWorkspacePassword", () => {
  it("rejects unsafe lengths and returns printable passwords", () => {
    expect(() => generateWorkspacePassword(8)).toThrow();
    const password = generateWorkspacePassword(100);
    expect(password).toHaveLength(100);
    expect([...password].every((character) => character.charCodeAt(0) >= 32 && character.charCodeAt(0) <= 126)).toBe(true);
  });
});
