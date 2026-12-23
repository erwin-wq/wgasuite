from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import (
    get_active_customer_ids_for_user,
    get_current_session_binding,
    get_current_user,
    is_platform_user,
    require_customer_admin_access,
    require_customer_connector_operation_access,
    require_customer_read_access,
    require_customer_write_access,
    require_platform_admin,
)
from app.connectors import MockGoogleWorkspaceConnector, list_google_workspace_checks
from app.connectors.google_workspace_credentials import FileCredentialProvider
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
)
from app.core.config import get_settings
from app.db.session import get_db
from app.models import (
    Assessment,
    Asset,
    AuditEvent,
    ConnectorConfig,
    Customer,
    CustomerMembership,
    DreadScore,
    Finding,
    GoogleWorkspaceUserUpdateConfirmation,
    HistoricalOrganizationAnchor,
    Organization,
    ScanRun,
    User,
)
from app.schemas.assessment import AssessmentCreate, AssessmentRead
from app.schemas.asset import AssetCreate, AssetRead
from app.schemas.audit_event import AuditEventRead
from app.schemas.auth import LoginRequest, TokenResponse, UserRead
from app.schemas.connector_config import (
    ConnectorConfigCreate,
    ConnectorConfigRead,
    ConnectorConfigTestRead,
    ConnectorConfigUpdate,
    ConnectorCredentialRead,
    ExternalCredentialReference,
)
from app.schemas.customer import CustomerCreate, CustomerRead, CustomerUpdate
from app.schemas.customer_membership import (
    CustomerMembershipCreate,
    CustomerMembershipRead,
    CustomerMembershipUpdate,
    UserCustomerMembershipRead,
)
from app.schemas.finding import FindingCreate, FindingRead, FindingUpdate
from app.schemas.google_workspace_admin_role import (
    GoogleWorkspaceAdminAssignmentUserRead,
    GoogleWorkspaceAdminPrincipalRead,
    GoogleWorkspaceAdminResourceReferenceRequest,
    GoogleWorkspaceAdminRoleDetailRead,
    GoogleWorkspaceAdminRoleInventoryRead,
    GoogleWorkspaceAdminRoleRead,
    GoogleWorkspacePrivilegeCatalogRead,
    GoogleWorkspacePrivilegeRead,
    GoogleWorkspaceRoleAssignmentDetailRead,
    GoogleWorkspaceRoleAssignmentPrincipalRead,
    GoogleWorkspaceRoleAssignmentRead,
    GoogleWorkspaceRolePrivilegeRead,
    GoogleWorkspaceUserAdminRoleRequest,
    GoogleWorkspaceUserRoleAssignmentInventoryRead,
    GoogleWorkspaceUserRoleAssignmentRead,
)
from app.schemas.google_workspace_check import GoogleWorkspaceCheckRead
from app.schemas.google_workspace_delegate import (
    GmailDelegateChangePreviewRead,
    GmailDelegateChangePreviewRequest,
    GmailDelegateListRead,
    GmailDelegateListRequest,
    GmailDelegateMutationRead,
    GmailDelegateMutationRequest,
    GmailDelegateRead,
    GmailDelegateReconciliationRead,
)
from app.schemas.google_workspace_domain import (
    GoogleWorkspaceDomainAliasDetailRead,
    GoogleWorkspaceDomainAliasRead,
    GoogleWorkspaceDomainDetailRead,
    GoogleWorkspaceDomainInventoryRead,
    GoogleWorkspaceDomainRead,
    GoogleWorkspaceDomainReferenceRequest,
)
from app.schemas.google_workspace_group import (
    GoogleWorkspaceGroupRead,
    GroupMemberListRead,
    GroupMemberListRequest,
    GroupMemberRead,
    GroupMemberRoleMutationRead,
    GroupMemberRoleMutationRequest,
    GroupMemberRolePreviewRead,
    GroupMemberRolePreviewRequest,
    GroupMemberRoleReauthenticateRead,
    GroupMemberRoleReauthenticateRequest,
    GroupMemberRoleReconciliationRead,
    GroupMemberRoleReconciliationRequest,
    GroupMembershipMutationRead,
    GroupMembershipMutationRequest,
    GroupMembershipPreviewRead,
    GroupMembershipPreviewRequest,
    GroupMembershipReconciliationRead,
    GroupReferenceRequest,
    GroupSearchRead,
    GroupSearchRequest,
)
from app.schemas.google_workspace_group_alias import (
    GroupAliasInventoryRead,
    GroupAliasInventoryRequest,
    GroupAliasMutationRead,
    GroupAliasMutationRequest,
    GroupAliasPreviewRead,
    GroupAliasPreviewRequest,
    GroupAliasReconciliationRead,
    GroupAliasReconciliationRequest,
    GroupAliasUnknownResolutionRequest,
)
from app.schemas.google_workspace_orgunit import (
    OrganizationalUnitCreatePreviewRead,
    OrganizationalUnitCreatePreviewRequest,
    OrganizationalUnitCreateRead,
    OrganizationalUnitCreateReconciliationRead,
    OrganizationalUnitCreateRequest,
    OrganizationalUnitDescriptionPreviewRead,
    OrganizationalUnitDescriptionPreviewRequest,
    OrganizationalUnitDescriptionReconciliationRead,
    OrganizationalUnitDescriptionUpdateRead,
    OrganizationalUnitDescriptionUpdateRequest,
    OrganizationalUnitHierarchyRead,
    OrganizationalUnitRead,
    OrganizationalUnitReferenceRequest,
    OrganizationalUnitTreeNodeRead,
)
from app.schemas.google_workspace_user import (
    GoogleWorkspaceUserIdentityRequest,
    GoogleWorkspaceUserLookupRequest,
    GoogleWorkspaceUserRead,
)
from app.schemas.google_workspace_user_alias import (
    UserAliasInventoryRead,
    UserAliasInventoryRequest,
    UserAliasMutationRead,
    UserAliasMutationRequest,
    UserAliasPreviewRead,
    UserAliasPreviewRequest,
    UserAliasReconciliationRead,
    UserAliasReconciliationRequest,
)
from app.schemas.google_workspace_user_creation import (
    GoogleWorkspaceUserCreationPreviewRead,
    GoogleWorkspaceUserCreationPreviewRequest,
    GoogleWorkspaceUserCreationRead,
    GoogleWorkspaceUserCreationReconciliationRead,
    GoogleWorkspaceUserCreationRequest,
)
from app.schemas.google_workspace_user_directory import (
    GoogleWorkspaceDirectoryUserRead,
    GoogleWorkspaceUserDirectoryRead,
    GoogleWorkspaceUserDirectoryRequest,
)
from app.schemas.google_workspace_user_group_membership import (
    UserDirectGroupMembershipRead,
    UserGroupMembershipListRead,
    UserGroupMembershipListRequest,
)
from app.schemas.google_workspace_user_orgunit import (
    UserOrgUnitMovePreviewRead,
    UserOrgUnitMovePreviewRequest,
    UserOrgUnitMoveRead,
    UserOrgUnitMoveReconciliationRead,
    UserOrgUnitMoveRequest,
)
from app.schemas.google_workspace_user_password import (
    UserPasswordMutationRead,
    UserPasswordPreviewRead,
    UserPasswordPreviewRequest,
    UserPasswordReauthenticateRead,
    UserPasswordReauthenticateRequest,
    UserPasswordReconciliationRead,
    UserPasswordReconciliationRequest,
    UserPasswordResetRequest,
    UserPasswordSettingRequest,
    UserPasswordUnknownResolutionRead,
    UserPasswordUnknownResolutionRequest,
)
from app.schemas.google_workspace_user_status import (
    UserStatusMutationRead,
    UserStatusMutationRequest,
    UserStatusPreviewRead,
    UserStatusPreviewRequest,
    UserStatusReconciliationRead,
)
from app.schemas.google_workspace_user_update import (
    GoogleWorkspaceUserProfileMutationRead,
    GoogleWorkspaceUserProfileMutationRequest,
    GoogleWorkspaceUserProfilePreviewRead,
    GoogleWorkspaceUserProfilePreviewRequest,
    GoogleWorkspaceUserRenamePreviewRead,
    GoogleWorkspaceUserRenamePreviewRequest,
    GoogleWorkspaceUserRenameRead,
    GoogleWorkspaceUserRenameRequest,
    GoogleWorkspaceUserUpdateReconciliationRead,
    GoogleWorkspaceUserUpdateReconciliationRequest,
)
from app.schemas.organization import OrganizationCreate, OrganizationRead
from app.schemas.platform_admin import (
    PlatformAdminAuditEventSummary,
    PlatformAdminConnectorSummary,
    PlatformAdminCustomerSummary,
    PlatformAdminOverview,
    PlatformAdminScanRunSummary,
    PlatformAdminTotals,
)
from app.schemas.report import AssessmentReportRead, RiskLevelCounts
from app.schemas.scan_run import ScanRunRead
from app.schemas.workspace_connection_replacement import (
    WorkspaceConnectionCandidateCapabilityRequest,
    WorkspaceConnectionCandidateCreate,
    WorkspaceConnectionCandidateExternalCredentialRequest,
    WorkspaceConnectionCandidatePromoteRequest,
    WorkspaceConnectionCandidateRead,
    WorkspaceConnectionCandidateRevisionRequest,
    WorkspaceConnectionCandidateUpdate,
)
from app.schemas.workspace_onboarding import (
    WorkspaceOnboardingActivationRead,
    WorkspaceOnboardingDraftCreate,
    WorkspaceOnboardingDraftRead,
    WorkspaceOnboardingDraftUpdate,
    WorkspaceOnboardingExternalCredentialRequest,
    WorkspaceOnboardingManifestRead,
    WorkspaceOnboardingRevisionRequest,
    WorkspaceOnboardingVerificationRead,
)
from app.schemas.workspace_tenant import (
    WorkspaceTenantCapabilityEvidenceRead,
    WorkspaceTenantCapabilityVerifyRequest,
    WorkspaceTenantDisconnectRequest,
    WorkspaceTenantLifecycleOperationRead,
    WorkspaceTenantRead,
    WorkspaceTenantTransitionRequest,
)
from app.schemas.workspace_tenant_removal import (
    WorkspaceTenantReauthenticateRead,
    WorkspaceTenantReauthenticateRequest,
    WorkspaceTenantRemovalApprovalRead,
    WorkspaceTenantRemovalApprovalRequest,
    WorkspaceTenantRemovalExecuteRequest,
    WorkspaceTenantRemovalPlanRead,
    WorkspaceTenantRemovalPlanRequest,
    WorkspaceTenantRemovalReceiptRead,
)
from app.services.audit import record_audit_event
from app.services.dread import calculate_dread_score
from app.services.google_workspace_admin_roles import GoogleWorkspaceAdminRoles
from app.services.google_workspace_connection import (
    CONNECTION_CRITICAL_FIELDS,
    GoogleWorkspaceConnectionTester,
    invalidate_connection_result,
)
from app.services.google_workspace_credential_import import (
    CredentialImportError,
    GoogleWorkspaceCredentialImporter,
    ManagedCredentialStore,
)
from app.services.google_workspace_domains import GoogleWorkspaceDomains
from app.services.google_workspace_gmail_delegation import (
    DelegateOperation,
    GmailDelegateMutationAmbiguousError,
    GmailDelegateReconciliationError,
    GoogleWorkspaceGmailDelegationReconciliationService,
    GoogleWorkspaceGmailDelegationService,
)
from app.services.google_workspace_group_alias import (
    GoogleWorkspaceGroupAliasService,
    GroupAliasAmbiguousError,
)
from app.services.google_workspace_group_member_role import (
    GoogleWorkspaceGroupMemberRoleService,
    GroupMemberRoleAmbiguousError,
    GroupMemberRoleReconciliationError,
)
from app.services.google_workspace_groups import (
    GoogleWorkspaceGroupReconciliationService,
    GoogleWorkspaceGroupsService,
    GroupMembershipMutationAmbiguousError,
    GroupMembershipOperation,
    GroupMembershipReconciliationError,
)
from app.services.google_workspace_mutation_safety import (
    confirmation_token_digest,
    mutation_audit_metadata,
)
from app.services.google_workspace_orgunit_creation import (
    GoogleWorkspaceOrgUnitCreationReconciliationService,
    GoogleWorkspaceOrgUnitCreationService,
    OrgUnitCreateAmbiguousError,
    OrgUnitCreateReconciliationError,
)
from app.services.google_workspace_orgunit_description import (
    GoogleWorkspaceOrgUnitDescriptionReconciliationService,
    GoogleWorkspaceOrgUnitDescriptionService,
    OrgUnitDescriptionAmbiguousError,
    OrgUnitDescriptionReconciliationError,
)
from app.services.google_workspace_orgunits import (
    GoogleWorkspaceOrganizationalUnits,
    OrganizationalUnit,
    OrganizationalUnitTreeNode,
)
from app.services.google_workspace_user_alias import (
    GoogleWorkspaceUserAliasService,
    UserAliasAmbiguousError,
)
from app.services.google_workspace_user_creation import (
    GoogleWorkspaceUserCreationReconciliationService,
    GoogleWorkspaceUserCreationService,
    UserCreationAmbiguousError,
    UserCreationReconciliationError,
)
from app.services.google_workspace_user_directory import GoogleWorkspaceUserDirectory
from app.services.google_workspace_user_group_memberships import (
    GoogleWorkspaceUserGroupMemberships,
)
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookup
from app.services.google_workspace_user_orgunit import (
    GoogleWorkspaceUserOrgUnitReconciliationService,
    GoogleWorkspaceUserOrgUnitService,
    UserOrgUnitMutationAmbiguousError,
    UserOrgUnitReconciliationError,
    move_admin_coverage_audit_metadata,
)
from app.services.google_workspace_user_password import (
    GoogleWorkspaceUserPasswordService,
    UserPasswordAmbiguousError,
)
from app.services.google_workspace_user_status import (
    GoogleWorkspaceUserStatusReconciliationService,
    GoogleWorkspaceUserStatusService,
    UserStatusMutationAmbiguousError,
    UserStatusOperation,
    UserStatusReconciliationError,
)
from app.services.google_workspace_user_update import (
    GoogleWorkspaceUserUpdateService,
    UserUpdateAmbiguousError,
)
from app.services.passwords import verify_password
from app.services.tokens import encode_access_token
from app.services.workspace_connection_replacement import (
    ReplacementError,
    WorkspaceConnectionReplacementService,
)
from app.services.workspace_onboarding import (
    OnboardingError,
    WorkspaceOnboardingService,
    onboarding_manifest,
)
from app.services.workspace_tenant_diagnostics import (
    DiagnosticError,
    WorkspaceTenantDiagnostics,
)
from app.services.workspace_tenant_lifecycle import (
    LifecycleError,
    WorkspaceTenantLifecycleService,
)
from app.services.workspace_tenant_removal import (
    TenantRemovalError,
    WorkspaceTenantRemovalService,
)
from app.services.workspace_tenants import WorkspaceTenantInventory

api_router = APIRouter()
DbSession = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
CurrentPlatformAdmin = Annotated[User, Depends(require_platform_admin)]
CurrentSessionBinding = Annotated[str, Depends(get_current_session_binding)]


def get_customer_or_404(db: Session, customer_id: UUID) -> Customer:
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found.",
        )
    return customer


def get_organization_or_404(db: Session, organization_id: UUID) -> Organization:
    organization = db.get(Organization, organization_id)
    if organization is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found.",
        )
    return organization


def get_assessment_or_404(db: Session, assessment_id: UUID) -> Assessment:
    assessment = db.get(Assessment, assessment_id)
    if assessment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Assessment not found.",
        )
    return assessment


def get_asset_or_404(db: Session, asset_id: UUID) -> Asset:
    asset = db.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Asset not found.",
        )
    return asset


def get_finding_or_404(db: Session, finding_id: UUID) -> Finding:
    statement = (
        select(Finding).where(Finding.id == finding_id).options(selectinload(Finding.dread_score))
    )
    finding = db.scalar(statement)
    if finding is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Finding not found.",
        )
    return finding


def get_scan_run_or_404(db: Session, scan_run_id: UUID) -> ScanRun:
    scan_run = db.get(ScanRun, scan_run_id)
    if scan_run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Scan run not found.",
        )
    return scan_run


def get_connector_config_or_404(db: Session, connector_config_id: UUID) -> ConnectorConfig:
    connector_config = db.get(ConnectorConfig, connector_config_id)
    if connector_config is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Connector config not found.",
        )
    return connector_config


def get_customer_membership_or_404(db: Session, membership_id: UUID) -> CustomerMembership:
    membership = db.get(CustomerMembership, membership_id)
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer membership not found.",
        )
    return membership


def build_user_read(db: Session, user: User) -> UserRead:
    statement = (
        select(CustomerMembership)
        .where(CustomerMembership.user_id == user.id)
        .options(selectinload(CustomerMembership.customer))
        .order_by(CustomerMembership.created_at.desc())
    )
    memberships = [
        UserCustomerMembershipRead(
            customer_id=membership.customer_id,
            customer_name=membership.customer.name,
            role=membership.role,
            is_active=membership.is_active,
        )
        for membership in db.scalars(statement).all()
    ]
    return UserRead(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        is_active=user.is_active,
        created_at=user.created_at,
        customer_memberships=memberships,
    )


def scoped_customer_ids(current_user: User) -> list[UUID]:
    return list(get_active_customer_ids_for_user(current_user))


def effective_audit_limit(limit: int) -> int:
    return min(limit, 200)


def require_audit_events_read_access(
    current_user: User,
    customer_id: UUID | None,
) -> None:
    if is_platform_user(current_user):
        return
    require_customer_admin_access(current_user, customer_id)


def record_platform_audit_event(
    db: Session,
    current_user: User,
    action: str,
    object_type: str,
    object_id: str | UUID | None = None,
    customer_id: UUID | None = None,
    outcome: str = "success",
    reason: str | None = None,
    metadata: dict[str, object] | None = None,
) -> None:
    if not is_platform_user(current_user):
        return

    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=object_type,
        object_id=object_id,
        customer_id=customer_id,
        outcome=outcome,
        reason=reason,
        metadata=metadata,
    )


def count_rows(db: Session, model: type) -> int:
    return db.scalar(select(func.count()).select_from(model)) or 0


def require_organization_read_access(current_user: User, organization: Organization) -> None:
    require_customer_read_access(current_user, organization.customer_id)


def require_organization_write_access(current_user: User, organization: Organization) -> None:
    require_customer_write_access(current_user, organization.customer_id)


def require_assessment_read_access(current_user: User, assessment: Assessment) -> None:
    if assessment.organization is not None:
        require_organization_read_access(current_user, assessment.organization)
        return
    if assessment.historical_organization is None:
        raise HTTPException(status_code=409, detail="Assessment ownership is unavailable.")
    require_customer_read_access(current_user, assessment.historical_organization.customer_id)


def require_assessment_write_access(current_user: User, assessment: Assessment) -> None:
    if assessment.organization is None:
        raise HTTPException(
            status_code=409,
            detail="Historical assessments are read-only after Organization removal.",
        )
    require_organization_write_access(current_user, assessment.organization)


def require_asset_read_access(current_user: User, asset: Asset) -> None:
    if asset.organization is not None:
        require_organization_read_access(current_user, asset.organization)
        return
    if asset.historical_organization is None:
        raise HTTPException(status_code=409, detail="Asset ownership is unavailable.")
    require_customer_read_access(current_user, asset.historical_organization.customer_id)


def require_asset_write_access(current_user: User, asset: Asset) -> None:
    if asset.organization is None:
        raise HTTPException(
            status_code=409,
            detail="Historical assets are read-only after Organization removal.",
        )
    require_organization_write_access(current_user, asset.organization)


def require_finding_read_access(current_user: User, finding: Finding) -> None:
    require_assessment_read_access(current_user, finding.assessment)


def require_finding_write_access(current_user: User, finding: Finding) -> None:
    require_assessment_write_access(current_user, finding.assessment)


def require_connector_config_read_access(
    current_user: User,
    connector_config: ConnectorConfig,
) -> None:
    require_organization_read_access(current_user, connector_config.organization)


def require_connector_config_write_access(
    current_user: User,
    connector_config: ConnectorConfig,
) -> None:
    require_organization_write_access(current_user, connector_config.organization)


def require_connector_config_admin_access(
    current_user: User,
    connector_config: ConnectorConfig,
) -> None:
    require_customer_admin_access(current_user, connector_config.organization.customer_id)


def require_connector_config_operation_access(
    current_user: User,
    connector_config: ConnectorConfig,
) -> None:
    require_customer_connector_operation_access(
        current_user,
        connector_config.organization.customer_id,
    )


def require_scan_run_read_access(
    db: Session,
    current_user: User,
    scan_run: ScanRun,
) -> None:
    assessment = get_assessment_or_404(db, scan_run.assessment_id)
    require_assessment_read_access(current_user, assessment)


def validate_asset_scope(
    db: Session,
    asset_id: UUID | None,
    assessment: Assessment,
) -> Asset | None:
    if asset_id is None:
        return None

    asset = get_asset_or_404(db, asset_id)
    if asset.organization_id != assessment.organization_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Asset must belong to the same organization as the assessment.",
        )
    return asset


def apply_dread_score(score: DreadScore, values: dict[str, int]) -> None:
    for field, value in values.items():
        setattr(score, field, value)

    current_values = {
        "damage": score.damage,
        "reproducibility": score.reproducibility,
        "exploitability": score.exploitability,
        "affected_users": score.affected_users,
        "discoverability": score.discoverability,
    }
    total_score, risk_level = calculate_dread_score(current_values)
    score.total_score = total_score
    score.risk_level = risk_level


def get_or_create_google_workspace_asset(db: Session, assessment: Assessment) -> Asset:
    statement = select(Asset).where(
        Asset.organization_id == assessment.organization_id,
        Asset.name == "Google Workspace Tenant",
    )
    asset = db.scalar(statement)
    if asset is not None:
        return asset

    asset = Asset(
        organization_id=assessment.organization_id,
        name="Google Workspace Tenant",
        asset_type="SaaS Platform",
        identifier="google-workspace-mock",
        description="Demo asset created by the mock Google Workspace scan.",
    )
    db.add(asset)
    db.flush()
    return asset


@api_router.post("/auth/login", response_model=TokenResponse, tags=["auth"])
def login(payload: LoginRequest, db: DbSession) -> TokenResponse:
    user = db.scalar(select(User).where(User.email == payload.email.strip().lower()))
    if (
        user is None
        or not user.is_active
        or not verify_password(payload.password, user.hashed_password)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    settings = get_settings()
    access_token = encode_access_token(
        subject=str(user.id),
        secret_key=settings.auth_secret_key.get_secret_value(),
        expires_minutes=settings.auth_token_expires_minutes,
        extra_claims={"email": user.email, "role": user.role},
    )
    return TokenResponse(access_token=access_token)


@api_router.get("/auth/me", response_model=UserRead, tags=["auth"])
def get_me(current_user: CurrentUser, db: DbSession) -> UserRead:
    return build_user_read(db, current_user)


@api_router.get(
    "/platform-admin/overview",
    response_model=PlatformAdminOverview,
    tags=["platform-admin"],
)
def get_platform_admin_overview(
    db: DbSession,
    current_user: CurrentUser,
) -> PlatformAdminOverview:
    if not is_platform_user(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform admin or support role required.",
        )

    customer_name_by_id = {
        customer.id: customer.name
        for customer in db.scalars(select(Customer).order_by(Customer.name.asc())).all()
    }
    customer_summaries: list[PlatformAdminCustomerSummary] = []
    for customer in db.scalars(select(Customer).order_by(Customer.name.asc())).all():
        organization_count = (
            db.scalar(
                select(func.count())
                .select_from(Organization)
                .where(Organization.customer_id == customer.id)
            )
            or 0
        )
        connector_config_count = (
            db.scalar(
                select(func.count())
                .select_from(ConnectorConfig)
                .join(Organization, ConnectorConfig.organization_id == Organization.id)
                .where(Organization.customer_id == customer.id)
            )
            or 0
        )
        last_scan_run_at = db.scalar(
            select(func.max(ScanRun.started_at))
            .select_from(ScanRun)
            .join(Assessment, ScanRun.assessment_id == Assessment.id)
            .join(Organization, Assessment.organization_id == Organization.id)
            .where(Organization.customer_id == customer.id)
        )
        last_audit_event_at = db.scalar(
            select(func.max(AuditEvent.created_at)).where(AuditEvent.customer_id == customer.id)
        )
        customer_summaries.append(
            PlatformAdminCustomerSummary(
                id=customer.id,
                name=customer.name,
                slug=customer.slug,
                status=customer.status,
                organization_count=organization_count,
                connector_config_count=connector_config_count,
                last_scan_run_at=last_scan_run_at,
                last_audit_event_at=last_audit_event_at,
            )
        )

    connector_configs = list(
        db.scalars(
            select(ConnectorConfig)
            .options(selectinload(ConnectorConfig.organization).selectinload(Organization.customer))
            .order_by(ConnectorConfig.updated_at.desc())
        ).all()
    )
    connector_summaries = [
        PlatformAdminConnectorSummary(
            id=connector_config.id,
            customer_id=connector_config.organization.customer_id,
            customer_name=(
                connector_config.organization.customer.name
                if connector_config.organization.customer is not None
                else None
            ),
            organization_id=connector_config.organization_id,
            organization_name=connector_config.organization.name,
            connector_type=connector_config.connector_type,
            status=connector_config.status,
            auth_method=connector_config.auth_method,
            primary_domain=connector_config.primary_domain,
            last_tested_at=connector_config.last_tested_at,
            last_error=connector_config.last_error,
        )
        for connector_config in connector_configs
    ]

    recent_scan_runs = list(
        db.scalars(
            select(ScanRun)
            .options(
                selectinload(ScanRun.assessment)
                .selectinload(Assessment.organization)
                .selectinload(Organization.customer)
            )
            .order_by(ScanRun.started_at.desc())
            .limit(10)
        ).all()
    )
    scan_run_summaries = [
        PlatformAdminScanRunSummary(
            id=scan_run.id,
            customer_id=scan_run.assessment.organization.customer_id,
            customer_name=(
                scan_run.assessment.organization.customer.name
                if scan_run.assessment.organization.customer is not None
                else None
            ),
            organization_id=scan_run.assessment.organization_id,
            organization_name=scan_run.assessment.organization.name,
            assessment_id=scan_run.assessment_id,
            assessment_title=scan_run.assessment.title,
            connector_type=scan_run.connector_type,
            status=scan_run.status,
            findings_created=scan_run.findings_created,
            started_at=scan_run.started_at,
            completed_at=scan_run.completed_at,
            summary=scan_run.summary,
        )
        for scan_run in recent_scan_runs
    ]

    recent_audit_events = list(
        db.scalars(select(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(10)).all()
    )
    audit_event_summaries = [
        PlatformAdminAuditEventSummary(
            id=audit_event.id,
            created_at=audit_event.created_at,
            actor_email=audit_event.actor_email,
            actor_role=audit_event.actor_role,
            customer_id=audit_event.customer_id,
            customer_name=(
                customer_name_by_id.get(audit_event.customer_id)
                if audit_event.customer_id is not None
                else None
            ),
            action=audit_event.action,
            object_type=audit_event.object_type,
            object_id=audit_event.object_id,
            outcome=audit_event.outcome,
        )
        for audit_event in recent_audit_events
    ]

    return PlatformAdminOverview(
        totals=PlatformAdminTotals(
            customers_count=count_rows(db, Customer),
            organizations_count=count_rows(db, Organization),
            assessments_count=count_rows(db, Assessment),
            connector_configs_count=count_rows(db, ConnectorConfig),
            scan_runs_count=count_rows(db, ScanRun),
            audit_events_count=count_rows(db, AuditEvent),
        ),
        customers=customer_summaries,
        connector_configs=connector_summaries,
        recent_scan_runs=scan_run_summaries,
        recent_audit_events=audit_event_summaries,
    )


@api_router.get(
    "/connectors/google-workspace/checks",
    response_model=list[GoogleWorkspaceCheckRead],
    tags=["connectors"],
    dependencies=[Depends(get_current_user)],
)
def list_google_workspace_check_catalog() -> list[dict[str, object]]:
    return [check.as_dict() for check in list_google_workspace_checks()]


@api_router.get(
    "/audit-events",
    response_model=list[AuditEventRead],
    tags=["audit-events"],
)
def list_audit_events(
    db: DbSession,
    current_user: CurrentUser,
    customer_id: UUID | None = None,
    action: str | None = None,
    object_type: str | None = None,
    limit: int = Query(default=50, ge=1),
) -> list[AuditEvent]:
    require_audit_events_read_access(current_user, customer_id)

    statement = select(AuditEvent).order_by(AuditEvent.created_at.desc())
    if customer_id is not None:
        statement = statement.where(AuditEvent.customer_id == customer_id)
    if action is not None:
        statement = statement.where(AuditEvent.action == action)
    if object_type is not None:
        statement = statement.where(AuditEvent.object_type == object_type)

    statement = statement.limit(effective_audit_limit(limit))
    return list(db.scalars(statement).all())


@api_router.post(
    "/customers",
    response_model=CustomerRead,
    status_code=status.HTTP_201_CREATED,
    tags=["customers"],
)
def create_customer(
    payload: CustomerCreate,
    db: DbSession,
    _current_admin: CurrentPlatformAdmin,
) -> Customer:
    existing = db.scalar(select(Customer).where(Customer.slug == payload.slug))
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Customer with this slug already exists.",
        )

    customer = Customer(**payload.model_dump())
    db.add(customer)
    db.commit()
    db.refresh(customer)
    return customer


@api_router.get(
    "/customers",
    response_model=list[CustomerRead],
    tags=["customers"],
)
def list_customers(db: DbSession, current_user: CurrentUser) -> list[Customer]:
    statement = select(Customer).order_by(Customer.created_at.desc())
    if not is_platform_user(current_user):
        statement = statement.where(Customer.id.in_(scoped_customer_ids(current_user)))
    return list(db.scalars(statement).all())


@api_router.get(
    "/customers/{customer_id}",
    response_model=CustomerRead,
    tags=["customers"],
)
def get_customer(customer_id: UUID, db: DbSession, current_user: CurrentUser) -> Customer:
    customer = get_customer_or_404(db, customer_id)
    try:
        require_customer_read_access(current_user, customer.id)
    except HTTPException as exc:
        record_audit_event(
            db=db,
            actor=current_user,
            action="access.denied",
            object_type="customer",
            object_id=customer.id,
            customer_id=customer.id,
            outcome="denied",
            reason=str(exc.detail),
            metadata={"endpoint": "GET /api/v1/customers/{customer_id}"},
        )
        raise

    record_platform_audit_event(
        db=db,
        current_user=current_user,
        action="customer.viewed",
        object_type="customer",
        object_id=customer.id,
        customer_id=customer.id,
    )
    return customer


@api_router.get(
    "/customers/{customer_id}/audit-events",
    response_model=list[AuditEventRead],
    tags=["audit-events"],
)
def list_customer_audit_events(
    customer_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
    action: str | None = None,
    object_type: str | None = None,
    limit: int = Query(default=50, ge=1),
) -> list[AuditEvent]:
    get_customer_or_404(db, customer_id)
    require_audit_events_read_access(current_user, customer_id)

    statement = (
        select(AuditEvent)
        .where(AuditEvent.customer_id == customer_id)
        .order_by(AuditEvent.created_at.desc())
    )
    if action is not None:
        statement = statement.where(AuditEvent.action == action)
    if object_type is not None:
        statement = statement.where(AuditEvent.object_type == object_type)

    statement = statement.limit(effective_audit_limit(limit))
    return list(db.scalars(statement).all())


@api_router.patch(
    "/customers/{customer_id}",
    response_model=CustomerRead,
    tags=["customers"],
)
def update_customer(
    customer_id: UUID,
    payload: CustomerUpdate,
    db: DbSession,
    current_user: CurrentUser,
) -> Customer:
    customer = get_customer_or_404(db, customer_id)
    require_customer_admin_access(current_user, customer.id)
    update_data = payload.model_dump(exclude_unset=True)

    if "slug" in update_data and update_data["slug"] != customer.slug:
        existing = db.scalar(select(Customer).where(Customer.slug == update_data["slug"]))
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Customer with this slug already exists.",
            )

    for field, value in update_data.items():
        setattr(customer, field, value)

    db.add(customer)
    db.commit()
    db.refresh(customer)
    return customer


@api_router.get(
    "/customers/{customer_id}/memberships",
    response_model=list[CustomerMembershipRead],
    tags=["customer-memberships"],
)
def list_customer_memberships(
    customer_id: UUID,
    db: DbSession,
    _current_admin: CurrentPlatformAdmin,
) -> list[CustomerMembership]:
    get_customer_or_404(db, customer_id)
    statement = (
        select(CustomerMembership)
        .where(CustomerMembership.customer_id == customer_id)
        .order_by(CustomerMembership.created_at.desc())
    )
    return list(db.scalars(statement).all())


@api_router.post(
    "/customers/{customer_id}/memberships",
    response_model=CustomerMembershipRead,
    status_code=status.HTTP_201_CREATED,
    tags=["customer-memberships"],
)
def upsert_customer_membership(
    customer_id: UUID,
    payload: CustomerMembershipCreate,
    db: DbSession,
    _current_admin: CurrentPlatformAdmin,
) -> CustomerMembership:
    get_customer_or_404(db, customer_id)
    user = db.scalar(select(User).where(User.email == payload.user_email.strip().lower()))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )

    statement = select(CustomerMembership).where(
        CustomerMembership.user_id == user.id,
        CustomerMembership.customer_id == customer_id,
    )
    membership = db.scalar(statement)
    if membership is None:
        membership = CustomerMembership(
            user_id=user.id,
            customer_id=customer_id,
            role=payload.role,
            is_active=payload.is_active,
        )
    else:
        membership.role = payload.role
        membership.is_active = payload.is_active

    db.add(membership)
    db.commit()
    db.refresh(membership)
    return membership


@api_router.patch(
    "/customer-memberships/{membership_id}",
    response_model=CustomerMembershipRead,
    tags=["customer-memberships"],
)
def update_customer_membership(
    membership_id: UUID,
    payload: CustomerMembershipUpdate,
    db: DbSession,
    _current_admin: CurrentPlatformAdmin,
) -> CustomerMembership:
    membership = get_customer_membership_or_404(db, membership_id)
    update_data = payload.model_dump(exclude_unset=True)

    for field, value in update_data.items():
        setattr(membership, field, value)

    db.add(membership)
    db.commit()
    db.refresh(membership)
    return membership


@api_router.post(
    "/organizations",
    response_model=OrganizationRead,
    status_code=status.HTTP_201_CREATED,
    tags=["organizations"],
)
def create_organization(
    payload: OrganizationCreate,
    db: DbSession,
    current_user: CurrentUser,
) -> Organization:
    if payload.customer_id is not None:
        get_customer_or_404(db, payload.customer_id)
    require_customer_write_access(current_user, payload.customer_id)

    existing = db.scalar(select(Organization).where(Organization.name == payload.name))
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Organization with this name already exists.",
        )

    organization = Organization(**payload.model_dump())
    db.add(organization)
    db.commit()
    db.refresh(organization)
    return organization


@api_router.get(
    "/organizations",
    response_model=list[OrganizationRead],
    tags=["organizations"],
)
def list_organizations(db: DbSession, current_user: CurrentUser) -> list[Organization]:
    statement = select(Organization).order_by(Organization.created_at.desc())
    if not is_platform_user(current_user):
        statement = statement.where(Organization.customer_id.in_(scoped_customer_ids(current_user)))
    return list(db.scalars(statement).all())


@api_router.get(
    "/organizations/{organization_id}",
    response_model=OrganizationRead,
    tags=["organizations"],
)
def get_organization(
    organization_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> Organization:
    organization = get_organization_or_404(db, organization_id)
    require_organization_read_access(current_user, organization)
    return organization


@api_router.get(
    "/workspace-tenants",
    response_model=list[WorkspaceTenantRead],
    tags=["workspace-tenants"],
)
def list_workspace_tenants(
    db: DbSession,
    current_user: CurrentUser,
) -> list[WorkspaceTenantRead]:
    return WorkspaceTenantInventory(db).list_for_actor(current_user)


@api_router.get(
    "/workspace-tenants/{tenant_id}",
    response_model=WorkspaceTenantRead,
    tags=["workspace-tenants"],
)
def get_workspace_tenant(
    tenant_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceTenantRead:
    tenant = WorkspaceTenantInventory(db).get_for_actor(current_user, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Workspace tenant not found.")
    return tenant


def _lifecycle_error(error: LifecycleError) -> HTTPException:
    return HTTPException(
        status_code=error.status_code,
        detail={"code": error.code, "message": error.message},
    )


@api_router.post(
    "/workspace-tenants/{tenant_id}/disable",
    response_model=WorkspaceTenantLifecycleOperationRead,
    tags=["workspace-tenants"],
)
def disable_workspace_tenant(
    tenant_id: UUID,
    payload: WorkspaceTenantTransitionRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceTenantLifecycleOperationRead:
    try:
        return WorkspaceTenantLifecycleService(db).disable(current_user, tenant_id, payload)
    except LifecycleError as error:
        raise _lifecycle_error(error) from None


@api_router.post(
    "/workspace-tenants/{tenant_id}/resume",
    response_model=WorkspaceTenantLifecycleOperationRead,
    tags=["workspace-tenants"],
)
def resume_workspace_tenant(
    tenant_id: UUID,
    payload: WorkspaceTenantTransitionRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceTenantLifecycleOperationRead:
    try:
        return WorkspaceTenantLifecycleService(db).resume(current_user, tenant_id, payload)
    except LifecycleError as error:
        raise _lifecycle_error(error) from None


@api_router.post(
    "/workspace-tenants/{tenant_id}/disconnect",
    response_model=WorkspaceTenantLifecycleOperationRead,
    tags=["workspace-tenants"],
)
def disconnect_workspace_tenant(
    tenant_id: UUID,
    payload: WorkspaceTenantDisconnectRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceTenantLifecycleOperationRead:
    try:
        return WorkspaceTenantLifecycleService(db).disconnect(current_user, tenant_id, payload)
    except LifecycleError as error:
        raise _lifecycle_error(error) from None


@api_router.post(
    "/workspace-tenants/{tenant_id}/retry-lifecycle-cleanup",
    response_model=WorkspaceTenantLifecycleOperationRead,
    tags=["workspace-tenants"],
)
def retry_workspace_tenant_lifecycle_cleanup(
    tenant_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceTenantLifecycleOperationRead:
    try:
        return WorkspaceTenantLifecycleService(db).retry_cleanup(current_user, tenant_id)
    except LifecycleError as error:
        raise _lifecycle_error(error) from None


def _tenant_removal_error(error: TenantRemovalError) -> HTTPException:
    return HTTPException(
        status_code=error.status_code,
        detail={"code": error.code, "message": error.message},
    )


@api_router.post(
    "/workspace-tenants/{tenant_id}/removal-plans",
    response_model=WorkspaceTenantRemovalPlanRead,
    tags=["workspace-tenants"],
)
def create_workspace_tenant_removal_plan(
    tenant_id: UUID,
    payload: WorkspaceTenantRemovalPlanRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentPlatformAdmin,
) -> WorkspaceTenantRemovalPlanRead:
    no_store(response)
    try:
        return WorkspaceTenantRemovalService(db).create_plan(
            current_user, tenant_id, payload.variant, payload.backup_readiness
        )
    except TenantRemovalError as error:
        raise _tenant_removal_error(error) from None


@api_router.get(
    "/workspace-tenants/{tenant_id}/removal-plans/active",
    response_model=WorkspaceTenantRemovalPlanRead,
    tags=["workspace-tenants"],
)
def get_active_workspace_tenant_removal_plan(
    tenant_id: UUID,
    db: DbSession,
    current_user: CurrentPlatformAdmin,
) -> WorkspaceTenantRemovalPlanRead:
    try:
        return WorkspaceTenantRemovalService(db).get_active_plan(current_user, tenant_id)
    except TenantRemovalError as error:
        raise _tenant_removal_error(error) from None


@api_router.post(
    "/workspace-tenants/removal/reauthenticate",
    response_model=WorkspaceTenantReauthenticateRead,
    tags=["workspace-tenants"],
)
def reauthenticate_workspace_tenant_removal(
    payload: WorkspaceTenantReauthenticateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentPlatformAdmin,
) -> WorkspaceTenantReauthenticateRead:
    no_store(response)
    try:
        return WorkspaceTenantRemovalService(db).reauthenticate(current_user, payload.password)
    except TenantRemovalError as error:
        raise _tenant_removal_error(error) from None


@api_router.post(
    "/workspace-tenants/removal-plans/{plan_id}/approvals",
    response_model=WorkspaceTenantRemovalApprovalRead,
    tags=["workspace-tenants"],
)
def approve_workspace_tenant_removal(
    plan_id: UUID,
    payload: WorkspaceTenantRemovalApprovalRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentPlatformAdmin,
) -> WorkspaceTenantRemovalApprovalRead:
    no_store(response)
    try:
        return WorkspaceTenantRemovalService(db).approve(
            current_user,
            plan_id,
            payload.manifest_digest,
            payload.reauthentication_token,
            payload.typed_confirmation,
        )
    except TenantRemovalError as error:
        raise _tenant_removal_error(error) from None


@api_router.post(
    "/workspace-tenants/removal-plans/{plan_id}/execute",
    response_model=WorkspaceTenantRemovalReceiptRead,
    tags=["workspace-tenants"],
)
def execute_workspace_tenant_removal(
    plan_id: UUID,
    payload: WorkspaceTenantRemovalExecuteRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentPlatformAdmin,
) -> WorkspaceTenantRemovalReceiptRead:
    no_store(response)
    try:
        return WorkspaceTenantRemovalService(db).execute(
            current_user,
            plan_id,
            payload.manifest_digest,
            payload.idempotency_key,
            payload.password,
            payload.typed_confirmation,
        )
    except TenantRemovalError as error:
        db.rollback()
        raise _tenant_removal_error(error) from None


@api_router.get(
    "/workspace-tenant-removal-receipts/{receipt_id}",
    response_model=WorkspaceTenantRemovalReceiptRead,
    tags=["workspace-tenants"],
)
def get_workspace_tenant_removal_receipt(
    receipt_id: UUID,
    db: DbSession,
    current_user: CurrentPlatformAdmin,
) -> WorkspaceTenantRemovalReceiptRead:
    try:
        return WorkspaceTenantRemovalService(db).get_receipt(current_user, receipt_id)
    except TenantRemovalError as error:
        raise _tenant_removal_error(error) from None


@api_router.post(
    "/workspace-tenants/{tenant_id}/capabilities/{capability_id}/verify",
    response_model=WorkspaceTenantCapabilityEvidenceRead,
    tags=["workspace-tenants"],
)
def verify_workspace_tenant_capability(
    tenant_id: UUID,
    capability_id: str,
    payload: WorkspaceTenantCapabilityVerifyRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceTenantCapabilityEvidenceRead:
    service = WorkspaceTenantDiagnostics.from_settings(db)
    try:
        service.verify(
            actor=current_user,
            tenant_id=tenant_id,
            capability_id=capability_id,
            expected_config_revision=payload.expected_config_revision,
        )
    except DiagnosticError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action="workspace_tenant.capability_verification_denied",
            object_type="connector_config",
            object_id=tenant_id,
            outcome="denied",
            reason=error.code,
            metadata={"capability_id": capability_id},
        )
        raise HTTPException(
            status_code=error.status_code,
            detail={"code": error.code, "message": error.message},
        ) from None

    tenant = WorkspaceTenantInventory(db).get_for_actor(current_user, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="Workspace tenant not found.")
    evidence = next(
        (item for item in tenant.capabilities if item.capability_key == capability_id),
        None,
    )
    if evidence is None:
        raise HTTPException(status_code=409, detail="Diagnostic evidence was not persisted.")
    return evidence


def _onboarding_error(error: OnboardingError) -> HTTPException:
    return HTTPException(
        status_code=error.status_code,
        detail={"code": error.code, "message": error.message},
    )


def _replacement_error(error: ReplacementError) -> HTTPException:
    return HTTPException(
        status_code=error.status_code,
        detail={"code": error.code, "message": error.message},
    )


@api_router.get(
    "/workspace-tenants/{tenant_id}/replacement-candidates",
    response_model=list[WorkspaceConnectionCandidateRead],
    tags=["workspace-tenants"],
)
def list_workspace_connection_candidates(
    tenant_id: UUID, db: DbSession, current_user: CurrentUser
) -> list[WorkspaceConnectionCandidateRead]:
    service = WorkspaceConnectionReplacementService(db)
    try:
        return [service.read(item) for item in service.list(current_user, tenant_id)]
    except ReplacementError as error:
        raise _replacement_error(error) from None


@api_router.post(
    "/workspace-tenants/{tenant_id}/replacement-candidates",
    response_model=WorkspaceConnectionCandidateRead,
    status_code=status.HTTP_201_CREATED,
    tags=["workspace-tenants"],
)
def create_workspace_connection_candidate(
    tenant_id: UUID,
    payload: WorkspaceConnectionCandidateCreate,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceConnectionCandidateRead:
    service = WorkspaceConnectionReplacementService(db)
    try:
        return service.read(service.create(current_user, tenant_id, payload))
    except ReplacementError as error:
        raise _replacement_error(error) from None


@api_router.patch(
    "/workspace-tenants/{tenant_id}/replacement-candidates/{candidate_id}",
    response_model=WorkspaceConnectionCandidateRead,
    tags=["workspace-tenants"],
)
def update_workspace_connection_candidate(
    tenant_id: UUID,
    candidate_id: UUID,
    payload: WorkspaceConnectionCandidateUpdate,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceConnectionCandidateRead:
    service = WorkspaceConnectionReplacementService(db)
    try:
        return service.read(service.update(current_user, tenant_id, candidate_id, payload))
    except ReplacementError as error:
        raise _replacement_error(error) from None


@api_router.put(
    "/workspace-tenants/{tenant_id}/replacement-candidates/{candidate_id}/credentials/managed",
    response_model=WorkspaceConnectionCandidateRead,
    tags=["workspace-tenants"],
)
async def import_workspace_connection_candidate_credential(
    tenant_id: UUID,
    candidate_id: UUID,
    revision: int,
    request: Request,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceConnectionCandidateRead:
    service = WorkspaceConnectionReplacementService(db)
    try:
        raw = await read_credential_request(
            request, get_settings().google_workspace_credential_max_bytes
        )
        return service.read(
            service.import_managed(current_user, tenant_id, candidate_id, revision, raw)
        )
    except ReplacementError as error:
        raise _replacement_error(error) from None
    except CredentialImportError as error:
        raise HTTPException(
            status_code=422, detail={"code": error.code, "message": error.message}
        ) from None


@api_router.put(
    "/workspace-tenants/{tenant_id}/replacement-candidates/{candidate_id}/credentials/external",
    response_model=WorkspaceConnectionCandidateRead,
    tags=["workspace-tenants"],
)
def select_workspace_connection_candidate_external_credential(
    tenant_id: UUID,
    candidate_id: UUID,
    payload: WorkspaceConnectionCandidateExternalCredentialRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceConnectionCandidateRead:
    service = WorkspaceConnectionReplacementService(db)
    try:
        return service.read(
            service.select_external(
                current_user, tenant_id, candidate_id, payload.revision, payload.credential_ref
            )
        )
    except ReplacementError as error:
        raise _replacement_error(error) from None


@api_router.post(
    "/workspace-tenants/{tenant_id}/replacement-candidates/{candidate_id}/verify-identity",
    response_model=WorkspaceConnectionCandidateRead,
    tags=["workspace-tenants"],
)
def verify_workspace_connection_candidate_identity(
    tenant_id: UUID,
    candidate_id: UUID,
    payload: WorkspaceConnectionCandidateRevisionRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceConnectionCandidateRead:
    service = WorkspaceConnectionReplacementService(db)
    try:
        return service.read(
            service.verify_identity(current_user, tenant_id, candidate_id, payload.revision)
        )
    except ReplacementError as error:
        raise _replacement_error(error) from None


@api_router.post(
    "/workspace-tenants/{tenant_id}/replacement-candidates/{candidate_id}/verify-capability",
    response_model=WorkspaceConnectionCandidateRead,
    tags=["workspace-tenants"],
)
def verify_workspace_connection_candidate_capability(
    tenant_id: UUID,
    candidate_id: UUID,
    payload: WorkspaceConnectionCandidateCapabilityRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceConnectionCandidateRead:
    service = WorkspaceConnectionReplacementService(db)
    try:
        service.verify_capability(
            current_user, tenant_id, candidate_id, payload.revision, payload.capability_id
        )
        candidate = next(
            item for item in service.list(current_user, tenant_id) if item.id == candidate_id
        )
        return service.read(candidate)
    except ReplacementError as error:
        raise _replacement_error(error) from None


@api_router.post(
    "/workspace-tenants/{tenant_id}/replacement-candidates/{candidate_id}/promote",
    response_model=WorkspaceConnectionCandidateRead,
    tags=["workspace-tenants"],
)
def promote_workspace_connection_candidate(
    tenant_id: UUID,
    candidate_id: UUID,
    payload: WorkspaceConnectionCandidatePromoteRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceConnectionCandidateRead:
    service = WorkspaceConnectionReplacementService(db)
    try:
        return service.read(service.promote(current_user, tenant_id, candidate_id, payload))
    except ReplacementError as error:
        raise _replacement_error(error) from None


@api_router.post(
    "/workspace-tenants/{tenant_id}/replacement-candidates/{candidate_id}/cancel",
    response_model=WorkspaceConnectionCandidateRead,
    tags=["workspace-tenants"],
)
def cancel_workspace_connection_candidate(
    tenant_id: UUID,
    candidate_id: UUID,
    payload: WorkspaceConnectionCandidateRevisionRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceConnectionCandidateRead:
    service = WorkspaceConnectionReplacementService(db)
    try:
        return service.read(service.cancel(current_user, tenant_id, candidate_id, payload.revision))
    except ReplacementError as error:
        raise _replacement_error(error) from None


@api_router.post(
    "/workspace-tenants/{tenant_id}/replacement-candidates/{candidate_id}/retry-cleanup",
    response_model=WorkspaceConnectionCandidateRead,
    tags=["workspace-tenants"],
)
def retry_workspace_connection_candidate_cleanup(
    tenant_id: UUID,
    candidate_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> WorkspaceConnectionCandidateRead:
    service = WorkspaceConnectionReplacementService(db)
    try:
        service.retry_cleanup(current_user, tenant_id, candidate_id)
        candidate = next(
            item for item in service.list(current_user, tenant_id) if item.id == candidate_id
        )
        return service.read(candidate)
    except ReplacementError as error:
        raise _replacement_error(error) from None


@api_router.get(
    "/workspace-onboarding/manifest",
    response_model=WorkspaceOnboardingManifestRead,
    tags=["workspace-onboarding"],
)
def get_workspace_onboarding_manifest(_current_user: CurrentUser) -> dict[str, Any]:
    return onboarding_manifest()


@api_router.get(
    "/workspace-onboarding/drafts",
    response_model=list[WorkspaceOnboardingDraftRead],
    tags=["workspace-onboarding"],
)
def list_workspace_onboarding_drafts(
    db: DbSession, current_user: CurrentUser
) -> list[dict[str, Any]]:
    service = WorkspaceOnboardingService(db)
    return [service.read(draft) for draft in service.list(current_user)]


@api_router.post(
    "/workspace-onboarding/drafts",
    response_model=WorkspaceOnboardingDraftRead,
    status_code=status.HTTP_201_CREATED,
    tags=["workspace-onboarding"],
)
def create_workspace_onboarding_draft(
    payload: WorkspaceOnboardingDraftCreate, db: DbSession, current_user: CurrentUser
) -> dict[str, Any]:
    service = WorkspaceOnboardingService(db)
    try:
        draft = service.create(current_user, payload)
    except OnboardingError as error:
        raise _onboarding_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action="workspace_tenant.onboarding_draft_created",
        object_type="workspace_onboarding_draft",
        object_id=draft.id,
        customer_id=draft.customer_id,
        metadata={"setup_path": draft.setup_path},
    )
    return service.read(draft)


@api_router.get(
    "/workspace-onboarding/drafts/{draft_id}",
    response_model=WorkspaceOnboardingDraftRead,
    tags=["workspace-onboarding"],
)
def get_workspace_onboarding_draft(
    draft_id: UUID, db: DbSession, current_user: CurrentUser
) -> dict[str, Any]:
    service = WorkspaceOnboardingService(db)
    try:
        return service.read(service._require_owned(current_user, draft_id))
    except OnboardingError as error:
        raise _onboarding_error(error) from None


@api_router.patch(
    "/workspace-onboarding/drafts/{draft_id}",
    response_model=WorkspaceOnboardingDraftRead,
    tags=["workspace-onboarding"],
)
def update_workspace_onboarding_draft(
    draft_id: UUID,
    payload: WorkspaceOnboardingDraftUpdate,
    db: DbSession,
    current_user: CurrentUser,
) -> dict[str, Any]:
    service = WorkspaceOnboardingService(db)
    try:
        return service.read(service.update(current_user, draft_id, payload))
    except OnboardingError as error:
        raise _onboarding_error(error) from None


@api_router.post(
    "/workspace-onboarding/drafts/{draft_id}/credentials/managed",
    response_model=WorkspaceOnboardingDraftRead,
    tags=["workspace-onboarding"],
)
async def import_workspace_onboarding_credential(
    draft_id: UUID,
    request: Request,
    db: DbSession,
    current_user: CurrentUser,
    revision: int = Query(..., ge=1),
) -> dict[str, Any]:
    service = WorkspaceOnboardingService(db)
    try:
        raw = await read_credential_request(
            request, get_settings().google_workspace_credential_max_bytes
        )
        return service.read(service.import_managed(current_user, draft_id, revision, raw))
    except CredentialImportError as error:
        raise HTTPException(
            status_code=400, detail={"code": error.code, "message": error.message}
        ) from None
    except OnboardingError as error:
        raise _onboarding_error(error) from None


@api_router.post(
    "/workspace-onboarding/drafts/{draft_id}/credentials/external",
    response_model=WorkspaceOnboardingDraftRead,
    tags=["workspace-onboarding"],
)
def select_workspace_onboarding_external_credential(
    draft_id: UUID,
    payload: WorkspaceOnboardingExternalCredentialRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> dict[str, Any]:
    service = WorkspaceOnboardingService(db)
    try:
        return service.read(
            service.select_external(
                current_user, draft_id, payload.revision, payload.credential_ref
            )
        )
    except OnboardingError as error:
        raise _onboarding_error(error) from None


@api_router.post(
    "/workspace-onboarding/drafts/{draft_id}/verify",
    response_model=WorkspaceOnboardingVerificationRead,
    tags=["workspace-onboarding"],
)
def verify_workspace_onboarding_draft(
    draft_id: UUID,
    payload: WorkspaceOnboardingRevisionRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> dict[str, Any]:
    service = WorkspaceOnboardingService(db)
    try:
        draft = service.verify(current_user, draft_id, payload.revision)
    except OnboardingError as error:
        raise _onboarding_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action="workspace_tenant.onboarding_verified",
        object_type="workspace_onboarding_draft",
        object_id=draft.id,
        customer_id=draft.customer_id,
        metadata={"verified_capabilities": ["directory.users.read"]},
    )
    return {
        "draft": service.read(draft),
        "message": "The delegated Directory read and immutable tenant identity were verified.",
        "verified_capability_ids": ["directory.users.read"],
    }


@api_router.post(
    "/workspace-onboarding/drafts/{draft_id}/activate",
    response_model=WorkspaceOnboardingActivationRead,
    tags=["workspace-onboarding"],
)
def activate_workspace_onboarding_draft(
    draft_id: UUID,
    payload: WorkspaceOnboardingRevisionRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> dict[str, Any]:
    service = WorkspaceOnboardingService(db)
    try:
        draft, connector = service.activate(
            current_user,
            draft_id,
            payload.revision,
            identity_reservation_revision=payload.identity_reservation_revision,
            reregistration_confirmation=payload.reregistration_confirmation,
        )
    except OnboardingError as error:
        raise _onboarding_error(error) from None
    return {
        "draft": service.read(draft),
        "connector_id": connector.id,
        "organization_id": connector.organization_id,
        "customer_id": draft.customer_id,
        "lifecycle_state": "active",
        "connection_health": "healthy",
    }


@api_router.post(
    "/workspace-onboarding/drafts/{draft_id}/cancel",
    response_model=WorkspaceOnboardingDraftRead,
    tags=["workspace-onboarding"],
)
def cancel_workspace_onboarding_draft(
    draft_id: UUID,
    payload: WorkspaceOnboardingRevisionRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> dict[str, Any]:
    service = WorkspaceOnboardingService(db)
    try:
        draft = service.cancel(current_user, draft_id, payload.revision)
    except OnboardingError as error:
        raise _onboarding_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action="workspace_tenant.onboarding_cancelled",
        object_type="workspace_onboarding_draft",
        object_id=draft.id,
        customer_id=draft.customer_id,
        metadata={"managed_candidate_removed": draft.credential_provider == "managed_file"},
    )
    return service.read(draft)


@api_router.post(
    "/organizations/{organization_id}/connector-configs/google-workspace",
    response_model=ConnectorConfigRead,
    status_code=status.HTTP_201_CREATED,
    tags=["connector-configs"],
)
def upsert_google_workspace_connector_config(
    organization_id: UUID,
    payload: ConnectorConfigCreate,
    db: DbSession,
    current_user: CurrentUser,
) -> ConnectorConfig:
    organization = get_organization_or_404(db, organization_id)
    require_organization_write_access(current_user, organization)
    if {"credential_provider", "credential_ref", "admin_subject_email"}.intersection(
        payload.model_fields_set
    ):
        require_customer_admin_access(current_user, organization.customer_id)
    statement = select(ConnectorConfig).where(
        ConnectorConfig.organization_id == organization_id,
        ConnectorConfig.connector_type == "google_workspace",
    )
    connector_config = db.scalar(statement)
    is_created = connector_config is None
    if (
        not is_created
        and connector_config.lifecycle_state == "active"
        and connector_config.identity_verification_status == "verified"
        and {"credential_provider", "credential_ref", "admin_subject_email"}.intersection(
            payload.model_fields_set
        )
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "staged_replacement_required",
                "message": (
                    "Use the staged connection replacement workflow for credentials or the "
                    "delegated administrator."
                ),
            },
        )
    payload_data = payload.model_dump()

    if is_created:
        connector_config = ConnectorConfig(
            organization_id=organization_id,
            connector_type="google_workspace",
            **payload_data,
        )
        connector_config.status = "configured"
        db.add(connector_config)
        changed_fields = list(payload_data)
    else:
        payload_data = payload.model_dump(exclude_unset=True)
        changed_fields = [
            field
            for field, value in payload_data.items()
            if getattr(connector_config, field) != value
        ]
        for field, value in payload_data.items():
            setattr(connector_config, field, value)
        if CONNECTION_CRITICAL_FIELDS.intersection(changed_fields):
            invalidate_connection_result(connector_config)
        db.add(connector_config)

    db.commit()
    db.refresh(connector_config)
    record_audit_event(
        db=db,
        actor=current_user,
        action="connector_config.created" if is_created else "connector_config.updated",
        object_type="connector_config",
        object_id=connector_config.id,
        customer_id=organization.customer_id,
        metadata={
            "connector_type": connector_config.connector_type,
            "changed_fields": [field for field in changed_fields if field != "credential_ref"],
            "credential_reference_changed": "credential_ref" in changed_fields,
        },
    )
    return connector_config


@api_router.get(
    "/organizations/{organization_id}/connector-configs",
    response_model=list[ConnectorConfigRead],
    tags=["connector-configs"],
)
def list_organization_connector_configs(
    organization_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> list[ConnectorConfig]:
    organization = get_organization_or_404(db, organization_id)
    require_organization_read_access(current_user, organization)
    statement = (
        select(ConnectorConfig)
        .where(ConnectorConfig.organization_id == organization_id)
        .order_by(ConnectorConfig.created_at.desc())
    )
    connector_configs = list(db.scalars(statement).all())
    record_platform_audit_event(
        db=db,
        current_user=current_user,
        action="connector_config.viewed",
        object_type="organization_connector_configs",
        object_id=organization_id,
        customer_id=organization.customer_id,
        metadata={"count": len(connector_configs)},
    )
    return connector_configs


@api_router.get(
    "/connector-configs/{connector_config_id}",
    response_model=ConnectorConfigRead,
    tags=["connector-configs"],
)
def get_connector_config(
    connector_config_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> ConnectorConfig:
    connector_config = get_connector_config_or_404(db, connector_config_id)
    require_connector_config_read_access(current_user, connector_config)
    record_platform_audit_event(
        db=db,
        current_user=current_user,
        action="connector_config.viewed",
        object_type="connector_config",
        object_id=connector_config.id,
        customer_id=connector_config.organization.customer_id,
    )
    return connector_config


@api_router.patch(
    "/connector-configs/{connector_config_id}",
    response_model=ConnectorConfigRead,
    tags=["connector-configs"],
)
def update_connector_config(
    connector_config_id: UUID,
    payload: ConnectorConfigUpdate,
    db: DbSession,
    current_user: CurrentUser,
) -> ConnectorConfig:
    connector_config = get_connector_config_or_404(db, connector_config_id)
    require_connector_config_write_access(current_user, connector_config)
    if {"credential_provider", "credential_ref", "admin_subject_email"}.intersection(
        payload.model_fields_set
    ):
        require_connector_config_admin_access(current_user, connector_config)
    update_data = payload.model_dump(exclude_unset=True)
    if (
        connector_config.lifecycle_state == "active"
        and connector_config.identity_verification_status == "verified"
        and {"credential_provider", "credential_ref", "admin_subject_email"}.intersection(
            payload.model_fields_set
        )
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "staged_replacement_required",
                "message": (
                    "Use the staged connection replacement workflow for credentials or the "
                    "delegated administrator."
                ),
            },
        )
    changed_fields = [
        field for field, value in update_data.items() if getattr(connector_config, field) != value
    ]

    for field, value in update_data.items():
        setattr(connector_config, field, value)
    if CONNECTION_CRITICAL_FIELDS.intersection(changed_fields):
        invalidate_connection_result(connector_config)

    db.add(connector_config)
    db.commit()
    db.refresh(connector_config)
    record_audit_event(
        db=db,
        actor=current_user,
        action="connector_config.updated",
        object_type="connector_config",
        object_id=connector_config.id,
        customer_id=connector_config.organization.customer_id,
        metadata={
            "connector_type": connector_config.connector_type,
            "changed_fields": [field for field in changed_fields if field != "credential_ref"],
            "credential_reference_changed": "credential_ref" in changed_fields,
        },
    )
    return connector_config


async def read_credential_request(request: Request, max_bytes: int) -> bytes:
    content_type = request.headers.get("content-type", "").split(";", maxsplit=1)[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail={"code": "invalid_content_type", "message": "Upload a JSON credential file."},
        )
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > max_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail={
                        "code": "credential_too_large",
                        "message": "Credential file is too large.",
                    },
                )
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid Content-Length header.") from None

    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail={"code": "credential_too_large", "message": "Credential file is too large."},
            )
    if not body:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "empty_credential", "message": "Select a JSON credential file."},
        )
    return bytes(body)


def credential_importer(db: Session) -> GoogleWorkspaceCredentialImporter:
    settings = get_settings()
    return GoogleWorkspaceCredentialImporter(
        db,
        ManagedCredentialStore(settings.google_workspace_managed_credentials_directory),
        FileCredentialProvider(settings.google_workspace_credentials_directory),
    )


def credential_read(connector_config: ConnectorConfig) -> ConnectorCredentialRead:
    if not connector_config.service_account_email or not connector_config.service_account_client_id:
        raise HTTPException(status_code=500, detail="Credential metadata was not persisted.")
    return ConnectorCredentialRead(
        credential_provider=connector_config.credential_provider,
        credentials_configured=connector_config.credentials_configured,
        service_account_email=connector_config.service_account_email,
        service_account_client_id=connector_config.service_account_client_id,
    )


@api_router.put(
    "/connector-configs/{connector_config_id}/credentials",
    response_model=ConnectorCredentialRead,
    tags=["connector-configs"],
)
async def import_google_workspace_credential(
    connector_config_id: UUID,
    request: Request,
    db: DbSession,
    current_user: CurrentUser,
) -> ConnectorCredentialRead:
    connector_config = get_connector_config_or_404(db, connector_config_id)
    try:
        require_connector_config_admin_access(current_user, connector_config)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action="connector_credentials.imported",
            object_type="connector_config",
            object_id=connector_config.id,
            customer_id=connector_config.organization.customer_id,
            outcome="failure",
            reason="organization_access_denied",
            metadata={"credential_provider": "managed_file"},
        )
        raise
    if (
        connector_config.lifecycle_state == "active"
        and connector_config.identity_verification_status == "verified"
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "staged_replacement_required",
                "message": "Use the staged connection replacement workflow.",
            },
        )
    settings = get_settings()
    try:
        raw_content = await read_credential_request(
            request, settings.google_workspace_credential_max_bytes
        )
    except HTTPException as error:
        detail = error.detail if isinstance(error.detail, dict) else {}
        record_audit_event(
            db=db,
            actor=current_user,
            action="connector_credentials.imported",
            object_type="connector_config",
            object_id=connector_config.id,
            customer_id=connector_config.organization.customer_id,
            outcome="failure",
            reason=str(detail.get("code", "invalid_credential_request")),
            metadata={"credential_provider": "managed_file"},
        )
        raise
    try:
        credential_importer(db).import_managed(connector_config, raw_content)
    except CredentialImportError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action="connector_credentials.imported",
            object_type="connector_config",
            object_id=connector_config.id,
            customer_id=connector_config.organization.customer_id,
            outcome="failure",
            reason=error.code,
            metadata={"credential_provider": "managed_file"},
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": error.code, "message": error.message},
        ) from None
    except Exception:
        db.rollback()
        record_audit_event(
            db=db,
            actor=current_user,
            action="connector_credentials.imported",
            object_type="connector_config",
            object_id=connector_config.id,
            customer_id=connector_config.organization.customer_id,
            outcome="failure",
            reason="credential_import_failed",
            metadata={"credential_provider": "managed_file"},
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "credential_import_failed",
                "message": "The credential could not be saved securely.",
            },
        ) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action="connector_credentials.imported",
        object_type="connector_config",
        object_id=connector_config.id,
        customer_id=connector_config.organization.customer_id,
        metadata={"credential_provider": "managed_file"},
    )
    return credential_read(connector_config)


@api_router.put(
    "/connector-configs/{connector_config_id}/credentials/external",
    response_model=ConnectorCredentialRead,
    tags=["connector-configs"],
)
def select_external_google_workspace_credential(
    connector_config_id: UUID,
    payload: ExternalCredentialReference,
    db: DbSession,
    current_user: CurrentUser,
) -> ConnectorCredentialRead:
    connector_config = get_connector_config_or_404(db, connector_config_id)
    try:
        require_connector_config_admin_access(current_user, connector_config)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action="connector_credentials.external_selected",
            object_type="connector_config",
            object_id=connector_config.id,
            customer_id=connector_config.organization.customer_id,
            outcome="failure",
            reason="organization_access_denied",
            metadata={"credential_provider": "file"},
        )
        raise
    if (
        connector_config.lifecycle_state == "active"
        and connector_config.identity_verification_status == "verified"
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "staged_replacement_required",
                "message": "Use the staged connection replacement workflow.",
            },
        )
    try:
        credential_importer(db).select_external(connector_config, payload.credential_ref)
    except CredentialImportError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action="connector_credentials.external_selected",
            object_type="connector_config",
            object_id=connector_config.id,
            customer_id=connector_config.organization.customer_id,
            outcome="failure",
            reason=error.code,
            metadata={"credential_provider": "file"},
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": error.code, "message": error.message},
        ) from None
    except Exception:
        db.rollback()
        record_audit_event(
            db=db,
            actor=current_user,
            action="connector_credentials.external_selected",
            object_type="connector_config",
            object_id=connector_config.id,
            customer_id=connector_config.organization.customer_id,
            outcome="failure",
            reason="credential_selection_failed",
            metadata={"credential_provider": "file"},
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "credential_selection_failed",
                "message": "The provisioned credential could not be selected.",
            },
        ) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action="connector_credentials.external_selected",
        object_type="connector_config",
        object_id=connector_config.id,
        customer_id=connector_config.organization.customer_id,
        metadata={"credential_provider": "file"},
    )
    return credential_read(connector_config)


@api_router.post(
    "/connector-configs/{connector_config_id}/test",
    response_model=ConnectorConfigTestRead,
    tags=["connector-configs"],
)
def test_connector_config(
    connector_config_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> ConnectorConfigTestRead:
    connector_config = get_connector_config_or_404(db, connector_config_id)
    customer_id = connector_config.organization.customer_id
    try:
        require_connector_config_operation_access(current_user, connector_config)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action="connector_config.tested",
            object_type="connector_config",
            object_id=connector_config.id,
            customer_id=customer_id,
            outcome="failure",
            reason="organization_access_denied",
            metadata={
                "connector_type": connector_config.connector_type,
                "status": "authorization_denied",
                "error_code": "organization_access_denied",
            },
        )
        raise

    result = GoogleWorkspaceConnectionTester.from_settings(db).test(
        actor=current_user,
        connector_config=connector_config,
    )
    record_audit_event(
        db=db,
        actor=current_user,
        action="connector_config.tested",
        object_type="connector_config",
        object_id=connector_config.id,
        customer_id=customer_id,
        outcome="success" if result.status == "connected" else "failure",
        reason=result.error_code,
        metadata={
            "connector_type": connector_config.connector_type,
            "status": result.status,
            "error_code": result.error_code,
            "persisted": result.persisted,
        },
    )

    return ConnectorConfigTestRead(**result.__dict__)


GOOGLE_USER_LOOKUP_HTTP_STATUS = {
    GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND: status.HTTP_404_NOT_FOUND,
    # Shared by every workflow that writes into an OU (move, create, description, user
    # creation, restore) while a delete of that OU is pending or unresolved.
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PENDING: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.CREDENTIAL_REFERENCE_MISSING: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.CREDENTIALS_NOT_FOUND: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.INVALID_CREDENTIALS: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.INVALID_ADMIN_SUBJECT: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.DELEGATION_FAILED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.DELEGATION_REJECTED: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED: status.HTTP_429_TOO_MANY_REQUESTS,
    GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT: status.HTTP_504_GATEWAY_TIMEOUT,
    GoogleWorkspaceErrorCode.GOOGLE_NETWORK_ERROR: status.HTTP_503_SERVICE_UNAVAILABLE,
    GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.GOOGLE_PAGE_TOKEN_INVALID: status.HTTP_400_BAD_REQUEST,
    GoogleWorkspaceErrorCode.GOOGLE_DOMAIN_NOT_FOUND: status.HTTP_404_NOT_FOUND,
    GoogleWorkspaceErrorCode.GOOGLE_DOMAIN_ALIAS_NOT_FOUND: status.HTTP_404_NOT_FOUND,
    GoogleWorkspaceErrorCode.GOOGLE_DOMAIN_NAME_INVALID: status.HTTP_422_UNPROCESSABLE_CONTENT,
    GoogleWorkspaceErrorCode.GOOGLE_ADMIN_ROLE_NOT_FOUND: status.HTTP_404_NOT_FOUND,
    GoogleWorkspaceErrorCode.GOOGLE_ROLE_ASSIGNMENT_NOT_FOUND: status.HTTP_404_NOT_FOUND,
    GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID: status.HTTP_422_UNPROCESSABLE_CONTENT,
}

GMAIL_DELEGATE_HTTP_STATUS = {
    **GOOGLE_USER_LOOKUP_HTTP_STATUS,
    GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.GMAIL_API_UNAVAILABLE: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GMAIL_SCOPE_MISSING: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.GMAIL_MAILBOX_NOT_CONFIGURED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GMAIL_USER_INELIGIBLE: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GMAIL_SELF_DELEGATION: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GMAIL_DELEGATE_ALREADY_EXISTS: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GMAIL_DELEGATE_NOT_FOUND: status.HTTP_404_NOT_FOUND,
    GoogleWorkspaceErrorCode.GMAIL_CONFIRMATION_INVALID: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GMAIL_CONFIRMATION_EXPIRED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GMAIL_CONFIRMATION_USED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GMAIL_RECONCILIATION_NOT_AVAILABLE: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GMAIL_RECONCILIATION_EXPIRED: status.HTTP_409_CONFLICT,
}
GMAIL_DELEGATE_REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
        GoogleWorkspaceErrorCode.GMAIL_MAILBOX_NOT_CONFIGURED,
        GoogleWorkspaceErrorCode.GMAIL_USER_INELIGIBLE,
        GoogleWorkspaceErrorCode.GMAIL_SELF_DELEGATION,
        GoogleWorkspaceErrorCode.GMAIL_DELEGATE_ALREADY_EXISTS,
        GoogleWorkspaceErrorCode.GMAIL_DELEGATE_NOT_FOUND,
        GoogleWorkspaceErrorCode.GMAIL_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GMAIL_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.GMAIL_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.GMAIL_RECONCILIATION_NOT_AVAILABLE,
        GoogleWorkspaceErrorCode.GMAIL_RECONCILIATION_EXPIRED,
    }
)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/list",
    response_model=GoogleWorkspaceUserDirectoryRead,
    tags=["google-workspace"],
)
def list_google_workspace_users(
    organization_id: UUID,
    payload: GoogleWorkspaceUserDirectoryRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserDirectoryRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_directory.listed"
    try:
        require_customer_admin_access(current_user, organization.customer_id)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="organization",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason="organization_access_denied",
        )
        raise

    try:
        result = GoogleWorkspaceUserDirectory.from_settings(db).list_users(
            actor=current_user,
            organization_id=organization.id,
            search=payload.search,
            search_field=payload.search_field,
            org_unit_path=payload.org_unit_path,
            suspended=payload.suspended,
            admin_status=payload.admin_status,
            archived=payload.archived,
            order_by=payload.order_by,
            sort_direction=payload.sort_direction,
            page_size=payload.page_size,
            page_token=payload.page_token,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="organization",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata={
                "has_search": bool(payload.search),
                "has_ou_filter": bool(payload.org_unit_path),
                "page_requested": bool(payload.page_token),
            },
        )
        raise HTTPException(
            status_code=GOOGLE_USER_LOOKUP_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
            detail={"code": error.code.value, "message": str(error)},
        ) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="organization",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "result_count": len(result.users),
            "has_next_page": bool(result.next_page_token),
            "has_search": bool(payload.search),
            "has_ou_filter": bool(payload.org_unit_path),
            "suspended_filter": payload.suspended,
            "admin_filter": payload.admin_status,
            "archived_filter": payload.archived,
            "order_by": payload.order_by,
            "sort_direction": payload.sort_direction,
            "page_size": payload.page_size,
        },
    )
    return GoogleWorkspaceUserDirectoryRead(
        users=[GoogleWorkspaceDirectoryUserRead(**user.__dict__) for user in result.users],
        next_page_token=result.next_page_token,
    )


ORGANIZATIONAL_UNIT_HTTP_STATUS = {
    **GOOGLE_USER_LOOKUP_HTTP_STATUS,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND: status.HTTP_404_NOT_FOUND,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_LOOKUP_MISMATCH: status.HTTP_502_BAD_GATEWAY,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_HIERARCHY_INVALID: status.HTTP_502_BAD_GATEWAY,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NAME_INVALID: status.HTTP_422_UNPROCESSABLE_CONTENT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_INVALID: (
        status.HTTP_422_UNPROCESSABLE_CONTENT
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_ALREADY_EXISTS: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PARENT_PROTECTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_STATE_CHANGED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_CONFIRMATION_INVALID: (
        status.HTTP_400_BAD_REQUEST
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_CONFIRMATION_EXPIRED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_CONFIRMATION_USED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_RECONCILIATION_NOT_AVAILABLE: (
        status.HTTP_409_CONFLICT
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_RECONCILIATION_EXPIRED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_UNCHANGED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_CLEAR_UNSUPPORTED: (
        status.HTTP_422_UNPROCESSABLE_CONTENT
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PRIVILEGE_REQUIRED: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_TARGET_PROTECTED: (
        status.HTTP_409_CONFLICT
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_STATE_CHANGED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_CONFIRMATION_INVALID: (
        status.HTTP_400_BAD_REQUEST
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_CONFIRMATION_EXPIRED: (
        status.HTTP_409_CONFLICT
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_CONFIRMATION_USED: (
        status.HTTP_409_CONFLICT
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_RECONCILIATION_NOT_AVAILABLE: (
        status.HTTP_409_CONFLICT
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_RECONCILIATION_EXPIRED: (
        status.HTTP_409_CONFLICT
    ),
}


def require_domain_read(
    *, db: Session, current_user: User, organization: Organization, action: str
) -> None:
    try:
        require_customer_connector_operation_access(current_user, organization.customer_id)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_domain_inventory",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason="organization_access_denied",
        )
        raise


def require_admin_role_read(
    *,
    db: Session,
    current_user: User,
    organization: Organization,
    action: str,
    google_reported_indirect: bool = False,
) -> None:
    try:
        require_customer_connector_operation_access(current_user, organization.customer_id)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_admin_role_inventory",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason="organization_access_denied",
            metadata=(
                {
                    "read_only": True,
                    "direct_assignments_only": False,
                    "google_reported_indirect_requested": True,
                    "effective_permissions_included": False,
                }
                if google_reported_indirect
                else {"read_only": True, "direct_assignments_only": True}
            ),
        )
        raise


def admin_role_read(role: Any) -> GoogleWorkspaceAdminRoleRead:
    return GoogleWorkspaceAdminRoleRead(
        role_id=role.role_id,
        name=role.name,
        description=role.description,
        is_system_role=role.is_system_role,
        is_super_admin_role=role.is_super_admin_role,
        privileges=[
            GoogleWorkspaceRolePrivilegeRead(**privilege.__dict__) for privilege in role.privileges
        ],
    )


def role_assignment_read(assignment: Any) -> GoogleWorkspaceRoleAssignmentRead:
    return GoogleWorkspaceRoleAssignmentRead(
        assignment_id=assignment.assignment_id,
        role_id=assignment.role_id,
        assigned_to=assignment.assigned_to,
        assignee_type=assignment.assignee_type,
        scope_type=assignment.scope_type,
        org_unit_id=assignment.org_unit_id,
        condition=assignment.condition,
        expires_at=assignment.expires_at,
        expired=bool(
            assignment.expires_at is not None and assignment.expires_at <= datetime.now(UTC)
        ),
        org_unit_path=assignment.org_unit_path,
        org_unit_resolution=assignment.org_unit_resolution,
    )


def org_unit_resolution_counts(assignments: Any) -> dict[str, int]:
    """Count-only OU path resolution metadata for audits; never IDs or paths."""
    counts = {"resolved": 0, "unknown": 0, "unavailable": 0}
    for assignment in assignments:
        if assignment.org_unit_resolution in counts:
            counts[assignment.org_unit_resolution] += 1
    return {
        "org_unit_paths_resolved": counts["resolved"],
        "org_unit_paths_unknown": counts["unknown"],
        "org_unit_paths_unavailable": counts["unavailable"],
    }


def admin_role_detail_failure(
    *,
    db: Session,
    current_user: User,
    organization: Organization,
    action: str,
    object_type: str,
    error: GoogleWorkspaceError,
) -> HTTPException:
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=object_type,
        object_id=organization.id,
        customer_id=organization.customer_id,
        outcome="failure",
        reason=error.code.value,
        metadata={
            "read_only": True,
            "direct_assignments_only": True,
            **({"google_reason": error.google_reason} if error.google_reason else {}),
        },
    )
    return HTTPException(
        status_code=GOOGLE_USER_LOOKUP_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
        detail={"code": error.code.value, "message": str(error)},
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/admin-roles/list",
    response_model=GoogleWorkspaceAdminRoleInventoryRead,
    tags=["google-workspace"],
)
def list_google_workspace_admin_roles(
    organization_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceAdminRoleInventoryRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.admin_role_inventory.listed"
    require_admin_role_read(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
    )
    try:
        result = GoogleWorkspaceAdminRoles.from_settings(db).list_inventory(
            actor=current_user,
            organization_id=organization.id,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_admin_role_inventory",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata={
                "read_only": True,
                "direct_assignments_only": True,
                **({"google_reason": error.google_reason} if error.google_reason else {}),
            },
        )
        raise HTTPException(
            status_code=GOOGLE_USER_LOOKUP_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
            detail={"code": error.code.value, "message": str(error)},
        ) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_admin_role_inventory",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "role_count": len(result.roles),
            "assignment_count": len(result.assignments),
            "direct_assignments_only": True,
            "effective_permissions_included": False,
            "read_only": True,
            **org_unit_resolution_counts(result.assignments),
        },
    )
    return GoogleWorkspaceAdminRoleInventoryRead(
        roles=[admin_role_read(role) for role in result.roles],
        assignments=[role_assignment_read(assignment) for assignment in result.assignments],
        role_count=len(result.roles),
        assignment_count=len(result.assignments),
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/admin-role-assignments/list",
    response_model=GoogleWorkspaceUserRoleAssignmentInventoryRead,
    tags=["google-workspace"],
)
def list_google_workspace_user_admin_role_assignments(
    organization_id: UUID,
    payload: GoogleWorkspaceUserAdminRoleRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserRoleAssignmentInventoryRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_admin_role_assignments.listed"
    require_admin_role_read(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
        google_reported_indirect=True,
    )
    try:
        result = GoogleWorkspaceAdminRoles.from_settings(db).list_user_assignments(
            actor=current_user,
            organization_id=organization.id,
            user_id=payload.user_id,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user_admin_role_assignments",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata={
                "read_only": True,
                "google_reported_indirect_requested": True,
                "effective_permissions_included": False,
                **({"google_reason": error.google_reason} if error.google_reason else {}),
            },
        )
        raise HTTPException(
            status_code=GOOGLE_USER_LOOKUP_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
            detail={"code": error.code.value, "message": str(error)},
        ) from None

    direct_count = sum(item.provenance == "DIRECT" for item in result.assignments)
    indirect_count = sum(item.provenance == "GROUP_DERIVED" for item in result.assignments)
    unknown_count = sum(item.provenance == "UNKNOWN" for item in result.assignments)
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user_admin_role_assignments",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "read_only": True,
            "assignment_count": len(result.assignments),
            "direct_count": direct_count,
            "group_derived_count": indirect_count,
            "unknown_count": unknown_count,
            "google_reported_indirect_requested": True,
            "effective_permissions_included": False,
            **org_unit_resolution_counts(item.assignment for item in result.assignments),
        },
    )
    user_principal = GoogleWorkspaceAdminRoles.user_principal(result.user)
    return GoogleWorkspaceUserRoleAssignmentInventoryRead(
        user=GoogleWorkspaceAdminAssignmentUserRead(
            id=result.user.id,
            primary_email=result.user.primary_email,
            display_name=result.user.full_name,
            account_status=user_principal.account_status or "ACTIVE",
        ),
        assignments=[
            GoogleWorkspaceUserRoleAssignmentRead(
                assignment=role_assignment_read(item.assignment),
                role=admin_role_read(item.role) if item.role is not None else None,
                provenance=item.provenance,
                principal=GoogleWorkspaceAdminPrincipalRead(
                    outcome=item.principal.outcome,
                    identity_type=item.principal.identity_type,
                    principal_id=item.principal.principal_id,
                    primary_email=item.principal.primary_email,
                    display_name=item.principal.display_name,
                    account_status=item.principal.account_status,
                    reason=item.principal.reason,
                ),
            )
            for item in result.assignments
        ],
        assignment_count=len(result.assignments),
        direct_count=direct_count,
        group_derived_count=indirect_count,
        unknown_count=unknown_count,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/admin-privileges/list",
    response_model=GoogleWorkspacePrivilegeCatalogRead,
    tags=["google-workspace"],
)
def list_google_workspace_admin_privileges(
    organization_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspacePrivilegeCatalogRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.admin_privilege_catalog.listed"
    try:
        require_customer_connector_operation_access(current_user, organization.customer_id)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_admin_privilege_catalog",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason="organization_access_denied",
            metadata={"read_only": True},
        )
        raise
    try:
        catalog = GoogleWorkspaceAdminRoles.from_settings(db).list_privileges(
            actor=current_user,
            organization_id=organization.id,
        )
    except GoogleWorkspaceError as error:
        raise admin_role_detail_failure(
            db=db,
            current_user=current_user,
            organization=organization,
            action=action,
            object_type="google_workspace_admin_privilege_catalog",
            error=error,
        ) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_admin_privilege_catalog",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "read_only": True,
            "privilege_count": len(catalog.privileges),
            "service_count": catalog.service_count,
        },
    )
    return GoogleWorkspacePrivilegeCatalogRead(
        privileges=[
            GoogleWorkspacePrivilegeRead(**entry.__dict__) for entry in catalog.privileges
        ],
        privilege_count=len(catalog.privileges),
        service_count=catalog.service_count,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/admin-roles/get",
    response_model=GoogleWorkspaceAdminRoleDetailRead,
    tags=["google-workspace"],
)
def get_google_workspace_admin_role(
    organization_id: UUID,
    payload: GoogleWorkspaceAdminResourceReferenceRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceAdminRoleDetailRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.admin_role.viewed"
    require_admin_role_read(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        role = GoogleWorkspaceAdminRoles.from_settings(db).get_role(
            actor=current_user,
            organization_id=organization.id,
            role_id=payload.id,
        )
    except GoogleWorkspaceError as error:
        raise admin_role_detail_failure(
            db=db,
            current_user=current_user,
            organization=organization,
            action=action,
            object_type="google_workspace_admin_role",
            error=error,
        ) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_admin_role",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "read_only": True,
            "privilege_count": len(role.privileges),
            "is_system_role": role.is_system_role,
            "is_super_admin_role": role.is_super_admin_role,
        },
    )
    return GoogleWorkspaceAdminRoleDetailRead(role=admin_role_read(role))


@api_router.post(
    "/organizations/{organization_id}/google-workspace/admin-role-assignments/get",
    response_model=GoogleWorkspaceRoleAssignmentDetailRead,
    tags=["google-workspace"],
)
def get_google_workspace_role_assignment(
    organization_id: UUID,
    payload: GoogleWorkspaceAdminResourceReferenceRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceRoleAssignmentDetailRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.admin_role_assignment.viewed"
    require_admin_role_read(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        assignment = GoogleWorkspaceAdminRoles.from_settings(db).get_assignment(
            actor=current_user,
            organization_id=organization.id,
            assignment_id=payload.id,
        )
    except GoogleWorkspaceError as error:
        raise admin_role_detail_failure(
            db=db,
            current_user=current_user,
            organization=organization,
            action=action,
            object_type="google_workspace_admin_role_assignment",
            error=error,
        ) from None
    read = role_assignment_read(assignment)
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_admin_role_assignment",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "read_only": True,
            "direct_assignment": True,
            "assignee_type": assignment.assignee_type,
            "scope_type": assignment.scope_type,
            "condition_present": assignment.condition is not None,
            "expiration_present": assignment.expires_at is not None,
            "expired": read.expired,
            "org_unit_resolution": assignment.org_unit_resolution,
        },
    )
    return GoogleWorkspaceRoleAssignmentDetailRead(assignment=read)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/admin-role-assignments/resolve-principal",
    response_model=GoogleWorkspaceRoleAssignmentPrincipalRead,
    tags=["google-workspace"],
)
def resolve_google_workspace_role_assignment_principal(
    organization_id: UUID,
    payload: GoogleWorkspaceAdminResourceReferenceRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceRoleAssignmentPrincipalRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.admin_role_assignment.principal_resolved"
    require_admin_role_read(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        assignment, principal = GoogleWorkspaceAdminRoles.from_settings(
            db
        ).get_assignment_principal(
            actor=current_user,
            organization_id=organization.id,
            assignment_id=payload.id,
        )
    except GoogleWorkspaceError as error:
        raise admin_role_detail_failure(
            db=db,
            current_user=current_user,
            organization=organization,
            action=action,
            object_type="google_workspace_admin_principal",
            error=error,
        ) from None
    read = role_assignment_read(assignment)
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_admin_principal",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "read_only": True,
            "direct_assignment": True,
            "identity_type": principal.identity_type,
            "resolution_outcome": principal.outcome,
            "account_status": principal.account_status,
            "reason": principal.reason,
            "effective_permissions_included": False,
            "org_unit_resolution": assignment.org_unit_resolution,
        },
    )
    return GoogleWorkspaceRoleAssignmentPrincipalRead(
        assignment=read,
        principal=GoogleWorkspaceAdminPrincipalRead(
            outcome=principal.outcome,
            identity_type=principal.identity_type,
            principal_id=principal.principal_id,
            primary_email=principal.primary_email,
            display_name=principal.display_name,
            account_status=principal.account_status,
            reason=principal.reason,
        ),
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/domains/list",
    response_model=GoogleWorkspaceDomainInventoryRead,
    tags=["google-workspace"],
)
def list_google_workspace_domains(
    organization_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceDomainInventoryRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.domain_inventory.listed"
    require_domain_read(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
    )
    try:
        result = GoogleWorkspaceDomains.from_settings(db).list_inventory(
            actor=current_user,
            organization_id=organization.id,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_domain_inventory",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata={
                "read_only": True,
                **({"google_reason": error.google_reason} if error.google_reason else {}),
            },
        )
        raise HTTPException(
            status_code=GOOGLE_USER_LOOKUP_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
            detail={"code": error.code.value, "message": str(error)},
        ) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_domain_inventory",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "domain_count": len(result.domains),
            "alias_count": len(result.aliases),
            "read_only": True,
        },
    )
    return GoogleWorkspaceDomainInventoryRead(
        domains=[GoogleWorkspaceDomainRead(**domain.__dict__) for domain in result.domains],
        aliases=[GoogleWorkspaceDomainAliasRead(**alias.__dict__) for alias in result.aliases],
        domain_count=len(result.domains),
        alias_count=len(result.aliases),
    )


def domain_detail_failure(
    *,
    db: Session,
    current_user: User,
    organization: Organization,
    action: str,
    object_type: str,
    error: GoogleWorkspaceError,
) -> HTTPException:
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=object_type,
        object_id=organization.id,
        customer_id=organization.customer_id,
        outcome="failure",
        reason=error.code.value,
        metadata={
            "read_only": True,
            **({"google_reason": error.google_reason} if error.google_reason else {}),
        },
    )
    return HTTPException(
        status_code=GOOGLE_USER_LOOKUP_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
        detail={"code": error.code.value, "message": str(error)},
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/domains/get",
    response_model=GoogleWorkspaceDomainDetailRead,
    tags=["google-workspace"],
)
def get_google_workspace_domain(
    organization_id: UUID,
    payload: GoogleWorkspaceDomainReferenceRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceDomainDetailRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.domain.viewed"
    require_domain_read(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceDomains.from_settings(db).get_domain(
            actor=current_user,
            organization_id=organization.id,
            domain_name=payload.name,
        )
    except GoogleWorkspaceError as error:
        raise domain_detail_failure(
            db=db,
            current_user=current_user,
            organization=organization,
            action=action,
            object_type="google_workspace_domain",
            error=error,
        ) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_domain",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={"alias_count": len(result.aliases), "read_only": True},
    )
    return GoogleWorkspaceDomainDetailRead(
        domain=GoogleWorkspaceDomainRead(**result.domain.__dict__),
        aliases=[GoogleWorkspaceDomainAliasRead(**alias.__dict__) for alias in result.aliases],
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/domain-aliases/get",
    response_model=GoogleWorkspaceDomainAliasDetailRead,
    tags=["google-workspace"],
)
def get_google_workspace_domain_alias(
    organization_id: UUID,
    payload: GoogleWorkspaceDomainReferenceRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceDomainAliasDetailRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.domain_alias.viewed"
    require_domain_read(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceDomains.from_settings(db).get_alias(
            actor=current_user,
            organization_id=organization.id,
            alias_name=payload.name,
        )
    except GoogleWorkspaceError as error:
        raise domain_detail_failure(
            db=db,
            current_user=current_user,
            organization=organization,
            action=action,
            object_type="google_workspace_domain_alias",
            error=error,
        ) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_domain_alias",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={"read_only": True},
    )
    return GoogleWorkspaceDomainAliasDetailRead(
        alias=GoogleWorkspaceDomainAliasRead(**result.__dict__)
    )


def require_orgunit_read(
    *, db: Session, current_user: User, organization: Organization, action: str
) -> None:
    try:
        require_customer_connector_operation_access(current_user, organization.customer_id)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_organizational_unit",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason="organization_access_denied",
        )
        raise


def organizational_unit_http_error(error: GoogleWorkspaceError) -> HTTPException:
    return HTTPException(
        status_code=ORGANIZATIONAL_UNIT_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
        detail={"code": error.code.value, "message": str(error)},
    )


def organizational_unit_read(value: OrganizationalUnit) -> OrganizationalUnitRead:
    return OrganizationalUnitRead(**value.__dict__, user_move_protected=value.user_move_protected)


def organizational_unit_tree_read(
    value: OrganizationalUnitTreeNode,
) -> OrganizationalUnitTreeNodeRead:
    return OrganizationalUnitTreeNodeRead(
        id=value.id,
        name=value.name,
        description=value.description,
        path=value.path,
        parent_id=value.parent_id,
        parent_path=value.parent_path,
        user_move_protected=value.user_move_protected,
        children=[organizational_unit_tree_read(child) for child in value.children],
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/orgunits/list",
    response_model=OrganizationalUnitHierarchyRead,
    tags=["google-workspace"],
)
def list_google_workspace_organizational_units(
    organization_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> OrganizationalUnitHierarchyRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.listed"
    require_orgunit_read(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
    )
    try:
        result = GoogleWorkspaceOrganizationalUnits.from_settings(db).list_hierarchy(
            actor=current_user,
            organization_id=organization.id,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_organizational_unit",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata={
                "query_type": "allIncludingParent",
                **({"google_reason": error.google_reason} if error.google_reason else {}),
            },
        )
        raise organizational_unit_http_error(error) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_organizational_unit",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "result_count": result.total,
            "root_count": len(result.roots),
            "query_type": "allIncludingParent",
            "read_only": True,
        },
    )
    return OrganizationalUnitHierarchyRead(
        roots=[organizational_unit_tree_read(root) for root in result.roots],
        total=result.total,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/orgunits/get",
    response_model=OrganizationalUnitRead,
    tags=["google-workspace"],
)
def get_google_workspace_organizational_unit(
    organization_id: UUID,
    payload: OrganizationalUnitReferenceRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> OrganizationalUnitRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.viewed"
    require_orgunit_read(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
    )
    try:
        result = GoogleWorkspaceOrganizationalUnits.from_settings(db).get_organizational_unit(
            actor=current_user,
            organization_id=organization.id,
            org_unit_id=payload.org_unit_id,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_organizational_unit",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
        )
        raise organizational_unit_http_error(error) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_organizational_unit",
        object_id=result.id,
        customer_id=organization.customer_id,
        metadata={"read_only": True},
    )
    return organizational_unit_read(result)


def require_orgunit_admin(
    *, db: Session, current_user: User, organization: Organization, action: str
) -> None:
    try:
        require_customer_admin_access(current_user, organization.customer_id)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_organizational_unit",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason="organization_access_denied",
        )
        raise


@api_router.post(
    "/organizations/{organization_id}/google-workspace/orgunits/create/preview",
    response_model=OrganizationalUnitCreatePreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_organizational_unit_creation(
    organization_id: UUID,
    payload: OrganizationalUnitCreatePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> OrganizationalUnitCreatePreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.create_previewed"
    require_orgunit_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceOrgUnitCreationService.from_settings(db).preview_creation(
            actor=current_user,
            session_binding=session_binding,
            organization_id=organization.id,
            parent_org_unit_id=payload.parent_org_unit_id,
            name=payload.name,
            description=payload.description,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_organizational_unit",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected"
            if error.code
            in {
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NAME_INVALID,
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_INVALID,
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_ALREADY_EXISTS,
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PARENT_PROTECTED,
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PRIVILEGE_REQUIRED,
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PENDING,
            }
            else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {"google_reason": error.google_reason} if error.google_reason else None
            ),
        )
        raise organizational_unit_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_organizational_unit",
        object_id=result.parent_org_unit_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {"parent_path": result.parent_path, "expected_path": result.expected_path}
        ),
    )
    return OrganizationalUnitCreatePreviewRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/orgunits/create",
    response_model=OrganizationalUnitCreateRead,
    tags=["google-workspace"],
)
def create_google_workspace_organizational_unit(
    organization_id: UUID,
    payload: OrganizationalUnitCreateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> OrganizationalUnitCreateRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.created"
    require_orgunit_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceOrgUnitCreationService.from_settings(db).execute_creation(
            actor=current_user,
            session_binding=session_binding,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] | None = (
            {"google_reason": error.google_reason} if error.google_reason else None
        )
        detail: dict[str, object] | None = None
        if isinstance(error, OrgUnitCreateAmbiguousError):
            metadata = {
                **(metadata or {}),
                "correlation_id": error.correlation_id,
                "reconciliation_available": True,
            }
            detail = {"correlation_id": error.correlation_id, "reconciliation_available": True}
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_organizational_unit",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome=("unknown" if isinstance(error, OrgUnitCreateAmbiguousError) else "failure"),
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        http_error = organizational_unit_http_error(error)
        if detail:
            http_error.detail.update(detail)
        raise http_error from None
    unit = organizational_unit_read(result.organizational_unit)
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_organizational_unit",
        object_id=result.organizational_unit.id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "path": result.organizational_unit.path,
                "parent_path": result.organizational_unit.parent_path,
            }
        ),
    )
    return OrganizationalUnitCreateRead(
        organizational_unit=unit, outcome=result.outcome, message=result.message
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/orgunits/create/reconcile",
    response_model=OrganizationalUnitCreateReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_organizational_unit_creation(
    organization_id: UUID,
    payload: OrganizationalUnitCreateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> OrganizationalUnitCreateReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.create_reconciled"
    require_orgunit_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceOrgUnitCreationReconciliationService.from_settings(
            db
        ).reconcile_creation(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] = {"final_state": "unknown"}
        if isinstance(error, OrgUnitCreateReconciliationError):
            metadata.update(
                {"correlation_id": error.correlation_id, "reconciliation_attempts": error.attempts}
            )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_organizational_unit",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise organizational_unit_http_error(error) from None
    unit = (
        organizational_unit_read(result.organizational_unit) if result.organizational_unit else None
    )
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_organizational_unit",
        object_id=result.organizational_unit.id if result.organizational_unit else organization.id,
        customer_id=organization.customer_id,
        outcome="success" if result.status == "verified" else "unknown",
        reason=None if result.status == "verified" else "state_not_observed",
        metadata=mutation_audit_metadata(
            {
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "final_state": result.status,
                "expected_path": result.expected_path,
            }
        ),
    )
    return OrganizationalUnitCreateReconciliationRead(
        status=result.status,
        organizational_unit=unit,
        expected_path=result.expected_path,
        attempts=result.attempts,
        correlation_id=result.correlation_id,
        message=result.message,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/orgunits/description/preview",
    response_model=OrganizationalUnitDescriptionPreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_organizational_unit_description(
    organization_id: UUID,
    payload: OrganizationalUnitDescriptionPreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> OrganizationalUnitDescriptionPreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.description_update_previewed"
    require_orgunit_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceOrgUnitDescriptionService.from_settings(db).preview_update(
            actor=current_user,
            session_binding=session_binding,
            organization_id=organization.id,
            org_unit_id=payload.org_unit_id,
            description=payload.description,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_organizational_unit",
            object_id=payload.org_unit_id,
            customer_id=organization.customer_id,
            outcome=(
                "rejected"
                if error.code
                in {
                    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_INVALID,
                    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_UNCHANGED,
                    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_TARGET_PROTECTED,
                    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_CLEAR_UNSUPPORTED,
                    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PRIVILEGE_REQUIRED,
                    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PENDING,
                }
                else "failure"
            ),
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {"google_reason": error.google_reason} if error.google_reason else None
            ),
        )
        raise organizational_unit_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_organizational_unit",
        object_id=result.org_unit_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata({"path": result.path, "description_change": True}),
    )
    return OrganizationalUnitDescriptionPreviewRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/orgunits/description",
    response_model=OrganizationalUnitDescriptionUpdateRead,
    tags=["google-workspace"],
)
def update_google_workspace_organizational_unit_description(
    organization_id: UUID,
    payload: OrganizationalUnitDescriptionUpdateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> OrganizationalUnitDescriptionUpdateRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.description_updated"
    require_orgunit_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceOrgUnitDescriptionService.from_settings(db).execute_update(
            actor=current_user,
            session_binding=session_binding,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] | None = (
            {"google_reason": error.google_reason} if error.google_reason else None
        )
        detail: dict[str, object] | None = None
        if isinstance(error, OrgUnitDescriptionAmbiguousError):
            metadata = {
                **(metadata or {}),
                "correlation_id": error.correlation_id,
                "reconciliation_available": True,
            }
            detail = {"correlation_id": error.correlation_id, "reconciliation_available": True}
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_organizational_unit",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome=(
                "unknown" if isinstance(error, OrgUnitDescriptionAmbiguousError) else "failure"
            ),
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        http_error = organizational_unit_http_error(error)
        if detail:
            http_error.detail.update(detail)
        raise http_error from None
    unit = organizational_unit_read(result.organizational_unit)
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_organizational_unit",
        object_id=result.organizational_unit.id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {"path": result.organizational_unit.path, "description_change": True}
        ),
    )
    return OrganizationalUnitDescriptionUpdateRead(
        organizational_unit=unit,
        previous_description=result.previous_description,
        outcome=result.outcome,
        message=result.message,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/orgunits/description/reconcile",
    response_model=OrganizationalUnitDescriptionReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_organizational_unit_description(
    organization_id: UUID,
    payload: OrganizationalUnitDescriptionUpdateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> OrganizationalUnitDescriptionReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.description_update_reconciled"
    require_orgunit_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceOrgUnitDescriptionReconciliationService.from_settings(
            db
        ).reconcile_update(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] = {"final_state": "unknown"}
        if isinstance(error, OrgUnitDescriptionReconciliationError):
            metadata.update(
                {"correlation_id": error.correlation_id, "reconciliation_attempts": error.attempts}
            )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_organizational_unit",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise organizational_unit_http_error(error) from None
    unit = (
        organizational_unit_read(result.organizational_unit) if result.organizational_unit else None
    )
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_organizational_unit",
        object_id=result.organizational_unit.id if result.organizational_unit else organization.id,
        customer_id=organization.customer_id,
        outcome="success" if result.status == "verified" else "unknown",
        reason=None if result.status == "verified" else "state_not_observed",
        metadata=mutation_audit_metadata(
            {
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "final_state": result.status,
                "description_change": True,
            }
        ),
    )
    return OrganizationalUnitDescriptionReconciliationRead(
        status=result.status,
        organizational_unit=unit,
        attempts=result.attempts,
        correlation_id=result.correlation_id,
        message=result.message,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/lookup",
    response_model=GoogleWorkspaceUserRead,
    tags=["google-workspace"],
)
def lookup_google_workspace_user(
    organization_id: UUID,
    payload: GoogleWorkspaceUserLookupRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserRead:
    organization = get_organization_or_404(db, organization_id)
    try:
        require_customer_admin_access(current_user, organization.customer_id)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action="google_workspace.user_lookup",
            object_type="organization",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason="organization_access_denied",
        )
        raise

    try:
        result = GoogleWorkspaceUserLookup.from_settings(db).lookup(
            actor=current_user,
            organization_id=organization.id,
            email=payload.email,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action="google_workspace.user_lookup",
            object_type="organization",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
        )
        raise HTTPException(
            status_code=GOOGLE_USER_LOOKUP_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
            detail={"code": error.code.value, "message": str(error)},
        ) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action="google_workspace.user_lookup",
        object_type="organization",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={"matched_by": result.matched_by},
    )
    return GoogleWorkspaceUserRead.model_validate(result, from_attributes=True)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/get",
    response_model=GoogleWorkspaceUserRead,
    tags=["google-workspace"],
)
def get_google_workspace_user_by_id(
    organization_id: UUID,
    payload: GoogleWorkspaceUserIdentityRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserRead:
    organization = get_organization_or_404(db, organization_id)
    require_customer_admin_access(current_user, organization.customer_id)
    try:
        result = GoogleWorkspaceUserLookup.from_settings(db).lookup_by_id(
            actor=current_user,
            organization_id=organization.id,
            user_id=payload.user_id,
        )
    except GoogleWorkspaceError as error:
        raise HTTPException(
            status_code=GOOGLE_USER_LOOKUP_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
            detail={"code": error.code.value, "message": str(error)},
        ) from None
    return GoogleWorkspaceUserRead.model_validate(result, from_attributes=True)


USER_STATUS_HTTP_STATUS = {
    **GOOGLE_USER_LOOKUP_HTTP_STATUS,
    GoogleWorkspaceErrorCode.GOOGLE_CONFLICT: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_SELF_PROTECTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_DELETED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_STATUS_UNKNOWN: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALREADY_SUSPENDED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_ALREADY_ACTIVE: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_SUSPENSION_REASON_UNSUPPORTED: (status.HTTP_409_CONFLICT),
    GoogleWorkspaceErrorCode.GOOGLE_USER_STATE_CHANGED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CONFIRMATION_INVALID: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CONFIRMATION_EXPIRED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CONFIRMATION_USED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_RECONCILIATION_NOT_AVAILABLE: (status.HTTP_409_CONFLICT),
    GoogleWorkspaceErrorCode.GOOGLE_USER_RECONCILIATION_EXPIRED: (status.HTTP_409_CONFLICT),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_UNCHANGED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_GUEST_PROTECTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_STATE_CHANGED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CONFIRMATION_INVALID: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CONFIRMATION_EXPIRED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CONFIRMATION_USED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_RECONCILIATION_NOT_AVAILABLE: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_RECONCILIATION_EXPIRED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PRIVILEGE_REQUIRED: status.HTTP_403_FORBIDDEN,
}

USER_CREATION_HTTP_STATUS = {
    **GOOGLE_USER_LOOKUP_HTTP_STATUS,
    GoogleWorkspaceErrorCode.GOOGLE_CONFLICT: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_INPUT_INVALID: (
        status.HTTP_422_UNPROCESSABLE_CONTENT
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_PASSWORD_INVALID: (
        status.HTTP_422_UNPROCESSABLE_CONTENT
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADMIN_REQUIRED: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_DOMAIN_INVALID: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ORGUNIT_INVALID: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADDRESS_CONFLICT: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_DELETED_CONFLICT: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_STATE_CHANGED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_INVALID: status.HTTP_400_BAD_REQUEST,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_EXPIRED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_USED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_RECONCILIATION_NOT_AVAILABLE: (
        status.HTTP_409_CONFLICT
    ),
    GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_RECONCILIATION_EXPIRED: status.HTTP_409_CONFLICT,
}
USER_CREATION_REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_INPUT_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_PASSWORD_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADMIN_REQUIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_DOMAIN_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ORGUNIT_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PENDING,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADDRESS_CONFLICT,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_DELETED_CONFLICT,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_STATE_CHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_RECONCILIATION_NOT_AVAILABLE,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_RECONCILIATION_EXPIRED,
    }
)


def user_creation_http_error(
    error: GoogleWorkspaceError,
    *,
    extra_detail: dict[str, object] | None = None,
) -> HTTPException:
    detail: dict[str, object] = {"code": error.code.value, "message": str(error)}
    if extra_detail:
        detail.update(extra_detail)
    return HTTPException(
        status_code=USER_CREATION_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
        detail=detail,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/create/preview",
    response_model=GoogleWorkspaceUserCreationPreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_user_creation(
    organization_id: UUID,
    payload: GoogleWorkspaceUserCreationPreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserCreationPreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user.create_previewed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserCreationService.from_settings(db).preview_creation(
            actor=current_user,
            organization_id=organization.id,
            **payload.model_dump(),
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_CREATION_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {"domain_name": payload.domain_name, "org_unit_id": payload.org_unit_id}
            ),
        )
        raise user_creation_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "domain_name": result.domain_name,
                "org_unit_id": result.org_unit_id,
                "org_unit_path": result.org_unit_path,
                "next_login_change_required": result.change_password_at_next_login,
                "collision_check": result.collision_check,
            }
        ),
    )
    return GoogleWorkspaceUserCreationPreviewRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/create",
    response_model=GoogleWorkspaceUserCreationRead,
    tags=["google-workspace"],
)
def create_google_workspace_user(
    organization_id: UUID,
    payload: GoogleWorkspaceUserCreationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserCreationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user.created"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserCreationService.from_settings(db).execute_creation(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
            initial_password=payload.initial_password.get_secret_value(),
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] | None = None
        detail: dict[str, object] | None = None
        if isinstance(error, UserCreationAmbiguousError):
            metadata = {
                "correlation_id": error.correlation_id,
                "reconciliation_available": True,
            }
            detail = {
                "correlation_id": error.correlation_id,
                "reconciliation_available": True,
            }
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_CREATION_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise user_creation_http_error(error, extra_detail=detail) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.google_user_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "outcome": result.outcome,
                "org_unit_path": result.org_unit_path,
                "next_login_change_required": result.change_password_at_next_login,
            }
        ),
    )
    return GoogleWorkspaceUserCreationRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/create/reconcile",
    response_model=GoogleWorkspaceUserCreationReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_user_creation(
    organization_id: UUID,
    payload: UserStatusMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserCreationReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user.create_reconciled"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserCreationReconciliationService.from_settings(
            db
        ).reconcile_creation(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] = {"final_state": "unknown"}
        if isinstance(error, UserCreationReconciliationError):
            metadata.update(
                {
                    "correlation_id": error.correlation_id,
                    "reconciliation_attempts": error.attempts,
                }
            )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_CREATION_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise user_creation_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.observed_google_user_id or organization.id,
        customer_id=organization.customer_id,
        outcome="unknown",
        reason=result.status,
        metadata=mutation_audit_metadata(
            {
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "final_state": result.status,
            }
        ),
    )
    return GoogleWorkspaceUserCreationReconciliationRead(**result.__dict__)


USER_ALIAS_REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SELF_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_INPUT_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_DOMAIN_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_QUOTA_EXCEEDED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_ALREADY_EXISTS,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_NON_EDITABLE,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_ADDRESS_CONFLICT,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_DELETED_CONFLICT,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_STATE_CHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_TYPED_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_RECONCILIATION_NOT_AVAILABLE,
    }
)


def user_alias_http_error(
    error: GoogleWorkspaceError,
    *,
    extra_detail: dict[str, object] | None = None,
) -> HTTPException:
    detail: dict[str, object] = {"code": error.code.value, "message": str(error)}
    if extra_detail:
        detail.update(extra_detail)
    return HTTPException(
        status_code=(
            status.HTTP_409_CONFLICT
            if error.code in USER_ALIAS_REJECTION_CODES
            else status.HTTP_502_BAD_GATEWAY
        ),
        detail=detail,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/aliases/inventory",
    response_model=UserAliasInventoryRead,
    tags=["google-workspace"],
)
def get_google_workspace_user_alias_inventory(
    organization_id: UUID,
    payload: UserAliasInventoryRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> UserAliasInventoryRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_alias.inventory_viewed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserAliasService.from_settings(db).inventory(
            actor=current_user,
            organization_id=organization.id,
            target_google_id=payload.target_google_id,
        )
    except GoogleWorkspaceError as error:
        raise user_alias_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "editable_alias_count": len(result.editable_aliases),
                "non_editable_alias_count": len(result.non_editable_aliases),
                "read_only": True,
            }
        ),
    )
    return UserAliasInventoryRead(**result.__dict__)


def _preview_user_alias_change(
    *,
    operation: str,
    organization_id: UUID,
    payload: UserAliasPreviewRequest,
    db: Session,
    current_user: User,
) -> UserAliasPreviewRead:
    organization = get_organization_or_404(db, organization_id)
    action = f"google_workspace.user_alias.{operation}_previewed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    service = GoogleWorkspaceUserAliasService.from_settings(db)
    try:
        result = (
            service.preview_add(
                actor=current_user,
                organization_id=organization.id,
                target_google_id=payload.target_google_id,
                alias=payload.alias,
            )
            if operation == "add"
            else service.preview_remove(
                actor=current_user,
                organization_id=organization.id,
                target_google_id=payload.target_google_id,
                alias=payload.alias,
            )
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=payload.target_google_id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_ALIAS_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata({"alias_operation": operation}),
        )
        raise user_alias_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "alias_operation": operation,
                "correlation_id": result.correlation_id,
                "alias": result.alias,
            }
        ),
    )
    return UserAliasPreviewRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/aliases/add/preview",
    response_model=UserAliasPreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_user_alias_add(
    organization_id: UUID,
    payload: UserAliasPreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserAliasPreviewRead:
    no_store(response)
    return _preview_user_alias_change(
        operation="add",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/aliases/remove/preview",
    response_model=UserAliasPreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_user_alias_remove(
    organization_id: UUID,
    payload: UserAliasPreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserAliasPreviewRead:
    no_store(response)
    return _preview_user_alias_change(
        operation="remove",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


def _execute_user_alias_change(
    *,
    operation: str,
    organization_id: UUID,
    payload: UserAliasMutationRequest,
    db: Session,
    current_user: User,
) -> UserAliasMutationRead:
    organization = get_organization_or_404(db, organization_id)
    action = (
        "google_workspace.user_alias.added"
        if operation == "add"
        else "google_workspace.user_alias.removed"
    )
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserAliasService.from_settings(db).execute(
            actor=current_user,
            organization_id=organization.id,
            operation="user_alias_add" if operation == "add" else "user_alias_remove",
            **payload.model_dump(),
        )
    except GoogleWorkspaceError as error:
        detail = (
            {"correlation_id": error.correlation_id, "reconciliation_available": True}
            if isinstance(error, UserAliasAmbiguousError)
            else None
        )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_ALIAS_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {"alias_operation": operation, "alias": payload.alias, **(detail or {})}
            ),
        )
        raise user_alias_http_error(error, extra_detail=detail) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {"alias_operation": operation, "alias": result.alias, "outcome": result.outcome}
        ),
    )
    return UserAliasMutationRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/aliases/add",
    response_model=UserAliasMutationRead,
    tags=["google-workspace"],
)
def add_google_workspace_user_alias(
    organization_id: UUID,
    payload: UserAliasMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserAliasMutationRead:
    no_store(response)
    return _execute_user_alias_change(
        operation="add",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/aliases/remove",
    response_model=UserAliasMutationRead,
    tags=["google-workspace"],
)
def remove_google_workspace_user_alias(
    organization_id: UUID,
    payload: UserAliasMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserAliasMutationRead:
    no_store(response)
    return _execute_user_alias_change(
        operation="remove",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/aliases/reconcile",
    response_model=UserAliasReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_user_alias(
    organization_id: UUID,
    payload: UserAliasReconciliationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserAliasReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_alias.reconciled"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserAliasService.from_settings(db).reconcile(
            actor=current_user, organization_id=organization.id, **payload.model_dump()
        )
    except GoogleWorkspaceError as error:
        raise user_alias_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        outcome="unknown",
        reason=result.status,
        metadata=mutation_audit_metadata(
            {
                "alias_operation": result.operation,
                "alias": result.alias,
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "final_state": result.status,
            }
        ),
    )
    return UserAliasReconciliationRead(**result.__dict__)


GROUP_ALIAS_REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_INPUT_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_DOMAIN_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_QUOTA_EXCEEDED,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ALREADY_EXISTS,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_NON_EDITABLE,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ADDRESS_CONFLICT,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_DELETED_CONFLICT,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_TYPED_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_NOT_AVAILABLE,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_EXPIRED,
    }
)


def group_alias_http_error(
    error: GoogleWorkspaceError,
    *,
    extra_detail: dict[str, object] | None = None,
) -> HTTPException:
    detail: dict[str, object] = {"code": error.code.value, "message": str(error)}
    if extra_detail:
        detail.update(extra_detail)
    if error.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED:
        status_code = status.HTTP_403_FORBIDDEN
    elif error.code in GROUP_HTTP_STATUS:
        status_code = GROUP_HTTP_STATUS[error.code]
    elif error.code in GROUP_ALIAS_REJECTION_CODES:
        status_code = status.HTTP_409_CONFLICT
    else:
        status_code = status.HTTP_502_BAD_GATEWAY
    return HTTPException(status_code=status_code, detail=detail)


def _group_alias_outcome(error: GoogleWorkspaceError) -> str:
    return "rejected" if error.code in GROUP_ALIAS_REJECTION_CODES else "failure"


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/aliases/inventory",
    response_model=GroupAliasInventoryRead,
    tags=["google-workspace"],
)
def get_google_workspace_group_alias_inventory(
    organization_id: UUID,
    payload: GroupAliasInventoryRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GroupAliasInventoryRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_alias.inventory_viewed"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupAliasService.from_settings(db).inventory(
            actor=current_user,
            organization_id=organization.id,
            group_google_id=payload.group_google_id,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=payload.group_google_id,
            customer_id=organization.customer_id,
            outcome=_group_alias_outcome(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata({"read_only": True}),
        )
        raise group_alias_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=result.group_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "editable_alias_count": len(result.editable_aliases),
                "non_editable_alias_count": len(result.non_editable_aliases),
                "read_only": True,
            }
        ),
    )
    return GroupAliasInventoryRead(**result.__dict__)


def _preview_group_alias_change(
    *,
    operation: str,
    organization_id: UUID,
    payload: GroupAliasPreviewRequest,
    response: Response,
    db: Session,
    current_user: User,
    session_binding: str,
) -> GroupAliasPreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = f"google_workspace.group_alias.{operation}_previewed"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    service = GoogleWorkspaceGroupAliasService.from_settings(db)
    preview = service.preview_add if operation == "add" else service.preview_remove
    try:
        result = preview(
            actor=current_user,
            organization_id=organization.id,
            group_google_id=payload.group_google_id,
            alias=payload.alias,
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=payload.group_google_id,
            customer_id=organization.customer_id,
            outcome=_group_alias_outcome(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata({"alias_operation": operation}),
        )
        raise group_alias_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=result.group_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata({"alias_operation": operation, "alias": result.alias}),
    )
    return GroupAliasPreviewRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/aliases/add/preview",
    response_model=GroupAliasPreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_group_alias_add(
    organization_id: UUID,
    payload: GroupAliasPreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupAliasPreviewRead:
    return _preview_group_alias_change(
        operation="add",
        organization_id=organization_id,
        payload=payload,
        response=response,
        db=db,
        current_user=current_user,
        session_binding=session_binding,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/aliases/remove/preview",
    response_model=GroupAliasPreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_group_alias_remove(
    organization_id: UUID,
    payload: GroupAliasPreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupAliasPreviewRead:
    return _preview_group_alias_change(
        operation="remove",
        organization_id=organization_id,
        payload=payload,
        response=response,
        db=db,
        current_user=current_user,
        session_binding=session_binding,
    )


def _execute_group_alias_change(
    *,
    operation: str,
    organization_id: UUID,
    payload: GroupAliasMutationRequest,
    response: Response,
    db: Session,
    current_user: User,
    session_binding: str,
) -> GroupAliasMutationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = (
        "google_workspace.group_alias.added"
        if operation == "add"
        else "google_workspace.group_alias.removed"
    )
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupAliasService.from_settings(db).execute(
            actor=current_user,
            organization_id=organization.id,
            operation="group_alias_add" if operation == "add" else "group_alias_remove",
            confirmation_token=payload.confirmation_token,
            alias=payload.alias,
            typed_confirmation=payload.typed_confirmation,
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        detail = (
            {"correlation_id": error.correlation_id, "reconciliation_available": True}
            if isinstance(error, GroupAliasAmbiguousError)
            else None
        )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome=_group_alias_outcome(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {"alias_operation": operation, "alias": payload.alias, **(detail or {})}
            ),
        )
        raise group_alias_http_error(error, extra_detail=detail) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=result.group_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {"alias_operation": operation, "alias": result.alias, "outcome": result.outcome}
        ),
    )
    return GroupAliasMutationRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/aliases/add",
    response_model=GroupAliasMutationRead,
    tags=["google-workspace"],
)
def add_google_workspace_group_alias(
    organization_id: UUID,
    payload: GroupAliasMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupAliasMutationRead:
    return _execute_group_alias_change(
        operation="add",
        organization_id=organization_id,
        payload=payload,
        response=response,
        db=db,
        current_user=current_user,
        session_binding=session_binding,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/aliases/remove",
    response_model=GroupAliasMutationRead,
    tags=["google-workspace"],
)
def remove_google_workspace_group_alias(
    organization_id: UUID,
    payload: GroupAliasMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupAliasMutationRead:
    return _execute_group_alias_change(
        operation="remove",
        organization_id=organization_id,
        payload=payload,
        response=response,
        db=db,
        current_user=current_user,
        session_binding=session_binding,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/aliases/resolve-unknown",
    response_model=GroupAliasReconciliationRead,
    tags=["google-workspace"],
)
def resolve_unknown_google_workspace_group_alias(
    organization_id: UUID,
    payload: GroupAliasUnknownResolutionRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GroupAliasReconciliationRead:
    """Customer-admin escape for an unresolved outcome whose token or window is gone."""
    no_store(response)

    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_alias.unknown_resolved"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupAliasService.from_settings(db).acknowledge_unknown(
            actor=current_user,
            organization_id=organization.id,
            correlation_id=payload.correlation_id,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome=_group_alias_outcome(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata({"correlation_id": str(payload.correlation_id)}),
        )
        raise group_alias_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=result.group_google_id,
        customer_id=organization.customer_id,
        outcome="success",
        reason=result.status,
        metadata=mutation_audit_metadata(
            {
                "alias_operation": result.operation,
                "alias": result.alias,
                "correlation_id": result.correlation_id,
                "final_state": result.status,
            }
        ),
    )
    return GroupAliasReconciliationRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/aliases/reconcile",
    response_model=GroupAliasReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_group_alias(
    organization_id: UUID,
    payload: GroupAliasReconciliationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GroupAliasReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_alias.reconciled"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupAliasService.from_settings(db).reconcile(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
            alias=payload.alias,
        )
    except GoogleWorkspaceError as error:
        raise group_alias_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=result.group_google_id,
        customer_id=organization.customer_id,
        outcome="unknown",
        reason=result.status,
        metadata=mutation_audit_metadata(
            {
                "alias_operation": result.operation,
                "alias": result.alias,
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "final_state": result.status,
            }
        ),
    )
    return GroupAliasReconciliationRead(**result.__dict__)


PASSWORD_REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_INPUT_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_POLICY_REJECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_STATE_UNAVAILABLE,
        GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_UNCHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_STATE_CHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_TYPED_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_RECONCILIATION_NOT_AVAILABLE,
        GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SELF_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED,
    }
)


def password_http_error(
    error: GoogleWorkspaceError,
    *,
    extra_detail: dict[str, object] | None = None,
) -> HTTPException:
    detail: dict[str, object] = {"code": error.code.value, "message": str(error)}
    if extra_detail:
        detail.update(extra_detail)
    if error.code in {
        GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_REAUTHENTICATION_FAILED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_REAUTHENTICATION_REQUIRED,
    }:
        code = status.HTTP_401_UNAUTHORIZED
    elif error.code in {
        GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_PRIVILEGE_REQUIRED,
        GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN,
    }:
        code = status.HTTP_403_FORBIDDEN
    elif error.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED:
        code = status.HTTP_403_FORBIDDEN
    elif error.code in PASSWORD_REJECTION_CODES:
        code = status.HTTP_409_CONFLICT
    else:
        # Share the Directory mapping (429 rate limit, 503/504 transport, 409 connector and
        # credential configuration) with the sibling user families; 502 remains the fallback.
        code = GOOGLE_USER_LOOKUP_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY)
    return HTTPException(status_code=code, detail=detail)


def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/password/reauthenticate",
    response_model=UserPasswordReauthenticateRead,
    tags=["google-workspace"],
)
def reauthenticate_google_workspace_user_password_operation(
    organization_id: UUID,
    payload: UserPasswordReauthenticateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserPasswordReauthenticateRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_password.reauthenticated"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserPasswordService.from_settings(db).reauthenticate(
            actor=current_user,
            organization_id=organization.id,
            target_google_id=payload.target_google_id,
            operation=payload.operation,
            password=payload.password.get_secret_value(),
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=payload.target_google_id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason=error.code.value,
            metadata=mutation_audit_metadata({"operation": payload.operation}),
        )
        raise password_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=payload.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {"operation": payload.operation, "recent_reauthentication": True}
        ),
    )
    return UserPasswordReauthenticateRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/password/preview",
    response_model=UserPasswordPreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_user_password_operation(
    organization_id: UUID,
    payload: UserPasswordPreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserPasswordPreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_password.previewed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserPasswordService.from_settings(db).preview(
            actor=current_user,
            organization_id=organization.id,
            session_binding=session_binding,
            **payload.model_dump(),
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=payload.target_google_id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in PASSWORD_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {
                    "operation": payload.operation,
                    "reason_category": payload.reason,
                    "requested_next_login_change": payload.change_password_at_next_login,
                }
            ),
        )
        raise password_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "operation": result.operation,
                "reason_category": result.reason,
                "requested_next_login_change": result.proposed_change_password_at_next_login,
                "recent_reauthentication": True,
            }
        ),
    )
    return UserPasswordPreviewRead(**result.__dict__)


def _execute_user_password_operation(
    *,
    operation: str,
    organization_id: UUID,
    payload: UserPasswordResetRequest | UserPasswordSettingRequest,
    response: Response,
    db: Session,
    current_user: User,
    session_binding: str,
) -> UserPasswordMutationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = (
        "google_workspace.user_password.reset"
        if operation == "password_reset"
        else "google_workspace.user_password.change_required_updated"
    )
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    service = GoogleWorkspaceUserPasswordService.from_settings(db)
    try:
        common = {
            "actor": current_user,
            "organization_id": organization.id,
            "confirmation_token": payload.confirmation_token,
            "typed_confirmation": payload.typed_confirmation,
            "reason": payload.reason,
            "change_password_at_next_login": payload.change_password_at_next_login,
            "session_binding": session_binding,
        }
        result = (
            service.execute_reset(**common, new_password=payload.new_password.get_secret_value())
            if isinstance(payload, UserPasswordResetRequest)
            else service.execute_setting(**common)
        )
    except GoogleWorkspaceError as error:
        confirmation = db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization.id,
                GoogleWorkspaceUserUpdateConfirmation.token_digest
                == confirmation_token_digest(payload.confirmation_token),
            )
        )
        confirmation_consumed = bool(
            confirmation is not None and confirmation.consumed_at is not None
        )
        detail = (
            {"correlation_id": error.correlation_id, "reconciliation_available": True}
            if isinstance(error, UserPasswordAmbiguousError)
            else None
        )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=(confirmation.target_google_id if confirmation else organization.id),
            customer_id=organization.customer_id,
            outcome="unknown" if isinstance(error, UserPasswordAmbiguousError) else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {
                    "operation": operation,
                    "reason_category": payload.reason,
                    "requested_next_login_change": payload.change_password_at_next_login,
                    "confirmation_consumed": confirmation_consumed,
                    **(detail or {}),
                }
            ),
        )
        raise password_http_error(error, extra_detail=detail) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "operation": operation,
                "reason_category": payload.reason,
                "requested_next_login_change": payload.change_password_at_next_login,
                "outcome": result.outcome,
                "confirmation_consumed": True,
            }
        ),
    )
    return UserPasswordMutationRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/password/reset",
    response_model=UserPasswordMutationRead,
    tags=["google-workspace"],
)
def reset_google_workspace_user_password(
    organization_id: UUID,
    payload: UserPasswordResetRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserPasswordMutationRead:
    return _execute_user_password_operation(
        operation="password_reset",
        organization_id=organization_id,
        payload=payload,
        response=response,
        db=db,
        current_user=current_user,
        session_binding=session_binding,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/password/change-required",
    response_model=UserPasswordMutationRead,
    tags=["google-workspace"],
)
def update_google_workspace_user_password_change_required(
    organization_id: UUID,
    payload: UserPasswordSettingRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserPasswordMutationRead:
    return _execute_user_password_operation(
        operation="password_change_required",
        organization_id=organization_id,
        payload=payload,
        response=response,
        db=db,
        current_user=current_user,
        session_binding=session_binding,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/password/reconcile",
    response_model=UserPasswordReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_user_password_operation(
    organization_id: UUID,
    payload: UserPasswordReconciliationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserPasswordReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_password.reconciled"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserPasswordService.from_settings(db).reconcile(
            actor=current_user, organization_id=organization.id, **payload.model_dump()
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in PASSWORD_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {
                    "reason_category": payload.reason,
                    "requested_next_login_change": payload.change_password_at_next_login,
                }
            ),
        )
        raise password_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        outcome="unknown" if result.status == "unknown" else "success",
        reason=result.status,
        metadata=mutation_audit_metadata(
            {
                "operation": result.operation,
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "final_state": result.status,
            }
        ),
    )
    return UserPasswordReconciliationRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/password/resolve-unknown",
    response_model=UserPasswordUnknownResolutionRead,
    tags=["google-workspace"],
)
def resolve_unknown_google_workspace_user_password_reset(
    organization_id: UUID,
    payload: UserPasswordUnknownResolutionRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserPasswordUnknownResolutionRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_password.unknown_acknowledged"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserPasswordService.from_settings(db).acknowledge_unknown_reset(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in PASSWORD_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata({"operation": "password_reset"}),
        )
        raise password_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        outcome="unknown",
        reason=result.status,
        metadata=mutation_audit_metadata(
            {"operation": result.operation, "final_state": result.status}
        ),
    )
    return UserPasswordUnknownResolutionRead(**result.__dict__)


USER_UPDATE_REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SELF_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_INPUT_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_UNCHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_AMBIGUOUS_PROFILE,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_STATE_CHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_RENAME_DOMAIN_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_RENAME_ADDRESS_CONFLICT,
        GoogleWorkspaceErrorCode.GOOGLE_USER_RENAME_TYPED_CONFIRMATION_INVALID,
    }
)


def user_update_http_error(
    error: GoogleWorkspaceError,
    *,
    extra_detail: dict[str, object] | None = None,
) -> HTTPException:
    detail: dict[str, object] = {"code": error.code.value, "message": str(error)}
    if extra_detail:
        detail.update(extra_detail)
    return HTTPException(
        status_code=(
            status.HTTP_409_CONFLICT
            if error.code in USER_UPDATE_REJECTION_CODES
            else status.HTTP_502_BAD_GATEWAY
        ),
        detail=detail,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/profile/preview",
    response_model=GoogleWorkspaceUserProfilePreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_user_profile_update(
    organization_id: UUID,
    payload: GoogleWorkspaceUserProfilePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserProfilePreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user.profile_update_previewed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    changes = payload.changes.model_dump(exclude_unset=True)
    try:
        result = GoogleWorkspaceUserUpdateService.from_settings(db).preview_profile(
            actor=current_user,
            organization_id=organization.id,
            target_google_id=payload.target_google_id,
            changes=changes,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=payload.target_google_id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_UPDATE_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata({"changed_fields": sorted(changes)}),
        )
        raise user_update_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "correlation_id": result.correlation_id,
                "changed_fields": [change.field for change in result.changes],
            }
        ),
    )
    return GoogleWorkspaceUserProfilePreviewRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/profile",
    response_model=GoogleWorkspaceUserProfileMutationRead,
    tags=["google-workspace"],
)
def update_google_workspace_user_profile(
    organization_id: UUID,
    payload: GoogleWorkspaceUserProfileMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserProfileMutationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user.profile_updated"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    changes = payload.changes.model_dump(exclude_unset=True)
    try:
        result = GoogleWorkspaceUserUpdateService.from_settings(db).execute_profile(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
            changes=changes,
        )
    except GoogleWorkspaceError as error:
        detail = (
            {"correlation_id": error.correlation_id, "reconciliation_available": True}
            if isinstance(error, UserUpdateAmbiguousError)
            else None
        )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_UPDATE_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata({"changed_fields": sorted(changes), **(detail or {})}),
        )
        raise user_update_http_error(error, extra_detail=detail) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {"changed_fields": result.changed_fields, "outcome": result.outcome}
        ),
    )
    return GoogleWorkspaceUserProfileMutationRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/rename/preview",
    response_model=GoogleWorkspaceUserRenamePreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_user_rename(
    organization_id: UUID,
    payload: GoogleWorkspaceUserRenamePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserRenamePreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user.rename_previewed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserUpdateService.from_settings(db).preview_rename(
            actor=current_user,
            organization_id=organization.id,
            target_google_id=payload.target_google_id,
            new_primary_email=payload.new_primary_email,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=payload.target_google_id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_UPDATE_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata({"changed_fields": ["primary_email"]}),
        )
        raise user_update_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "correlation_id": result.correlation_id,
                "changed_fields": ["primary_email"],
                "destination_domain": result.destination_domain,
            }
        ),
    )
    return GoogleWorkspaceUserRenamePreviewRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/rename",
    response_model=GoogleWorkspaceUserRenameRead,
    tags=["google-workspace"],
)
def rename_google_workspace_user(
    organization_id: UUID,
    payload: GoogleWorkspaceUserRenameRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserRenameRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user.renamed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserUpdateService.from_settings(db).execute_rename(
            actor=current_user,
            organization_id=organization.id,
            **payload.model_dump(),
        )
    except GoogleWorkspaceError as error:
        detail = (
            {"correlation_id": error.correlation_id, "reconciliation_available": True}
            if isinstance(error, UserUpdateAmbiguousError)
            else None
        )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_UPDATE_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {"changed_fields": ["primary_email"], **(detail or {})}
            ),
        )
        raise user_update_http_error(error, extra_detail=detail) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "changed_fields": ["primary_email"],
                "outcome": result.outcome,
                "old_address_alias_observed": result.old_address_alias_observed,
            }
        ),
    )
    return GoogleWorkspaceUserRenameRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/update/reconcile",
    response_model=GoogleWorkspaceUserUpdateReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_user_update(
    organization_id: UUID,
    payload: GoogleWorkspaceUserUpdateReconciliationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserUpdateReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user.update_reconciled"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserUpdateService.from_settings(db).reconcile(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
            changes=(payload.changes.model_dump(exclude_unset=True) if payload.changes else None),
            new_primary_email=payload.new_primary_email,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata({"final_state": "unknown"}),
        )
        raise user_update_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        outcome="unknown" if result.status != "verified" else "success",
        reason=result.status,
        metadata=mutation_audit_metadata(
            {
                "operation": result.operation,
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "final_state": result.status,
            }
        ),
    )
    return GoogleWorkspaceUserUpdateReconciliationRead(**result.__dict__)


USER_STATUS_REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SELF_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_STATUS_UNKNOWN,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALREADY_SUSPENDED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ALREADY_ACTIVE,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SUSPENSION_REASON_UNSUPPORTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_STATE_CHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_RECONCILIATION_NOT_AVAILABLE,
        GoogleWorkspaceErrorCode.GOOGLE_USER_RECONCILIATION_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_UNCHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_GUEST_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_STATE_CHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_RECONCILIATION_NOT_AVAILABLE,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_RECONCILIATION_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PRIVILEGE_REQUIRED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PENDING,
    }
)


def user_status_http_error(
    error: GoogleWorkspaceError,
    *,
    extra_detail: dict[str, object] | None = None,
) -> HTTPException:
    detail: dict[str, object] = {"code": error.code.value, "message": str(error)}
    if extra_detail:
        detail.update(extra_detail)
    return HTTPException(
        status_code=USER_STATUS_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
        detail=detail,
    )


def require_user_status_admin(
    *, db: Session, current_user: User, organization: Organization, action: str
) -> None:
    try:
        require_customer_admin_access(current_user, organization.customer_id)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason="organization_access_denied",
        )
        raise


def preview_user_status_change(
    *,
    operation: UserStatusOperation,
    organization_id: UUID,
    payload: UserStatusPreviewRequest,
    db: Session,
    current_user: User,
) -> UserStatusPreviewRead:
    organization = get_organization_or_404(db, organization_id)
    action = f"google_workspace.user.{operation}_previewed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserStatusService.from_settings(db).preview_change(
            actor=current_user,
            organization_id=organization.id,
            operation=operation,
            user_email=payload.user_email,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=getattr(error, "target_google_id", None) or organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_STATUS_REJECTION_CODES else "failure",
            reason=error.code.value,
        )
        raise user_status_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "operation": operation,
                "correlation_id": result.correlation_id,
                "previous_suspended": result.previous_suspended,
                "requested_suspended": result.requested_suspended,
            }
        ),
    )
    return UserStatusPreviewRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/suspend/preview",
    response_model=UserStatusPreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_user_suspend(
    organization_id: UUID,
    payload: UserStatusPreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserStatusPreviewRead:
    no_store(response)
    return preview_user_status_change(
        operation="suspend",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/reactivate/preview",
    response_model=UserStatusPreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_user_reactivate(
    organization_id: UUID,
    payload: UserStatusPreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserStatusPreviewRead:
    no_store(response)
    return preview_user_status_change(
        operation="reactivate",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


def execute_user_status_change(
    *,
    operation: UserStatusOperation,
    organization_id: UUID,
    payload: UserStatusMutationRequest,
    db: Session,
    current_user: User,
) -> UserStatusMutationRead:
    organization = get_organization_or_404(db, organization_id)
    action = f"google_workspace.user.{'suspended' if operation == 'suspend' else 'reactivated'}"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserStatusService.from_settings(db).execute_change(
            actor=current_user,
            organization_id=organization.id,
            operation=operation,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] | None = None
        detail: dict[str, object] | None = None
        if isinstance(error, UserStatusMutationAmbiguousError):
            metadata = {
                "correlation_id": error.correlation_id,
                "timeout_occurred": error.code == GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT,
                "reconciliation_available": True,
            }
            detail = {
                "correlation_id": error.correlation_id,
                "reconciliation_available": True,
            }
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=getattr(error, "target_google_id", None) or organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_STATUS_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise user_status_http_error(error, extra_detail=detail) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "operation": operation,
                "previous_suspended": result.previous_suspended,
                "suspended": result.suspended,
            }
        ),
    )
    return UserStatusMutationRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/suspend",
    response_model=UserStatusMutationRead,
    tags=["google-workspace"],
)
def suspend_google_workspace_user(
    organization_id: UUID,
    payload: UserStatusMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserStatusMutationRead:
    no_store(response)
    return execute_user_status_change(
        operation="suspend",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/reactivate",
    response_model=UserStatusMutationRead,
    tags=["google-workspace"],
)
def reactivate_google_workspace_user(
    organization_id: UUID,
    payload: UserStatusMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserStatusMutationRead:
    no_store(response)
    return execute_user_status_change(
        operation="reactivate",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


def reconcile_user_status_change(
    *,
    operation: UserStatusOperation,
    organization_id: UUID,
    payload: UserStatusMutationRequest,
    db: Session,
    current_user: User,
) -> UserStatusReconciliationRead:
    organization = get_organization_or_404(db, organization_id)
    action = f"google_workspace.user.{operation}_reconciled"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserStatusReconciliationService.from_settings(db).reconcile_change(
            actor=current_user,
            organization_id=organization.id,
            operation=operation,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] = {"final_state": "unknown"}
        if isinstance(error, UserStatusReconciliationError):
            metadata.update(
                {
                    "correlation_id": error.correlation_id,
                    "reconciliation_attempts": error.attempts,
                }
            )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=getattr(error, "target_google_id", None) or organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_STATUS_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise user_status_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        outcome="success" if result.status == "verified" else "unknown",
        reason=None if result.status == "verified" else "state_not_observed",
        metadata=mutation_audit_metadata(
            {
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "final_state": result.status,
                "observed_suspended": result.observed_suspended,
            }
        ),
    )
    return UserStatusReconciliationRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/suspend/reconcile",
    response_model=UserStatusReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_user_suspend(
    organization_id: UUID,
    payload: UserStatusMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserStatusReconciliationRead:
    no_store(response)
    return reconcile_user_status_change(
        operation="suspend",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/reactivate/reconcile",
    response_model=UserStatusReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_user_reactivate(
    organization_id: UUID,
    payload: UserStatusMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserStatusReconciliationRead:
    no_store(response)
    return reconcile_user_status_change(
        operation="reactivate",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/orgunit/preview",
    response_model=UserOrgUnitMovePreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_user_orgunit_move(
    organization_id: UUID,
    payload: UserOrgUnitMovePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserOrgUnitMovePreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user.orgunit_move_previewed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserOrgUnitService.from_settings(db).preview_move(
            actor=current_user,
            session_binding=session_binding,
            organization_id=organization.id,
            user_id=payload.user_id,
            destination_org_unit_id=payload.destination_org_unit_id,
        )
    except GoogleWorkspaceError as error:
        metadata = {"google_reason": error.google_reason} if error.google_reason else None
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=getattr(error, "target_google_id", None) or organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_STATUS_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise user_status_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "correlation_id": result.correlation_id,
                "source_org_unit_path": result.source_org_unit_path,
                "destination_org_unit_path": result.destination_org_unit_path,
                **move_admin_coverage_audit_metadata(result.admin_coverage),
            }
        ),
    )
    return UserOrgUnitMovePreviewRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/orgunit",
    response_model=UserOrgUnitMoveRead,
    tags=["google-workspace"],
)
def move_google_workspace_user_orgunit(
    organization_id: UUID,
    payload: UserOrgUnitMoveRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserOrgUnitMoveRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user.orgunit_moved"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserOrgUnitService.from_settings(db).execute_move(
            actor=current_user,
            session_binding=session_binding,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] | None = (
            {"google_reason": error.google_reason} if error.google_reason else None
        )
        detail: dict[str, object] | None = None
        if isinstance(error, UserOrgUnitMutationAmbiguousError):
            metadata = {
                **(metadata or {}),
                "correlation_id": error.correlation_id,
                "reconciliation_available": True,
            }
            detail = {
                "correlation_id": error.correlation_id,
                "reconciliation_available": True,
            }
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=getattr(error, "target_google_id", None) or organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_STATUS_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise user_status_http_error(error, extra_detail=detail) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "previous_org_unit_path": result.previous_org_unit_path,
                "org_unit_path": result.org_unit_path,
            }
        ),
    )
    return UserOrgUnitMoveRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/orgunit/reconcile",
    response_model=UserOrgUnitMoveReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_user_orgunit_move(
    organization_id: UUID,
    payload: UserOrgUnitMoveRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserOrgUnitMoveReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user.orgunit_move_reconciled"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserOrgUnitReconciliationService.from_settings(db).reconcile_move(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] = {"final_state": "unknown"}
        if isinstance(error, UserOrgUnitReconciliationError):
            metadata.update(
                {
                    "correlation_id": error.correlation_id,
                    "reconciliation_attempts": error.attempts,
                }
            )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=getattr(error, "target_google_id", None) or organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in USER_STATUS_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise user_status_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        outcome="success" if result.status == "verified" else "unknown",
        reason=None if result.status == "verified" else "state_not_observed",
        metadata=mutation_audit_metadata(
            {
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "final_state": result.status,
                "observed_org_unit_path": result.observed_org_unit_path,
            }
        ),
    )
    return UserOrgUnitMoveReconciliationRead(**result.__dict__)


def require_gmail_delegate_admin(
    *,
    db: Session,
    current_user: User,
    organization: Organization,
    action: str,
) -> None:
    try:
        require_customer_admin_access(current_user, organization.customer_id)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_mailbox",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason="organization_access_denied",
        )
        raise


def gmail_delegate_http_error(
    error: GoogleWorkspaceError,
    *,
    extra_detail: dict[str, object] | None = None,
) -> HTTPException:
    detail: dict[str, object] = {"code": error.code.value, "message": str(error)}
    if extra_detail:
        detail.update(extra_detail)
    return HTTPException(
        status_code=GMAIL_DELEGATE_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
        detail=detail,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/gmail-delegates/list",
    response_model=GmailDelegateListRead,
    tags=["google-workspace"],
)
def list_google_workspace_gmail_delegates(
    organization_id: UUID,
    payload: GmailDelegateListRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GmailDelegateListRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.gmail_delegate.listed"
    require_gmail_delegate_admin(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
    )
    try:
        result = GoogleWorkspaceGmailDelegationService.from_settings(db).list_delegates(
            actor=current_user,
            organization_id=organization.id,
            owner_email=payload.owner_email,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_mailbox",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata={"owner_primary_email": payload.owner_email},
        )
        raise gmail_delegate_http_error(error) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_mailbox",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "owner_primary_email": result.owner_primary_email,
            "delegate_count": len(result.delegates),
        },
    )
    return GmailDelegateListRead(
        owner_primary_email=result.owner_primary_email,
        delegates=[GmailDelegateRead(**delegate.__dict__) for delegate in result.delegates],
    )


def preview_gmail_delegate_change(
    *,
    operation: DelegateOperation,
    organization_id: UUID,
    payload: GmailDelegateChangePreviewRequest,
    db: Session,
    current_user: User,
) -> GmailDelegateChangePreviewRead:
    organization = get_organization_or_404(db, organization_id)
    action = f"google_workspace.gmail_delegate.{operation}_previewed"
    require_gmail_delegate_admin(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
    )
    try:
        result = GoogleWorkspaceGmailDelegationService.from_settings(db).preview_change(
            actor=current_user,
            organization_id=organization.id,
            operation=operation,
            owner_email=payload.owner_email,
            delegate_email=payload.delegate_email,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_mailbox",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {
                    "owner_primary_email": payload.owner_email,
                    "delegate_primary_email": payload.delegate_email,
                }
            ),
        )
        raise gmail_delegate_http_error(error) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_mailbox",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "owner_primary_email": result.owner_primary_email,
                "delegate_primary_email": result.delegate_primary_email,
            }
        ),
    )
    return GmailDelegateChangePreviewRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/gmail-delegates/create/preview",
    response_model=GmailDelegateChangePreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_gmail_delegate_create(
    organization_id: UUID,
    payload: GmailDelegateChangePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GmailDelegateChangePreviewRead:
    no_store(response)
    return preview_gmail_delegate_change(
        operation="create",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/gmail-delegates/remove/preview",
    response_model=GmailDelegateChangePreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_gmail_delegate_remove(
    organization_id: UUID,
    payload: GmailDelegateChangePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GmailDelegateChangePreviewRead:
    no_store(response)
    return preview_gmail_delegate_change(
        operation="remove",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


def execute_gmail_delegate_change(
    *,
    operation: DelegateOperation,
    organization_id: UUID,
    payload: GmailDelegateMutationRequest,
    db: Session,
    current_user: User,
) -> GmailDelegateMutationRead:
    organization = get_organization_or_404(db, organization_id)
    action = f"google_workspace.gmail_delegate.{operation}d"
    require_gmail_delegate_admin(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
    )
    try:
        result = GoogleWorkspaceGmailDelegationService.from_settings(db).execute_change(
            actor=current_user,
            organization_id=organization.id,
            operation=operation,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        audit_metadata = None
        error_detail = None
        if isinstance(error, GmailDelegateMutationAmbiguousError):
            audit_metadata = {
                "correlation_id": error.correlation_id,
                "timeout_occurred": error.code == GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT,
                "reconciliation_available": True,
            }
            error_detail = {
                "correlation_id": error.correlation_id,
                "reconciliation_available": True,
            }
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_mailbox",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome=("rejected" if error.code in GMAIL_DELEGATE_REJECTION_CODES else "failure"),
            reason=error.code.value,
            metadata=mutation_audit_metadata(audit_metadata),
        )
        raise gmail_delegate_http_error(error, extra_detail=error_detail) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_mailbox",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "owner_primary_email": result.owner_primary_email,
                "delegate_primary_email": result.delegate_primary_email,
            }
        ),
    )
    return GmailDelegateMutationRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/gmail-delegates/create",
    response_model=GmailDelegateMutationRead,
    status_code=status.HTTP_201_CREATED,
    tags=["google-workspace"],
)
def create_google_workspace_gmail_delegate(
    organization_id: UUID,
    payload: GmailDelegateMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GmailDelegateMutationRead:
    no_store(response)
    return execute_gmail_delegate_change(
        operation="create",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/gmail-delegates/remove",
    response_model=GmailDelegateMutationRead,
    tags=["google-workspace"],
)
def remove_google_workspace_gmail_delegate(
    organization_id: UUID,
    payload: GmailDelegateMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GmailDelegateMutationRead:
    no_store(response)
    return execute_gmail_delegate_change(
        operation="remove",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


def reconcile_gmail_delegate_change(
    *,
    operation: DelegateOperation,
    organization_id: UUID,
    payload: GmailDelegateMutationRequest,
    db: Session,
    current_user: User,
) -> GmailDelegateReconciliationRead:
    organization = get_organization_or_404(db, organization_id)
    action = f"google_workspace.gmail_delegate.{operation}_reconciled"
    require_gmail_delegate_admin(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
    )
    try:
        result = GoogleWorkspaceGmailDelegationReconciliationService.from_settings(
            db
        ).reconcile_change(
            actor=current_user,
            organization_id=organization.id,
            operation=operation,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] = {"final_state": "unknown"}
        if isinstance(error, GmailDelegateReconciliationError):
            metadata.update(
                {
                    "correlation_id": error.correlation_id,
                    "reconciliation_attempts": error.attempts,
                }
            )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_mailbox",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome=("rejected" if error.code in GMAIL_DELEGATE_REJECTION_CODES else "failure"),
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise gmail_delegate_http_error(error) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_mailbox",
        object_id=organization.id,
        customer_id=organization.customer_id,
        outcome="success" if result.status == "verified" else "unknown",
        reason=None if result.status == "verified" else "state_not_observed",
        metadata=mutation_audit_metadata(
            {
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "final_state": result.status,
                "observed_state": result.observed_state,
                "owner_primary_email": result.owner_primary_email,
                "delegate_primary_email": result.delegate_primary_email,
            }
        ),
    )
    return GmailDelegateReconciliationRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/gmail-delegates/create/reconcile",
    response_model=GmailDelegateReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_gmail_delegate_create(
    organization_id: UUID,
    payload: GmailDelegateMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GmailDelegateReconciliationRead:
    no_store(response)
    return reconcile_gmail_delegate_change(
        operation="create",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/gmail-delegates/remove/reconcile",
    response_model=GmailDelegateReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_gmail_delegate_remove(
    organization_id: UUID,
    payload: GmailDelegateMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GmailDelegateReconciliationRead:
    no_store(response)
    return reconcile_gmail_delegate_change(
        operation="remove",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


# Fail-closed tenant states raised before any Google client is built. They describe the local
# tenant/connection, not an upstream failure, so they must not surface as 502.
GOOGLE_TENANT_FAIL_CLOSED_HTTP_STATUS = {
    GoogleWorkspaceErrorCode.CUSTOMER_INACTIVE: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.TENANT_LIFECYCLE_BLOCKED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.TENANT_IDENTITY_UNVERIFIED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.TENANT_IDENTITY_DUPLICATE: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN: status.HTTP_503_SERVICE_UNAVAILABLE,
    GoogleWorkspaceErrorCode.ORGANIZATION_NOT_FOUND: status.HTTP_404_NOT_FOUND,
    GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED: status.HTTP_403_FORBIDDEN,
}
GROUP_HTTP_STATUS = {
    **GOOGLE_USER_LOOKUP_HTTP_STATUS,
    **GOOGLE_TENANT_FAIL_CLOSED_HTTP_STATUS,
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND: status.HTTP_404_NOT_FOUND,
    GoogleWorkspaceErrorCode.GOOGLE_GROUP_LOOKUP_MISMATCH: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.GROUP_MEMBER_ALREADY_EXISTS: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GROUP_MEMBER_NOT_FOUND: status.HTTP_404_NOT_FOUND,
    GoogleWorkspaceErrorCode.GROUP_MEMBER_UNSUPPORTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GROUP_OWNER_PROTECTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GROUP_MEMBERSHIP_UNSUPPORTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_INVALID: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_EXPIRED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GROUP_RECONCILIATION_NOT_AVAILABLE: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GROUP_RECONCILIATION_EXPIRED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_OPERATION_BUDGET_EXCEEDED: (status.HTTP_502_BAD_GATEWAY),
    GoogleWorkspaceErrorCode.GROUP_ROLE_UNCHANGED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GROUP_ROLE_INPUT_INVALID: status.HTTP_422_UNPROCESSABLE_CONTENT,
    GoogleWorkspaceErrorCode.GROUP_ROLE_STATE_CHANGED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GROUP_ROLE_LAST_OWNER_PROTECTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GROUP_ROLE_MEMBER_PROTECTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_REQUIRED: status.HTTP_401_UNAUTHORIZED,
    GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_FAILED: status.HTTP_401_UNAUTHORIZED,
    GoogleWorkspaceErrorCode.GROUP_ROLE_TYPED_CONFIRMATION_INVALID: status.HTTP_409_CONFLICT,
}
GROUP_REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
        GoogleWorkspaceErrorCode.GROUP_MEMBER_ALREADY_EXISTS,
        GoogleWorkspaceErrorCode.GROUP_MEMBER_NOT_FOUND,
        GoogleWorkspaceErrorCode.GROUP_MEMBER_UNSUPPORTED,
        GoogleWorkspaceErrorCode.GROUP_OWNER_PROTECTED,
        GoogleWorkspaceErrorCode.GROUP_MEMBERSHIP_UNSUPPORTED,
        GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.GROUP_RECONCILIATION_NOT_AVAILABLE,
        GoogleWorkspaceErrorCode.GROUP_RECONCILIATION_EXPIRED,
        GoogleWorkspaceErrorCode.GROUP_ROLE_UNCHANGED,
        GoogleWorkspaceErrorCode.GROUP_ROLE_INPUT_INVALID,
        GoogleWorkspaceErrorCode.GROUP_ROLE_STATE_CHANGED,
        GoogleWorkspaceErrorCode.GROUP_ROLE_LAST_OWNER_PROTECTED,
        GoogleWorkspaceErrorCode.GROUP_ROLE_MEMBER_PROTECTED,
        GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_REQUIRED,
        GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_FAILED,
        GoogleWorkspaceErrorCode.GROUP_ROLE_TYPED_CONFIRMATION_INVALID,
    }
)


def require_groups_admin(
    *, db: Session, current_user: User, organization: Organization, action: str
) -> None:
    try:
        require_customer_admin_access(current_user, organization.customer_id)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason="organization_access_denied",
        )
        raise


def require_groups_read(
    *, db: Session, current_user: User, organization: Organization, action: str
) -> None:
    try:
        require_customer_connector_operation_access(current_user, organization.customer_id)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason="organization_access_denied",
        )
        raise


def group_http_error(
    error: GoogleWorkspaceError,
    *,
    extra_detail: dict[str, object] | None = None,
) -> HTTPException:
    detail: dict[str, object] = {"code": error.code.value, "message": str(error)}
    if extra_detail:
        detail.update(extra_detail)
    return HTTPException(
        status_code=GROUP_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
        detail=detail,
    )


def group_read(value: object) -> GoogleWorkspaceGroupRead:
    return GoogleWorkspaceGroupRead(**value.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/users/group-memberships",
    response_model=UserGroupMembershipListRead,
    tags=["google-workspace"],
)
def list_google_workspace_user_group_memberships(
    organization_id: UUID,
    payload: UserGroupMembershipListRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> UserGroupMembershipListRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_group_memberships.listed"
    require_groups_admin(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
    )
    try:
        result = GoogleWorkspaceUserGroupMemberships.from_settings(db).list_memberships(
            actor=current_user,
            organization_id=organization.id,
            email=payload.email,
            page_size=payload.page_size,
            page_token=payload.page_token,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata={"page_requested": bool(payload.page_token)},
        )
        raise group_http_error(error) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "matched_by": result.matched_by,
            "result_count": len(result.memberships),
            "candidates_examined": result.candidates_examined,
            "omitted_external_count": result.omitted_external_count,
            "omitted_indirect_count": result.omitted_indirect_count,
            "has_next_page": bool(result.next_page_token),
            "page_size": payload.page_size,
        },
    )
    return UserGroupMembershipListRead(
        user_id=result.user_id,
        user_primary_email=result.user_primary_email,
        matched_by=result.matched_by,
        memberships=[
            UserDirectGroupMembershipRead(**membership.__dict__)
            for membership in result.memberships
        ],
        next_page_token=result.next_page_token,
        verification_complete=result.verification_complete,
        candidates_examined=result.candidates_examined,
        omitted_external_count=result.omitted_external_count,
        omitted_indirect_count=result.omitted_indirect_count,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/search",
    response_model=GroupSearchRead,
    tags=["google-workspace"],
)
def search_google_workspace_groups(
    organization_id: UUID,
    payload: GroupSearchRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GroupSearchRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group.searched"
    require_groups_read(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupsService.from_settings(db).search_groups(
            actor=current_user,
            organization_id=organization.id,
            query=payload.query,
            page_token=payload.page_token,
            max_results=payload.max_results,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata={"has_query": bool(payload.query), "page_requested": bool(payload.page_token)},
        )
        raise group_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "result_count": len(result.groups),
            "has_next_page": bool(result.next_page_token),
        },
    )
    return GroupSearchRead(
        groups=[group_read(group) for group in result.groups],
        next_page_token=result.next_page_token,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/get",
    response_model=GoogleWorkspaceGroupRead,
    tags=["google-workspace"],
)
def get_google_workspace_group(
    organization_id: UUID,
    payload: GroupReferenceRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceGroupRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group.viewed"
    require_groups_read(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupsService.from_settings(db).get_group(
            actor=current_user,
            organization_id=organization.id,
            group_email=payload.group_email,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
        )
        raise group_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=result.id,
        customer_id=organization.customer_id,
    )
    return group_read(result)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/members/list",
    response_model=GroupMemberListRead,
    tags=["google-workspace"],
)
def list_google_workspace_group_members(
    organization_id: UUID,
    payload: GroupMemberListRequest,
    db: DbSession,
    current_user: CurrentUser,
) -> GroupMemberListRead:
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_membership.listed"
    require_groups_read(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupsService.from_settings(db).list_members(
            actor=current_user,
            organization_id=organization.id,
            group_email=payload.group_email,
            page_token=payload.page_token,
            max_results=payload.max_results,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
        )
        raise group_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=result.group.id,
        customer_id=organization.customer_id,
        metadata={
            "member_count": len(result.members),
            "has_next_page": bool(result.next_page_token),
            "direct_only": True,
        },
    )
    return GroupMemberListRead(
        group=group_read(result.group),
        members=[GroupMemberRead(**member.__dict__) for member in result.members],
        next_page_token=result.next_page_token,
    )


def preview_group_membership_change(
    *,
    operation: GroupMembershipOperation,
    organization_id: UUID,
    payload: GroupMembershipPreviewRequest,
    db: Session,
    current_user: User,
    session_binding: str,
) -> GroupMembershipPreviewRead:
    organization = get_organization_or_404(db, organization_id)
    action = f"google_workspace.group_membership.{operation}_previewed"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupsService.from_settings(db).preview_change(
            actor=current_user,
            organization_id=organization.id,
            operation=operation,
            session_binding=session_binding,
            group_email=payload.group_email,
            member_email=payload.member_email,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in GROUP_REJECTION_CODES else "failure",
            reason=error.code.value,
        )
        raise group_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=result.group_primary_email,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {"operation": operation, "member_role": result.member_role}
        ),
    )
    return GroupMembershipPreviewRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/members/add/preview",
    response_model=GroupMembershipPreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_group_member_add(
    organization_id: UUID,
    payload: GroupMembershipPreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupMembershipPreviewRead:
    no_store(response)
    return preview_group_membership_change(
        operation="add",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
        session_binding=session_binding,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/members/remove/preview",
    response_model=GroupMembershipPreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_group_member_remove(
    organization_id: UUID,
    payload: GroupMembershipPreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupMembershipPreviewRead:
    no_store(response)
    return preview_group_membership_change(
        operation="remove",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
        session_binding=session_binding,
    )


def execute_group_membership_change(
    *,
    operation: GroupMembershipOperation,
    organization_id: UUID,
    payload: GroupMembershipMutationRequest,
    db: Session,
    current_user: User,
    session_binding: str,
) -> GroupMembershipMutationRead:
    organization = get_organization_or_404(db, organization_id)
    action = f"google_workspace.group_membership.{'added' if operation == 'add' else 'removed'}"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupsService.from_settings(db).execute_change(
            actor=current_user,
            organization_id=organization.id,
            operation=operation,
            session_binding=session_binding,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] | None = None
        detail: dict[str, object] | None = None
        if isinstance(error, GroupMembershipMutationAmbiguousError):
            metadata = {
                "correlation_id": error.correlation_id,
                "timeout_occurred": error.code == GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT,
                "reconciliation_available": True,
            }
            detail = {
                "correlation_id": error.correlation_id,
                "reconciliation_available": True,
            }
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in GROUP_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise group_http_error(error, extra_detail=detail) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=result.group_primary_email,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "group_primary_email": result.group_primary_email,
                "member_primary_email": result.member_primary_email,
                "member_role": "MEMBER" if operation == "add" else None,
            }
        ),
    )
    return GroupMembershipMutationRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/members/add",
    response_model=GroupMembershipMutationRead,
    status_code=status.HTTP_201_CREATED,
    tags=["google-workspace"],
)
def add_google_workspace_group_member(
    organization_id: UUID,
    payload: GroupMembershipMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupMembershipMutationRead:
    no_store(response)
    return execute_group_membership_change(
        operation="add",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
        session_binding=session_binding,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/members/remove",
    response_model=GroupMembershipMutationRead,
    tags=["google-workspace"],
)
def remove_google_workspace_group_member(
    organization_id: UUID,
    payload: GroupMembershipMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupMembershipMutationRead:
    no_store(response)
    return execute_group_membership_change(
        operation="remove",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
        session_binding=session_binding,
    )


def reconcile_group_membership_change(
    *,
    operation: GroupMembershipOperation,
    organization_id: UUID,
    payload: GroupMembershipMutationRequest,
    db: Session,
    current_user: User,
) -> GroupMembershipReconciliationRead:
    organization = get_organization_or_404(db, organization_id)
    action = f"google_workspace.group_membership.{operation}_reconciled"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupReconciliationService.from_settings(db).reconcile_change(
            actor=current_user,
            organization_id=organization.id,
            operation=operation,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] = {"final_state": "unknown"}
        if isinstance(error, GroupMembershipReconciliationError):
            metadata.update(
                {
                    "correlation_id": error.correlation_id,
                    "reconciliation_attempts": error.attempts,
                }
            )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in GROUP_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise group_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=result.group_primary_email,
        customer_id=organization.customer_id,
        outcome="success" if result.status == "verified" else "unknown",
        reason=None if result.status == "verified" else "state_not_observed",
        metadata=mutation_audit_metadata(
            {
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "final_state": result.status,
                "observed_state": result.observed_state,
            }
        ),
    )
    return GroupMembershipReconciliationRead(**result.__dict__)


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/members/add/reconcile",
    response_model=GroupMembershipReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_group_member_add(
    organization_id: UUID,
    payload: GroupMembershipMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GroupMembershipReconciliationRead:
    no_store(response)
    return reconcile_group_membership_change(
        operation="add",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


@api_router.post(
    "/organizations/{organization_id}/google-workspace/groups/members/remove/reconcile",
    response_model=GroupMembershipReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_group_member_remove(
    organization_id: UUID,
    payload: GroupMembershipMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GroupMembershipReconciliationRead:
    no_store(response)
    return reconcile_group_membership_change(
        operation="remove",
        organization_id=organization_id,
        payload=payload,
        db=db,
        current_user=current_user,
    )


ROLE_BASE = "/organizations/{organization_id}/google-workspace/groups/members/role"


@api_router.post(
    f"{ROLE_BASE}/reauthenticate",
    response_model=GroupMemberRoleReauthenticateRead,
    tags=["google-workspace"],
)
def reauthenticate_google_workspace_group_member_role(
    organization_id: UUID,
    payload: GroupMemberRoleReauthenticateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupMemberRoleReauthenticateRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_member_role.reauthenticated"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupMemberRoleService.from_settings(db).reauthenticate(
            actor=current_user,
            organization_id=organization.id,
            group_email=payload.group_email,
            member_email=payload.member_email,
            target_role=payload.target_role,
            password=payload.password.get_secret_value(),
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=payload.group_email,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in GROUP_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata({"target_role": payload.target_role}),
        )
        raise group_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=payload.group_email,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {"target_role": payload.target_role, "recent_reauthentication": True}
        ),
    )
    return GroupMemberRoleReauthenticateRead(**result.__dict__)


@api_router.post(
    f"{ROLE_BASE}/preview",
    response_model=GroupMemberRolePreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_group_member_role(
    organization_id: UUID,
    payload: GroupMemberRolePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupMemberRolePreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_member_role.previewed"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupMemberRoleService.from_settings(db).preview(
            actor=current_user,
            organization_id=organization.id,
            group_email=payload.group_email,
            member_email=payload.member_email,
            target_role=payload.target_role,
            reauthentication_token=payload.reauthentication_token,
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=payload.group_email,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in GROUP_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata({"target_role": payload.target_role}),
        )
        raise group_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=result.group_primary_email,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "member_primary_email": result.member_primary_email,
                "current_role": result.current_role,
                "target_role": result.target_role,
                "owner_change": result.owner_change,
                "recent_reauthentication": result.requires_reauthentication,
            }
        ),
    )
    return GroupMemberRolePreviewRead(**result.__dict__)


@api_router.post(
    ROLE_BASE,
    response_model=GroupMemberRoleMutationRead,
    tags=["google-workspace"],
)
def change_google_workspace_group_member_role(
    organization_id: UUID,
    payload: GroupMemberRoleMutationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupMemberRoleMutationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_member_role.changed"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupMemberRoleService.from_settings(db).execute(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
            target_role=payload.target_role,
            typed_confirmation=payload.typed_confirmation,
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        ambiguous = isinstance(error, GroupMemberRoleAmbiguousError)
        detail = (
            {"correlation_id": error.correlation_id, "reconciliation_available": True}
            if isinstance(error, GroupMemberRoleAmbiguousError)
            else None
        )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome=(
                "unknown"
                if ambiguous
                else "rejected"
                if error.code in GROUP_REJECTION_CODES
                else "failure"
            ),
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {
                    "target_role": payload.target_role,
                    "timeout_occurred": error.code == GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT,
                    **(detail or {}),
                }
            ),
        )
        raise group_http_error(error, extra_detail=detail) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=result.group_primary_email,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "group_primary_email": result.group_primary_email,
                "member_primary_email": result.member_primary_email,
                "previous_role": result.previous_role,
                "member_role": result.role,
                "owner_change": "OWNER" in {result.previous_role, result.role},
            }
        ),
    )
    return GroupMemberRoleMutationRead(**result.__dict__)


@api_router.post(
    f"{ROLE_BASE}/reconcile",
    response_model=GroupMemberRoleReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_group_member_role(
    organization_id: UUID,
    payload: GroupMemberRoleReconciliationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GroupMemberRoleReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_member_role.reconciled"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupMemberRoleService.from_settings(db).reconcile(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
            target_role=payload.target_role,
        )
    except GoogleWorkspaceError as error:
        metadata: dict[str, object] = {"final_state": "unknown"}
        if isinstance(error, GroupMemberRoleReconciliationError):
            metadata.update(
                {
                    "correlation_id": error.correlation_id,
                    "reconciliation_attempts": error.attempts,
                }
            )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in GROUP_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise group_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_group",
        object_id=result.group_primary_email,
        customer_id=organization.customer_id,
        outcome="success" if result.status == "verified" else "unknown",
        reason=None if result.status == "verified" else "state_not_observed",
        metadata=mutation_audit_metadata(
            {
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "final_state": result.status,
                "observed_role": result.observed_role,
                "target_role": result.target_role,
            }
        ),
    )
    return GroupMemberRoleReconciliationRead(**result.__dict__)


@api_router.post(
    "/assessments",
    response_model=AssessmentRead,
    status_code=status.HTTP_201_CREATED,
    tags=["assessments"],
)
def create_assessment(
    payload: AssessmentCreate,
    db: DbSession,
    current_user: CurrentUser,
) -> Assessment:
    organization = get_organization_or_404(db, payload.organization_id)
    require_organization_write_access(current_user, organization)

    assessment = Assessment(**payload.model_dump())
    db.add(assessment)
    db.commit()
    db.refresh(assessment)
    return assessment


@api_router.get(
    "/assessments",
    response_model=list[AssessmentRead],
    tags=["assessments"],
)
def list_assessments(db: DbSession, current_user: CurrentUser) -> list[Assessment]:
    statement = select(Assessment).order_by(Assessment.created_at.desc())
    if not is_platform_user(current_user):
        customer_ids = scoped_customer_ids(current_user)
        statement = (
            statement.outerjoin(Assessment.organization)
            .outerjoin(Assessment.historical_organization)
            .where(
                (Organization.customer_id.in_(customer_ids))
                | (HistoricalOrganizationAnchor.customer_id.in_(customer_ids))
            )
        )
    return list(db.scalars(statement).all())


@api_router.get(
    "/assessments/{assessment_id}",
    response_model=AssessmentRead,
    tags=["assessments"],
)
def get_assessment(assessment_id: UUID, db: DbSession, current_user: CurrentUser) -> Assessment:
    assessment = get_assessment_or_404(db, assessment_id)
    require_assessment_read_access(current_user, assessment)
    return assessment


@api_router.get(
    "/assessments/{assessment_id}/report",
    response_model=AssessmentReportRead,
    tags=["assessments"],
)
def get_assessment_report(
    assessment_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> AssessmentReportRead:
    assessment_statement = (
        select(Assessment)
        .where(Assessment.id == assessment_id)
        .options(
            selectinload(Assessment.organization),
            selectinload(Assessment.historical_organization),
        )
    )
    assessment = db.scalar(assessment_statement)
    if assessment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Assessment not found.",
        )
    require_assessment_read_access(current_user, assessment)

    findings_statement = (
        select(Finding)
        .where(Finding.assessment_id == assessment_id)
        .options(
            selectinload(Finding.asset),
            selectinload(Finding.dread_score),
        )
        .order_by(Finding.created_at.asc(), Finding.title.asc())
    )
    findings = list(db.scalars(findings_statement).all())

    assets_by_id = {
        finding.asset.id: finding.asset for finding in findings if finding.asset is not None
    }

    risk_counts = RiskLevelCounts()
    scores = [finding.dread_score.total_score for finding in findings]
    for finding in findings:
        risk_level = finding.dread_score.risk_level.lower()
        current_count = getattr(risk_counts, risk_level)
        setattr(risk_counts, risk_level, current_count + 1)

    highest_finding = max(
        findings,
        key=lambda finding: finding.dread_score.total_score,
        default=None,
    )

    report_organization = assessment.organization
    if report_organization is None:
        anchor = assessment.historical_organization
        if anchor is None:
            raise HTTPException(status_code=409, detail="Assessment provenance is unavailable.")
        report_organization = Organization(
            id=anchor.original_organization_id,
            customer_id=anchor.customer_id,
            name=anchor.original_name,
            description="Historical Organization removed from active administration.",
        )
    report = AssessmentReportRead(
        generated_at=datetime.now(UTC),
        assessment=assessment,
        organization=report_organization,
        assets=list(assets_by_id.values()),
        findings=findings,
        total_findings=len(findings),
        findings_per_risk_level=risk_counts,
        average_score=round(sum(scores) / len(scores), 2) if scores else None,
        highest_score=highest_finding.dread_score.total_score if highest_finding else None,
        highest_risk_level=highest_finding.dread_score.risk_level if highest_finding else None,
    )
    record_platform_audit_event(
        db=db,
        current_user=current_user,
        action="report.viewed",
        object_type="assessment_report",
        object_id=assessment.id,
        customer_id=report_organization.customer_id,
        metadata={"total_findings": report.total_findings},
    )
    return report


@api_router.post(
    "/assessments/{assessment_id}/scan-runs/google-workspace-mock",
    response_model=ScanRunRead,
    status_code=status.HTTP_201_CREATED,
    tags=["scan-runs"],
)
def run_mock_google_workspace_scan(
    assessment_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> ScanRun:
    assessment = get_assessment_or_404(db, assessment_id)
    require_assessment_write_access(current_user, assessment)
    started_at = datetime.now(UTC)
    scan_run = ScanRun(
        assessment_id=assessment.id,
        connector_type=MockGoogleWorkspaceConnector.connector_type,
        status="running",
        started_at=started_at,
        findings_created=0,
        summary="Mock Google Workspace scan started.",
        raw_result_json={"note": "Mock scan only; no real Google data was accessed."},
    )
    db.add(scan_run)
    db.commit()
    db.refresh(scan_run)

    try:
        connector = MockGoogleWorkspaceConnector()
        result = connector.run()
        asset = get_or_create_google_workspace_asset(db, assessment)
        created_count = 0

        for connector_finding in result.findings:
            score_values = connector_finding.dread_score
            total_score, risk_level = calculate_dread_score(score_values)
            finding = Finding(
                assessment_id=assessment.id,
                asset_id=asset.id,
                title=connector_finding.title,
                description=(
                    f"Category: {connector_finding.category}\n\n"
                    f"{connector_finding.description}\n\n"
                    f"Impact: {connector_finding.impact}"
                ),
                status="open",
                mitigation=connector_finding.recommendation,
                dread_score=DreadScore(
                    **score_values,
                    total_score=total_score,
                    risk_level=risk_level,
                ),
            )
            db.add(finding)
            created_count += 1

        completed_at = datetime.now(UTC)
        scan_run.status = "completed"
        scan_run.completed_at = completed_at
        scan_run.findings_created = created_count
        scan_run.summary = (
            f"Mock Google Workspace scan completed. {created_count} demo findings were "
            "created; no real Google data was accessed."
        )
        scan_run.raw_result_json = {
            "connector_type": result.connector_type,
            "summary": result.summary,
            "asset_name": asset.name,
            "findings": [
                {
                    "check_id": finding.check_id,
                    "title": finding.title,
                    "category": finding.category,
                    "impact": finding.impact,
                    "recommendation": finding.recommendation,
                    "dread_score": finding.dread_score,
                }
                for finding in result.findings
            ],
        }
        db.add(scan_run)
        db.commit()
        db.refresh(scan_run)
        return scan_run
    except Exception as exc:
        db.rollback()
        scan_run = get_scan_run_or_404(db, scan_run.id)
        scan_run.status = "failed"
        scan_run.completed_at = datetime.now(UTC)
        scan_run.summary = f"Mock Google Workspace scan failed: {exc}"
        scan_run.raw_result_json = {
            "error": str(exc),
            "note": "Mock scan only; no real Google data was accessed.",
        }
        db.add(scan_run)
        db.commit()
        db.refresh(scan_run)
        return scan_run


@api_router.get(
    "/assessments/{assessment_id}/scan-runs",
    response_model=list[ScanRunRead],
    tags=["scan-runs"],
)
def list_assessment_scan_runs(
    assessment_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
) -> list[ScanRun]:
    assessment = get_assessment_or_404(db, assessment_id)
    require_assessment_read_access(current_user, assessment)
    statement = (
        select(ScanRun)
        .where(ScanRun.assessment_id == assessment_id)
        .order_by(ScanRun.started_at.desc())
    )
    return list(db.scalars(statement).all())


@api_router.get(
    "/scan-runs/{scan_run_id}",
    response_model=ScanRunRead,
    tags=["scan-runs"],
)
def get_scan_run(scan_run_id: UUID, db: DbSession, current_user: CurrentUser) -> ScanRun:
    scan_run = get_scan_run_or_404(db, scan_run_id)
    assessment = get_assessment_or_404(db, scan_run.assessment_id)
    require_assessment_read_access(current_user, assessment)
    record_platform_audit_event(
        db=db,
        current_user=current_user,
        action="scan_run.viewed",
        object_type="scan_run",
        object_id=scan_run.id,
        customer_id=assessment.organization.customer_id,
    )
    return scan_run


@api_router.post(
    "/assets",
    response_model=AssetRead,
    status_code=status.HTTP_201_CREATED,
    tags=["assets"],
)
def create_asset(
    payload: AssetCreate,
    db: DbSession,
    current_user: CurrentUser,
) -> Asset:
    organization = get_organization_or_404(db, payload.organization_id)
    require_organization_write_access(current_user, organization)

    duplicate = db.scalar(
        select(Asset).where(
            Asset.organization_id == payload.organization_id,
            Asset.name == payload.name,
        )
    )
    if duplicate:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Asset with this name already exists for this organization.",
        )

    asset = Asset(**payload.model_dump())
    db.add(asset)
    db.commit()
    db.refresh(asset)
    return asset


@api_router.get(
    "/assets",
    response_model=list[AssetRead],
    tags=["assets"],
)
def list_assets(db: DbSession, current_user: CurrentUser) -> list[Asset]:
    statement = select(Asset).order_by(Asset.created_at.desc())
    if not is_platform_user(current_user):
        statement = statement.join(Asset.organization).where(
            Organization.customer_id.in_(scoped_customer_ids(current_user))
        )
    return list(db.scalars(statement).all())


@api_router.get(
    "/assets/{asset_id}",
    response_model=AssetRead,
    tags=["assets"],
)
def get_asset(asset_id: UUID, db: DbSession, current_user: CurrentUser) -> Asset:
    asset = get_asset_or_404(db, asset_id)
    require_asset_read_access(current_user, asset)
    return asset


@api_router.post(
    "/findings",
    response_model=FindingRead,
    status_code=status.HTTP_201_CREATED,
    tags=["findings"],
)
def create_finding(
    payload: FindingCreate,
    db: DbSession,
    current_user: CurrentUser,
) -> Finding:
    assessment = get_assessment_or_404(db, payload.assessment_id)
    require_assessment_write_access(current_user, assessment)
    validate_asset_scope(db, payload.asset_id, assessment)

    score_values = payload.dread_score.model_dump()
    total_score, risk_level = calculate_dread_score(score_values)
    finding = Finding(
        assessment_id=payload.assessment_id,
        asset_id=payload.asset_id,
        title=payload.title,
        description=payload.description,
        status=payload.status,
        mitigation=payload.mitigation,
        dread_score=DreadScore(
            **score_values,
            total_score=total_score,
            risk_level=risk_level,
        ),
    )
    db.add(finding)
    db.commit()
    db.refresh(finding)
    return get_finding_or_404(db, finding.id)


@api_router.get(
    "/findings",
    response_model=list[FindingRead],
    tags=["findings"],
)
def list_findings(db: DbSession, current_user: CurrentUser) -> list[Finding]:
    statement = (
        select(Finding)
        .options(selectinload(Finding.dread_score))
        .order_by(Finding.created_at.desc())
    )
    if not is_platform_user(current_user):
        statement = (
            statement.join(Finding.assessment)
            .join(Assessment.organization)
            .where(Organization.customer_id.in_(scoped_customer_ids(current_user)))
        )
    return list(db.scalars(statement).all())


@api_router.get(
    "/findings/{finding_id}",
    response_model=FindingRead,
    tags=["findings"],
)
def get_finding(finding_id: UUID, db: DbSession, current_user: CurrentUser) -> Finding:
    finding = get_finding_or_404(db, finding_id)
    require_finding_read_access(current_user, finding)
    return finding


@api_router.patch(
    "/findings/{finding_id}",
    response_model=FindingRead,
    tags=["findings"],
)
def update_finding(
    finding_id: UUID,
    payload: FindingUpdate,
    db: DbSession,
    current_user: CurrentUser,
) -> Finding:
    finding = get_finding_or_404(db, finding_id)
    assessment = get_assessment_or_404(db, finding.assessment_id)
    require_finding_write_access(current_user, finding)
    update_data = payload.model_dump(exclude_unset=True)

    if "asset_id" in update_data:
        validate_asset_scope(db, update_data["asset_id"], assessment)
        finding.asset_id = update_data["asset_id"]

    for field in ("title", "description", "status", "mitigation"):
        if field in update_data:
            setattr(finding, field, update_data[field])

    if "dread_score" in update_data and update_data["dread_score"] is not None:
        apply_dread_score(finding.dread_score, update_data["dread_score"])

    db.add(finding)
    db.commit()
    db.refresh(finding)
    return get_finding_or_404(db, finding.id)
