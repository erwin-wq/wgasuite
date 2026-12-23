import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  executeGoogleWorkspaceUserStatusChange,
  getGoogleWorkspaceLicenseChangeCatalogue,
  getGoogleWorkspaceUserById,
  getGoogleWorkspaceUserSecurity,
  listGmailDelegates,
  listGoogleWorkspaceUserGroupMemberships,
  listGoogleWorkspaceUserLicenses,
  lookupGoogleWorkspaceUser,
  previewGoogleWorkspaceUserStatusChange,
  reconcileGoogleWorkspaceUserStatusChange,
  resolveUnknownGoogleWorkspaceUserChange
} from "../../../api/client";
import type { GoogleWorkspaceUser } from "../../../types";
import { useUnresolvedReport } from "../useUnresolvedReport";
import { OffboardingAssistant } from "./OffboardingAssistant";
import { OFFBOARDING_PROGRESS_KEY, type OffboardingPanelProps, type OffboardingReportProps } from "./offboardingContract";
import { testCatalogue, testConnector, testGroups, testLicenses, testSecurity, testUser } from "./offboardingFixtures";

vi.mock("../../../api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/client")>()),
  executeGoogleWorkspaceUserStatusChange: vi.fn(),
  getGoogleWorkspaceLicenseChangeCatalogue: vi.fn(),
  getGoogleWorkspaceUserById: vi.fn(),
  getGoogleWorkspaceUserSecurity: vi.fn(),
  listGmailDelegates: vi.fn(),
  listGoogleWorkspaceUserGroupMemberships: vi.fn(),
  listGoogleWorkspaceUserLicenses: vi.fn(),
  lookupGoogleWorkspaceUser: vi.fn(),
  previewGoogleWorkspaceUserStatusChange: vi.fn(),
  reconcileGoogleWorkspaceUserStatusChange: vi.fn(),
  resolveUnknownGoogleWorkspaceUserChange: vi.fn()
}));

const panels = vi.hoisted(() => ({ unmounted: [] as string[] }));

/** A panel with local state, like the real ones: losing that state means losing a confirmation. */
function stubPanel(name: string) {
  return function StubPanel({
    onChanged,
    onUnresolvedChange
  }: Pick<OffboardingPanelProps, "onChanged" | "onUnresolvedChange">) {
    const [started, setStarted] = useState(false);
    useUnresolvedReport(started, onUnresolvedChange);
    useEffect(() => () => void panels.unmounted.push(name), []);
    return (
      <div data-testid={name}>
        <button type="button" onClick={() => setStarted(true)}>Start {name}</button>
        <button
          type="button"
          onClick={() => {
            setStarted(false);
            onChanged?.();
          }}
        >
          Confirm {name}
        </button>
        <button type="button" onClick={() => setStarted(false)}>Give up {name}</button>
        {started ? <span>Unknown {name}</span> : null}
      </div>
    );
  };
}

vi.mock("../MailboxDelegates", () => ({ MailboxDelegates: stubPanel("delegates") }));
vi.mock("../UserGroupRemoval", () => ({ UserGroupRemoval: stubPanel("groups") }));
vi.mock("../UserLicenses", () => ({ UserLicenses: stubPanel("license") }));
vi.mock("../UserSecurity", () => ({ UserSecurity: stubPanel("security") }));
vi.mock("../UserOrgUnitMove", () => ({
  UserOrgUnitMove: ({ user, onRefresh }: { user: GoogleWorkspaceUser; onRefresh: () => Promise<void> }) => (
    <div>
      <span>Panel unit {user.org_unit_path}</span>
      <button type="button" onClick={() => void onRefresh()}>Confirm move</button>
    </div>
  )
}));
vi.mock("./OffboardingReport", () => ({
  OffboardingReport: ({ skipped, steps }: OffboardingReportProps) => (
    <div data-testid="report" data-delegates={steps.delegates.status} data-read-at={steps.delegates.readAt}>{skipped.join()}</div>
  )
}));

const suspended: GoogleWorkspaceUser = { ...testUser, suspended: true, suspension_reason: "ADMIN" };

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function renderPage(overrides = {}) {
  const props = {
    organizationId: "org-1",
    organizationName: "Example",
    connectorConfig: testConnector,
    canManage: true,
    actorEmail: "admin-user@example.test",
    isPlatformAdmin: false,
    onOpenGroup: vi.fn(),
    ...overrides
  };
  return { ...render(<OffboardingAssistant {...props} />), props };
}

async function openUser(user = testUser) {
  vi.mocked(lookupGoogleWorkspaceUser).mockResolvedValue(user);
  const events = userEvent.setup();
  await events.type(screen.getByLabelText(/Address of the user who is leaving/), user.primary_email);
  await events.click(screen.getByRole("button", { name: "Look up user" }));
  await screen.findByRole("heading", { name: "Example Person" });
  return events;
}

function stepCard(name: RegExp) {
  return within(screen.getByRole("article", { name }));
}

beforeEach(() => {
  vi.resetAllMocks();
  window.sessionStorage.clear();
  panels.unmounted = [];
  vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue(testUser);
  vi.mocked(getGoogleWorkspaceUserSecurity).mockResolvedValue(testSecurity());
  vi.mocked(listGmailDelegates).mockResolvedValue({
    owner_primary_email: testUser.primary_email,
    delegates: []
  });
  vi.mocked(listGoogleWorkspaceUserGroupMemberships).mockResolvedValue(testGroups());
  vi.mocked(listGoogleWorkspaceUserLicenses).mockResolvedValue(testLicenses(["Business"]));
  vi.mocked(getGoogleWorkspaceLicenseChangeCatalogue).mockResolvedValue(testCatalogue());
});

describe("OffboardingAssistant", () => {
  it.each([
    [{ organizationId: "" }, "Select an organization before starting an offboarding."],
    [{ canManage: false }, "Customer administrator access is required to offboard a user."],
    [{ connectorConfig: null }, /Connect and successfully test Google Workspace for Example/]
  ])("guards the page for %o", (overrides, message) => {
    renderPage(overrides);
    expect(screen.getByText(message)).toBeVisible();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("shows seven steps in order with the read results and moves focus to the user", async () => {
    renderPage();
    await openUser();
    expect(screen.getByRole("heading", { name: "Example Person" })).toHaveFocus();
    expect(screen.getAllByRole("heading", { level: 3 }).map((heading) => heading.textContent)).toEqual([
      "1. Mailbox delegates",
      "2. Suspend the account",
      "3. Connected apps",
      "4. App passwords",
      "5. Group memberships",
      "6. Organizational unit",
      "7. Licenses"
    ]);
    expect(await stepCard(/7\. Licenses/).findByText("To do")).toBeVisible();
    expect(stepCard(/Mailbox delegates/).getByText("Done")).toBeVisible();
    expect(stepCard(/Suspend the account/).getByText("To do")).toBeVisible();
    expect(screen.getAllByText("4 of 7 steps done, 0 skipped, 3 left.").length).toBeGreaterThan(0);
    expect(screen.getByText(/Transferring Drive files/)).toBeVisible();
  });

  it("stores IDs only and never shows a skipped step as done", async () => {
    renderPage();
    const events = await openUser();
    const card = stepCard(/Organizational unit/);
    await events.click(await card.findByRole("button", { name: "Keep the current unit" }));
    expect(card.getByText("Skipped")).toBeVisible();
    expect(card.queryByText("Done")).not.toBeInTheDocument();
    expect(screen.getByTestId("report")).toHaveTextContent("org_unit");
    const stored = window.sessionStorage.getItem(OFFBOARDING_PROGRESS_KEY) ?? "";
    expect(JSON.parse(stored)).toEqual({
      version: 1,
      organizationId: "org-1",
      userId: "user-1",
      skipped: ["org_unit"]
    });
    await events.click(card.getByRole("button", { name: "Undo skip of Organizational unit" }));
    expect(card.getByText("To do")).toBeVisible();
  });

  it("restores the user by immutable ID after a reload and reads everything again", async () => {
    window.sessionStorage.setItem(
      OFFBOARDING_PROGRESS_KEY,
      JSON.stringify({ version: 1, organizationId: "org-1", userId: "user-1", skipped: ["groups"] })
    );
    renderPage();
    await screen.findByRole("heading", { name: "Example Person" });
    expect(lookupGoogleWorkspaceUser).not.toHaveBeenCalled();
    // A read that proves the step done wins over the restored skip.
    expect(await stepCard(/Group memberships/).findByText("Done")).toBeVisible();
    await waitFor(() => expect(listGoogleWorkspaceUserLicenses).toHaveBeenCalledTimes(1));
  });

  it("drops the progress when the restored user no longer exists", async () => {
    window.sessionStorage.setItem(
      OFFBOARDING_PROGRESS_KEY,
      JSON.stringify({ version: 1, organizationId: "org-1", userId: "user-1", skipped: [] })
    );
    vi.mocked(getGoogleWorkspaceUserById).mockRejectedValue(new ApiError("x", 404, "google_user_not_found"));
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent("no longer returns the user");
    expect(window.sessionStorage.getItem(OFFBOARDING_PROGRESS_KEY)).toBeNull();
  });

  it("forgets the user and the progress on a tenant switch", async () => {
    const { rerender, props } = renderPage();
    await openUser();
    rerender(<OffboardingAssistant {...props} organizationId="org-2" />);
    expect(screen.queryByText("Example Person")).not.toBeInTheDocument();
    expect(window.sessionStorage.getItem(OFFBOARDING_PROGRESS_KEY)).toBeNull();
  });

  it("asks before leaving a user and then removes the progress", async () => {
    renderPage();
    const events = await openUser();
    await events.click(screen.getByRole("button", { name: "Choose another user" }));
    await events.click(screen.getByRole("button", { name: "Leave this user" }));
    expect(screen.getByLabelText(/Address of the user who is leaving/)).toHaveFocus();
    expect(window.sessionStorage.getItem(OFFBOARDING_PROGRESS_KEY)).toBeNull();
  });

  it("ignores a slow answer for the previous user", async () => {
    const slow = deferred<ReturnType<typeof testLicenses>>();
    vi.mocked(listGoogleWorkspaceUserLicenses).mockReturnValueOnce(slow.promise);
    renderPage();
    const events = await openUser();
    await events.click(screen.getByRole("button", { name: "Choose another user" }));
    await events.click(screen.getByRole("button", { name: "Leave this user" }));

    const other = { ...testUser, id: "user-2" };
    vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue(other);
    vi.mocked(listGoogleWorkspaceUserLicenses).mockReturnValue(new Promise(() => undefined));
    await openUser(other);
    await act(async () => slow.resolve(testLicenses()));
    expect(stepCard(/7\. Licenses/).getByText("Reading")).toBeVisible();
  });

  it("ignores an older read that ends after a newer one", async () => {
    renderPage();
    const events = await openUser();
    const card = stepCard(/Group memberships/);
    await card.findByText("Done");
    const old = deferred<ReturnType<typeof testGroups>>();
    vi.mocked(listGoogleWorkspaceUserGroupMemberships)
      .mockReturnValueOnce(old.promise)
      .mockResolvedValueOnce(testGroups(["g@example.test"]));
    await events.click(card.getByRole("button", { name: "Read Group memberships again" }));
    expect(card.getByText("Reading")).toBeVisible();
    await events.click(screen.getByRole("button", { name: "Read everything again" }));
    await card.findByText("To do");
    await act(async () => old.resolve(testGroups()));
    expect(card.getByText("To do")).toBeVisible();
  });

  it("keeps an unresolved panel mounted across re-reads and collapsing", async () => {
    renderPage();
    const events = await openUser();
    const card = stepCard(/Mailbox delegates/);
    await card.findByText("Done");
    await events.click(card.getByRole("button", { name: "Show actions for Mailbox delegates" }));
    await events.click(card.getByRole("button", { name: "Start delegates" }));
    await events.click(screen.getByRole("button", { name: "Read everything again" }));
    await events.click(card.getByRole("button", { name: "Hide actions for Mailbox delegates" }));
    expect(card.getByText("Unknown delegates")).not.toBeVisible();
    await events.click(card.getByRole("button", { name: "Show actions for Mailbox delegates" }));
    expect(card.getByText("Unknown delegates")).toBeVisible();
    expect(panels.unmounted).toEqual([]);

    const reads = vi.mocked(listGmailDelegates).mock.calls.length;
    await events.click(card.getByRole("button", { name: "Confirm delegates" }));
    await waitFor(() => expect(listGmailDelegates).toHaveBeenCalledTimes(reads + 1));
  });

  it("shows an unresolved change as unknown, whatever the read says, until it is given up", async () => {
    renderPage();
    const events = await openUser();
    const card = stepCard(/Mailbox delegates/);
    await card.findByText("Done");
    await events.click(card.getByRole("button", { name: "Show actions for Mailbox delegates" }));
    await events.click(card.getByRole("button", { name: "Start delegates" }));
    expect(card.getByText("Unknown")).toBeVisible();
    expect(card.getByText("A change in this step has no confirmed outcome yet.")).toBeVisible();
    expect(screen.getByTestId("report")).toHaveAttribute("data-delegates", "unknown");

    const reads = vi.mocked(listGmailDelegates).mock.calls.length;
    await events.click(card.getByRole("button", { name: "Read Mailbox delegates again" }));
    await waitFor(() => expect(listGmailDelegates).toHaveBeenCalledTimes(reads + 1));
    expect(await card.findByText("Unknown")).toBeVisible();

    await events.click(screen.getByRole("button", { name: "Choose another user" }));
    expect(screen.getByText(/unknown outcome in: Mailbox delegates\./)).toBeVisible();
    expect(screen.queryByText("Your skipped steps are forgotten.")).not.toBeInTheDocument();
    await events.click(screen.getByRole("button", { name: "Stay" }));

    await events.click(card.getByRole("button", { name: "Give up delegates" }));
    expect(await card.findByText("Done")).toBeVisible();
    expect(listGmailDelegates).toHaveBeenCalledTimes(reads + 2);
  });

  it("keeps the two security steps apart", async () => {
    renderPage();
    const events = await openUser();
    const apps = stepCard(/Connected apps/);
    await apps.findByText("Done");
    await events.click(apps.getByRole("button", { name: "Show actions for Connected apps" }));
    await events.click(apps.getByRole("button", { name: "Start security" }));
    expect(apps.getByText("Unknown")).toBeVisible();
    expect(stepCard(/App passwords/).getByText("Done")).toBeVisible();
  });

  it("lets a proven step win over its skip, and the skip return when it is open again", async () => {
    vi.mocked(listGoogleWorkspaceUserGroupMemberships).mockResolvedValue(testGroups(["g@example.test"]));
    renderPage();
    const events = await openUser();
    const card = stepCard(/Group memberships/);
    await card.findByText("To do");
    await events.click(card.getByRole("button", { name: /Skip this step/ }));
    expect(card.getByText("Skipped")).toBeVisible();

    vi.mocked(listGoogleWorkspaceUserGroupMemberships).mockResolvedValue(testGroups());
    await events.click(card.getByRole("button", { name: "Read Group memberships again" }));
    expect(await card.findByText("Done")).toBeVisible();
    expect(card.queryByRole("button", { name: /Undo skip/ })).not.toBeInTheDocument();

    vi.mocked(listGoogleWorkspaceUserGroupMemberships).mockResolvedValue(testGroups(["g@example.test"]));
    await events.click(card.getByRole("button", { name: "Read Group memberships again" }));
    expect(await card.findByRole("button", { name: /Undo skip/ })).toBeEnabled();
    expect(card.getByText("Skipped")).toBeVisible();
  });

  it("starts no reads when it unmounts with an unresolved change", async () => {
    const { unmount } = renderPage();
    const events = await openUser();
    const card = stepCard(/Mailbox delegates/);
    await card.findByText("Done");
    await events.click(card.getByRole("button", { name: "Show actions for Mailbox delegates" }));
    await events.click(card.getByRole("button", { name: "Start delegates" }));
    const reads = vi.mocked(getGoogleWorkspaceUserById).mock.calls.length;
    unmount();
    expect(getGoogleWorkspaceUserById).toHaveBeenCalledTimes(reads);
  });

  describe("delegates proven before the suspension", () => {
    const delegates = () => stepCard(/Mailbox delegates/);
    const provenText = /There were no delegates at the last check/;
    const list = (emails: string[]) => ({
      owner_primary_email: testUser.primary_email,
      delegates: emails.map((primary_email) => ({ primary_email, verification_status: "accepted" as const }))
    });
    const readAll = (events: ReturnType<typeof userEvent.setup>) =>
      events.click(screen.getByRole("button", { name: "Read everything again" }));

    it("stays done with the earlier read time through every read while suspended", async () => {
      renderPage();
      const events = await openUser();
      await delegates().findByText("Done");
      const readAt = screen.getByTestId("report").getAttribute("data-read-at");
      vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue(suspended);
      const lists = vi.mocked(listGmailDelegates).mock.calls.length;

      // Only the user is read here; finding the suspension also updates the delegates step.
      await events.click(screen.getByRole("button", { name: "Read Suspend the account again" }));
      expect(await delegates().findByText(provenText)).toBeVisible();
      await readAll(events);
      expect(await delegates().findByText(provenText)).toBeVisible();
      await events.click(screen.getByRole("button", { name: "Read Mailbox delegates again" }));
      expect(await delegates().findByText(provenText)).toBeVisible();
      expect(delegates().getByText("Done")).toBeVisible();
      expect(screen.getByTestId("report")).toHaveAttribute("data-read-at", readAt);
      expect(listGmailDelegates).toHaveBeenCalledTimes(lists);

      // After a reactivation a normal read decides again.
      vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue(testUser);
      vi.mocked(listGmailDelegates).mockResolvedValue(list(["d@example.test"]));
      await readAll(events);
      expect(await delegates().findByText("To do")).toBeVisible();
      vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue(suspended);
      await readAll(events);
      expect(await delegates().findByText("Blocked")).toBeVisible();
    });

    it("is gone after a delegate change was submitted, also with a read that was already running", async () => {
      renderPage();
      const events = await openUser();
      await delegates().findByText("Done");
      await events.click(screen.getByRole("button", { name: "Show actions for Mailbox delegates" }));
      const slow = deferred<ReturnType<typeof list>>();
      vi.mocked(listGmailDelegates).mockReturnValueOnce(slow.promise);
      await events.click(screen.getByRole("button", { name: "Read Mailbox delegates again" }));
      await events.click(screen.getByRole("button", { name: "Start delegates" }));
      await act(async () => slow.resolve(list([])));
      vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue(suspended);
      await events.click(screen.getByRole("button", { name: "Give up delegates" }));
      expect(await delegates().findByText("Blocked")).toBeVisible();
    });

    it.each(["delegates", "user"])("counts a read that itself saw an active account (%s first)", async (first) => {
      renderPage();
      const events = await openUser();
      await delegates().findByText("Done");
      const slowList = deferred<ReturnType<typeof list>>();
      const slowUser = deferred<typeof testUser>();
      // Within one full read the step read of the user sees the suspension, the delegates read does not.
      vi.mocked(getGoogleWorkspaceUserById)
        .mockReturnValueOnce(slowUser.promise)
        .mockResolvedValueOnce(testUser);
      vi.mocked(listGmailDelegates).mockReturnValueOnce(slowList.promise);
      await readAll(events);
      if (first === "delegates") {
        await act(async () => slowList.resolve(list([])));
        await act(async () => slowUser.resolve(suspended));
      } else {
        await act(async () => slowUser.resolve(suspended));
        await act(async () => slowList.resolve(list([])));
      }
      expect(await delegates().findByText(provenText)).toBeVisible();
      expect(delegates().getByText("Done")).toBeVisible();
    });

    it("does not count for an archived user", async () => {
      renderPage();
      const events = await openUser();
      await delegates().findByText("Done");
      vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue({ ...suspended, archived: true });
      await readAll(events);
      expect(await delegates().findByText("Blocked")).toBeVisible();
    });

    it("comes from the read after a confirmed change", async () => {
      renderPage();
      const events = await openUser();
      await delegates().findByText("Done");
      await events.click(screen.getByRole("button", { name: "Show actions for Mailbox delegates" }));
      await events.click(screen.getByRole("button", { name: "Start delegates" }));
      await events.click(screen.getByRole("button", { name: "Confirm delegates" }));
      await delegates().findByText("Done");
      vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue(suspended);
      await readAll(events);
      expect(await delegates().findByText(provenText)).toBeVisible();
    });

    it("does not come back for a user who is opened again or after a reload", async () => {
      const { unmount } = renderPage();
      const events = await openUser();
      await delegates().findByText("Done");
      vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue(suspended);
      await readAll(events);
      await delegates().findByText(provenText);
      expect(window.sessionStorage.getItem(OFFBOARDING_PROGRESS_KEY)).not.toMatch(/readAt|proven|T\d\d:/);
      unmount();
      renderPage();
      expect(await screen.findByRole("heading", { name: "Example Person" })).toBeVisible();
      expect(await delegates().findByText("Blocked")).toBeVisible();

      await events.click(screen.getByRole("button", { name: "Choose another user" }));
      await events.click(screen.getByRole("button", { name: "Leave this user" }));
      await openUser(suspended);
      expect(await delegates().findByText("Blocked")).toBeVisible();
    });
  });

  it("warns about remaining delegates without blocking the suspension", async () => {
    vi.mocked(listGmailDelegates).mockResolvedValue({
      owner_primary_email: testUser.primary_email,
      delegates: [{ primary_email: "d@example.test", verification_status: "accepted" }]
    });
    renderPage();
    const events = await openUser();
    const card = stepCard(/Suspend the account/);
    expect(await card.findByText("Delegates come first")).toBeVisible();
    expect(await card.findByText(/This mailbox still has delegates/)).toBeVisible();
    await events.click(card.getByRole("button", { name: "Show actions for Suspend the account" }));
    expect(card.getByRole("button", { name: "Suspend user" })).toBeEnabled();
  });

  async function suspendWithUnknownOutcome() {
    vi.mocked(previewGoogleWorkspaceUserStatusChange).mockResolvedValue({
      operation: "suspend",
      confirmation_token: "token-1",
      target_primary_email: testUser.primary_email,
      target_google_id: "user-1",
      effect: "Suspends the user."
    } as Awaited<ReturnType<typeof previewGoogleWorkspaceUserStatusChange>>);
    vi.mocked(executeGoogleWorkspaceUserStatusChange).mockRejectedValue(
      new ApiError("timeout", 504, "google_timeout", {
        reconciliationAvailable: true,
        correlationId: "11111111-1111-4111-8111-111111111111"
      })
    );
    vi.mocked(reconcileGoogleWorkspaceUserStatusChange).mockResolvedValue({
      status: "unknown",
      message: "Still unknown."
    } as unknown as Awaited<ReturnType<typeof reconcileGoogleWorkspaceUserStatusChange>>);
    renderPage();
    const events = await openUser();
    const card = stepCard(/Suspend the account/);
    await card.findByText("To do");
    await events.click(card.getByRole("button", { name: "Show actions for Suspend the account" }));
    await events.click(card.getByRole("button", { name: "Suspend user" }));
    await events.click(await card.findByRole("checkbox"));
    await events.click(card.getByRole("button", { name: "Confirm suspension" }));
    await card.findByText("Still unknown.");
    return { events, card };
  }

  it("keeps the real suspension panel and its token when a re-read shows the new state", async () => {
    const { events, card } = await suspendWithUnknownOutcome();
    vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue(suspended);
    await events.click(screen.getByRole("button", { name: "Read everything again" }));
    expect(await stepCard(/Mailbox delegates/).findByText(/before the account was suspended/)).toBeVisible();
    expect(await card.findByText("Unknown")).toBeVisible();
    expect(card.queryByText("Done")).not.toBeInTheDocument();
    expect(card.getByRole("button", { name: "Suspend user" })).toBeDisabled();

    vi.mocked(reconcileGoogleWorkspaceUserStatusChange).mockResolvedValue({
      status: "verified",
      message: "Verified."
    } as unknown as Awaited<ReturnType<typeof reconcileGoogleWorkspaceUserStatusChange>>);
    await events.click(card.getByRole("button", { name: "Check status" }));
    expect(reconcileGoogleWorkspaceUserStatusChange).toHaveBeenLastCalledWith(
      "org-1",
      "suspend",
      "token-1",
      expect.anything()
    );
    expect(await card.findByText(/Google confirmed the change to the account access/)).toBeVisible();
    expect(await card.findByText("Done")).toBeVisible();
    expect(await card.findByRole("button", { name: "Reactivate user" })).toBeVisible();
    expect(await stepCard(/Mailbox delegates/).findByText("Done")).toBeVisible();
  });

  it("closes the offboarding when a resolution finds that the user is gone", async () => {
    const { events, card } = await suspendWithUnknownOutcome();
    vi.mocked(resolveUnknownGoogleWorkspaceUserChange).mockResolvedValue({
      correlation_id: "11111111-1111-4111-8111-111111111111",
      operation: "suspend",
      target_google_id: "user-1",
      target_primary_email: testUser.primary_email,
      status: "observed_not_visible",
      observed_state: "user_absent",
      previous_status: "unknown",
      resolved_by_original_actor: true,
      message: "The user was not found."
    });
    await events.type(card.getByLabelText(/ACKNOWLEDGE UNKNOWN/), "ACKNOWLEDGE UNKNOWN");
    await events.click(card.getByRole("button", { name: "Check Google and resolve" }));
    expect(await screen.findByText(/so the offboarding was closed/)).toBeVisible();
    expect(window.sessionStorage.getItem(OFFBOARDING_PROGRESS_KEY)).toBeNull();
  });

  it("finishes the unit step after a move and reads the licenses again", async () => {
    renderPage();
    const events = await openUser();
    const card = stepCard(/Organizational unit/);
    await card.findByText("To do");
    await events.click(card.getByRole("button", { name: "Show actions for Organizational unit" }));
    const licenseReads = vi.mocked(listGoogleWorkspaceUserLicenses).mock.calls.length;
    vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue({ ...testUser, org_unit_path: "/Left" });
    await events.click(card.getByRole("button", { name: "Confirm move" }));
    expect(await card.findByText("Moved from /Staff to /Left.")).toBeVisible();
    expect(await card.findByText("Panel unit /Left")).toBeVisible();
    expect(listGoogleWorkspaceUserLicenses).toHaveBeenCalledTimes(licenseReads + 1);
  });

  it("opens the license actions last and keeps a started change when that is undone", async () => {
    vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue(suspended);
    renderPage();
    const events = await openUser(suspended);
    const card = stepCard(/7\. Licenses/);
    expect(card.getByText("Removing a license can delete data")).toBeVisible();
    expect(await stepCard(/Mailbox delegates/).findByText("Blocked")).toBeVisible();
    expect(card.getByRole("button", { name: "Show actions for Licenses" })).toBeDisabled();

    await events.click(stepCard(/Mailbox delegates/).getByRole("button", { name: /Skip this step/ }));
    await events.click(
      await stepCard(/Organizational unit/).findByRole("button", { name: "Keep the current unit" })
    );
    await waitFor(() => expect(card.getByRole("button", { name: "Show actions for Licenses" })).toBeEnabled());
    await events.click(card.getByRole("button", { name: "Show actions for Licenses" }));
    await events.click(card.getByRole("button", { name: "Start license" }));

    const undo = stepCard(/Organizational unit/);
    await events.click(undo.getByRole("button", { name: /Undo skip/ }));
    expect(card.getByText("Unknown license")).toBeVisible();
    expect(card.getByTestId("license").closest("[inert]")).toBeNull();
    await events.click(undo.getByRole("button", { name: "Keep the current unit" }));
    expect(card.getByText("Unknown license")).toBeVisible();
    expect(panels.unmounted).toEqual([]);

    vi.mocked(listGoogleWorkspaceUserLicenses).mockResolvedValue(testLicenses());
    await events.click(card.getByRole("button", { name: "Confirm license" }));
    expect(await screen.findByText("Finished with 2 skipped steps")).toBeVisible();

    // A full read keeps the panel in view but locked, and withdraws the message, also for a skipped step.
    const slow = deferred<GoogleWorkspaceUser>();
    vi.mocked(getGoogleWorkspaceUserById).mockReturnValue(slow.promise);
    await events.click(screen.getByRole("button", { name: "Read everything again" }));
    expect(screen.queryByText("Finished with 2 skipped steps")).not.toBeInTheDocument();
    expect(card.getByTestId("license")).toBeVisible();
    expect(card.getByTestId("license").closest("[inert]")).not.toBeNull();
    await act(async () => slow.resolve(suspended));
    expect(await screen.findByText("Finished with 2 skipped steps")).toBeVisible();
    expect(card.getByTestId("license").closest("[inert]")).toBeNull();
    expect(screen.queryByText("All steps are done")).not.toBeInTheDocument();
  });

  it.each([{ is_super_admin: true }, { is_delegated_admin: null }])(
    "tells first to remove the administrator role for %o",
    async (changes) => {
      const admin = { ...testUser, ...changes };
      vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue(admin);
      renderPage();
      await openUser(admin);
      expect(screen.getByRole("alert")).toHaveTextContent("Remove the administrator role first");
      expect(await stepCard(/Suspend the account/).findByText("Blocked")).toBeVisible();
      expect(await stepCard(/7\. Licenses/).findByText("Blocked")).toBeVisible();
    }
  );

  it("does not show the old state as current when a re-read fails", async () => {
    renderPage();
    const events = await openUser();
    await stepCard(/Suspend the account/).findByText("To do");
    vi.mocked(getGoogleWorkspaceUserById).mockRejectedValue(new TypeError("offline"));
    await events.click(screen.getByRole("button", { name: "Read everything again" }));
    expect(await stepCard(/Suspend the account/).findByText("Unknown")).toBeVisible();
    expect(screen.getByText("Account status unknown")).toBeVisible();
    expect(screen.getByRole("heading", { name: "Example Person" })).toBeVisible();
  });

  it("drops the progress of another organization, also without permission in the new one", () => {
    window.sessionStorage.setItem(
      OFFBOARDING_PROGRESS_KEY,
      JSON.stringify({ version: 1, organizationId: "org-1", userId: "user-1", skipped: [] })
    );
    const { rerender, props } = renderPage({ connectorConfig: null });
    expect(window.sessionStorage.getItem(OFFBOARDING_PROGRESS_KEY)).not.toBeNull();
    rerender(<OffboardingAssistant {...props} organizationId="org-2" canManage={false} />);
    expect(window.sessionStorage.getItem(OFFBOARDING_PROGRESS_KEY)).toBeNull();
  });

  it("asks before it opens a group, and keeps the progress", async () => {
    vi.mocked(listGoogleWorkspaceUserGroupMemberships).mockResolvedValue(testGroups(["g@example.test"]));
    const { props } = renderPage();
    const events = await openUser();
    const trigger = await screen.findByRole("button", { name: "Open group g@example.test", hidden: true });
    await events.click(trigger);
    expect(screen.getByText("Leave this page to open g@example.test?")).toBeVisible();
    expect(screen.getByText(/forgets the organizational unit the user started in/)).toBeVisible();
    expect(screen.queryByText("Your skipped steps are forgotten.")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stay" })).toHaveFocus();
    await events.click(screen.getByRole("button", { name: "Stay" }));
    expect(props.onOpenGroup).not.toHaveBeenCalled();

    await events.click(trigger);
    await events.click(screen.getByRole("button", { name: "Leave and open the group" }));
    expect(window.sessionStorage.getItem(OFFBOARDING_PROGRESS_KEY)).not.toBeNull();
    expect(props.onOpenGroup).toHaveBeenCalledWith("g@example.test");
  });
});
