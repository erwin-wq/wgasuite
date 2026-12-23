import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { authenticate, group, installApiHarness, seedAppearance } from "./fixtures";

const routes = [
  { path: "/overview", title: "Workspace overview", marker: ".overview-action-list" },
  { path: "/directory/users", title: "User directory", marker: ".user-directory" },
  { path: "/directory/users/lookup", title: "Exact user lookup", marker: ".user-lookup" },
  { path: "/directory/users/deleted", title: "Deleted users", marker: ".deleted-user-inventory" },
  { path: "/directory/users/offboarding", title: "Offboard a user", marker: ".user-lookup" },
  { path: "/directory/groups", title: "Groups", marker: ".group-management" },
  { path: "/directory/domains", title: "Domains", marker: ".domains-inventory" },
  { path: "/directory/admin-roles", title: "Admin roles & assignments", marker: ".admin-roles-inventory" },
  { path: "/directory/licenses", title: "Licenses", marker: ".licenses-inventory" },
  { path: "/directory/org-units", title: "Organizational units", marker: ".organizational-units" },
  { path: "/gmail/delegations", title: "Gmail delegations", marker: ".gmail-mailbox-lookup" },
  { path: "/settings/connections", title: "Connections", marker: ".workspace-connection-overview" },
  { path: "/administration/workspace-tenants", title: "Workspace tenants", marker: ".workspace-tenants-dashboard" },
  { path: "/administration/customers", title: "Customers", marker: "[aria-label='Customer administration']" },
  { path: "/administration/organizations", title: "Organizations", marker: "[aria-label='Organization administration']" },
  { path: "/platform", title: "Platform administration", marker: "[aria-label='Platform support overview']" }
] as const;

const themes = ["navy-teal", "cobalt-ice", "graphite-copper"] as const;
const densities = ["comfortable", "compact"] as const;

async function expectHealthyPage(page: Page): Promise<void> {
  await expect(page.locator(".premium-app-shell")).toBeVisible();
  await expect(page.locator("vite-error-overlay")).toHaveCount(0);
  const dimensions = await page.evaluate(() => ({
    clientWidth: document.documentElement.clientWidth,
    scrollWidth: document.documentElement.scrollWidth
  }));
  expect(dimensions.scrollWidth).toBeLessThanOrEqual(dimensions.clientWidth);
}

for (const [index, route] of routes.entries()) {
  test(`${route.path} renders its accepted route contract`, async ({ page }, testInfo) => {
    const consoleErrors: string[] = [];
    page.on("console", (message) => { if (message.type() === "error") consoleErrors.push(message.text()); });
    await authenticate(page);
    const theme = themes[(index + testInfo.project.name.length) % themes.length];
    const density = densities[(index + testInfo.project.name.length) % densities.length];
    await seedAppearance(page, theme, density);
    const api = await installApiHarness(page);

    await page.goto(route.path);
    await expect(page).toHaveURL(route.path);
    await expect(page.getByRole("heading", { level: 1, name: route.title })).toBeVisible();
    await expect(page.locator(route.marker)).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    await expect(page.locator("html")).toHaveAttribute("data-density", density);
    await expectHealthyPage(page);
    const accessibility = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
      .analyze();
    expect(accessibility.violations).toEqual([]);
    expect(page.url()).not.toContain("@");
    expect(consoleErrors).toEqual([]);
    expect(api.rejectedWrites).toEqual([]);
  });
}

test("login, logout, direct routes, history, reload and session expiry remain coherent", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "One browser profile is sufficient for the authentication contract.");
  const api = await installApiHarness(page);
  await page.goto("/directory/groups");
  await expect(page).toHaveURL(/\/login$/);
  await page.getByLabel("Email").fill("operator@example.invalid");
  await page.getByLabel("Password").fill("fictional-password");
  await page.getByRole("button", { name: "Inloggen" }).click();
  await expect(page).toHaveURL(/\/directory\/groups$/);

  await page.getByRole("link", { name: "Organizational units", exact: true }).click();
  await expect(page).toHaveURL(/\/directory\/org-units$/);
  await page.goBack();
  await expect(page).toHaveURL(/\/directory\/groups$/);
  await page.goForward();
  await expect(page).toHaveURL(/\/directory\/org-units$/);
  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "Organizational units" })).toBeVisible();

  await page.getByRole("button", { name: /Account and appearance/ }).click();
  await page.getByRole("menuitem", { name: "Logout" }).click();
  await expect(page).toHaveURL(/\/login$/);
  await expect.poll(() => page.evaluate(() => localStorage.getItem("wgasuite.authToken"))).toBeNull();
  expect(api.rejectedWrites).toEqual([]);

  const expired = await page.context().newPage();
  await expired.addInitScript(() => localStorage.setItem("wgasuite.authToken", "expired-fictional-token"));
  await installApiHarness(expired, { expiredSession: true });
  await expired.goto("/overview");
  await expect(expired).toHaveURL(/\/login$/);
  await expect.poll(() => expired.evaluate(() => localStorage.getItem("wgasuite.authToken"))).toBeNull();
});

test("OU occupancy loads on demand with an accessible incomplete state", async ({ page }, testInfo) => {
  test.skip(!["desktop", "mobile"].includes(testInfo.project.name), "Desktop and mobile cover the occupancy panel.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") consoleErrors.push(message.text()); });
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/org-units");
  if (testInfo.project.name === "mobile") {
    await page.getByRole("button", { name: "Details" }).click();
  }
  const panel = page.locator(".ou-occupancy");
  await expect(panel.getByRole("heading", { name: "Occupancy and admin coverage" })).toBeVisible();
  expect(api.calls.filter((call) => call.path.endsWith("/orgunits/occupancy"))).toHaveLength(0);
  await panel.getByRole("button", { name: "Load occupancy" }).click();
  await expect(panel.getByText("User count incomplete")).toBeVisible();
  await expect(panel.getByText("at least 10000")).toBeVisible();
  await expect(panel.getByText("Fictional Help Desk Admin")).toBeVisible();
  await expectHealthyPage(page);
  const accessibility = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("guarded user creation preflight is responsive and remains read-only", async ({ page }, testInfo) => {
  test.skip(!["desktop", "mobile"].includes(testInfo.project.name), "Desktop and mobile cover the creation dialog.");
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/users");
  await page.getByRole("button", { name: "Create user" }).click();

  const dialog = page.getByRole("dialog", { name: "Create Google Workspace user" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel("Verified domain")).toHaveValue("northstar.example.invalid");
  await expect(dialog.getByLabel("Organizational Unit")).toHaveValue("id:root");
  await expect(dialog.getByLabel("Organizational Unit")).not.toContainText("Workspace Guests");
  await expect(dialog.getByLabel("One-time initial password")).not.toHaveValue("");
  await expectHealthyPage(page);
  const accessibility = await new AxeBuilder({ page })
    .include(".user-create-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("theme and density persist without exposing account or tenant identifiers", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "One browser profile is sufficient for persistence coverage.");
  await authenticate(page);
  await installApiHarness(page);
  await page.goto("/overview");
  await page.getByRole("button", { name: /Account and appearance/ }).click();
  await page.getByRole("menuitemradio", { name: /Graphite & Copper/ }).click();
  await page.getByRole("menuitemradio", { name: /Compact/ }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "graphite-copper");
  await expect(page.locator("html")).toHaveAttribute("data-density", "compact");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "graphite-copper");
  await expect(page.locator("html")).toHaveAttribute("data-density", "compact");
  const storage = await page.evaluate(() => JSON.stringify(localStorage));
  expect(storage).not.toContain("operator@example.invalid");
  expect(storage).not.toContain("customer-northstar");
  expect(storage).not.toContain("organization-northstar");

  await page.getByRole("button", { name: /Account and appearance/ }).click();
  await page.getByRole("menuitem", { name: "Logout" }).click();
  await page.getByLabel("Email").fill("second@example.invalid");
  await page.getByLabel("Password").fill("fictional-password");
  await page.getByRole("button", { name: "Inloggen" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "navy-teal");
  await expect(page.locator("html")).toHaveAttribute("data-density", "comfortable");

  await page.getByRole("button", { name: /Account and appearance/ }).click();
  await page.getByRole("menuitem", { name: "Logout" }).click();
  await page.getByLabel("Email").fill("operator@example.invalid");
  await page.getByLabel("Password").fill("fictional-password");
  await page.getByRole("button", { name: "Inloggen" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "graphite-copper");
  await expect(page.locator("html")).toHaveAttribute("data-density", "compact");
});

test("staged connection replacement preserves active-state messaging through explicit promotion", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const appearances = {
    desktop: ["navy-teal", "comfortable"],
    laptop: ["cobalt-ice", "compact"],
    mobile: ["graphite-copper", "compact"]
  } as const;
  const [theme, density] = appearances[testInfo.project.name as keyof typeof appearances];
  await seedAppearance(page, theme, density);
  const api = await installApiHarness(page);

  await page.goto("/administration/workspace-tenants");
  await page.getByRole("button", { name: /View details for Northstar Google Workspace/ }).click();
  await page.getByRole("button", { name: "Replace or repair" }).click();
  await expect(page.getByRole("heading", { name: "Replace or repair the active connection" })).toBeVisible();
  await page.getByRole("button", { name: /Rotate credentials/ }).click();
  await expect(page.getByText(/active connection remains unchanged/i)).toBeVisible();
  const activeRevision = page.locator(".onboarding-review div").filter({
    has: page.getByText("Active revision", { exact: true })
  });
  await expect(activeRevision).toContainText("4");
  const promote = page.getByRole("button", { name: "Promote verified candidate" });
  await expect(promote).toBeDisabled();
  await page.getByRole("button", { name: "Verify tenant identity" }).click();
  await expect(promote).toBeEnabled();
  page.once("dialog", (dialog) => dialog.accept());
  await promote.click();
  await expect.poll(
    () => api.calls.filter((call) => call.path.endsWith("/promote")).length
  ).toBe(1);
  await expect(page.getByRole("heading", { name: "Replace or repair the active connection" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /View details for Northstar Google Workspace/ })).toBeVisible();
  await expectHealthyPage(page);
  const accessibility = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
  if (process.env.QA_SCREENSHOT_DIR) {
    await page.screenshot({
      path: `${process.env.QA_SCREENSHOT_DIR}/mt-0025-${testInfo.project.name}.png`,
      fullPage: false
    });
  }
});

test("tenant lifecycle dialogs explain bounded impact without issuing a transition", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const appearances = {
    desktop: ["navy-teal", "comfortable"],
    laptop: ["cobalt-ice", "compact"],
    mobile: ["graphite-copper", "compact"]
  } as const;
  const [theme, density] = appearances[testInfo.project.name as keyof typeof appearances];
  await seedAppearance(page, theme, density);
  const api = await installApiHarness(page);

  await page.goto("/administration/workspace-tenants");
  await page.getByRole("button", { name: /View details for Northstar Google Workspace/ }).click();
  await page.getByRole("button", { name: "Disable", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Disable Workspace tenant" })).toBeVisible();
  await expect(page.getByText(/preserving the verified binding and history/i)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("heading", { name: "Disable Workspace tenant" })).toHaveCount(0);

  await page.getByRole("button", { name: "Disconnect", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Disconnect Workspace tenant" })).toBeVisible();
  await expect(page.getByText(/does not revoke Google keys/i)).toBeVisible();
  const submit = page.getByRole("button", { name: "Disconnect tenant" });
  await expect(submit).toBeDisabled();
  await page.getByLabel("Type DISCONNECT to continue").fill("DISCONNECT");
  await expect(submit).toBeEnabled();
  await expect(page.getByText(/Customer, Organization, assessments, findings, DREAD scores/i)).toBeVisible();
  await expectHealthyPage(page);
  const accessibility = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
  if (process.env.QA_SCREENSHOT_DIR) {
    await page.screenshot({
      path: `${process.env.QA_SCREENSHOT_DIR}/mt-0026a-${testInfo.project.name}.png`,
      fullPage: false
    });
  }
});

test("permanent removal danger zone defaults to connector-only and remains non-destructive", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page, { workspaceTenantState: "disconnected" });
  await page.goto("/administration/workspace-tenants");
  await page.getByRole("button", { name: /View details for Northstar Google Workspace/ }).click();
  await page.getByRole("button", { name: /permanently remove local tenant/i }).click();

  await expect(page.getByRole("heading", { name: "Permanent tenant removal" })).toBeVisible();
  await expect(page.getByLabel("Removal scope")).toHaveValue("connector_only");
  await expect(page.getByText(/does not revoke service-account keys/i)).toBeVisible();
  await page.getByLabel("Removal scope").selectOption("connector_and_organization");
  await expect(page.getByLabel("Removal scope")).toHaveValue("connector_and_organization");
  await expect(page.getByRole("button", { name: "Generate impact plan" })).toBeDisabled();
  await expectHealthyPage(page);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
  if (process.env.QA_SCREENSHOT_DIR) {
    await page.screenshot({
      path: `${process.env.QA_SCREENSHOT_DIR}/mt-0026b-${testInfo.project.name}.png`,
      fullPage: false
    });
  }
});

test("tenant switching rejects stale directory state and keeps identifiers out of the URL", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "One desktop flow is sufficient for tenant invalidation coverage.");
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/users");
  await expect(page.getByText("alex@northstar.example.invalid")).toBeVisible();

  await page.getByRole("button", { name: /Active workspace/i }).click();
  await page.getByLabel("Customer", { exact: true }).selectOption("customer-summit");
  await expect(page.getByRole("button", { name: /Active workspace Summit Workspace Summit Systems/i })).toBeVisible();
  await expect(page.getByText("sam@summit.example.invalid")).toBeVisible();
  await expect(page.getByText("alex@northstar.example.invalid")).toHaveCount(0);
  expect(page.url()).not.toContain("customer-");
  expect(page.url()).not.toContain("organization-");
  expect(page.url()).not.toContain("@");
  expect(api.rejectedWrites).toEqual([]);
});

test("user alias, Groups, Gmail and connector workflows render authoritative read-only results", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "One desktop flow is sufficient for domain workflow coverage.");
  await authenticate(page);
  const api = await installApiHarness(page);

  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();
  await expect(page.getByRole("article", { name: "Google Workspace user result" })).toContainText("Alex Example");
  await expect(page.getByRole("heading", { name: "Work profile" })).toBeVisible();
  await expect(page.getByText("Platform Engineer")).toBeVisible();
  await expect(page.getByText("Withheld by privacy policy")).toHaveCount(2);
  expect(page.url()).not.toContain("@");

  await page.getByRole("link", { name: "Groups", exact: true }).click();
  await page.getByRole("button", { name: "View members" }).click();
  await expect(page.getByRole("heading", { name: "Northstar Team" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Direct members", exact: true })).toBeVisible();

  await page.getByRole("link", { name: "Delegations", exact: true }).click();
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Find mailbox" }).click();
  await expect(page.getByRole("heading", { name: "Existing delegates" })).toBeVisible();
  await expect(page.getByText("No delegates")).toBeVisible();

  await page.getByRole("link", { name: "Connections", exact: true }).click();
  await expect(page.getByLabel("Google Workspace connection status")).toContainText("Connected");
  expect(api.rejectedWrites).toEqual([]);
});

test("profile and primary-email previews are accessible, responsive and do not execute writes", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const appearances = {
    desktop: ["navy-teal", "comfortable"],
    laptop: ["cobalt-ice", "compact"],
    mobile: ["graphite-copper", "compact"]
  } as const;
  const [theme, density] = appearances[testInfo.project.name as keyof typeof appearances];
  await seedAppearance(page, theme, density);
  const api = await installApiHarness(page);

  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();

  await page.getByRole("button", { name: "Edit profile" }).click();
  const profileDialog = page.getByRole("dialog", { name: "Edit work profile" });
  await expect(profileDialog).toBeVisible();
  await profileDialog.getByLabel("Department").fill("Platform");
  await profileDialog.getByRole("button", { name: "Review changes" }).click();
  await expect(profileDialog.getByText("Only the listed work-profile fields will change", { exact: false })).toBeVisible();
  await expect(profileDialog.getByRole("button", { name: "Confirm one update" })).toBeEnabled();
  let accessibility = await new AxeBuilder({ page })
    .include(".user-profile-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "Change primary email" }).click();
  const renameDialog = page.getByRole("dialog", { name: "Change primary email" });
  await renameDialog.getByLabel("New primary email").fill("alex.renamed@northstar.example.invalid");
  await renameDialog.getByRole("button", { name: "Review rename" }).click();
  const confirmRename = renameDialog.getByRole("button", { name: "Confirm one rename" });
  await expect(confirmRename).toBeDisabled();
  await renameDialog.getByLabel(/Type alex\.renamed@northstar\.example\.invalid/).fill("alex.renamed@northstar.example.invalid");
  await expect(confirmRename).toBeEnabled();
  accessibility = await new AxeBuilder({ page })
    .include(".user-profile-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await expectHealthyPage(page);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
  expect(api.calls.some((call) => call.path.endsWith("/users/profile"))).toBe(false);
  expect(api.calls.some((call) => call.path.endsWith("/users/rename"))).toBe(false);
  if (process.env.QA_SCREENSHOT_DIR) {
    await page.screenshot({
      path: `${process.env.QA_SCREENSHOT_DIR}/gw-0062-${testInfo.project.name}.png`,
      fullPage: false
    });
  }
});

test("password reset preview is secret-safe, accessible and responsive without executing a write", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const appearances = {
    desktop: ["navy-teal", "comfortable"],
    laptop: ["cobalt-ice", "compact"],
    mobile: ["graphite-copper", "compact"]
  } as const;
  const [theme, density] = appearances[testInfo.project.name as keyof typeof appearances];
  await seedAppearance(page, theme, density);
  const api = await installApiHarness(page);

  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();
  await page.getByRole("button", { name: "Reset password" }).click();
  const dialog = page.getByRole("dialog", { name: "Reset Google password" });
  await expect(dialog.getByLabel("New temporary Google password")).not.toHaveValue("");
  await dialog.getByLabel("Approved reason").selectOption("account_recovery");
  await dialog.getByLabel("Your WGASuite password").fill("fictional-local-auth-marker");
  await dialog.getByRole("button", { name: "Reauthenticate and review" }).click();
  await expect(dialog.getByText("One no-retry submission")).toBeVisible();
  await expect(dialog.getByText("External identity providers are unchanged.")).toBeVisible();
  const confirm = dialog.getByRole("button", { name: "Confirm and submit once" });
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/Type “RESET alex@northstar\.example\.invalid”/).fill(
    "RESET alex@northstar.example.invalid"
  );
  await expect(confirm).toBeEnabled();

  const accessibility = await new AxeBuilder({ page })
    .include(".user-password-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await expectHealthyPage(page);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
  expect(api.calls.some((call) => call.path.endsWith("/users/password/reset"))).toBe(false);
});

test("user deletion danger dialog is accessible, responsive and never executes without approval", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const appearances = {
    desktop: ["graphite-copper", "comfortable"],
    laptop: ["navy-teal", "compact"],
    mobile: ["cobalt-ice", "compact"]
  } as const;
  const [theme, density] = appearances[testInfo.project.name as keyof typeof appearances];
  await seedAppearance(page, theme, density);
  const api = await installApiHarness(page);

  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();
  await page.getByRole("button", { name: "Delete user" }).click();
  const dialog = page.getByRole("dialog", { name: "Delete Google Workspace user" });
  await expect(dialog.getByText("Before you delete")).toBeVisible();
  const prepare = dialog.getByRole("button", { name: "Reauthenticate and review deletion" });
  await dialog.getByLabel("Approved reason").selectOption("offboarding");
  await dialog.getByLabel("Your WGASuite password").fill("fictional-local-auth-marker");
  await expect(prepare).toBeDisabled();

  const formAccessibility = await new AxeBuilder({ page })
    .include(".user-lifecycle-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(formAccessibility.violations).toEqual([]);

  await dialog.getByRole("checkbox", { name: /required data was transferred/ }).check();
  await prepare.click();
  await expect(dialog.getByText("One no-retry deletion")).toBeVisible();
  await expect(dialog.getByText(/not transferred by WGASuite/)).toBeVisible();
  const confirm = dialog.getByRole("button", { name: "Delete account once" });
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/Type “DELETE alex@northstar\.example\.invalid”/).fill(
    "alex@northstar.example.invalid"
  );
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/Type “DELETE alex@northstar\.example\.invalid”/).fill(
    "DELETE alex@northstar.example.invalid"
  );
  await expect(confirm).toBeEnabled();

  const previewAccessibility = await new AxeBuilder({ page })
    .include(".user-lifecycle-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(previewAccessibility.violations).toEqual([]);
  await expectHealthyPage(page);
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
  expect(api.calls.some((call) => /\/users\/delete$/.test(call.path))).toBe(false);
});

test("user restore danger dialog is accessible, responsive and never executes without approval", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const appearances = {
    desktop: ["navy-teal", "comfortable"],
    laptop: ["graphite-copper", "compact"],
    mobile: ["cobalt-ice", "compact"]
  } as const;
  const [theme, density] = appearances[testInfo.project.name as keyof typeof appearances];
  await seedAppearance(page, theme, density);
  const api = await installApiHarness(page);

  await page.goto("/directory/users/deleted");
  await page.getByRole("button", { name: "Restore former@northstar.example.invalid" }).click();
  const dialog = page.getByRole("dialog", { name: "Restore deleted Google Workspace user" });
  await expect(dialog.getByText("What a restore does and does not do")).toBeVisible();
  const unitSelect = dialog.getByLabel("Restore into organizational unit");
  await expect(unitSelect).toBeEnabled();
  await expect(unitSelect.locator("option")).toHaveText([
    "Select an organizational unit",
    "/",
    "/Engineering"
  ]);
  const prepare = dialog.getByRole("button", { name: "Reauthenticate and review restore" });
  await unitSelect.selectOption("id:engineering");
  await dialog.getByLabel("Approved reason").selectOption("deleted_in_error");
  await dialog.getByLabel("Your WGASuite password").fill("fictional-local-auth-marker");
  await expect(prepare).toBeDisabled();

  const formAccessibility = await new AxeBuilder({ page })
    .include(".user-lifecycle-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(formAccessibility.violations).toEqual([]);

  await dialog.getByRole("checkbox", { name: /not necessarily all of its data/ }).check();
  await prepare.click();
  await expect(dialog.getByText("One no-retry restore request")).toBeVisible();
  await expect(dialog.getByText(/does not claim that mail, Drive/)).toBeVisible();
  const confirm = dialog.getByRole("button", { name: "Restore account once" });
  await expect(confirm).toBeDisabled();
  const typed = dialog.getByLabel(/Type “RESTORE former@northstar\.example\.invalid”/);
  await typed.fill("DELETE former@northstar.example.invalid");
  await expect(confirm).toBeDisabled();
  await typed.fill("RESTORE former@northstar.example.invalid");
  await expect(confirm).toBeEnabled();

  const previewAccessibility = await new AxeBuilder({ page })
    .include(".user-lifecycle-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(previewAccessibility.violations).toEqual([]);
  await expectHealthyPage(page);
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
  expect(api.calls.some((call) => /\/users\/undelete$/.test(call.path))).toBe(false);
  expect(api.calls.some((call) => /\/users\/delete(\/|$)/.test(call.path))).toBe(false);
});

async function storedSessionToken(page: Page): Promise<string | null> {
  return page.evaluate(() => localStorage.getItem("wgasuite.authToken"));
}

test("a rejected WGASuite password in the delete and restore dialogs keeps the session", async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    // The browser logs the deliberately rejected 401 responses as failed resources.
    if (message.type() === "error" && !message.text().includes("401")) consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  const authorizationHeaders: Array<string | undefined> = [];
  for (const [operation, code] of [
    ["delete", "google_user_delete_reauthentication_failed"],
    ["undelete", "google_user_undelete_reauthentication_failed"]
  ] as const) {
    let rejected = false;
    await page.route(`**/google-workspace/users/${operation}/reauthenticate`, async (route) => {
      authorizationHeaders.push(route.request().headers().authorization);
      if (rejected) return route.fallback();
      rejected = true;
      return route.fulfill({
        status: 401,
        contentType: "application/json",
        body: JSON.stringify({ detail: { code, message: "Recent reauthentication failed." } })
      });
    });
  }

  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();
  await page.getByRole("button", { name: "Delete user" }).click();
  const deleteDialog = page.getByRole("dialog", { name: "Delete Google Workspace user" });
  await deleteDialog.getByLabel("Approved reason").selectOption("offboarding");
  await deleteDialog.getByRole("checkbox", { name: /required data was transferred/ }).check();
  await deleteDialog.getByLabel("Your WGASuite password").fill("wrong-local-password");
  await deleteDialog.getByRole("button", { name: "Reauthenticate and review deletion" }).click();
  await expect(deleteDialog.getByText("Your WGASuite password was not accepted. No deletion was prepared.")).toBeVisible();
  expect(await storedSessionToken(page)).toBe("fictional-e2e-token");
  await deleteDialog.getByLabel("Your WGASuite password").fill("fictional-local-auth-marker");
  await deleteDialog.getByRole("button", { name: "Reauthenticate and review deletion" }).click();
  await expect(deleteDialog.getByText("One no-retry deletion")).toBeVisible();
  await deleteDialog.getByRole("button", { name: "Cancel" }).click();

  await page.goto("/directory/users/deleted");
  await page.getByRole("button", { name: "Restore former@northstar.example.invalid" }).click();
  const restoreDialog = page.getByRole("dialog", { name: "Restore deleted Google Workspace user" });
  const unitSelect = restoreDialog.getByLabel("Restore into organizational unit");
  await expect(unitSelect).toBeEnabled();
  await unitSelect.selectOption("id:engineering");
  await restoreDialog.getByLabel("Approved reason").selectOption("deleted_in_error");
  await restoreDialog.getByRole("checkbox", { name: /not necessarily all of its data/ }).check();
  await restoreDialog.getByLabel("Your WGASuite password").fill("wrong-local-password");
  await restoreDialog.getByRole("button", { name: "Reauthenticate and review restore" }).click();
  await expect(restoreDialog.getByText("Your WGASuite password was not accepted. No restore was prepared.")).toBeVisible();
  expect(await storedSessionToken(page)).toBe("fictional-e2e-token");
  await restoreDialog.getByLabel("Your WGASuite password").fill("fictional-local-auth-marker");
  await restoreDialog.getByRole("button", { name: "Reauthenticate and review restore" }).click();
  await expect(restoreDialog.getByText("One no-retry restore request")).toBeVisible();
  await restoreDialog.getByRole("button", { name: "Cancel" }).click();

  await expect(page.getByRole("heading", { level: 1, name: "Deleted users" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Inloggen" })).toHaveCount(0);
  expect(authorizationHeaders).toEqual(Array(4).fill("Bearer fictional-e2e-token"));
  await expectHealthyPage(page);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
  expect(api.calls.some((call) => /\/users\/(delete|undelete)$/.test(call.path))).toBe(false);
});

test("a failed deletion can be reviewed again and confirmed with a fresh typed confirmation", async ({ page }) => {
  await authenticate(page);
  const api = await installApiHarness(page);
  const executions: Array<Record<string, unknown>> = [];
  await page.route("**/google-workspace/users/delete", async (route) => {
    executions.push(route.request().postDataJSON() ?? {});
    if (executions.length === 1) {
      return route.fulfill({
        status: 409,
        contentType: "application/json",
        body: JSON.stringify({ detail: { code: "google_api_error", message: "Google rejected the deletion." } })
      });
    }
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        operation: "user_delete",
        target_google_id: "user-fictional",
        primary_email: "alex@northstar.example.invalid",
        outcome: "deleted",
        message: "Google accepted the deletion request."
      })
    });
  });

  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();
  await page.getByRole("button", { name: "Delete user" }).click();
  const dialog = page.getByRole("dialog", { name: "Delete Google Workspace user" });
  await dialog.getByLabel("Approved reason").selectOption("offboarding");
  await dialog.getByRole("checkbox", { name: /required data was transferred/ }).check();
  const review = async () => {
    await dialog.getByLabel("Your WGASuite password").fill("fictional-local-auth-marker");
    await dialog.getByRole("button", { name: "Reauthenticate and review deletion" }).click();
    await expect(dialog.getByText("One no-retry deletion")).toBeVisible();
  };
  const typed = dialog.getByLabel(/Type “DELETE alex@northstar\.example\.invalid”/);
  const confirm = dialog.getByRole("button", { name: "Delete account once" });

  await review();
  await typed.fill("DELETE alex@northstar.example.invalid");
  await confirm.click();
  await expect(dialog.getByText("Google rejected the deletion.")).toBeVisible();

  await review();
  await expect(typed).toHaveValue("");
  await expect(confirm).toBeDisabled();
  await typed.fill("DELETE alex@northstar.example.invalid");
  await confirm.click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText("Deletion accepted")).toBeVisible();
  expect(executions).toHaveLength(2);
  expect(executions.every((payload) => payload.typed_confirmation === "DELETE alex@northstar.example.invalid")).toBe(true);
  await page.getByRole("button", { name: "Clear" }).click();
  await expect(page.getByText("Deletion accepted")).toHaveCount(0);
  await expectHealthyPage(page);
  expect(api.rejectedWrites).toEqual([]);
});

test("customer administrators see deleted users but no restore action", async ({ page }) => {
  await authenticate(page);
  const api = await installApiHarness(page, { role: "customer_admin" });

  await page.goto("/directory/users/deleted");
  await expect(page.getByText("former@northstar.example.invalid")).toBeVisible();
  await expect(page.getByText("Restoring a deleted user requires the WGASuite platform administrator role.")).toBeVisible();
  await expect(page.getByRole("button", { name: /^Restore / })).toHaveCount(0);
  await expectHealthyPage(page);
  expect(api.calls.some((call) => /\/users\/undelete/.test(call.path))).toBe(false);
});

for (const role of ["customer_user"] as const) {
  test(`${role} cannot open the customer-admin Deleted users page`, async ({ page }) => {
    await authenticate(page);
    const api = await installApiHarness(page, { role });
    await page.goto("/directory/users/deleted");
    await expect(page.getByRole("heading", { name: "Access unavailable" })).toBeVisible();
    await expect(page.getByRole("link", { name: /Deleted users/ })).toHaveCount(0);
    expect(api.calls.some((call) => /\/users\/deleted\/list$/.test(call.path))).toBe(false);
  });
}

test("user alias add and remove previews are accessible, responsive and remain read-only", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const appearances = {
    desktop: ["navy-teal", "comfortable"],
    laptop: ["cobalt-ice", "compact"],
    mobile: ["graphite-copper", "compact"]
  } as const;
  const [theme, density] = appearances[testInfo.project.name as keyof typeof appearances];
  await seedAppearance(page, theme, density);
  const api = await installApiHarness(page);

  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();
  await expect(page.getByText("1 of 30 editable aliases used")).toBeVisible();
  await expect(page.getByText("alex@managed-alias.example.invalid")).toBeVisible();
  await expect(page.getByRole("button", { name: "Remove alias alex@managed-alias.example.invalid" })).toHaveCount(0);

  await page.getByRole("button", { name: "Add alias" }).click();
  const addDialog = page.getByRole("dialog", { name: "Add user alias" });
  await addDialog.getByLabel("Alias local part").fill("alex.qa");
  await addDialog.getByLabel("Verified Workspace domain").selectOption("research.example.invalid");
  await addDialog.getByRole("button", { name: "Review add" }).click();
  await expect(addDialog.getByText("alex.qa@research.example.invalid", { exact: true })).toBeVisible();
  const addConfirm = addDialog.getByRole("button", { name: "Confirm one add" });
  await expect(addConfirm).toBeDisabled();
  await addDialog.getByLabel(/Type alex\.qa@research\.example\.invalid/).fill("alex.qa@research.example.invalid");
  await expect(addConfirm).toBeEnabled();
  let accessibility = await new AxeBuilder({ page })
    .include(".user-alias-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "Remove alias alias@northstar.example.invalid" }).click();
  const removeDialog = page.getByRole("dialog", { name: "Remove user alias" });
  await removeDialog.getByRole("button", { name: "Review remove" }).click();
  await expect(removeDialog.getByText("Mail sent to this alias can stop arriving.")).toBeVisible();
  await expect(removeDialog.getByRole("button", { name: "Confirm one remove" })).toBeDisabled();
  accessibility = await new AxeBuilder({ page })
    .include(".user-alias-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await expectHealthyPage(page);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
  if (process.env.QA_SCREENSHOT_DIR) {
    await page.screenshot({
      path: `${process.env.QA_SCREENSHOT_DIR}/dir-0012-alias-preview-${testInfo.project.name}.png`,
      fullPage: false
    });
  }
});

test("user alias errors fail closed and one confirmed mock mutation cannot double-submit", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "One desktop browser covers guarded error transitions.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();

  const reviewAdd = async (localPart: string) => {
    await page.getByRole("button", { name: "Add alias" }).click();
    const dialog = page.getByRole("dialog", { name: "Add user alias" });
    await dialog.getByLabel("Alias local part").fill(localPart);
    await dialog.getByRole("button", { name: "Review add" }).click();
    return dialog;
  };

  let dialog = await reviewAdd("conflict");
  await expect(dialog.getByText("That address is already claimed.")).toBeVisible();
  await dialog.getByRole("button", { name: "Cancel" }).click();

  dialog = await reviewAdd("forbidden");
  await expect(dialog.getByText("The delegated administrator lacks the required alias privilege.")).toBeVisible();
  await dialog.getByRole("button", { name: "Cancel" }).click();

  dialog = await reviewAdd("expired");
  await dialog.getByLabel(/Type expired@northstar\.example\.invalid/).fill("expired@northstar.example.invalid");
  await dialog.getByRole("button", { name: "Confirm one add" }).click();
  await expect(dialog.getByText("The user, alias inventory, or protected preview changed. Refresh and review again.")).toBeVisible();
  await dialog.getByRole("button", { name: "Close dialog" }).click();

  dialog = await reviewAdd("uncertain");
  await dialog.getByLabel(/Type uncertain@northstar\.example\.invalid/).fill("uncertain@northstar.example.invalid");
  await dialog.getByRole("button", { name: "Confirm one add" }).click();
  await expect(dialog.getByText("The alias state is still unknown. Do not submit the write again.")).toBeVisible();
  await dialog.getByRole("button", { name: "Close dialog" }).click();

  dialog = await reviewAdd("single");
  await dialog.getByLabel(/Type single@northstar\.example\.invalid/).fill("single@northstar.example.invalid");
  const confirm = dialog.getByRole("button", { name: "Confirm one add" });
  // A real double-click: actionability is checked once, then both clicks are dispatched
  // back-to-back. Two concurrent click() calls are not equivalent: once the first click
  // disables the button, the second waits for it to re-enable, which never happens after
  // the dialog closes, so the test stalled until timeout depending on render timing.
  await confirm.dblclick();
  await expect(page.getByText("The editable alias was added.")).toBeVisible();
  expect(api.calls.filter(({ path }) => path.endsWith("/google-workspace/users/aliases/add")).length).toBe(3);
  expect(consoleErrors.filter((message) => !message.startsWith("Failed to load resource:"))).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("an unknown user suspension is resolved read-only from the user detail and by reference", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const appearances = {
    desktop: ["navy-teal", "comfortable"],
    laptop: ["cobalt-ice", "compact"],
    mobile: ["graphite-copper", "compact"]
  } as const;
  const [theme, density] = appearances[testInfo.project.name as keyof typeof appearances];
  await seedAppearance(page, theme, density);
  const api = await installApiHarness(page);
  const checkPanel = async () => {
    const accessibility = await new AxeBuilder({ page })
      .include(".group-alias-unknown")
      .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
      .analyze();
    expect(accessibility.violations).toEqual([]);
    expect(await page.evaluate(() =>
      document.documentElement.scrollWidth <= document.documentElement.clientWidth
    )).toBe(true);
  };

  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();
  await page.getByRole("button", { name: "Suspend user" }).click();
  const dialog = page.getByRole("dialog", { name: "Suspend this user?" });
  await dialog.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: "Confirm suspension" }).click();

  const resolution = page.getByRole("region", { name: "Resolve the unknown suspension" });
  await expect(resolution).toContainText("11111111-2222-4333-8444-999999999999");
  await checkPanel();
  await resolution.getByLabel(/Type “ACKNOWLEDGE UNKNOWN”/).fill("ACKNOWLEDGE UNKNOWN");
  await resolution.getByRole("button", { name: "Check Google and resolve" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Unknown change resolved" })).toBeVisible();
  await expect(resolution).toBeHidden();

  await page.getByRole("button", { name: "Clear" }).click();
  const toggle = page.getByRole("button", { name: "Resolve an earlier unknown user change" });
  await toggle.click();
  const earlier = page.getByRole("region", { name: "Resolve an earlier unknown user change" });
  await checkPanel();
  await earlier.getByLabel("Correlation ID").fill("11111111-2222-4333-8444-999999999999");
  await earlier.getByLabel(/Type “ACKNOWLEDGE UNKNOWN”/).fill("ACKNOWLEDGE UNKNOWN");
  await earlier.getByRole("button", { name: "Check Google and resolve" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Unknown change resolved" })).toBeVisible();

  expect(api.calls.filter(({ path }) => path.endsWith("/google-workspace/users/suspend")).length).toBe(1);
  expect(api.calls.filter(({ path }) => path.endsWith("/users/changes/resolve-unknown")).length).toBe(2);
  expect(consoleErrors.filter((message) => !message.startsWith("Failed to load resource:"))).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

async function openGroupDetail(page: Page): Promise<void> {
  await page.goto("/directory/groups");
  await page.getByRole("button", { name: "View members" }).click();
  await expect(page.getByRole("heading", { name: "Northstar Team" })).toBeVisible();
}

test("group alias add and remove previews are accessible, responsive and remain read-only", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const appearances = {
    desktop: ["navy-teal", "comfortable"],
    laptop: ["cobalt-ice", "compact"],
    mobile: ["graphite-copper", "compact"]
  } as const;
  const [theme, density] = appearances[testInfo.project.name as keyof typeof appearances];
  await seedAppearance(page, theme, density);
  const api = await installApiHarness(page);
  await openGroupDetail(page);

  const panel = page.getByRole("region", { name: "Group addresses" });
  await expect(panel.getByText("1 of 30 editable group aliases used")).toBeVisible();
  await expect(panel.getByText("team@alias.northstar.example.invalid")).toBeVisible();
  await expect(panel.getByRole("button", { name: "Remove group alias team@alias.northstar.example.invalid" })).toHaveCount(0);
  let accessibility = await new AxeBuilder({ page })
    .include(".group-alias-panel")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);

  await panel.getByRole("button", { name: "Add group alias" }).click();
  const addDialog = page.getByRole("dialog", { name: "Add group alias" });
  await addDialog.getByLabel("Alias local part").fill("support");
  await addDialog.getByLabel("Verified Workspace domain").selectOption("research.example.invalid");
  await addDialog.getByRole("button", { name: "Review add" }).click();
  await expect(addDialog.getByText("support@research.example.invalid", { exact: true })).toBeVisible();
  const addConfirm = addDialog.getByRole("button", { name: "Confirm one add" });
  await expect(addConfirm).toBeDisabled();
  await addDialog.getByLabel(/Type support@research\.example\.invalid/).fill("support@research.example.invalid");
  await expect(addConfirm).toBeEnabled();
  accessibility = await new AxeBuilder({ page })
    .include(".group-alias-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await page.keyboard.press("Escape");

  await panel.getByRole("button", { name: "Remove group alias sales@northstar.example.invalid" }).click();
  const removeDialog = page.getByRole("dialog", { name: "Remove group alias" });
  await removeDialog.getByRole("button", { name: "Review remove" }).click();
  await expect(removeDialog.getByText(/Removing this alias can stop mail delivery to the group/)).toBeVisible();
  await expect(removeDialog.getByRole("button", { name: "Confirm one remove" })).toBeDisabled();
  accessibility = await new AxeBuilder({ page })
    .include(".group-alias-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await expectHealthyPage(page);
  expect(consoleErrors).toEqual([]);
  expect(api.calls.some(({ path }) => /\/groups\/aliases\/(add|remove)$/.test(path))).toBe(false);
  expect(api.rejectedWrites).toEqual([]);
  if (process.env.QA_SCREENSHOT_DIR) {
    await page.screenshot({
      path: `${process.env.QA_SCREENSHOT_DIR}/dir-0021-group-alias-preview-${testInfo.project.name}.png`,
      fullPage: false
    });
  }
});

test("group alias errors fail closed and one confirmed mock mutation cannot double-submit", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "One desktop browser covers guarded error transitions.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  await openGroupDetail(page);
  const panel = page.getByRole("region", { name: "Group addresses" });

  const reviewAdd = async (localPart: string) => {
    await panel.getByRole("button", { name: "Add group alias" }).click();
    const dialog = page.getByRole("dialog", { name: "Add group alias" });
    await dialog.getByLabel("Alias local part").fill(localPart);
    await dialog.getByRole("button", { name: "Review add" }).click();
    return dialog;
  };

  let dialog = await reviewAdd("conflict");
  await expect(dialog.getByText("A user, group, alias or pending Workspace change already uses that address.")).toBeVisible();
  await dialog.getByRole("button", { name: "Cancel" }).click();

  dialog = await reviewAdd("stale");
  await dialog.getByLabel(/Type stale@northstar\.example\.invalid/).fill("stale@northstar.example.invalid");
  await dialog.getByRole("button", { name: "Confirm one add" }).click();
  await expect(dialog.getByText("The group, its aliases, the connection or the protected preview changed. Refresh and review again.")).toBeVisible();
  await dialog.getByRole("button", { name: "Close dialog" }).click();

  dialog = await reviewAdd("uncertain");
  await dialog.getByLabel(/Type uncertain@northstar\.example\.invalid/).fill("uncertain@northstar.example.invalid");
  await dialog.getByRole("button", { name: "Confirm one add" }).click();
  // The consumed preview closes; the unresolved outcome is a warning in the panel, not an error.
  await expect(panel.getByText(/The approved group alias state was not verified\. Do not retry automatically\./)).toBeVisible();
  await expect(dialog).toBeHidden();

  dialog = await reviewAdd("single");
  await dialog.getByLabel(/Type single@northstar\.example\.invalid/).fill("single@northstar.example.invalid");
  await dialog.getByRole("button", { name: "Confirm one add" }).dblclick();
  await expect(panel.getByText("The editable group alias was added. Mail delivery can take up to 24 hours.")).toBeVisible();
  const executions = api.calls.filter(({ path }) => path.endsWith("/google-workspace/groups/aliases/add"));
  expect(executions.length).toBe(3);
  expect(api.calls.filter(({ path }) => path.endsWith("/google-workspace/groups/aliases/reconcile")).length).toBe(1);
  expect(consoleErrors.filter((message) => !message.startsWith("Failed to load resource:"))).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("group creation is accessible, reauthenticated and typed-confirmed before one mock write", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/groups");
  await page.getByRole("button", { name: "Create group" }).click();
  const dialog = page.getByRole("dialog", { name: "Create group" });
  await expect(dialog.getByLabel(/Verified domain/)).toBeEnabled();
  await dialog.getByLabel(/Group address/).fill("projects");
  await dialog.getByLabel(/Verified domain/).selectOption("research.example.invalid");
  await dialog.getByLabel(/Group name/).fill("Projects");
  await dialog.getByLabel(/Description/).fill("Fictional project group");
  await dialog.getByLabel(/Your WGASuite password/).fill("fictional-password");
  let accessibility = await new AxeBuilder({ page })
    .include(".group-change-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await dialog.getByRole("button", { name: "Review creation" }).click();
  await expect(dialog.getByText("projects@research.example.invalid", { exact: true })).toBeVisible();
  const confirm = dialog.getByRole("button", { name: "Create one group" });
  await expect(confirm).toBeDisabled();
  accessibility = await new AxeBuilder({ page })
    .include(".group-change-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await dialog.getByLabel(/Type CREATE GROUP/).fill("CREATE GROUP projects@research.example.invalid");
  await confirm.dblclick();
  await expect(page.getByText("The group was created. It has no members yet.")).toBeVisible();
  expect(api.calls.filter(({ path }) => path.endsWith("/google-workspace/groups/create/execute")).length).toBe(1);
  await expectHealthyPage(page);
  expect(consoleErrors.filter((message) => !message.startsWith("Failed to load resource:"))).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
  if (process.env.QA_SCREENSHOT_DIR) {
    await page.screenshot({
      path: `${process.env.QA_SCREENSHOT_DIR}/dir-0022-group-create-${testInfo.project.name}.png`,
      fullPage: false
    });
  }
});

test("group details edit shows a diff, and an unknown outcome is resolved read-only", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "One desktop browser covers the guarded update transitions.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  await openGroupDetail(page);
  const panel = page.getByRole("region", { name: "Edit details" });
  let accessibility = await new AxeBuilder({ page })
    .include(".group-details-edit")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);

  const review = async (name: string) => {
    await panel.getByRole("button", { name: "Edit details" }).click();
    const dialog = page.getByRole("dialog", { name: "Edit group details" });
    await dialog.getByLabel(/Group name/).fill(name);
    await dialog.getByRole("checkbox").check();
    await dialog.getByRole("button", { name: "Review changes" }).click();
    await expect(dialog.getByRole("table")).toBeVisible();
    return dialog;
  };

  let dialog = await review("Northstar Team Renamed");
  await expect(dialog.getByRole("cell", { name: "Northstar Team Renamed" })).toBeVisible();
  accessibility = await new AxeBuilder({ page })
    .include(".group-change-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await dialog.getByRole("button", { name: "Confirm update" }).dblclick();
  await expect(panel.getByText("The group's details were updated. Nothing else about the group changed.")).toBeVisible();

  dialog = await review("Uncertain rename");
  await dialog.getByRole("button", { name: "Confirm update" }).click();
  await expect(panel.getByText(/The approved group state was not verified/)).toBeVisible();
  await expect(dialog).toBeHidden();
  const resolution = panel.getByRole("region", { name: /Resolve the unknown group update/ });
  await expect(resolution).toBeVisible();
  accessibility = await new AxeBuilder({ page })
    .include(".group-details-edit")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await resolution.getByLabel(/Type “RESOLVE UNKNOWN”/).fill("RESOLVE UNKNOWN");
  await resolution.getByRole("button", { name: "Check Google and resolve" }).click();
  await expect(panel.getByText(/recorded as not applied/)).toBeVisible();

  expect(api.calls.filter(({ path }) => path.endsWith("/google-workspace/groups/update/execute")).length).toBe(2);
  expect(api.calls.filter(({ path }) => path.endsWith("/google-workspace/groups/changes/reconcile")).length).toBe(1);
  expect(consoleErrors.filter((message) => !message.startsWith("Failed to load resource:"))).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("group delete shows evidence, needs reauthentication and typed confirmation, and resolves an unknown outcome read-only", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "One desktop browser covers the guarded delete transitions.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  await openGroupDetail(page);
  const panel = page.getByRole("region", { name: "Delete group" });
  await expect(panel.getByRole("button", { name: /Delete group…/ })).toBeDisabled();
  await panel.getByRole("button", { name: "Check" }).click();
  const evidence = panel.getByRole("list", { name: /Deletion checks for/ });
  await expect(evidence.getByText("Administrator role assignments", { exact: true })).toBeVisible();
  await expect(evidence.getByText("old-team@northstar.example.invalid")).toBeVisible();
  await expect(evidence.getByText("all@northstar.example.invalid")).toBeVisible();
  let accessibility = await new AxeBuilder({ page })
    .include(".group-delete")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);

  await panel.getByRole("button", { name: /Delete group…/ }).click();
  const dialog = page.getByRole("dialog", { name: `Delete ${group.primary_email}` });
  await dialog.getByLabel(/Your WGASuite password/).fill("fictional-password");
  await dialog.getByRole("button", { name: "Reauthenticate and review" }).click();
  const typed = dialog.getByLabel(`Type “DELETE GROUP ${group.primary_email}” to confirm`);
  await expect(typed).toBeVisible();
  const confirm = dialog.getByRole("button", { name: "Delete group once" });
  await expect(confirm).toBeDisabled();
  accessibility = await new AxeBuilder({ page })
    .include(".user-lifecycle-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await typed.fill(`DELETE GROUP ${group.primary_email}`);
  await confirm.dblclick();
  await expect(dialog).toBeHidden();
  const resolution = panel.getByRole("region", { name: /Resolve the unknown group deletion/ });
  await expect(resolution).toBeVisible();
  accessibility = await new AxeBuilder({ page })
    .include(".group-delete")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await resolution.getByLabel(/Type “RESOLVE UNKNOWN”/).fill("RESOLVE UNKNOWN");
  await resolution.getByRole("button", { name: "Check Google and resolve" }).click();
  await expect(page.getByText(/recorded as deleted/)).toBeVisible();
  await expect(page.getByRole("heading", { name: "Workspace groups", exact: true })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "Group deleted" })).toBeVisible();

  expect(api.calls.filter(({ path }) => path.endsWith("/google-workspace/groups/delete/execute")).length).toBe(1);
  expect(api.calls.filter(({ path }) => path.endsWith("/google-workspace/groups/changes/reconcile")).length).toBe(1);
  expect(consoleErrors.filter((message) => !message.startsWith("Failed to load resource:"))).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

const groupRoleMembers = [
  {
    id: "member-fictional",
    email: "member@northstar.example.invalid",
    type: "USER",
    role: "MEMBER",
    status: "ACTIVE",
    direct: true,
    mutation_supported: true,
    restriction_reason: null,
    role_change_supported: true
  },
  {
    id: "owner-fictional",
    email: "owner@northstar.example.invalid",
    type: "USER",
    role: "OWNER",
    status: "ACTIVE",
    direct: true,
    mutation_supported: false,
    restriction_reason: "Owner memberships are protected from removal in WGASuite.",
    role_change_supported: true
  }
];

async function installGroupRoleRoutes(page: Page) {
  const roleCalls: Array<{ path: string; body: Record<string, unknown> }> = [];
  await page.route("**/google-workspace/groups/members/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const respond = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
    if (path.endsWith("/groups/members/list")) {
      return respond({ group: { ...group, direct_members_count: 2 }, members: groupRoleMembers, next_page_token: null });
    }
    if (!path.includes("/groups/members/role")) return route.fallback();
    const body = (request.postDataJSON() ?? {}) as Record<string, unknown>;
    roleCalls.push({ path, body });
    const target = String(body.target_role ?? "");
    const expiresAt = new Date(Date.now() + 5 * 60_000).toISOString();
    if (path.endsWith("/role/reauthenticate")) {
      return respond({ reauthentication_token: "fictional-group-role-grant-0000000000000", expires_at: expiresAt });
    }
    if (path.endsWith("/role/preview")) {
      const owner = target === "OWNER" || String(body.member_email).startsWith("owner@");
      return respond({
        group_primary_email: group.primary_email,
        member_primary_email: String(body.member_email),
        current_role: String(body.member_email).startsWith("owner@") ? "OWNER" : "MEMBER",
        target_role: target,
        owner_change: owner,
        requires_reauthentication: owner,
        typed_confirmation: owner ? String(body.member_email) : null,
        confirmation_token: "fictional-group-role-confirmation-000000000",
        expires_at: expiresAt,
        effect: owner
          ? "The direct MEMBER membership becomes OWNER. Owners can manage the group's members, roles and settings."
          : "The direct MEMBER membership becomes MANAGER. Only the role field is changed.",
        warnings: owner ? ["Ownership is a privileged group role. Confirm the user should be able to manage this group."] : []
      });
    }
    if (path.endsWith("/groups/members/role")) {
      return respond({
        group_primary_email: group.primary_email,
        member_primary_email: "member@northstar.example.invalid",
        previous_role: "MEMBER",
        role: target,
        outcome: "updated",
        message: `member@northstar.example.invalid is now ${target} of ${group.primary_email}.`
      });
    }
    return route.fallback();
  });
  return roleCalls;
}

test("group ownership role preview requires reauthentication and is accessible without executing", async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const appearances = {
    desktop: ["navy-teal", "comfortable"],
    laptop: ["cobalt-ice", "compact"],
    mobile: ["graphite-copper", "compact"]
  } as const;
  const [theme, density] = appearances[testInfo.project.name as keyof typeof appearances];
  await seedAppearance(page, theme, density);
  const api = await installApiHarness(page);
  const roleCalls = await installGroupRoleRoutes(page);

  await page.goto("/directory/groups");
  await page.getByRole("button", { name: "View members" }).click();
  await page.getByRole("button", { name: "Change role for member@northstar.example.invalid" }).click();
  const dialog = page.getByRole("dialog", { name: "Change group role" });
  await dialog.getByLabel("New role").selectOption("OWNER");
  const review = dialog.getByRole("button", { name: "Review role change" });
  await expect(review).toBeDisabled();
  await dialog.getByLabel("Your WGASuite password").fill("fictional-local-auth-marker");
  await review.click();
  await expect(dialog.getByText("Ownership is a privileged group role.", { exact: false })).toBeVisible();
  const confirm = dialog.getByRole("button", { name: "Change role to OWNER" });
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel("Type member@northstar.example.invalid to confirm").fill("member@northstar.example.invalid");
  await expect(confirm).toBeEnabled();
  await expect(dialog).not.toContainText("fictional-local-auth-marker");

  const accessibility = await new AxeBuilder({ page })
    .include(".group-role-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await expectHealthyPage(page);
  expect(roleCalls.map(({ path }) => path.split("/").slice(-2).join("/"))).toEqual([
    "role/reauthenticate",
    "role/preview"
  ]);
  expect(JSON.stringify(roleCalls[1].body)).not.toContain("fictional-local-auth-marker");
  expect(page.url()).not.toContain("@");
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("group MEMBER to MANAGER change submits one mocked write even on double click", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "One desktop browser covers the confirmed mock mutation.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  const roleCalls = await installGroupRoleRoutes(page);

  await page.goto("/directory/groups");
  await page.getByRole("button", { name: "View members" }).click();
  await page.getByRole("button", { name: "Change role for member@northstar.example.invalid" }).click();
  const dialog = page.getByRole("dialog", { name: "Change group role" });
  await dialog.getByLabel("New role").selectOption("MANAGER");
  await expect(dialog.getByLabel("Your WGASuite password")).toHaveCount(0);
  await dialog.getByRole("button", { name: "Review role change" }).click();
  await dialog.getByRole("button", { name: "Change role to MANAGER" }).dblclick();
  await expect(page.getByRole("alert").or(page.locator(".ui-alert")).filter({ hasText: "is now MANAGER" }).first()).toBeVisible();
  expect(roleCalls.filter(({ path }) => path.endsWith("/groups/members/role")).length).toBe(1);
  expect(roleCalls.some(({ path }) => path.endsWith("/role/reauthenticate"))).toBe(false);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("per-user administrator assignments load on demand without effective-access claims", async ({ page }, testInfo) => {
  test.skip(!["desktop", "mobile"].includes(testInfo.project.name), "Desktop and mobile cover the per-user detail.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();
  await expect(page.getByRole("heading", { name: "Administrator role assignments" })).toBeVisible();
  expect(api.calls.some((call) => call.path.endsWith("/users/admin-role-assignments/list"))).toBe(false);

  await page.getByRole("button", { name: "Load assignments" }).click();

  await expect(page.getByText("Help Desk", { exact: true })).toBeVisible();
  await expect(page.getByText("Direct assignment", { exact: true })).toBeVisible();
  await expect(page.getByText(/does not calculate effective administrator permissions/i)).toBeVisible();
  await expect.poll(() => api.calls.filter((call) => call.path.endsWith("/users/admin-role-assignments/list")).length).toBe(1);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
  expect(overflow).toBe(false);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("user security panel loads on demand, shows per-section scope state and stays read-only", async ({ page }, testInfo) => {
  test.skip(!["desktop", "mobile"].includes(testInfo.project.name), "Desktop and mobile cover the per-user detail.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();
  await expect(page.getByRole("heading", { name: "Security", exact: true })).toBeVisible();
  expect(api.calls.some((call) => call.path.endsWith("/users/security"))).toBe(false);

  await page.getByRole("button", { name: "Load security" }).click();

  await expect(page.getByText("2SV enrolled", { exact: true })).toBeVisible();
  await expect(page.getByText("2SV not enforced", { exact: true })).toBeVisible();
  const apps = page.getByRole("table", { name: "Connected apps" });
  await expect(apps.getByText("Fictional Calendar Sync")).toBeVisible();
  await apps.getByText("3 scopes").click();
  await expect(apps.getByText("openid", { exact: true })).toBeVisible();
  await expect(page.getByText("App passwords unavailable")).toBeVisible();
  await expect(page.getByText(/admin\.directory\.user\.security/).first()).toBeVisible();
  await expect(page.getByText(/8 backup codes available/)).toBeVisible();

  const accessibility = await new AxeBuilder({ page })
    .include(".user-security")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  await expectHealthyPage(page);
  await expect.poll(() => api.calls.filter((call) => call.path.endsWith("/users/security")).length).toBe(1);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("revoking one connected app needs reauthentication and typed confirmation, is accessible and refreshes the panel", async ({ page }, testInfo) => {
  test.skip(!["desktop", "mobile"].includes(testInfo.project.name), "Desktop and mobile cover the per-user detail.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();
  await page.getByRole("button", { name: "Load security" }).click();
  const revoke = page.getByRole("button", { name: "Revoke Fictional Calendar Sync" });
  await expect(revoke).toBeVisible();
  const panelAccessibility = await new AxeBuilder({ page })
    .include(".user-security")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(panelAccessibility.violations).toEqual([]);

  await revoke.click();
  const dialog = page.getByRole("dialog", { name: "Revoke connected app: Fictional Calendar Sync" });
  await expect(dialog.getByText(/does not block the app/i).first()).toBeVisible();
  await dialog.getByLabel("Your WGASuite password").fill("fictional-local-auth-marker");
  const formAccessibility = await new AxeBuilder({ page })
    .include(".user-lifecycle-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(formAccessibility.violations).toEqual([]);
  await dialog.getByRole("button", { name: "Reauthenticate and review" }).click();
  const confirm = dialog.getByRole("button", { name: "Revoke access once" });
  await expect(confirm).toBeDisabled();
  await dialog
    .getByLabel(/Type “REVOKE APP 100000000000-fictional\.apps\.googleusercontent\.com”/)
    .fill("REVOKE APP 100000000000-fictional.apps.googleusercontent.com");
  await expect(confirm).toBeEnabled();
  const previewAccessibility = await new AxeBuilder({ page })
    .include(".user-lifecycle-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(previewAccessibility.violations).toEqual([]);
  await expectHealthyPage(page);
  await confirm.click();

  await expect(dialog).toBeHidden();
  await expect(page.getByText(/Google accepted the revocation/)).toBeVisible();
  await expect(page.getByText("No connected apps")).toBeVisible();
  expect(api.calls.filter((call) => call.path.endsWith("/users/security/execute"))).toHaveLength(1);
  await expect.poll(() => api.calls.filter((call) => call.path.endsWith("/users/security")).length).toBe(2);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("Domains inventory details, search and refresh remain read-only", async ({ page }, testInfo) => {
  test.skip(!["desktop", "mobile"].includes(testInfo.project.name), "Desktop and mobile cover domain interactions.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/domains");
  await expect(page.getByText("alias.northstar.example.invalid")).toBeVisible();

  await page.getByRole("button", { name: "View details for northstar.example.invalid" }).click();
  await expect(page.getByRole("heading", { name: "northstar.example.invalid" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Associated aliases" })).toBeVisible();
  await expect(page.getByRole("complementary", { name: "northstar.example.invalid" })).toContainText("alias.northstar.example.invalid");
  const detailCalls = () => api.calls.filter((call) => call.path.endsWith("/google-workspace/domains/get")).length;
  const callsBeforeDetailRefresh = detailCalls();
  await page.getByRole("button", { name: "Refresh details" }).click();
  await expect.poll(detailCalls).toBe(callsBeforeDetailRefresh + 1);
  await page.getByRole("button", { name: "Close", exact: true }).click();

  await page.getByRole("button", { name: "View details for alias.northstar.example.invalid" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "alias.northstar.example.invalid" })).toBeVisible();
  await expect(page.getByRole("complementary", { name: "alias.northstar.example.invalid" })).toContainText("northstar.example.invalid");
  await page.getByRole("button", { name: "Close", exact: true }).click();

  await page.getByRole("searchbox", { name: "Search domains and aliases" }).fill("research");
  await expect(page.getByText("research.northstar.example.invalid")).toBeVisible();
  await expect(page.getByText("alias.northstar.example.invalid")).toHaveCount(0);
  await page.getByRole("button", { name: "Clear search" }).click();
  await expect(page.getByText("alias.northstar.example.invalid")).toBeVisible();

  const callsBeforeRefresh = api.calls.filter((call) => call.path.endsWith("/google-workspace/domains/list")).length;
  await page.getByRole("button", { name: "Refresh", exact: true }).click();
  await expect.poll(() => api.calls.filter((call) => call.path.endsWith("/google-workspace/domains/list")).length).toBe(callsBeforeRefresh + 1);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("License inventory loads on demand and stays read-only and accessible", async ({ page }, testInfo) => {
  test.skip(!["desktop", "mobile"].includes(testInfo.project.name), "Desktop and mobile cover license interactions.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/licenses");
  const summaryCalls = () => api.calls.filter((call) => call.path.endsWith("/google-workspace/licenses/summary")).length;
  await expect(page.getByRole("heading", { name: "License summary not loaded" })).toBeVisible();
  expect(summaryCalls()).toBe(0);

  await page.getByRole("button", { name: "Load license summary" }).click();
  await expect(page.getByRole("table", { name: "Google Workspace license assignments by product and SKU" })).toBeVisible();
  await expect(page.getByText("Google Workspace Business Standard")).toBeVisible();
  await expect(page.getByText("Google Voice")).toBeVisible();
  expect(summaryCalls()).toBe(1);
  await expectHealthyPage(page);
  const accessibility = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);

  await page.getByRole("button", { name: "Refresh", exact: true }).click();
  await expect.poll(summaryCalls).toBe(2);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("Admin roles expose direct assignments without implying effective access", async ({ page }, testInfo) => {
  test.skip(!["desktop", "mobile"].includes(testInfo.project.name), "Desktop and mobile cover admin-role interactions.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/admin-roles");
  await expect(page.getByText("Direct assignments, not effective permissions")).toBeVisible();
  await page.getByRole("button", { name: "View details for Help Desk" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Help Desk", level: 3 })).toBeVisible();
  await expect(page.getByText("USERS_RETRIEVE")).toBeVisible();
  const roleGetsBeforeRefresh = api.calls.filter((call) => call.path.endsWith("/google-workspace/admin-roles/get")).length;
  await page.getByRole("button", { name: "Refresh role" }).click();
  await expect.poll(() => api.calls.filter((call) => call.path.endsWith("/google-workspace/admin-roles/get")).length).toBe(roleGetsBeforeRefresh + 1);
  await page.getByRole("button", { name: "View assignment" }).click();
  await expect(page.getByRole("heading", { name: "Direct assignment", exact: true })).toBeVisible();
  await expect(page.getByText("109000000000000000000")).toHaveCount(1);
  await expect(page.getByText("Northstar Administrator")).toHaveCount(2);
  await expect(page.getByText("admin@northstar.example.invalid")).toHaveCount(2);
  await expect(page.getByText(/^ACTIVE$/)).toBeVisible();
  await expect(page.getByText("id:engineering")).toBeVisible();
  await expect(page.getByText("No expiration returned")).toBeVisible();
  await expect(page.getByText(/not a calculation of effective access/i)).toBeVisible();
  const assignmentGetsBeforeRefresh = api.calls.filter((call) => call.path.endsWith("/google-workspace/admin-role-assignments/get")).length;
  await page.getByRole("button", { name: "Refresh assignment" }).click();
  await expect.poll(() => api.calls.filter((call) => call.path.endsWith("/google-workspace/admin-role-assignments/get")).length).toBe(assignmentGetsBeforeRefresh + 1);
  await page.getByRole("searchbox", { name: "Search roles" }).fill("custom");
  await expect(page.getByText("Custom Security Reader")).toBeVisible();
  await expect(page.locator("strong").getByText("Help Desk", { exact: true })).toHaveCount(0);
  const callsBeforeRefresh = api.calls.filter((call) => call.path.endsWith("/google-workspace/admin-roles/list")).length;
  await page.getByRole("button", { name: "Refresh", exact: true }).click();
  await expect.poll(() => api.calls.filter((call) => call.path.endsWith("/google-workspace/admin-roles/list")).length).toBe(callsBeforeRefresh + 1);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("admin-role OU paths and the privilege catalogue are accessible, responsive and read-only", async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/admin-roles");
  await page.getByRole("button", { name: "View details for Help Desk" }).click();
  await expect(page.getByRole("heading", { name: "Help Desk", level: 3 })).toBeVisible();
  await expect(page.locator(".admin-role-assignments").getByText("/Engineering", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "View assignment" }).click();
  await expect(page.getByRole("heading", { name: "Direct assignment", exact: true })).toBeVisible();
  await expect(page.locator(".admin-assignment-metadata").getByText("/Engineering")).toBeVisible();
  await expect(page.locator(".admin-assignment-metadata").getByText("id:engineering")).toBeVisible();
  await expectHealthyPage(page);
  let accessibility = await new AxeBuilder({ page })
    .include(".admin-roles-inventory")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);

  expect(api.calls.some((call) => call.path.endsWith("/admin-privileges/list"))).toBe(false);
  await page.getByRole("button", { name: "Load catalogue" }).click();
  const catalogue = page.getByRole("table", { name: "Privilege catalogue" });
  await expect(catalogue).toBeVisible();
  await expect(catalogue.getByText("USERS_UPDATE")).toBeVisible();
  await expect(catalogue.getByText("Customer-wide only")).toBeVisible();
  await expect(page.locator(".admin-role-privileges").getByText("Users", { exact: true })).toBeVisible();
  await page.getByRole("searchbox", { name: "Search privileges" }).fill("groups");
  await expect(catalogue.getByText("USERS_UPDATE")).toHaveCount(0);
  await expect(catalogue.getByText("GROUPS_ALL")).toBeVisible();
  await expect.poll(() => api.calls.filter((call) => call.path.endsWith("/admin-privileges/list")).length).toBe(1);
  await expectHealthyPage(page);
  accessibility = await new AxeBuilder({ page })
    .include(".admin-roles-inventory")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
});

test("role guards fall back safely without loading protected platform data", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "One desktop flow is sufficient for role-guard coverage.");
  await authenticate(page);
  const api = await installApiHarness(page, { role: "customer_user" });
  await page.goto("/platform");
  await expect(page).toHaveURL(/\/overview$/);
  await expect(page.getByRole("heading", { name: "Workspace overview" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Platform", exact: true })).toHaveCount(0);
  expect(api.calls.some((call) => call.path === "/api/v1/platform-admin/overview")).toBe(false);
  expect(api.rejectedWrites).toEqual([]);
});

test("directory loading, empty and recoverable error states remain distinct", async ({ browser }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "State variants are viewport-independent and covered once.");
  for (const state of ["delayed", "empty", "error"] as const) {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    const page = await context.newPage();
    await authenticate(page);
    const api = await installApiHarness(page, { usersState: state });
    const navigation = page.goto("/directory/users");
    if (state === "delayed") {
      await expect(page.getByLabel("Loading Workspace directory users")).toBeVisible();
      api.releaseDelayedUsers();
    }
    await navigation;
    if (state === "delayed") await expect(page.getByText("alex@northstar.example.invalid")).toBeVisible();
    if (state === "empty") await expect(page.getByText("No users on this page")).toBeVisible();
    if (state === "error") await expect(page.getByText("Google Directory is temporarily unavailable. Try again shortly.")).toBeVisible();
    expect(api.rejectedWrites).toEqual([]);
    await context.close();
  }
});

test("user OU move preview shows the admin coverage change accessibly without executing", async ({ page }, testInfo) => {
  test.skip(!["desktop", "mobile"].includes(testInfo.project.name), "Desktop and mobile cover the move preview.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") consoleErrors.push(message.text()); });
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.route("**/google-workspace/users/orgunit/preview", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      headers: { "cache-control": "no-store" },
      body: JSON.stringify({
        organization_id: "org-fictional",
        customer_id: "customer-fictional",
        target_google_id: "user-fictional",
        target_primary_email: "alex@northstar.example.invalid",
        source_org_unit_path: "/Engineering",
        destination_org_unit_id: "id:root",
        destination_org_unit_path: "/",
        confirmation_token: "fictional-confirmation-token-0123456789abcdef",
        expires_at: new Date(Date.now() + 300_000).toISOString(),
        effect: "Applicable Google Workspace services and policies may change.",
        admin_coverage: {
          status: "complete",
          unavailable_reason: null,
          gained: [],
          lost: [{
            assignment_id: "fictional-assignment-2",
            role_id: "fictional-role-2",
            role_name: "Fictional Engineering Help Desk",
            is_super_admin_role: false,
            assignee_type: "GROUP",
            assigned_to: "fictional-group-id",
            org_unit_id: "engineering",
            org_unit_path: "/Engineering"
          }],
          unchanged: [],
          customer_scope_assignment_count: 2
        }
      })
    });
  });

  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();
  await page.getByRole("button", { name: "Move to Organizational Unit" }).click();
  const dialog = page.getByRole("dialog", { name: /Move alex@northstar/ });
  await dialog.getByRole("treeitem", { name: /Northstar Workspace/ }).click();
  await dialog.getByRole("button", { name: "Review move" }).click();
  const coverage = dialog.getByRole("region", { name: "Admin coverage change" });
  await expect(coverage.getByRole("heading", { name: "Lose administrative scope (1)" })).toBeVisible();
  await expect(coverage.getByText("Fictional Engineering Help Desk")).toBeVisible();
  await expect(coverage.getByText("Customer-wide assignments (unchanged by a move): 2.", { exact: false })).toBeVisible();
  const accessibility = await new AxeBuilder({ page })
    .include(".ou-move-dialog")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(accessibility.violations).toEqual([]);
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
  expect(api.calls.some((call) => call.path.endsWith("/users/orgunit"))).toBe(false);
});

test("OU delete requires a proven-empty check, reauthentication and typed confirmation and is accessible without executing", async ({ page }, testInfo) => {
  test.skip(!["desktop", "mobile"].includes(testInfo.project.name), "Desktop and mobile cover OU delete.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") consoleErrors.push(message.text()); });
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/org-units");
  await page.getByRole("treeitem", { name: /Engineering/ }).click();
  if (testInfo.project.name === "mobile") {
    await page.getByRole("button", { name: "Details" }).click();
  }
  const section = page.locator(".ou-delete");
  await expect(section.getByRole("heading", { name: "Delete organizational unit" })).toBeVisible();
  const open = section.getByRole("button", { name: /Delete organizational unit…/ });
  await expect(open).toBeDisabled();
  expect(api.calls.filter((call) => call.path.endsWith("/orgunits/delete/check"))).toHaveLength(0);
  await section.getByRole("button", { name: "Check if empty" }).click();
  await expect(section.getByRole("list", { name: /Emptiness checks for \/Engineering/ })).toBeVisible();
  await expect(open).toBeEnabled();
  const sectionAccessibility = await new AxeBuilder({ page })
    .include(".ou-delete")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(sectionAccessibility.violations).toEqual([]);

  await open.click();
  const dialog = page.getByRole("dialog", { name: "Delete /Engineering" });
  await dialog.getByLabel("Your WGASuite password").fill("fictional-local-auth-marker");
  const formAccessibility = await new AxeBuilder({ page })
    .include(".user-lifecycle-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(formAccessibility.violations).toEqual([]);
  await dialog.getByRole("button", { name: "Reauthenticate and review" }).click();
  const confirm = dialog.getByRole("button", { name: "Delete organizational unit once" });
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/Type “DELETE OU \/Engineering”/).fill("DELETE OU /Engineering");
  await expect(confirm).toBeEnabled();
  const previewAccessibility = await new AxeBuilder({ page })
    .include(".user-lifecycle-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(previewAccessibility.violations).toEqual([]);
  await expectHealthyPage(page);
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
  expect(api.calls.some((call) => call.path.endsWith("/orgunits/delete/execute"))).toBe(false);
  expect(api.calls.filter((call) => call.path.endsWith("/orgunits/delete/reauthenticate"))).toHaveLength(1);
});

test("license removal requires reauthentication and typed confirmation and is accessible without executing", async ({ page }, testInfo) => {
  test.skip(!["desktop", "mobile"].includes(testInfo.project.name), "Desktop and mobile cover license changes.");
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await authenticate(page);
  const api = await installApiHarness(page);
  await page.goto("/directory/users/lookup");
  await page.getByLabel("Primary email or user alias").fill("alias@northstar.example.invalid");
  await page.getByRole("button", { name: "Look up user" }).click();
  await page.getByRole("button", { name: "Load licenses" }).click();
  const remove = page.getByRole("button", { name: "Remove Google Workspace Business Standard" });
  await expect(remove).toBeEnabled();
  await remove.click();

  const dialog = page.getByRole("dialog", { name: "Remove license" });
  const prepare = dialog.getByRole("button", { name: "Reauthenticate and review" });
  await dialog.getByLabel("Your WGASuite password").fill("fictional-local-auth-marker");
  await expect(prepare).toBeDisabled();
  const formAccessibility = await new AxeBuilder({ page })
    .include(".user-lifecycle-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(formAccessibility.violations).toEqual([]);

  await dialog.getByRole("checkbox", { name: /access, data and billing impact/ }).check();
  await prepare.click();
  await expect(dialog.getByText("One no-retry license request")).toBeVisible();
  const confirm = dialog.getByRole("button", { name: "Remove license once" });
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/Type “REMOVE LICENSE alex@northstar\.example\.invalid”/).fill(
    "REMOVE LICENSE alex@northstar.example.invalid"
  );
  await expect(confirm).toBeEnabled();
  const previewAccessibility = await new AxeBuilder({ page })
    .include(".user-lifecycle-modal")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(previewAccessibility.violations).toEqual([]);
  await expectHealthyPage(page);
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  expect(consoleErrors).toEqual([]);
  expect(api.rejectedWrites).toEqual([]);
  expect(api.calls.some((call) => call.path.endsWith("/licenses/changes/execute"))).toBe(false);
  expect(api.calls.filter((call) => call.path.endsWith("/licenses/changes/reauthenticate")).length).toBe(1);
});
