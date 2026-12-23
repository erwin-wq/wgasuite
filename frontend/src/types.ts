export interface Organization {
  id: string;
  customer_id: string | null;
  name: string;
  description: string | null;
  created_at: string;
  updated_at: string;
}

export interface Customer {
  id: string;
  name: string;
  slug: string;
  contact_name: string | null;
  contact_email: string | null;
  status: "active" | "inactive" | "prospect" | string;
  notes: string | null;
  created_at: string;
  updated_at: string;
}

export type PlatformRole = "platform_admin" | "platform_support" | "customer_user";

export type CustomerMembershipRole = "customer_admin" | "customer_user" | "customer_viewer";

export interface UserCustomerMembership {
  customer_id: string;
  customer_name: string;
  role: CustomerMembershipRole;
  is_active: boolean;
}

export interface User {
  id: string;
  email: string;
  full_name: string;
  role: PlatformRole | string;
  is_active: boolean;
  created_at: string;
  customer_memberships: UserCustomerMembership[];
}

export interface Assessment {
  id: string;
  organization_id: string | null;
  historical_organization_id?: string | null;
  title: string;
  status: string;
  scope_summary: string | null;
  created_at: string;
  updated_at: string;
}

export interface Asset {
  id: string;
  organization_id: string | null;
  historical_organization_id?: string | null;
  name: string;
  asset_type: string;
  identifier: string | null;
  description: string | null;
  created_at: string;
  updated_at: string;
}

export interface DreadScore {
  id: string;
  finding_id: string;
  damage: number;
  reproducibility: number;
  exploitability: number;
  affected_users: number;
  discoverability: number;
  total_score: number;
  risk_level: "Low" | "Medium" | "High" | "Critical";
  created_at: string;
  updated_at: string;
}

export interface Finding {
  id: string;
  assessment_id: string;
  asset_id: string | null;
  title: string;
  description: string | null;
  status: string;
  mitigation: string | null;
  dread_score: DreadScore;
  created_at: string;
  updated_at: string;
}

export interface RiskLevelCounts {
  low: number;
  medium: number;
  high: number;
  critical: number;
}

export interface AssessmentReport {
  generated_at: string;
  assessment: Assessment;
  organization: Organization;
  assets: Asset[];
  findings: Finding[];
  total_findings: number;
  findings_per_risk_level: RiskLevelCounts;
  average_score: number | null;
  highest_score: number | null;
  highest_risk_level: DreadScore["risk_level"] | null;
}

export interface ScanRun {
  id: string;
  assessment_id: string;
  connector_type: "google_workspace_mock" | string;
  status: "pending" | "running" | "completed" | "failed" | string;
  started_at: string;
  completed_at: string | null;
  findings_created: number;
  summary: string | null;
  raw_result_json: Record<string, unknown> | null;
}

export interface GoogleWorkspaceCheck {
  check_id: string;
  title: string;
  category: string;
  risk_statement: string;
  description: string;
  recommendation: string;
  mock_status: "mock_only" | string;
  data_source_hint: string;
  future_google_api_hint: string;
  default_dread_score: DreadScoreCreate;
  default_risk_level: DreadScore["risk_level"] | string;
  maps_to_finding_title: string;
}

export type ConnectorAuthMethod =
  | "service_account_domain_wide_delegation"
  | "oauth_admin_consent"
  | "manual_import";

export type ConnectorStatus =
  | "not_configured"
  | "configured"
  | "connected"
  | "connection_failed";

export interface ConnectorConfig {
  id: string;
  organization_id: string;
  connector_type: "google_workspace";
  auth_method: ConnectorAuthMethod;
  status: ConnectorStatus;
  lifecycle_state?: WorkspaceTenantLifecycleState;
  connection_health?: WorkspaceTenantConnectionHealth;
  identity_verification_status?: "legacy_unverified" | "verified";
  google_customer_id?: string | null;
  identity_verified_at?: string | null;
  last_successful_verification_at?: string | null;
  last_failed_verification_at?: string | null;
  display_name: string;
  primary_domain: string | null;
  admin_subject_email: string | null;
  credential_provider: "file" | "managed_file";
  credentials_configured: boolean;
  service_account_email: string | null;
  service_account_client_id: string | null;
  notes: string | null;
  created_at: string;
  updated_at: string;
  last_tested_at: string | null;
  last_error_code: string | null;
  last_error: string | null;
}

export interface ConnectorConfigPayload {
  display_name: string;
  primary_domain: string | null;
  admin_subject_email: string | null;
  auth_method: ConnectorAuthMethod;
  notes: string | null;
}

export interface ConnectorConfigTestResult {
  status: "connected" | "connection_failed";
  tested_at: string;
  message: string;
  error_code: string | null;
  error_category: "configuration" | "google" | "network" | "unexpected" | null;
  retryable: boolean;
  persisted: boolean;
}

export interface ConnectorCredentialResult {
  credential_provider: "file" | "managed_file";
  credentials_configured: boolean;
  service_account_email: string;
  service_account_client_id: string;
}

export type GoogleWorkspaceUserMatchType =
  | "primary_email"
  | "alias"
  | "non_editable_alias"
  | "immutable_id";

export type GoogleWorkspaceUserProfileFieldStatus =
  | "available"
  | "not_configured"
  | "unavailable"
  | "withheld"
  | "unsupported";

export interface GoogleWorkspaceUserProfileValue {
  status: GoogleWorkspaceUserProfileFieldStatus;
  value: string | boolean | null;
}

export interface GoogleWorkspaceUserProfileContact {
  value: string;
  type: string;
  primary: boolean;
}

export interface GoogleWorkspaceUserProfileContacts {
  status: GoogleWorkspaceUserProfileFieldStatus;
  items: GoogleWorkspaceUserProfileContact[];
}

export interface GoogleWorkspaceUserProfile {
  first_name: GoogleWorkspaceUserProfileValue;
  last_name: GoogleWorkspaceUserProfileValue;
  display_name: GoogleWorkspaceUserProfileValue;
  employee_id: GoogleWorkspaceUserProfileValue;
  department: GoogleWorkspaceUserProfileValue;
  job_title: GoogleWorkspaceUserProfileValue;
  manager: GoogleWorkspaceUserProfileValue;
  organization_name: GoogleWorkspaceUserProfileValue;
  organization_location: GoogleWorkspaceUserProfileValue;
  work_phones: GoogleWorkspaceUserProfileContacts;
  work_emails: GoogleWorkspaceUserProfileContacts;
  recovery_email: GoogleWorkspaceUserProfileValue;
  recovery_phone: GoogleWorkspaceUserProfileValue;
  password_change_required: GoogleWorkspaceUserProfileValue;
}

export interface GoogleWorkspaceUser {
  id: string;
  full_name: string | null;
  primary_email: string;
  aliases: string[];
  non_editable_aliases: string[];
  suspended: boolean;
  archived: boolean | null;
  org_unit_path: string | null;
  is_mailbox_setup: boolean | null;
  is_super_admin: boolean | null;
  is_delegated_admin: boolean | null;
  is_guest_user: boolean | null;
  creation_time: string | null;
  last_login_time: string | null;
  suspension_reason?: string | null;
  deletion_time?: string | null;
  matched_by: GoogleWorkspaceUserMatchType;
  profile?: GoogleWorkspaceUserProfile;
}

export type GoogleWorkspaceUserStatusOperation = "suspend" | "reactivate";

/** Customer-admin read-only resolution of a user change whose Google outcome stayed unknown. */
export interface GoogleWorkspaceUserChangeResolutionResult {
  correlation_id: string;
  operation:
    | "suspend"
    | "reactivate"
    | "user_orgunit_move"
    | "profile_update"
    | "primary_email_rename"
    | "user_alias_add"
    | "user_alias_remove";
  target_google_id: string;
  target_primary_email: string;
  status:
    | "observed_unattributed"
    | "observed_not_applied"
    | "observed_not_visible"
    | "acknowledged_not_comparable";
  observed_state:
    | "requested_state"
    | "previous_state"
    | "other_state"
    | "user_absent"
    | "not_comparable";
  previous_status: "unknown" | "executing";
  resolved_by_original_actor: boolean;
  message: string;
}

export interface GoogleWorkspaceUserStatusPreview {
  operation: GoogleWorkspaceUserStatusOperation;
  organization_id: string;
  customer_id: string;
  target_google_id: string;
  target_primary_email: string;
  previous_suspended: boolean;
  requested_suspended: boolean;
  confirmation_token: string;
  expires_at: string;
  effect: string;
}

export interface GoogleWorkspaceUserStatusMutationResult {
  operation: GoogleWorkspaceUserStatusOperation;
  target_google_id: string;
  target_primary_email: string;
  previous_suspended: boolean;
  suspended: boolean;
  outcome: "suspended" | "reactivated";
  message: string;
}

export interface GoogleWorkspaceUserStatusReconciliationResult {
  operation: GoogleWorkspaceUserStatusOperation;
  target_google_id: string;
  target_primary_email: string;
  status: "verified" | "unknown";
  observed_suspended: boolean;
  attempts: number;
  correlation_id: string;
  message: string;
}

export interface GoogleWorkspaceUserOrgUnitMovePreview {
  organization_id: string;
  customer_id: string;
  target_google_id: string;
  target_primary_email: string;
  source_org_unit_path: string;
  destination_org_unit_id: string;
  destination_org_unit_path: string;
  confirmation_token: string;
  expires_at: string;
  effect: string;
  /** DIR-003.6 follow-up: informational only; not part of the confirmation. */
  admin_coverage?: GoogleWorkspaceUserOrgUnitMoveAdminCoverage | null;
}

export interface GoogleWorkspaceUserOrgUnitMoveCoverageAssignment {
  assignment_id: string;
  role_id: string;
  role_name: string | null;
  is_super_admin_role: boolean;
  assignee_type: string;
  assigned_to: string;
  org_unit_id: string;
  org_unit_path: string;
}

export interface GoogleWorkspaceUserOrgUnitMoveAdminCoverage {
  status: "complete" | "unavailable";
  unavailable_reason: string | null;
  gained: GoogleWorkspaceUserOrgUnitMoveCoverageAssignment[];
  lost: GoogleWorkspaceUserOrgUnitMoveCoverageAssignment[];
  unchanged: GoogleWorkspaceUserOrgUnitMoveCoverageAssignment[];
  customer_scope_assignment_count: number;
}

export interface GoogleWorkspaceUserOrgUnitMoveResult {
  target_google_id: string;
  target_primary_email: string;
  previous_org_unit_path: string;
  org_unit_path: string;
  outcome: "moved";
  message: string;
}

export interface GoogleWorkspaceUserOrgUnitMoveReconciliationResult {
  target_google_id: string;
  target_primary_email: string;
  status: "verified" | "unknown";
  observed_org_unit_path: string;
  attempts: number;
  correlation_id: string;
  message: string;
}

export type GoogleWorkspaceUserGroupRole = "MEMBER" | "MANAGER" | "OWNER";

export interface GoogleWorkspaceUserGroupMembership {
  group_id: string;
  group_name: string;
  group_primary_email: string;
  role: GoogleWorkspaceUserGroupRole;
  member_type: "USER";
  status: string | null;
}

export interface GoogleWorkspaceUserGroupMembershipResult {
  user_id: string;
  user_primary_email: string;
  matched_by: GoogleWorkspaceUserMatchType;
  memberships: GoogleWorkspaceUserGroupMembership[];
  next_page_token: string | null;
  verification_complete: boolean;
  candidates_examined: number;
  omitted_external_count: number;
  omitted_indirect_count: number;
}

export type UserDirectorySearchField =
  | "all"
  | "email"
  | "given_name"
  | "family_name"
  | "full_name";
export type UserDirectorySuspendedFilter = "all" | "active" | "suspended";
export type UserDirectoryAdminFilter = "all" | "super_admin" | "delegated_admin";
export type UserDirectoryArchivedFilter = "all" | "archived" | "not_archived";
export type UserDirectoryOrder = "email" | "given_name" | "family_name";
export type UserDirectorySortDirection = "ascending" | "descending";

export interface GoogleWorkspaceDirectoryUser {
  id: string;
  full_name: string | null;
  given_name: string | null;
  family_name: string | null;
  primary_email: string;
  org_unit_path: string | null;
  suspended: boolean | null;
  archived: boolean | null;
  is_super_admin: boolean | null;
  is_delegated_admin: boolean | null;
  creation_time: string | null;
  last_login_time: string | null;
}

export interface GoogleWorkspaceUserDirectoryResult {
  users: GoogleWorkspaceDirectoryUser[];
  next_page_token: string | null;
}

export interface GoogleWorkspaceDeletedUser {
  id: string;
  primary_email: string;
  full_name: string | null;
  org_unit_path: string | null;
  deletion_time: string | null;
  restore_window_ends_at: string | null;
  within_estimated_restore_window: boolean | null;
  was_super_admin: boolean | null;
  was_delegated_admin: boolean | null;
}

export interface GoogleWorkspaceDeletedUserInventory {
  users: GoogleWorkspaceDeletedUser[];
  next_page_token: string | null;
  restore_window_notice: string;
  read_only: true;
}

export type GoogleWorkspaceUserDeleteReason =
  | "offboarding"
  | "duplicate_account"
  | "security_incident"
  | "test_account_cleanup";

export interface GoogleWorkspaceUserLifecycleReauthentication {
  reauthentication_token: string;
  expires_at: string;
}

export interface GoogleWorkspaceUserDeletePreview {
  operation: "user_delete";
  target_google_id: string;
  primary_email: string;
  full_name: string | null;
  org_unit_path: string | null;
  suspended: boolean;
  alias_count: number;
  last_login_time: string | null;
  reason: GoogleWorkspaceUserDeleteReason;
  typed_confirmation: string;
  confirmation_token: string;
  expires_at: string;
  effect: string;
  impact_warnings: string[];
}

export interface GoogleWorkspaceUserDeleteResult {
  operation: "user_delete";
  target_google_id: string;
  primary_email: string;
  outcome: "deleted";
  message: string;
}

export interface GoogleWorkspaceUserDeleteReconciliationResult {
  operation: "user_delete";
  status: "observed_deleted_unattributed" | "observed_not_deleted" | "unknown";
  target_google_id: string;
  observed_state: "deleted" | "active" | "not_found" | null;
  attempts: number;
  correlation_id: string;
  message: string;
}

export interface GoogleWorkspaceUserUnresolvedChangeResolution {
  correlation_id: string;
  operation: "user_delete" | "user_undelete" | "password_reset" | "password_change_required";
  target_google_id: string;
  previous_status: "unknown" | "executing";
  observed_state: "deleted" | "active" | "not_found" | null;
  final_status: "reconciled" | "failed";
  resolution: "observed_target_state" | "observed_not_applied" | "acknowledged_without_observation";
  resolved_by_original_actor: boolean;
  message: string;
}

export type GoogleWorkspaceUserUndeleteReason =
  | "deleted_in_error"
  | "offboarding_reversed"
  | "security_review_cleared"
  | "business_request";

export type GoogleWorkspaceFormerAdministrator = "none" | "super_admin" | "delegated_admin" | "unknown";

export interface GoogleWorkspaceUserUndeletePreview {
  operation: "user_undelete";
  target_google_id: string;
  primary_email: string;
  full_name: string | null;
  previous_org_unit_path: string | null;
  deletion_time: string;
  restore_window_ends_at: string;
  org_unit_id: string;
  org_unit_path: string;
  reason: GoogleWorkspaceUserUndeleteReason;
  typed_confirmation: string;
  confirmation_token: string;
  expires_at: string;
  effect: string;
  former_administrator: GoogleWorkspaceFormerAdministrator;
  restore_warnings: string[];
  replaced_completed_delete?: boolean;
}

export interface GoogleWorkspaceUserUndeleteResult {
  operation: "user_undelete";
  target_google_id: string;
  primary_email: string;
  org_unit_path: string;
  outcome: "restore_accepted";
  message: string;
  former_administrator: GoogleWorkspaceFormerAdministrator;
}

export interface GoogleWorkspaceUserUndeleteReconciliationResult {
  operation: "user_undelete";
  status: "observed_active_unattributed" | "observed_not_restored" | "unknown";
  target_google_id: string;
  observed_state: "active" | "deleted" | "not_found" | null;
  observed_org_unit_path: string | null;
  attempts: number;
  correlation_id: string;
  message: string;
}

export interface GoogleWorkspaceUserDirectoryRequest {
  search: string;
  search_field: UserDirectorySearchField;
  org_unit_path: string | null;
  suspended: UserDirectorySuspendedFilter;
  admin_status: UserDirectoryAdminFilter;
  archived: UserDirectoryArchivedFilter;
  order_by: UserDirectoryOrder;
  sort_direction: UserDirectorySortDirection;
  page_size: 25 | 50 | 100;
  page_token: string | null;
}

export interface GoogleWorkspaceUserCreationPreviewRequest {
  given_name: string;
  family_name: string;
  primary_email: string;
  domain_name: string;
  org_unit_id: string;
  change_password_at_next_login: true;
}

export interface GoogleWorkspaceUserCreationPreview
  extends GoogleWorkspaceUserCreationPreviewRequest {
  org_unit_path: string;
  domain_verified: boolean;
  collision_check: "no_directory_user_found";
  confirmation_token: string;
  expires_at: string;
  effect: string;
}

export interface GoogleWorkspaceUserCreationResult {
  google_user_id: string;
  primary_email: string;
  full_name: string | null;
  org_unit_path: string;
  change_password_at_next_login: boolean;
  outcome: "created";
  message: string;
}

export interface GoogleWorkspaceUserCreationReconciliationResult {
  status: "observed_unattributed" | "not_observed" | "unknown";
  primary_email: string;
  observed_google_user_id: string | null;
  attempts: number;
  correlation_id: string;
  message: string;
}

export type GoogleWorkspaceUserPasswordOperation =
  | "password_reset"
  | "password_change_required";

export type GoogleWorkspaceUserPasswordReason =
  | "user_requested"
  | "suspected_compromise"
  | "account_recovery"
  | "security_policy";

export interface GoogleWorkspaceUserPasswordReauthentication {
  reauthentication_token: string;
  expires_at: string;
}

export interface GoogleWorkspaceUserPasswordPreview {
  operation: GoogleWorkspaceUserPasswordOperation;
  target_google_id: string;
  primary_email: string;
  current_change_password_at_next_login: boolean;
  proposed_change_password_at_next_login: boolean;
  reason: GoogleWorkspaceUserPasswordReason;
  typed_confirmation: string;
  confirmation_token: string;
  expires_at: string;
  effect: string;
  external_sso_limitation: string;
}

export interface GoogleWorkspaceUserPasswordMutationResult {
  operation: GoogleWorkspaceUserPasswordOperation;
  target_google_id: string;
  primary_email: string;
  change_password_at_next_login: boolean;
  outcome: "updated";
  message: string;
}

export interface GoogleWorkspaceUserPasswordReconciliationResult {
  operation: GoogleWorkspaceUserPasswordOperation;
  status: "observed_unattributed" | "unknown";
  target_google_id: string;
  observed_change_password_at_next_login: boolean | null;
  attempts: number;
  correlation_id: string;
  message: string;
}

export interface GoogleWorkspaceUserPasswordUnknownResolutionResult {
  operation: "password_reset";
  status: "acknowledged_unknown";
  target_google_id: string;
  message: string;
}

export interface GoogleWorkspaceUserProfileChanges {
  given_name?: string;
  family_name?: string;
  job_title?: string | null;
  department?: string | null;
  organization_name?: string | null;
  work_location?: string | null;
  manager_email?: string | null;
  work_phones?: string[];
  work_emails?: string[];
}

export interface GoogleWorkspaceUserFieldChange {
  field: string;
  current: string | string[] | null;
  proposed: string | string[] | null;
  clearing: boolean;
}

export interface GoogleWorkspaceUserProfileUpdatePreview {
  target_google_id: string;
  primary_email: string;
  changes: GoogleWorkspaceUserFieldChange[];
  confirmation_token: string;
  expires_at: string;
  effect: string;
}

export interface GoogleWorkspaceUserProfileUpdateResult {
  target_google_id: string;
  primary_email: string;
  changed_fields: string[];
  outcome: "updated";
  message: string;
}

export interface GoogleWorkspaceUserRenamePreview {
  target_google_id: string;
  current_primary_email: string;
  new_primary_email: string;
  destination_domain: string;
  domain_verified: boolean;
  collision_check: "no_directory_user_found";
  typed_confirmation: string;
  confirmation_token: string;
  expires_at: string;
  effect: string;
}

export interface GoogleWorkspaceUserRenameResult {
  target_google_id: string;
  previous_primary_email: string;
  primary_email: string;
  old_address_alias_observed: boolean | null;
  outcome: "renamed";
  message: string;
}

export interface GoogleWorkspaceUserUpdateReconciliationResult {
  operation: "profile_update" | "primary_email_rename";
  status: "verified" | "observed_unattributed" | "unknown";
  target_google_id: string;
  observed_primary_email: string | null;
  attempts: number;
  correlation_id: string;
  message: string;
}

export interface GoogleWorkspaceUserAliasInventory {
  target_google_id: string;
  primary_email: string;
  editable_aliases: string[];
  non_editable_aliases: string[];
  eligible_domains: string[];
  alias_limit: number;
  inventory_status: "available";
}

export interface GoogleWorkspaceUserAliasPreview {
  operation: "user_alias_add" | "user_alias_remove";
  target_google_id: string;
  primary_email: string;
  alias: string;
  editable_alias_count: number;
  alias_limit: number;
  typed_confirmation: string;
  confirmation_token: string;
  expires_at: string;
  effect: string;
}

export interface GoogleWorkspaceUserAliasMutationResult {
  operation: "user_alias_add" | "user_alias_remove";
  target_google_id: string;
  primary_email: string;
  alias: string;
  outcome: "added" | "removed";
  message: string;
}

export interface GoogleWorkspaceUserAliasReconciliationResult {
  operation: "user_alias_add" | "user_alias_remove";
  status: "observed_unattributed" | "unknown";
  target_google_id: string;
  alias: string;
  alias_present: boolean | null;
  attempts: number;
  correlation_id: string;
  message: string;
}

export type GoogleWorkspaceGroupAliasOperation = "group_alias_add" | "group_alias_remove";

export interface GoogleWorkspaceGroupAliasInventory {
  group_google_id: string;
  primary_email: string;
  name: string;
  editable_aliases: string[];
  non_editable_aliases: string[];
  eligible_domains: string[];
  alias_limit: number;
  inventory_status: "available";
}

export interface GoogleWorkspaceGroupAliasPreview {
  operation: GoogleWorkspaceGroupAliasOperation;
  group_google_id: string;
  primary_email: string;
  alias: string;
  editable_alias_count: number;
  alias_limit: number;
  typed_confirmation: string;
  confirmation_token: string;
  expires_at: string;
  effect: string;
}

export interface GoogleWorkspaceGroupAliasMutationResult {
  operation: GoogleWorkspaceGroupAliasOperation;
  group_google_id: string;
  primary_email: string;
  alias: string;
  outcome: "added" | "removed";
  message: string;
}

export interface GoogleWorkspaceGroupAliasReconciliationResult {
  operation: GoogleWorkspaceGroupAliasOperation;
  status: "observed_unattributed" | "observed_not_applied" | "unknown";
  group_google_id: string;
  alias: string;
  alias_present: boolean | null;
  attempts: number;
  correlation_id: string;
  message: string;
}

export type GoogleWorkspaceGroupChangeOperation = "group_create" | "group_update" | "group_delete";

export interface GoogleWorkspaceGroupCreateValues {
  email: string;
  name: string;
  description: string | null;
}

export interface GoogleWorkspaceGroupCreatePreview extends GoogleWorkspaceGroupCreateValues {
  operation: "group_create";
  typed_confirmation: string;
  confirmation_token: string;
  expires_at: string;
  effect: string;
  checks: string[];
}

export interface GoogleWorkspaceGroupUpdateValues {
  group_google_id: string;
  name: string | null;
  description: string | null;
  impact_acknowledged: boolean;
}

export interface GoogleWorkspaceGroupUpdatePreview {
  operation: "group_update";
  group_google_id: string;
  primary_email: string;
  before_name: string;
  before_description: string | null;
  after_name: string;
  after_description: string | null;
  changed_fields: Array<"name" | "description">;
  confirmation_token: string;
  expires_at: string;
  effect: string;
}

export interface GoogleWorkspaceGroupChangeResult {
  operation: GoogleWorkspaceGroupChangeOperation;
  group_google_id: string;
  primary_email: string;
  name: string;
  description: string | null;
  outcome: "created" | "updated";
  message: string;
}

export interface GoogleWorkspaceGroupChangeReconciliationResult {
  operation: GoogleWorkspaceGroupChangeOperation;
  status:
    | "observed_applied_unattributed"
    | "observed_not_applied"
    | "observed_conflicting"
    | "unknown";
  group_google_id: string | null;
  primary_email: string;
  attempts: number;
  correlation_id: string;
  previous_status: "unknown" | "executing";
  resolved_by_original_actor: boolean;
  message: string;
}

export type GoogleWorkspaceGroupDeleteRefusalCode =
  | "admin_role_assignments"
  | "parent_group_holds_admin_role"
  | "group_too_large_to_verify"
  | "admin_role_assignments_unverifiable"
  | "members_unverifiable"
  | "parent_groups_unverifiable"
  | "special_group"
  | "group_change_in_progress";

export interface GoogleWorkspaceGroupDeleteEvidence {
  group_google_id: string;
  primary_email: string;
  name: string;
  aliases: string[];
  non_editable_aliases: string[];
  direct_member_count: number | null;
  owner_count: number | null;
  manager_count: number | null;
  nested_group_count: number | null;
  admin_role_assignment_count: number | null;
  admin_role_names: string[];
  parent_group_count: number | null;
  parent_groups: Array<{ id: string; email: string; name: string | null }>;
  refusals: Array<{ code: GoogleWorkspaceGroupDeleteRefusalCode; detail: string }>;
  deletable: boolean;
}

export interface GoogleWorkspaceGroupDeleteCheck {
  evidence: GoogleWorkspaceGroupDeleteEvidence;
  typed_confirmation: string;
  known_limitations: string[];
}

export interface GoogleWorkspaceGroupDeletePreview {
  evidence: GoogleWorkspaceGroupDeleteEvidence;
  typed_confirmation: string;
  confirmation_token: string;
  expires_at: string;
  effect: string;
  known_limitations: string[];
}

export interface GoogleWorkspaceGroupDeleteResult {
  group_google_id: string;
  primary_email: string;
  outcome: "deleted";
  message: string;
}

export interface GoogleWorkspaceOrganizationalUnit {
  id: string;
  name: string;
  description: string | null;
  path: string;
  parent_id: string | null;
  parent_path: string | null;
  read_only: true;
  user_move_protected: boolean;
}

export interface GoogleWorkspaceOrganizationalUnitTreeNode
  extends GoogleWorkspaceOrganizationalUnit {
  children: GoogleWorkspaceOrganizationalUnitTreeNode[];
}

export interface GoogleWorkspaceOrganizationalUnitHierarchy {
  roots: GoogleWorkspaceOrganizationalUnitTreeNode[];
  total: number;
}

export interface GoogleWorkspaceOrganizationalUnitOccupancyUsers {
  status: "complete" | "incomplete";
  direct_user_count: number;
  subtree_user_count: number;
  excluded_user_count: number;
  pages_read: number;
  page_budget: number;
  page_size: number;
}

export interface GoogleWorkspaceOrganizationalUnitScopedAssignment {
  assignment_id: string;
  role_id: string;
  role_name: string | null;
  is_super_admin_role: boolean;
  assignee_type: string;
  assigned_to: string;
  org_unit_id: string;
  org_unit_path: string;
  inherited: boolean;
}

export interface GoogleWorkspaceOrganizationalUnitOccupancy {
  org_unit_id: string;
  name: string;
  path: string;
  child_org_unit_count: number;
  descendant_org_unit_count: number;
  users: GoogleWorkspaceOrganizationalUnitOccupancyUsers;
  admin_coverage: {
    status: "complete" | "unavailable";
    unavailable_reason: string | null;
    assignments: GoogleWorkspaceOrganizationalUnitScopedAssignment[];
    customer_scope_assignment_count: number;
    descendant_scope_assignment_count: number;
  };
  read_only: true;
}

export type GoogleWorkspaceDomainKind = "primary" | "secondary" | "domain";

export interface GoogleWorkspaceDomain {
  name: string;
  kind: GoogleWorkspaceDomainKind;
  verified: boolean | null;
  creation_time: number | null;
}

export interface GoogleWorkspaceDomainAlias {
  name: string;
  parent_domain: string;
  kind: "alias";
  verified: boolean | null;
  creation_time: number | null;
}

export interface GoogleWorkspaceDomainInventory {
  domains: GoogleWorkspaceDomain[];
  aliases: GoogleWorkspaceDomainAlias[];
  domain_count: number;
  alias_count: number;
  read_only: true;
}

export type GoogleWorkspaceLicenseAvailability =
  | "available"
  | "not_available"
  | "incomplete"
  | "not_checked";

export interface GoogleWorkspaceLicenseSku {
  sku_id: string;
  sku_name: string;
  catalogued: boolean;
  assigned_count: number;
}

export interface GoogleWorkspaceLicenseProduct {
  product_id: string;
  product_name: string;
  availability: GoogleWorkspaceLicenseAvailability;
  unavailable_reason: "not_found" | "forbidden" | null;
  assigned_count: number | null;
  skus: GoogleWorkspaceLicenseSku[];
}

export interface GoogleWorkspaceLicenseSummary {
  products: GoogleWorkspaceLicenseProduct[];
  incomplete: boolean;
  total_assigned_count: number;
  available_product_count: number;
  google_request_count: number;
  read_only: true;
}

export interface GoogleWorkspaceUserLicenseAssignment {
  product_id: string;
  product_name: string;
  sku_id: string;
  sku_name: string;
}

export interface GoogleWorkspaceUserLicenseInventory {
  user: { id: string; primary_email: string; display_name: string | null };
  assignments: GoogleWorkspaceUserLicenseAssignment[];
  unavailable_product_ids: string[];
  incomplete: boolean;
  unchecked_sku_count: number;
  checked_product_count: number;
  google_request_count: number;
  read_only: true;
}

export type GoogleWorkspaceUserSecuritySectionStatus = "ok" | "unavailable";
export type GoogleWorkspaceUserSecurityUnavailableReason =
  | "scope_missing"
  | "forbidden"
  | "rate_limited"
  | "temporarily_unavailable"
  | "invalid_response"
  | "error";

export interface GoogleWorkspaceUserSecuritySection {
  status: GoogleWorkspaceUserSecuritySectionStatus;
  reason: GoogleWorkspaceUserSecurityUnavailableReason | null;
}

export interface GoogleWorkspaceOAuthToken {
  client_id: string;
  display_text: string | null;
  anonymous: boolean;
  native_app: boolean;
  scopes: string[];
}

export interface GoogleWorkspaceAppPassword {
  code_id: number;
  name: string | null;
  creation_time: string | null;
  last_time_used: string | null;
}

/** DIR-001.5 guarded single-item user-security writes. No token or password material. */
export type GoogleWorkspaceUserSecurityOperation = "oauth_app_revoke" | "app_password_delete";

export interface GoogleWorkspaceUserSecurityWritePreview {
  operation: GoogleWorkspaceUserSecurityOperation;
  user_id: string;
  primary_email: string;
  item_key: string;
  item_label: string | null;
  scopes: string[];
  creation_time: string | null;
  typed_confirmation: string;
  confirmation_token: string;
  expires_at: string;
  effect: string;
  impact_warnings: string[];
}

export interface GoogleWorkspaceUserSecurityWriteResult {
  operation: GoogleWorkspaceUserSecurityOperation;
  user_id: string;
  item_key: string;
  outcome: "revoked" | "deleted";
  message: string;
}

export interface GoogleWorkspaceUserSecurityWriteReconciliationResult {
  operation: GoogleWorkspaceUserSecurityOperation;
  status: "observed_absent_unattributed" | "observed_present" | "unknown";
  user_id: string;
  item_key: string;
  attempts: number;
  correlation_id: string;
  previous_status: "unknown" | "executing";
  resolved_by_original_actor: boolean;
  message: string;
}

/** DIR-001.4 read-only security overview. Backup code values are never part of it. */
export interface GoogleWorkspaceUserSecurity {
  user: { id: string; primary_email: string; display_name: string | null };
  two_step_verification: GoogleWorkspaceUserSecuritySection & {
    enrolled: boolean | null;
    enforced: boolean | null;
  };
  oauth_tokens: GoogleWorkspaceUserSecuritySection & {
    items: GoogleWorkspaceOAuthToken[];
    truncated: boolean;
  };
  app_passwords: GoogleWorkspaceUserSecuritySection & {
    items: GoogleWorkspaceAppPassword[];
    truncated: boolean;
  };
  backup_codes: GoogleWorkspaceUserSecuritySection & { available_count: number | null };
  required_scope: string;
  google_request_count: number;
  read_only: true;
}

export interface GoogleWorkspaceDomainDetail {
  domain: GoogleWorkspaceDomain;
  aliases: GoogleWorkspaceDomainAlias[];
  read_only: true;
}

export interface GoogleWorkspaceDomainAliasDetail {
  alias: GoogleWorkspaceDomainAlias;
  read_only: true;
}

export interface GoogleWorkspaceRolePrivilege {
  service_id: string;
  privilege_name: string;
}

export interface GoogleWorkspaceAdminRole {
  role_id: string;
  name: string;
  description: string | null;
  is_system_role: boolean;
  is_super_admin_role: boolean;
  privileges: GoogleWorkspaceRolePrivilege[];
}

export interface GoogleWorkspaceRoleAssignment {
  assignment_id: string;
  role_id: string;
  assigned_to: string;
  assignee_type: "USER" | "GROUP" | "SERVICE_ACCOUNT" | "UNKNOWN";
  scope_type: "CUSTOMER" | "ORG_UNIT" | "UNKNOWN";
  org_unit_id: string | null;
  condition: string | null;
  expires_at: string | null;
  expired: boolean;
  org_unit_path?: string | null;
  org_unit_resolution?: "not_applicable" | "resolved" | "unknown" | "unavailable";
}

export interface GoogleWorkspacePrivilege {
  service_id: string;
  service_name: string | null;
  privilege_name: string;
  is_ou_scopable: boolean;
  parent_privilege_name: string | null;
  depth: number;
}

export interface GoogleWorkspacePrivilegeCatalog {
  privileges: GoogleWorkspacePrivilege[];
  privilege_count: number;
  service_count: number;
  read_only: true;
}

export interface GoogleWorkspaceAdminRoleInventory {
  roles: GoogleWorkspaceAdminRole[];
  assignments: GoogleWorkspaceRoleAssignment[];
  role_count: number;
  assignment_count: number;
  direct_assignments_only: true;
  effective_permissions_included: false;
  read_only: true;
}

export interface GoogleWorkspaceAdminRoleDetail {
  role: GoogleWorkspaceAdminRole;
  read_only: true;
}

export interface GoogleWorkspaceRoleAssignmentDetail {
  assignment: GoogleWorkspaceRoleAssignment;
  direct_assignment: true;
  effective_permissions_included: false;
  read_only: true;
}

export interface GoogleWorkspaceAdminPrincipal {
  outcome: "verified" | "unsupported" | "unresolved" | "ambiguous" | "lookup_unavailable";
  identity_type: "USER" | "GROUP" | "SERVICE_ACCOUNT" | "UNKNOWN";
  principal_id: string;
  primary_email: string | null;
  display_name: string | null;
  account_status: "ACTIVE" | "SUSPENDED" | "ARCHIVED" | "DELETED" | null;
  reason: string | null;
}

export interface GoogleWorkspaceRoleAssignmentPrincipal {
  assignment: GoogleWorkspaceRoleAssignment;
  principal: GoogleWorkspaceAdminPrincipal;
  direct_assignment: true;
  effective_permissions_included: false;
  read_only: true;
}

export interface GoogleWorkspaceAdminAssignmentUser {
  id: string;
  primary_email: string;
  display_name: string | null;
  account_status: "ACTIVE" | "SUSPENDED" | "ARCHIVED" | "DELETED";
}

export interface GoogleWorkspaceUserRoleAssignment {
  assignment: GoogleWorkspaceRoleAssignment;
  role: GoogleWorkspaceAdminRole | null;
  provenance: "DIRECT" | "GROUP_DERIVED" | "UNKNOWN";
  principal: GoogleWorkspaceAdminPrincipal;
}

export interface GoogleWorkspaceUserRoleAssignmentInventory {
  user: GoogleWorkspaceAdminAssignmentUser;
  assignments: GoogleWorkspaceUserRoleAssignment[];
  assignment_count: number;
  direct_count: number;
  group_derived_count: number;
  unknown_count: number;
  google_reported_indirect_included: true;
  effective_permissions_included: false;
  read_only: true;
}

export interface GoogleWorkspaceOrganizationalUnitCreatePreview {
  parent_org_unit_id: string;
  parent_path: string;
  name: string;
  description: string | null;
  expected_path: string;
  confirmation_token: string;
  expires_at: string;
  effect: string;
}

export interface GoogleWorkspaceOrganizationalUnitCreateResult {
  organizational_unit: GoogleWorkspaceOrganizationalUnit;
  outcome: "created";
  message: string;
}

export interface GoogleWorkspaceOrganizationalUnitCreateReconciliationResult {
  status: "verified" | "unknown";
  organizational_unit: GoogleWorkspaceOrganizationalUnit | null;
  expected_path: string;
  attempts: number;
  correlation_id: string;
  message: string;
}

export interface GoogleWorkspaceOrganizationalUnitDescriptionPreview {
  org_unit_id: string;
  name: string;
  path: string;
  original_description: string | null;
  proposed_description: string | null;
  confirmation_token: string;
  expires_at: string;
  effect: string;
}

export interface GoogleWorkspaceOrganizationalUnitDescriptionResult {
  organizational_unit: GoogleWorkspaceOrganizationalUnit;
  previous_description: string | null;
  outcome: "updated";
  message: string;
}

export interface GoogleWorkspaceOrganizationalUnitDescriptionReconciliationResult {
  status: "verified" | "unknown";
  organizational_unit: GoogleWorkspaceOrganizationalUnit | null;
  attempts: number;
  correlation_id: string;
  message: string;
}

export type GmailDelegateVerificationStatus =
  | "accepted"
  | "pending"
  | "rejected"
  | "unknown";

export interface GmailDelegate {
  primary_email: string;
  verification_status: GmailDelegateVerificationStatus;
}

export interface GmailDelegateList {
  owner_primary_email: string;
  delegates: GmailDelegate[];
}

export interface GmailDelegateChangePreview {
  operation: "create" | "remove";
  owner_primary_email: string;
  delegate_primary_email: string;
  confirmation_token: string;
  expires_at: string;
  effect: string;
}

export interface GmailDelegateMutationResult {
  operation: "create" | "remove";
  owner_primary_email: string;
  delegate_primary_email: string;
  outcome: "created" | "removed";
  message: string;
}

export type GmailDelegateObservedState =
  | "accepted"
  | "absent"
  | "not_observed"
  | "pending"
  | "rejected"
  | "unknown"
  | "present";

export interface GmailDelegateReconciliationResult {
  operation: "create" | "remove";
  owner_primary_email: string;
  delegate_primary_email: string;
  status: "verified" | "unknown";
  observed_state: GmailDelegateObservedState;
  attempts: number;
  correlation_id: string;
  message: string;
}

export interface GoogleWorkspaceGroup {
  id: string;
  primary_email: string;
  name: string;
  description: string | null;
  aliases: string[];
  non_editable_aliases: string[];
  direct_members_count: number | null;
  membership_mutable: boolean;
  restriction_reason: string | null;
}

export interface GoogleWorkspaceGroupSearchResult {
  groups: GoogleWorkspaceGroup[];
  next_page_token: string | null;
}

export type GoogleWorkspaceGroupMemberType =
  | "USER"
  | "GROUP"
  | "CUSTOMER"
  | "EXTERNAL"
  | "UNKNOWN";

export type GoogleWorkspaceGroupMemberRole = "MEMBER" | "MANAGER" | "OWNER" | "UNKNOWN";

export interface GoogleWorkspaceGroupMember {
  id: string;
  email: string | null;
  type: GoogleWorkspaceGroupMemberType;
  role: GoogleWorkspaceGroupMemberRole;
  status: string | null;
  direct: boolean;
  mutation_supported: boolean;
  restriction_reason: string | null;
  role_change_supported?: boolean;
}

export interface GoogleWorkspaceGroupMemberList {
  group: GoogleWorkspaceGroup;
  members: GoogleWorkspaceGroupMember[];
  next_page_token: string | null;
}

export interface GroupMembershipPreview {
  operation: "add" | "remove";
  group_primary_email: string;
  member_primary_email: string;
  member_role: "MEMBER" | "MANAGER" | "OWNER";
  confirmation_token: string;
  expires_at: string;
  effect: string;
}

export interface GroupMembershipMutationResult {
  operation: "add" | "remove";
  group_primary_email: string;
  member_primary_email: string;
  outcome: "added" | "removed";
  message: string;
}

export type GroupMemberAssignableRole = "MEMBER" | "MANAGER" | "OWNER";

export interface GroupMemberRoleReauthentication {
  reauthentication_token: string;
  expires_at: string;
}

export interface GroupMemberRolePreview {
  group_primary_email: string;
  member_primary_email: string;
  current_role: GroupMemberAssignableRole;
  target_role: GroupMemberAssignableRole;
  owner_change: boolean;
  requires_reauthentication: boolean;
  typed_confirmation: string | null;
  confirmation_token: string;
  expires_at: string;
  effect: string;
  warnings: string[];
}

export interface GroupMemberRoleMutationResult {
  group_primary_email: string;
  member_primary_email: string;
  previous_role: GroupMemberAssignableRole;
  role: GroupMemberAssignableRole;
  outcome: "updated";
  message: string;
}

export interface GroupMemberRoleReconciliationResult {
  group_primary_email: string;
  member_primary_email: string;
  target_role: GroupMemberAssignableRole;
  status: "verified" | "unknown";
  observed_role: GroupMemberAssignableRole | "UNKNOWN" | "absent";
  attempts: number;
  correlation_id: string;
  message: string;
}

export interface GroupMembershipReconciliationResult {
  operation: "add" | "remove";
  group_primary_email: string;
  member_primary_email: string;
  status: "verified" | "unknown";
  observed_state: "present" | "absent";
  attempts: number;
  correlation_id: string;
  message: string;
}

export interface PlatformAdminTotals {
  customers_count: number;
  organizations_count: number;
  assessments_count: number;
  connector_configs_count: number;
  scan_runs_count: number;
  audit_events_count: number;
}

export interface PlatformAdminCustomerSummary {
  id: string;
  name: string;
  slug: string;
  status: string;
  organization_count: number;
  connector_config_count: number;
  last_scan_run_at: string | null;
  last_audit_event_at: string | null;
}

export interface PlatformAdminConnectorSummary {
  id: string;
  customer_id: string | null;
  customer_name: string | null;
  organization_id: string;
  organization_name: string;
  connector_type: string;
  status: string;
  auth_method: string;
  primary_domain: string | null;
  last_tested_at: string | null;
  last_error: string | null;
}

export interface PlatformAdminScanRunSummary {
  id: string;
  customer_id: string | null;
  customer_name: string | null;
  organization_id: string;
  organization_name: string;
  assessment_id: string;
  assessment_title: string;
  connector_type: string;
  status: string;
  findings_created: number;
  started_at: string;
  completed_at: string | null;
  summary: string | null;
}

export interface PlatformAdminAuditEventSummary {
  id: string;
  created_at: string;
  actor_email: string | null;
  actor_role: string | null;
  customer_id: string | null;
  customer_name: string | null;
  action: string;
  object_type: string;
  object_id: string | null;
  outcome: string;
}

export interface PlatformAdminOverview {
  totals: PlatformAdminTotals;
  customers: PlatformAdminCustomerSummary[];
  connector_configs: PlatformAdminConnectorSummary[];
  recent_scan_runs: PlatformAdminScanRunSummary[];
  recent_audit_events: PlatformAdminAuditEventSummary[];
}

export type WorkspaceTenantLifecycleState = "draft" | "active" | "disabled" | "disconnected";
export type WorkspaceTenantConnectionHealth =
  | "unknown"
  | "untested"
  | "healthy"
  | "degraded"
  | "failed"
  | "stale";

export interface WorkspaceTenantCapabilityEvidence {
  capability_key: string;
  status: string;
  checked_at: string | null;
  expires_at: string | null;
  current_revision: boolean;
  last_successful_at: string | null;
  last_failed_at: string | null;
  error_code: string | null;
  error_category: string | null;
  result_message: string | null;
  probe_contract_version: string | null;
  api_method: string | null;
  required_scope: string | null;
  request_count: number;
  in_progress: boolean;
  remediation_steps: string[];
}

export interface WorkspaceTenant {
  id: string;
  display_name: string;
  customer_id: string;
  customer_name: string;
  customer_status: string;
  organization_id: string;
  organization_name: string;
  lifecycle_state: WorkspaceTenantLifecycleState;
  connection_health: WorkspaceTenantConnectionHealth;
  identity_verification_status: "legacy_unverified" | "verified";
  configured_domain: string | null;
  verified_primary_domain: string | null;
  google_customer_id: string | null;
  service_account_client_id: string | null;
  delegated_administrator_configured: boolean;
  credential_ownership: "managed" | "external" | "unconfigured";
  last_successful_verification_at: string | null;
  last_failed_verification_at: string | null;
  last_error_code: string | null;
  connection_config_revision: number;
  lifecycle_revision: number;
  cleanup_status: "not_required" | "pending" | "completed" | "failed";
  open_candidate_count: number;
  pending_activity: string[];
  capabilities: WorkspaceTenantCapabilityEvidence[];
  available_actions: Array<
    | "view_connection"
    | "test_connection"
    | "run_diagnostics"
    | "replace_connection"
    | "disable"
    | "resume"
    | "disconnect"
    | "reconnect"
    | "retry_cleanup"
    | "permanent_remove"
  >;
}

export type WorkspaceTenantRemovalVariant = "connector_only" | "connector_and_organization";

export interface WorkspaceTenantRemovalPlan {
  plan_id: string;
  manifest_digest: string;
  variant: WorkspaceTenantRemovalVariant;
  status: string;
  target: Record<string, string | number>;
  remove: Record<string, number>;
  retain: Record<string, number>;
  historical_ownership_changes: Record<string, number>;
  credential_cleanup: Record<string, string | number | boolean>;
  identity_reservation: Record<string, string | number | boolean>;
  blockers: Array<{ code: string; message: string }>;
  required_approvals: number;
  approval_count: number;
  created_at: string;
  expires_at: string;
}

export interface WorkspaceTenantRemovalApproval {
  plan_id: string;
  manifest_digest: string;
  approval_count: number;
  required_approvals: number;
  ready_to_execute: boolean;
  expires_at: string;
}

export interface WorkspaceTenantRemovalReceipt {
  receipt_id: string;
  manifest_digest: string;
  variant: WorkspaceTenantRemovalVariant;
  customer_id: string;
  original_organization_id: string;
  original_connector_config_id: string;
  outcome: string;
  cleanup_status: string;
  removed_counts: Record<string, number>;
  retained_counts: Record<string, number>;
  external_revocation_performed: boolean;
  completed_at: string | null;
  idempotent_replay: boolean;
}

export interface WorkspaceTenantLifecycleOperation {
  operation_id: string;
  operation: "disable" | "resume" | "disconnect" | "reconnect";
  lifecycle_state: WorkspaceTenantLifecycleState;
  connection_config_revision: number;
  lifecycle_revision: number;
  cleanup_status: "not_required" | "pending" | "completed" | "failed";
  google_requests: number;
  idempotent_replay: boolean;
}

export interface WorkspaceConnectionCandidateEvidence {
  capability_key: string;
  status: string;
  current_revision: boolean;
  checked_at: string;
  error_code: string | null;
  result_message: string | null;
  probe_contract_version: string | null;
  api_method: string | null;
  required_scope: string | null;
  request_count: number;
}

export interface WorkspaceConnectionCandidate {
  id: string;
  connector_config_id: string;
  organization_id: string;
  customer_id: string;
  workflow: "credential_rotation" | "administrator_change" | "connection_repair" | "reconnect";
  status: "draft" | "verified" | "promoted" | "cancelled";
  expected_active_revision: number;
  revision: number;
  credential_provider: "file" | "managed_file" | "unconfigured";
  credential_ownership: "managed" | "external";
  credentials_configured: boolean;
  service_account_email: string;
  service_account_client_id: string;
  admin_subject_email: string;
  selected_capability_ids: string[];
  identity_verification_status: "not_verified" | "verified";
  verified_at: string | null;
  promoted_at: string | null;
  cancelled_at: string | null;
  promoted_active_revision: number | null;
  cleanup_status: "not_required" | "pending" | "completed" | "failed" | null;
  evidence: WorkspaceConnectionCandidateEvidence[];
  created_at: string;
  updated_at: string;
}

export interface WorkspaceOnboardingCapability {
  id: string;
  module_name: string;
  required_apis: string[];
  read_scopes: string[];
  write_scopes: string[];
  required_for_activation: boolean;
  verification_supported: boolean;
  verification_method: string | null;
  verification_api_method: string | null;
  probe_contract_version: string | null;
  required_admin_privileges: string[];
  verification_evidence: string;
  verification_limitations: string;
  max_google_requests: number;
  documentation_url: string;
}

export interface WorkspaceOnboardingManifest {
  capabilities: WorkspaceOnboardingCapability[];
  required_read_scopes: string[];
  optional_write_scopes: string[];
  google_cloud_console_url: string;
  domain_wide_delegation_url: string;
  documentation_url: string;
}

export interface WorkspaceOnboardingDraft {
  id: string;
  status: "draft" | "cancelled" | "activated";
  setup_path: "quick" | "guided";
  revision: number;
  customer_id: string | null;
  customer_name: string | null;
  organization_id: string | null;
  organization_name: string | null;
  display_name: string;
  primary_domain: string | null;
  admin_subject_email: string | null;
  credential_provider: "file" | "managed_file" | null;
  credentials_configured: boolean;
  service_account_email: string | null;
  service_account_client_id: string | null;
  dwd_acknowledged: boolean;
  optional_scope_ids: string[];
  verification_status: "not_verified" | "verified" | "stale";
  verified_google_customer_id: string | null;
  reregistration_required?: boolean;
  identity_reservation_revision?: number | null;
  verified_at: string | null;
  expires_at: string | null;
  activated_connector_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkspaceOnboardingActivation {
  draft: WorkspaceOnboardingDraft;
  connector_id: string;
  organization_id: string;
  customer_id: string;
  lifecycle_state: "active";
  connection_health: "healthy";
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: "bearer";
}

export type OrganizationCreate = Pick<Organization, "name" | "description" | "customer_id">;

export type CustomerCreate = Pick<
  Customer,
  "name" | "slug" | "contact_name" | "contact_email" | "status" | "notes"
>;

export interface AssessmentCreate {
  organization_id: string;
  title: string;
  scope_summary: string | null;
}

export type AssetCreate = Pick<
  Asset,
  "organization_id" | "name" | "asset_type" | "identifier" | "description"
>;

export interface DreadScoreCreate {
  damage: number;
  reproducibility: number;
  exploitability: number;
  affected_users: number;
  discoverability: number;
}

export interface FindingCreate {
  assessment_id: string;
  asset_id: string | null;
  title: string;
  description: string | null;
  status: string;
  mitigation: string | null;
  dread_score: DreadScoreCreate;
}

// LIC-001.2 guarded single-user license changes.
export type GoogleWorkspaceLicenseChangeOperation =
  | "license_assign"
  | "license_reassign"
  | "license_remove";

export interface GoogleWorkspaceLicenseChangeIntent {
  operation: GoogleWorkspaceLicenseChangeOperation;
  product_id: string;
  sku_id: string;
  new_sku_id: string | null;
}

export interface GoogleWorkspaceLicenseWritableProduct {
  product_id: string;
  product_name: string;
  skus: { sku_id: string; sku_name: string }[];
}

export interface GoogleWorkspaceLicenseWritableCatalogue {
  products: GoogleWorkspaceLicenseWritableProduct[];
}

export interface GoogleWorkspaceLicenseChangePreview extends GoogleWorkspaceLicenseChangeIntent {
  target_google_id: string;
  primary_email: string;
  full_name: string | null;
  product_name: string;
  sku_name: string;
  new_sku_name: string | null;
  current_sku_ids: string[];
  requires_reauthentication: boolean;
  typed_confirmation: string | null;
  confirmation_token: string;
  expires_at: string;
  effect: string;
  impact_warnings: string[];
}

export interface GoogleWorkspaceLicenseChangeResult extends GoogleWorkspaceLicenseChangeIntent {
  target_google_id: string;
  primary_email: string;
  outcome: "assigned" | "reassigned" | "removed";
  message: string;
}

export interface GoogleWorkspaceLicenseChangeReconciliationResult
  extends GoogleWorkspaceLicenseChangeIntent {
  status: "observed_applied_unattributed" | "observed_not_applied" | "unknown";
  target_google_id: string;
  attempts: number;
  correlation_id: string;
  previous_status: "unknown" | "executing";
  resolved_by_original_actor: boolean;
  message: string;
}

export type GoogleWorkspaceOrgUnitDeleteCheckKey =
  | "users"
  | "child_org_units"
  | "chromeos_devices"
  | "admin_role_assignments";

export interface GoogleWorkspaceOrgUnitEmptinessCheck {
  key: GoogleWorkspaceOrgUnitDeleteCheckKey;
  status: "empty" | "not_empty" | "unverifiable";
  count: number | null;
  count_complete: boolean;
  unverifiable_reason: string | null;
  detail: string;
}

export interface GoogleWorkspaceOrgUnitDeleteCheck {
  org_unit_id: string;
  name: string;
  path: string;
  parent_org_unit_id: string;
  parent_path: string;
  checks: GoogleWorkspaceOrgUnitEmptinessCheck[];
  deletable: boolean;
  blocking_code: string | null;
  typed_confirmation: string;
  known_limitations: string[];
}

export interface GoogleWorkspaceOrgUnitDeletePreview {
  org_unit_id: string;
  name: string;
  path: string;
  parent_path: string;
  checks: GoogleWorkspaceOrgUnitEmptinessCheck[];
  typed_confirmation: string;
  confirmation_token: string;
  expires_at: string;
  effect: string;
  impact_warnings: string[];
  known_limitations: string[];
}

export interface GoogleWorkspaceOrgUnitDeleteResult {
  org_unit_id: string;
  path: string;
  outcome: "deleted";
  message: string;
}

export interface GoogleWorkspaceOrgUnitDeleteReconciliationResult {
  status: "observed_deleted_unattributed" | "observed_present" | "unknown";
  org_unit_id: string;
  path: string;
  attempts: number;
  correlation_id: string;
  previous_status: "unknown" | "executing";
  resolved_by_original_actor: boolean;
  message: string;
}
