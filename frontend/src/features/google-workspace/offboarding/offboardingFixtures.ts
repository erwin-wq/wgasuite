import type {
  ConnectorConfig,
  GoogleWorkspaceLicenseWritableCatalogue,
  GoogleWorkspaceUser,
  GoogleWorkspaceUserGroupMembershipResult,
  GoogleWorkspaceUserLicenseInventory,
  GoogleWorkspaceUserSecurity
} from "../../../types";

/** Synthetic data for the offboarding tests. */
export const testUser: GoogleWorkspaceUser = {
  id: "user-1",
  full_name: "Example Person",
  primary_email: "person@example.test",
  aliases: [],
  non_editable_aliases: [],
  suspended: false,
  archived: false,
  org_unit_path: "/Staff",
  is_mailbox_setup: true,
  is_super_admin: false,
  is_delegated_admin: false,
  is_guest_user: false,
  creation_time: null,
  last_login_time: null,
  matched_by: "primary_email"
};

export const testConnector = {
  id: "connector-1",
  organization_id: "org-1",
  connector_type: "google_workspace",
  status: "connected",
  admin_subject_email: "admin@example.test",
  service_account_email: null
} as ConnectorConfig;

export function testSecurity(
  changes: Partial<GoogleWorkspaceUserSecurity> = {}
): GoogleWorkspaceUserSecurity {
  const ok = { status: "ok", reason: null } as const;
  return {
    user: { id: "user-1", primary_email: "person@example.test", display_name: null },
    two_step_verification: { ...ok, enrolled: true, enforced: true },
    oauth_tokens: { ...ok, items: [], truncated: false },
    app_passwords: { ...ok, items: [], truncated: false },
    backup_codes: { ...ok, available_count: 0 },
    required_scope: "scope",
    google_request_count: 1,
    read_only: true,
    ...changes
  };
}

export function testGroups(
  emails: string[] = [],
  changes: Partial<GoogleWorkspaceUserGroupMembershipResult> = {}
): GoogleWorkspaceUserGroupMembershipResult {
  return {
    user_id: "user-1",
    user_primary_email: "person@example.test",
    matched_by: "primary_email",
    memberships: emails.map((email) => ({
      group_id: `id-${email}`,
      group_name: email,
      group_primary_email: email,
      role: "MEMBER",
      member_type: "USER",
      status: "ACTIVE"
    })),
    next_page_token: null,
    verification_complete: true,
    candidates_examined: emails.length,
    omitted_external_count: 0,
    omitted_indirect_count: 0,
    ...changes
  };
}

/** The license types that WGASuite can remove. */
export function testCatalogue(skuIds: string[] = ["Business"]): GoogleWorkspaceLicenseWritableCatalogue {
  return {
    products: [
      {
        product_id: "product",
        product_name: "Workspace",
        skus: skuIds.map((sku_id) => ({ sku_id, sku_name: sku_id }))
      }
    ]
  };
}

export function testLicenses(
  names: string[] = [],
  changes: Partial<GoogleWorkspaceUserLicenseInventory> = {}
): GoogleWorkspaceUserLicenseInventory {
  return {
    user: { id: "user-1", primary_email: "person@example.test", display_name: null },
    assignments: names.map((name) => ({
      product_id: "product",
      product_name: "Workspace",
      sku_id: name,
      sku_name: name
    })),
    unavailable_product_ids: [],
    incomplete: false,
    unchecked_sku_count: 0,
    checked_product_count: 3,
    google_request_count: 1,
    read_only: true,
    ...changes
  };
}
