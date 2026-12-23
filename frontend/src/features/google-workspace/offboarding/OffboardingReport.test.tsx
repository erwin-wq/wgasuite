import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { GoogleWorkspaceUser } from "../../../types";
import {
  OFFBOARDING_NOT_COVERED,
  OFFBOARDING_STEP_IDS,
  OFFBOARDING_STEP_TITLES,
  type OffboardingStepId,
  type OffboardingStepState,
  type OffboardingStepStates
} from "./offboardingContract";
import { OffboardingReport } from "./OffboardingReport";

const user: GoogleWorkspaceUser = {
  id: "100000000000000000001",
  full_name: "Alex Example",
  primary_email: "alex@northstar.example.invalid",
  aliases: [],
  non_editable_aliases: [],
  suspended: true,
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

function buildSteps(overrides: Partial<Record<OffboardingStepId, Partial<OffboardingStepState>>> = {}) {
  return Object.fromEntries(
    OFFBOARDING_STEP_IDS.map((id) => [
      id,
      {
        id,
        status: "done",
        summary: `Summary of ${id}.`,
        detail: null,
        items: [],
        readAt: "2026-12-23T09:15:00Z",
        ...overrides[id]
      }
    ])
  ) as unknown as OffboardingStepStates;
}

function renderReport(
  overrides: Parameters<typeof buildSteps>[0] = {},
  skipped: OffboardingStepId[] = [],
  organizationName: string | null = "Northstar Workspace"
) {
  return render(
    <OffboardingReport organizationName={organizationName} user={user} steps={buildSteps(overrides)} skipped={skipped} />
  );
}

const step = (id: OffboardingStepId) => screen.getByRole("listitem", { name: OFFBOARDING_STEP_TITLES[id] });
const printButton = () => screen.getByRole("button", { name: "Print report" });
const reportTime = () => screen.getByText("Time of this report").nextElementSibling;

const print = vi.fn();

beforeEach(() => {
  print.mockReset();
  vi.stubGlobal("print", print);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("OffboardingReport", () => {
  it("shows the identity, every step in contract order and what is not covered", () => {
    renderReport({
      groups: {
        status: "open",
        summary: "Two groups left.",
        detail: "One is external.",
        items: [{ key: "a", label: "team@northstar.example.invalid", detail: "member" }]
      }
    });

    for (const text of ["Northstar Workspace", "Alex Example", user.primary_email, user.id]) {
      expect(screen.getByText(text)).toBeInTheDocument();
    }
    const headings = screen.getAllByRole("heading", { level: 3 }).map((heading) => heading.textContent);
    expect(headings).toEqual([
      ...OFFBOARDING_STEP_IDS.map((id) => OFFBOARDING_STEP_TITLES[id]),
      "Not covered by this report"
    ]);
    const groups = step("groups");
    expect(groups).toHaveTextContent("Open: still to do");
    expect(groups).toHaveTextContent("Two groups left.");
    expect(groups).toHaveTextContent("One is external.");
    expect(groups).toHaveTextContent("team@northstar.example.invalid (member)");
    expect(groups).toHaveTextContent(/Read from Google: 23 December 2026/);
    for (const item of OFFBOARDING_NOT_COVERED) expect(screen.getByText(item)).toBeInTheDocument();
  });

  it("is complete only when every step is done, and explains what done means", () => {
    renderReport();
    expect(screen.getByText("Complete: all 7 steps are done")).toBeInTheDocument();
    expect(screen.getByText(/does not mean that WGASuite made the change/)).toBeInTheDocument();
  });

  it("names missing organization and user names instead of leaving them empty", () => {
    render(
      <OffboardingReport organizationName={null} user={{ ...user, full_name: null }} steps={buildSteps()} skipped={[]} />
    );
    expect(screen.getByText("Name not available")).toBeInTheDocument();
    expect(screen.getByText("No name returned by Google")).toBeInTheDocument();
  });

  it.each([
    ["open", "Open: still to do"],
    ["blocked", "Blocked: WGASuite cannot do this"],
    ["unknown", "Unknown: the state could not be verified"],
    ["loading", "Still being read"]
  ] as const)("never reports a step that is %s as finished", (status, words) => {
    renderReport({ apps: { status, readAt: null } });
    expect(step("apps")).toHaveTextContent(words);
    expect(within(step("apps")).queryByText("Done")).not.toBeInTheDocument();
    expect(step("apps")).toHaveTextContent("Read from Google: no completed read");
    expect(screen.getByText(/^Not complete: 1 step/)).toBeInTheDocument();
    expect(screen.queryByText(/^Complete/)).not.toBeInTheDocument();
  });

  it.each([null, "not a date"])("does not accept a finished step whose read time is %s", (readAt) => {
    renderReport({ license: { readAt, summary: "No licenses left." } });
    expect(step("license")).toHaveTextContent("Unknown: the state could not be verified");
    expect(step("license")).not.toHaveTextContent("No licenses left.");
    expect(screen.getByText(/^Not complete: 1 step/)).toBeInTheDocument();
  });

  it("marks skipped steps and what was still attached", () => {
    renderReport(
      {
        apps: { status: "open", items: [{ key: "app", label: "Calendar helper" }] },
        license: { status: "unknown", readAt: null }
      },
      ["apps", "license"]
    );
    expect(screen.getByText("Complete with 2 skipped")).toBeInTheDocument();
    expect(step("apps")).toHaveTextContent("Skipped by choice. State: Open");
    expect(step("apps")).toHaveTextContent("Still attached at the time of the read:Calendar helper");
    expect(step("license")).toHaveTextContent("Skipped by choice. State: Unknown");
    expect(step("license")).toHaveTextContent("No list of what is still attached is available");
  });

  it("does not speak of attached things for the suspension and the unit", () => {
    renderReport({ suspend: { status: "open" }, org_unit: { status: "open" } }, ["org_unit"]);
    expect(step("suspend")).toHaveTextContent("Open: still to do");
    for (const id of ["suspend", "org_unit"] as const) expect(step(id)).not.toHaveTextContent(/attached/i);
  });

  it("does not count a skipped step with an unresolved change", () => {
    renderReport({ apps: { status: "unknown", unresolved: true } }, ["apps"]);
    expect(screen.getByText("Not complete: 1 step of 7 not done")).toBeInTheDocument();
    expect(step("apps")).not.toHaveTextContent("Skipped");
  });

  it("stays not complete when an unskipped step is left next to a skipped one", () => {
    renderReport({ apps: { status: "open" }, groups: { status: "blocked" } }, ["apps"]);
    expect(screen.getByText("Not complete: 1 step of 7 not done, 1 skipped")).toBeInTheDocument();
  });

  it("does not count a skipped step that turned out to be done", () => {
    renderReport({}, ["apps"]);
    expect(screen.getByText("Complete: all 7 steps are done")).toBeInTheDocument();
    expect(step("apps")).not.toHaveTextContent("Skipped");
  });

  it("disables printing with a visible reason while a step is loading, also when it is skipped", () => {
    renderReport({ groups: { status: "loading", readAt: null } }, ["groups"]);
    expect(printButton()).toBeDisabled();
    expect(printButton()).toHaveAccessibleDescription(/Still being read: Group memberships\./);
    expect(screen.getByText(/^Not complete: 1 step still being read/)).toBeInTheDocument();
    fireEvent.click(printButton());
    expect(print).not.toHaveBeenCalled();
  });

  it("prints with the button", () => {
    renderReport();
    fireEvent.click(printButton());
    expect(print).toHaveBeenCalledOnce();
  });

  it("stamps the time at each print before the browser takes its snapshot, without the button", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-23T10:00:00Z"));
    const expected = (minute: string) => new RegExp(`23 December 2026.*:${minute}:00`);
    renderReport();
    expect(reportTime()).toHaveTextContent("Set at the moment of printing");

    // No act(): the time must be in the page as soon as the event has been dispatched.
    vi.setSystemTime(new Date("2026-12-23T10:05:00Z"));
    window.dispatchEvent(new Event("beforeprint"));
    expect(reportTime()).toHaveTextContent(expected("05"));
    act(() => { window.dispatchEvent(new Event("afterprint")); });
    expect(reportTime()).toHaveTextContent("Set at the moment of printing");

    vi.setSystemTime(new Date("2026-12-23T10:42:00Z"));
    window.dispatchEvent(new Event("beforeprint"));
    expect(reportTime()).toHaveTextContent(expected("42"));
  });

  it("stores nothing, sends nothing and leaves the title and address alone", () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);
    const title = document.title;
    const { href } = window.location;

    const { unmount } = renderReport({ apps: { status: "open" } }, ["apps"]);
    act(() => { window.dispatchEvent(new Event("beforeprint")); });
    fireEvent.click(printButton());
    expect(document.title).toBe(title);
    unmount();

    expect(setItem).not.toHaveBeenCalled();
    expect(localStorage).toHaveLength(0);
    expect(sessionStorage).toHaveLength(0);
    expect(document.cookie).toBe("");
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(document.title).toBe(title);
    expect(window.location.href).toBe(href);
  });
});
