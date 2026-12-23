import {
  ApiError,
  getGoogleWorkspaceUserById,
  getGoogleWorkspaceUserSecurity,
  listGmailDelegates,
  listGoogleWorkspaceUserGroupMemberships,
  listGoogleWorkspaceUserLicenses
} from "../../../api/client";
import type {
  GmailDelegateList,
  GoogleWorkspaceUser,
  GoogleWorkspaceUserGroupMembership,
  GoogleWorkspaceUserGroupMembershipResult,
  GoogleWorkspaceUserLicenseInventory,
  GoogleWorkspaceUserSecurity,
  GoogleWorkspaceUserSecuritySection
} from "../../../types";
import { licensingErrorMessage } from "../licensingPresentation";
import { securitySectionMessage, userSecurityErrorMessage } from "../userSecurityPresentation";
import type {
  OffboardingStepId,
  OffboardingStepItem,
  OffboardingStepState,
  OffboardingStepStatus
} from "./offboardingContract";

const GROUP_PAGE_SIZE = 25;
/** Up to 500 memberships. A user with more is reported as unknown, never as finished. */
export const GROUP_PAGE_LIMIT = 20;

const ADMIN_DETAIL =
  "This is an administrator account, or its administrator status could not be verified. Remove the administrator role in the Google Admin console first.";

function step(
  id: OffboardingStepId,
  status: OffboardingStepStatus,
  summary: string,
  detail: string | null = null,
  items: readonly OffboardingStepItem[] = []
): OffboardingStepState {
  const readAt = status === "loading" ? null : new Date().toISOString();
  return { id, status, summary, detail, items, readAt };
}

export function loadingStep(id: OffboardingStepId): OffboardingStepState {
  return step(id, "loading", "Reading the current state from Google.");
}

function failedStep(id: OffboardingStepId, detail: string): OffboardingStepState {
  return { ...step(id, "unknown", "The current state could not be read.", detail), readAt: null };
}

function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

function joinDetails(...details: Array<string | null | false>): string | null {
  return details.filter(Boolean).join(" ") || null;
}

export function offboardingReadError(error: unknown): string {
  if (!(error instanceof ApiError)) return "Check the connection and read this step again.";
  switch (error.code) {
    case "google_user_not_found":
      return "Google no longer returns this user.";
    case "gmail_scope_missing":
      return "Gmail delegation access is not authorized. Add the required Gmail scope in domain-wide delegation.";
    case "gmail_api_unavailable":
      return "The Gmail API is not enabled or accessible for this Google Cloud project.";
    case "gmail_mailbox_not_configured":
      return "Google reports that this user has no active Gmail mailbox.";
    case "gmail_user_ineligible":
      return "Gmail refused the read because the mailbox owner is suspended, archived or not Gmail-enabled.";
    case "missing_scope_or_permission":
    case "google_forbidden":
      return "Google denied the read. Verify the authorized scopes and the delegated administrator.";
    case "google_rate_limited":
      return "Google rate-limited the read. Wait a moment and read this step again.";
    case "google_timeout":
    case "google_network_error":
    case "google_service_unavailable":
      return "Google is temporarily unavailable. Read this step again shortly.";
  }
  if (error.status === 404) return "Google no longer returns this user.";
  if (error.status === 403) return "You do not have permission to read this for the organization.";
  return "Read this step again. If it keeps failing, check the connection to Google Workspace.";
}

/** Unknown administrator flags count as an administrator, as in the guarded workflows. */
export function isProtectedAdministrator(user: GoogleWorkspaceUser): boolean {
  return user.is_super_admin !== false || user.is_delegated_admin !== false;
}

// Delegates

/** Gmail refuses delegate reads for these owners, so an empty answer would prove nothing. */
export function delegatesUnreadable(user: GoogleWorkspaceUser): OffboardingStepState | null {
  if (user.suspended || user.archived) {
    const state = user.archived ? "archived" : "suspended";
    return step(
      "delegates",
      "blocked",
      `Delegates cannot be checked while the account is ${state}.`,
      user.archived
        ? "Gmail does not show or change the delegates of an archived user."
        : "Gmail does not show or change the delegates of a suspended user. Reactivate the account to check them, or skip this step."
    );
  }
  if (user.is_mailbox_setup === false) {
    return step(
      "delegates",
      "blocked",
      "This user has no Gmail mailbox.",
      "Without a mailbox Google cannot report delegates. Skip this step if that is expected."
    );
  }
  return null;
}

export function deriveDelegates(
  user: GoogleWorkspaceUser,
  list: GmailDelegateList
): OffboardingStepState {
  if (list.owner_primary_email.toLowerCase() !== user.primary_email.toLowerCase()) {
    return step("delegates", "unknown", "Google answered for a different mailbox.", "Read this step again.");
  }
  if (list.delegates.length === 0) {
    return step("delegates", "done", "Nobody else has access to this mailbox.");
  }
  return step(
    "delegates",
    "open",
    `${plural(list.delegates.length, "delegate")} can open this mailbox.`,
    null,
    list.delegates.map((delegate) => ({
      key: delegate.primary_email,
      label: delegate.primary_email,
      detail: delegate.verification_status
    }))
  );
}

export interface DelegatesRead {
  /** The user as read just before the delegates; null when that read failed. */
  user: GoogleWorkspaceUser | null;
  step: OffboardingStepState;
}

export async function readDelegatesStep(
  organizationId: string,
  userId: string,
  signal: AbortSignal
): Promise<DelegatesRead> {
  let user: GoogleWorkspaceUser | null = null;
  try {
    const found = await getGoogleWorkspaceUserById(organizationId, userId, signal);
    if (found.id !== userId) throw new Error("Unexpected user");
    user = found;
    const step =
      delegatesUnreadable(user) ??
      deriveDelegates(user, await listGmailDelegates(organizationId, user.primary_email, signal));
    return { user, step };
  } catch (error) {
    return { user, step: failedStep("delegates", offboardingReadError(error)) };
  }
}

/** The delegates step as it may be shown for the user as last read, whichever read came first. */
export function delegatesFor(
  user: GoogleWorkspaceUser | null,
  delegates: OffboardingStepState
): OffboardingStepState {
  if (delegates.status !== "done" || !(user?.suspended || user?.archived)) return delegates;
  if (user.archived) return delegatesUnreadable(user) ?? delegates;
  return {
    ...delegates,
    summary: "There were no delegates at the last check, before the account was suspended.",
    detail:
      "Gmail does not show the delegates of a suspended user, so this cannot be checked again now. The time of the read is that of the earlier check."
  };
}

/**
 * Gmail stops answering after a suspension, so an empty list read just before it stays the proof.
 * `provenAt` is the time of that read. Every later read of an active account replaces or drops it.
 */
export function settleDelegates(
  { user, step: result }: DelegatesRead,
  provenAt: string | null,
  lastKnownSuspended: boolean
): { step: OffboardingStepState; provenAt: string | null } {
  if (user?.suspended && !user.archived) {
    if (!provenAt) return { step: result, provenAt };
    return {
      step: delegatesFor(user, { ...result, status: "done", readAt: provenAt }),
      provenAt
    };
  }
  // Without a user read nothing was learned about an account that was already suspended.
  if (!user && lastKnownSuspended) return { step: result, provenAt };
  return { step: result, provenAt: result.status === "done" ? result.readAt : null };
}

// Suspension and organizational unit, both from one fresh user read

export function deriveSuspend(user: GoogleWorkspaceUser): OffboardingStepState {
  const admin = isProtectedAdministrator(user);
  if (user.suspended) {
    const bySystem = user.suspension_reason?.trim().toUpperCase() !== "ADMIN";
    return step(
      "suspend",
      "done",
      "The account is suspended.",
      joinDetails(
        bySystem &&
          "The suspension is not verified as set by an administrator, so Google may lift it.",
        admin &&
          "The account may still hold an administrator role. Remove the role in the Google Admin console."
      )
    );
  }
  if (user.deletion_time) {
    return step("suspend", "blocked", "The account is deleted.", "Deleted accounts cannot be suspended.");
  }
  if (user.archived) {
    return step(
      "suspend",
      "blocked",
      "The account is archived, not suspended.",
      "WGASuite cannot suspend archived accounts. Check the account in the Google Admin console, or skip this step."
    );
  }
  if (admin) {
    return step("suspend", "blocked", "The account is active and protected.", ADMIN_DETAIL);
  }
  return step("suspend", "open", "The account is active and the user can sign in.");
}

/** `firstPath` is the unit first read on this page visit; there is no other proof of a move. */
export function deriveOrgUnit(
  user: GoogleWorkspaceUser,
  firstPath: string | null
): OffboardingStepState {
  const path = user.org_unit_path;
  if (!path) {
    return step("org_unit", "unknown", "Google did not report an organizational unit.", "Read this step again.");
  }
  if (firstPath && path !== firstPath) {
    return step("org_unit", "done", `Moved from ${firstPath} to ${path}.`);
  }
  const items = [{ key: "org_unit", label: path }];
  const summary = `The user is in ${path}.`;
  const reason = isProtectedAdministrator(user)
    ? ADMIN_DETAIL
    : user.archived || user.deletion_time
      ? "Archived and deleted users cannot be moved here."
      : user.is_guest_user !== false
        ? "This is a guest account, or its guest status could not be verified, so it cannot be moved."
        : null;
  return step("org_unit", reason ? "blocked" : "open", summary, reason, items);
}

export interface UserStepsResult {
  /** Null when the read failed; the caller then keeps the last user only for its open panels. */
  user: GoogleWorkspaceUser | null;
  steps: readonly [OffboardingStepState, OffboardingStepState];
}

export async function readUserSteps(
  organizationId: string,
  userId: string,
  firstPath: string | null,
  signal: AbortSignal
): Promise<UserStepsResult> {
  try {
    const user = await getGoogleWorkspaceUserById(organizationId, userId, signal);
    if (user.id !== userId) throw new Error("Unexpected user");
    return { user, steps: [deriveSuspend(user), deriveOrgUnit(user, firstPath)] };
  } catch (error) {
    const detail = offboardingReadError(error);
    return { user: null, steps: [failedStep("suspend", detail), failedStep("org_unit", detail)] };
  }
}

// Connected apps and app passwords, both from one security read

function deriveSecuritySection(
  id: "apps" | "app_passwords",
  user: GoogleWorkspaceUser,
  section: GoogleWorkspaceUserSecuritySection & { truncated: boolean },
  items: OffboardingStepItem[]
): OffboardingStepState {
  const noun = id === "apps" ? "connected app" : "app password";
  if (section.status !== "ok") return failedStep(id, securitySectionMessage(section));
  if (section.truncated) {
    return step(
      id,
      "unknown",
      `At least ${plural(items.length, noun)}; the list is incomplete.`,
      "Google returned more than WGASuite reads at once. Remove the ones shown, then read this step again.",
      items
    );
  }
  if (items.length === 0) return step(id, "done", `There are no ${noun}s.`);
  return step(
    id,
    user.archived ? "blocked" : "open",
    `${plural(items.length, noun)} ${items.length === 1 ? "remains" : "remain"}.`,
    user.archived ? "Archived users cannot be changed here. Use the Google Admin console." : null,
    items
  );
}

export function deriveSecurity(
  user: GoogleWorkspaceUser,
  security: GoogleWorkspaceUserSecurity
): readonly [OffboardingStepState, OffboardingStepState] {
  return [
    deriveSecuritySection(
      "apps",
      user,
      security.oauth_tokens,
      security.oauth_tokens.items.map((token) => ({
        key: token.client_id,
        label: token.display_text ?? token.client_id,
        detail: plural(token.scopes.length, "scope")
      }))
    ),
    deriveSecuritySection(
      "app_passwords",
      user,
      security.app_passwords,
      security.app_passwords.items.map((password) => ({
        key: String(password.code_id),
        label: password.name ?? `App password ${password.code_id}`
      }))
    )
  ];
}

export async function readSecuritySteps(
  organizationId: string,
  user: GoogleWorkspaceUser,
  signal: AbortSignal
): Promise<readonly [OffboardingStepState, OffboardingStepState]> {
  try {
    const security = await getGoogleWorkspaceUserSecurity(organizationId, user.id, signal);
    if (security.user.id !== user.id) throw new Error("Unexpected user");
    return deriveSecurity(user, security);
  } catch (error) {
    const detail = userSecurityErrorMessage(error);
    return [failedStep("apps", detail), failedStep("app_passwords", detail)];
  }
}

// Groups

/** `complete` is true only when the last page was reached. */
export function deriveGroups(
  userId: string,
  pages: readonly GoogleWorkspaceUserGroupMembershipResult[],
  complete: boolean
): OffboardingStepState {
  if (pages.some((page) => page.user_id !== userId)) {
    return step("groups", "unknown", "Google answered for a different user.", "Read this step again.");
  }
  const memberships = new Map<string, GoogleWorkspaceUserGroupMembership>();
  let external = 0;
  let indirect = 0;
  for (const page of pages) {
    external += page.omitted_external_count;
    indirect += page.omitted_indirect_count;
    for (const membership of page.memberships) memberships.set(membership.group_id, membership);
  }
  const items = [...memberships.values()].map((membership) => ({
    key: membership.group_id,
    label: membership.group_primary_email,
    detail: membership.role.toLowerCase()
  }));
  const omitted =
    external + indirect > 0
      ? `Not included and not removable here: ${external} outside this organization and ${indirect} indirect or unavailable.`
      : null;

  if (!complete || pages.length === 0 || pages.some((page) => !page.verification_complete)) {
    return step(
      "groups",
      "unknown",
      `At least ${plural(items.length, "direct membership")}; the check is incomplete.`,
      joinDetails("Not every membership could be verified. Read this step again.", omitted),
      items
    );
  }
  if (items.length === 0) {
    return step("groups", "done", "There are no direct group memberships.", omitted);
  }
  return step(
    "groups",
    "open",
    `${plural(items.length, "direct group membership")} ${items.length === 1 ? "remains" : "remain"}.`,
    omitted,
    items
  );
}

export async function readGroupsStep(
  organizationId: string,
  user: GoogleWorkspaceUser,
  signal: AbortSignal
): Promise<OffboardingStepState> {
  const pages: GoogleWorkspaceUserGroupMembershipResult[] = [];
  const seenTokens = new Set<string>();
  let token: string | null = null;
  try {
    while (pages.length < GROUP_PAGE_LIMIT) {
      const page: GoogleWorkspaceUserGroupMembershipResult =
        await listGoogleWorkspaceUserGroupMemberships(
          organizationId,
          user.primary_email,
          GROUP_PAGE_SIZE,
          token,
          signal
        );
      pages.push(page);
      token = page.next_page_token;
      if (!token || seenTokens.has(token) || signal.aborted) break;
      seenTokens.add(token);
    }
    return deriveGroups(user.id, pages, !token);
  } catch (error) {
    return failedStep("groups", offboardingReadError(error));
  }
}

// Licenses

export function deriveLicense(
  user: GoogleWorkspaceUser,
  inventory: GoogleWorkspaceUserLicenseInventory
): OffboardingStepState {
  const items = inventory.assignments.map((assignment) => ({
    key: `${assignment.product_id}:${assignment.sku_id}`,
    label: assignment.sku_name,
    detail: assignment.product_name
  }));
  const unavailable = inventory.unavailable_product_ids.length;
  // WGASuite counts an unavailable product as checked, so this means that nothing was really checked.
  const nothingChecked = inventory.checked_product_count <= unavailable;
  if (inventory.incomplete || (nothingChecked && items.length === 0)) {
    return step(
      "license",
      "unknown",
      `Found ${plural(items.length, "license")}; the check is incomplete.`,
      nothingChecked
        ? "Google made none of the reviewed products available for this check."
        : `${plural(inventory.unchecked_sku_count, "license type")} could not be checked. Read this step again.`,
      items
    );
  }
  const caveat = joinDetails(
    items.length === 0 && "Only the license products reviewed by WGASuite are checked.",
    unavailable > 0 &&
      `${plural(unavailable, "product")} ${unavailable === 1 ? "was" : "were"} not available to this tenant and skipped.`
  );
  if (items.length === 0) return step("license", "done", "No reviewed license is assigned.", caveat);
  const reason = isProtectedAdministrator(user)
    ? ADMIN_DETAIL
    : user.archived
      ? "Licenses of archived users cannot be changed here. Use the Google Admin console."
      : null;
  return step(
    "license",
    reason ? "blocked" : "open",
    `${plural(items.length, "license")} ${items.length === 1 ? "is" : "are"} still assigned.`,
    joinDetails(reason, caveat),
    items
  );
}

export async function readLicenseStep(
  organizationId: string,
  user: GoogleWorkspaceUser,
  signal: AbortSignal
): Promise<OffboardingStepState> {
  try {
    const inventory = await listGoogleWorkspaceUserLicenses(organizationId, user.id, signal);
    if (inventory.user.id !== user.id) throw new Error("Unexpected user");
    return deriveLicense(user, inventory);
  } catch (error) {
    return failedStep("license", licensingErrorMessage(error));
  }
}
