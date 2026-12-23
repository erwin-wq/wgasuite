import type { Page } from "@playwright/test";

import { USER_SUSPEND_CORRELATION, directoryUser, practicalUserProfile } from "./fixtures";

type Body = Record<string, unknown>;
interface Reply {
  status: number;
  body: unknown;
}

export interface TenantState {
  user: Omit<typeof directoryUser, "is_super_admin" | "is_delegated_admin"> & {
    is_super_admin: boolean | null;
    is_delegated_admin: boolean | null;
    suspension_reason: string | null;
  };
  delegates: string[];
  groups: Array<{ email: string; role: "MEMBER" | "MANAGER" | "OWNER" }>;
  omittedExternal: number;
  omittedIndirect: number;
  apps: Array<{ id: string; name: string }>;
  appPasswords: Array<{ id: number; name: string }>;
  licenses: Array<{ id: string; name: string }>;
}

export const OWNER_EMAIL = directoryUser.primary_email;
export const APP = { id: "100000000000-fictional.apps.googleusercontent.com", name: "Fictional Calendar Sync" };
export const APP_PASSWORD = { id: 7, name: "Fictional Mail Client" };
export const LICENSE = { id: "1010020028", name: "Google Workspace Business Standard" };
export const DELEGATE = "assistant@northstar.example.invalid";
export const GROUP = "team@northstar.example.invalid";
export const SECRET = "fictional-local-auth-marker";

/** One user with one thing attached in every step. */
export function attachedState(changes: Partial<TenantState> = {}): TenantState {
  return {
    user: { ...directoryUser, suspension_reason: null },
    delegates: [DELEGATE],
    groups: [{ email: GROUP, role: "MEMBER" }],
    omittedExternal: 0,
    omittedIndirect: 0,
    apps: [APP],
    appPasswords: [APP_PASSWORD],
    licenses: [LICENSE],
    ...changes
  };
}

export function googleError(status: number, code: string, extra: Body = {}): Reply {
  return { status, body: { detail: { code, message: `Fictional ${code}.`, ...extra } } };
}

const EXPIRES = "2099-01-01T00:00:00Z";

/**
 * A stateful Google tenant with one user, on top of `installApiHarness` (install that first). A
 * write changes `state` only with the single-use token of its own preview, so the reads that
 * follow show the result. Paths are relative to `/google-workspace/`.
 */
export async function installOffboardingTenant(page: Page, state: TenantState) {
  const calls: Array<{ path: string; body: Body }> = [];
  const violations: string[] = [];
  /** Replaces the answer of one endpoint; return undefined to fall back to the state. */
  const overrides = new Map<string, (body: Body) => Reply | undefined | Promise<Reply | undefined>>();
  const confirmations = new Map<string, { path: string; typed: string | null; run: () => unknown }>();
  let issued = 0;

  function ok(body: unknown): Reply {
    return { status: 200, body };
  }

  /** Registers the one execute call that this preview allows. */
  function confirmation(path: string, run: () => unknown, typed: string | null = null) {
    const token = `fictional-confirmation-token-${++issued}`;
    confirmations.set(token, { path, typed, run });
    return { confirmation_token: token, expires_at: EXPIRES };
  }

  function execute(path: string, body: Body): Reply {
    const token = String(body.confirmation_token);
    const change = confirmations.get(token);
    if (!change || change.path !== path || (change.typed !== null && change.typed !== body.typed_confirmation)) {
      violations.push(`UNCONFIRMED_WRITE ${path}`);
      return googleError(409, "fictional_confirmation_invalid");
    }
    confirmations.delete(token);
    return ok(change.run());
  }

  function security() {
    const section = { status: "ok", reason: null, truncated: false };
    return {
      user: { id: state.user.id, primary_email: state.user.primary_email, display_name: state.user.full_name },
      two_step_verification: { status: "ok", reason: null, enrolled: true, enforced: false },
      oauth_tokens: {
        ...section,
        items: state.apps.map(({ id, name }) => ({
          client_id: id, display_text: name, anonymous: false, native_app: false, scopes: ["openid", "email"]
        }))
      },
      app_passwords: {
        ...section,
        items: state.appPasswords.map(({ id, name }) => ({
          code_id: id, name, creation_time: "2026-01-02T03:04:05Z", last_time_used: null
        }))
      },
      backup_codes: { status: "ok", reason: null, available_count: 0 },
      required_scope: "https://www.googleapis.com/auth/admin.directory.user.security",
      google_request_count: 3,
      read_only: true
    };
  }

  function groupPage(body: Body) {
    const size = Number(body.page_size);
    const start = Number(body.page_token ?? 0);
    const end = start + size;
    return {
      user_id: state.user.id,
      user_primary_email: state.user.primary_email,
      matched_by: "primary_email",
      memberships: state.groups.slice(start, end).map(({ email, role }) => ({
        group_id: `id-${email.split("@")[0]}`,
        group_name: `Group ${email.split("@")[0]}`,
        group_primary_email: email,
        role,
        member_type: "USER",
        status: "ACTIVE"
      })),
      next_page_token: end < state.groups.length ? String(end) : null,
      verification_complete: true,
      candidates_examined: Math.min(size, state.groups.length - start),
      omitted_external_count: state.omittedExternal,
      omitted_indirect_count: state.omittedIndirect
    };
  }

  function answer(path: string, body: Body): Reply | undefined {
    const { user } = state;
    const target = { target_google_id: user.id, target_primary_email: user.primary_email };
    switch (path) {
      case "users/lookup":
      case "users/get":
        return ok({ ...user, matched_by: "primary_email", profile: practicalUserProfile });

      case "gmail-delegates/list":
        if (user.suspended || user.archived) return googleError(409, "gmail_user_ineligible");
        return ok({
          owner_primary_email: user.primary_email,
          delegates: state.delegates.map((email) => ({ primary_email: email, verification_status: "accepted" }))
        });
      case "gmail-delegates/remove/preview": {
        const identities = { operation: "remove", owner_primary_email: user.primary_email, delegate_primary_email: body.delegate_email };
        return ok({
          ...identities,
          effect: "The delegate loses access to this mailbox.",
          ...confirmation("gmail-delegates/remove", () => {
            state.delegates = state.delegates.filter((email) => email !== body.delegate_email);
            return { ...identities, outcome: "removed", message: "Mailbox access was revoked." };
          })
        });
      }

      case "users/suspend/preview":
        return ok({
          operation: "suspend",
          organization_id: "organization-fictional",
          customer_id: "customer-fictional",
          ...target,
          previous_suspended: false,
          requested_suspended: true,
          effect: "The user will be suspended and lose access. Their data is not deleted.",
          ...confirmation("users/suspend", () => {
            state.user = { ...state.user, suspended: true, suspension_reason: "ADMIN" };
            return { operation: "suspend", ...target, previous_suspended: false, suspended: true, outcome: "suspended", message: "The user is suspended." };
          })
        });
      case "users/suspend/reconcile":
        return googleError(409, "google_user_confirmation_expired");
      case "users/changes/resolve-unknown":
        if (body.typed_acknowledgement !== "ACKNOWLEDGE UNKNOWN" || body.correlation_id !== USER_SUSPEND_CORRELATION) {
          violations.push(`UNACKNOWLEDGED ${path}`);
        }
        return ok({
          correlation_id: USER_SUSPEND_CORRELATION,
          operation: "suspend",
          ...target,
          status: "observed_unattributed",
          observed_state: "requested_state",
          previous_status: "unknown",
          resolved_by_original_actor: true,
          message: "Google shows the requested account status. WGASuite cannot tell which request caused it."
        });

      case "users/security":
        return ok(security());
      case "users/security/reauthenticate":
      case "users/licenses/changes/reauthenticate":
        if (body.password !== SECRET) violations.push(`WRONG_PASSWORD ${path}`);
        return ok({ reauthentication_token: "fictional-reauthentication-token", expires_at: EXPIRES });
      case "users/security/preview": {
        const revoke = body.operation === "oauth_app_revoke";
        const key = String(body.item_key);
        const item = revoke ? state.apps.find(({ id }) => id === key) : state.appPasswords.find(({ id }) => String(id) === key);
        if (!item || !body.reauthentication_token || "password" in body) violations.push(`BAD_PREVIEW ${path}`);
        const typed = `${revoke ? "REVOKE APP" : "DELETE APP PASSWORD"} ${key}`;
        return ok({
          operation: body.operation,
          user_id: user.id,
          primary_email: user.primary_email,
          item_key: key,
          item_label: item?.name ?? null,
          scopes: revoke ? ["openid", "email"] : [],
          creation_time: null,
          typed_confirmation: typed,
          effect: "Remove this item with one request.",
          impact_warnings: ["This cannot be undone."],
          ...confirmation("users/security/execute", () => {
            if (revoke) state.apps = state.apps.filter(({ id }) => id !== key);
            else state.appPasswords = state.appPasswords.filter(({ id }) => String(id) !== key);
            return {
              operation: body.operation,
              user_id: user.id,
              item_key: key,
              outcome: revoke ? "revoked" : "deleted",
              message: revoke ? "Google accepted the revocation." : "Google accepted the deletion."
            };
          }, typed)
        });
      }

      case "users/group-memberships":
        return ok(groupPage(body));
      case "groups/members/remove/preview": {
        const membership = state.groups.find(({ email }) => email === body.group_email);
        if (!membership || membership.role === "OWNER") violations.push(`BAD_PREVIEW ${path}`);
        const identities = { operation: "remove", group_primary_email: body.group_email, member_primary_email: user.primary_email };
        return ok({
          ...identities,
          member_role: membership?.role ?? "MEMBER",
          effect: "The user leaves this group.",
          ...confirmation("groups/members/remove", () => {
            state.groups = state.groups.filter(({ email }) => email !== body.group_email);
            return { ...identities, outcome: "removed", message: "The membership was removed." };
          })
        });
      }

      case "users/orgunit/preview": {
        if (body.destination_org_unit_id !== "id:root") violations.push(`UNEXPECTED_DESTINATION ${path}`);
        const source = user.org_unit_path;
        return ok({
          organization_id: "organization-fictional",
          customer_id: "customer-fictional",
          ...target,
          source_org_unit_path: source,
          destination_org_unit_id: "id:root",
          destination_org_unit_path: "/",
          effect: "Applicable Google Workspace services and policies may change.",
          admin_coverage: null,
          ...confirmation("users/orgunit", () => {
            state.user = { ...state.user, org_unit_path: "/" };
            return { ...target, previous_org_unit_path: source, org_unit_path: "/", outcome: "moved", message: "The user was moved." };
          })
        });
      }

      case "users/licenses/list":
        return ok({
          user: { id: user.id, primary_email: user.primary_email, display_name: user.full_name },
          assignments: state.licenses.map(({ id, name }) => ({
            product_id: "Google-Apps", product_name: "Google Workspace", sku_id: id, sku_name: name
          })),
          unavailable_product_ids: [],
          incomplete: false,
          unchecked_sku_count: 0,
          checked_product_count: 20,
          google_request_count: 60,
          read_only: true
        });
      case "users/licenses/changes/preview": {
        const license = state.licenses.find(({ id }) => id === body.sku_id);
        if (!license || body.operation !== "license_remove" || !body.reauthentication_token || body.impact_acknowledged !== true) {
          violations.push(`BAD_PREVIEW ${path}`);
        }
        const intent = { operation: "license_remove", product_id: body.product_id, sku_id: body.sku_id, new_sku_id: null };
        const typed = `REMOVE LICENSE ${user.primary_email}`;
        return ok({
          ...intent,
          target_google_id: user.id,
          primary_email: user.primary_email,
          full_name: user.full_name,
          product_name: "Google Workspace",
          sku_name: license?.name ?? "Unknown",
          new_sku_name: null,
          current_sku_ids: state.licenses.map(({ id }) => id),
          requires_reauthentication: true,
          typed_confirmation: typed,
          effect: "Remove this license with one request.",
          impact_warnings: ["The user loses access to the services of this SKU."],
          ...confirmation("users/licenses/changes/execute", () => {
            state.licenses = state.licenses.filter(({ id }) => id !== body.sku_id);
            return { ...intent, target_google_id: user.id, primary_email: user.primary_email, outcome: "removed", message: "The license was removed." };
          }, typed)
        });
      }

      case "gmail-delegates/remove":
      case "users/suspend":
      case "users/security/execute":
      case "groups/members/remove":
      case "users/orgunit":
      case "users/licenses/changes/execute":
        return execute(path, body);
    }
    return undefined;
  }

  await page.route("**/api/v1/**/google-workspace/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.split("/google-workspace/")[1];
    if (request.method() !== "POST") return route.fallback();
    const body = (request.postDataJSON() ?? {}) as Body;
    const reply = (await overrides.get(path)?.(body)) ?? answer(path, body);
    // Everything else, such as an unexpected write, is for the shared harness to judge.
    if (!reply) return route.fallback();
    calls.push({ path, body });
    // The page may have aborted this read in the meantime.
    await route.fulfill({ status: reply.status, contentType: "application/json", body: JSON.stringify(reply.body) }).catch(() => undefined);
  });

  return {
    state,
    calls,
    violations,
    count: (path: string) => calls.filter((call) => call.path === path).length,
    override: (path: string, reply: (body: Body) => Reply | undefined | Promise<Reply | undefined>) => overrides.set(path, reply),
    restore: (path: string) => overrides.delete(path),
    /** Keeps the answers of one endpoint waiting until the returned function is called. */
    hold(path: string): () => void {
      let release: () => void = () => undefined;
      const gate = new Promise<void>((resolve) => { release = resolve; });
      overrides.set(path, async () => { await gate; return undefined; });
      return () => { overrides.delete(path); release(); };
    }
  };
}

export type OffboardingTenant = Awaited<ReturnType<typeof installOffboardingTenant>>;

const WRITES = new Set([
  "gmail-delegates/remove", "users/suspend", "users/security/execute",
  "groups/members/remove", "users/orgunit", "users/licenses/changes/execute"
]);

/** Every execute call that was sent, in order. */
export function writes(tenant: OffboardingTenant): string[] {
  return tenant.calls.map((call) => call.path).filter((path) => WRITES.has(path));
}
