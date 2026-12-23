import type {
  Assessment,
  AssessmentCreate,
  AssessmentReport,
  Asset,
  AssetCreate,
  ConnectorConfig,
  ConnectorConfigPayload,
  ConnectorConfigTestResult,
  ConnectorCredentialResult,
  Customer,
  CustomerCreate,
  Finding,
  FindingCreate,
  GmailDelegateChangePreview,
  GmailDelegateList,
  GmailDelegateMutationResult,
  GmailDelegateReconciliationResult,
  GoogleWorkspaceGroup,
  GoogleWorkspaceGroupAliasInventory,
  GoogleWorkspaceGroupAliasMutationResult,
  GoogleWorkspaceGroupAliasPreview,
  GoogleWorkspaceGroupAliasReconciliationResult,
  GoogleWorkspaceGroupChangeReconciliationResult,
  GoogleWorkspaceGroupChangeResult,
  GoogleWorkspaceGroupCreatePreview,
  GoogleWorkspaceGroupCreateValues,
  GoogleWorkspaceGroupDeleteCheck,
  GoogleWorkspaceGroupDeletePreview,
  GoogleWorkspaceGroupDeleteResult,
  GoogleWorkspaceGroupUpdatePreview,
  GoogleWorkspaceGroupUpdateValues,
  GoogleWorkspaceGroupMemberList,
  GoogleWorkspaceGroupSearchResult,
  GoogleWorkspaceDomainInventory,
  GoogleWorkspaceLicenseSummary,
  GoogleWorkspaceUserLicenseInventory,
  GoogleWorkspaceUserSecurity,
  GoogleWorkspaceAdminRoleInventory,
  GoogleWorkspaceAdminRoleDetail,
  GoogleWorkspacePrivilegeCatalog,
  GoogleWorkspaceRoleAssignmentDetail,
  GoogleWorkspaceRoleAssignmentPrincipal,
  GoogleWorkspaceUserRoleAssignmentInventory,
  GoogleWorkspaceDomainDetail,
  GoogleWorkspaceDomainAliasDetail,
  GoogleWorkspaceOrganizationalUnit,
  GoogleWorkspaceOrganizationalUnitHierarchy,
  GoogleWorkspaceOrganizationalUnitOccupancy,
  GoogleWorkspaceOrgUnitDeleteCheck,
  GoogleWorkspaceOrgUnitDeletePreview,
  GoogleWorkspaceOrgUnitDeleteReconciliationResult,
  GoogleWorkspaceOrgUnitDeleteResult,
  GoogleWorkspaceCheck,
  GoogleWorkspaceUser,
  GoogleWorkspaceUserStatusMutationResult,
  GoogleWorkspaceUserStatusOperation,
  GoogleWorkspaceUserStatusPreview,
  GoogleWorkspaceUserStatusReconciliationResult,
  GoogleWorkspaceUserOrgUnitMovePreview,
  GoogleWorkspaceUserOrgUnitMoveResult,
  GoogleWorkspaceUserOrgUnitMoveReconciliationResult,
  GoogleWorkspaceOrganizationalUnitCreatePreview,
  GoogleWorkspaceOrganizationalUnitCreateResult,
  GoogleWorkspaceOrganizationalUnitCreateReconciliationResult,
  GoogleWorkspaceOrganizationalUnitDescriptionPreview,
  GoogleWorkspaceOrganizationalUnitDescriptionResult,
  GoogleWorkspaceOrganizationalUnitDescriptionReconciliationResult,
  GoogleWorkspaceUserGroupMembershipResult,
  GoogleWorkspaceUserDirectoryRequest,
  GoogleWorkspaceUserDirectoryResult,
  GoogleWorkspaceUserCreationPreview,
  GoogleWorkspaceUserCreationPreviewRequest,
  GoogleWorkspaceUserCreationReconciliationResult,
  GoogleWorkspaceUserCreationResult,
  GoogleWorkspaceDeletedUserInventory,
  GoogleWorkspaceUserDeletePreview,
  GoogleWorkspaceUserDeleteReason,
  GoogleWorkspaceUserDeleteReconciliationResult,
  GoogleWorkspaceUserDeleteResult,
  GoogleWorkspaceUserUndeletePreview,
  GoogleWorkspaceUserUndeleteReason,
  GoogleWorkspaceUserUndeleteReconciliationResult,
  GoogleWorkspaceUserUndeleteResult,
  GoogleWorkspaceUserUnresolvedChangeResolution,
  GoogleWorkspaceUserLifecycleReauthentication,
  GoogleWorkspaceUserPasswordMutationResult,
  GoogleWorkspaceUserPasswordOperation,
  GoogleWorkspaceUserPasswordPreview,
  GoogleWorkspaceUserPasswordReason,
  GoogleWorkspaceUserPasswordReauthentication,
  GoogleWorkspaceUserPasswordReconciliationResult,
  GoogleWorkspaceUserPasswordUnknownResolutionResult,
  GoogleWorkspaceUserProfileChanges,
  GoogleWorkspaceUserProfileUpdatePreview,
  GoogleWorkspaceUserProfileUpdateResult,
  GoogleWorkspaceUserRenamePreview,
  GoogleWorkspaceUserRenameResult,
  GoogleWorkspaceUserUpdateReconciliationResult,
  GoogleWorkspaceUserAliasInventory,
  GoogleWorkspaceUserAliasMutationResult,
  GoogleWorkspaceUserAliasPreview,
  GoogleWorkspaceUserAliasReconciliationResult,
  GroupMemberAssignableRole,
  GroupMemberRoleMutationResult,
  GroupMemberRolePreview,
  GroupMemberRoleReauthentication,
  GroupMemberRoleReconciliationResult,
  GroupMembershipMutationResult,
  GroupMembershipPreview,
  GroupMembershipReconciliationResult,
  LoginRequest,
  PlatformAdminOverview,
  ScanRun,
  TokenResponse,
  Organization,
  OrganizationCreate,
  User,
  WorkspaceOnboardingActivation,
  WorkspaceOnboardingDraft,
  WorkspaceOnboardingManifest,
  WorkspaceTenant,
  WorkspaceTenantCapabilityEvidence,
  WorkspaceTenantLifecycleOperation,
  WorkspaceConnectionCandidate,
  WorkspaceTenantRemovalApproval,
  WorkspaceTenantRemovalPlan,
  WorkspaceTenantRemovalReceipt,
  WorkspaceTenantRemovalVariant,
  GoogleWorkspaceUserSecurityOperation,
  GoogleWorkspaceUserSecurityWritePreview,
  GoogleWorkspaceUserSecurityWriteReconciliationResult,
  GoogleWorkspaceUserChangeResolutionResult,
  GoogleWorkspaceUserSecurityWriteResult
} from "../types";
import type {
  GoogleWorkspaceLicenseChangeIntent,
  GoogleWorkspaceLicenseChangePreview,
  GoogleWorkspaceLicenseChangeReconciliationResult,
  GoogleWorkspaceLicenseChangeResult,
  GoogleWorkspaceLicenseWritableCatalogue
} from "../types";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";
const AUTH_TOKEN_STORAGE_KEY = "wgasuite.authToken";
const LEGACY_AUTH_TOKEN_STORAGE_KEY = "admindeck.authToken:v1";

export class ApiError extends Error {
  status: number;
  code: string | null;
  correlationId: string | null;
  reconciliationAvailable: boolean;
  /** The structured error detail, when the API returned one (for example OU delete evidence). */
  detail: unknown;

  constructor(
    message: string,
    status: number,
    code: string | null = null,
    options: {
      correlationId?: string | null;
      reconciliationAvailable?: boolean;
      detail?: unknown;
    } = {}
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.correlationId = options.correlationId ?? null;
    this.reconciliationAvailable = options.reconciliationAvailable ?? false;
    this.detail = options.detail ?? null;
  }
}

export function getStoredAuthToken(): string | null {
  try {
    const token = window.localStorage.getItem(AUTH_TOKEN_STORAGE_KEY);
    if (token) {
      return token;
    }

    const legacyToken = window.localStorage.getItem(LEGACY_AUTH_TOKEN_STORAGE_KEY);
    if (!legacyToken) {
      return null;
    }

    window.localStorage.setItem(AUTH_TOKEN_STORAGE_KEY, legacyToken);
    window.localStorage.removeItem(LEGACY_AUTH_TOKEN_STORAGE_KEY);
    return legacyToken;
  } catch {
    return null;
  }
}

export function setStoredAuthToken(token: string): void {
  try {
    window.localStorage.setItem(AUTH_TOKEN_STORAGE_KEY, token);
    window.localStorage.removeItem(LEGACY_AUTH_TOKEN_STORAGE_KEY);
  } catch {
    // Storage can be unavailable in private browsing or hardened browser configurations.
  }
}

export function clearStoredAuthToken(): void {
  try {
    window.localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
    window.localStorage.removeItem(LEGACY_AUTH_TOKEN_STORAGE_KEY);
  } catch {
    // There is no local session to clear when browser storage is unavailable.
  }
}

interface RequestOptions extends RequestInit {
  preserveAuthOnUnauthorized?: boolean;
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const token = getStoredAuthToken();
  const { preserveAuthOnUnauthorized = false, ...fetchOptions } = options;
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...fetchOptions,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...fetchOptions.headers
    }
  });

  if (!response.ok) {
    if (response.status === 401 && !preserveAuthOnUnauthorized) {
      clearStoredAuthToken();
    }
    const errorBody = await response.json().catch(() => ({}));
    const rawDetail = "detail" in errorBody ? errorBody.detail : response.statusText;
    const detail =
      typeof rawDetail === "object" && rawDetail !== null && "message" in rawDetail
        ? String(rawDetail.message)
        : String(rawDetail);
    const code =
      typeof rawDetail === "object" && rawDetail !== null && "code" in rawDetail
        ? String(rawDetail.code)
        : null;
    const correlationId =
      typeof rawDetail === "object" && rawDetail !== null && "correlation_id" in rawDetail
        ? String(rawDetail.correlation_id)
        : null;
    const reconciliationAvailable =
      typeof rawDetail === "object" &&
      rawDetail !== null &&
      "reconciliation_available" in rawDetail &&
      rawDetail.reconciliation_available === true;
    throw new ApiError(detail, response.status, code, {
      correlationId,
      reconciliationAvailable,
      detail: rawDetail
    });
  }

  return response.json() as Promise<T>;
}

export function login(payload: LoginRequest): Promise<TokenResponse> {
  return request<TokenResponse>("/api/v1/auth/login", {
    method: "POST",
    body: JSON.stringify(payload)
  });
}

export function getCurrentUser(): Promise<User> {
  return request<User>("/api/v1/auth/me");
}

export function getPlatformAdminOverview(): Promise<PlatformAdminOverview> {
  return request<PlatformAdminOverview>("/api/v1/platform-admin/overview");
}

export function listWorkspaceTenants(signal?: AbortSignal): Promise<WorkspaceTenant[]> {
  return request<WorkspaceTenant[]>("/api/v1/workspace-tenants", { signal });
}

export function getWorkspaceOnboardingManifest(signal?: AbortSignal): Promise<WorkspaceOnboardingManifest> {
  return request<WorkspaceOnboardingManifest>("/api/v1/workspace-onboarding/manifest", { signal });
}

export function verifyWorkspaceTenantCapability(
  tenantId: string,
  capabilityId: string,
  expectedConfigRevision: number,
  signal?: AbortSignal
): Promise<WorkspaceTenantCapabilityEvidence> {
  return request<WorkspaceTenantCapabilityEvidence>(
    `/api/v1/workspace-tenants/${tenantId}/capabilities/${capabilityId}/verify`,
    {
      method: "POST",
      body: JSON.stringify({ expected_config_revision: expectedConfigRevision }),
      signal
    }
  );
}

function lifecyclePayload(tenant: WorkspaceTenant, reason?: string) {
  return {
    expected_config_revision: tenant.connection_config_revision,
    expected_lifecycle_revision: tenant.lifecycle_revision,
    idempotency_key: crypto.randomUUID(),
    reason: reason?.trim() || null
  };
}

export function disableWorkspaceTenant(
  tenant: WorkspaceTenant,
  reason?: string
): Promise<WorkspaceTenantLifecycleOperation> {
  return request(`/api/v1/workspace-tenants/${tenant.id}/disable`, {
    method: "POST",
    body: JSON.stringify(lifecyclePayload(tenant, reason))
  });
}

export function resumeWorkspaceTenant(
  tenant: WorkspaceTenant,
  reason?: string
): Promise<WorkspaceTenantLifecycleOperation> {
  return request(`/api/v1/workspace-tenants/${tenant.id}/resume`, {
    method: "POST",
    body: JSON.stringify(lifecyclePayload(tenant, reason))
  });
}

export function disconnectWorkspaceTenant(
  tenant: WorkspaceTenant,
  reason?: string
): Promise<WorkspaceTenantLifecycleOperation> {
  return request(`/api/v1/workspace-tenants/${tenant.id}/disconnect`, {
    method: "POST",
    body: JSON.stringify({ ...lifecyclePayload(tenant, reason), confirmation: "DISCONNECT" })
  });
}

export function retryWorkspaceTenantLifecycleCleanup(
  tenant: WorkspaceTenant
): Promise<WorkspaceTenantLifecycleOperation> {
  return request(`/api/v1/workspace-tenants/${tenant.id}/retry-lifecycle-cleanup`, {
    method: "POST"
  });
}

export function getActiveWorkspaceTenantRemovalPlan(
  tenantId: string
): Promise<WorkspaceTenantRemovalPlan> {
  return request(`/api/v1/workspace-tenants/${tenantId}/removal-plans/active`);
}

export function createWorkspaceTenantRemovalPlan(
  tenantId: string,
  variant: WorkspaceTenantRemovalVariant,
  backup: {
    backup_set_id: string;
    attestation_digest: string;
    verified_at: string;
    database_recovery_verified: boolean;
    credential_recovery_verified: boolean;
  }
): Promise<WorkspaceTenantRemovalPlan> {
  return request(`/api/v1/workspace-tenants/${tenantId}/removal-plans`, {
    method: "POST",
    body: JSON.stringify({ variant, backup_readiness: backup })
  });
}

export function reauthenticateWorkspaceTenantRemoval(
  password: string
): Promise<{ reauthentication_token: string; expires_at: string }> {
  return request("/api/v1/workspace-tenants/removal/reauthenticate", {
    method: "POST",
    body: JSON.stringify({ password })
  });
}

export function approveWorkspaceTenantRemoval(
  plan: WorkspaceTenantRemovalPlan,
  token: string,
  typedConfirmation: string
): Promise<WorkspaceTenantRemovalApproval> {
  return request(`/api/v1/workspace-tenants/removal-plans/${plan.plan_id}/approvals`, {
    method: "POST",
    body: JSON.stringify({
      manifest_digest: plan.manifest_digest,
      reauthentication_token: token,
      typed_confirmation: typedConfirmation
    })
  });
}

export function executeWorkspaceTenantRemoval(
  plan: WorkspaceTenantRemovalPlan,
  password: string,
  typedConfirmation: string
): Promise<WorkspaceTenantRemovalReceipt> {
  return request(`/api/v1/workspace-tenants/removal-plans/${plan.plan_id}/execute`, {
    method: "POST",
    body: JSON.stringify({
      manifest_digest: plan.manifest_digest,
      idempotency_key: crypto.randomUUID(),
      password,
      typed_confirmation: typedConfirmation
    })
  });
}

export function listWorkspaceConnectionCandidates(
  tenantId: string,
  signal?: AbortSignal
): Promise<WorkspaceConnectionCandidate[]> {
  return request(`/api/v1/workspace-tenants/${tenantId}/replacement-candidates`, { signal });
}

export function createWorkspaceConnectionCandidate(
  tenant: WorkspaceTenant,
  workflow: WorkspaceConnectionCandidate["workflow"]
): Promise<WorkspaceConnectionCandidate> {
  return request(`/api/v1/workspace-tenants/${tenant.id}/replacement-candidates`, {
    method: "POST",
    body: JSON.stringify({
      workflow,
      expected_active_revision: tenant.connection_config_revision,
      selected_capability_ids: tenant.capabilities
        .filter(
          (item) =>
            item.status === "verified" && (workflow === "reconnect" || item.current_revision)
        )
        .map((item) => item.capability_key)
    })
  });
}

export function updateWorkspaceConnectionCandidate(
  candidate: WorkspaceConnectionCandidate,
  payload: Record<string, unknown>
): Promise<WorkspaceConnectionCandidate> {
  return request(
    `/api/v1/workspace-tenants/${candidate.connector_config_id}/replacement-candidates/${candidate.id}`,
    { method: "PATCH", body: JSON.stringify({ revision: candidate.revision, ...payload }) }
  );
}

export function importWorkspaceConnectionCandidateCredential(
  candidate: WorkspaceConnectionCandidate,
  file: File
): Promise<WorkspaceConnectionCandidate> {
  return request(
    `/api/v1/workspace-tenants/${candidate.connector_config_id}/replacement-candidates/${candidate.id}/credentials/managed?revision=${candidate.revision}`,
    { method: "PUT", headers: { "Content-Type": "application/json" }, body: file }
  );
}

export function selectWorkspaceConnectionCandidateExternalCredential(
  candidate: WorkspaceConnectionCandidate,
  credentialRef: string
): Promise<WorkspaceConnectionCandidate> {
  return request(
    `/api/v1/workspace-tenants/${candidate.connector_config_id}/replacement-candidates/${candidate.id}/credentials/external`,
    {
      method: "PUT",
      body: JSON.stringify({ revision: candidate.revision, credential_ref: credentialRef })
    }
  );
}

export function verifyWorkspaceConnectionCandidateIdentity(
  candidate: WorkspaceConnectionCandidate
): Promise<WorkspaceConnectionCandidate> {
  return request(
    `/api/v1/workspace-tenants/${candidate.connector_config_id}/replacement-candidates/${candidate.id}/verify-identity`,
    { method: "POST", body: JSON.stringify({ revision: candidate.revision }) }
  );
}

export function verifyWorkspaceConnectionCandidateCapability(
  candidate: WorkspaceConnectionCandidate,
  capabilityId: string
): Promise<WorkspaceConnectionCandidate> {
  return request(
    `/api/v1/workspace-tenants/${candidate.connector_config_id}/replacement-candidates/${candidate.id}/verify-capability`,
    {
      method: "POST",
      body: JSON.stringify({ revision: candidate.revision, capability_id: capabilityId })
    }
  );
}

export function promoteWorkspaceConnectionCandidate(
  candidate: WorkspaceConnectionCandidate
): Promise<WorkspaceConnectionCandidate> {
  return request(
    `/api/v1/workspace-tenants/${candidate.connector_config_id}/replacement-candidates/${candidate.id}/promote`,
    {
      method: "POST",
      body: JSON.stringify({
        revision: candidate.revision,
        expected_active_revision: candidate.expected_active_revision,
        idempotency_key: crypto.randomUUID()
      })
    }
  );
}

export function cancelWorkspaceConnectionCandidate(
  candidate: WorkspaceConnectionCandidate
): Promise<WorkspaceConnectionCandidate> {
  return request(
    `/api/v1/workspace-tenants/${candidate.connector_config_id}/replacement-candidates/${candidate.id}/cancel`,
    { method: "POST", body: JSON.stringify({ revision: candidate.revision }) }
  );
}

export function retryWorkspaceConnectionCandidateCleanup(
  candidate: WorkspaceConnectionCandidate
): Promise<WorkspaceConnectionCandidate> {
  return request(
    `/api/v1/workspace-tenants/${candidate.connector_config_id}/replacement-candidates/${candidate.id}/retry-cleanup`,
    { method: "POST" }
  );
}

export function listWorkspaceOnboardingDrafts(): Promise<WorkspaceOnboardingDraft[]> {
  return request<WorkspaceOnboardingDraft[]>("/api/v1/workspace-onboarding/drafts");
}

export function createWorkspaceOnboardingDraft(payload: Record<string, unknown>): Promise<WorkspaceOnboardingDraft> {
  return request<WorkspaceOnboardingDraft>("/api/v1/workspace-onboarding/drafts", {
    method: "POST", body: JSON.stringify(payload)
  });
}

export function updateWorkspaceOnboardingDraft(id: string, payload: Record<string, unknown>): Promise<WorkspaceOnboardingDraft> {
  return request<WorkspaceOnboardingDraft>(`/api/v1/workspace-onboarding/drafts/${id}`, {
    method: "PATCH", body: JSON.stringify(payload)
  });
}

export function importWorkspaceOnboardingCredential(draft: WorkspaceOnboardingDraft, file: File): Promise<WorkspaceOnboardingDraft> {
  return request<WorkspaceOnboardingDraft>(`/api/v1/workspace-onboarding/drafts/${draft.id}/credentials/managed?revision=${draft.revision}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: file
  });
}

export function selectWorkspaceOnboardingExternalCredential(draft: WorkspaceOnboardingDraft, credentialRef: string): Promise<WorkspaceOnboardingDraft> {
  return request<WorkspaceOnboardingDraft>(`/api/v1/workspace-onboarding/drafts/${draft.id}/credentials/external`, {
    method: "POST", body: JSON.stringify({ revision: draft.revision, credential_ref: credentialRef })
  });
}

export function verifyWorkspaceOnboardingDraft(draft: WorkspaceOnboardingDraft): Promise<{ draft: WorkspaceOnboardingDraft; message: string; verified_capability_ids: string[] }> {
  return request(`/api/v1/workspace-onboarding/drafts/${draft.id}/verify`, {
    method: "POST", body: JSON.stringify({ revision: draft.revision })
  });
}

export function activateWorkspaceOnboardingDraft(
  draft: WorkspaceOnboardingDraft,
  reregistrationConfirmation?: string
): Promise<WorkspaceOnboardingActivation> {
  return request<WorkspaceOnboardingActivation>(`/api/v1/workspace-onboarding/drafts/${draft.id}/activate`, {
    method: "POST",
    body: JSON.stringify({
      revision: draft.revision,
      ...(draft.reregistration_required
        ? {
            identity_reservation_revision: draft.identity_reservation_revision,
            reregistration_confirmation: reregistrationConfirmation
          }
        : {})
    })
  });
}

export function cancelWorkspaceOnboardingDraft(draft: WorkspaceOnboardingDraft): Promise<WorkspaceOnboardingDraft> {
  return request<WorkspaceOnboardingDraft>(`/api/v1/workspace-onboarding/drafts/${draft.id}/cancel`, {
    method: "POST", body: JSON.stringify({ revision: draft.revision })
  });
}

export function listCustomers(): Promise<Customer[]> {
  return request<Customer[]>("/api/v1/customers");
}

export function createCustomer(payload: CustomerCreate): Promise<Customer> {
  return request<Customer>("/api/v1/customers", {
    method: "POST",
    body: JSON.stringify(payload)
  });
}

export function listOrganizations(): Promise<Organization[]> {
  return request<Organization[]>("/api/v1/organizations");
}

export function createOrganization(payload: OrganizationCreate): Promise<Organization> {
  return request<Organization>("/api/v1/organizations", {
    method: "POST",
    body: JSON.stringify(payload)
  });
}

export function listAssessments(): Promise<Assessment[]> {
  return request<Assessment[]>("/api/v1/assessments");
}

export function createAssessment(payload: AssessmentCreate): Promise<Assessment> {
  return request<Assessment>("/api/v1/assessments", {
    method: "POST",
    body: JSON.stringify(payload)
  });
}

export function getAssessmentReport(assessmentId: string): Promise<AssessmentReport> {
  return request<AssessmentReport>(`/api/v1/assessments/${assessmentId}/report`);
}

export function runMockGoogleWorkspaceScan(assessmentId: string): Promise<ScanRun> {
  return request<ScanRun>(`/api/v1/assessments/${assessmentId}/scan-runs/google-workspace-mock`, {
    method: "POST"
  });
}

export function listAssessmentScanRuns(assessmentId: string): Promise<ScanRun[]> {
  return request<ScanRun[]>(`/api/v1/assessments/${assessmentId}/scan-runs`);
}

export function listGoogleWorkspaceChecks(): Promise<GoogleWorkspaceCheck[]> {
  return request<GoogleWorkspaceCheck[]>("/api/v1/connectors/google-workspace/checks");
}

export function listOrganizationConnectorConfigs(
  organizationId: string
): Promise<ConnectorConfig[]> {
  return request<ConnectorConfig[]>(`/api/v1/organizations/${organizationId}/connector-configs`);
}

export function upsertGoogleWorkspaceConnectorConfig(
  organizationId: string,
  payload: ConnectorConfigPayload
): Promise<ConnectorConfig> {
  return request<ConnectorConfig>(
    `/api/v1/organizations/${organizationId}/connector-configs/google-workspace`,
    {
      method: "POST",
      body: JSON.stringify(payload)
    }
  );
}

export function testConnectorConfig(
  connectorConfigId: string
): Promise<ConnectorConfigTestResult> {
  return request<ConnectorConfigTestResult>(`/api/v1/connector-configs/${connectorConfigId}/test`, {
    method: "POST"
  });
}

export function importGoogleWorkspaceCredential(
  connectorConfigId: string,
  file: File
): Promise<ConnectorCredentialResult> {
  if (file.size > 65_536) {
    return Promise.reject(new ApiError("Credential file is larger than 64 KiB.", 413));
  }
  return file.text().then((body) =>
    request<ConnectorCredentialResult>(
      `/api/v1/connector-configs/${connectorConfigId}/credentials`,
      { method: "PUT", body }
    )
  );
}

export function selectExternalGoogleWorkspaceCredential(
  connectorConfigId: string,
  credentialRef: string
): Promise<ConnectorCredentialResult> {
  return request<ConnectorCredentialResult>(
    `/api/v1/connector-configs/${connectorConfigId}/credentials/external`,
    {
      method: "PUT",
      body: JSON.stringify({ credential_ref: credentialRef })
    }
  );
}

export function lookupGoogleWorkspaceUser(
  organizationId: string,
  email: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUser> {
  return request<GoogleWorkspaceUser>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/lookup`,
    {
      method: "POST",
      body: JSON.stringify({ email }),
      signal
    }
  );
}

export function previewGoogleWorkspaceUserStatusChange(
  organizationId: string,
  operation: GoogleWorkspaceUserStatusOperation,
  userEmail: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserStatusPreview> {
  return request<GoogleWorkspaceUserStatusPreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/${operation}/preview`,
    {
      method: "POST",
      body: JSON.stringify({ user_email: userEmail }),
      signal
    }
  );
}

export function executeGoogleWorkspaceUserStatusChange(
  organizationId: string,
  operation: GoogleWorkspaceUserStatusOperation,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserStatusMutationResult> {
  return request<GoogleWorkspaceUserStatusMutationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/${operation}`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      signal
    }
  );
}

export function reconcileGoogleWorkspaceUserStatusChange(
  organizationId: string,
  operation: GoogleWorkspaceUserStatusOperation,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserStatusReconciliationResult> {
  return request<GoogleWorkspaceUserStatusReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/${operation}/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      signal
    }
  );
}

export function previewGoogleWorkspaceUserOrgUnitMove(
  organizationId: string,
  userId: string,
  destinationOrgUnitId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserOrgUnitMovePreview> {
  return request<GoogleWorkspaceUserOrgUnitMovePreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/orgunit/preview`,
    {
      method: "POST",
      body: JSON.stringify({
        user_id: userId,
        destination_org_unit_id: destinationOrgUnitId
      }),
      signal
    }
  );
}

export function executeGoogleWorkspaceUserOrgUnitMove(
  organizationId: string,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserOrgUnitMoveResult> {
  return request<GoogleWorkspaceUserOrgUnitMoveResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/orgunit`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      signal
    }
  );
}

export function reconcileGoogleWorkspaceUserOrgUnitMove(
  organizationId: string,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserOrgUnitMoveReconciliationResult> {
  return request<GoogleWorkspaceUserOrgUnitMoveReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/orgunit/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      signal
    }
  );
}

export function listGoogleWorkspaceUsers(
  organizationId: string,
  payload: GoogleWorkspaceUserDirectoryRequest,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserDirectoryResult> {
  return request<GoogleWorkspaceUserDirectoryResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/list`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      signal
    }
  );
}

export function listGoogleWorkspaceDeletedUsers(
  organizationId: string,
  payload: { page_size: 25 | 50 | 100; page_token: string | null },
  signal?: AbortSignal
): Promise<GoogleWorkspaceDeletedUserInventory> {
  return request<GoogleWorkspaceDeletedUserInventory>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/deleted/list`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      signal
    }
  );
}

export function reauthenticateGoogleWorkspaceUserDelete(
  organizationId: string,
  targetGoogleId: string,
  password: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserLifecycleReauthentication> {
  return request<GoogleWorkspaceUserLifecycleReauthentication>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/delete/reauthenticate`,
    {
      method: "POST",
      body: JSON.stringify({ target_google_id: targetGoogleId, password }),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function previewGoogleWorkspaceUserDelete(
  organizationId: string,
  payload: {
    target_google_id: string;
    reason: GoogleWorkspaceUserDeleteReason;
    data_impact_acknowledged: boolean;
    reauthentication_token: string;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserDeletePreview> {
  return request<GoogleWorkspaceUserDeletePreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/delete/preview`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function executeGoogleWorkspaceUserDelete(
  organizationId: string,
  payload: {
    confirmation_token: string;
    typed_confirmation: string;
    reason: GoogleWorkspaceUserDeleteReason;
    data_impact_acknowledged: boolean;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserDeleteResult> {
  return request<GoogleWorkspaceUserDeleteResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/delete`,
    { method: "POST", body: JSON.stringify(payload), signal }
  );
}

export function reconcileGoogleWorkspaceUserDelete(
  organizationId: string,
  payload: {
    confirmation_token: string;
    reason: GoogleWorkspaceUserDeleteReason;
    data_impact_acknowledged: boolean;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserDeleteReconciliationResult> {
  return request<GoogleWorkspaceUserDeleteReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/delete/reconcile`,
    { method: "POST", body: JSON.stringify(payload), signal }
  );
}

export function reauthenticateGoogleWorkspaceUserUndelete(
  organizationId: string,
  target: { target_google_id: string; primary_email: string },
  password: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserLifecycleReauthentication> {
  return request<GoogleWorkspaceUserLifecycleReauthentication>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/undelete/reauthenticate`,
    {
      method: "POST",
      body: JSON.stringify({ ...target, password }),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function previewGoogleWorkspaceUserUndelete(
  organizationId: string,
  payload: {
    target_google_id: string;
    primary_email: string;
    org_unit_id: string;
    reason: GoogleWorkspaceUserUndeleteReason;
    restore_limits_acknowledged: boolean;
    reauthentication_token: string;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserUndeletePreview> {
  return request<GoogleWorkspaceUserUndeletePreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/undelete/preview`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function executeGoogleWorkspaceUserUndelete(
  organizationId: string,
  payload: {
    confirmation_token: string;
    typed_confirmation: string;
    reason: GoogleWorkspaceUserUndeleteReason;
    org_unit_id: string;
    restore_limits_acknowledged: boolean;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserUndeleteResult> {
  return request<GoogleWorkspaceUserUndeleteResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/undelete`,
    { method: "POST", body: JSON.stringify(payload), signal }
  );
}

export function reconcileGoogleWorkspaceUserUndelete(
  organizationId: string,
  payload: {
    confirmation_token: string;
    reason: GoogleWorkspaceUserUndeleteReason;
    org_unit_id: string;
    restore_limits_acknowledged: boolean;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserUndeleteReconciliationResult> {
  return request<GoogleWorkspaceUserUndeleteReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/undelete/reconcile`,
    { method: "POST", body: JSON.stringify(payload), signal }
  );
}

export function resolveGoogleWorkspaceUserUnresolvedChange(
  organizationId: string,
  correlationId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserUnresolvedChangeResolution> {
  return request<GoogleWorkspaceUserUnresolvedChangeResolution>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/unresolved-changes/resolve`,
    {
      method: "POST",
      body: JSON.stringify({
        correlation_id: correlationId,
        typed_acknowledgement: "ACKNOWLEDGE UNKNOWN"
      }),
      cache: "no-store",
      signal
    }
  );
}

export function previewGoogleWorkspaceUserCreation(
  organizationId: string,
  payload: GoogleWorkspaceUserCreationPreviewRequest,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserCreationPreview> {
  return request<GoogleWorkspaceUserCreationPreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/create/preview`,
    { method: "POST", body: JSON.stringify(payload), signal }
  );
}

export function executeGoogleWorkspaceUserCreation(
  organizationId: string,
  confirmationToken: string,
  initialPassword: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserCreationResult> {
  return request<GoogleWorkspaceUserCreationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/create`,
    {
      method: "POST",
      body: JSON.stringify({
        confirmation_token: confirmationToken,
        initial_password: initialPassword
      }),
      signal
    }
  );
}

export function reconcileGoogleWorkspaceUserCreation(
  organizationId: string,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserCreationReconciliationResult> {
  return request<GoogleWorkspaceUserCreationReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/create/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      signal
    }
  );
}

export function reauthenticateGoogleWorkspaceUserPassword(
  organizationId: string,
  targetGoogleId: string,
  operation: GoogleWorkspaceUserPasswordOperation,
  password: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserPasswordReauthentication> {
  return request<GoogleWorkspaceUserPasswordReauthentication>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/password/reauthenticate`,
    {
      method: "POST",
      body: JSON.stringify({
        target_google_id: targetGoogleId,
        operation,
        password
      }),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function previewGoogleWorkspaceUserPassword(
  organizationId: string,
  payload: {
    target_google_id: string;
    operation: GoogleWorkspaceUserPasswordOperation;
    reason: GoogleWorkspaceUserPasswordReason;
    change_password_at_next_login: boolean;
    reauthentication_token: string;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserPasswordPreview> {
  return request<GoogleWorkspaceUserPasswordPreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/password/preview`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      // A 401 here means the single-use reauthentication grant is missing or expired, not
      // that the WGASuite session ended; keep the operator signed in.
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function executeGoogleWorkspaceUserPasswordReset(
  organizationId: string,
  payload: {
    confirmation_token: string;
    typed_confirmation: string;
    reason: GoogleWorkspaceUserPasswordReason;
    change_password_at_next_login: boolean;
    new_password: string;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserPasswordMutationResult> {
  return request<GoogleWorkspaceUserPasswordMutationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/password/reset`,
    { method: "POST", body: JSON.stringify(payload), cache: "no-store", signal }
  );
}

export function executeGoogleWorkspaceUserPasswordSetting(
  organizationId: string,
  payload: {
    confirmation_token: string;
    typed_confirmation: string;
    reason: GoogleWorkspaceUserPasswordReason;
    change_password_at_next_login: boolean;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserPasswordMutationResult> {
  return request<GoogleWorkspaceUserPasswordMutationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/password/change-required`,
    { method: "POST", body: JSON.stringify(payload), cache: "no-store", signal }
  );
}

export function reconcileGoogleWorkspaceUserPassword(
  organizationId: string,
  confirmationToken: string,
  reason: GoogleWorkspaceUserPasswordReason,
  changePasswordAtNextLogin: boolean,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserPasswordReconciliationResult> {
  return request<GoogleWorkspaceUserPasswordReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/password/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({
        confirmation_token: confirmationToken,
        reason,
        change_password_at_next_login: changePasswordAtNextLogin
      }),
      cache: "no-store",
      signal
    }
  );
}

export function acknowledgeUnknownGoogleWorkspaceUserPasswordReset(
  organizationId: string,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserPasswordUnknownResolutionResult> {
  return request<GoogleWorkspaceUserPasswordUnknownResolutionResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/password/resolve-unknown`,
    {
      method: "POST",
      body: JSON.stringify({
        confirmation_token: confirmationToken,
        typed_acknowledgement: "ACKNOWLEDGE UNKNOWN"
      }),
      cache: "no-store",
      signal
    }
  );
}

export function getGoogleWorkspaceUserById(
  organizationId: string,
  userId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUser> {
  return request<GoogleWorkspaceUser>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/get`,
    { method: "POST", body: JSON.stringify({ user_id: userId }), signal }
  );
}

export function previewGoogleWorkspaceUserProfileUpdate(
  organizationId: string,
  userId: string,
  changes: GoogleWorkspaceUserProfileChanges,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserProfileUpdatePreview> {
  return request<GoogleWorkspaceUserProfileUpdatePreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/profile/preview`,
    {
      method: "POST",
      body: JSON.stringify({ target_google_id: userId, changes }),
      signal
    }
  );
}

export function executeGoogleWorkspaceUserProfileUpdate(
  organizationId: string,
  confirmationToken: string,
  changes: GoogleWorkspaceUserProfileChanges,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserProfileUpdateResult> {
  return request<GoogleWorkspaceUserProfileUpdateResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/profile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken, changes }),
      signal
    }
  );
}

export function previewGoogleWorkspaceUserRename(
  organizationId: string,
  userId: string,
  newPrimaryEmail: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserRenamePreview> {
  return request<GoogleWorkspaceUserRenamePreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/rename/preview`,
    {
      method: "POST",
      body: JSON.stringify({
        target_google_id: userId,
        new_primary_email: newPrimaryEmail
      }),
      signal
    }
  );
}

export function executeGoogleWorkspaceUserRename(
  organizationId: string,
  confirmationToken: string,
  newPrimaryEmail: string,
  typedConfirmation: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserRenameResult> {
  return request<GoogleWorkspaceUserRenameResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/rename`,
    {
      method: "POST",
      body: JSON.stringify({
        confirmation_token: confirmationToken,
        new_primary_email: newPrimaryEmail,
        typed_confirmation: typedConfirmation
      }),
      signal
    }
  );
}

export function reconcileGoogleWorkspaceUserUpdate(
  organizationId: string,
  confirmationToken: string,
  payload: {
    changes?: GoogleWorkspaceUserProfileChanges;
    new_primary_email?: string;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserUpdateReconciliationResult> {
  return request<GoogleWorkspaceUserUpdateReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/update/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken, ...payload }),
      signal
    }
  );
}

export function getGoogleWorkspaceUserAliasInventory(
  organizationId: string,
  userId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserAliasInventory> {
  return request<GoogleWorkspaceUserAliasInventory>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/aliases/inventory`,
    {
      method: "POST",
      body: JSON.stringify({ target_google_id: userId }),
      signal
    }
  );
}

export function previewGoogleWorkspaceUserAlias(
  organizationId: string,
  operation: "add" | "remove",
  userId: string,
  alias: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserAliasPreview> {
  return request<GoogleWorkspaceUserAliasPreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/aliases/${operation}/preview`,
    {
      method: "POST",
      body: JSON.stringify({ target_google_id: userId, alias }),
      signal
    }
  );
}

export function executeGoogleWorkspaceUserAlias(
  organizationId: string,
  operation: "add" | "remove",
  confirmationToken: string,
  alias: string,
  typedConfirmation: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserAliasMutationResult> {
  return request<GoogleWorkspaceUserAliasMutationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/aliases/${operation}`,
    {
      method: "POST",
      body: JSON.stringify({
        confirmation_token: confirmationToken,
        alias,
        typed_confirmation: typedConfirmation
      }),
      signal
    }
  );
}

export function reconcileGoogleWorkspaceUserAlias(
  organizationId: string,
  confirmationToken: string,
  alias: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserAliasReconciliationResult> {
  return request<GoogleWorkspaceUserAliasReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/aliases/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken, alias }),
      signal
    }
  );
}

export function getGoogleWorkspaceGroupAliasInventory(
  organizationId: string,
  groupId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupAliasInventory> {
  return request<GoogleWorkspaceGroupAliasInventory>(
    `/api/v1/organizations/${organizationId}/google-workspace/groups/aliases/inventory`,
    {
      method: "POST",
      body: JSON.stringify({ group_google_id: groupId }),
      signal
    }
  );
}

export function previewGoogleWorkspaceGroupAlias(
  organizationId: string,
  operation: "add" | "remove",
  groupId: string,
  alias: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupAliasPreview> {
  return request<GoogleWorkspaceGroupAliasPreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/groups/aliases/${operation}/preview`,
    {
      method: "POST",
      cache: "no-store",
      body: JSON.stringify({ group_google_id: groupId, alias }),
      signal
    }
  );
}

export function executeGoogleWorkspaceGroupAlias(
  organizationId: string,
  operation: "add" | "remove",
  confirmationToken: string,
  alias: string,
  typedConfirmation: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupAliasMutationResult> {
  return request<GoogleWorkspaceGroupAliasMutationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/groups/aliases/${operation}`,
    {
      method: "POST",
      cache: "no-store",
      body: JSON.stringify({
        confirmation_token: confirmationToken,
        alias,
        typed_confirmation: typedConfirmation
      }),
      signal
    }
  );
}

export function reconcileGoogleWorkspaceGroupAlias(
  organizationId: string,
  confirmationToken: string,
  alias: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupAliasReconciliationResult> {
  return request<GoogleWorkspaceGroupAliasReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/groups/aliases/reconcile`,
    {
      method: "POST",
      cache: "no-store",
      body: JSON.stringify({ confirmation_token: confirmationToken, alias }),
      signal
    }
  );
}

export function resolveUnknownGoogleWorkspaceGroupAlias(
  organizationId: string,
  correlationId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupAliasReconciliationResult> {
  return request<GoogleWorkspaceGroupAliasReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/groups/aliases/resolve-unknown`,
    {
      method: "POST",
      cache: "no-store",
      body: JSON.stringify({
        correlation_id: correlationId,
        typed_acknowledgement: "RESOLVE UNKNOWN"
      }),
      signal
    }
  );
}

export function listGoogleWorkspaceOrganizationalUnits(
  organizationId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrganizationalUnitHierarchy> {
  return request<GoogleWorkspaceOrganizationalUnitHierarchy>(
    `/api/v1/organizations/${organizationId}/google-workspace/orgunits/list`,
    { method: "POST", signal }
  );
}

export function listGoogleWorkspaceDomains(
  organizationId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceDomainInventory> {
  return request<GoogleWorkspaceDomainInventory>(
    `/api/v1/organizations/${organizationId}/google-workspace/domains/list`,
    { method: "POST", signal }
  );
}

export function getGoogleWorkspaceLicenseSummary(
  organizationId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceLicenseSummary> {
  return request<GoogleWorkspaceLicenseSummary>(
    `/api/v1/organizations/${organizationId}/google-workspace/licenses/summary`,
    { method: "POST", body: JSON.stringify({ product_ids: [] }), signal }
  );
}

export function listGoogleWorkspaceUserLicenses(
  organizationId: string,
  userId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserLicenseInventory> {
  return request<GoogleWorkspaceUserLicenseInventory>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/licenses/list`,
    { method: "POST", body: JSON.stringify({ user_id: userId, product_ids: [] }), signal }
  );
}

export function getGoogleWorkspaceUserSecurity(
  organizationId: string,
  userId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserSecurity> {
  return request<GoogleWorkspaceUserSecurity>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/security`,
    { method: "POST", body: JSON.stringify({ user_id: userId }), signal }
  );
}

const USER_SECURITY_PATH = "google-workspace/users/security";

export function reauthenticateGoogleWorkspaceUserSecurityWrite(
  organizationId: string,
  payload: { user_id: string; operation: GoogleWorkspaceUserSecurityOperation; password: string },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserLifecycleReauthentication> {
  return request<GoogleWorkspaceUserLifecycleReauthentication>(
    `/api/v1/organizations/${organizationId}/${USER_SECURITY_PATH}/reauthenticate`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function previewGoogleWorkspaceUserSecurityWrite(
  organizationId: string,
  payload: {
    user_id: string;
    operation: GoogleWorkspaceUserSecurityOperation;
    item_key: string;
    reauthentication_token: string;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserSecurityWritePreview> {
  return request<GoogleWorkspaceUserSecurityWritePreview>(
    `/api/v1/organizations/${organizationId}/${USER_SECURITY_PATH}/preview`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function executeGoogleWorkspaceUserSecurityWrite(
  organizationId: string,
  payload: { confirmation_token: string; typed_confirmation: string },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserSecurityWriteResult> {
  return request<GoogleWorkspaceUserSecurityWriteResult>(
    `/api/v1/organizations/${organizationId}/${USER_SECURITY_PATH}/execute`,
    { method: "POST", body: JSON.stringify(payload), cache: "no-store", signal }
  );
}

export function reconcileGoogleWorkspaceUserSecurityWrite(
  organizationId: string,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserSecurityWriteReconciliationResult> {
  return request<GoogleWorkspaceUserSecurityWriteReconciliationResult>(
    `/api/v1/organizations/${organizationId}/${USER_SECURITY_PATH}/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      cache: "no-store",
      signal
    }
  );
}

/** One read-only observation by correlation ID; never resubmits the original user change. */
export function resolveUnknownGoogleWorkspaceUserChange(
  organizationId: string,
  correlationId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserChangeResolutionResult> {
  return request<GoogleWorkspaceUserChangeResolutionResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/changes/resolve-unknown`,
    {
      method: "POST",
      body: JSON.stringify({
        correlation_id: correlationId,
        typed_acknowledgement: "ACKNOWLEDGE UNKNOWN"
      }),
      cache: "no-store",
      signal
    }
  );
}

export function resolveGoogleWorkspaceUserSecurityWriteUnknown(
  organizationId: string,
  correlationId: string,
  typedAcknowledgement: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserSecurityWriteReconciliationResult> {
  return request<GoogleWorkspaceUserSecurityWriteReconciliationResult>(
    `/api/v1/organizations/${organizationId}/${USER_SECURITY_PATH}/resolve-unknown`,
    {
      method: "POST",
      body: JSON.stringify({
        correlation_id: correlationId,
        typed_acknowledgement: typedAcknowledgement
      }),
      cache: "no-store",
      signal
    }
  );
}

export function listGoogleWorkspaceAdminRoles(
  organizationId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceAdminRoleInventory> {
  return request<GoogleWorkspaceAdminRoleInventory>(
    `/api/v1/organizations/${organizationId}/google-workspace/admin-roles/list`,
    { method: "POST", signal }
  );
}

export function listGoogleWorkspaceAdminPrivileges(
  organizationId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspacePrivilegeCatalog> {
  return request<GoogleWorkspacePrivilegeCatalog>(
    `/api/v1/organizations/${organizationId}/google-workspace/admin-privileges/list`,
    { method: "POST", signal }
  );
}

export function getGoogleWorkspaceAdminRole(
  organizationId: string,
  roleId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceAdminRoleDetail> {
  return request<GoogleWorkspaceAdminRoleDetail>(
    `/api/v1/organizations/${organizationId}/google-workspace/admin-roles/get`,
    { method: "POST", body: JSON.stringify({ id: roleId }), signal }
  );
}

export function getGoogleWorkspaceRoleAssignment(
  organizationId: string,
  assignmentId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceRoleAssignmentDetail> {
  return request<GoogleWorkspaceRoleAssignmentDetail>(
    `/api/v1/organizations/${organizationId}/google-workspace/admin-role-assignments/get`,
    { method: "POST", body: JSON.stringify({ id: assignmentId }), signal }
  );
}

export function resolveGoogleWorkspaceRoleAssignmentPrincipal(
  organizationId: string,
  assignmentId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceRoleAssignmentPrincipal> {
  return request<GoogleWorkspaceRoleAssignmentPrincipal>(
    `/api/v1/organizations/${organizationId}/google-workspace/admin-role-assignments/resolve-principal`,
    { method: "POST", body: JSON.stringify({ id: assignmentId }), signal }
  );
}

export function listGoogleWorkspaceUserAdminRoleAssignments(
  organizationId: string,
  userId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserRoleAssignmentInventory> {
  return request<GoogleWorkspaceUserRoleAssignmentInventory>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/admin-role-assignments/list`,
    { method: "POST", body: JSON.stringify({ user_id: userId }), signal }
  );
}

export function getGoogleWorkspaceDomain(
  organizationId: string,
  name: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceDomainDetail> {
  return request<GoogleWorkspaceDomainDetail>(
    `/api/v1/organizations/${organizationId}/google-workspace/domains/get`,
    { method: "POST", body: JSON.stringify({ name }), signal }
  );
}

export function getGoogleWorkspaceDomainAlias(
  organizationId: string,
  name: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceDomainAliasDetail> {
  return request<GoogleWorkspaceDomainAliasDetail>(
    `/api/v1/organizations/${organizationId}/google-workspace/domain-aliases/get`,
    { method: "POST", body: JSON.stringify({ name }), signal }
  );
}

export function getGoogleWorkspaceOrganizationalUnit(
  organizationId: string,
  orgUnitId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrganizationalUnit> {
  return request<GoogleWorkspaceOrganizationalUnit>(
    `/api/v1/organizations/${organizationId}/google-workspace/orgunits/get`,
    {
      method: "POST",
      body: JSON.stringify({ org_unit_id: orgUnitId }),
      signal
    }
  );
}

export function getGoogleWorkspaceOrganizationalUnitOccupancy(
  organizationId: string,
  orgUnitId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrganizationalUnitOccupancy> {
  return request<GoogleWorkspaceOrganizationalUnitOccupancy>(
    `/api/v1/organizations/${organizationId}/google-workspace/orgunits/occupancy`,
    {
      method: "POST",
      cache: "no-store",
      body: JSON.stringify({ org_unit_id: orgUnitId }),
      signal
    }
  );
}

export function previewGoogleWorkspaceOrganizationalUnitCreation(
  organizationId: string,
  parentOrgUnitId: string,
  name: string,
  description: string | null,
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrganizationalUnitCreatePreview> {
  return request<GoogleWorkspaceOrganizationalUnitCreatePreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/orgunits/create/preview`,
    {
      method: "POST",
      body: JSON.stringify({
        parent_org_unit_id: parentOrgUnitId,
        name,
        description
      }),
      signal
    }
  );
}

export function executeGoogleWorkspaceOrganizationalUnitCreation(
  organizationId: string,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrganizationalUnitCreateResult> {
  return request<GoogleWorkspaceOrganizationalUnitCreateResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/orgunits/create`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      signal
    }
  );
}

export function reconcileGoogleWorkspaceOrganizationalUnitCreation(
  organizationId: string,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrganizationalUnitCreateReconciliationResult> {
  return request<GoogleWorkspaceOrganizationalUnitCreateReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/orgunits/create/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      signal
    }
  );
}

export function previewGoogleWorkspaceOrganizationalUnitDescription(
  organizationId: string,
  orgUnitId: string,
  description: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrganizationalUnitDescriptionPreview> {
  return request<GoogleWorkspaceOrganizationalUnitDescriptionPreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/orgunits/description/preview`,
    {
      method: "POST",
      body: JSON.stringify({ org_unit_id: orgUnitId, description }),
      signal
    }
  );
}

export function executeGoogleWorkspaceOrganizationalUnitDescription(
  organizationId: string,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrganizationalUnitDescriptionResult> {
  return request<GoogleWorkspaceOrganizationalUnitDescriptionResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/orgunits/description`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      signal
    }
  );
}

export function reconcileGoogleWorkspaceOrganizationalUnitDescription(
  organizationId: string,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrganizationalUnitDescriptionReconciliationResult> {
  return request<GoogleWorkspaceOrganizationalUnitDescriptionReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/orgunits/description/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      signal
    }
  );
}

export function listGmailDelegates(
  organizationId: string,
  ownerEmail: string,
  signal?: AbortSignal
): Promise<GmailDelegateList> {
  return request<GmailDelegateList>(
    `/api/v1/organizations/${organizationId}/google-workspace/gmail-delegates/list`,
    {
      method: "POST",
      body: JSON.stringify({ owner_email: ownerEmail }),
      signal
    }
  );
}

export function previewGmailDelegateChange(
  organizationId: string,
  operation: "create" | "remove",
  ownerEmail: string,
  delegateEmail: string,
  signal?: AbortSignal
): Promise<GmailDelegateChangePreview> {
  return request<GmailDelegateChangePreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/gmail-delegates/${operation}/preview`,
    {
      method: "POST",
      body: JSON.stringify({ owner_email: ownerEmail, delegate_email: delegateEmail }),
      signal
    }
  );
}

export function executeGmailDelegateChange(
  organizationId: string,
  operation: "create" | "remove",
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GmailDelegateMutationResult> {
  return request<GmailDelegateMutationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/gmail-delegates/${operation}`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      signal
    }
  );
}

export function reconcileGmailDelegateChange(
  organizationId: string,
  operation: "create" | "remove",
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GmailDelegateReconciliationResult> {
  return request<GmailDelegateReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/gmail-delegates/${operation}/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      signal
    }
  );
}

export function searchGoogleWorkspaceGroups(
  organizationId: string,
  query: string,
  pageToken?: string | null,
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupSearchResult> {
  return request<GoogleWorkspaceGroupSearchResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/groups/search`,
    {
      method: "POST",
      body: JSON.stringify({ query, page_token: pageToken ?? null, max_results: 50 }),
      signal
    }
  );
}

export function getGoogleWorkspaceGroup(
  organizationId: string,
  groupEmail: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroup> {
  return request<GoogleWorkspaceGroup>(
    `/api/v1/organizations/${organizationId}/google-workspace/groups/get`,
    {
      method: "POST",
      body: JSON.stringify({ group_email: groupEmail }),
      signal
    }
  );
}

export function listGoogleWorkspaceUserGroupMemberships(
  organizationId: string,
  email: string,
  pageSize: 10 | 25,
  pageToken?: string | null,
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserGroupMembershipResult> {
  return request<GoogleWorkspaceUserGroupMembershipResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/users/group-memberships`,
    {
      method: "POST",
      body: JSON.stringify({
        email,
        page_size: pageSize,
        page_token: pageToken ?? null
      }),
      signal
    }
  );
}

export function listGoogleWorkspaceGroupMembers(
  organizationId: string,
  groupEmail: string,
  pageToken?: string | null,
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupMemberList> {
  return request<GoogleWorkspaceGroupMemberList>(
    `/api/v1/organizations/${organizationId}/google-workspace/groups/members/list`,
    {
      method: "POST",
      body: JSON.stringify({
        group_email: groupEmail,
        page_token: pageToken ?? null,
        max_results: 50
      }),
      signal
    }
  );
}

export function previewGroupMembershipChange(
  organizationId: string,
  operation: "add" | "remove",
  groupEmail: string,
  memberEmail: string,
  signal?: AbortSignal
): Promise<GroupMembershipPreview> {
  return request<GroupMembershipPreview>(
    `/api/v1/organizations/${organizationId}/google-workspace/groups/members/${operation}/preview`,
    {
      method: "POST",
      body: JSON.stringify({ group_email: groupEmail, member_email: memberEmail }),
      signal
    }
  );
}

export function executeGroupMembershipChange(
  organizationId: string,
  operation: "add" | "remove",
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GroupMembershipMutationResult> {
  return request<GroupMembershipMutationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/groups/members/${operation}`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      signal
    }
  );
}

export function reconcileGroupMembershipChange(
  organizationId: string,
  operation: "add" | "remove",
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GroupMembershipReconciliationResult> {
  return request<GroupMembershipReconciliationResult>(
    `/api/v1/organizations/${organizationId}/google-workspace/groups/members/${operation}/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      signal
    }
  );
}

const GROUP_MEMBER_ROLE_PATH = "google-workspace/groups/members/role";

export function reauthenticateGroupMemberRoleChange(
  organizationId: string,
  payload: {
    group_email: string;
    member_email: string;
    target_role: GroupMemberAssignableRole;
    password: string;
  },
  signal?: AbortSignal
): Promise<GroupMemberRoleReauthentication> {
  return request<GroupMemberRoleReauthentication>(
    `/api/v1/organizations/${organizationId}/${GROUP_MEMBER_ROLE_PATH}/reauthenticate`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function previewGroupMemberRoleChange(
  organizationId: string,
  payload: {
    group_email: string;
    member_email: string;
    target_role: GroupMemberAssignableRole;
    reauthentication_token?: string | null;
  },
  signal?: AbortSignal
): Promise<GroupMemberRolePreview> {
  return request<GroupMemberRolePreview>(
    `/api/v1/organizations/${organizationId}/${GROUP_MEMBER_ROLE_PATH}/preview`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function executeGroupMemberRoleChange(
  organizationId: string,
  payload: {
    confirmation_token: string;
    target_role: GroupMemberAssignableRole;
    typed_confirmation?: string | null;
  },
  signal?: AbortSignal
): Promise<GroupMemberRoleMutationResult> {
  return request<GroupMemberRoleMutationResult>(
    `/api/v1/organizations/${organizationId}/${GROUP_MEMBER_ROLE_PATH}`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      signal
    }
  );
}

export function reconcileGroupMemberRoleChange(
  organizationId: string,
  confirmationToken: string,
  targetRole: GroupMemberAssignableRole,
  signal?: AbortSignal
): Promise<GroupMemberRoleReconciliationResult> {
  return request<GroupMemberRoleReconciliationResult>(
    `/api/v1/organizations/${organizationId}/${GROUP_MEMBER_ROLE_PATH}/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken, target_role: targetRole }),
      cache: "no-store",
      signal
    }
  );
}

export function listAssets(): Promise<Asset[]> {
  return request<Asset[]>("/api/v1/assets");
}

export function createAsset(payload: AssetCreate): Promise<Asset> {
  return request<Asset>("/api/v1/assets", {
    method: "POST",
    body: JSON.stringify(payload)
  });
}

export function listFindings(): Promise<Finding[]> {
  return request<Finding[]>("/api/v1/findings");
}

export function createFinding(payload: FindingCreate): Promise<Finding> {
  return request<Finding>("/api/v1/findings", {
    method: "POST",
    body: JSON.stringify(payload)
  });
}

// LIC-001.2 guarded single-user license changes. Every response is no-store on the server; the
// confirmation and reauthentication tokens are kept in component memory only.
const LICENSE_CHANGES_PATH = "google-workspace/users/licenses/changes";

const GROUPS_PATH = "google-workspace/groups";

export function getGoogleWorkspaceGroupChangeDomains(
  organizationId: string,
  signal?: AbortSignal
): Promise<{ eligible_domains: string[] }> {
  return request<{ eligible_domains: string[] }>(
    `/api/v1/organizations/${organizationId}/${GROUPS_PATH}/changes/domains`,
    { cache: "no-store", signal }
  );
}

export function reauthenticateGoogleWorkspaceGroupCreate(
  organizationId: string,
  payload: GoogleWorkspaceGroupCreateValues & { password: string },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserLifecycleReauthentication> {
  return request<GoogleWorkspaceUserLifecycleReauthentication>(
    `/api/v1/organizations/${organizationId}/${GROUPS_PATH}/create/reauthenticate`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function previewGoogleWorkspaceGroupCreate(
  organizationId: string,
  payload: GoogleWorkspaceGroupCreateValues & { reauthentication_token: string },
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupCreatePreview> {
  return request<GoogleWorkspaceGroupCreatePreview>(
    `/api/v1/organizations/${organizationId}/${GROUPS_PATH}/create/preview`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function executeGoogleWorkspaceGroupCreate(
  organizationId: string,
  payload: GoogleWorkspaceGroupCreateValues & {
    confirmation_token: string;
    typed_confirmation: string;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupChangeResult> {
  return request<GoogleWorkspaceGroupChangeResult>(
    `/api/v1/organizations/${organizationId}/${GROUPS_PATH}/create/execute`,
    { method: "POST", body: JSON.stringify(payload), cache: "no-store", signal }
  );
}

export function previewGoogleWorkspaceGroupUpdate(
  organizationId: string,
  payload: GoogleWorkspaceGroupUpdateValues,
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupUpdatePreview> {
  return request<GoogleWorkspaceGroupUpdatePreview>(
    `/api/v1/organizations/${organizationId}/${GROUPS_PATH}/update/preview`,
    { method: "POST", body: JSON.stringify(payload), cache: "no-store", signal }
  );
}

export function executeGoogleWorkspaceGroupUpdate(
  organizationId: string,
  payload: GoogleWorkspaceGroupUpdateValues & { confirmation_token: string },
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupChangeResult> {
  return request<GoogleWorkspaceGroupChangeResult>(
    `/api/v1/organizations/${organizationId}/${GROUPS_PATH}/update/execute`,
    { method: "POST", body: JSON.stringify(payload), cache: "no-store", signal }
  );
}

export function checkGoogleWorkspaceGroupDelete(
  organizationId: string,
  groupGoogleId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupDeleteCheck> {
  return request<GoogleWorkspaceGroupDeleteCheck>(
    `/api/v1/organizations/${organizationId}/${GROUPS_PATH}/delete/check`,
    {
      method: "POST",
      body: JSON.stringify({ group_google_id: groupGoogleId }),
      cache: "no-store",
      signal
    }
  );
}

export function reauthenticateGoogleWorkspaceGroupDelete(
  organizationId: string,
  payload: { group_google_id: string; password: string },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserLifecycleReauthentication> {
  return request<GoogleWorkspaceUserLifecycleReauthentication>(
    `/api/v1/organizations/${organizationId}/${GROUPS_PATH}/delete/reauthenticate`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function previewGoogleWorkspaceGroupDelete(
  organizationId: string,
  payload: { group_google_id: string; reauthentication_token: string },
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupDeletePreview> {
  return request<GoogleWorkspaceGroupDeletePreview>(
    `/api/v1/organizations/${organizationId}/${GROUPS_PATH}/delete/preview`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function executeGoogleWorkspaceGroupDelete(
  organizationId: string,
  payload: { group_google_id: string; confirmation_token: string; typed_confirmation: string },
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupDeleteResult> {
  return request<GoogleWorkspaceGroupDeleteResult>(
    `/api/v1/organizations/${organizationId}/${GROUPS_PATH}/delete/execute`,
    { method: "POST", body: JSON.stringify(payload), cache: "no-store", signal }
  );
}

export function reconcileGoogleWorkspaceGroupChange(
  organizationId: string,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupChangeReconciliationResult> {
  return request<GoogleWorkspaceGroupChangeReconciliationResult>(
    `/api/v1/organizations/${organizationId}/${GROUPS_PATH}/changes/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      cache: "no-store",
      signal
    }
  );
}

export function resolveUnknownGoogleWorkspaceGroupChange(
  organizationId: string,
  correlationId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceGroupChangeReconciliationResult> {
  return request<GoogleWorkspaceGroupChangeReconciliationResult>(
    `/api/v1/organizations/${organizationId}/${GROUPS_PATH}/changes/resolve-unknown`,
    {
      method: "POST",
      body: JSON.stringify({
        correlation_id: correlationId,
        typed_acknowledgement: "RESOLVE UNKNOWN"
      }),
      cache: "no-store",
      signal
    }
  );
}

export function getGoogleWorkspaceLicenseChangeCatalogue(
  organizationId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceLicenseWritableCatalogue> {
  return request<GoogleWorkspaceLicenseWritableCatalogue>(
    `/api/v1/organizations/${organizationId}/google-workspace/licenses/changes/catalogue`,
    { cache: "no-store", signal }
  );
}

export function reauthenticateGoogleWorkspaceLicenseChange(
  organizationId: string,
  payload: GoogleWorkspaceLicenseChangeIntent & { target_google_id: string; password: string },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserLifecycleReauthentication> {
  return request<GoogleWorkspaceUserLifecycleReauthentication>(
    `/api/v1/organizations/${organizationId}/${LICENSE_CHANGES_PATH}/reauthenticate`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function previewGoogleWorkspaceLicenseChange(
  organizationId: string,
  payload: GoogleWorkspaceLicenseChangeIntent & {
    target_google_id: string;
    impact_acknowledged: boolean;
    reauthentication_token: string | null;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceLicenseChangePreview> {
  return request<GoogleWorkspaceLicenseChangePreview>(
    `/api/v1/organizations/${organizationId}/${LICENSE_CHANGES_PATH}/preview`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function executeGoogleWorkspaceLicenseChange(
  organizationId: string,
  payload: GoogleWorkspaceLicenseChangeIntent & {
    confirmation_token: string;
    typed_confirmation: string | null;
    impact_acknowledged: boolean;
  },
  signal?: AbortSignal
): Promise<GoogleWorkspaceLicenseChangeResult> {
  return request<GoogleWorkspaceLicenseChangeResult>(
    `/api/v1/organizations/${organizationId}/${LICENSE_CHANGES_PATH}/execute`,
    { method: "POST", body: JSON.stringify(payload), cache: "no-store", signal }
  );
}

export function reconcileGoogleWorkspaceLicenseChange(
  organizationId: string,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceLicenseChangeReconciliationResult> {
  return request<GoogleWorkspaceLicenseChangeReconciliationResult>(
    `/api/v1/organizations/${organizationId}/${LICENSE_CHANGES_PATH}/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      cache: "no-store",
      signal
    }
  );
}

export function resolveGoogleWorkspaceLicenseChangeUnknown(
  organizationId: string,
  correlationId: string,
  typedAcknowledgement: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceLicenseChangeReconciliationResult> {
  return request<GoogleWorkspaceLicenseChangeReconciliationResult>(
    `/api/v1/organizations/${organizationId}/${LICENSE_CHANGES_PATH}/resolve-unknown`,
    {
      method: "POST",
      body: JSON.stringify({
        correlation_id: correlationId,
        typed_acknowledgement: typedAcknowledgement
      }),
      cache: "no-store",
      signal
    }
  );
}

const ORGUNIT_DELETE_PATH = "google-workspace/orgunits/delete";

export function checkGoogleWorkspaceOrgUnitDelete(
  organizationId: string,
  orgUnitId: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrgUnitDeleteCheck> {
  return request<GoogleWorkspaceOrgUnitDeleteCheck>(
    `/api/v1/organizations/${organizationId}/${ORGUNIT_DELETE_PATH}/check`,
    {
      method: "POST",
      body: JSON.stringify({ org_unit_id: orgUnitId }),
      cache: "no-store",
      signal
    }
  );
}

export function reauthenticateGoogleWorkspaceOrgUnitDelete(
  organizationId: string,
  payload: { org_unit_id: string; password: string },
  signal?: AbortSignal
): Promise<GoogleWorkspaceUserLifecycleReauthentication> {
  return request<GoogleWorkspaceUserLifecycleReauthentication>(
    `/api/v1/organizations/${organizationId}/${ORGUNIT_DELETE_PATH}/reauthenticate`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function previewGoogleWorkspaceOrgUnitDelete(
  organizationId: string,
  payload: { org_unit_id: string; reauthentication_token: string },
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrgUnitDeletePreview> {
  return request<GoogleWorkspaceOrgUnitDeletePreview>(
    `/api/v1/organizations/${organizationId}/${ORGUNIT_DELETE_PATH}/preview`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      preserveAuthOnUnauthorized: true,
      signal
    }
  );
}

export function executeGoogleWorkspaceOrgUnitDelete(
  organizationId: string,
  payload: { confirmation_token: string; typed_confirmation: string },
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrgUnitDeleteResult> {
  return request<GoogleWorkspaceOrgUnitDeleteResult>(
    `/api/v1/organizations/${organizationId}/${ORGUNIT_DELETE_PATH}/execute`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      cache: "no-store",
      signal
    }
  );
}

export function reconcileGoogleWorkspaceOrgUnitDelete(
  organizationId: string,
  confirmationToken: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrgUnitDeleteReconciliationResult> {
  return request<GoogleWorkspaceOrgUnitDeleteReconciliationResult>(
    `/api/v1/organizations/${organizationId}/${ORGUNIT_DELETE_PATH}/reconcile`,
    {
      method: "POST",
      body: JSON.stringify({ confirmation_token: confirmationToken }),
      cache: "no-store",
      signal
    }
  );
}

export function resolveGoogleWorkspaceOrgUnitDeleteUnknown(
  organizationId: string,
  correlationId: string,
  typedAcknowledgement: string,
  signal?: AbortSignal
): Promise<GoogleWorkspaceOrgUnitDeleteReconciliationResult> {
  return request<GoogleWorkspaceOrgUnitDeleteReconciliationResult>(
    `/api/v1/organizations/${organizationId}/${ORGUNIT_DELETE_PATH}/resolve-unknown`,
    {
      method: "POST",
      body: JSON.stringify({
        correlation_id: correlationId,
        typed_acknowledgement: typedAcknowledgement
      }),
      cache: "no-store",
      signal
    }
  );
}
