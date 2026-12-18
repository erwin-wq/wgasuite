import { afterEach, describe, expect, it, vi } from "vitest";

import {
  getCurrentUser,
  getStoredAuthToken,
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

  it("still clears the session for ordinary endpoint authentication failures", async () => {
    setStoredAuthToken("expired-session-token");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: "Not authenticated."
    }), { status: 401, headers: { "Content-Type": "application/json" } })));

    await expect(getCurrentUser()).rejects.toMatchObject({ status: 401 });
    expect(getStoredAuthToken()).toBeNull();
  });
});
