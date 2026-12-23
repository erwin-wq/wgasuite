import { afterEach, describe, expect, it, vi } from "vitest";

import {
  getCurrentUser,
  getStoredAuthToken,
  previewGoogleWorkspaceUserDelete,
  previewGoogleWorkspaceUserUndelete,
  reauthenticateGoogleWorkspaceUserDelete,
  previewGoogleWorkspaceUserPassword,
  reauthenticateGoogleWorkspaceUserPassword,
  reauthenticateGoogleWorkspaceUserUndelete,
  resolveGoogleWorkspaceUserUnresolvedChange,
  resolveUnknownGoogleWorkspaceGroupAlias,
  resolveUnknownGoogleWorkspaceUserChange,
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

  const lifecycleCalls: Array<[string, string, () => Promise<unknown>]> = [
    [
      "delete reauthentication",
      "google_user_delete_reauthentication_failed",
      () => reauthenticateGoogleWorkspaceUserDelete("organization-1", "user-1", "incorrect-local-password")
    ],
    [
      "delete preview",
      "google_user_delete_reauthentication_required",
      () => previewGoogleWorkspaceUserDelete("organization-1", {
        target_google_id: "user-1",
        reason: "offboarding",
        data_impact_acknowledged: true,
        reauthentication_token: "stale-reauthentication-token"
      })
    ],
    [
      "restore reauthentication",
      "google_user_undelete_reauthentication_failed",
      () => reauthenticateGoogleWorkspaceUserUndelete(
        "organization-1",
        { target_google_id: "user-1", primary_email: "casey@example.test" },
        "incorrect-local-password"
      )
    ],
    [
      "restore preview",
      "google_user_undelete_reauthentication_required",
      () => previewGoogleWorkspaceUserUndelete("organization-1", {
        target_google_id: "user-1",
        primary_email: "casey@example.test",
        org_unit_id: "id:returners",
        reason: "deleted_in_error",
        restore_limits_acknowledged: true,
        reauthentication_token: "stale-reauthentication-token"
      })
    ]
  ];

  for (const [label, code, call] of lifecycleCalls) {
    it(`preserves the session and bypasses caches when the ${label} rejects reauthentication`, async () => {
      setStoredAuthToken("current-session-token");
      const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({
        detail: { code, message: "Recent reauthentication failed." }
      }), { status: 401, headers: { "Content-Type": "application/json" } }));
      vi.stubGlobal("fetch", fetchMock);

      await expect(call()).rejects.toMatchObject({ status: 401, code });

      expect(getStoredAuthToken()).toBe("current-session-token");
      expect(fetchMock).toHaveBeenCalledTimes(1);
      const init = fetchMock.mock.calls[0][1] as RequestInit & { preserveAuthOnUnauthorized?: unknown };
      expect(init.cache).toBe("no-store");
      expect(init).not.toHaveProperty("preserveAuthOnUnauthorized");
    });
  }

  it("sends the unresolved-change resolution with the fixed acknowledgement and no cache", async () => {
    setStoredAuthToken("current-session-token");
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ final_status: "failed" }), {
      status: 200,
      headers: { "Content-Type": "application/json" }
    }));
    vi.stubGlobal("fetch", fetchMock);

    await resolveGoogleWorkspaceUserUnresolvedChange("organization-1", "correlation-1");

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toMatch(/\/organizations\/organization-1\/google-workspace\/users\/unresolved-changes\/resolve$/);
    expect(init.cache).toBe("no-store");
    expect(JSON.parse(String(init.body))).toEqual({
      correlation_id: "correlation-1",
      typed_acknowledgement: "ACKNOWLEDGE UNKNOWN"
    });
  });

  it("sends the user change unknown resolution by correlation ID with the fixed acknowledgement", async () => {
    setStoredAuthToken("current-session-token");
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ status: "observed_unattributed" }), {
      status: 200,
      headers: { "Content-Type": "application/json" }
    }));
    vi.stubGlobal("fetch", fetchMock);

    await resolveUnknownGoogleWorkspaceUserChange("organization-1", "correlation-1");

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toMatch(/\/organizations\/organization-1\/google-workspace\/users\/changes\/resolve-unknown$/);
    expect(init.method).toBe("POST");
    expect(init.cache).toBe("no-store");
    expect(JSON.parse(String(init.body))).toEqual({
      correlation_id: "correlation-1",
      typed_acknowledgement: "ACKNOWLEDGE UNKNOWN"
    });
  });

  it("sends the group alias unknown resolution by correlation ID with the fixed acknowledgement", async () => {
    setStoredAuthToken("current-session-token");
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ status: "observed_not_applied" }), {
      status: 200,
      headers: { "Content-Type": "application/json" }
    }));
    vi.stubGlobal("fetch", fetchMock);

    await resolveUnknownGoogleWorkspaceGroupAlias("organization-1", "correlation-1");

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toMatch(/\/organizations\/organization-1\/google-workspace\/groups\/aliases\/resolve-unknown$/);
    expect(init.method).toBe("POST");
    expect(init.cache).toBe("no-store");
    expect(JSON.parse(String(init.body))).toEqual({
      correlation_id: "correlation-1",
      typed_acknowledgement: "RESOLVE UNKNOWN"
    });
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
