import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  getGoogleWorkspaceLicenseChangeCatalogue,
  getGoogleWorkspaceUserById,
  getGoogleWorkspaceUserSecurity,
  listGmailDelegates,
  listGoogleWorkspaceUserGroupMemberships,
  listGoogleWorkspaceUserLicenses
} from "../../../api/client";
import { testCatalogue, testConnector, testGroups, testLicenses, testSecurity, testUser } from "./offboardingFixtures";
import {
  delegatesUnreadable,
  deriveDelegates,
  deriveGroups,
  deriveLicense,
  deriveOrgUnit,
  deriveSecurity,
  deriveSuspend,
  GROUP_PAGE_LIMIT,
  readDelegatesStep,
  readGroupsStep,
  readLicenseStep,
  readSecuritySteps,
  readUserSteps,
  settleDelegates
} from "./offboardingReads";
import { refusalReason } from "./offboardingRefusals";

vi.mock("../../../api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/client")>()),
  getGoogleWorkspaceLicenseChangeCatalogue: vi.fn(),
  getGoogleWorkspaceUserById: vi.fn(),
  getGoogleWorkspaceUserSecurity: vi.fn(),
  listGmailDelegates: vi.fn(),
  listGoogleWorkspaceUserGroupMemberships: vi.fn(),
  listGoogleWorkspaceUserLicenses: vi.fn()
}));

const signal = new AbortController().signal;
const token = { client_id: "app", display_text: "App", anonymous: false, native_app: false, scopes: [] };
const password = { code_id: 1, name: null, creation_time: null, last_time_used: null };

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue(testUser);
});

describe("delegates", () => {
  const list = { owner_primary_email: "Person@example.test", delegates: [] };

  it("is done only for an empty list of the right mailbox", () => {
    expect(deriveDelegates(testUser, list)).toMatchObject({ status: "done", items: [] });
    expect(deriveDelegates(testUser, { ...list, owner_primary_email: "x@example.test" }).status).toBe("unknown");
    expect(
      deriveDelegates(testUser, {
        ...list,
        delegates: [{ primary_email: "d@example.test", verification_status: "accepted" }]
      })
    ).toMatchObject({ status: "open", items: [{ label: "d@example.test" }] });
  });

  it.each([{ suspended: true }, { archived: true }, { is_mailbox_setup: false }])(
    "is blocked with an explanation, without a Gmail read, for %o",
    async (changes) => {
      vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue({ ...testUser, ...changes });
      const { step: state } = await readDelegatesStep("org-1", "user-1", signal);
      expect(state.status).toBe("blocked");
      expect(state.detail).toBeTruthy();
      expect(listGmailDelegates).not.toHaveBeenCalled();
    }
  );

  it("is unknown after a failed read", async () => {
    vi.mocked(listGmailDelegates).mockRejectedValue(new ApiError("x", 409, "gmail_user_ineligible"));
    expect(delegatesUnreadable(testUser)).toBeNull();
    expect(await readDelegatesStep("org-1", "user-1", signal)).toMatchObject({
      user: { id: "user-1" },
      step: { status: "unknown", readAt: null }
    });
  });

  it("does not accept the answer for another user", async () => {
    vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue({ ...testUser, id: "other" });
    expect(await readDelegatesStep("org-1", "user-1", signal)).toMatchObject({
      user: null,
      step: { status: "unknown" }
    });
    expect(listGmailDelegates).not.toHaveBeenCalled();
  });

  describe("proof from before the suspension", () => {
    const PROVEN = "2026-12-23T09:00:00.000Z";
    const found = {
      ...list,
      delegates: [{ primary_email: "d@example.test", verification_status: "accepted" as const }]
    };
    const suspended = { ...testUser, suspended: true };
    const blocked = (user: typeof testUser) => ({ user, step: delegatesUnreadable(user)! });
    const failed = async (user: typeof testUser | null) => {
      if (user) vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue(user);
      else vi.mocked(getGoogleWorkspaceUserById).mockRejectedValue(new TypeError("offline"));
      vi.mocked(listGmailDelegates).mockRejectedValue(new TypeError("offline"));
      return readDelegatesStep("org-1", "user-1", signal);
    };

    it("keeps the step done with the time and the limits of the earlier read", () => {
      const settled = settleDelegates(blocked(suspended), PROVEN, true);
      expect(settled).toMatchObject({ provenAt: PROVEN, step: { status: "done", readAt: PROVEN } });
      expect(settled.step.summary).toContain("before the account was suspended");
      expect(settled.step.detail).toContain("cannot be checked again now");
    });

    it("stays blocked without proof, and for an archived user", () => {
      expect(settleDelegates(blocked(suspended), null, true).step.status).toBe("blocked");
      expect(settleDelegates(blocked({ ...suspended, archived: true }), PROVEN, true)).toMatchObject({
        provenAt: null,
        step: { status: "blocked" }
      });
    });

    it("is replaced or dropped by every later read of an active account", async () => {
      const empty = deriveDelegates(testUser, list);
      expect(settleDelegates({ user: testUser, step: empty }, PROVEN, false).provenAt).toBe(empty.readAt);
      expect(
        settleDelegates({ user: testUser, step: deriveDelegates(testUser, found) }, PROVEN, false).provenAt
      ).toBeNull();
      expect(settleDelegates(await failed(testUser), PROVEN, false).provenAt).toBeNull();
      expect(settleDelegates(await failed(null), PROVEN, false).provenAt).toBeNull();
    });

    it("survives a failed user read of a suspended account, which itself is unknown", async () => {
      expect(settleDelegates(await failed(null), PROVEN, true)).toMatchObject({
        provenAt: PROVEN,
        step: { status: "unknown" }
      });
    });
  });
});

describe("suspension", () => {
  it("derives every account state", () => {
    expect(deriveSuspend(testUser).status).toBe("open");
    expect(deriveSuspend({ ...testUser, suspended: true, suspension_reason: "ADMIN" })).toMatchObject({
      status: "done",
      detail: null
    });
    expect(deriveSuspend({ ...testUser, suspended: true }).detail).toContain("Google may lift it");
    expect(deriveSuspend({ ...testUser, archived: true }).status).toBe("blocked");
    expect(deriveSuspend({ ...testUser, deletion_time: "2026-01-01T00:00:00Z" }).status).toBe("blocked");
  });

  it.each([
    { is_super_admin: true },
    { is_delegated_admin: true },
    { is_super_admin: null },
    { is_delegated_admin: null }
  ])("blocks a protected account %o", (changes) => {
    expect(deriveSuspend({ ...testUser, ...changes }).status).toBe("blocked");
    expect(deriveOrgUnit({ ...testUser, ...changes }, "/Staff").status).toBe("blocked");
  });
});

describe("organizational unit", () => {
  it("is done only when the unit differs from the first read", () => {
    expect(deriveOrgUnit(testUser, "/Staff")).toMatchObject({ status: "open", items: [] });
    expect(deriveOrgUnit(testUser, null).status).toBe("open");
    expect(deriveOrgUnit({ ...testUser, org_unit_path: "/Left" }, "/Staff").status).toBe("done");
    expect(deriveOrgUnit({ ...testUser, org_unit_path: null }, "/Staff").status).toBe("unknown");
  });

  it.each([{ archived: true }, { is_guest_user: true }, { is_guest_user: null }])(
    "blocks %o",
    (changes) => expect(deriveOrgUnit({ ...testUser, ...changes }, "/Staff").status).toBe("blocked")
  );

  it("is unknown together with the suspension when the user read fails", async () => {
    vi.mocked(getGoogleWorkspaceUserById).mockRejectedValue(new TypeError("offline"));
    const result = await readUserSteps("org-1", "user-1", "/Staff", signal);
    expect(result.user).toBeNull();
    expect(result.steps.map((state) => state.status)).toEqual(["unknown", "unknown"]);
  });

  it("does not accept the answer for another user", async () => {
    vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue({ ...testUser, id: "other", suspended: true });
    const result = await readUserSteps("org-1", "user-1", "/Staff", signal);
    expect(result.steps[0].status).toBe("unknown");
  });
});

describe("apps and app passwords", () => {
  const ok = { status: "ok", reason: null } as const;

  it("judges each section on its own", () => {
    const [apps, passwords] = deriveSecurity(
      testUser,
      testSecurity({
        oauth_tokens: { status: "unavailable", reason: "scope_missing", items: [], truncated: false }
      })
    );
    expect(apps).toMatchObject({ status: "unknown", readAt: null });
    expect(passwords.status).toBe("done");
  });

  it("never finishes a truncated section", () => {
    const states = deriveSecurity(
      testUser,
      testSecurity({
        oauth_tokens: { ...ok, items: [], truncated: true },
        app_passwords: { ...ok, items: [password], truncated: true }
      })
    );
    expect(states.map((state) => state.status)).toEqual(["unknown", "unknown"]);
  });

  it("shows remaining items as open, or blocked for an archived user", () => {
    const security = testSecurity({
      oauth_tokens: { ...ok, items: [token], truncated: false },
      app_passwords: { ...ok, items: [password], truncated: false }
    });
    expect(deriveSecurity(testUser, security).map((state) => state.status)).toEqual(["open", "open"]);
    expect(
      deriveSecurity({ ...testUser, archived: true }, security).map((state) => state.status)
    ).toEqual(["blocked", "blocked"]);
  });

  it("makes both unknown when the shared read fails", async () => {
    vi.mocked(getGoogleWorkspaceUserSecurity).mockRejectedValue(new ApiError("x", 503, "google_timeout"));
    const states = await readSecuritySteps("org-1", testUser, signal);
    expect(states.map((state) => state.status)).toEqual(["unknown", "unknown"]);
  });
});

describe("groups", () => {
  it("follows every page", async () => {
    vi.mocked(listGoogleWorkspaceUserGroupMemberships)
      .mockResolvedValueOnce(testGroups([], { next_page_token: "2" }))
      .mockResolvedValueOnce(testGroups(["g@example.test"]));
    const state = await readGroupsStep("org-1", testUser, signal);
    expect(state).toMatchObject({ status: "open", items: [{ label: "g@example.test" }] });
    expect(listGoogleWorkspaceUserGroupMemberships).toHaveBeenLastCalledWith(
      "org-1",
      "person@example.test",
      25,
      "2",
      signal
    );
  });

  it("is unknown at the page limit", async () => {
    let page = 0;
    vi.mocked(listGoogleWorkspaceUserGroupMemberships).mockImplementation(async () =>
      testGroups([], { next_page_token: `page-${++page}` })
    );
    expect((await readGroupsStep("org-1", testUser, signal)).status).toBe("unknown");
    expect(listGoogleWorkspaceUserGroupMemberships).toHaveBeenCalledTimes(GROUP_PAGE_LIMIT);
  });

  it("is unknown when Google repeats a page token", async () => {
    vi.mocked(listGoogleWorkspaceUserGroupMemberships).mockResolvedValue(
      testGroups([], { next_page_token: "same" })
    );
    expect((await readGroupsStep("org-1", testUser, signal)).status).toBe("unknown");
    expect(listGoogleWorkspaceUserGroupMemberships).toHaveBeenCalledTimes(2);
  });

  it("is unknown when a later page fails", async () => {
    vi.mocked(listGoogleWorkspaceUserGroupMemberships)
      .mockResolvedValueOnce(testGroups([], { next_page_token: "2" }))
      .mockRejectedValueOnce(new ApiError("x", 429, "google_rate_limited"));
    expect((await readGroupsStep("org-1", testUser, signal)).status).toBe("unknown");
  });

  it("is unknown when unverified, without pages or for another user", () => {
    expect(deriveGroups("user-1", [testGroups([], { verification_complete: false })], true).status).toBe("unknown");
    expect(deriveGroups("user-1", [], true).status).toBe("unknown");
    expect(deriveGroups("user-1", [testGroups([], { user_id: "other" })], true).status).toBe("unknown");
  });

  it("mentions omitted memberships on a finished step", () => {
    const state = deriveGroups(
      "user-1",
      [testGroups([], { omitted_external_count: 2, omitted_indirect_count: 1 })],
      true
    );
    expect(state.status).toBe("done");
    expect(state.detail).toContain("2 outside this organization and 1 indirect");
  });
});

describe("licenses", () => {
  const writable = testCatalogue(["Business", "Vault"]).products;

  it("is done with a caveat when a complete check finds nothing", () => {
    expect(deriveLicense(testUser, testLicenses(), writable)).toMatchObject({
      status: "done",
      summary: "No reviewed license is assigned.",
      detail: "Only the license products reviewed by WGASuite are checked."
    });
    const state = deriveLicense(testUser, testLicenses([], { unavailable_product_ids: ["x"] }), writable);
    expect(state.status).toBe("done");
    expect(state.summary).toBe("No license was found in the products that could be checked.");
    expect(state.detail).toContain("1 product is not available to this tenant or could not be read");
  });

  it("never finishes an incomplete or empty check", () => {
    expect(
      deriveLicense(testUser, testLicenses([], { incomplete: true, unchecked_sku_count: 2 }), writable).status
    ).toBe("unknown");
    expect(
      deriveLicense(testUser, testLicenses([], { unavailable_product_ids: ["a", "b", "c"] }), writable).status
    ).toBe("unknown");
  });

  it("is open, or blocked for protected users", () => {
    const inventory = testLicenses(["Business"]);
    expect(deriveLicense(testUser, inventory, writable).status).toBe("open");
    for (const changes of [{ is_super_admin: null }, { archived: true }, { is_guest_user: true }]) {
      expect(deriveLicense({ ...testUser, ...changes }, inventory, writable).status).toBe("blocked");
    }
  });

  it("names the licenses that can be removed only in the Google Admin console", () => {
    const blocked = deriveLicense(testUser, testLicenses(["Archived"]), writable);
    expect(blocked.status).toBe("blocked");
    expect(blocked.detail).toBe("WGASuite cannot remove Archived. Do that in the Google Admin console.");
    const mixed = deriveLicense(testUser, testLicenses(["Business", "Gemini"]), writable);
    expect(mixed.status).toBe("open");
    expect(mixed.detail).toContain("cannot remove Gemini.");
    expect(mixed.detail).not.toContain("Business");
  });

  it("does not claim that a license can be removed when that could not be read", async () => {
    vi.mocked(listGoogleWorkspaceUserLicenses).mockResolvedValue(testLicenses(["Business"]));
    vi.mocked(getGoogleWorkspaceLicenseChangeCatalogue).mockRejectedValue(new TypeError("offline"));
    expect(await readLicenseStep("org-1", testUser, signal)).toMatchObject({
      status: "unknown",
      summary: "1 license is still assigned.",
      detail: expect.stringContaining("could not check which licenses it can remove")
    });
  });

  it("is unknown after a failed read", async () => {
    vi.mocked(listGoogleWorkspaceUserLicenses).mockRejectedValue(new ApiError("x", 403));
    expect((await readLicenseStep("org-1", testUser, signal)).status).toBe("unknown");
  });
});

describe("refusals", () => {
  const context = { connectorConfig: testConnector, actorEmail: "Me@example.test", isPlatformAdmin: false };
  const steps = ["suspend", "apps", "app_passwords", "org_unit", "license"] as const;
  const refused = (user: typeof testUser, other = context) =>
    steps.filter((id) => refusalReason(id, user, other) !== null);

  it("refuses nothing for an ordinary user", () => expect(refused(testUser)).toEqual([]));

  it("protects the account of the connection, the service identity and the administrator's own account", () => {
    const connectorConfig = { ...testConnector, service_account_email: "service@example.test" };
    for (const [email, words] of [
      ["admin@example.test", "connects to Google through this administrator account"],
      ["me@example.test", "your own account"],
      ["service@example.test", "service identity"]
    ]) {
      const user = { ...testUser, aliases: [email] };
      const all = { ...context, connectorConfig, isPlatformAdmin: true };
      expect(refused(user, all)).toEqual(steps);
      expect(refusalReason("license", user, all)).toContain(words);
    }
  });

  it("leaves the apps of an administrator to a platform administrator only", () => {
    const admin = { ...testUser, is_delegated_admin: true };
    expect(refused(admin)).toEqual(steps);
    expect(refusalReason("apps", admin, context)).toContain("platform administrator");
    expect(refused(admin, { ...context, isPlatformAdmin: true })).toEqual(["suspend", "org_unit", "license"]);
  });

  it("refuses everything but the suspension for a guest", () => {
    for (const is_guest_user of [true, null]) {
      expect(refused({ ...testUser, is_guest_user })).toEqual(["apps", "app_passwords", "org_unit", "license"]);
    }
  });
});
