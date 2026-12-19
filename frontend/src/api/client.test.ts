import { afterEach, describe, expect, it, vi } from "vitest";

import {
  getCurrentUser,
  getStoredAuthToken,
  previewGoogleWorkspaceUserPassword,
  reauthenticateGoogleWorkspaceUserPassword,
  setStoredAuthToken
} from "./client";

describe("API authentication handling", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    window.localStorage.clear();
  });

  it("preserves the authenticated session after a rejected recent-reauthentication password", async () => {
    setStoredAuthToken("current-session-token");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: {
        code: "google_user_password_reauthentication_failed",
        message: "Recent reauthentication failed."
      }
    }), { status: 401, headers: { "Content-Type": "application/json" } })));

    await expect(reauthenticateGoogleWorkspaceUserPassword(
      "organization-1",
      "user-1",
      "password_reset",
      "incorrect-local-password"
    )).rejects.toMatchObject({ status: 401 });

    expect(getStoredAuthToken()).toBe("current-session-token");
  });

  it("preserves the session when a password preview needs a fresh reauthentication grant", async () => {
    setStoredAuthToken("current-session-token");
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: {
        code: "google_user_password_reauthentication_required",
        message: "Recent reauthentication is required."
      }
    }), { status: 401, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(previewGoogleWorkspaceUserPassword("organization-1", {
      target_google_id: "user-1",
      operation: "password_reset",
      reason: "account_recovery",
      change_password_at_next_login: true,
      reauthentication_token: "expired-grant"
    })).rejects.toMatchObject({ status: 401 });

    expect(getStoredAuthToken()).toBe("current-session-token");
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/google-workspace/users/password/preview"),
      expect.objectContaining({ cache: "no-store" })
    );
  });

  it("still clears the session for ordinary endpoint authentication failures", async () => {
    setStoredAuthToken("expired-session-token");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: "Not authenticated."
    }), { status: 401, headers: { "Content-Type": "application/json" } })));

    await expect(getCurrentUser()).rejects.toMatchObject({ status: 401 });
    expect(getStoredAuthToken()).toBeNull();
  });
});
