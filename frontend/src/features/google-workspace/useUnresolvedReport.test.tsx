import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type { ConnectorConfig, GoogleWorkspaceUser } from "../../types";
import { MailboxDelegates } from "./MailboxDelegates";
import {
  testConnector,
  testGroups,
  testLicenses,
  testSecurity,
  testUser
} from "./offboarding/offboardingFixtures";
import { UserGroupRemoval } from "./UserGroupRemoval";
import { UserLicenses } from "./UserLicenses";
import { UserOrgUnitMove } from "./UserOrgUnitMove";
import { UserSecurity } from "./UserSecurity";
import { UserStatusManagement } from "./UserStatusManagement";

const api = vi.hoisted(() => ({
  listGmailDelegates: vi.fn(),
  previewGmailDelegateChange: vi.fn(),
  executeGmailDelegateChange: vi.fn(),
  reconcileGmailDelegateChange: vi.fn(),
  previewGoogleWorkspaceUserStatusChange: vi.fn(),
  executeGoogleWorkspaceUserStatusChange: vi.fn(),
  reconcileGoogleWorkspaceUserStatusChange: vi.fn(),
  listGoogleWorkspaceOrganizationalUnits: vi.fn(),
  previewGoogleWorkspaceUserOrgUnitMove: vi.fn(),
  executeGoogleWorkspaceUserOrgUnitMove: vi.fn(),
  reconcileGoogleWorkspaceUserOrgUnitMove: vi.fn(),
  getGoogleWorkspaceUserSecurity: vi.fn(),
  reauthenticateGoogleWorkspaceUserSecurityWrite: vi.fn(),
  previewGoogleWorkspaceUserSecurityWrite: vi.fn(),
  executeGoogleWorkspaceUserSecurityWrite: vi.fn(),
  reconcileGoogleWorkspaceUserSecurityWrite: vi.fn(),
  listGoogleWorkspaceUserGroupMemberships: vi.fn(),
  previewGroupMembershipChange: vi.fn(),
  executeGroupMembershipChange: vi.fn(),
  reconcileGroupMembershipChange: vi.fn(),
  listGoogleWorkspaceUserLicenses: vi.fn(),
  getGoogleWorkspaceLicenseChangeCatalogue: vi.fn(),
  reauthenticateGoogleWorkspaceLicenseChange: vi.fn(),
  previewGoogleWorkspaceLicenseChange: vi.fn(),
  executeGoogleWorkspaceLicenseChange: vi.fn(),
  reconcileGoogleWorkspaceLicenseChange: vi.fn()
}));

vi.mock("../../api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/client")>()),
  ...api
}));

type Events = ReturnType<typeof userEvent.setup>;
type Report = ((unresolved: boolean) => void) | undefined;

interface PanelCase {
  element: (user: GoogleWorkspaceUser, report: Report) => ReactElement;
  /** Everything up to and including the button that submits the change. */
  submit: (events: Events) => Promise<void>;
  execute: ReturnType<typeof vi.fn>;
  reconcile: ReturnType<typeof vi.fn>;
}

const TOKEN = "confirmation-token-1234567890";
const EXPIRES = "2099-01-01T00:00:00Z";
const shared = { organizationId: "org-1", canMutate: true };
const parent = {
  connectorConfig: testConnector as ConnectorConfig,
  onRefresh: async () => undefined,
  onChangeResolved: () => undefined
};
const click = async (events: Events, name: string | RegExp) =>
  events.click(await screen.findByRole("button", { name }));

const cases: Record<string, PanelCase> = {
  MailboxDelegates: {
    element: (user, report) => (
      <MailboxDelegates {...shared} owner={user} removeOnly onUnresolvedChange={report} />
    ),
    submit: async (events) => {
      await click(events, "Remove");
      await click(events, "Revoke access");
    },
    execute: api.executeGmailDelegateChange,
    reconcile: api.reconcileGmailDelegateChange
  },
  UserStatusManagement: {
    element: (user, report) => (
      <UserStatusManagement {...shared} {...parent} user={user} onUnresolvedChange={report} />
    ),
    submit: async (events) => {
      await click(events, "Suspend user");
      await events.click(await screen.findByRole("checkbox"));
      await click(events, "Confirm suspension");
    },
    execute: api.executeGoogleWorkspaceUserStatusChange,
    reconcile: api.reconcileGoogleWorkspaceUserStatusChange
  },
  UserSecurity: {
    element: (user, report) => (
      <UserSecurity organizationId="org-1" user={user} sections="apps" onUnresolvedChange={report} />
    ),
    submit: async (events) => {
      await click(events, "Load connected apps");
      await click(events, "Revoke App");
      await events.type(screen.getByLabelText("Your WGASuite password"), "fictional");
      await click(events, "Reauthenticate and review");
      await events.type(await screen.findByLabelText("Type “REVOKE” to confirm"), "REVOKE");
      await click(events, "Revoke access once");
    },
    execute: api.executeGoogleWorkspaceUserSecurityWrite,
    reconcile: api.reconcileGoogleWorkspaceUserSecurityWrite
  },
  UserGroupRemoval: {
    element: (user, report) => <UserGroupRemoval {...shared} user={user} onUnresolvedChange={report} />,
    submit: async (events) => {
      await click(events, "Remove from g@example.test");
      await click(events, "Confirm remove");
    },
    execute: api.executeGroupMembershipChange,
    reconcile: api.reconcileGroupMembershipChange
  },
  UserOrgUnitMove: {
    element: (user, report) => (
      <UserOrgUnitMove {...shared} {...parent} user={user} onUnresolvedChange={report} />
    ),
    submit: async (events) => {
      await click(events, /Move to Organizational Unit/);
      await events.click(await screen.findByRole("treeitem", { name: /Left/ }));
      await click(events, "Review move");
      await events.click(await screen.findByRole("checkbox"));
      await click(events, "Confirm move");
    },
    execute: api.executeGoogleWorkspaceUserOrgUnitMove,
    reconcile: api.reconcileGoogleWorkspaceUserOrgUnitMove
  },
  UserLicenses: {
    element: (user, report) => (
      <UserLicenses {...shared} user={user} removeOnly onUnresolvedChange={report} />
    ),
    submit: async (events) => {
      await click(events, "Load licenses");
      const remove = await screen.findByRole("button", { name: "Remove Business" });
      await waitFor(() => expect(remove).toBeEnabled());
      await events.click(remove);
      await events.click(screen.getByRole("checkbox"));
      await events.type(screen.getByLabelText("Your WGASuite password"), "fictional");
      await click(events, "Reauthenticate and review");
      await events.type(await screen.findByLabelText("Type “REMOVE” to confirm"), "REMOVE");
      await click(events, "Remove license once");
    },
    execute: api.executeGoogleWorkspaceLicenseChange,
    reconcile: api.reconcileGoogleWorkspaceLicenseChange
  }
};

function deferred() {
  let resolve!: (value: unknown) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  vi.resetAllMocks();
  const grant = { reauthentication_token: "reauthentication-token", expires_at: EXPIRES };
  api.listGmailDelegates.mockResolvedValue({
    owner_primary_email: testUser.primary_email,
    delegates: [{ primary_email: "d@example.test", verification_status: "accepted" }]
  });
  api.previewGmailDelegateChange.mockResolvedValue({
    operation: "remove",
    owner_primary_email: testUser.primary_email,
    delegate_primary_email: "d@example.test",
    confirmation_token: TOKEN,
    effect: "Effect."
  });
  api.previewGoogleWorkspaceUserStatusChange.mockResolvedValue({
    operation: "suspend",
    target_google_id: testUser.id,
    target_primary_email: testUser.primary_email,
    confirmation_token: TOKEN,
    effect: "Effect."
  });
  const unit = { description: null, read_only: true, user_move_protected: false, children: [] };
  api.listGoogleWorkspaceOrganizationalUnits.mockResolvedValue({
    total: 1,
    roots: [{ ...unit, id: "left", name: "Left", path: "/Left", parent_id: null, parent_path: null }]
  });
  api.previewGoogleWorkspaceUserOrgUnitMove.mockResolvedValue({
    target_google_id: testUser.id,
    target_primary_email: testUser.primary_email,
    source_org_unit_path: "/Staff",
    destination_org_unit_path: "/Left",
    confirmation_token: TOKEN,
    effect: "Effect."
  });
  api.getGoogleWorkspaceUserSecurity.mockResolvedValue(
    testSecurity({
      oauth_tokens: {
        status: "ok",
        reason: null,
        truncated: false,
        items: [{ client_id: "app", display_text: "App", anonymous: false, native_app: false, scopes: [] }]
      }
    })
  );
  api.reauthenticateGoogleWorkspaceUserSecurityWrite.mockResolvedValue(grant);
  api.previewGoogleWorkspaceUserSecurityWrite.mockResolvedValue({
    operation: "oauth_app_revoke",
    primary_email: testUser.primary_email,
    item_key: "app",
    item_label: "App",
    scopes: [],
    typed_confirmation: "REVOKE",
    confirmation_token: TOKEN,
    expires_at: EXPIRES,
    effect: "Effect.",
    impact_warnings: []
  });
  api.listGoogleWorkspaceUserGroupMemberships.mockResolvedValue(testGroups(["g@example.test"]));
  api.previewGroupMembershipChange.mockResolvedValue({
    operation: "remove",
    group_primary_email: "g@example.test",
    member_primary_email: testUser.primary_email,
    member_role: "MEMBER",
    confirmation_token: TOKEN,
    expires_at: EXPIRES,
    effect: "Effect."
  });
  api.listGoogleWorkspaceUserLicenses.mockResolvedValue(testLicenses(["Business"]));
  api.getGoogleWorkspaceLicenseChangeCatalogue.mockResolvedValue({
    products: [
      { product_id: "product", product_name: "Workspace", skus: [{ sku_id: "Business", sku_name: "Business" }] }
    ]
  });
  api.reauthenticateGoogleWorkspaceLicenseChange.mockResolvedValue(grant);
  api.previewGoogleWorkspaceLicenseChange.mockResolvedValue({
    operation: "license_remove",
    target_google_id: testUser.id,
    primary_email: testUser.primary_email,
    product_id: "product",
    product_name: "Workspace",
    sku_id: "Business",
    sku_name: "Business",
    new_sku_id: null,
    new_sku_name: null,
    typed_confirmation: "REMOVE",
    confirmation_token: TOKEN,
    expires_at: EXPIRES,
    effect: "Effect.",
    impact_warnings: []
  });
});

describe.each(Object.entries(cases))("unresolved changes of %s", (_name, panel) => {
  async function submitChange() {
    const answer = deferred();
    panel.execute.mockReturnValue(answer.promise);
    const report = vi.fn();
    const events = userEvent.setup();
    const view = render(panel.element(testUser, report));
    await panel.submit(events);
    expect(panel.execute).toHaveBeenCalledTimes(1);
    // Already while it is running, and not before it was submitted.
    expect(report.mock.calls).toEqual([[true]]);
    return { answer, report, events, view };
  }

  it("ends with the confirmation", async () => {
    const { answer, report } = await submitChange();
    await act(async () => answer.resolve({ message: "Applied." }));
    expect(report.mock.calls).toEqual([[true], [false]]);
  });

  it("ends with a definite refusal", async () => {
    const { answer, report } = await submitChange();
    await act(async () => answer.reject(new ApiError("Refused.", 409, "some_refusal")));
    expect(report.mock.calls).toEqual([[true], [false]]);
  });

  it("lasts after a lost answer until it is given up", async () => {
    const { answer, report, events } = await submitChange();
    await act(async () => answer.reject(new TypeError("Failed to fetch")));
    expect(report.mock.calls).toEqual([[true]]);
    await click(events, "I have checked this change");
    expect(report.mock.calls).toEqual([[true], [false]]);
    expect(panel.execute).toHaveBeenCalledTimes(1);
  });

  it("lasts while the reconciliation is inconclusive, and ends for another user", async () => {
    panel.reconcile.mockResolvedValue({ status: "unknown", correlation_id: "reference", message: "Unknown." });
    const { answer, report, view } = await submitChange();
    await act(async () =>
      answer.reject(
        new ApiError("Timeout.", 504, "google_timeout", {
          reconciliationAvailable: true,
          correlationId: "reference"
        })
      )
    );
    expect(panel.reconcile).toHaveBeenCalledTimes(1);
    expect(report.mock.calls).toEqual([[true]]);
    await act(async () => view.rerender(panel.element({ ...testUser, id: "user-2" }, report)));
    expect(report.mock.calls).toEqual([[true], [false]]);
  });

  it("ends when the panel unmounts", async () => {
    const { report, view } = await submitChange();
    view.unmount();
    expect(report.mock.calls).toEqual([[true], [false]]);
  });

  it("shows nothing new on a page that does not ask for it", async () => {
    panel.execute.mockRejectedValue(new TypeError("Failed to fetch"));
    render(panel.element(testUser, undefined));
    await panel.submit(userEvent.setup());
    await waitFor(() => expect(panel.execute).toHaveBeenCalledTimes(1));
    expect(screen.queryByText("The last change was not confirmed")).not.toBeInTheDocument();
  });
});

it("gives both open security panels their own IDs", () => {
  const { container } = render(
    <>
      <UserSecurity organizationId="org-1" user={testUser} sections="apps" />
      <UserSecurity organizationId="org-1" user={testUser} sections="app_passwords" />
    </>
  );
  const ids = [...container.querySelectorAll("[id]")].map((element) => element.id);
  expect(ids.length).toBeGreaterThanOrEqual(2);
  expect(new Set(ids).size).toBe(ids.length);
});
