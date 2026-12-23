import type { Page, Route } from "@playwright/test";

const now = "2026-11-21T08:00:00Z";

export const customers = [
  { id: "customer-northstar", name: "Northstar Labs", slug: "northstar", contact_name: null, contact_email: null, status: "active", notes: null, created_at: now, updated_at: now },
  { id: "customer-summit", name: "Summit Systems", slug: "summit", contact_name: null, contact_email: null, status: "active", notes: null, created_at: now, updated_at: now }
];

export const organizations = [
  { id: "organization-northstar", customer_id: customers[0].id, name: "Northstar Workspace", description: "Fictional QA tenant", created_at: now, updated_at: now },
  { id: "organization-summit", customer_id: customers[1].id, name: "Summit Workspace", description: "Second fictional QA tenant", created_at: now, updated_at: now }
];

export const connector = {
  id: "connector-fictional",
  organization_id: organizations[0].id,
  connector_type: "google_workspace",
  auth_method: "service_account_domain_wide_delegation",
  status: "connected",
  display_name: "Northstar Google Workspace",
  primary_domain: "northstar.example.invalid",
  admin_subject_email: "admin@northstar.example.invalid",
  credential_provider: "managed_file",
  credentials_configured: true,
  service_account_email: "service@fictional.invalid",
  service_account_client_id: "000000000000000000000",
  notes: null,
  created_at: now,
  updated_at: now,
  last_tested_at: now,
  last_error_code: null,
  last_error: null
};

export const workspaceTenant = {
  id: connector.id,
  display_name: connector.display_name,
  customer_id: customers[0].id,
  customer_name: customers[0].name,
  customer_status: "active",
  organization_id: organizations[0].id,
  organization_name: organizations[0].name,
  lifecycle_state: "active",
  connection_health: "healthy",
  identity_verification_status: "verified",
  configured_domain: connector.primary_domain,
  verified_primary_domain: connector.primary_domain,
  google_customer_id: "C00000000",
  service_account_client_id: connector.service_account_client_id,
  delegated_administrator_configured: true,
  credential_ownership: "managed",
  last_successful_verification_at: now,
  last_failed_verification_at: null,
  last_error_code: null,
  connection_config_revision: 4,
  lifecycle_revision: 1,
  cleanup_status: "not_required",
  open_candidate_count: 0,
  pending_activity: [],
  capabilities: [{
    capability_key: "directory.users.read",
    status: "verified",
    checked_at: now,
    expires_at: null,
    current_revision: true,
    last_successful_at: now,
    last_failed_at: null,
    error_code: null,
    error_category: null,
    result_message: "Verified with one bounded read.",
    probe_contract_version: "users-read-v1",
    api_method: "admin.directory_v1.users.get",
    required_scope: "https://www.googleapis.com/auth/admin.directory.user.readonly",
    request_count: 1,
    in_progress: false,
    remediation_steps: []
  }],
  available_actions: [
    "view_connection",
    "test_connection",
    "run_diagnostics",
    "replace_connection",
    "disable",
    "disconnect"
  ]
};

export const workspaceManifest = {
  capabilities: [{
    id: "directory.users.read",
    module_name: "Users",
    required_apis: ["Admin SDK API"],
    read_scopes: ["https://www.googleapis.com/auth/admin.directory.user.readonly"],
    write_scopes: [],
    required_for_activation: true,
    verification_supported: true,
    verification_method: "Read the delegated administrator.",
    verification_api_method: "admin.directory_v1.users.get",
    probe_contract_version: "users-read-v1",
    required_admin_privileges: ["Users: Read"],
    verification_evidence: "The delegated administrator was read successfully.",
    verification_limitations: "Does not prove write access.",
    max_google_requests: 1,
    documentation_url: "https://developers.google.com/workspace/admin/directory/reference/rest/v1/users/get"
  }],
  required_read_scopes: ["https://www.googleapis.com/auth/admin.directory.user.readonly"],
  optional_write_scopes: [],
  google_cloud_console_url: "https://console.cloud.google.com/iam-admin/serviceaccounts",
  domain_wide_delegation_url: "https://admin.google.com/ac/owl/domainwidedelegation",
  documentation_url: "https://developers.google.com/workspace/guides/create-credentials"
};

export const directoryUser = {
  id: "user-fictional",
  full_name: "Alex Example",
  given_name: "Alex",
  family_name: "Example",
  primary_email: "alex@northstar.example.invalid",
  aliases: ["alias@northstar.example.invalid"],
  non_editable_aliases: [],
  org_unit_path: "/Engineering",
  suspended: false,
  archived: false,
  is_super_admin: false,
  is_delegated_admin: false,
  is_guest_user: false,
  is_mailbox_setup: true,
  creation_time: "2024-01-02T03:04:05Z",
  last_login_time: now,
  customer_id: "C00000000"
};

export const practicalUserProfile = {
  first_name: { status: "available", value: "Alex" },
  last_name: { status: "available", value: "Example" },
  display_name: { status: "available", value: "Alex Example" },
  employee_id: { status: "unsupported", value: null },
  department: { status: "available", value: "Engineering" },
  job_title: { status: "available", value: "Platform Engineer" },
  manager: { status: "available", value: "manager@northstar.example.invalid" },
  organization_name: { status: "available", value: "Northstar Labs" },
  organization_location: { status: "not_configured", value: null },
  work_phones: {
    status: "available",
    items: [{ value: "+1 555 0100", type: "work", primary: true }]
  },
  work_emails: { status: "not_configured", items: [] },
  recovery_email: { status: "withheld", value: null },
  recovery_phone: { status: "withheld", value: null },
  password_change_required: { status: "available", value: false }
};

export const group = {
  id: "group-fictional",
  primary_email: "team@northstar.example.invalid",
  name: "Northstar Team",
  description: "Fictional team",
  aliases: [],
  non_editable_aliases: [],
  direct_members_count: 1,
  membership_mutable: true,
  restriction_reason: null
};

export const USER_SUSPEND_CORRELATION = "11111111-2222-4333-8444-999999999999";
export const GROUP_DELETE_CORRELATION = "11111111-2222-4333-8444-777777777777";

export const groupDeleteEvidence = {
  group_google_id: group.id,
  primary_email: group.primary_email,
  name: group.name,
  aliases: ["old-team@northstar.example.invalid"],
  non_editable_aliases: [],
  direct_member_count: 1,
  owner_count: 1,
  manager_count: 0,
  nested_group_count: 0,
  admin_role_assignment_count: 0,
  admin_role_names: [],
  parent_group_count: 1,
  parent_groups: [{ id: "group-parent-fictional", email: "all@northstar.example.invalid", name: "All staff" }],
  refusals: [],
  deletable: true
};

export const hierarchy = {
  total: 3,
  roots: [{
    id: "id:root",
    name: "Northstar Workspace",
    description: null,
    path: "/",
    parent_id: null,
    parent_path: null,
    read_only: true,
    user_move_protected: false,
    children: [
      { id: "id:engineering", name: "Engineering", description: "Fictional engineering OU", path: "/Engineering", parent_id: "id:root", parent_path: "/", read_only: true, user_move_protected: false, children: [] },
      { id: "id:guests", name: "Workspace Guests", description: null, path: "/Workspace Guests", parent_id: "id:root", parent_path: "/", read_only: true, user_move_protected: true, children: [] }
    ]
  }]
};

export const orgUnitDeleteCheck = {
  org_unit_id: "id:engineering",
  name: "Engineering",
  path: "/Engineering",
  parent_org_unit_id: "id:root",
  parent_path: "/",
  checks: [
    { key: "users", status: "empty", count: 0, count_complete: true, unverifiable_reason: null, detail: "No users are directly in this organizational unit." },
    { key: "child_org_units", status: "empty", count: 0, count_complete: true, unverifiable_reason: null, detail: "No child organizational units." },
    { key: "chromeos_devices", status: "empty", count: 0, count_complete: true, unverifiable_reason: null, detail: "No ChromeOS devices are in this organizational unit." },
    { key: "admin_role_assignments", status: "empty", count: 0, count_complete: true, unverifiable_reason: null, detail: "No admin role assignments are scoped to this organizational unit." }
  ],
  deletable: true,
  blocking_code: null,
  typed_confirmation: "DELETE OU /Engineering",
  known_limitations: ["Mobile devices follow their user and are covered by the user check."]
};

export const domainInventory = {
  domains: [
    { name: "northstar.example.invalid", kind: "primary", verified: true, creation_time: 1700000000 },
    { name: "research.northstar.example.invalid", kind: "secondary", verified: false, creation_time: null }
  ],
  aliases: [
    { name: "alias.northstar.example.invalid", parent_domain: "northstar.example.invalid", kind: "alias", verified: true, creation_time: 1700000100 }
  ],
  domain_count: 2,
  alias_count: 1,
  read_only: true
};

export const licenseSummary = {
  products: [
    {
      product_id: "Google-Apps",
      product_name: "Google Workspace",
      availability: "available",
      unavailable_reason: null,
      assigned_count: 12,
      skus: [
        { sku_id: "1010020028", sku_name: "Google Workspace Business Standard", catalogued: true, assigned_count: 12 }
      ]
    },
    {
      product_id: "101033",
      product_name: "Google Voice",
      availability: "not_available",
      unavailable_reason: "not_found",
      assigned_count: null,
      skus: []
    }
  ],
  incomplete: false,
  total_assigned_count: 12,
  available_product_count: 1,
  google_request_count: 2,
  read_only: true
};

export const adminRoleInventory = {
  roles: [
    {
      role_id: "1001",
      name: "Help Desk",
      description: "Fictional support role",
      is_system_role: true,
      is_super_admin_role: false,
      privileges: [{ service_id: "02", privilege_name: "USERS_RETRIEVE" }]
    },
    {
      role_id: "1002",
      name: "Custom Security Reader",
      description: null,
      is_system_role: false,
      is_super_admin_role: false,
      privileges: []
    }
  ],
  assignments: [{
    assignment_id: "2001",
    role_id: "1001",
    assigned_to: "109000000000000000000",
    assignee_type: "USER",
    scope_type: "ORG_UNIT",
    org_unit_id: "id:engineering",
    org_unit_path: "/Engineering",
    org_unit_resolution: "resolved",
    condition: null,
    expires_at: null,
    expired: false
  }],
  role_count: 2,
  assignment_count: 1,
  direct_assignments_only: true,
  effective_permissions_included: false,
  read_only: true
};

export const adminPrivilegeCatalog = {
  privileges: [
    { service_id: "02", service_name: "Users", privilege_name: "USERS_ALL", is_ou_scopable: true, parent_privilege_name: null, depth: 0 },
    { service_id: "02", service_name: "Users", privilege_name: "USERS_RETRIEVE", is_ou_scopable: true, parent_privilege_name: "USERS_ALL", depth: 1 },
    { service_id: "02", service_name: "Users", privilege_name: "USERS_UPDATE", is_ou_scopable: true, parent_privilege_name: "USERS_ALL", depth: 1 },
    { service_id: "03", service_name: "Groups", privilege_name: "GROUPS_ALL", is_ou_scopable: false, parent_privilege_name: null, depth: 0 }
  ],
  privilege_count: 4,
  service_count: 2,
  read_only: true
};

const platformOverview = {
  totals: { customers_count: 2, organizations_count: 2, assessments_count: 0, connector_configs_count: 1, scan_runs_count: 0, audit_events_count: 1 },
  customers: customers.map((customer) => ({ id: customer.id, name: customer.name, slug: customer.slug, status: customer.status, organization_count: 1, connector_config_count: customer.id === customers[0].id ? 1 : 0, last_scan_run_at: null, last_audit_event_at: now })),
  connector_configs: [{ id: connector.id, customer_id: customers[0].id, customer_name: customers[0].name, organization_id: organizations[0].id, organization_name: organizations[0].name, connector_type: connector.connector_type, status: connector.status, auth_method: connector.auth_method, primary_domain: connector.primary_domain, last_tested_at: now, last_error: null }],
  recent_scan_runs: [],
  recent_audit_events: [{ id: "audit-fictional", created_at: now, actor_email: "operator@example.invalid", actor_role: "platform_admin", customer_id: customers[0].id, customer_name: customers[0].name, action: "connector_config.viewed", object_type: "connector_config", object_id: connector.id, outcome: "success" }]
};

export const deletedUser = {
  id: "deleted-user-fictional",
  primary_email: "former@northstar.example.invalid",
  full_name: "Former Northstar Employee",
  org_unit_path: "/Sales",
  deletion_time: "2099-11-18T08:00:00Z",
  restore_window_ends_at: "2099-12-08T08:00:00Z",
  within_estimated_restore_window: true,
  was_super_admin: false,
  was_delegated_admin: false
};

export interface ApiHarness {
  calls: Array<{ method: string; path: string }>;
  rejectedWrites: string[];
  releaseDelayedUsers: () => void;
}

export async function installApiHarness(
  page: Page,
  options: {
    expiredSession?: boolean;
    role?: "platform_admin" | "customer_admin" | "customer_user";
    usersState?: "content" | "delayed" | "empty" | "error";
    workspaceTenantState?: "active" | "disconnected";
  } = {}
): Promise<ApiHarness> {
  const calls: ApiHarness["calls"] = [];
  const rejectedWrites: string[] = [];
  let releaseDelayedUsers: () => void = () => undefined;
  const delayedUsers = new Promise<void>((resolve) => {
    releaseDelayedUsers = resolve;
  });
  let replacementCandidate: Record<string, unknown> | null = null;
  let securityAppRevoked = false;

  await page.route("**/api/v1/**", async (route: Route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method();
    calls.push({ method, path });

    const respond = (body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
    if (path === "/api/v1/auth/login") {
      const email = String(request.postDataJSON()?.email ?? "");
      return respond({ access_token: email.startsWith("second") ? "fictional-second-token" : "fictional-e2e-token", token_type: "bearer" });
    }
    if (path === "/api/v1/auth/me") {
      if (options.expiredSession) return respond({ detail: "Session expired" }, 401);
      const isSecond = request.headers().authorization?.includes("fictional-second-token") === true;
      const harnessRole = options.role ?? "platform_admin";
      const role = harnessRole === "platform_admin" ? "platform_admin" : "customer_user";
      return respond({
        id: isSecond ? "operator-second-fictional" : "operator-fictional",
        email: isSecond ? "second@example.invalid" : "operator@example.invalid",
        full_name: isSecond ? "Second QA Operator" : "Fictional QA Operator",
        role,
        is_active: true,
        created_at: now,
        customer_memberships: harnessRole === "platform_admin" ? [] : [{ customer_id: customers[0].id, customer_name: customers[0].name, role: harnessRole, is_active: true }]
      });
    }
    if (path === "/api/v1/customers") return respond(customers);
    if (path === "/api/v1/organizations") return respond(organizations);
    if (path === "/api/v1/workspace-tenants") {
      return respond([
        options.workspaceTenantState === "disconnected"
          ? {
              ...workspaceTenant,
              lifecycle_state: "disconnected",
              connection_health: "stale",
              available_actions: ["view_connection", "reconnect", "permanent_remove"]
            }
          : workspaceTenant
      ]);
    }
    if (path === "/api/v1/workspace-onboarding/manifest") return respond(workspaceManifest);
    if (path.endsWith("/replacement-candidates") && method === "GET") {
      return respond(replacementCandidate ? [replacementCandidate] : []);
    }
    if (path.endsWith("/replacement-candidates") && method === "POST") {
      replacementCandidate = {
        id: "candidate-fictional",
        connector_config_id: workspaceTenant.id,
        organization_id: workspaceTenant.organization_id,
        customer_id: workspaceTenant.customer_id,
        workflow: "credential_rotation",
        status: "draft",
        expected_active_revision: workspaceTenant.connection_config_revision,
        revision: 1,
        credential_provider: "managed_file",
        credential_ownership: "managed",
        credentials_configured: true,
        service_account_email: connector.service_account_email,
        service_account_client_id: connector.service_account_client_id,
        admin_subject_email: connector.admin_subject_email,
        selected_capability_ids: ["directory.users.read"],
        identity_verification_status: "not_verified",
        verified_at: null,
        promoted_at: null,
        cancelled_at: null,
        promoted_active_revision: null,
        cleanup_status: null,
        evidence: [],
        created_at: now,
        updated_at: now
      };
      return respond(replacementCandidate, 201);
    }
    if (path.endsWith("/verify-identity") && method === "POST" && replacementCandidate) {
      replacementCandidate = {
        ...replacementCandidate,
        status: "verified",
        identity_verification_status: "verified",
        verified_at: now,
        evidence: [{
          capability_key: "directory.users.read",
          status: "verified",
          current_revision: true,
          checked_at: now,
          error_code: null,
          result_message: "Verified with one bounded read.",
          probe_contract_version: "users-read-v1",
          api_method: "admin.directory_v1.users.get",
          required_scope: "https://www.googleapis.com/auth/admin.directory.user.readonly",
          request_count: 1
        }]
      };
      return respond(replacementCandidate);
    }
    if (path.endsWith("/promote") && method === "POST" && replacementCandidate) {
      replacementCandidate = {
        ...replacementCandidate,
        status: "promoted",
        promoted_at: now,
        promoted_active_revision: 5,
        cleanup_status: "completed"
      };
      return respond(replacementCandidate);
    }
    if (path.endsWith("/connector-configs")) {
      return respond(path.includes(organizations[0].id) ? [connector] : [{ ...connector, id: "connector-summit", organization_id: organizations[1].id, display_name: "Summit Google Workspace", primary_domain: "summit.example.invalid" }]);
    }
    if (path === "/api/v1/connectors/google-workspace/checks") return respond([]);
    if (path.endsWith("/google-workspace/users/list")) {
      if (options.usersState === "delayed") await delayedUsers;
      if (options.usersState === "error") return respond({ detail: { code: "google_service_unavailable", message: "Directory temporarily unavailable." } }, 503);
      if (options.usersState === "empty") return respond({ users: [], next_page_token: null });
      const user = path.includes(organizations[1].id) ? { ...directoryUser, id: "user-summit", full_name: "Sam Summit", primary_email: "sam@summit.example.invalid", aliases: [] } : directoryUser;
      return respond({ users: [user], next_page_token: null });
    }
    if (path.endsWith("/google-workspace/users/deleted/list") && method === "POST") {
      return respond({
        users: [deletedUser],
        next_page_token: null,
        restore_window_notice:
          "Google documents that a deleted user can be restored for up to 20 days after deletion. The end of the window shown here is an estimate.",
        read_only: true
      });
    }
    if (path.endsWith("/google-workspace/users/lookup")) {
      return respond({ ...directoryUser, matched_by: "alias", profile: practicalUserProfile });
    }
    if (path.endsWith("/google-workspace/users/get") && method === "POST") {
      return respond({ ...directoryUser, matched_by: "primary_email", profile: practicalUserProfile });
    }
    if (path.endsWith("/google-workspace/users/password/reauthenticate") && method === "POST") {
      return respond({
        reauthentication_token: "fictional-password-reauthentication-token",
        expires_at: "2099-11-21T08:04:00Z"
      });
    }
    if (path.endsWith("/google-workspace/users/password/preview") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if ("password" in payload || "new_password" in payload) {
        rejectedWrites.push(`SECRET_IN_PREVIEW ${path}`);
      }
      return respond({
        operation: payload.operation,
        target_google_id: directoryUser.id,
        primary_email: directoryUser.primary_email,
        current_change_password_at_next_login: false,
        proposed_change_password_at_next_login: payload.change_password_at_next_login,
        reason: payload.reason,
        typed_confirmation: `RESET ${directoryUser.primary_email}`,
        confirmation_token: "fictional-password-preview-token",
        expires_at: "2099-11-21T08:05:00Z",
        effect: "Replace the Google password and set the next-login requirement.",
        external_sso_limitation: "External identity providers are unchanged."
      });
    }
    if (path.endsWith("/google-workspace/users/delete/reauthenticate") && method === "POST") {
      return respond({
        reauthentication_token: "fictional-delete-reauthentication-token",
        expires_at: "2099-11-21T08:04:00Z"
      });
    }
    if (path.endsWith("/google-workspace/users/delete/preview") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if ("password" in payload) rejectedWrites.push(`SECRET_IN_PREVIEW ${path}`);
      if (payload.data_impact_acknowledged !== true) rejectedWrites.push(`UNACKNOWLEDGED ${path}`);
      return respond({
        operation: "user_delete",
        target_google_id: directoryUser.id,
        primary_email: directoryUser.primary_email,
        full_name: directoryUser.full_name,
        org_unit_path: directoryUser.org_unit_path,
        suspended: false,
        alias_count: 1,
        last_login_time: now,
        reason: payload.reason,
        typed_confirmation: `DELETE ${directoryUser.primary_email}`,
        confirmation_token: "fictional-delete-preview-token",
        expires_at: "2099-11-21T08:05:00Z",
        effect: "Delete this Google Workspace account with one users.delete request.",
        impact_warnings: [
          "Drive files and other content the user owns are not transferred by WGASuite.",
          "Google documents that a deleted user can be restored for up to 20 days after deletion."
        ]
      });
    }
    if (path.endsWith("/google-workspace/users/undelete/reauthenticate") && method === "POST") {
      return respond({
        reauthentication_token: "fictional-restore-reauthentication-token",
        expires_at: "2099-11-21T08:04:00Z"
      });
    }
    if (path.endsWith("/google-workspace/users/undelete/preview") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if ("password" in payload) rejectedWrites.push(`SECRET_IN_PREVIEW ${path}`);
      if (payload.restore_limits_acknowledged !== true) rejectedWrites.push(`UNACKNOWLEDGED ${path}`);
      if (payload.org_unit_id !== "id:engineering") rejectedWrites.push(`UNVERIFIED_UNIT ${path}`);
      return respond({
        operation: "user_undelete",
        target_google_id: deletedUser.id,
        primary_email: deletedUser.primary_email,
        full_name: deletedUser.full_name,
        previous_org_unit_path: deletedUser.org_unit_path,
        deletion_time: deletedUser.deletion_time,
        restore_window_ends_at: deletedUser.restore_window_ends_at,
        org_unit_id: "id:engineering",
        org_unit_path: "/Engineering",
        reason: payload.reason,
        typed_confirmation: `RESTORE ${deletedUser.primary_email}`,
        confirmation_token: "fictional-restore-preview-token",
        expires_at: "2099-11-21T08:05:00Z",
        effect: "Ask Google to restore this account into /Engineering with one users.undelete request.",
        former_administrator: "none",
        restore_warnings: [
          "WGASuite does not claim that mail, Drive, licenses or group memberships are fully restored.",
          "Google documents that a deleted user can be restored for up to 20 days after deletion."
        ]
      });
    }
    if (path.endsWith("/google-workspace/users/aliases/inventory") && method === "POST") {
      return respond({
        target_google_id: directoryUser.id,
        primary_email: directoryUser.primary_email,
        editable_aliases: directoryUser.aliases,
        non_editable_aliases: ["alex@managed-alias.example.invalid"],
        eligible_domains: ["northstar.example.invalid", "research.example.invalid"],
        alias_limit: 30,
        inventory_status: "available"
      });
    }
    if (path.endsWith("/google-workspace/users/aliases/add/preview") && method === "POST") {
      const alias = String(request.postDataJSON()?.alias ?? "");
      if (alias.startsWith("conflict@")) {
        return respond({ detail: { code: "google_user_alias_address_conflict", message: "That address is already claimed." } }, 409);
      }
      if (alias.startsWith("forbidden@")) {
        return respond({ detail: { code: "google_forbidden", message: "The delegated administrator lacks the required alias privilege." } }, 403);
      }
      return respond({
        operation: "user_alias_add",
        target_google_id: directoryUser.id,
        primary_email: directoryUser.primary_email,
        alias,
        editable_alias_count: directoryUser.aliases.length,
        alias_limit: 30,
        typed_confirmation: alias,
        confirmation_token: "fictional-alias-add-preview-token",
        expires_at: "2026-11-21T08:05:00Z",
        effect: "One editable alias will be added to this user."
      });
    }
    if (path.endsWith("/google-workspace/users/aliases/remove/preview") && method === "POST") {
      const alias = String(request.postDataJSON()?.alias ?? "");
      return respond({
        operation: "user_alias_remove",
        target_google_id: directoryUser.id,
        primary_email: directoryUser.primary_email,
        alias,
        editable_alias_count: directoryUser.aliases.length,
        alias_limit: 30,
        typed_confirmation: alias,
        confirmation_token: "fictional-alias-remove-preview-token",
        expires_at: "2026-11-21T08:05:00Z",
        effect: "Mail sent to this alias can stop arriving."
      });
    }
    if (path.endsWith("/google-workspace/users/aliases/add") && method === "POST") {
      const alias = String(request.postDataJSON()?.alias ?? "");
      if (alias.startsWith("expired@")) {
        return respond({ detail: { code: "google_user_alias_confirmation_expired", message: "The protected preview expired." } }, 409);
      }
      if (alias.startsWith("uncertain@")) {
        return respond({
          detail: {
            code: "google_service_unavailable",
            message: "The Google outcome is uncertain; check status without retrying.",
            correlation_id: "fictional-alias-correlation",
            reconciliation_available: true
          }
        }, 503);
      }
      return respond({
        operation: "user_alias_add",
        target_google_id: directoryUser.id,
        primary_email: directoryUser.primary_email,
        alias,
        outcome: "added",
        message: "The editable alias was added."
      });
    }
    if (path.endsWith("/google-workspace/users/aliases/reconcile") && method === "POST") {
      const alias = String(request.postDataJSON()?.alias ?? "");
      return respond({
        operation: "user_alias_add",
        status: "unknown",
        target_google_id: directoryUser.id,
        alias,
        alias_present: null,
        attempts: 4,
        correlation_id: "fictional-alias-correlation",
        message: "The alias state is still unknown. Do not submit the write again."
      });
    }
    if (path.endsWith("/google-workspace/groups/changes/domains") && method === "GET") {
      return respond({ eligible_domains: ["northstar.example.invalid", "research.example.invalid"] });
    }
    if (path.endsWith("/google-workspace/groups/create/reauthenticate") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if (!payload.password) rejectedWrites.push(`UNAUTHENTICATED ${path}`);
      return respond({ reauthentication_token: "fictional-group-create-reauth-token", expires_at: "2099-11-21T08:05:00Z" });
    }
    if (path.endsWith("/google-workspace/groups/create/preview") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      const email = String(payload.email ?? "");
      if ("password" in payload) rejectedWrites.push(`SECRET_IN_PREVIEW ${path}`);
      if (payload.reauthentication_token !== "fictional-group-create-reauth-token") rejectedWrites.push(`UNAUTHENTICATED ${path}`);
      if (email.startsWith("taken@")) {
        return respond({ detail: { code: "group_change_address_conflict", message: "A user, group, alias or pending Workspace change already uses that address." } }, 409);
      }
      return respond({
        operation: "group_create",
        email,
        name: payload.name,
        description: payload.description ?? null,
        typed_confirmation: `CREATE GROUP ${email}`,
        confirmation_token: "fictional-group-create-preview-token",
        expires_at: "2099-11-21T08:05:00Z",
        effect: "Google creates one new, empty group with this address, name and description.",
        checks: [
          "The domain is a verified primary or secondary domain of this tenant.",
          "No user, user alias, group or group alias uses the address."
        ]
      });
    }
    if (path.endsWith("/google-workspace/groups/create/execute") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      const email = String(payload.email ?? "");
      if (payload.typed_confirmation !== `CREATE GROUP ${email}`) rejectedWrites.push(`UNCONFIRMED ${path}`);
      if (email.startsWith("uncertain@")) {
        return respond({
          detail: {
            code: "google_timeout",
            message: "Google did not respond in time.",
            correlation_id: "11111111-2222-4333-8444-555555555555",
            reconciliation_available: true
          }
        }, 504);
      }
      return respond({
        operation: "group_create",
        group_google_id: "group-created-fictional",
        primary_email: email,
        name: payload.name,
        description: payload.description ?? null,
        outcome: "created",
        message: "The group was created. It has no members yet."
      });
    }
    if (path.endsWith("/google-workspace/groups/update/preview") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if (payload.impact_acknowledged !== true) rejectedWrites.push(`UNACKNOWLEDGED ${path}`);
      if (payload.group_google_id !== group.id) rejectedWrites.push(`GROUP_UPDATE_TARGET_NOT_IMMUTABLE ${path}`);
      if ("email" in payload) rejectedWrites.push(`GROUP_EMAIL_RENAME ${path}`);
      const afterName = payload.name ?? group.name;
      const afterDescription = payload.description ?? group.description;
      return respond({
        operation: "group_update",
        group_google_id: group.id,
        primary_email: group.primary_email,
        before_name: group.name,
        before_description: group.description,
        after_name: afterName,
        after_description: afterDescription,
        changed_fields: [
          ...(payload.name !== null && payload.name !== undefined ? ["name"] : []),
          ...(payload.description !== null && payload.description !== undefined ? ["description"] : [])
        ],
        confirmation_token: "fictional-group-update-preview-token",
        expires_at: "2099-11-21T08:05:00Z",
        effect: "Only the group's display name and/or description change."
      });
    }
    if (path.endsWith("/google-workspace/groups/update/execute") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if (String(payload.name ?? "").startsWith("Uncertain")) {
        return respond({
          detail: {
            code: "google_service_unavailable",
            message: "The Google outcome is uncertain.",
            correlation_id: "11111111-2222-4333-8444-666666666666",
            reconciliation_available: true
          }
        }, 503);
      }
      return respond({
        operation: "group_update",
        group_google_id: group.id,
        primary_email: group.primary_email,
        name: payload.name ?? group.name,
        description: payload.description ?? group.description,
        outcome: "updated",
        message: "The group's details were updated. Nothing else about the group changed."
      });
    }
    if (path.endsWith("/google-workspace/groups/delete/check") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if (payload.group_google_id !== group.id) rejectedWrites.push(`GROUP_DELETE_TARGET_NOT_IMMUTABLE ${path}`);
      return respond({ evidence: groupDeleteEvidence, typed_confirmation: `DELETE GROUP ${group.primary_email}`, known_limitations: ["WGASuite cannot restore a deleted group."] });
    }
    if (path.endsWith("/google-workspace/groups/delete/reauthenticate") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if (!payload.password) rejectedWrites.push(`UNAUTHENTICATED ${path}`);
      return respond({ reauthentication_token: "fictional-group-delete-reauth-token", expires_at: "2099-11-21T08:05:00Z" });
    }
    if (path.endsWith("/google-workspace/groups/delete/preview") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if ("password" in payload) rejectedWrites.push(`SECRET_IN_PREVIEW ${path}`);
      if (payload.reauthentication_token !== "fictional-group-delete-reauth-token") rejectedWrites.push(`UNAUTHENTICATED ${path}`);
      return respond({
        evidence: groupDeleteEvidence,
        typed_confirmation: `DELETE GROUP ${group.primary_email}`,
        confirmation_token: "fictional-group-delete-preview-token",
        expires_at: "2099-11-21T08:05:00Z",
        effect: "Google permanently deletes this group, its address and all its aliases. WGASuite cannot restore the group.",
        known_limitations: []
      });
    }
    if (path.endsWith("/google-workspace/users/suspend/preview") && method === "POST") {
      return respond({
        operation: "suspend",
        organization_id: "organization-fictional",
        customer_id: "customer-fictional",
        target_google_id: directoryUser.id,
        target_primary_email: directoryUser.primary_email,
        previous_suspended: false,
        requested_suspended: true,
        confirmation_token: "fictional-user-suspend-preview-token",
        expires_at: "2099-01-01T00:00:00Z",
        effect: "The user will be suspended and lose access. Their data is not deleted."
      });
    }
    if (path.endsWith("/google-workspace/users/suspend") && method === "POST") {
      return respond({
        detail: {
          code: "google_timeout",
          message: "Google did not respond in time.",
          correlation_id: USER_SUSPEND_CORRELATION,
          reconciliation_available: true
        }
      }, 504);
    }
    if (path.endsWith("/google-workspace/users/suspend/reconcile") && method === "POST") {
      return respond({
        detail: { code: "google_user_confirmation_expired", message: "The confirmation expired." }
      }, 409);
    }
    if (path.endsWith("/google-workspace/users/changes/resolve-unknown") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if (payload.typed_acknowledgement !== "ACKNOWLEDGE UNKNOWN") rejectedWrites.push(`UNACKNOWLEDGED ${path}`);
      if (payload.correlation_id !== USER_SUSPEND_CORRELATION) rejectedWrites.push(`UNEXPECTED_REFERENCE ${path}`);
      return respond({
        correlation_id: USER_SUSPEND_CORRELATION,
        operation: "suspend",
        target_google_id: directoryUser.id,
        target_primary_email: directoryUser.primary_email,
        status: "observed_unattributed",
        observed_state: "requested_state",
        previous_status: "unknown",
        resolved_by_original_actor: true,
        message: "Google shows the requested account status. WGASuite cannot tell which request caused it."
      });
    }
    if (path.endsWith("/google-workspace/groups/delete/execute") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if (payload.typed_confirmation !== `DELETE GROUP ${group.primary_email}`) rejectedWrites.push(`UNCONFIRMED ${path}`);
      if (payload.group_google_id !== group.id) rejectedWrites.push(`GROUP_DELETE_TARGET_NOT_IMMUTABLE ${path}`);
      return respond({
        detail: {
          code: "google_timeout",
          message: "Google did not respond in time.",
          correlation_id: GROUP_DELETE_CORRELATION,
          reconciliation_available: true
        }
      }, 504);
    }
    if (path.endsWith("/google-workspace/groups/changes/reconcile") && method === "POST" && (request.postDataJSON() ?? {}).confirmation_token === "fictional-group-delete-preview-token") {
      return respond({
        operation: "group_delete",
        status: "unknown",
        group_google_id: group.id,
        primary_email: group.primary_email,
        attempts: 4,
        correlation_id: GROUP_DELETE_CORRELATION,
        previous_status: "unknown",
        resolved_by_original_actor: true,
        message: "Google still shows the group, or it could not be read. The outcome remains unknown."
      });
    }
    if (path.endsWith("/google-workspace/groups/changes/resolve-unknown") && method === "POST" && (request.postDataJSON() ?? {}).correlation_id === GROUP_DELETE_CORRELATION) {
      const payload = request.postDataJSON() ?? {};
      if (payload.typed_acknowledgement !== "RESOLVE UNKNOWN") rejectedWrites.push(`UNACKNOWLEDGED ${path}`);
      return respond({
        operation: "group_delete",
        status: "observed_applied_unattributed",
        group_google_id: group.id,
        primary_email: group.primary_email,
        attempts: 1,
        correlation_id: GROUP_DELETE_CORRELATION,
        previous_status: "unknown",
        resolved_by_original_actor: true,
        message: "Google no longer shows the group, so it is recorded as deleted."
      });
    }
    if (path.endsWith("/google-workspace/groups/changes/reconcile") && method === "POST") {
      return respond({
        operation: "group_update",
        status: "unknown",
        group_google_id: group.id,
        primary_email: group.primary_email,
        attempts: 4,
        correlation_id: "11111111-2222-4333-8444-666666666666",
        previous_status: "unknown",
        resolved_by_original_actor: true,
        message: "The approved group state was not verified. The outcome remains unknown."
      });
    }
    if (path.endsWith("/google-workspace/groups/changes/resolve-unknown") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if (payload.typed_acknowledgement !== "RESOLVE UNKNOWN") rejectedWrites.push(`UNACKNOWLEDGED ${path}`);
      return respond({
        operation: "group_update",
        status: "observed_not_applied",
        group_google_id: group.id,
        primary_email: group.primary_email,
        attempts: 1,
        correlation_id: String(payload.correlation_id),
        previous_status: "unknown",
        resolved_by_original_actor: true,
        message: "Google does not show the approved group state, so the uncertain change is recorded as not applied."
      });
    }
    if (path.endsWith("/google-workspace/groups/aliases/inventory") && method === "POST") {
      return respond({
        group_google_id: group.id,
        primary_email: group.primary_email,
        name: group.name,
        editable_aliases: ["sales@northstar.example.invalid"],
        non_editable_aliases: ["team@alias.northstar.example.invalid"],
        eligible_domains: ["northstar.example.invalid", "research.example.invalid"],
        alias_limit: 30,
        inventory_status: "available"
      });
    }
    if (path.match(/\/google-workspace\/groups\/aliases\/(add|remove)\/preview$/) && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      const alias = String(payload.alias ?? "");
      const operation = path.includes("/aliases/add/") ? "group_alias_add" : "group_alias_remove";
      if (payload.group_google_id !== group.id) {
        rejectedWrites.push(`GROUP_ALIAS_TARGET_NOT_IMMUTABLE ${path}`);
      }
      if (alias.startsWith("conflict@")) {
        return respond({ detail: { code: "google_group_alias_address_conflict", message: "A user, group, alias or pending Workspace change already uses that address." } }, 409);
      }
      return respond({
        operation,
        group_google_id: group.id,
        primary_email: group.primary_email,
        alias,
        editable_alias_count: 1,
        alias_limit: 30,
        typed_confirmation: alias,
        confirmation_token: `fictional-${operation}-preview-token`,
        expires_at: "2099-11-21T08:05:00Z",
        effect: operation === "group_alias_add"
          ? "Google will deliver mail for this alias to the group after propagation."
          : "Removing this alias can stop mail delivery to the group for that address."
      });
    }
    if (path.match(/\/google-workspace\/groups\/aliases\/(add|remove)$/) && method === "POST") {
      const alias = String(request.postDataJSON()?.alias ?? "");
      const operation = path.endsWith("/add") ? "group_alias_add" : "group_alias_remove";
      if (alias.startsWith("stale@")) {
        return respond({ detail: { code: "google_group_alias_state_changed", message: "The group changed." } }, 409);
      }
      if (alias.startsWith("uncertain@")) {
        return respond({
          detail: {
            code: "google_timeout",
            message: "Google did not respond in time.",
            correlation_id: "fictional-group-alias-correlation",
            reconciliation_available: true
          }
        }, 504);
      }
      return respond({
        operation,
        group_google_id: group.id,
        primary_email: group.primary_email,
        alias,
        outcome: operation === "group_alias_add" ? "added" : "removed",
        message: "The editable group alias was added. Mail delivery can take up to 24 hours."
      });
    }
    if (path.endsWith("/google-workspace/groups/aliases/reconcile") && method === "POST") {
      const alias = String(request.postDataJSON()?.alias ?? "");
      return respond({
        operation: "group_alias_add",
        status: "unknown",
        group_google_id: group.id,
        alias,
        alias_present: null,
        attempts: 4,
        correlation_id: "fictional-group-alias-correlation",
        message: "The approved group alias state was not verified. Do not retry automatically."
      });
    }
    if (path.endsWith("/google-workspace/users/profile/preview") && method === "POST") {
      return respond({
        target_google_id: directoryUser.id,
        primary_email: directoryUser.primary_email,
        changes: [{ field: "department", current: "Engineering", proposed: "Platform", clearing: false }],
        confirmation_token: "fictional-profile-preview-token",
        expires_at: "2026-11-21T08:05:00Z",
        effect: "Only the listed work-profile fields will change; hidden values remain preserved."
      });
    }
    if (path.endsWith("/google-workspace/users/rename/preview") && method === "POST") {
      return respond({
        target_google_id: directoryUser.id,
        current_primary_email: directoryUser.primary_email,
        new_primary_email: "alex.renamed@northstar.example.invalid",
        destination_domain: "northstar.example.invalid",
        domain_verified: true,
        collision_check: "no_directory_user_found",
        typed_confirmation: "alex.renamed@northstar.example.invalid",
        confirmation_token: "fictional-rename-preview-token",
        expires_at: "2026-11-21T08:05:00Z",
        effect: "The primary sign-in address will change and the old address is expected to remain an alias."
      });
    }
    if (path.endsWith("/google-workspace/users/admin-role-assignments/list")) {
      return respond({
        user: {
          id: directoryUser.id,
          primary_email: directoryUser.primary_email,
          display_name: directoryUser.full_name,
          account_status: "ACTIVE"
        },
        assignments: [{
          assignment: { ...adminRoleInventory.assignments[0], assigned_to: directoryUser.id },
          role: adminRoleInventory.roles[0],
          provenance: "DIRECT",
          principal: {
            outcome: "verified",
            identity_type: "USER",
            principal_id: directoryUser.id,
            primary_email: directoryUser.primary_email,
            display_name: directoryUser.full_name,
            account_status: "ACTIVE",
            reason: null
          }
        }],
        assignment_count: 1,
        direct_count: 1,
        group_derived_count: 0,
        unknown_count: 0,
        google_reported_indirect_included: true,
        effective_permissions_included: false,
        read_only: true
      });
    }
    if (path.endsWith("/google-workspace/users/group-memberships")) {
      return respond({
        user_id: directoryUser.id,
        user_primary_email: directoryUser.primary_email,
        matched_by: "primary_email",
        memberships: [],
        next_page_token: null,
        verification_complete: true,
        candidates_examined: 0,
        omitted_external_count: 0,
        omitted_indirect_count: 0
      });
    }
    if (path.endsWith("/google-workspace/groups/search")) return respond({ groups: [group], next_page_token: null });
    if (path.endsWith("/google-workspace/groups/get")) return respond(group);
    if (path.endsWith("/google-workspace/groups/members/list")) return respond({ group, members: [], next_page_token: null });
    if (path.endsWith("/google-workspace/domains/list")) return respond(domainInventory);
    if (path.endsWith("/google-workspace/admin-roles/list")) return respond(adminRoleInventory);
    if (path.endsWith("/google-workspace/admin-privileges/list")) return respond(adminPrivilegeCatalog);
    if (path.endsWith("/google-workspace/admin-roles/get")) {
      const id = String(request.postDataJSON()?.id ?? "");
      const role = adminRoleInventory.roles.find((item) => item.role_id === id);
      if (!role) return respond({ detail: { code: "google_admin_role_not_found", message: "Role not found." } }, 404);
      return respond({ role, read_only: true });
    }
    if (path.endsWith("/google-workspace/admin-role-assignments/resolve-principal")) {
      const id = String(request.postDataJSON()?.id ?? "");
      const assignment = adminRoleInventory.assignments.find((item) => item.assignment_id === id);
      if (!assignment) return respond({ detail: { code: "google_role_assignment_not_found", message: "Assignment not found." } }, 404);
      return respond({
        assignment,
        principal: {
          outcome: "verified",
          identity_type: "USER",
          principal_id: assignment.assigned_to,
          primary_email: "admin@northstar.example.invalid",
          display_name: "Northstar Administrator",
          account_status: "ACTIVE",
          reason: null
        },
        direct_assignment: true,
        effective_permissions_included: false,
        read_only: true
      });
    }
    if (path.endsWith("/google-workspace/admin-role-assignments/get")) {
      const id = String(request.postDataJSON()?.id ?? "");
      const assignment = adminRoleInventory.assignments.find((item) => item.assignment_id === id);
      if (!assignment) return respond({ detail: { code: "google_role_assignment_not_found", message: "Assignment not found." } }, 404);
      return respond({ assignment, direct_assignment: true, effective_permissions_included: false, read_only: true });
    }
    if (path.endsWith("/google-workspace/domains/get")) {
      const name = String(request.postDataJSON()?.name ?? "");
      const domain = domainInventory.domains.find((item) => item.name === name);
      if (!domain) return respond({ detail: { code: "google_domain_not_found", message: "Domain not found." } }, 404);
      return respond({
        domain,
        aliases: domainInventory.aliases.filter((alias) => alias.parent_domain === domain.name)
      });
    }
    if (path.endsWith("/google-workspace/domain-aliases/get")) {
      const name = String(request.postDataJSON()?.name ?? "");
      const alias = domainInventory.aliases.find((item) => item.name === name);
      if (!alias) return respond({ detail: { code: "google_domain_alias_not_found", message: "Domain alias not found." } }, 404);
      return respond({ alias });
    }
    if (path.endsWith("/google-workspace/licenses/summary")) return respond(licenseSummary);
    // LIC-001.2 guarded license changes: catalogue, reauthentication and preview only. The
    // execute route is deliberately absent so any write lands in rejectedWrites.
    if (path.endsWith("/google-workspace/licenses/changes/catalogue") && method === "GET") {
      return respond({
        products: [
          {
            product_id: "Google-Apps",
            product_name: "Google Workspace",
            skus: [
              { sku_id: "1010020027", sku_name: "Google Workspace Business Starter" },
              { sku_id: "1010020028", sku_name: "Google Workspace Business Standard" }
            ]
          },
          { product_id: "Google-Vault", product_name: "Google Vault", skus: [{ sku_id: "Google-Vault", sku_name: "Google Vault" }] }
        ]
      });
    }
    if (path.endsWith("/google-workspace/users/licenses/changes/reauthenticate") && method === "POST") {
      return respond({ reauthentication_token: "fictional-license-reauthentication-token", expires_at: "2099-11-21T08:04:00Z" });
    }
    if (path.endsWith("/google-workspace/users/licenses/changes/preview") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if ("password" in payload) rejectedWrites.push(`SECRET_IN_PREVIEW ${path}`);
      if (payload.impact_acknowledged !== true) rejectedWrites.push(`UNACKNOWLEDGED ${path}`);
      if (payload.operation !== "license_assign" && !payload.reauthentication_token) {
        rejectedWrites.push(`UNAUTHENTICATED ${path}`);
      }
      const remove = payload.operation === "license_remove";
      return respond({
        operation: payload.operation,
        product_id: payload.product_id,
        sku_id: payload.sku_id,
        new_sku_id: payload.new_sku_id ?? null,
        target_google_id: directoryUser.id,
        primary_email: directoryUser.primary_email,
        full_name: directoryUser.full_name,
        product_name: "Google Workspace",
        sku_name: "Google Workspace Business Standard",
        new_sku_name: null,
        current_sku_ids: ["1010020028"],
        requires_reauthentication: payload.operation !== "license_assign",
        typed_confirmation: remove ? `REMOVE LICENSE ${directoryUser.primary_email}` : null,
        confirmation_token: "fictional-license-preview-token",
        expires_at: "2099-11-21T08:05:00Z",
        effect: "Remove this license from the user with one licenseAssignments.delete request.",
        impact_warnings: [
          "The user loses access to the services of this SKU.",
          "Billing: on a Flexible Plan charges for this license stop."
        ]
      });
    }
    if (path.endsWith("/google-workspace/users/licenses/list")) {
      return respond({
        user: { id: directoryUser.id, primary_email: directoryUser.primary_email, display_name: directoryUser.full_name },
        assignments: [
          { product_id: "Google-Apps", product_name: "Google Workspace", sku_id: "1010020028", sku_name: "Google Workspace Business Standard" }
        ],
        unavailable_product_ids: [],
        incomplete: false,
        unchecked_sku_count: 0,
        checked_product_count: 20,
        google_request_count: 60,
        read_only: true
      });
    }
    if (path.endsWith("/google-workspace/orgunits/delete/check") && method === "POST") {
      const orgUnitId = String(request.postDataJSON()?.org_unit_id ?? "");
      if (orgUnitId !== "id:engineering") rejectedWrites.push(`UNEXPECTED_DELETE_CHECK_TARGET ${path}`);
      return respond(orgUnitDeleteCheck);
    }
    if (path.endsWith("/google-workspace/orgunits/delete/reauthenticate") && method === "POST") {
      return respond({ reauthentication_token: "fictional-orgunit-delete-reauthentication-token", expires_at: "2099-11-21T08:04:00Z" });
    }
    if (path.endsWith("/google-workspace/orgunits/delete/preview") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if ("password" in payload) rejectedWrites.push(`SECRET_IN_PREVIEW ${path}`);
      if (!payload.reauthentication_token) rejectedWrites.push(`UNAUTHENTICATED ${path}`);
      return respond({
        org_unit_id: orgUnitDeleteCheck.org_unit_id,
        name: orgUnitDeleteCheck.name,
        path: orgUnitDeleteCheck.path,
        parent_path: orgUnitDeleteCheck.parent_path,
        checks: orgUnitDeleteCheck.checks,
        typed_confirmation: orgUnitDeleteCheck.typed_confirmation,
        confirmation_token: "fictional-orgunit-delete-preview-token",
        expires_at: "2099-11-21T08:05:00Z",
        effect: "Delete this empty organizational unit with one orgunits.delete request.",
        impact_warnings: ["Settings applied directly to this organizational unit are lost."],
        known_limitations: orgUnitDeleteCheck.known_limitations
      });
    }
    if (path.endsWith("/google-workspace/users/security/reauthenticate") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if (payload.user_id !== directoryUser.id || payload.operation !== "oauth_app_revoke") {
        rejectedWrites.push(`UNEXPECTED_SECURITY_WRITE_TARGET ${path}`);
      }
      return respond({ reauthentication_token: "fictional-security-write-reauthentication-token", expires_at: "2099-11-21T08:04:00Z" });
    }
    if (path.endsWith("/google-workspace/users/security/preview") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if ("password" in payload) rejectedWrites.push(`SECRET_IN_PREVIEW ${path}`);
      if (!payload.reauthentication_token) rejectedWrites.push(`UNAUTHENTICATED ${path}`);
      if (payload.item_key !== "100000000000-fictional.apps.googleusercontent.com") {
        rejectedWrites.push(`UNEXPECTED_SECURITY_WRITE_ITEM ${path}`);
      }
      return respond({
        operation: "oauth_app_revoke",
        user_id: directoryUser.id,
        primary_email: directoryUser.primary_email,
        item_key: "100000000000-fictional.apps.googleusercontent.com",
        item_label: "Fictional Calendar Sync",
        scopes: ["https://www.googleapis.com/auth/calendar.readonly", "email", "openid"],
        creation_time: null,
        typed_confirmation: "REVOKE APP 100000000000-fictional.apps.googleusercontent.com",
        confirmation_token: "fictional-security-write-preview-token",
        expires_at: "2099-11-21T08:05:00Z",
        effect: "Revoke the OAuth grant of the connected app Fictional Calendar Sync with one tokens.delete request.",
        impact_warnings: [
          "Revoking does not block the app. The user can authorize it again; blocking an app is an app access control setting in the Google Admin console."
        ]
      });
    }
    if (path.endsWith("/google-workspace/users/security/execute") && method === "POST") {
      const payload = request.postDataJSON() ?? {};
      if (
        payload.confirmation_token !== "fictional-security-write-preview-token" ||
        payload.typed_confirmation !== "REVOKE APP 100000000000-fictional.apps.googleusercontent.com"
      ) {
        rejectedWrites.push(`UNCONFIRMED_SECURITY_WRITE ${path}`);
        return respond({ detail: { code: "user_security_write_confirmation_invalid", message: "Invalid." } }, 400);
      }
      securityAppRevoked = true;
      return respond({
        operation: "oauth_app_revoke",
        user_id: directoryUser.id,
        item_key: "100000000000-fictional.apps.googleusercontent.com",
        outcome: "revoked",
        message: "Google accepted the revocation of this connected app's OAuth grant. The app is not blocked: the user can authorize it again."
      });
    }
    if (path.endsWith("/google-workspace/users/security") && method === "POST") {
      const userId = String(request.postDataJSON()?.user_id ?? "");
      if (userId !== directoryUser.id) rejectedWrites.push(`UNEXPECTED_SECURITY_TARGET ${path}`);
      return respond({
        user: { id: directoryUser.id, primary_email: directoryUser.primary_email, display_name: directoryUser.full_name },
        two_step_verification: { status: "ok", reason: null, enrolled: true, enforced: false },
        oauth_tokens: {
          status: "ok",
          reason: null,
          truncated: false,
          items: securityAppRevoked ? [] : [{
            client_id: "100000000000-fictional.apps.googleusercontent.com",
            display_text: "Fictional Calendar Sync",
            anonymous: false,
            native_app: false,
            scopes: ["https://www.googleapis.com/auth/calendar.readonly", "openid", "email"]
          }]
        },
        app_passwords: {
          status: "unavailable",
          reason: "scope_missing",
          items: [],
          truncated: false
        },
        backup_codes: { status: "ok", reason: null, available_count: 8 },
        required_scope: "https://www.googleapis.com/auth/admin.directory.user.security",
        google_request_count: 3,
        read_only: true
      });
    }
    if (path.endsWith("/google-workspace/orgunits/list")) return respond(hierarchy);
    if (path.endsWith("/google-workspace/orgunits/occupancy") && method === "POST") {
      const orgUnitId = String(request.postDataJSON()?.org_unit_id ?? "");
      if (orgUnitId !== "id:root") rejectedWrites.push(`UNEXPECTED_OCCUPANCY_TARGET ${path}`);
      return respond({
        org_unit_id: "id:root",
        name: "Northstar Workspace",
        path: "/",
        child_org_unit_count: 2,
        descendant_org_unit_count: 2,
        users: {
          status: "incomplete",
          direct_user_count: 9800,
          subtree_user_count: 10000,
          excluded_user_count: 0,
          pages_read: 20,
          page_budget: 20,
          page_size: 500
        },
        admin_coverage: {
          status: "complete",
          unavailable_reason: null,
          assignments: [{
            assignment_id: "900000000000000001",
            role_id: "900000000000000011",
            role_name: "Fictional Help Desk Admin",
            is_super_admin_role: false,
            assignee_type: "USER",
            assigned_to: "100000000000000000001",
            org_unit_id: "root",
            org_unit_path: "/",
            inherited: false
          }],
          customer_scope_assignment_count: 1,
          descendant_scope_assignment_count: 0
        },
        read_only: true
      });
    }
    if (path.endsWith("/google-workspace/gmail-delegates/list")) return respond({ owner_primary_email: directoryUser.primary_email, delegates: [] });
    if (path === "/api/v1/platform-admin/overview") return respond(platformOverview);

    if (method !== "GET") {
      rejectedWrites.push(`${method} ${path}`);
      return respond({ detail: { code: "e2e_write_blocked", message: "Release-gate fixtures reject writes." } }, 409);
    }
    return respond({ detail: "No release-gate fixture exists for this request." }, 404);
  });

  return { calls, rejectedWrites, releaseDelayedUsers };
}

export async function authenticate(page: Page): Promise<void> {
  await page.addInitScript(() => localStorage.setItem("wgasuite.authToken", "fictional-e2e-token"));
}

export async function seedAppearance(
  page: Page,
  theme: "navy-teal" | "cobalt-ice" | "graphite-copper",
  density: "comfortable" | "compact"
): Promise<void> {
  await page.addInitScript(({ nextTheme, nextDensity }) => {
    const accountId = "operator-fictional";
    let hash = 0x811c9dc5;
    for (let index = 0; index < accountId.length; index += 1) {
      hash ^= accountId.charCodeAt(index);
      hash = Math.imul(hash, 0x01000193);
    }
    const account = (hash >>> 0).toString(36);
    const preference = JSON.stringify({ version: 2, account, theme: nextTheme, density: nextDensity });
    localStorage.setItem(`wgasuite.ui.theme.account.v1.${account}`, preference);
    localStorage.setItem("wgasuite.ui.theme.active.v1", preference);
  }, { nextTheme: theme, nextDensity: density });
}
