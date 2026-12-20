import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, getGoogleWorkspaceUserSecurity } from "../../api/client";
import type { GoogleWorkspaceUser, GoogleWorkspaceUserSecurity } from "../../types";
import { DIRECTORY_USER_SECURITY_SCOPE } from "./scopes";
import { UserSecurity } from "./UserSecurity";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, getGoogleWorkspaceUserSecurity: vi.fn() };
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

const overview: GoogleWorkspaceUserSecurity = {
  user: { id: selectedUser.id, primary_email: selectedUser.primary_email, display_name: "Selected User" },
  two_step_verification: { status: "ok", reason: null, enrolled: true, enforced: false },
  oauth_tokens: {
    status: "ok",
    reason: null,
    truncated: false,
    items: [
      {
        client_id: "123-fictional.apps.googleusercontent.com",
        display_text: "Fictional Calendar Sync",
        anonymous: false,
        native_app: false,
        scopes: ["https://www.googleapis.com/auth/calendar.readonly", "openid"]
      }
    ]
  },
  app_passwords: {
    status: "ok",
    reason: null,
    truncated: false,
    items: [{ code_id: 42, name: "Fictional mail client", creation_time: "2026-01-01T00:00:00Z", last_time_used: null }]
  },
  backup_codes: { status: "ok", reason: null, available_count: 7 },
  required_scope: DIRECTORY_USER_SECURITY_SCOPE,
  google_request_count: 3,
  read_only: true
};

describe("UserSecurity", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getGoogleWorkspaceUserSecurity).mockResolvedValue(overview);
  });

  it("loads the verified user's security state on demand by immutable ID", async () => {
    const user = userEvent.setup();
    render(<UserSecurity organizationId="organization-1" user={selectedUser} />);

    expect(getGoogleWorkspaceUserSecurity).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Load security" }));

    expect(await screen.findByText("2SV enrolled")).toBeVisible();
    expect(screen.getByText("2SV not enforced")).toBeVisible();
    expect(getGoogleWorkspaceUserSecurity).toHaveBeenCalledWith("organization-1", selectedUser.id, expect.any(AbortSignal));

    const apps = screen.getByRole("table", { name: "Connected apps" });
    expect(within(apps).getByText("Fictional Calendar Sync")).toBeVisible();
    expect(within(apps).getByText("Web app")).toBeVisible();
    const scopes = within(apps).getByText("2 scopes");
    expect(within(apps).getByText("openid")).not.toBeVisible();
    await user.click(scopes);
    expect(within(apps).getByText("openid")).toBeVisible();

    const passwords = screen.getByRole("table", { name: "App passwords" });
    expect(within(passwords).getByText("Fictional mail client")).toBeVisible();
    expect(within(passwords).getByText("Never")).toBeVisible();
    expect(screen.getByText(/7 backup codes available/)).toBeVisible();
    expect(screen.getByText(/Code values are never shown/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Refresh security" })).toBeEnabled();
  });

  it("shows empty states for users without apps, passwords or codes", async () => {
    const user = userEvent.setup();
    vi.mocked(getGoogleWorkspaceUserSecurity).mockResolvedValue({
      ...overview,
      two_step_verification: { status: "ok", reason: null, enrolled: false, enforced: true },
      oauth_tokens: { ...overview.oauth_tokens, items: [] },
      app_passwords: { ...overview.app_passwords, items: [] },
      backup_codes: { status: "ok", reason: null, available_count: 0 }
    });
    render(<UserSecurity organizationId="organization-1" user={selectedUser} />);
    await user.click(screen.getByRole("button", { name: "Load security" }));

    expect(await screen.findByText("2SV not enrolled")).toBeVisible();
    expect(screen.getByText("2SV enforced")).toBeVisible();
    expect(screen.getByText("No connected apps")).toBeVisible();
    expect(screen.getByText("No app passwords")).toBeVisible();
    expect(screen.getByText(/No backup codes available/)).toBeVisible();
  });

  it("explains a missing security scope per section while other sections still render", async () => {
    const user = userEvent.setup();
    const missing = { status: "unavailable" as const, reason: "scope_missing" as const };
    vi.mocked(getGoogleWorkspaceUserSecurity).mockResolvedValue({
      ...overview,
      oauth_tokens: { ...missing, items: [], truncated: false },
      app_passwords: { ...missing, items: [], truncated: false },
      backup_codes: { ...missing, available_count: null }
    });
    render(<UserSecurity organizationId="organization-1" user={selectedUser} />);
    await user.click(screen.getByRole("button", { name: "Load security" }));

    expect(await screen.findByText("2SV enrolled")).toBeVisible();
    for (const title of ["Connected apps unavailable", "App passwords unavailable", "Backup codes unavailable"]) {
      expect(screen.getByText(title)).toBeVisible();
    }
    expect(screen.getAllByText(/Scope not granted/)[0]).toHaveTextContent(DIRECTORY_USER_SECURITY_SCOPE);
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("shows a distinct message for other per-section failures", async () => {
    const user = userEvent.setup();
    vi.mocked(getGoogleWorkspaceUserSecurity).mockResolvedValue({
      ...overview,
      app_passwords: { status: "unavailable", reason: "rate_limited", items: [], truncated: false }
    });
    render(<UserSecurity organizationId="organization-1" user={selectedUser} />);
    await user.click(screen.getByRole("button", { name: "Load security" }));

    expect(await screen.findByText("App passwords unavailable")).toBeVisible();
    expect(screen.getByText(/rate-limited/)).toBeVisible();
    expect(screen.getByRole("table", { name: "Connected apps" })).toBeVisible();
  });

  it("shows a recoverable error when the whole request fails", async () => {
    const user = userEvent.setup();
    vi.mocked(getGoogleWorkspaceUserSecurity).mockRejectedValueOnce(new ApiError("raw", 404, "google_user_not_found"));
    render(<UserSecurity organizationId="organization-1" user={selectedUser} />);
    await user.click(screen.getByRole("button", { name: "Load security" }));

    expect(await screen.findByRole("heading", { name: "Security unavailable" })).toBeVisible();
    expect(screen.getByText(/no longer returns this user/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("2SV enrolled")).toBeVisible();
  });
});
