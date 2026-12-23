import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as client from "../../../api/client";
import type { GoogleWorkspaceUser } from "../../../types";
import { OffboardingAssistant } from "./OffboardingAssistant";
import { OFFBOARDING_PROGRESS_KEY } from "./offboardingContract";
import {
  testCatalogue,
  testConnector,
  testGroups,
  testLicenses,
  testSecurity,
  testUser
} from "./offboardingFixtures";

/** The page with its real panels and report; only the API client is replaced. */
vi.mock("../../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../api/client")>();
  return Object.fromEntries(
    Object.entries(actual).map(([name, value]) => [
      name,
      typeof value === "function" && name !== "ApiError" ? vi.fn() : value
    ])
  );
});

const api = vi.mocked(client);
const CORRELATION = "11111111-1111-4111-8111-111111111111";
const EXPIRES = "2099-01-01T00:00:00Z";
const suspended: GoogleWorkspaceUser = { ...testUser, suspended: true, suspension_reason: "ADMIN" };

const lostAnswer = () =>
  new client.ApiError("timeout", 504, "google_timeout", {
    reconciliationAvailable: true,
    correlationId: CORRELATION
  });

function resolution(operation: "suspend" | "user_orgunit_move") {
  return {
    correlation_id: CORRELATION,
    operation,
    target_google_id: "user-1",
    target_primary_email: testUser.primary_email,
    status: "observed_unattributed",
    observed_state: "requested_state",
    previous_status: "unknown",
    resolved_by_original_actor: true,
    message: "Google shows the requested state."
  } as const;
}

function unit(id: string, path: string) {
  return {
    id,
    name: path.slice(1),
    description: null,
    path,
    parent_id: null,
    parent_path: "/",
    read_only: true as const,
    user_move_protected: false,
    children: []
  };
}

const movePreview = {
  organization_id: "org-1",
  customer_id: "customer-1",
  target_google_id: "user-1",
  target_primary_email: testUser.primary_email,
  source_org_unit_path: "/Staff",
  destination_org_unit_id: "id:left",
  destination_org_unit_path: "/Left",
  confirmation_token: "move-token",
  expires_at: EXPIRES,
  effect: "Policies may change."
};

const suspendPreview = {
  operation: "suspend" as const,
  organization_id: "org-1",
  customer_id: "customer-1",
  target_google_id: "user-1",
  target_primary_email: testUser.primary_email,
  previous_suspended: false,
  requested_suspended: true,
  confirmation_token: "suspend-token",
  expires_at: EXPIRES,
  effect: "Suspends the user."
};

const card = (name: RegExp) => within(screen.getByRole("article", { name }));
const suspendCard = () => card(/Suspend the account/);
const unitCard = () => card(/6\. Organizational unit/);
const licenseCard = () => card(/7\. Licenses/);
const report = () => within(screen.getByRole("article", { name: "Offboarding report" }));
const badge = (name: RegExp) =>
  screen.getByRole("article", { name }).querySelector(".offboarding-step__heading .ui-badge");

async function openPage(user = testUser, overrides = {}) {
  api.lookupGoogleWorkspaceUser.mockResolvedValue(user);
  api.getGoogleWorkspaceUserById.mockResolvedValue(user);
  const onOpenGroup = vi.fn();
  render(
    <OffboardingAssistant
      organizationId="org-1"
      organizationName="Example"
      connectorConfig={testConnector}
      canManage
      actorEmail="me@example.test"
      isPlatformAdmin={false}
      onOpenGroup={onOpenGroup}
      {...overrides}
    />
  );
  const events = userEvent.setup();
  await events.type(screen.getByLabelText(/Address of the user who is leaving/), user.primary_email);
  await events.click(screen.getByRole("button", { name: "Look up user" }));
  await screen.findByRole("heading", { name: "Example Person" });
  await waitFor(() => expect(screen.getByRole("button", { name: "Print report" })).toBeEnabled());
  return { events, onOpenGroup };
}

type Events = Awaited<ReturnType<typeof openPage>>["events"];

const show = (events: Events, title: string) =>
  events.click(screen.getByRole("button", { name: `Show actions for ${title}` }));

async function submitSuspension(events: Events) {
  await show(events, "Suspend the account");
  await events.click(suspendCard().getByRole("button", { name: "Suspend user" }));
  await events.click(await suspendCard().findByRole("checkbox"));
  await events.click(suspendCard().getByRole("button", { name: "Confirm suspension" }));
}

async function submitMove(events: Events) {
  await show(events, "Organizational unit");
  await events.click(unitCard().getByRole("button", { name: "Move to Organizational Unit" }));
  await events.click(await unitCard().findByRole("treeitem", { name: /Left/ }));
  await events.click(unitCard().getByRole("button", { name: "Review move" }));
  await events.click(await unitCard().findByRole("checkbox"));
  await events.click(unitCard().getByRole("button", { name: "Confirm move" }));
}

beforeEach(() => {
  vi.resetAllMocks();
  window.sessionStorage.clear();
  // A call that is not mocked below must never reach a network.
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("unexpected request")));
  api.getGoogleWorkspaceUserSecurity.mockResolvedValue(testSecurity());
  api.listGmailDelegates.mockResolvedValue({ owner_primary_email: testUser.primary_email, delegates: [] });
  api.listGoogleWorkspaceUserGroupMemberships.mockResolvedValue(testGroups());
  api.listGoogleWorkspaceUserLicenses.mockResolvedValue(testLicenses());
  api.getGoogleWorkspaceLicenseChangeCatalogue.mockResolvedValue(testCatalogue());
  api.listGoogleWorkspaceOrganizationalUnits.mockResolvedValue({
    total: 2,
    roots: [unit("id:staff", "/Staff"), unit("id:left", "/Left")]
  });
  api.previewGoogleWorkspaceUserStatusChange.mockResolvedValue(suspendPreview);
  api.previewGoogleWorkspaceUserOrgUnitMove.mockResolvedValue(movePreview);
  api.executeGoogleWorkspaceUserStatusChange.mockRejectedValue(lostAnswer());
  api.executeGoogleWorkspaceUserOrgUnitMove.mockRejectedValue(lostAnswer());
  api.reconcileGoogleWorkspaceUserStatusChange.mockRejectedValue(new client.ApiError("x", 409, "expired"));
  api.reconcileGoogleWorkspaceUserOrgUnitMove.mockRejectedValue(new client.ApiError("x", 409, "expired"));
});

afterEach(() => {
  expect(fetch).not.toHaveBeenCalled();
  vi.unstubAllGlobals();
});

describe("OffboardingAssistant with its real panels", () => {
  it("names an unresolved change before it leaves the page to open a group", async () => {
    api.listGoogleWorkspaceUserGroupMemberships.mockResolvedValue(testGroups(["g@example.test"]));
    const { events, onOpenGroup } = await openPage();
    await events.click(card(/Connected apps/).getByRole("button", { name: "Read Connected apps again" }));
    await submitSuspension(events);
    await suspendCard().findByRole("region", { name: "Resolve the unknown suspension" });

    await events.click(screen.getByRole("button", { name: "Open group g@example.test", hidden: true }));
    expect(screen.getByText(/unknown outcome in: Suspend the account\./)).toBeVisible();
    expect(screen.getByText(/earlier check of the mailbox delegates/)).toBeVisible();
    expect(onOpenGroup).not.toHaveBeenCalled();
    await events.click(screen.getByRole("button", { name: "Stay" }));
    expect(suspendCard().getByRole("region", { name: "Resolve the unknown suspension" })).toBeVisible();

    await events.click(screen.getByRole("button", { name: "Open group g@example.test", hidden: true }));
    await events.click(screen.getByRole("button", { name: "Leave anyway" }));
    expect(onOpenGroup).toHaveBeenCalledWith("g@example.test");
    expect(window.sessionStorage.getItem(OFFBOARDING_PROGRESS_KEY)).not.toBeNull();
  });

  it.each([
    ["suspension", "suspend", submitSuspension, suspendCard],
    ["Organizational Unit move", "user_orgunit_move", submitMove, unitCard]
  ] as const)("keeps the reference of an unknown %s after “Leave unresolved”", async (label, operation, submit, step) => {
    const { events } = await openPage();
    await submit(events);
    await step().findByRole("region", { name: `Resolve the unknown ${label}` });
    await events.click(step().getByRole("button", { name: "Leave unresolved" }));
    expect(step().getByText(`The ${label} has an unknown outcome`)).toBeVisible();
    expect(step().getByText(CORRELATION)).toBeVisible();
    expect(step().queryByRole("button", { name: "Dismiss reference" })).not.toBeInTheDocument();
    expect(step().getByText("Unknown")).toBeVisible();

    await events.click(step().getByRole("button", { name: "Resolve this change" }));
    const field = step().getByLabelText(/ACKNOWLEDGE UNKNOWN/);
    expect(field).toHaveFocus();
    api.resolveUnknownGoogleWorkspaceUserChange.mockResolvedValue(resolution(operation));
    await events.type(field, "ACKNOWLEDGE UNKNOWN");
    await events.click(step().getByRole("button", { name: "Check Google and resolve" }));
    expect(await step().findByText(/Google shows the requested state\./)).toBeVisible();
    expect(api.resolveUnknownGoogleWorkspaceUserChange).toHaveBeenCalledWith(
      "org-1",
      CORRELATION,
      expect.anything()
    );
    expect(step().queryByText(CORRELATION)).not.toBeInTheDocument();
    expect(await step().findByText("To do")).toBeVisible();
  });

  it.each([
    "user_change_resolution_not_available",
    "user_change_resolution_connection_changed"
  ])("offers a way out once the reference is no longer accepted (%s)", async (code) => {
    const { events } = await openPage();
    await submitSuspension(events);
    api.resolveUnknownGoogleWorkspaceUserChange.mockRejectedValue(
      new client.ApiError("Not available.", 409, code)
    );
    await events.type(await suspendCard().findByLabelText(/ACKNOWLEDGE UNKNOWN/), "ACKNOWLEDGE UNKNOWN");
    await events.click(suspendCard().getByRole("button", { name: "Check Google and resolve" }));
    await suspendCard().findByText("Not available.");
    await events.click(suspendCard().getByRole("button", { name: "Leave unresolved" }));
    await events.click(suspendCard().getByRole("button", { name: "Dismiss reference" }));
    expect(await suspendCard().findByText("To do")).toBeVisible();
    expect(suspendCard().getByRole("button", { name: "Suspend user" })).toBeEnabled();
  });

  it("does not count a skipped step as handled while its move is unresolved, nor the licenses as done", async () => {
    const { events } = await openPage(suspended);
    await events.click(card(/Mailbox delegates/).getByRole("button", { name: "Skip this step" }));
    await events.click(unitCard().getByRole("button", { name: "Keep the current unit" }));
    expect(await screen.findByText("Finished with 2 skipped steps")).toBeVisible();
    expect(report().getByText("Complete with 2 skipped")).toBeInTheDocument();
    await show(events, "Licenses");
    const actions = () => screen.getByRole("heading", { name: "Licenses", level: 4 }).closest("[inert]");
    expect(actions()).toBeNull();

    await submitMove(events);
    await unitCard().findByRole("region", { name: /Resolve the unknown/ });
    expect(badge(/6\. Organizational unit/)).toHaveTextContent("Unknown");
    expect(badge(/7\. Licenses/)).toHaveTextContent("Unknown");
    expect(licenseCard().getByText(/Google can assign licenses by organizational unit/)).toBeVisible();
    expect(actions()).not.toBeNull();
    expect(screen.queryByText(/^Finished with/)).not.toBeInTheDocument();
    expect(report().getByText("Not complete: 2 steps of 7 not done, 1 skipped")).toBeInTheDocument();

    // A new license read during the move changes nothing about that.
    await events.click(screen.getByRole("button", { name: "Read Licenses again" }));
    await waitFor(() => expect(badge(/7\. Licenses/)).toHaveTextContent("Unknown"));

    // The skip counts again once Google shows that the move was not applied.
    api.resolveUnknownGoogleWorkspaceUserChange.mockResolvedValue(resolution("user_orgunit_move"));
    const reads = api.listGoogleWorkspaceUserLicenses.mock.calls.length;
    await events.type(unitCard().getByLabelText(/ACKNOWLEDGE UNKNOWN/), "ACKNOWLEDGE UNKNOWN");
    await events.click(unitCard().getByRole("button", { name: "Check Google and resolve" }));
    expect(await screen.findByText("Finished with 2 skipped steps")).toBeVisible();
    expect(api.listGoogleWorkspaceUserLicenses.mock.calls.length).toBeGreaterThan(reads);
    expect(badge(/7\. Licenses/)).toHaveTextContent("Done");
    expect(actions()).toBeNull();
  });

  it("keeps “Check again” when the unit picker is opened and closed during an unresolved move", async () => {
    const { events } = await openPage();
    await submitMove(events);
    await unitCard().findByRole("button", { name: "Check again" });
    await events.click(unitCard().getByRole("button", { name: "Move to Organizational Unit" }));
    await events.click(await unitCard().findByRole("button", { name: "Cancel" }));
    const checks = api.reconcileGoogleWorkspaceUserOrgUnitMove.mock.calls.length;
    await events.click(unitCard().getByRole("button", { name: "Check again" }));
    expect(api.reconcileGoogleWorkspaceUserOrgUnitMove).toHaveBeenCalledTimes(checks + 1);
    expect(api.reconcileGoogleWorkspaceUserOrgUnitMove).toHaveBeenLastCalledWith("org-1", "move-token");
  });

  it.each([
    ["blocked", ["Archived user"], "Blocked"],
    ["open next to a removable one", ["Business", "Archived user"], "To do"]
  ])("is %s for a license that WGASuite cannot remove, with a reason at the button", async (_, names, status) => {
    api.listGoogleWorkspaceUserLicenses.mockResolvedValue(testLicenses(names));
    const { events } = await openPage(suspended);
    expect(badge(/7\. Licenses/)).toHaveTextContent(status);
    expect(
      licenseCard().getByText("WGASuite cannot remove Archived user. Do that in the Google Admin console.")
    ).toBeVisible();

    await events.click(card(/Mailbox delegates/).getByRole("button", { name: "Skip this step" }));
    await events.click(unitCard().getByRole("button", { name: "Keep the current unit" }));
    await show(events, "Licenses");
    await events.click(licenseCard().getByRole("button", { name: "Load licenses" }));
    const remove = await licenseCard().findByRole("button", { name: "Remove Archived user" });
    await waitFor(() => expect(remove).toHaveAccessibleDescription(/cannot remove this license type/));
    expect(remove).toBeDisabled();
    if (names.length > 1) {
      expect(licenseCard().getByRole("button", { name: "Remove Business" })).toBeEnabled();
    }
  });

  it("refuses a suspension preview for another account before any confirmation", async () => {
    api.previewGoogleWorkspaceUserStatusChange.mockResolvedValue({ ...suspendPreview, target_google_id: "user-2" });
    const { events } = await openPage();
    await show(events, "Suspend the account");
    await events.click(suspendCard().getByRole("button", { name: "Suspend user" }));
    expect(await suspendCard().findByRole("alert")).toHaveTextContent("Google returned a different account");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.executeGoogleWorkspaceUserStatusChange).not.toHaveBeenCalled();
  });

  it("refuses a move preview for another account before any confirmation", async () => {
    api.previewGoogleWorkspaceUserOrgUnitMove.mockResolvedValue({ ...movePreview, target_google_id: "user-2" });
    const { events } = await openPage();
    await show(events, "Organizational unit");
    await events.click(unitCard().getByRole("button", { name: "Move to Organizational Unit" }));
    await events.click(await unitCard().findByRole("treeitem", { name: /Left/ }));
    await events.click(unitCard().getByRole("button", { name: "Review move" }));
    expect(await unitCard().findByRole("alert")).toHaveTextContent("Google returned a different account");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("reads the security settings twice for one revoked app: for the step and for the panel", async () => {
    const app = { client_id: "app", display_text: "App", anonymous: false, native_app: false, scopes: [] };
    api.getGoogleWorkspaceUserSecurity.mockResolvedValue(
      testSecurity({ oauth_tokens: { status: "ok", reason: null, items: [app], truncated: false } })
    );
    const { events } = await openPage();
    await show(events, "Connected apps");
    await events.click(screen.getByRole("button", { name: "Load connected apps" }));
    await events.click(await screen.findByRole("button", { name: "Revoke App" }));
    api.reauthenticateGoogleWorkspaceUserSecurityWrite.mockResolvedValue({
      reauthentication_token: "grant",
      expires_at: EXPIRES
    });
    api.previewGoogleWorkspaceUserSecurityWrite.mockResolvedValue({
      operation: "oauth_app_revoke",
      user_id: "user-1",
      primary_email: testUser.primary_email,
      item_key: "app",
      item_label: "App",
      scopes: [],
      creation_time: null,
      typed_confirmation: "REVOKE APP app",
      confirmation_token: "revoke-token",
      expires_at: EXPIRES,
      effect: "Revokes the app.",
      impact_warnings: []
    });
    api.executeGoogleWorkspaceUserSecurityWrite.mockResolvedValue({
      operation: "oauth_app_revoke",
      user_id: "user-1",
      item_key: "app",
      outcome: "revoked",
      message: "Google accepted the revocation."
    });
    await events.type(screen.getByLabelText(/Your WGASuite password/), "fictional");
    await events.click(screen.getByRole("button", { name: "Reauthenticate and review" }));
    await events.type(await screen.findByLabelText(/REVOKE APP app/), "REVOKE APP app");
    const reads = api.getGoogleWorkspaceUserSecurity.mock.calls.length;
    api.getGoogleWorkspaceUserSecurity.mockResolvedValue(testSecurity());
    await events.click(screen.getByRole("button", { name: "Revoke access once" }));
    await waitFor(() => expect(badge(/Connected apps/)).toHaveTextContent("Done"));
    expect(api.getGoogleWorkspaceUserSecurity).toHaveBeenCalledTimes(reads + 2);
  });

  it.each([
    [false, "Blocked"],
    [true, "To do"]
  ])("shows the apps of an administrator by who can revoke them (platform administrator: %s)", async (isPlatformAdmin, status) => {
    const app = { client_id: "app", display_text: "App", anonymous: false, native_app: false, scopes: [] };
    api.getGoogleWorkspaceUserSecurity.mockResolvedValue(
      testSecurity({ oauth_tokens: { status: "ok", reason: null, items: [app], truncated: false } })
    );
    await openPage({ ...testUser, is_delegated_admin: true }, { isPlatformAdmin });
    expect(badge(/Connected apps/)).toHaveTextContent(status);
    expect(badge(/Suspend the account/)).toHaveTextContent("Blocked");
  });
});
