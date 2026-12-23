import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Locator, type Page, type TestInfo } from "@playwright/test";

import { authenticate, installApiHarness, seedAppearance, USER_SUSPEND_CORRELATION } from "./fixtures";
import {
  APP,
  APP_PASSWORD,
  attachedState,
  DELEGATE,
  googleError,
  GROUP,
  installOffboardingTenant,
  LICENSE,
  OWNER_EMAIL,
  SECRET,
  writes,
  type TenantState
} from "./offboardingFixtures";

const ROUTE = "/directory/users/offboarding";
const TITLES = [
  "Mailbox delegates",
  "Suspend the account",
  "Connected apps",
  "App passwords",
  "Group memberships",
  "Organizational unit",
  "Licenses"
] as const;
type Title = (typeof TITLES)[number];

function desktopOnly(testInfo: TestInfo) {
  test.skip(testInfo.project.name !== "desktop", "This flow does not depend on the viewport.");
}

const step = (page: Page, title: Title) => page.getByRole("article", { name: new RegExp(`^\\d\\. ${title}$`) });
const badge = (page: Page, title: Title) => step(page, title).locator(".offboarding-step__heading .ui-badge");
const report = (page: Page) => page.getByRole("article", { name: "Offboarding report" });
const reportStep = (page: Page, title: Title) => report(page).getByRole("listitem", { name: title, exact: true });
const printButton = (page: Page) => page.getByRole("button", { name: "Print report" });
const show = (page: Page, title: Title) => step(page, title).getByRole("button", { name: `Show actions for ${title}` }).click();

async function setUp(page: Page, changes: Partial<TenantState> = {}) {
  const consoleErrors: string[] = [];
  // Chrome logs every response with an error status; the scenarios cause those on purpose.
  page.on("console", (message) => {
    if (message.type() === "error" && !message.text().startsWith("Failed to load resource:")) {
      consoleErrors.push(message.text());
    }
  });
  await authenticate(page);
  const api = await installApiHarness(page, { role: "customer_admin" });
  const tenant = await installOffboardingTenant(page, attachedState(changes));
  return {
    api,
    tenant,
    expectClean() {
      expect(consoleErrors).toEqual([]);
      expect(api.rejectedWrites).toEqual([]);
      expect(tenant.violations).toEqual([]);
    }
  };
}

async function lookUp(page: Page) {
  await page.getByLabel("Address of the user who is leaving").fill(OWNER_EMAIL);
  await page.getByRole("button", { name: "Look up user" }).click();
  await expect(page.getByRole("heading", { level: 2, name: "Alex Example" })).toBeVisible();
}

async function openUser(page: Page) {
  await page.goto(ROUTE);
  await lookUp(page);
}

async function expectAccessible(page: Page, selector: string) {
  const accessibility = await new AxeBuilder({ page })
    .include(selector)
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  expect(await page.evaluate(() =>
    document.documentElement.scrollWidth <= document.documentElement.clientWidth
  )).toBe(true);
}

/** Reauthenticates, types the confirmation and submits a change of an app or an app password. */
async function confirmSecurityChange(dialog: Locator, typed: string, action: string) {
  await dialog.getByLabel("Your WGASuite password").fill(SECRET);
  await dialog.getByRole("button", { name: "Reauthenticate and review" }).click();
  const confirm = dialog.getByRole("button", { name: action });
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(`Type “${typed}” to confirm`).fill(typed);
  await confirm.click();
}

/** The line of the report with the time of the read behind a step. */
async function readTime(page: Page, title: Title) {
  const text = await reportStep(page, title).locator(".offboarding-report__read").innerText();
  expect(text).toMatch(/Read from Google: \d/);
  return text;
}

async function suspend(page: Page) {
  await show(page, "Suspend the account");
  await step(page, "Suspend the account").getByRole("button", { name: "Suspend user" }).click();
  const dialog = page.getByRole("dialog", { name: "Suspend this user?" });
  await dialog.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: "Confirm suspension" }).click();
}

test("customer users cannot open the offboarding page and cause no Google read", async ({ page }, testInfo) => {
  desktopOnly(testInfo);
  await authenticate(page);
  const api = await installApiHarness(page, { role: "customer_user" });
  await page.goto(ROUTE);
  await expect(page.getByRole("heading", { name: "Access unavailable" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Offboarding" })).toHaveCount(0);
  expect(api.calls.some(({ path }) => path.includes("/google-workspace/users/"))).toBe(false);
});

test("a full address shows seven steps in order without any write", async ({ page }, testInfo) => {
  const { tenant, expectClean } = await setUp(page);
  const themes = { desktop: "navy-teal", laptop: "cobalt-ice", mobile: "graphite-copper" } as const;
  await seedAppearance(page, themes[testInfo.project.name as keyof typeof themes], "comfortable");
  await openUser(page);

  await expect(page.getByRole("list", { name: "Offboarding steps" }).getByRole("heading", { level: 3 }))
    .toHaveText(TITLES.map((title, index) => `${index + 1}. ${title}`));
  for (const title of TITLES) await expect(badge(page, title)).toHaveText("To do");
  await expect(report(page)).toContainText("Not complete: 7 steps of 7 not done");
  await expect(step(page, "Licenses").getByRole("button", { name: "Show actions for Licenses" })).toBeDisabled();
  await show(page, "Connected apps");
  await show(page, "Group memberships");
  await expect(page.getByRole("button", { name: `Remove from ${GROUP}` })).toBeVisible();
  await expectAccessible(page, ".offboarding");
  expect(page.url()).not.toContain("@");
  expect(writes(tenant)).toEqual([]);
  expectClean();
});

test("the shared fixtures without the security scope never read as finished", async ({ page }, testInfo) => {
  desktopOnly(testInfo);
  await authenticate(page);
  const api = await installApiHarness(page);
  await openUser(page);
  await expect(badge(page, "App passwords")).toHaveText("Unknown");
  await expect(step(page, "App passwords")).toContainText("Scope not granted");
  // Real empty answers do count.
  await expect(badge(page, "Mailbox delegates")).toHaveText("Done");
  await expect(badge(page, "Group memberships")).toHaveText("Done");
  await expect(reportStep(page, "App passwords")).toContainText("Unknown: the state could not be verified");
  await expect(report(page)).toContainText("Not complete:");
  expect(api.rejectedWrites).toEqual([]);
});

test("failed, truncated and unfinished reads are unknown until a complete read", async ({ page }, testInfo) => {
  desktopOnly(testInfo);
  const groups = Array.from({ length: 30 }, (_, index) => ({
    email: `group-${index}@northstar.example.invalid`,
    role: "MEMBER" as const
  }));
  const { tenant, expectClean } = await setUp(page, { groups, apps: [], appPasswords: [], delegates: [] });
  tenant.override("gmail-delegates/list", () => googleError(504, "google_timeout"));
  tenant.override("users/group-memberships", (body) =>
    body.page_token ? googleError(503, "google_service_unavailable") : undefined);
  tenant.override("users/security", () => ({
    status: 200,
    body: {
      user: { id: tenant.state.user.id, primary_email: OWNER_EMAIL, display_name: null },
      two_step_verification: { status: "ok", reason: null, enrolled: true, enforced: true },
      oauth_tokens: { status: "ok", reason: null, items: [], truncated: true },
      app_passwords: { status: "unavailable", reason: "temporarily_unavailable", items: [], truncated: false },
      backup_codes: { status: "ok", reason: null, available_count: 0 },
      required_scope: "https://www.googleapis.com/auth/admin.directory.user.security",
      google_request_count: 3,
      read_only: true
    }
  }));
  tenant.override("users/licenses/list", () => ({
    status: 200,
    body: {
      user: { id: tenant.state.user.id, primary_email: OWNER_EMAIL, display_name: null },
      assignments: [], unavailable_product_ids: [], incomplete: true, unchecked_sku_count: 4,
      checked_product_count: 16, google_request_count: 60, read_only: true
    }
  }));
  await openUser(page);

  const unread = ["Mailbox delegates", "Connected apps", "App passwords", "Group memberships", "Licenses"] as const;
  for (const title of unread) {
    await expect(badge(page, title)).toHaveText("Unknown");
    await expect(reportStep(page, title)).toContainText("Unknown: the state could not be verified");
  }

  for (const path of ["gmail-delegates/list", "users/group-memberships", "users/security", "users/licenses/list"]) {
    tenant.restore(path);
  }
  await page.getByRole("button", { name: "Read everything again" }).click();
  for (const title of ["Mailbox delegates", "Connected apps", "App passwords"] as const) {
    await expect(badge(page, title)).toHaveText("Done");
  }
  await expect(step(page, "Group memberships")).toContainText("30 direct group memberships remain.");
  expect(tenant.calls.filter(({ path, body }) => path === "users/group-memberships" && body.page_token)).toHaveLength(2);
  expect(writes(tenant)).toEqual([]);
  expectClean();
});

test("revoking an app is confirmed once and only the new read finishes the step", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name === "laptop", "Desktop and mobile cover the dialog in the page.");
  const { tenant, expectClean } = await setUp(page);
  await openUser(page);
  await show(page, "Connected apps");
  const panel = step(page, "Connected apps");
  await panel.getByRole("button", { name: "Load connected apps" }).click();
  await panel.getByRole("button", { name: `Revoke ${APP.name}` }).click();
  const dialog = page.getByRole("dialog", { name: `Revoke connected app: ${APP.name}` });
  await expectAccessible(page, ".user-lifecycle-modal");
  const release = tenant.hold("users/security");
  await confirmSecurityChange(dialog, `REVOKE APP ${APP.id}`, "Revoke access once");

  await expect(dialog).toBeHidden();
  await expect(badge(page, "Connected apps")).toHaveText("Reading");
  await expect(panel).not.toContainText("1 connected app remains.");
  await expect(reportStep(page, "Connected apps")).not.toContainText(APP.name);
  release();
  await expect(badge(page, "Connected apps")).toHaveText("Done");
  await expect(badge(page, "App passwords")).toHaveText("To do");
  expect(writes(tenant)).toEqual(["users/security/execute"]);
  expectClean();
});

test("an unknown suspension stays unresolved through re-reads and collapsing until it is resolved", async ({ page }, testInfo) => {
  desktopOnly(testInfo);
  const { tenant, expectClean } = await setUp(page, { delegates: [] });
  // Google applies the suspension, but the answer is lost.
  tenant.override("users/suspend", () => {
    tenant.state.user = { ...tenant.state.user, suspended: true, suspension_reason: "ADMIN" };
    return googleError(504, "google_timeout", {
      correlation_id: USER_SUSPEND_CORRELATION,
      reconciliation_available: true
    });
  });
  await openUser(page);
  await expect(badge(page, "Suspend the account")).toHaveText("To do");
  await suspend(page);

  const panel = step(page, "Suspend the account");
  const resolution = panel.getByRole("region", { name: "Resolve the unknown suspension" });
  await expect(resolution).toContainText(USER_SUSPEND_CORRELATION);

  const reads = tenant.count("users/get");
  await page.getByRole("button", { name: "Read everything again" }).click();
  await expect.poll(() => tenant.count("users/get")).toBeGreaterThan(reads);
  await expect(printButton(page)).toBeEnabled();
  await expect(resolution).toContainText(USER_SUSPEND_CORRELATION);
  await panel.getByRole("button", { name: "Hide actions for Suspend the account" }).click();
  await expect(resolution).toBeHidden();
  await show(page, "Suspend the account");
  await expect(resolution).toBeVisible();

  // Google shows the account as suspended by now, but the change itself is not resolved.
  await expect(badge(page, "Suspend the account")).toHaveText("Unknown");
  await expect(reportStep(page, "Suspend the account")).toContainText("Unknown: the state could not be verified");

  const release = tenant.hold("users/get");
  await resolution.getByLabel("Type “ACKNOWLEDGE UNKNOWN” to confirm").fill("ACKNOWLEDGE UNKNOWN");
  await resolution.getByRole("button", { name: "Check Google and resolve" }).click();
  await expect(badge(page, "Suspend the account")).toHaveText("Reading");
  release();
  await expect(badge(page, "Suspend the account")).toHaveText("Done");
  await expect(resolution).toHaveCount(0);
  expect(writes(tenant)).toEqual(["users/suspend"]);
  expect(tenant.count("users/changes/resolve-unknown")).toBe(1);
  expectClean();
});

test("delegates of a user who was already suspended when opened are blocked, never finished", async ({ page }, testInfo) => {
  desktopOnly(testInfo);
  const base = attachedState();
  const { expectClean } = await setUp(page, {
    delegates: [],
    user: { ...base.user, suspended: true, suspension_reason: "ADMIN" }
  });
  await openUser(page);
  await expect(badge(page, "Mailbox delegates")).toHaveText("Blocked");
  await expect(step(page, "Mailbox delegates")).toContainText("Gmail does not show or change the delegates of a suspended user.");
  await expect(badge(page, "Suspend the account")).toHaveText("Done");
  await expect(reportStep(page, "Mailbox delegates")).toContainText("Blocked: WGASuite cannot do this");
  expectClean();
});

for (const [name, changes, blocked] of [
  ["an administrator", { is_super_admin: true }, ["Suspend the account", "Organizational unit", "Licenses"]],
  ["an unverified administrator status", { is_super_admin: null }, ["Suspend the account", "Organizational unit", "Licenses"]],
  ["an archived user", { archived: true }, ["Mailbox delegates", "Suspend the account", "Connected apps", "App passwords", "Organizational unit", "Licenses"]]
] as const) {
  test(`protected steps are blocked with a reason for ${name}`, async ({ page }, testInfo) => {
    desktopOnly(testInfo);
    const { tenant, expectClean } = await setUp(page, { user: { ...attachedState().user, ...changes } });
    await openUser(page);
    for (const title of blocked) {
      await expect(badge(page, title)).toHaveText("Blocked");
      await expect(step(page, title).locator(".offboarding-step__detail")).not.toBeEmpty();
    }
    await show(page, "Suspend the account");
    await expect(step(page, "Suspend the account").getByRole("button", { name: "Suspend user" })).toHaveCount(0);
    expect(writes(tenant)).toEqual([]);
    expectClean();
  });
}

test("a skipped step survives a reload and only IDs are kept", async ({ page }, testInfo) => {
  desktopOnly(testInfo);
  const { tenant, expectClean } = await setUp(page);
  await openUser(page);
  await expect(badge(page, "Connected apps")).toHaveText("To do");
  await step(page, "Connected apps").getByRole("button", { name: "Skip this step" }).click();
  await expect(badge(page, "Connected apps")).toHaveText("Skipped");

  const progress = () => page.evaluate(() => ({
    session: Object.entries(sessionStorage).map(([key, value]) => [key, JSON.parse(value) as unknown]),
    everything: JSON.stringify([Object.entries(sessionStorage), Object.entries(localStorage)]) + document.title + location.href
  }));
  const stored = await progress();
  expect(stored.session).toEqual([["wgasuite.offboarding.v1", {
    version: 1,
    organizationId: "organization-northstar",
    userId: tenant.state.user.id,
    skipped: ["apps"]
  }]]);
  expect(stored.everything).not.toContain("alex");
  expect(stored.everything).not.toContain("Alex");
  expect(stored.everything).not.toContain("northstar.example.invalid");

  const lookups = tenant.count("users/lookup");
  await page.reload();
  await expect(page.getByRole("heading", { level: 2, name: "Alex Example" })).toBeVisible();
  await expect(badge(page, "Connected apps")).toHaveText("Skipped");
  await expect(reportStep(page, "Connected apps")).toContainText(`Skipped by choice. State: Open`);
  await expect(reportStep(page, "Connected apps")).toContainText(APP.name);
  expect(tenant.count("users/lookup")).toBe(lookups);
  expect((await progress()).session).toEqual(stored.session);
  expectClean();
});

test("opening a group asks first and keeps only the skipped steps", async ({ page }, testInfo) => {
  desktopOnly(testInfo);
  const { tenant, expectClean } = await setUp(page, { delegates: [] });
  await openUser(page);
  await expect(badge(page, "Connected apps")).toHaveText("To do");
  await step(page, "Connected apps").getByRole("button", { name: "Skip this step" }).click();
  await suspend(page);
  await expect(step(page, "Mailbox delegates")).toContainText("before the account was suspended");

  await page.getByText("Show 1 item for Group memberships").click();
  await page.getByRole("button", { name: `Open group ${GROUP}` }).click();
  await expect(page.getByText(`Leave this page to open ${GROUP}?`)).toBeVisible();
  await expect(page.getByRole("button", { name: "Stay" })).toBeFocused();
  await expectAccessible(page, ".offboarding");
  await page.getByRole("button", { name: "Stay" }).click();
  await expect(page.getByRole("button", { name: `Open group ${GROUP}` })).toBeFocused();
  await page.getByRole("button", { name: `Open group ${GROUP}` }).click();
  await page.getByRole("button", { name: "Leave and open the group" }).click();
  await expect(page).toHaveURL(/\/directory\/groups$/);

  await page.goBack();
  await expect(page.getByRole("heading", { level: 2, name: "Alex Example" })).toBeVisible();
  await expect(badge(page, "Connected apps")).toHaveText("Skipped");
  await expect(badge(page, "Mailbox delegates")).toHaveText("Blocked");
  expect(writes(tenant)).toEqual(["users/suspend"]);
  expectClean();
});

test("switching the organization drops the user, the skips and late answers", async ({ page }, testInfo) => {
  desktopOnly(testInfo);
  // The platform administrator sees both customers.
  await authenticate(page);
  await installApiHarness(page);
  const tenant = await installOffboardingTenant(page, attachedState());
  await openUser(page);
  await expect(badge(page, "Connected apps")).toHaveText("To do");
  await step(page, "Connected apps").getByRole("button", { name: "Skip this step" }).click();
  const release = tenant.hold("users/licenses/list");
  await step(page, "Licenses").getByRole("button", { name: "Read Licenses again" }).click();
  await expect(badge(page, "Licenses")).toHaveText("Reading");

  await page.getByRole("button", { name: /Active workspace/i }).click();
  await page.getByLabel("Customer", { exact: true }).selectOption("customer-summit");
  await expect(page.getByRole("button", { name: /Active workspace Summit Workspace Summit Systems/i })).toBeVisible();
  release();
  await expect(page.getByLabel("Address of the user who is leaving")).toBeVisible();
  await expect(page.getByText(OWNER_EMAIL)).toHaveCount(0);
  await expect(page.getByText(LICENSE.name)).toHaveCount(0);
  expect(await page.evaluate(() => sessionStorage.length)).toBe(0);
});

test("printing waits with a visible reason until every step has been read", async ({ page }, testInfo) => {
  desktopOnly(testInfo);
  const { tenant, expectClean } = await setUp(page);
  const release = tenant.hold("users/licenses/list");
  await openUser(page);
  const reason = page.getByText("Still being read: Licenses.", { exact: false });
  await expect(reason).toBeVisible();
  await expect(printButton(page)).toBeDisabled();
  await expect(report(page)).toContainText("Not complete: 1 step still being read");
  release();
  await expect(printButton(page)).toBeEnabled();
  await expect(reason).toHaveCount(0);
  expectClean();
});

for (const theme of ["navy-teal", "graphite-copper"] as const) {
  test(`only the report is printed, black on white, from ${theme}`, async ({ page }, testInfo) => {
    desktopOnly(testInfo);
    const { expectClean } = await setUp(page);
    await seedAppearance(page, theme, "comfortable");
    await openUser(page);
    await show(page, "Connected apps");
    await expect(printButton(page)).toBeEnabled();

    // Reads the page at the moment of printing, as the browser does for Ctrl+P.
    await page.evaluate(() => {
      window.addEventListener("beforeprint", () => {
        document.documentElement.dataset.printed = document.querySelector(".offboarding-report")?.textContent ?? "";
      });
    });
    const before = Date.now();
    const pdf = await page.pdf({ format: "A4", printBackground: true });
    expect(pdf.length).toBeGreaterThan(1000);
    const printed = await page.locator("html").getAttribute("data-printed");
    expect(printed).toContain(OWNER_EMAIL);
    const time = /Time of this report(\d+ \w+ \d{4}) at (\d\d:\d\d:\d\d)/.exec(printed ?? "");
    expect(time).not.toBeNull();
    const stamp = Date.parse(`${time?.[1]} ${time?.[2]}`);
    expect(Math.abs(stamp - before)).toBeLessThan(60_000);

    await page.emulateMedia({ media: "print" });
    await expect(report(page)).toBeVisible();
    await expect(page.getByRole("heading", { level: 1 })).toBeHidden();
    await expect(page.locator(".premium-sidebar")).toBeHidden();
    await expect(page.locator(".offboarding-steps")).toBeHidden();
    await expect(printButton(page)).toBeHidden();
    const visible = await page.evaluate(() => {
      const root = document.querySelector(".offboarding-report");
      const outside: string[] = [];
      const colors = new Set<string>();
      for (const element of Array.from(document.body.querySelectorAll("*"))) {
        if (element.getClientRects().length === 0) continue;
        if (root?.contains(element)) {
          const style = getComputedStyle(element);
          colors.add(`${style.color} on ${style.backgroundColor}`);
        } else if (!element.contains(root)) outside.push(element.tagName);
      }
      return { outside, colors: [...colors], canvas: getComputedStyle(document.documentElement).backgroundColor };
    });
    expect(visible).toEqual({
      outside: [],
      colors: ["rgb(0, 0, 0) on rgb(255, 255, 255)"],
      canvas: "rgb(255, 255, 255)"
    });
    expectClean();
  });
}

test("a full offboarding sends one confirmed write per change and ends with an honest report", async ({ page }, testInfo) => {
  desktopOnly(testInfo);
  test.slow();
  const { tenant, expectClean } = await setUp(page);
  await openUser(page);

  await show(page, "Mailbox delegates");
  await step(page, "Mailbox delegates").getByRole("button", { name: "Remove" }).click();
  await page.getByRole("dialog", { name: "Revoke mailbox access?" }).getByRole("button", { name: "Revoke access" }).click();
  await expect(badge(page, "Mailbox delegates")).toHaveText("Done");
  await expect(step(page, "Mailbox delegates")).not.toContainText(DELEGATE);

  const delegatesReadAt = await readTime(page, "Mailbox delegates");

  await suspend(page);
  await expect(badge(page, "Suspend the account")).toHaveText("Done");

  await show(page, "Connected apps");
  await page.getByRole("button", { name: "Load connected apps" }).click();
  await page.getByRole("button", { name: `Revoke ${APP.name}` }).click();
  await confirmSecurityChange(page.getByRole("dialog"), `REVOKE APP ${APP.id}`, "Revoke access once");
  await expect(badge(page, "Connected apps")).toHaveText("Done");

  await show(page, "App passwords");
  await page.getByRole("button", { name: "Load app passwords" }).click();
  await page.getByRole("button", { name: `Delete app password ${APP_PASSWORD.name}` }).click();
  await confirmSecurityChange(page.getByRole("dialog"), `DELETE APP PASSWORD ${APP_PASSWORD.id}`, "Delete app password once");
  await expect(badge(page, "App passwords")).toHaveText("Done");

  await show(page, "Group memberships");
  await page.getByRole("button", { name: `Remove from ${GROUP}` }).click();
  await page.getByRole("dialog", { name: "Confirm membership remove" }).getByRole("button", { name: "Confirm remove" }).click();
  await expect(badge(page, "Group memberships")).toHaveText("Done");

  await show(page, "Organizational unit");
  await page.getByRole("button", { name: "Move to Organizational Unit" }).click();
  const move = page.getByRole("dialog", { name: `Move ${OWNER_EMAIL}` });
  await move.getByRole("treeitem", { name: /Northstar Workspace/ }).click();
  await move.getByRole("button", { name: "Review move" }).click();
  await move.getByRole("checkbox").check();
  await move.getByRole("button", { name: "Confirm move" }).click();
  await expect(badge(page, "Organizational unit")).toHaveText("Done");

  // Gmail no longer answers for the suspended owner; the read before the suspension stays the proof.
  await page.getByRole("button", { name: "Read everything again" }).click();
  await expect(badge(page, "Mailbox delegates")).toHaveText("Done");
  await expect(step(page, "Mailbox delegates")).toContainText("before the account was suspended");
  await expect(reportStep(page, "Mailbox delegates")).toContainText(delegatesReadAt);

  await show(page, "Licenses");
  await page.getByRole("button", { name: "Load licenses" }).click();
  await page.getByRole("button", { name: `Remove ${LICENSE.name}` }).click();
  const license = page.getByRole("dialog", { name: "Remove license" });
  await license.getByRole("checkbox").check();
  await license.getByLabel("Your WGASuite password").fill(SECRET);
  await license.getByRole("button", { name: "Reauthenticate and review" }).click();
  await license.getByLabel(`Type “REMOVE LICENSE ${OWNER_EMAIL}” to confirm`).fill(`REMOVE LICENSE ${OWNER_EMAIL}`);
  await license.getByRole("button", { name: "Remove license once" }).click();
  await expect(badge(page, "Licenses")).toHaveText("Done");

  await expect(page.getByText("All steps are done", { exact: true })).toBeVisible();
  await expect(report(page)).toContainText("Complete: all 7 steps are done");
  await expect(reportStep(page, "Mailbox delegates")).toContainText("cannot be checked again now");
  await expect(reportStep(page, "Mailbox delegates")).toContainText(delegatesReadAt);
  expect(writes(tenant)).toEqual([
    "gmail-delegates/remove",
    "users/suspend",
    "users/security/execute",
    "users/security/execute",
    "groups/members/remove",
    "users/orgunit",
    "users/licenses/changes/execute"
  ]);
  expectClean();
});
