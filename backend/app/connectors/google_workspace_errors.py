from __future__ import annotations

import json
import ssl
from enum import StrEnum

import httplib2
from google.auth.exceptions import RefreshError, TransportError
from googleapiclient.errors import HttpError

SAFE_GOOGLE_ERROR_REASONS = frozenset(
    {
        "accessNotConfigured",
        "backendError",
        "forbidden",
        "insufficientPermissions",
        "quotaExceeded",
        "rateLimitExceeded",
        "userRateLimitExceeded",
    }
)
RATE_LIMIT_REASONS = frozenset({"quotaExceeded", "rateLimitExceeded", "userRateLimitExceeded"})


class GoogleWorkspaceErrorCode(StrEnum):
    RECOVERY_LOCKDOWN = "recovery_lockdown"
    CUSTOMER_INACTIVE = "customer_inactive"
    TENANT_LIFECYCLE_BLOCKED = "tenant_lifecycle_blocked"
    TENANT_IDENTITY_UNVERIFIED = "tenant_identity_unverified"
    TENANT_IDENTITY_DUPLICATE = "tenant_identity_duplicate"
    CONNECTOR_NOT_CONFIGURED = "connector_not_configured"
    CREDENTIAL_REFERENCE_MISSING = "credential_reference_missing"
    CREDENTIALS_NOT_FOUND = "credentials_not_found"
    INVALID_CREDENTIALS = "invalid_credentials"
    INVALID_ADMIN_SUBJECT = "invalid_admin_subject"
    DELEGATION_FAILED = "delegation_failed"
    DELEGATION_REJECTED = "delegation_rejected"
    GOOGLE_AUTHENTICATION_REJECTED = "google_authentication_rejected"
    MISSING_SCOPE_OR_PERMISSION = "missing_scope_or_permission"
    GOOGLE_API_UNAVAILABLE = "google_api_unavailable"
    GOOGLE_FORBIDDEN = "google_forbidden"
    GOOGLE_UNAUTHORIZED = "google_unauthorized"
    GOOGLE_RATE_LIMITED = "google_rate_limited"
    GOOGLE_SERVICE_UNAVAILABLE = "google_service_unavailable"
    GOOGLE_TIMEOUT = "google_timeout"
    GOOGLE_NETWORK_ERROR = "google_network_error"
    GOOGLE_API_ERROR = "google_api_error"
    GOOGLE_USER_NOT_FOUND = "google_user_not_found"
    GOOGLE_USER_LOOKUP_MISMATCH = "google_user_lookup_mismatch"
    GOOGLE_TENANT_MISMATCH = "google_tenant_mismatch"
    GOOGLE_PAGE_TOKEN_INVALID = "google_page_token_invalid"
    GOOGLE_OPERATION_BUDGET_EXCEEDED = "google_operation_budget_exceeded"
    GOOGLE_CONFLICT = "google_conflict"
    GOOGLE_DOMAIN_NOT_FOUND = "google_domain_not_found"
    GOOGLE_DOMAIN_ALIAS_NOT_FOUND = "google_domain_alias_not_found"
    GOOGLE_DOMAIN_NAME_INVALID = "google_domain_name_invalid"
    GOOGLE_ADMIN_ROLE_NOT_FOUND = "google_admin_role_not_found"
    GOOGLE_ROLE_ASSIGNMENT_NOT_FOUND = "google_role_assignment_not_found"
    GOOGLE_RESOURCE_ID_INVALID = "google_resource_id_invalid"
    GOOGLE_USER_ADMIN_PROTECTED = "google_user_admin_protected"
    GOOGLE_USER_SELF_PROTECTED = "google_user_self_protected"
    GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED = "google_user_service_account_protected"
    GOOGLE_USER_ARCHIVED = "google_user_archived"
    GOOGLE_USER_DELETED = "google_user_deleted"
    GOOGLE_USER_GUEST_PROTECTED = "google_user_guest_protected"
    GOOGLE_USER_GUEST_STATUS_UNKNOWN = "google_user_guest_status_unknown"
    GOOGLE_USER_ALREADY_SUSPENDED = "google_user_already_suspended"
    GOOGLE_USER_ALREADY_ACTIVE = "google_user_already_active"
    GOOGLE_USER_SUSPENSION_REASON_UNSUPPORTED = "google_user_suspension_reason_unsupported"
    GOOGLE_USER_STATE_CHANGED = "google_user_state_changed"
    GOOGLE_USER_CONFIRMATION_INVALID = "google_user_confirmation_invalid"
    GOOGLE_USER_CONFIRMATION_EXPIRED = "google_user_confirmation_expired"
    GOOGLE_USER_CONFIRMATION_USED = "google_user_confirmation_used"
    GOOGLE_USER_RECONCILIATION_NOT_AVAILABLE = "google_user_reconciliation_not_available"
    GOOGLE_USER_RECONCILIATION_EXPIRED = "google_user_reconciliation_expired"
    GOOGLE_USER_CREATE_INPUT_INVALID = "google_user_create_input_invalid"
    GOOGLE_USER_CREATE_PASSWORD_INVALID = "google_user_create_password_invalid"
    GOOGLE_USER_CREATE_ADMIN_REQUIRED = "google_user_create_admin_required"
    GOOGLE_USER_CREATE_DOMAIN_INVALID = "google_user_create_domain_invalid"
    GOOGLE_USER_CREATE_ORGUNIT_INVALID = "google_user_create_orgunit_invalid"
    GOOGLE_USER_CREATE_ADDRESS_CONFLICT = "google_user_create_address_conflict"
    GOOGLE_USER_CREATE_DELETED_CONFLICT = "google_user_create_deleted_conflict"
    GOOGLE_USER_CREATE_STATE_CHANGED = "google_user_create_state_changed"
    GOOGLE_USER_CREATE_CONFIRMATION_INVALID = "google_user_create_confirmation_invalid"
    GOOGLE_USER_CREATE_CONFIRMATION_EXPIRED = "google_user_create_confirmation_expired"
    GOOGLE_USER_CREATE_CONFIRMATION_USED = "google_user_create_confirmation_used"
    GOOGLE_USER_CREATE_RECONCILIATION_NOT_AVAILABLE = (
        "google_user_create_reconciliation_not_available"
    )
    GOOGLE_USER_CREATE_RECONCILIATION_EXPIRED = "google_user_create_reconciliation_expired"
    GOOGLE_USER_UPDATE_INPUT_INVALID = "google_user_update_input_invalid"
    GOOGLE_USER_UPDATE_UNCHANGED = "google_user_update_unchanged"
    GOOGLE_USER_UPDATE_AMBIGUOUS_PROFILE = "google_user_update_ambiguous_profile"
    GOOGLE_USER_UPDATE_STATE_CHANGED = "google_user_update_state_changed"
    GOOGLE_USER_UPDATE_CONFIRMATION_INVALID = "google_user_update_confirmation_invalid"
    GOOGLE_USER_UPDATE_CONFIRMATION_EXPIRED = "google_user_update_confirmation_expired"
    GOOGLE_USER_UPDATE_CONFIRMATION_USED = "google_user_update_confirmation_used"
    GOOGLE_USER_UPDATE_RECONCILIATION_NOT_AVAILABLE = (
        "google_user_update_reconciliation_not_available"
    )
    GOOGLE_USER_RENAME_DOMAIN_INVALID = "google_user_rename_domain_invalid"
    GOOGLE_USER_RENAME_ADDRESS_CONFLICT = "google_user_rename_address_conflict"
    GOOGLE_USER_RENAME_TYPED_CONFIRMATION_INVALID = "google_user_rename_typed_confirmation_invalid"
    GOOGLE_USER_ALIAS_INPUT_INVALID = "google_user_alias_input_invalid"
    GOOGLE_USER_ALIAS_DOMAIN_INVALID = "google_user_alias_domain_invalid"
    GOOGLE_USER_ALIAS_QUOTA_EXCEEDED = "google_user_alias_quota_exceeded"
    GOOGLE_USER_ALIAS_ALREADY_EXISTS = "google_user_alias_already_exists"
    GOOGLE_USER_ALIAS_NOT_FOUND = "google_user_alias_not_found"
    GOOGLE_USER_ALIAS_NON_EDITABLE = "google_user_alias_non_editable"
    GOOGLE_USER_ALIAS_ADDRESS_CONFLICT = "google_user_alias_address_conflict"
    GOOGLE_USER_ALIAS_DELETED_CONFLICT = "google_user_alias_deleted_conflict"
    GOOGLE_USER_ALIAS_STATE_CHANGED = "google_user_alias_state_changed"
    GOOGLE_USER_ALIAS_CONFIRMATION_INVALID = "google_user_alias_confirmation_invalid"
    GOOGLE_USER_ALIAS_CONFIRMATION_EXPIRED = "google_user_alias_confirmation_expired"
    GOOGLE_USER_ALIAS_CONFIRMATION_USED = "google_user_alias_confirmation_used"
    GOOGLE_USER_ALIAS_TYPED_CONFIRMATION_INVALID = "google_user_alias_typed_confirmation_invalid"
    GOOGLE_USER_ALIAS_RECONCILIATION_NOT_AVAILABLE = (
        "google_user_alias_reconciliation_not_available"
    )
    GOOGLE_GROUP_ALIAS_INPUT_INVALID = "google_group_alias_input_invalid"
    GOOGLE_GROUP_ALIAS_DOMAIN_INVALID = "google_group_alias_domain_invalid"
    GOOGLE_GROUP_ALIAS_QUOTA_EXCEEDED = "google_group_alias_quota_exceeded"
    GOOGLE_GROUP_ALIAS_ALREADY_EXISTS = "google_group_alias_already_exists"
    GOOGLE_GROUP_ALIAS_NOT_FOUND = "google_group_alias_not_found"
    GOOGLE_GROUP_ALIAS_NON_EDITABLE = "google_group_alias_non_editable"
    GOOGLE_GROUP_ALIAS_ADDRESS_CONFLICT = "google_group_alias_address_conflict"
    GOOGLE_GROUP_ALIAS_DELETED_CONFLICT = "google_group_alias_deleted_conflict"
    GOOGLE_GROUP_ALIAS_STATE_CHANGED = "google_group_alias_state_changed"
    GOOGLE_GROUP_ALIAS_CONFIRMATION_INVALID = "google_group_alias_confirmation_invalid"
    GOOGLE_GROUP_ALIAS_CONFIRMATION_EXPIRED = "google_group_alias_confirmation_expired"
    GOOGLE_GROUP_ALIAS_CONFIRMATION_USED = "google_group_alias_confirmation_used"
    GOOGLE_GROUP_ALIAS_TYPED_CONFIRMATION_INVALID = "google_group_alias_typed_confirmation_invalid"
    GOOGLE_GROUP_ALIAS_RECONCILIATION_NOT_AVAILABLE = (
        "google_group_alias_reconciliation_not_available"
    )
    GOOGLE_GROUP_ALIAS_RECONCILIATION_EXPIRED = "google_group_alias_reconciliation_expired"
    GOOGLE_USER_PASSWORD_INPUT_INVALID = "google_user_password_input_invalid"
    GOOGLE_USER_PASSWORD_POLICY_REJECTED = "google_user_password_policy_rejected"
    GOOGLE_USER_PASSWORD_PRIVILEGE_REQUIRED = "google_user_password_privilege_required"
    GOOGLE_USER_PASSWORD_REAUTHENTICATION_FAILED = "google_user_password_reauthentication_failed"
    GOOGLE_USER_PASSWORD_REAUTHENTICATION_REQUIRED = (
        "google_user_password_reauthentication_required"
    )
    GOOGLE_USER_PASSWORD_STATE_UNAVAILABLE = "google_user_password_state_unavailable"
    GOOGLE_USER_PASSWORD_UNCHANGED = "google_user_password_unchanged"
    GOOGLE_USER_PASSWORD_STATE_CHANGED = "google_user_password_state_changed"
    GOOGLE_USER_PASSWORD_CONFIRMATION_INVALID = "google_user_password_confirmation_invalid"
    GOOGLE_USER_PASSWORD_CONFIRMATION_EXPIRED = "google_user_password_confirmation_expired"
    GOOGLE_USER_PASSWORD_CONFIRMATION_USED = "google_user_password_confirmation_used"
    GOOGLE_USER_PASSWORD_TYPED_CONFIRMATION_INVALID = (
        "google_user_password_typed_confirmation_invalid"
    )
    GOOGLE_USER_PASSWORD_RECONCILIATION_NOT_AVAILABLE = (
        "google_user_password_reconciliation_not_available"
    )
    GOOGLE_USER_DELETE_INPUT_INVALID = "google_user_delete_input_invalid"
    GOOGLE_USER_DELETE_PRIVILEGE_REQUIRED = "google_user_delete_privilege_required"
    GOOGLE_USER_DELETE_REAUTHENTICATION_FAILED = "google_user_delete_reauthentication_failed"
    GOOGLE_USER_DELETE_REAUTHENTICATION_REQUIRED = "google_user_delete_reauthentication_required"
    GOOGLE_USER_DELETE_STATE_CHANGED = "google_user_delete_state_changed"
    GOOGLE_USER_DELETE_CONFIRMATION_INVALID = "google_user_delete_confirmation_invalid"
    GOOGLE_USER_DELETE_CONFIRMATION_EXPIRED = "google_user_delete_confirmation_expired"
    GOOGLE_USER_DELETE_CONFIRMATION_USED = "google_user_delete_confirmation_used"
    GOOGLE_USER_DELETE_TYPED_CONFIRMATION_INVALID = "google_user_delete_typed_confirmation_invalid"
    GOOGLE_USER_DELETE_RECONCILIATION_NOT_AVAILABLE = (
        "google_user_delete_reconciliation_not_available"
    )
    GOOGLE_USER_UNDELETE_INPUT_INVALID = "google_user_undelete_input_invalid"
    GOOGLE_USER_UNDELETE_SUPER_ADMIN_REQUIRED = "google_user_undelete_super_admin_required"
    GOOGLE_USER_UNDELETE_PLATFORM_ADMIN_REQUIRED = "google_user_undelete_platform_admin_required"
    GOOGLE_USER_UNDELETE_REAUTHENTICATION_FAILED = "google_user_undelete_reauthentication_failed"
    GOOGLE_USER_UNDELETE_REAUTHENTICATION_REQUIRED = (
        "google_user_undelete_reauthentication_required"
    )
    GOOGLE_USER_UNDELETE_NOT_DELETED = "google_user_undelete_not_deleted"
    GOOGLE_USER_UNDELETE_TARGET_PROTECTED = "google_user_undelete_target_protected"
    GOOGLE_USER_UNDELETE_WINDOW_EXPIRED = "google_user_undelete_window_expired"
    GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT = "google_user_undelete_address_conflict"
    GOOGLE_USER_UNDELETE_STATE_CHANGED = "google_user_undelete_state_changed"
    GOOGLE_USER_UNDELETE_CONFIRMATION_INVALID = "google_user_undelete_confirmation_invalid"
    GOOGLE_USER_UNDELETE_CONFIRMATION_EXPIRED = "google_user_undelete_confirmation_expired"
    GOOGLE_USER_UNDELETE_CONFIRMATION_USED = "google_user_undelete_confirmation_used"
    GOOGLE_USER_UNDELETE_TYPED_CONFIRMATION_INVALID = (
        "google_user_undelete_typed_confirmation_invalid"
    )
    GOOGLE_USER_UNDELETE_RECONCILIATION_NOT_AVAILABLE = (
        "google_user_undelete_reconciliation_not_available"
    )
    GOOGLE_USER_UNDELETE_DELETE_UNRESOLVED = "google_user_undelete_delete_unresolved"
    GOOGLE_DELETED_USER_LOOKUP_INCOMPLETE = "google_deleted_user_lookup_incomplete"
    GOOGLE_USER_MUTATION_RESOLUTION_NOT_AVAILABLE = (
        "google_user_mutation_resolution_not_available"
    )
    GOOGLE_USER_MUTATION_RESOLUTION_PLATFORM_ADMIN_REQUIRED = (
        "google_user_mutation_resolution_platform_admin_required"
    )
    GMAIL_API_UNAVAILABLE = "gmail_api_unavailable"
    GMAIL_SCOPE_MISSING = "gmail_scope_missing"
    GMAIL_MAILBOX_NOT_CONFIGURED = "gmail_mailbox_not_configured"
    GMAIL_USER_INELIGIBLE = "gmail_user_ineligible"
    GMAIL_SELF_DELEGATION = "gmail_self_delegation"
    GMAIL_DELEGATE_ALREADY_EXISTS = "gmail_delegate_already_exists"
    GMAIL_DELEGATE_NOT_FOUND = "gmail_delegate_not_found"
    GMAIL_CONFIRMATION_INVALID = "gmail_confirmation_invalid"
    GMAIL_CONFIRMATION_EXPIRED = "gmail_confirmation_expired"
    GMAIL_CONFIRMATION_USED = "gmail_confirmation_used"
    GMAIL_RECONCILIATION_NOT_AVAILABLE = "gmail_reconciliation_not_available"
    GMAIL_RECONCILIATION_EXPIRED = "gmail_reconciliation_expired"
    GOOGLE_GROUP_NOT_FOUND = "google_group_not_found"
    GOOGLE_GROUP_LOOKUP_MISMATCH = "google_group_lookup_mismatch"
    GOOGLE_ORGUNIT_NOT_FOUND = "google_orgunit_not_found"
    GOOGLE_ORGUNIT_LOOKUP_MISMATCH = "google_orgunit_lookup_mismatch"
    GOOGLE_ORGUNIT_HIERARCHY_INVALID = "google_orgunit_hierarchy_invalid"
    GOOGLE_ORGUNIT_UNCHANGED = "google_orgunit_unchanged"
    GOOGLE_ORGUNIT_GUEST_PROTECTED = "google_orgunit_guest_protected"
    GOOGLE_ORGUNIT_STATE_CHANGED = "google_orgunit_state_changed"
    GOOGLE_ORGUNIT_CONFIRMATION_INVALID = "google_orgunit_confirmation_invalid"
    GOOGLE_ORGUNIT_CONFIRMATION_EXPIRED = "google_orgunit_confirmation_expired"
    GOOGLE_ORGUNIT_CONFIRMATION_USED = "google_orgunit_confirmation_used"
    GOOGLE_ORGUNIT_RECONCILIATION_NOT_AVAILABLE = "google_orgunit_reconciliation_not_available"
    GOOGLE_ORGUNIT_RECONCILIATION_EXPIRED = "google_orgunit_reconciliation_expired"
    GOOGLE_ORGUNIT_NAME_INVALID = "google_orgunit_name_invalid"
    GOOGLE_ORGUNIT_DESCRIPTION_INVALID = "google_orgunit_description_invalid"
    GOOGLE_ORGUNIT_ALREADY_EXISTS = "google_orgunit_already_exists"
    GOOGLE_ORGUNIT_PARENT_PROTECTED = "google_orgunit_parent_protected"
    GOOGLE_ORGUNIT_CREATE_STATE_CHANGED = "google_orgunit_create_state_changed"
    GOOGLE_ORGUNIT_CREATE_CONFIRMATION_INVALID = "google_orgunit_create_confirmation_invalid"
    GOOGLE_ORGUNIT_CREATE_CONFIRMATION_EXPIRED = "google_orgunit_create_confirmation_expired"
    GOOGLE_ORGUNIT_CREATE_CONFIRMATION_USED = "google_orgunit_create_confirmation_used"
    GOOGLE_ORGUNIT_CREATE_RECONCILIATION_NOT_AVAILABLE = (
        "google_orgunit_create_reconciliation_not_available"
    )
    GOOGLE_ORGUNIT_CREATE_RECONCILIATION_EXPIRED = "google_orgunit_create_reconciliation_expired"
    GOOGLE_ORGUNIT_DESCRIPTION_UNCHANGED = "google_orgunit_description_unchanged"
    GOOGLE_ORGUNIT_DESCRIPTION_CLEAR_UNSUPPORTED = "google_orgunit_description_clear_unsupported"
    GOOGLE_ORGUNIT_PRIVILEGE_REQUIRED = "google_orgunit_privilege_required"
    GOOGLE_ORGUNIT_DESCRIPTION_TARGET_PROTECTED = "google_orgunit_description_target_protected"
    GOOGLE_ORGUNIT_DESCRIPTION_STATE_CHANGED = "google_orgunit_description_state_changed"
    GOOGLE_ORGUNIT_DESCRIPTION_CONFIRMATION_INVALID = (
        "google_orgunit_description_confirmation_invalid"
    )
    GOOGLE_ORGUNIT_DESCRIPTION_CONFIRMATION_EXPIRED = (
        "google_orgunit_description_confirmation_expired"
    )
    GOOGLE_ORGUNIT_DESCRIPTION_CONFIRMATION_USED = "google_orgunit_description_confirmation_used"
    GOOGLE_ORGUNIT_DESCRIPTION_RECONCILIATION_NOT_AVAILABLE = (
        "google_orgunit_description_reconciliation_not_available"
    )
    GOOGLE_ORGUNIT_DESCRIPTION_RECONCILIATION_EXPIRED = (
        "google_orgunit_description_reconciliation_expired"
    )
    GROUP_MEMBER_ALREADY_EXISTS = "group_member_already_exists"
    GROUP_MEMBER_NOT_FOUND = "group_member_not_found"
    GROUP_MEMBER_UNSUPPORTED = "group_member_unsupported"
    GROUP_OWNER_PROTECTED = "group_owner_protected"
    GROUP_MEMBERSHIP_UNSUPPORTED = "group_membership_unsupported"
    GROUP_CONFIRMATION_INVALID = "group_confirmation_invalid"
    GROUP_CONFIRMATION_EXPIRED = "group_confirmation_expired"
    GROUP_CONFIRMATION_USED = "group_confirmation_used"
    GROUP_RECONCILIATION_NOT_AVAILABLE = "group_reconciliation_not_available"
    GROUP_RECONCILIATION_EXPIRED = "group_reconciliation_expired"
    GROUP_ROLE_UNCHANGED = "group_role_unchanged"
    GROUP_ROLE_INPUT_INVALID = "group_role_input_invalid"
    GROUP_ROLE_STATE_CHANGED = "group_role_state_changed"
    GROUP_ROLE_LAST_OWNER_PROTECTED = "group_role_last_owner_protected"
    GROUP_ROLE_MEMBER_PROTECTED = "group_role_member_protected"
    GROUP_ROLE_REAUTHENTICATION_REQUIRED = "group_role_reauthentication_required"
    GROUP_ROLE_REAUTHENTICATION_FAILED = "group_role_reauthentication_failed"
    GROUP_ROLE_TYPED_CONFIRMATION_INVALID = "group_role_typed_confirmation_invalid"
    GOOGLE_ORGUNIT_DELETE_TARGET_PROTECTED = "google_orgunit_delete_target_protected"
    GOOGLE_ORGUNIT_DELETE_NOT_EMPTY = "google_orgunit_delete_not_empty"
    GOOGLE_ORGUNIT_DELETE_EMPTINESS_UNPROVEN = "google_orgunit_delete_emptiness_unproven"
    GOOGLE_ORGUNIT_DELETE_PRIVILEGE_REQUIRED = "google_orgunit_delete_privilege_required"
    GOOGLE_ORGUNIT_DELETE_REJECTED = "google_orgunit_delete_rejected"
    GOOGLE_ORGUNIT_DELETE_IN_PROGRESS = "google_orgunit_delete_in_progress"
    GOOGLE_ORGUNIT_DELETE_UNRESOLVED = "google_orgunit_delete_unresolved"
    GOOGLE_ORGUNIT_DELETE_PENDING = "google_orgunit_delete_pending"
    GOOGLE_ORGUNIT_DELETE_STATE_CHANGED = "google_orgunit_delete_state_changed"
    GOOGLE_ORGUNIT_DELETE_CONFIRMATION_INVALID = "google_orgunit_delete_confirmation_invalid"
    GOOGLE_ORGUNIT_DELETE_CONFIRMATION_EXPIRED = "google_orgunit_delete_confirmation_expired"
    GOOGLE_ORGUNIT_DELETE_CONFIRMATION_USED = "google_orgunit_delete_confirmation_used"
    GOOGLE_ORGUNIT_DELETE_TYPED_CONFIRMATION_INVALID = (
        "google_orgunit_delete_typed_confirmation_invalid"
    )
    GOOGLE_ORGUNIT_DELETE_REAUTHENTICATION_FAILED = "google_orgunit_delete_reauthentication_failed"
    GOOGLE_ORGUNIT_DELETE_REAUTHENTICATION_REQUIRED = (
        "google_orgunit_delete_reauthentication_required"
    )
    GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE = (
        "google_orgunit_delete_reconciliation_not_available"
    )
    LICENSING_SCOPE_NOT_GRANTED = "licensing_scope_not_granted"
    LICENSING_API_NOT_ENABLED = "licensing_api_not_enabled"
    LICENSING_PRODUCT_UNSUPPORTED = "licensing_product_unsupported"
    LICENSE_CHANGE_INPUT_INVALID = "license_change_input_invalid"
    LICENSE_SKU_NOT_WRITABLE = "license_sku_not_writable"
    LICENSE_PRODUCT_NOT_AVAILABLE = "license_product_not_available"
    LICENSE_STATE_INCOMPLETE = "license_state_incomplete"
    LICENSE_ALREADY_ASSIGNED = "license_already_assigned"
    LICENSE_ASSIGNMENT_NOT_FOUND = "license_assignment_not_found"
    LICENSE_SEATS_UNAVAILABLE = "license_seats_unavailable"
    LICENSE_CHANGE_REJECTED = "license_change_rejected"
    LICENSE_TARGET_PROTECTED = "license_target_protected"
    LICENSE_CHANGE_UNRESOLVED = "license_change_unresolved"
    LICENSE_CHANGE_STATE_CHANGED = "license_change_state_changed"
    LICENSE_CHANGE_CONFIRMATION_INVALID = "license_change_confirmation_invalid"
    LICENSE_CHANGE_CONFIRMATION_EXPIRED = "license_change_confirmation_expired"
    LICENSE_CHANGE_CONFIRMATION_USED = "license_change_confirmation_used"
    LICENSE_CHANGE_TYPED_CONFIRMATION_INVALID = "license_change_typed_confirmation_invalid"
    LICENSE_CHANGE_REAUTHENTICATION_FAILED = "license_change_reauthentication_failed"
    LICENSE_CHANGE_REAUTHENTICATION_REQUIRED = "license_change_reauthentication_required"
    LICENSE_CHANGE_RECONCILIATION_NOT_AVAILABLE = "license_change_reconciliation_not_available"
    GROUP_CHANGE_INPUT_INVALID = "group_change_input_invalid"
    GROUP_CHANGE_DOMAIN_INVALID = "group_change_domain_invalid"
    GROUP_CHANGE_ADDRESS_CONFLICT = "group_change_address_conflict"
    GROUP_CHANGE_DELETED_CONFLICT = "group_change_deleted_conflict"
    GROUP_CHANGE_UNCHANGED = "group_change_unchanged"
    GROUP_CHANGE_DESCRIPTION_CLEAR_UNSUPPORTED = "group_change_description_clear_unsupported"
    GROUP_CHANGE_UNRESOLVED = "group_change_unresolved"
    GROUP_CHANGE_STATE_CHANGED = "group_change_state_changed"
    GROUP_CHANGE_CONFIRMATION_INVALID = "group_change_confirmation_invalid"
    GROUP_CHANGE_CONFIRMATION_EXPIRED = "group_change_confirmation_expired"
    GROUP_CHANGE_CONFIRMATION_USED = "group_change_confirmation_used"
    GROUP_CHANGE_TYPED_CONFIRMATION_INVALID = "group_change_typed_confirmation_invalid"
    GROUP_CHANGE_REAUTHENTICATION_FAILED = "group_change_reauthentication_failed"
    GROUP_CHANGE_REAUTHENTICATION_REQUIRED = "group_change_reauthentication_required"
    GROUP_CHANGE_RECONCILIATION_NOT_AVAILABLE = "group_change_reconciliation_not_available"
    GROUP_CHANGE_RESOLUTION_TOO_EARLY = "group_change_resolution_too_early"
    USER_SECURITY_WRITE_INPUT_INVALID = "user_security_write_input_invalid"
    USER_SECURITY_WRITE_ITEM_NOT_FOUND = "user_security_write_item_not_found"
    USER_SECURITY_WRITE_TARGET_PROTECTED = "user_security_write_target_protected"
    USER_SECURITY_WRITE_PRIVILEGE_REQUIRED = "user_security_write_privilege_required"
    USER_SECURITY_WRITE_REJECTED = "user_security_write_rejected"
    USER_SECURITY_WRITE_UNRESOLVED = "user_security_write_unresolved"
    USER_SECURITY_WRITE_IN_PROGRESS = "user_security_write_in_progress"
    USER_SECURITY_WRITE_STATE_CHANGED = "user_security_write_state_changed"
    USER_SECURITY_WRITE_CONFIRMATION_INVALID = "user_security_write_confirmation_invalid"
    USER_SECURITY_WRITE_CONFIRMATION_EXPIRED = "user_security_write_confirmation_expired"
    USER_SECURITY_WRITE_CONFIRMATION_USED = "user_security_write_confirmation_used"
    USER_SECURITY_WRITE_TYPED_CONFIRMATION_INVALID = (
        "user_security_write_typed_confirmation_invalid"
    )
    USER_SECURITY_WRITE_REAUTHENTICATION_FAILED = "user_security_write_reauthentication_failed"
    USER_SECURITY_WRITE_REAUTHENTICATION_REQUIRED = "user_security_write_reauthentication_required"
    USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE = (
        "user_security_write_reconciliation_not_available"
    )
    USER_CHANGE_RESOLUTION_NOT_AVAILABLE = "user_change_resolution_not_available"
    USER_CHANGE_RESOLUTION_IN_PROGRESS = "user_change_resolution_in_progress"
    USER_CHANGE_RESOLUTION_TOO_EARLY = "user_change_resolution_too_early"
    USER_CHANGE_RESOLUTION_CONNECTION_CHANGED = "user_change_resolution_connection_changed"
    USER_CHANGE_RESOLUTION_PRIVILEGE_REQUIRED = "user_change_resolution_privilege_required"
    GROUP_DELETE_REFUSED = "group_delete_refused"
    GROUP_DELETE_EVIDENCE_UNAVAILABLE = "group_delete_evidence_unavailable"
    GOOGLE_SUBJECT_NOT_FOUND = "google_subject_not_found"
    GOOGLE_SUBJECT_MISMATCH = "google_subject_mismatch"
    ORGANIZATION_ACCESS_DENIED = "organization_access_denied"
    ORGANIZATION_NOT_FOUND = "organization_not_found"


SAFE_ERROR_MESSAGES = {
    GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN: (
        "Google Workspace operations are disabled during disaster-recovery reconciliation."
    ),
    GoogleWorkspaceErrorCode.CUSTOMER_INACTIVE: (
        "Google Workspace operations are disabled while this customer is inactive."
    ),
    GoogleWorkspaceErrorCode.TENANT_LIFECYCLE_BLOCKED: (
        "Google Workspace operations are not allowed in the tenant's current lifecycle state."
    ),
    GoogleWorkspaceErrorCode.TENANT_IDENTITY_UNVERIFIED: (
        "The connector must verify its immutable Google customer identity before use."
    ),
    GoogleWorkspaceErrorCode.TENANT_IDENTITY_DUPLICATE: (
        "That Google Workspace tenant is already connected to this installation."
    ),
    GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED: (
        "Google Workspace connector metadata is incomplete or not configured."
    ),
    GoogleWorkspaceErrorCode.CREDENTIAL_REFERENCE_MISSING: (
        "A Google Workspace credential reference has not been configured."
    ),
    GoogleWorkspaceErrorCode.CREDENTIALS_NOT_FOUND: (
        "Google Workspace service-account credentials were not found."
    ),
    GoogleWorkspaceErrorCode.INVALID_CREDENTIALS: (
        "Google Workspace service-account credentials are invalid."
    ),
    GoogleWorkspaceErrorCode.INVALID_ADMIN_SUBJECT: (
        "The delegated Google Workspace administrator subject is invalid."
    ),
    GoogleWorkspaceErrorCode.DELEGATION_FAILED: (
        "Google Workspace domain-wide delegation could not be applied."
    ),
    GoogleWorkspaceErrorCode.DELEGATION_REJECTED: (
        "Google rejected the delegated service-account credentials. Verify domain-wide "
        "delegation, the client ID, scope authorization, and delegated administrator."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_AUTHENTICATION_REJECTED: (
        "Google authentication rejected the service-account credentials."
    ),
    GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION: (
        "Google reported that the delegated account lacks the required scope or permission."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_API_UNAVAILABLE: (
        "The Google Admin SDK Directory API is not enabled or accessible for this project."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN: (
        "Google returned 403 Forbidden. Verify domain-wide delegation, the authorized read-only "
        "scope, API access, and the delegated administrator's privileges."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_UNAUTHORIZED: (
        "Google returned 401 Unauthorized for the delegated credentials."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED: (
        "Google rate-limited the Directory request. Try again later."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE: (
        "The Google service is temporarily unavailable. Try again later."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT: (
        "The Google API request timed out. The operation may still have completed."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_NETWORK_ERROR: (
        "The Google API request could not reach Google. Check network and DNS access."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_API_ERROR: "The Google API operation failed.",
    GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND: (
        "No Google Workspace user was found for that exact address. Group addresses are not "
        "included in user lookup."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH: (
        "Google returned a user that did not match the requested primary email or alias."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH: (
        "Google returned an identity outside the configured Google Workspace tenant."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_PAGE_TOKEN_INVALID: (
        "The Google Directory page token is invalid or expired. Restart from the first page."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_OPERATION_BUDGET_EXCEEDED: (
        "The Google Directory result exceeded the safe verification budget. Request a smaller page."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_CONFLICT: (
        "Google rejected the change because the account state changed. Refresh and try again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_DOMAIN_NOT_FOUND: (
        "No Google Workspace domain was found for that exact name."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_DOMAIN_ALIAS_NOT_FOUND: (
        "No Google Workspace domain alias was found for that exact name."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_DOMAIN_NAME_INVALID: (
        "Enter a valid fully qualified domain name."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ADMIN_ROLE_NOT_FOUND: (
        "Google could not find that administrator role in the configured customer."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ROLE_ASSIGNMENT_NOT_FOUND: (
        "Google could not find that direct role assignment in the configured customer."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID: (
        "The Google resource identifier is invalid. Refresh the inventory and try again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED: (
        "Administrator accounts are protected and cannot be suspended or reactivated here."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_SELF_PROTECTED: (
        "You cannot suspend or reactivate your own Google Workspace account."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED: (
        "The configured Google Workspace service identity is protected."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED: (
        "Archived Google Workspace users cannot be changed here."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_DELETED: (
        "Deleted Google Workspace users cannot be changed here."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED: (
        "Google Workspace guest accounts cannot be moved between organizational units."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_STATUS_UNKNOWN: (
        "Google did not provide a trustworthy guest-account classification, so this move is "
        "blocked."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALREADY_SUSPENDED: (
        "This Google Workspace user is already suspended."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALREADY_ACTIVE: (
        "This Google Workspace user is already active."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_SUSPENSION_REASON_UNSUPPORTED: (
        "This suspension was not verified as administrator-controlled and cannot be reversed here."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_STATE_CHANGED: (
        "The Google Workspace user changed after preview. Refresh and preview the change again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CONFIRMATION_INVALID: (
        "The user status confirmation is invalid. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CONFIRMATION_EXPIRED: (
        "The user status confirmation expired. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CONFIRMATION_USED: (
        "This user status change was already submitted. Refresh the user before continuing."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_RECONCILIATION_NOT_AVAILABLE: (
        "This user status change is not eligible for read-only reconciliation."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_RECONCILIATION_EXPIRED: (
        "The read-only reconciliation window expired. Refresh the user."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_INPUT_INVALID: (
        "Enter valid supported user-creation fields and require a password change at next sign-in."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_PASSWORD_INVALID: (
        "The initial password must contain 8 to 100 printable ASCII characters."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADMIN_REQUIRED: (
        "Google user creation requires the configured delegated subject to be a super "
        "administrator."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_DOMAIN_INVALID: (
        "Select a verified primary or secondary domain from this Workspace tenant."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ORGUNIT_INVALID: (
        "Select an eligible organizational unit from this Workspace tenant."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADDRESS_CONFLICT: (
        "A Google Workspace user or user alias already uses that address."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_DELETED_CONFLICT: (
        "A recently deleted Google Workspace account conflicts with that address."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_STATE_CHANGED: (
        "The tenant, domain, organizational unit, or connector changed after preview. Review again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_INVALID: (
        "The user-creation confirmation is invalid. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_EXPIRED: (
        "The user-creation confirmation expired. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_USED: (
        "This user-creation request was already submitted or is still being resolved."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_RECONCILIATION_NOT_AVAILABLE: (
        "This user-creation request is not eligible for read-only reconciliation."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_RECONCILIATION_EXPIRED: (
        "The read-only user-creation reconciliation window expired."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_INPUT_INVALID: (
        "The new password must contain 8 to 100 printable ASCII characters."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_POLICY_REJECTED: (
        "Google rejected the password under the tenant's password policy."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_PRIVILEGE_REQUIRED: (
        "The delegated administrator's verified role evidence does not authorize this password "
        "operation."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_REAUTHENTICATION_FAILED: (
        "Recent reauthentication failed."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_REAUTHENTICATION_REQUIRED: (
        "A fresh server-verified reauthentication grant is required for this exact operation."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_STATE_UNAVAILABLE: (
        "Google did not provide the current next-login password-change state, so this operation "
        "is blocked."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_UNCHANGED: (
        "The requested next-login password-change setting already matches Google Workspace."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_STATE_CHANGED: (
        "The user or password-change state changed after preview. Reauthenticate and review again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_INVALID: (
        "The password-operation confirmation is invalid. Reauthenticate and preview again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_EXPIRED: (
        "The password-operation confirmation expired. Reauthenticate and preview again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_USED: (
        "This password operation was already submitted or remains unresolved."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_TYPED_CONFIRMATION_INVALID: (
        "Type the exact target-account confirmation shown in the preview."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_RECONCILIATION_NOT_AVAILABLE: (
        "This password operation is not eligible for the requested read-only resolution."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_INPUT_INVALID: (
        "The user-deletion request is missing a required acknowledgement or uses an "
        "unsupported reason."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_PRIVILEGE_REQUIRED: (
        "The delegated administrator's verified role evidence does not authorize user deletion."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_REAUTHENTICATION_FAILED: (
        "Recent reauthentication failed."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_REAUTHENTICATION_REQUIRED: (
        "A fresh server-verified reauthentication grant is required for this exact deletion."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_STATE_CHANGED: (
        "The user, tenant connection or session changed after preview. Reauthenticate and "
        "review again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_INVALID: (
        "The user-deletion confirmation is invalid. Reauthenticate and preview again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_EXPIRED: (
        "The user-deletion confirmation expired. Reauthenticate and preview again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_USED: (
        "This user deletion was already submitted or another change for this user is unresolved."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_TYPED_CONFIRMATION_INVALID: (
        "Type the exact deletion confirmation shown in the preview."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_RECONCILIATION_NOT_AVAILABLE: (
        "This user deletion is not eligible for the requested read-only reconciliation."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_INPUT_INVALID: (
        "The user-restore request is missing a required acknowledgement, target organizational "
        "unit or supported reason."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_SUPER_ADMIN_REQUIRED: (
        "Only a verified Google super administrator can restore a deleted user. The delegated "
        "administrator of this connection is not verified as a super administrator."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_PLATFORM_ADMIN_REQUIRED: (
        "Restoring a deleted user requires the WGASuite platform administrator role."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_REAUTHENTICATION_FAILED: (
        "Recent reauthentication failed."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_REAUTHENTICATION_REQUIRED: (
        "A fresh server-verified reauthentication grant is required for this exact restore."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_NOT_DELETED: (
        "This immutable user ID is not listed in Google's deleted-user inventory."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_TARGET_PROTECTED: (
        "This deleted account is protected and cannot be restored through WGASuite."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_WINDOW_EXPIRED: (
        "This account is outside WGASuite's estimated restore window or its deletion time is "
        "unknown. WGASuite does not attempt the restore."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT: (
        "The account's last primary address is in use or claimed by another pending change."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_STATE_CHANGED: (
        "The deleted user, target organizational unit, tenant connection or session changed "
        "after preview. Reauthenticate and review again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_INVALID: (
        "The user-restore confirmation is invalid. Reauthenticate and preview again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_EXPIRED: (
        "The user-restore confirmation expired. Reauthenticate and preview again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_USED: (
        "This user restore was already submitted or another change for this user is unresolved."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_TYPED_CONFIRMATION_INVALID: (
        "Type the exact restore confirmation shown in the preview."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_RECONCILIATION_NOT_AVAILABLE: (
        "This user restore is not eligible for the requested read-only reconciliation."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_DELETE_UNRESOLVED: (
        "A WGASuite deletion of this account is still pending, executing or has an unknown "
        "outcome. Finish or reconcile that deletion before restoring the account."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_DELETED_USER_LOOKUP_INCOMPLETE: (
        "Google's deleted-user inventory is larger than WGASuite's bounded lookup can page "
        "through, so the account could not be resolved safely. No change was made."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_MUTATION_RESOLUTION_NOT_AVAILABLE: (
        "No unresolved delete, restore or password confirmation with this correlation ID exists "
        "for this tenant, or it is still inside its execution lease."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_MUTATION_RESOLUTION_PLATFORM_ADMIN_REQUIRED: (
        "Only a WGASuite platform administrator can resolve another administrator's unresolved "
        "user change."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_INPUT_INVALID: (
        "The requested user profile change contains an unsupported or invalid value."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_UNCHANGED: (
        "The requested user profile values already match Google Workspace."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_AMBIGUOUS_PROFILE: (
        "Google returned profile records that cannot be changed without risking unrelated data."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_STATE_CHANGED: (
        "The Google Workspace user changed after preview. Refresh and preview again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_INVALID: (
        "The user-update confirmation is invalid. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_EXPIRED: (
        "The user-update confirmation expired. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_USED: (
        "This user update was already submitted or is still being resolved."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_RECONCILIATION_NOT_AVAILABLE: (
        "This user update is not eligible for read-only reconciliation."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_RENAME_DOMAIN_INVALID: (
        "Choose a verified primary or secondary domain from this Workspace tenant."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_RENAME_ADDRESS_CONFLICT: (
        "A user, alias, or recently deleted account already uses that address."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_RENAME_TYPED_CONFIRMATION_INVALID: (
        "Type the exact new primary email address to confirm the rename."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_INPUT_INVALID: (
        "Enter one valid user alias email address."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_DOMAIN_INVALID: (
        "Choose a verified primary or secondary domain from this Workspace tenant."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_QUOTA_EXCEEDED: (
        "This account has reached Google's user-alias limit."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_ALREADY_EXISTS: (
        "That editable or non-editable address is already associated with this account."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_NOT_FOUND: (
        "That editable alias is no longer assigned to this account."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_NON_EDITABLE: (
        "That address is primary or non-editable and cannot be removed here."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_ADDRESS_CONFLICT: (
        "A user, user alias, or another Directory resource already uses that address."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_DELETED_CONFLICT: (
        "A recently deleted user still reserves that address."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_STATE_CHANGED: (
        "The user or alias inventory changed after preview. Refresh and review again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_INVALID: (
        "The alias confirmation is invalid. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_EXPIRED: (
        "The alias confirmation expired. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_USED: (
        "This alias change was already submitted or is still being resolved."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_TYPED_CONFIRMATION_INVALID: (
        "Type the exact alias address to confirm this change."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_RECONCILIATION_NOT_AVAILABLE: (
        "This alias change is not eligible for read-only reconciliation."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_INPUT_INVALID: (
        "Enter one valid group alias email address."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_DOMAIN_INVALID: (
        "Choose a verified primary or secondary domain from this Workspace tenant."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_QUOTA_EXCEEDED: (
        "This group has reached Google's group-alias limit."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ALREADY_EXISTS: (
        "That address is already the primary address or an alias of this group."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_NOT_FOUND: (
        "That editable alias is no longer assigned to this group."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_NON_EDITABLE: (
        "That address is primary or non-editable and cannot be removed here."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ADDRESS_CONFLICT: (
        "A user, group, alias or pending Workspace change already uses that address."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_DELETED_CONFLICT: (
        "A recently deleted user still reserves that address."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED: (
        "The group, its aliases or the connection changed after preview. Refresh and review again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_INVALID: (
        "The group alias confirmation is invalid. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_EXPIRED: (
        "The group alias confirmation expired. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_USED: (
        "This group alias change was already submitted or is still being resolved."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_TYPED_CONFIRMATION_INVALID: (
        "Type the exact alias address to confirm this change."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_NOT_AVAILABLE: (
        "This group alias change is not eligible for read-only reconciliation."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_EXPIRED: (
        "The read-only reconciliation window expired. A customer administrator can resolve the "
        "unknown outcome by its correlation id after a fresh read-only check."
    ),
    GoogleWorkspaceErrorCode.GMAIL_API_UNAVAILABLE: (
        "The Gmail API is not enabled or accessible for this Google Cloud project."
    ),
    GoogleWorkspaceErrorCode.GMAIL_SCOPE_MISSING: (
        "Google denied the Gmail delegation request. Verify the required domain-wide "
        "delegation scope."
    ),
    GoogleWorkspaceErrorCode.GMAIL_MAILBOX_NOT_CONFIGURED: (
        "The selected mailbox owner does not have an active Gmail mailbox."
    ),
    GoogleWorkspaceErrorCode.GMAIL_USER_INELIGIBLE: (
        "The selected account is suspended, archived, or otherwise ineligible for delegation."
    ),
    GoogleWorkspaceErrorCode.GMAIL_SELF_DELEGATION: (
        "A mailbox owner cannot be added as their own delegate."
    ),
    GoogleWorkspaceErrorCode.GMAIL_DELEGATE_ALREADY_EXISTS: (
        "That account already has delegated access to this mailbox."
    ),
    GoogleWorkspaceErrorCode.GMAIL_DELEGATE_NOT_FOUND: (
        "That account is not currently a delegate of this mailbox."
    ),
    GoogleWorkspaceErrorCode.GMAIL_CONFIRMATION_INVALID: (
        "The delegate change confirmation is invalid. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GMAIL_CONFIRMATION_EXPIRED: (
        "The delegate change confirmation expired. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GMAIL_CONFIRMATION_USED: (
        "This delegate change was already submitted. Refresh the delegate list before continuing."
    ),
    GoogleWorkspaceErrorCode.GMAIL_RECONCILIATION_NOT_AVAILABLE: (
        "This delegate change is not eligible for read-only reconciliation."
    ),
    GoogleWorkspaceErrorCode.GMAIL_RECONCILIATION_EXPIRED: (
        "The read-only reconciliation window expired. Refresh the delegate list."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND: (
        "No Google Workspace group was found in the configured customer."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_LOOKUP_MISMATCH: (
        "Google returned a group that did not match the requested primary email or alias."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND: (
        "Google could not find that organizational unit in the configured customer."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_LOOKUP_MISMATCH: (
        "Google returned an organizational unit that did not match the requested identifier."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_HIERARCHY_INVALID: (
        "Google returned an organizational-unit hierarchy that could not be represented safely."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_UNCHANGED: (
        "The selected user is already in that organizational unit."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_GUEST_PROTECTED: (
        "Google's Workspace Guests organizational unit is reserved for guest accounts and "
        "cannot be selected for an internal-user move."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_STATE_CHANGED: (
        "The user or destination organizational unit changed after preview. Refresh and "
        "review again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CONFIRMATION_INVALID: (
        "The organizational-unit move confirmation is invalid. Preview the move again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CONFIRMATION_EXPIRED: (
        "The organizational-unit move confirmation expired. Preview the move again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CONFIRMATION_USED: (
        "This organizational-unit move was already submitted. Refresh the user before continuing."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_RECONCILIATION_NOT_AVAILABLE: (
        "This organizational-unit move is not eligible for read-only reconciliation."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_RECONCILIATION_EXPIRED: (
        "The read-only reconciliation window expired. Refresh the user."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NAME_INVALID: (
        "Enter a valid organizational-unit name without slashes or control characters."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_INVALID: (
        "The organizational-unit description is invalid or too long."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_ALREADY_EXISTS: (
        "An organizational unit with that name already exists under the selected parent."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PARENT_PROTECTED: (
        "New organizational units cannot be created below this protected system unit."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_STATE_CHANGED: (
        "The parent organizational unit or requested path changed after preview. "
        "Refresh and review again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_CONFIRMATION_INVALID: (
        "The organizational-unit creation confirmation is invalid. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_CONFIRMATION_EXPIRED: (
        "The organizational-unit creation confirmation expired. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_CONFIRMATION_USED: (
        "This organizational-unit creation was already submitted. Refresh the hierarchy."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_RECONCILIATION_NOT_AVAILABLE: (
        "This organizational-unit creation is not eligible for read-only reconciliation."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_RECONCILIATION_EXPIRED: (
        "The read-only reconciliation window expired. Refresh the hierarchy."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_UNCHANGED: (
        "The proposed description is unchanged. Enter a different description."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_CLEAR_UNSUPPORTED: (
        "Clearing an organizational-unit description is not supported: Google does not apply "
        "an empty description through the Directory API. Enter a new description instead."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PRIVILEGE_REQUIRED: (
        "The delegated administrator's verified role evidence does not authorize this "
        "organizational-unit operation."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_TARGET_PROTECTED: (
        "The root and Workspace Guests organizational units cannot be edited."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_STATE_CHANGED: (
        "The organizational unit changed after preview. Refresh and review again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_CONFIRMATION_INVALID: (
        "The description-update confirmation is invalid. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_CONFIRMATION_EXPIRED: (
        "The description-update confirmation expired. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_CONFIRMATION_USED: (
        "This description update was already submitted. Refresh the hierarchy."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_RECONCILIATION_NOT_AVAILABLE: (
        "This description update is not eligible for read-only reconciliation."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_RECONCILIATION_EXPIRED: (
        "The read-only reconciliation window expired. Refresh the hierarchy."
    ),
    GoogleWorkspaceErrorCode.GROUP_MEMBER_ALREADY_EXISTS: (
        "That user is already a direct member of this group."
    ),
    GoogleWorkspaceErrorCode.GROUP_MEMBER_NOT_FOUND: (
        "That user is not a direct member of this group."
    ),
    GoogleWorkspaceErrorCode.GROUP_MEMBER_UNSUPPORTED: (
        "Only direct, internal Google Workspace users can be changed in this release."
    ),
    GoogleWorkspaceErrorCode.GROUP_OWNER_PROTECTED: (
        "Owner memberships are protected. Assign and verify another owner in Google Admin first."
    ),
    GoogleWorkspaceErrorCode.GROUP_MEMBERSHIP_UNSUPPORTED: (
        "Google does not allow this group's membership to be changed through the Directory API."
    ),
    GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_INVALID: (
        "The group membership confirmation is invalid. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_EXPIRED: (
        "The group membership confirmation expired. Preview the operation again."
    ),
    GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED: (
        "This group membership change was already submitted. Refresh members before continuing."
    ),
    GoogleWorkspaceErrorCode.GROUP_RECONCILIATION_NOT_AVAILABLE: (
        "This group membership change is not eligible for read-only reconciliation."
    ),
    GoogleWorkspaceErrorCode.GROUP_RECONCILIATION_EXPIRED: (
        "The read-only reconciliation window expired. Refresh group members."
    ),
    GoogleWorkspaceErrorCode.GROUP_ROLE_UNCHANGED: (
        "The member already has the requested role. No change is needed."
    ),
    GoogleWorkspaceErrorCode.GROUP_ROLE_INPUT_INVALID: (
        "Choose MEMBER, MANAGER or OWNER as the requested group role."
    ),
    GoogleWorkspaceErrorCode.GROUP_ROLE_STATE_CHANGED: (
        "The group, member, role or connection changed after preview. No change was sent; "
        "refresh members and preview again."
    ),
    GoogleWorkspaceErrorCode.GROUP_ROLE_LAST_OWNER_PROTECTED: (
        "The last direct owner of a group cannot be demoted. Assign another owner first."
    ),
    GoogleWorkspaceErrorCode.GROUP_ROLE_MEMBER_PROTECTED: (
        "This member is protected from role changes in WGASuite: your own account, the "
        "delegated administrator and the service identity must be managed in Google Admin."
    ),
    GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_REQUIRED: (
        "Granting or revoking group ownership requires recent reauthentication."
    ),
    GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_FAILED: (
        "Reauthentication failed. Enter your WGASuite password again."
    ),
    GoogleWorkspaceErrorCode.GROUP_ROLE_TYPED_CONFIRMATION_INVALID: (
        "The typed confirmation does not match the member's primary email address."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_SUBJECT_NOT_FOUND: (
        "Google could not find the configured delegated administrator account."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_SUBJECT_MISMATCH: (
        "Google returned a different primary account for the delegated administrator subject."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_TARGET_PROTECTED: (
        "The root organizational unit and the Workspace Guests organizational unit (and its "
        "descendants) cannot be deleted in WGASuite."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_NOT_EMPTY: (
        "The organizational unit is not empty. Move its users, ChromeOS devices and child "
        "organizational units and remove OU-scoped admin role assignments first; nothing was "
        "deleted."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_EMPTINESS_UNPROVEN: (
        "WGASuite could not prove that the organizational unit is empty, so it cannot be "
        "deleted. Resolve every check marked not verifiable (for example authorize "
        "https://www.googleapis.com/auth/admin.directory.device.chromeos.readonly for this "
        "connector's Domain-Wide Delegation client) and check again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PRIVILEGE_REQUIRED: (
        "Deleting an organizational unit requires the delegated administrator to hold a "
        "customer-wide super administrator role, so that every user and device in the "
        "organizational unit is visible to the emptiness checks."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REJECTED: (
        "Google refused to delete the organizational unit, for example because it still has "
        "dependencies WGASuite cannot see (such as enrolled Chrome browsers or shared drives). "
        "Nothing was retried; review the organizational unit in the Admin console."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_IN_PROGRESS: (
        "Another organizational-unit change that involves this organizational unit is pending "
        "or unresolved. Finish or let it expire before deleting."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PENDING: (
        "A delete of this organizational unit is pending or has an unresolved outcome. Nothing "
        "was sent to Google. Finish, reconcile or let the delete expire before adding users or "
        "units to it or changing it."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_UNRESOLVED: (
        "An earlier delete of this organizational unit has an unresolved outcome. Reconcile or "
        "resolve it before a new delete."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_STATE_CHANGED: (
        "The organizational unit, its emptiness evidence, the tenant connection or the session "
        "changed after the preview. Nothing was sent to Google; review the delete again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_INVALID: (
        "The organizational-unit delete confirmation is invalid."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_EXPIRED: (
        "The organizational-unit delete confirmation expired. Review the delete again."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_USED: (
        "The organizational-unit delete confirmation was already used."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_TYPED_CONFIRMATION_INVALID: (
        "The typed confirmation does not match the required text."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REAUTHENTICATION_FAILED: (
        "WGASuite password reauthentication failed."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REAUTHENTICATION_REQUIRED: (
        "Recent WGASuite reauthentication for deleting this exact organizational unit is "
        "required."
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE: (
        "No unresolved organizational-unit delete is available for reconciliation."
    ),
    GoogleWorkspaceErrorCode.LICENSING_SCOPE_NOT_GRANTED: (
        "Google rejected the licensing request. Authorize "
        "https://www.googleapis.com/auth/apps.licensing for this connector's Domain-Wide "
        "Delegation client and verify the delegated administrator can read licenses."
    ),
    GoogleWorkspaceErrorCode.LICENSING_API_NOT_ENABLED: (
        "The Enterprise License Manager API is not enabled for the service account's Google "
        "Cloud project."
    ),
    GoogleWorkspaceErrorCode.LICENSING_PRODUCT_UNSUPPORTED: (
        "The requested license product is not in WGASuite's reviewed catalogue."
    ),
    GoogleWorkspaceErrorCode.LICENSE_CHANGE_INPUT_INVALID: (
        "The license change request is invalid. Select one reviewed product and SKU and "
        "acknowledge the impact."
    ),
    GoogleWorkspaceErrorCode.LICENSE_SKU_NOT_WRITABLE: (
        "This product or SKU is not reviewed for license changes in WGASuite."
    ),
    GoogleWorkspaceErrorCode.LICENSE_PRODUCT_NOT_AVAILABLE: (
        "This license product is not available to the tenant or could not be read."
    ),
    GoogleWorkspaceErrorCode.LICENSE_STATE_INCOMPLETE: (
        "The user's current licenses for this product could not be read completely. Nothing was "
        "changed; try again."
    ),
    GoogleWorkspaceErrorCode.LICENSE_ALREADY_ASSIGNED: (
        "The user already holds a license for this product. Use a license change instead of a new "
        "assignment."
    ),
    GoogleWorkspaceErrorCode.LICENSE_ASSIGNMENT_NOT_FOUND: (
        "The user does not hold the selected license."
    ),
    GoogleWorkspaceErrorCode.LICENSE_SEATS_UNAVAILABLE: (
        "Google reported that no license of this SKU is available. Buy or free a license in the "
        "Admin console, then review the assignment again."
    ),
    GoogleWorkspaceErrorCode.LICENSE_CHANGE_REJECTED: (
        "Google rejected the license change. Nothing was retried; review the subscription and the "
        "user's licenses."
    ),
    GoogleWorkspaceErrorCode.LICENSE_TARGET_PROTECTED: (
        "This account is protected from license removal or change in WGASuite."
    ),
    GoogleWorkspaceErrorCode.LICENSE_CHANGE_UNRESOLVED: (
        "An earlier license change for this user has an unresolved outcome. Reconcile or resolve "
        "it before a new change."
    ),
    GoogleWorkspaceErrorCode.LICENSE_CHANGE_STATE_CHANGED: (
        "The user, licenses, tenant connection or session changed after the preview. Nothing was "
        "sent to Google; review the change again."
    ),
    GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_INVALID: (
        "The license change confirmation is invalid."
    ),
    GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_EXPIRED: (
        "The license change confirmation expired. Review the change again."
    ),
    GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_USED: (
        "The license change confirmation was already used or another change is in progress."
    ),
    GoogleWorkspaceErrorCode.LICENSE_CHANGE_TYPED_CONFIRMATION_INVALID: (
        "The typed confirmation does not match the required text."
    ),
    GoogleWorkspaceErrorCode.LICENSE_CHANGE_REAUTHENTICATION_FAILED: (
        "WGASuite password reauthentication failed."
    ),
    GoogleWorkspaceErrorCode.LICENSE_CHANGE_REAUTHENTICATION_REQUIRED: (
        "Recent WGASuite reauthentication for this exact license change is required."
    ),
    GoogleWorkspaceErrorCode.LICENSE_CHANGE_RECONCILIATION_NOT_AVAILABLE: (
        "No unresolved license change is available for reconciliation."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_INPUT_INVALID: (
        "Enter a valid group address, a name of at most 73 characters and a description of at "
        "most 4,096 characters without control characters."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_DOMAIN_INVALID: (
        "Choose a verified primary or secondary domain of this Workspace tenant."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_ADDRESS_CONFLICT: (
        "A user, group, alias or pending Workspace change already uses that address."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_DELETED_CONFLICT: (
        "A recently deleted user still reserves that address."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_UNCHANGED: (
        "The requested name and description match the group's current values."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_DESCRIPTION_CLEAR_UNSUPPORTED: (
        "Clearing a group description is not supported here. Enter a new description or change "
        "it in Google Admin."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_UNRESOLVED: (
        "An earlier change for this group or address has an unresolved outcome. Reconcile or "
        "resolve it first."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED: (
        "The group, its address, the tenant connection or the session changed after the "
        "preview. Nothing was sent to Google; review the change again."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_INVALID: (
        "The group change confirmation is invalid. Preview the change again."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_EXPIRED: (
        "The group change confirmation expired. Preview the change again."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_USED: (
        "This group change was already submitted or another change is in progress."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_TYPED_CONFIRMATION_INVALID: (
        "The typed confirmation does not match the required text."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_FAILED: (
        "WGASuite password reauthentication failed."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_REQUIRED: (
        "Recent WGASuite reauthentication for this exact group change is required."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_RECONCILIATION_NOT_AVAILABLE: (
        "No unresolved group change is available for reconciliation."
    ),
    GoogleWorkspaceErrorCode.GROUP_CHANGE_RESOLUTION_TOO_EARLY: (
        "Google can take several minutes to show a new group or to stop showing a deleted one. "
        "Wait at least 10 minutes after the change was submitted before closing it as not "
        "applied, then try again."
    ),
    GoogleWorkspaceErrorCode.GROUP_DELETE_REFUSED: (
        "WGASuite refuses to delete this group: it or a group it belongs to holds administrator "
        "role assignments, it is too large to verify, it is a special group, or another group "
        "change is in progress. Review the checks."
    ),
    GoogleWorkspaceErrorCode.GROUP_DELETE_EVIDENCE_UNAVAILABLE: (
        "WGASuite could not verify every deletion check for this group (members, administrator "
        "roles or parent groups). Nothing was sent to Google; try again later."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_INPUT_INVALID: (
        "The connected app or app password identifier is invalid."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_ITEM_NOT_FOUND: (
        "Google no longer returns this connected app or app password for the user. Nothing "
        "was sent to Google; refresh the security panel."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_TARGET_PROTECTED: (
        "This user holds an administrator role. Revoking connected apps or deleting app "
        "passwords of an administrator account requires the WGASuite platform administrator "
        "role."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_PRIVILEGE_REQUIRED: (
        "Revoking connected apps or deleting app passwords requires the delegated "
        "administrator to hold a customer-wide super administrator role."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REJECTED: (
        "Google refused the request. Nothing was retried; review the user's security settings "
        "in the Admin console."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_UNRESOLVED: (
        "An earlier change to this connected app or app password has an unresolved outcome. "
        "Reconcile or resolve it first."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_IN_PROGRESS: (
        "Another administrator's preview or another change for this user is in progress. "
        "Try again after it has finished or expired."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_STATE_CHANGED: (
        "The user, the connected app or app password, the tenant connection or the session "
        "changed after the preview. Nothing was sent to Google; review the change again."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_INVALID: (
        "The user security confirmation is invalid."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_EXPIRED: (
        "The user security confirmation expired. Review the change again."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_USED: (
        "The user security confirmation was already used."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_TYPED_CONFIRMATION_INVALID: (
        "The typed confirmation does not match the required text."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REAUTHENTICATION_FAILED: (
        "WGASuite password reauthentication failed."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REAUTHENTICATION_REQUIRED: (
        "Recent WGASuite reauthentication for this exact user and change is required."
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE: (
        "No unresolved user security change is available for reconciliation."
    ),
    GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_NOT_AVAILABLE: (
        "No unresolved status, Organizational Unit, profile, rename or alias change with this "
        "correlation ID exists for this organization. It may already be closed. Delete, restore "
        "and password changes are resolved by a platform administrator."
    ),
    GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_IN_PROGRESS: (
        "The original request may still be running. Try again 10 minutes after it was started."
    ),
    GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_TOO_EARLY: (
        "Google does not show the requested state yet and may still apply the request. Nothing "
        "was closed. Try again 10 minutes after the change was submitted."
    ),
    GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_CONNECTION_CHANGED: (
        "This change was made through a different customer or Google Workspace connection than "
        "the organization uses now, so an observation proves nothing. Nothing was closed."
    ),
    GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_PRIVILEGE_REQUIRED: (
        "Google did not return this user, but the delegated administrator has no verified "
        "customer-wide privilege to read users, so the user may still exist. Nothing was closed."
    ),
    GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED: (
        "The current actor cannot operate this organization's connector."
    ),
    GoogleWorkspaceErrorCode.ORGANIZATION_NOT_FOUND: "Organization not found.",
}


class GoogleWorkspaceError(Exception):
    """A typed, secret-safe connector failure suitable for service boundaries."""

    def __init__(
        self,
        code: GoogleWorkspaceErrorCode,
        *,
        retryable: bool = False,
        google_reason: str | None = None,
    ) -> None:
        self.code = code
        self.retryable = retryable
        self.google_reason = google_reason if google_reason in SAFE_GOOGLE_ERROR_REASONS else None
        super().__init__(SAFE_ERROR_MESSAGES[code])


def map_google_api_error(error: Exception) -> GoogleWorkspaceError:
    """Map supported Google client failures without exposing upstream response content."""

    if isinstance(error, GoogleWorkspaceError):
        return error

    if _contains_timeout(error):
        return GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, retryable=True)
    if isinstance(error, RefreshError):
        error_name = _refresh_error_name(error)
        code = (
            GoogleWorkspaceErrorCode.DELEGATION_REJECTED
            if error_name in {"invalid_grant", "unauthorized_client"}
            else GoogleWorkspaceErrorCode.GOOGLE_AUTHENTICATION_REJECTED
        )
        return GoogleWorkspaceError(code)
    if isinstance(
        error,
        (
            ConnectionError,
            httplib2.HttpLib2Error,
            OSError,
            ssl.SSLError,
            TransportError,
        ),
    ):
        return GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_NETWORK_ERROR, retryable=True)
    if not isinstance(error, HttpError):
        return GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)

    status_code = error.resp.status
    reasons: set[str] = set()
    try:
        response_content = json.loads(error.content.decode("utf-8"))
        response_errors = response_content.get("error", {}).get("errors", [])
        reasons = {
            item.get("reason")
            for item in response_errors
            if isinstance(item, dict) and isinstance(item.get("reason"), str)
        }
    except (AttributeError, json.JSONDecodeError, UnicodeError):
        pass

    safe_reasons = reasons & SAFE_GOOGLE_ERROR_REASONS
    google_reason = min(safe_reasons) if safe_reasons else None

    if status_code == 401:
        code = GoogleWorkspaceErrorCode.GOOGLE_UNAUTHORIZED
    elif status_code == 404:
        code = GoogleWorkspaceErrorCode.GOOGLE_SUBJECT_NOT_FOUND
    elif status_code == 403 and "accessNotConfigured" in reasons:
        code = GoogleWorkspaceErrorCode.GOOGLE_API_UNAVAILABLE
    elif status_code == 403 and "insufficientPermissions" in reasons:
        code = GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION
    elif status_code == 403 and reasons & RATE_LIMIT_REASONS:
        code = GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED
    elif status_code == 403:
        code = GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN
    elif status_code == 429:
        code = GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED
    elif status_code in {500, 502, 503, 504}:
        code = GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE
    elif status_code == 409:
        code = GoogleWorkspaceErrorCode.GOOGLE_CONFLICT
    else:
        code = GoogleWorkspaceErrorCode.GOOGLE_API_ERROR

    return GoogleWorkspaceError(
        code,
        retryable=(
            status_code == 429
            or bool(reasons & RATE_LIMIT_REASONS)
            or status_code in {500, 502, 503, 504}
        ),
        google_reason=google_reason,
    )


def _refresh_error_name(error: RefreshError) -> str | None:
    """Extract only the documented OAuth error identifier, never its description."""

    for argument in error.args:
        if isinstance(argument, dict) and isinstance(argument.get("error"), str):
            return argument["error"]
    return None


def _contains_timeout(error: Exception) -> bool:
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        if isinstance(current, TimeoutError):
            return True
        seen.add(id(current))
        nested_exception = next(
            (argument for argument in current.args if isinstance(argument, BaseException)),
            None,
        )
        current = current.__cause__ or current.__context__ or nested_exception
    return False
