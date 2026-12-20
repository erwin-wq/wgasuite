from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, inspect, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import is_platform_admin
from app.core.config import get_settings
from app.models import (
    Assessment,
    Asset,
    AuditEvent,
    ConnectorAccount,
    ConnectorConfig,
    Finding,
    GoogleWorkspaceCapabilityEvidence,
    GoogleWorkspaceDelegateConfirmation,
    GoogleWorkspaceGroupAliasConfirmation,
    GoogleWorkspaceGroupChangeConfirmation,
    GoogleWorkspaceGroupMembershipConfirmation,
    GoogleWorkspaceLicenseChangeConfirmation,
    GoogleWorkspaceOrgUnitCreationConfirmation,
    GoogleWorkspaceOrgUnitDeleteConfirmation,
    GoogleWorkspaceOrgUnitDescriptionConfirmation,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserOrgUnitConfirmation,
    GoogleWorkspaceUserSecurityConfirmation,
    GoogleWorkspaceUserStatusConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
    HistoricalOrganizationAnchor,
    HistoricalWorkspaceMutationEvidence,
    Organization,
    ScanRun,
    User,
    WorkspaceConnectionCandidate,
    WorkspaceConnectionCandidateEvidence,
    WorkspaceCredentialCleanupJob,
    WorkspaceInstallationIdentity,
    WorkspaceOnboardingDraft,
    WorkspaceTenantIdentityReservation,
    WorkspaceTenantLifecycleOperation,
    WorkspaceTenantReauthenticationGrant,
    WorkspaceTenantRemovalApproval,
    WorkspaceTenantRemovalPlan,
    WorkspaceTenantRemovalReceipt,
)
from app.models.base import Base
from app.schemas.workspace_tenant_removal import (
    BackupReadinessEvidence,
    WorkspaceTenantReauthenticateRead,
    WorkspaceTenantRemovalApprovalRead,
    WorkspaceTenantRemovalPlanRead,
    WorkspaceTenantRemovalReceiptRead,
)
from app.services.audit import sanitize_audit_metadata
from app.services.google_workspace_credential_import import (
    CredentialImportError,
    ManagedCredentialStore,
)
from app.services.passwords import verify_password

RETENTION_POLICY_VERSION = "mt-002.6b-v1"
TERMINAL_CANDIDATE_STATES = ("promoted", "cancelled")
TERMINAL_DRAFT_STATES = ("activated", "cancelled", "expired")
CONFIRMATION_MODELS = (
    GoogleWorkspaceDelegateConfirmation,
    GoogleWorkspaceGroupMembershipConfirmation,
    GoogleWorkspaceGroupAliasConfirmation,
    GoogleWorkspaceGroupChangeConfirmation,
    GoogleWorkspaceLicenseChangeConfirmation,
    GoogleWorkspaceUserStatusConfirmation,
    GoogleWorkspaceUserOrgUnitConfirmation,
    GoogleWorkspaceOrgUnitCreationConfirmation,
    GoogleWorkspaceOrgUnitDeleteConfirmation,
    GoogleWorkspaceOrgUnitDescriptionConfirmation,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserSecurityConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
)
KNOWN_REMOVAL_FK_TABLES = {
    "connector_configs": {
        "google_workspace_capability_evidence",
        "google_workspace_group_alias_confirmations",
        "google_workspace_group_change_confirmations",
        "google_workspace_license_change_confirmations",
        "google_workspace_orgunit_creation_confirmations",
        "google_workspace_orgunit_delete_confirmations",
        "google_workspace_orgunit_description_confirmations",
        "google_workspace_user_security_confirmations",
        "google_workspace_user_creation_confirmations",
        "google_workspace_user_update_confirmations",
        "google_workspace_user_orgunit_confirmations",
        "google_workspace_user_status_confirmations",
        "workspace_connection_candidates",
        "workspace_credential_cleanup_jobs",
        "workspace_onboarding_drafts",
        "workspace_tenant_identity_reservations",
        "workspace_tenant_lifecycle_operations",
        "workspace_tenant_removal_plans",
        "workspace_tenant_reauthentication_grants",
    },
    "organizations": {
        "assessments",
        "assets",
        "connector_accounts",
        "connector_configs",
        "google_workspace_delegate_confirmations",
        "google_workspace_group_alias_confirmations",
        "google_workspace_group_change_confirmations",
        "google_workspace_license_change_confirmations",
        "google_workspace_group_membership_confirmations",
        "google_workspace_orgunit_creation_confirmations",
        "google_workspace_orgunit_delete_confirmations",
        "google_workspace_orgunit_description_confirmations",
        "google_workspace_user_security_confirmations",
        "google_workspace_user_creation_confirmations",
        "google_workspace_user_update_confirmations",
        "google_workspace_user_orgunit_confirmations",
        "google_workspace_user_status_confirmations",
        "workspace_connection_candidates",
        "workspace_credential_cleanup_jobs",
        "workspace_onboarding_drafts",
        "workspace_tenant_lifecycle_operations",
        "workspace_tenant_removal_plans",
        "workspace_tenant_reauthentication_grants",
    },
}


class TenantRemovalError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class WorkspaceTenantRemovalService:
    """Plan and execute a strictly local, allowlisted removal without Google clients."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.settings = get_settings()
        self.store = ManagedCredentialStore(
            self.settings.google_workspace_managed_credentials_directory
        )

    @property
    def approval_policy_version(self) -> str:
        return (
            "two-person-v1"
            if self.settings.workspace_tenant_removal_two_person_approval
            else "single-admin-v1"
        )

    def create_plan(
        self,
        actor: User,
        tenant_id: UUID,
        variant: str,
        backup: BackupReadinessEvidence,
    ) -> WorkspaceTenantRemovalPlanRead:
        self._require_platform_admin(actor)
        now = datetime.now(UTC)
        verified_at = self._aware(backup.verified_at)
        if (
            not backup.database_recovery_verified
            or not backup.credential_recovery_verified
            or verified_at > now
            or verified_at < now - timedelta(hours=24)
        ):
            raise TenantRemovalError(
                "backup_readiness_required",
                "A recovery-verified backup attestation from the last 24 hours is required.",
                409,
            )
        connector = self._connector(tenant_id, lock=True)
        installation = self._installation()
        anchor = self._anchor(connector.organization)
        reservation = self._reservation(connector, anchor)
        self.db.flush()
        expires_at = now + timedelta(minutes=self.settings.workspace_tenant_removal_plan_minutes)
        scope = self._build_scope(connector, variant, reservation)
        manifest = {
            "schema": "workspace_tenant_removal_manifest.v1",
            "installation_id": str(installation.id),
            "database_identity": self._database_identity(),
            "retention_policy_version": RETENTION_POLICY_VERSION,
            "approval_policy_version": self.approval_policy_version,
            "required_approvals": 2
            if self.settings.workspace_tenant_removal_two_person_approval
            else 1,
            "backup_readiness": {
                "backup_set_id": backup.backup_set_id,
                "attestation_digest": backup.attestation_digest,
                "verified_at": verified_at.isoformat(),
                "database_recovery_verified": True,
                "credential_recovery_verified": True,
            },
            "created_at": now.isoformat(),
            "expires_at": expires_at.isoformat(),
            "scope": scope,
        }
        digest = self._digest(manifest)
        for stale in self.db.scalars(
            select(WorkspaceTenantRemovalPlan).where(
                WorkspaceTenantRemovalPlan.connector_config_id == connector.id,
                WorkspaceTenantRemovalPlan.status == "planned",
            )
        ):
            stale.status = "superseded"
        plan = WorkspaceTenantRemovalPlan(
            connector_config_id=connector.id,
            customer_id=connector.organization.customer_id,
            organization_id=connector.organization_id,
            actor_user_id=actor.id,
            installation_id=installation.id,
            variant=variant,
            manifest_json=manifest,
            manifest_digest=digest,
            retention_policy_version=RETENTION_POLICY_VERSION,
            approval_policy_version=self.approval_policy_version,
            required_approvals=manifest["required_approvals"],
            expires_at=expires_at,
        )
        self.db.add(plan)
        self.db.commit()
        self.db.refresh(plan)
        return self._plan_read(plan)

    def reauthenticate(self, actor: User, password: str) -> WorkspaceTenantReauthenticateRead:
        self._require_platform_admin(actor)
        if not verify_password(password, actor.hashed_password):
            raise TenantRemovalError("reauthentication_failed", "Reauthentication failed.", 401)
        token = secrets.token_urlsafe(48)
        now = datetime.now(UTC)
        grant = WorkspaceTenantReauthenticationGrant(
            actor_user_id=actor.id,
            purpose="workspace_tenant_removal_approval",
            token_digest=self._token_digest(token),
            created_at=now,
            expires_at=now
            + timedelta(minutes=self.settings.workspace_tenant_removal_reauthentication_minutes),
        )
        self.db.add(grant)
        self.db.commit()
        return WorkspaceTenantReauthenticateRead(
            reauthentication_token=token, expires_at=grant.expires_at
        )

    def get_active_plan(self, actor: User, tenant_id: UUID) -> WorkspaceTenantRemovalPlanRead:
        self._require_platform_admin(actor)
        plan = self.db.scalar(
            select(WorkspaceTenantRemovalPlan)
            .where(
                WorkspaceTenantRemovalPlan.connector_config_id == tenant_id,
                WorkspaceTenantRemovalPlan.status == "planned",
            )
            .order_by(WorkspaceTenantRemovalPlan.created_at.desc())
        )
        if plan is None or self._aware(plan.expires_at) <= datetime.now(UTC):
            raise TenantRemovalError(
                "removal_plan_not_found", "No active removal plan is available.", 404
            )
        return self._plan_read(plan)

    def approve(
        self,
        actor: User,
        plan_id: UUID,
        manifest_digest: str,
        reauthentication_token: str,
        typed_confirmation: str,
    ) -> WorkspaceTenantRemovalApprovalRead:
        self._require_platform_admin(actor)
        now = datetime.now(UTC)
        plan = self.db.scalar(
            select(WorkspaceTenantRemovalPlan)
            .where(WorkspaceTenantRemovalPlan.id == plan_id)
            .with_for_update()
        )
        self._require_current_plan(plan, manifest_digest, now)
        assert plan is not None
        if plan.manifest_json["scope"]["blockers"]:
            raise TenantRemovalError(
                "removal_blocked", "Resolve every removal blocker and create a fresh plan.", 409
            )
        self._require_typed_confirmation(plan, typed_confirmation)
        grant = self.db.scalar(
            select(WorkspaceTenantReauthenticationGrant)
            .where(
                WorkspaceTenantReauthenticationGrant.token_digest
                == self._token_digest(reauthentication_token)
            )
            .with_for_update()
        )
        if (
            grant is None
            or grant.actor_user_id != actor.id
            or grant.purpose != "workspace_tenant_removal_approval"
            or grant.consumed_at is not None
            or self._aware(grant.expires_at) <= now
        ):
            raise TenantRemovalError(
                "recent_reauthentication_required",
                "A fresh server-verified reauthentication grant is required.",
                401,
            )
        if self.db.scalar(
            select(WorkspaceTenantRemovalApproval.id).where(
                WorkspaceTenantRemovalApproval.plan_id == plan.id,
                WorkspaceTenantRemovalApproval.actor_user_id == actor.id,
            )
        ):
            raise TenantRemovalError(
                "distinct_approver_required",
                "This administrator already approved the plan.",
                409,
            )
        grant.consumed_at = now
        approval = WorkspaceTenantRemovalApproval(
            plan_id=plan.id,
            manifest_digest=plan.manifest_digest,
            actor_user_id=actor.id,
            reauthentication_grant_id=grant.id,
            approved_at=now,
            expires_at=plan.expires_at,
        )
        self.db.add(approval)
        self.db.commit()
        count = self._approval_count(plan.id, now)
        return WorkspaceTenantRemovalApprovalRead(
            plan_id=plan.id,
            manifest_digest=plan.manifest_digest,
            approval_count=count,
            required_approvals=plan.required_approvals,
            ready_to_execute=count >= plan.required_approvals,
            expires_at=plan.expires_at,
        )

    def execute(
        self,
        actor: User,
        plan_id: UUID,
        manifest_digest: str,
        idempotency_key: UUID,
        password: str,
        typed_confirmation: str,
    ) -> WorkspaceTenantRemovalReceiptRead:
        self._require_platform_admin(actor)
        replay = self.db.scalar(
            select(WorkspaceTenantRemovalReceipt).where(
                WorkspaceTenantRemovalReceipt.idempotency_key == idempotency_key
            )
        )
        if replay is not None:
            if replay.manifest_digest != manifest_digest:
                raise TenantRemovalError(
                    "idempotency_key_conflict",
                    "This idempotency key belongs to another operation.",
                    409,
                )
            return self._receipt_read(replay, replay=True)
        if not verify_password(password, actor.hashed_password):
            raise TenantRemovalError("reauthentication_failed", "Reauthentication failed.", 401)
        now = datetime.now(UTC)
        plan = self.db.scalar(
            select(WorkspaceTenantRemovalPlan)
            .where(WorkspaceTenantRemovalPlan.id == plan_id)
            .with_for_update()
        )
        if plan is None:
            replay = self.db.scalar(
                select(WorkspaceTenantRemovalReceipt).where(
                    WorkspaceTenantRemovalReceipt.idempotency_key == idempotency_key
                )
            )
            if replay is not None and replay.manifest_digest == manifest_digest:
                return self._receipt_read(replay, replay=True)
        self._require_current_plan(plan, manifest_digest, now)
        assert plan is not None
        self._require_typed_confirmation(plan, typed_confirmation)
        if self._approval_count(plan.id, now) < plan.required_approvals:
            raise TenantRemovalError("approval_required", "The required approval is missing.", 409)
        if not self.db.scalar(
            select(WorkspaceTenantRemovalApproval.id).where(
                WorkspaceTenantRemovalApproval.plan_id == plan.id,
                WorkspaceTenantRemovalApproval.actor_user_id == actor.id,
                WorkspaceTenantRemovalApproval.revoked_at.is_(None),
            )
        ):
            raise TenantRemovalError(
                "approved_executor_required",
                "The executing administrator must approve the plan.",
                403,
            )
        connector = self._connector(plan.connector_config_id, lock=True)
        organization = self.db.scalar(
            select(Organization).where(Organization.id == plan.organization_id).with_for_update()
        )
        if organization is None:
            raise TenantRemovalError("removal_target_changed", "The target no longer exists.", 409)
        reservation = self.db.scalar(
            select(WorkspaceTenantIdentityReservation)
            .where(WorkspaceTenantIdentityReservation.active_connector_id == connector.id)
            .with_for_update()
        )
        if reservation is None:
            raise TenantRemovalError(
                "identity_reservation_missing",
                "The immutable identity reservation is missing.",
                409,
            )
        current_scope = self._build_scope(connector, plan.variant, reservation)
        if current_scope != plan.manifest_json["scope"]:
            plan.status = "stale"
            self.db.commit()
            raise TenantRemovalError(
                "removal_plan_stale",
                "Dependencies changed. Generate and approve a fresh plan.",
                409,
            )
        if current_scope["blockers"]:
            raise TenantRemovalError("removal_blocked", "Removal blockers remain.", 409)

        anchor = self.db.get(HistoricalOrganizationAnchor, reservation.historical_organization_id)
        if anchor is None or anchor.customer_id != plan.customer_id:
            raise TenantRemovalError(
                "historical_ownership_mismatch", "Historical ownership verification failed.", 409
            )
        removed = current_scope["remove_counts"]
        retained = current_scope["retain_counts"]
        cleanup_status = "not_required"
        receipt = WorkspaceTenantRemovalReceipt(
            idempotency_key=idempotency_key,
            plan_id=plan.id,
            manifest_digest=plan.manifest_digest,
            variant=plan.variant,
            customer_id=plan.customer_id,
            original_organization_id=organization.id,
            original_connector_config_id=connector.id,
            historical_organization_id=anchor.id,
            identity_reservation_id=reservation.id,
            actor_user_id=actor.id,
            outcome="database_removal_completed",
            cleanup_status=cleanup_status,
            removed_counts_json=removed,
            retained_counts_json=retained,
            completed_at=now,
        )
        self.db.add(receipt)
        self.db.flush()
        credential_cleanup = self._prepare_credential_cleanup(connector, receipt)
        if credential_cleanup is not None:
            receipt.cleanup_status = "pending"
            receipt.outcome = "managed_secret_cleanup_pending"
        self._archive_confirmations(connector, anchor)
        self._delete_allowlisted_operational_records(connector, organization)
        reservation.active_connector_id = None
        reservation.state = "reserved"
        reservation.reservation_revision += 1
        reservation.removed_at = now
        if plan.variant == "connector_and_organization":
            self.db.execute(
                Assessment.__table__.update()
                .where(Assessment.organization_id == organization.id)
                .values(organization_id=None, historical_organization_id=anchor.id)
            )
            self.db.execute(
                Asset.__table__.update()
                .where(Asset.organization_id == organization.id)
                .values(organization_id=None, historical_organization_id=anchor.id)
            )
            anchor.removed_at = now
        self.db.delete(connector)
        self.db.flush()
        if plan.variant == "connector_and_organization":
            self.db.delete(organization)
        self.db.add(
            AuditEvent(
                actor_user_id=actor.id,
                actor_email=actor.email,
                actor_role=actor.role,
                action="workspace_tenant.permanent_remove",
                object_type="workspace_tenant_removal_receipt",
                object_id=str(receipt.id),
                customer_id=plan.customer_id,
                outcome="success",
                metadata_json=sanitize_audit_metadata(
                    {
                        "variant": plan.variant,
                        "manifest_digest": plan.manifest_digest,
                        "removed_counts": removed,
                        "retained_counts": retained,
                        "cleanup_status": receipt.cleanup_status,
                        "google_requests": 0,
                        "external_revocation_performed": False,
                    }
                ),
            )
        )
        self.db.commit()
        if credential_cleanup is not None:
            self._process_removal_cleanup(credential_cleanup.id)
            self.db.refresh(receipt)
        if self.db.get(ConnectorConfig, receipt.original_connector_config_id) is not None:
            raise TenantRemovalError(
                "post_removal_verification_failed", "Connector removal could not be verified.", 500
            )
        return self._receipt_read(receipt)

    def get_receipt(self, actor: User, receipt_id: UUID) -> WorkspaceTenantRemovalReceiptRead:
        self._require_platform_admin(actor)
        receipt = self.db.get(WorkspaceTenantRemovalReceipt, receipt_id)
        if receipt is None:
            raise TenantRemovalError("removal_receipt_not_found", "Removal receipt not found.", 404)
        return self._receipt_read(receipt)

    def _build_scope(
        self,
        connector: ConnectorConfig,
        variant: str,
        reservation: WorkspaceTenantIdentityReservation,
    ) -> dict[str, Any]:
        if variant not in {"connector_only", "connector_and_organization"}:
            raise TenantRemovalError("invalid_removal_variant", "Unsupported removal variant.", 422)
        org_id = connector.organization_id
        customer_id = connector.organization.customer_id
        blockers: list[dict[str, str]] = []
        if connector.lifecycle_state != "disconnected":
            blockers.append(
                {"code": "tenant_not_disconnected", "message": "Disconnect the tenant first."}
            )
        if not connector.google_customer_id or connector.identity_verification_status != "verified":
            blockers.append(
                {
                    "code": "verified_identity_required",
                    "message": "A verified immutable Google Customer ID is required.",
                }
            )
        if (
            reservation.customer_id != customer_id
            or reservation.active_connector_id != connector.id
        ):
            blockers.append(
                {
                    "code": "identity_reservation_mismatch",
                    "message": "The immutable identity reservation is inconsistent.",
                }
            )
        unexpected_dependencies = self._unexpected_dependency_tables()
        if unexpected_dependencies:
            blockers.append(
                {
                    "code": "unknown_database_dependency",
                    "message": "Unrecognized dependencies block removal: "
                    + ", ".join(unexpected_dependencies),
                }
            )

        open_candidates = self._ids(
            WorkspaceConnectionCandidate,
            WorkspaceConnectionCandidate.connector_config_id == connector.id,
            WorkspaceConnectionCandidate.status.in_(("draft", "verified")),
        )
        if open_candidates:
            blockers.append(
                {
                    "code": "active_connection_candidate",
                    "message": "Cancel the active connection candidate.",
                }
            )
        pending_operations = self._ids(
            WorkspaceTenantLifecycleOperation,
            WorkspaceTenantLifecycleOperation.connector_config_id == connector.id,
            WorkspaceTenantLifecycleOperation.status == "pending",
        )
        if pending_operations:
            blockers.append(
                {
                    "code": "lifecycle_operation_pending",
                    "message": "Resolve the pending lifecycle operation.",
                }
            )
        diagnostic_runs = self._ids(
            GoogleWorkspaceCapabilityEvidence,
            GoogleWorkspaceCapabilityEvidence.connector_config_id == connector.id,
            GoogleWorkspaceCapabilityEvidence.active_run_id.is_not(None),
        )
        if diagnostic_runs:
            blockers.append(
                {"code": "diagnostic_in_progress", "message": "Wait for the capability diagnostic."}
            )
        unresolved_cleanup = self._ids(
            WorkspaceCredentialCleanupJob,
            WorkspaceCredentialCleanupJob.connector_config_id == connector.id,
            WorkspaceCredentialCleanupJob.status.in_(("pending", "failed")),
        )
        if unresolved_cleanup:
            blockers.append(
                {
                    "code": "credential_cleanup_unresolved",
                    "message": "Resolve credential cleanup first.",
                }
            )
        completed_cleanup = self._ids(
            WorkspaceCredentialCleanupJob,
            WorkspaceCredentialCleanupJob.connector_config_id == connector.id,
            WorkspaceCredentialCleanupJob.status == "completed",
        )
        pending_confirmations: list[str] = []
        confirmation_ids: dict[str, list[str]] = {}
        for model in CONFIRMATION_MODELS:
            rows = list(self.db.scalars(select(model).where(model.organization_id == org_id)).all())
            confirmation_ids[model.__tablename__] = sorted(str(row.id) for row in rows)
            pending_confirmations.extend(str(row.id) for row in rows if row.status == "pending")
        if pending_confirmations:
            blockers.append(
                {
                    "code": "mutation_confirmation_pending",
                    "message": "Invalidate pending mutation confirmations first.",
                }
            )
        active_drafts = self._ids(
            WorkspaceOnboardingDraft,
            WorkspaceOnboardingDraft.organization_id == org_id,
            ~WorkspaceOnboardingDraft.status.in_(TERMINAL_DRAFT_STATES),
        )
        if active_drafts:
            blockers.append(
                {"code": "onboarding_draft_active", "message": "Cancel the onboarding draft first."}
            )

        shared_credential_refs: list[str] = []
        if connector.credential_ref:
            other_connector = self.db.scalar(
                select(ConnectorConfig.id).where(
                    ConnectorConfig.id != connector.id,
                    ConnectorConfig.credential_ref == connector.credential_ref,
                )
            )
            candidate = self.db.scalar(
                select(WorkspaceConnectionCandidate.id).where(
                    WorkspaceConnectionCandidate.candidate_credential_ref
                    == connector.credential_ref,
                    WorkspaceConnectionCandidate.status.in_(("draft", "verified")),
                )
            )
            if other_connector or candidate:
                shared_credential_refs.append(connector.credential_ref)
                blockers.append(
                    {
                        "code": "shared_credential_reference",
                        "message": "The credential reference is shared or ambiguous.",
                    }
                )

        connector_accounts = self._ids(ConnectorAccount, ConnectorAccount.organization_id == org_id)
        capability_evidence = self._ids(
            GoogleWorkspaceCapabilityEvidence,
            GoogleWorkspaceCapabilityEvidence.connector_config_id == connector.id,
        )
        terminal_candidates = self._ids(
            WorkspaceConnectionCandidate,
            WorkspaceConnectionCandidate.connector_config_id == connector.id,
            WorkspaceConnectionCandidate.status.in_(TERMINAL_CANDIDATE_STATES),
        )
        candidate_evidence = self._ids(
            WorkspaceConnectionCandidateEvidence,
            WorkspaceConnectionCandidateEvidence.candidate_id.in_(
                [UUID(value) for value in terminal_candidates]
            )
            if terminal_candidates
            else False,
        )
        lifecycle_operations = self._ids(
            WorkspaceTenantLifecycleOperation,
            WorkspaceTenantLifecycleOperation.connector_config_id == connector.id,
        )
        terminal_drafts = self._ids(
            WorkspaceOnboardingDraft,
            WorkspaceOnboardingDraft.organization_id == org_id,
            WorkspaceOnboardingDraft.status.in_(TERMINAL_DRAFT_STATES),
        )
        assessments = self._ids(Assessment, Assessment.organization_id == org_id)
        assets = self._ids(Asset, Asset.organization_id == org_id)
        findings_count = (
            self.db.scalar(
                select(func.count(Finding.id))
                .join(Assessment)
                .where(Assessment.organization_id == org_id)
            )
            or 0
        )
        scan_count = (
            self.db.scalar(
                select(func.count(ScanRun.id))
                .join(Assessment)
                .where(Assessment.organization_id == org_id)
            )
            or 0
        )
        dread_count = (
            self.db.scalar(
                select(func.count())
                .select_from(Finding)
                .join(Assessment)
                .where(Assessment.organization_id == org_id, Finding.dread_score.has())
            )
            or 0
        )
        return {
            "target": {
                "connector_config_id": str(connector.id),
                "organization_id": str(org_id),
                "organization_name": connector.organization.name,
                "customer_id": str(customer_id),
                "google_customer_id": connector.google_customer_id,
                "variant": variant,
                "typed_confirmation": self._confirmation_text(connector.organization.name, variant),
                "connection_config_revision": connector.connection_config_revision,
                "lifecycle_revision": connector.lifecycle_revision,
                "lifecycle_state": connector.lifecycle_state,
            },
            "allowlist": {
                "connector_accounts": connector_accounts,
                "capability_evidence": capability_evidence,
                "terminal_candidates": terminal_candidates,
                "candidate_evidence": candidate_evidence,
                "lifecycle_operations": lifecycle_operations,
                "completed_cleanup_jobs": completed_cleanup,
                "terminal_onboarding_drafts": terminal_drafts,
                "confirmations": confirmation_ids,
            },
            "remove_counts": {
                "connector_configs": 1,
                "organizations": 1 if variant == "connector_and_organization" else 0,
                "connector_accounts": len(connector_accounts),
                "capability_evidence": len(capability_evidence),
                "connection_candidates": len(terminal_candidates),
                "candidate_evidence": len(candidate_evidence),
                "lifecycle_operations": len(lifecycle_operations),
                "completed_cleanup_jobs": len(completed_cleanup),
                "onboarding_drafts": len(terminal_drafts),
                "operational_confirmations": sum(len(v) for v in confirmation_ids.values()),
            },
            "retain_counts": {
                "customers": 1,
                "assessments": len(assessments),
                "assets": len(assets),
                "findings": findings_count,
                "dread_scores": dread_count,
                "scan_runs": scan_count,
            },
            "historical_ownership_changes": {
                "assessments": len(assessments) if variant == "connector_and_organization" else 0,
                "assets": len(assets) if variant == "connector_and_organization" else 0,
            },
            "credential_cleanup": {
                "provider": connector.credential_provider,
                "managed_cleanup_required": bool(
                    connector.credential_provider == "managed_file" and connector.credential_ref
                ),
                "external_credential_deleted": False,
                "shared_references": len(shared_credential_refs),
            },
            "identity_reservation": {
                "reservation_id": str(reservation.id),
                "revision": reservation.reservation_revision,
                "resulting_state": "reserved",
                "customer_id": str(reservation.customer_id),
            },
            "blockers": blockers,
        }

    def _archive_confirmations(
        self, connector: ConnectorConfig, anchor: HistoricalOrganizationAnchor
    ) -> None:
        for model in CONFIRMATION_MODELS:
            rows = list(
                self.db.scalars(
                    select(model).where(model.organization_id == connector.organization_id)
                ).all()
            )
            for row in rows:
                if row.status == "pending":
                    raise TenantRemovalError(
                        "mutation_confirmation_pending",
                        "Pending confirmation found during execution.",
                        409,
                    )
                operation = str(getattr(row, "operation", model.__tablename__))
                evidence = HistoricalWorkspaceMutationEvidence(
                    customer_id=connector.organization.customer_id,
                    historical_organization_id=anchor.id,
                    source_type=model.__tablename__,
                    source_id=row.id,
                    operation=operation,
                    outcome=row.status,
                    actor_user_id=row.actor_user_id,
                    occurred_at=row.consumed_at or row.created_at,
                    evidence_json={
                        "status": row.status,
                        "google_customer_id": getattr(row, "google_customer_id", None),
                        "token_material_retained": False,
                    },
                )
                self.db.add(evidence)
                self.db.delete(row)

    def _delete_allowlisted_operational_records(
        self, connector: ConnectorConfig, organization: Organization
    ) -> None:
        self.db.execute(
            delete(ConnectorAccount).where(ConnectorAccount.organization_id == organization.id)
        )
        self.db.execute(
            delete(GoogleWorkspaceCapabilityEvidence).where(
                GoogleWorkspaceCapabilityEvidence.connector_config_id == connector.id
            )
        )
        terminal = select(WorkspaceConnectionCandidate.id).where(
            WorkspaceConnectionCandidate.connector_config_id == connector.id,
            WorkspaceConnectionCandidate.status.in_(TERMINAL_CANDIDATE_STATES),
        )
        self.db.execute(
            delete(WorkspaceConnectionCandidateEvidence).where(
                WorkspaceConnectionCandidateEvidence.candidate_id.in_(terminal)
            )
        )
        self.db.execute(
            delete(WorkspaceConnectionCandidate).where(
                WorkspaceConnectionCandidate.connector_config_id == connector.id,
                WorkspaceConnectionCandidate.status.in_(TERMINAL_CANDIDATE_STATES),
            )
        )
        self.db.execute(
            delete(WorkspaceTenantLifecycleOperation).where(
                WorkspaceTenantLifecycleOperation.connector_config_id == connector.id
            )
        )
        self.db.execute(
            delete(WorkspaceCredentialCleanupJob).where(
                WorkspaceCredentialCleanupJob.connector_config_id == connector.id,
                WorkspaceCredentialCleanupJob.status == "completed",
            )
        )
        self.db.execute(
            delete(WorkspaceOnboardingDraft).where(
                WorkspaceOnboardingDraft.organization_id == organization.id,
                WorkspaceOnboardingDraft.status.in_(TERMINAL_DRAFT_STATES),
            )
        )

    def _prepare_credential_cleanup(
        self, connector: ConnectorConfig, receipt: WorkspaceTenantRemovalReceipt
    ) -> WorkspaceCredentialCleanupJob | None:
        if connector.credential_provider != "managed_file" or not connector.credential_ref:
            return None
        job = WorkspaceCredentialCleanupJob(
            connector_config_id=None,
            candidate_id=None,
            lifecycle_operation_id=None,
            removal_receipt_id=receipt.id,
            customer_id=connector.organization.customer_id,
            organization_id=None,
            storage_owner_id=connector.organization_id,
            credential_provider="managed_file",
            credential_ownership="managed",
            credential_ref=connector.credential_ref,
        )
        self.db.add(job)
        return job

    def _process_removal_cleanup(self, cleanup_id: UUID) -> None:
        job = self.db.get(WorkspaceCredentialCleanupJob, cleanup_id)
        if job is None or job.removal_receipt_id is None:
            return
        active_ref = self.db.scalar(
            select(ConnectorConfig.id).where(ConnectorConfig.credential_ref == job.credential_ref)
        )
        candidate_ref = self.db.scalar(
            select(WorkspaceConnectionCandidate.id).where(
                WorkspaceConnectionCandidate.candidate_credential_ref == job.credential_ref,
                WorkspaceConnectionCandidate.status.in_(("draft", "verified")),
            )
        )
        try:
            if (
                active_ref
                or candidate_ref
                or job.credential_provider != "managed_file"
                or job.credential_ownership != "managed"
            ):
                raise CredentialImportError(
                    "credential_still_referenced", "Credential is still referenced."
                )
            self.store.remove_reference(job.storage_owner_id, job.credential_ref)
            job.status = "completed"
            job.completed_at = datetime.now(UTC)
            job.last_error_code = None
        except CredentialImportError as error:
            job.status = "failed"
            job.last_error_code = error.code
        job.attempts += 1
        receipt = self.db.get(WorkspaceTenantRemovalReceipt, job.removal_receipt_id)
        if receipt is not None:
            receipt.cleanup_status = job.status
            receipt.outcome = (
                "removal_and_cleanup_completed"
                if job.status == "completed"
                else "managed_secret_cleanup_failed"
            )
        self.db.commit()

    def _connector(self, tenant_id: UUID, *, lock: bool) -> ConnectorConfig:
        statement = (
            select(ConnectorConfig)
            .where(
                ConnectorConfig.id == tenant_id,
                ConnectorConfig.connector_type == "google_workspace",
            )
            .options(selectinload(ConnectorConfig.organization))
        )
        if lock:
            statement = statement.with_for_update()
        connector = self.db.scalar(statement)
        if connector is None or connector.organization.customer_id is None:
            raise TenantRemovalError(
                "workspace_tenant_not_found", "Workspace tenant not found.", 404
            )
        return connector

    def _installation(self) -> WorkspaceInstallationIdentity:
        installation = self.db.scalar(
            select(WorkspaceInstallationIdentity).where(
                WorkspaceInstallationIdentity.singleton_key == "primary"
            )
        )
        if installation is None:
            installation = WorkspaceInstallationIdentity(singleton_key="primary")
            self.db.add(installation)
            self.db.flush()
        return installation

    def _anchor(self, organization: Organization) -> HistoricalOrganizationAnchor:
        anchor = self.db.scalar(
            select(HistoricalOrganizationAnchor).where(
                HistoricalOrganizationAnchor.original_organization_id == organization.id
            )
        )
        if anchor is None:
            anchor = HistoricalOrganizationAnchor(
                id=organization.id,
                customer_id=organization.customer_id,
                original_organization_id=organization.id,
                original_name=organization.name,
            )
            self.db.add(anchor)
            self.db.flush()
        if anchor.customer_id != organization.customer_id:
            raise TenantRemovalError(
                "historical_ownership_mismatch", "Historical ownership is inconsistent.", 409
            )
        return anchor

    def _reservation(
        self, connector: ConnectorConfig, anchor: HistoricalOrganizationAnchor
    ) -> WorkspaceTenantIdentityReservation:
        if not connector.google_customer_id or connector.identity_verification_status != "verified":
            raise TenantRemovalError(
                "verified_identity_required",
                "A verified immutable Google Customer ID is required.",
                409,
            )
        reservation = self.db.scalar(
            select(WorkspaceTenantIdentityReservation)
            .where(
                WorkspaceTenantIdentityReservation.google_customer_id
                == connector.google_customer_id
            )
            .with_for_update()
        )
        if reservation is None:
            reservation = WorkspaceTenantIdentityReservation(
                google_customer_id=connector.google_customer_id,
                customer_id=connector.organization.customer_id,
                historical_organization_id=anchor.id,
                active_connector_id=connector.id,
                state="claimed",
                last_claimed_at=datetime.now(UTC),
            )
            self.db.add(reservation)
        elif (
            reservation.customer_id != connector.organization.customer_id
            or reservation.active_connector_id != connector.id
        ):
            raise TenantRemovalError(
                "immutable_identity_conflict",
                "The verified Workspace identity is already reserved.",
                409,
            )
        return reservation

    def _database_identity(self) -> str:
        bind = self.db.get_bind()
        database = bind.url.database or "unknown"
        return hashlib.sha256(f"{bind.dialect.name}:{database}".encode()).hexdigest()

    def _unexpected_dependency_tables(self) -> list[str]:
        unexpected: set[str] = set()
        bind = self.db.get_bind()
        if bind.dialect.name == "sqlite":
            for table in Base.metadata.tables.values():
                for foreign_key in table.foreign_keys:
                    target = foreign_key.column.table.name
                    if (
                        target in KNOWN_REMOVAL_FK_TABLES
                        and table.name not in KNOWN_REMOVAL_FK_TABLES[target]
                    ):
                        unexpected.add(f"{table.name}->{target}")
            return sorted(unexpected)

        inspector = inspect(bind)
        for table_name in inspector.get_table_names():
            for foreign_key in inspector.get_foreign_keys(table_name):
                target = foreign_key.get("referred_table")
                if (
                    target in KNOWN_REMOVAL_FK_TABLES
                    and table_name not in KNOWN_REMOVAL_FK_TABLES[target]
                ):
                    unexpected.add(f"{table_name}->{target}")
        return sorted(unexpected)

    def _require_current_plan(
        self, plan: WorkspaceTenantRemovalPlan | None, digest: str, now: datetime
    ) -> None:
        if plan is None or plan.manifest_digest != digest:
            raise TenantRemovalError("removal_plan_not_found", "Removal plan not found.", 404)
        if plan.status != "planned" or self._aware(plan.expires_at) <= now:
            raise TenantRemovalError(
                "removal_plan_expired", "The removal plan expired or is no longer active.", 409
            )
        installation = self._installation()
        if (
            str(installation.id) != plan.manifest_json["installation_id"]
            or self._database_identity() != plan.manifest_json["database_identity"]
        ):
            raise TenantRemovalError(
                "database_identity_mismatch",
                "The plan belongs to another installation or database.",
                409,
            )
        if (
            plan.retention_policy_version != RETENTION_POLICY_VERSION
            or plan.approval_policy_version != self.approval_policy_version
        ):
            raise TenantRemovalError(
                "removal_policy_changed", "Removal policy changed; generate a fresh plan.", 409
            )

    def _require_typed_confirmation(self, plan: WorkspaceTenantRemovalPlan, typed: str) -> None:
        if not secrets.compare_digest(
            plan.manifest_json["scope"]["target"]["typed_confirmation"], typed
        ):
            raise TenantRemovalError(
                "typed_confirmation_mismatch",
                "The typed confirmation does not match the removal scope.",
                422,
            )

    @staticmethod
    def _confirmation_text(name: str, variant: str) -> str:
        suffix = (
            "CONNECTOR AND ORGANIZATION" if variant == "connector_and_organization" else "CONNECTOR"
        )
        return f"REMOVE {name} {suffix}"

    def _approval_count(self, plan_id: UUID, now: datetime) -> int:
        return (
            self.db.scalar(
                select(func.count(WorkspaceTenantRemovalApproval.id)).where(
                    WorkspaceTenantRemovalApproval.plan_id == plan_id,
                    WorkspaceTenantRemovalApproval.revoked_at.is_(None),
                    WorkspaceTenantRemovalApproval.expires_at > now,
                )
            )
            or 0
        )

    def _ids(self, model: Any, *conditions: Any) -> list[str]:
        return sorted(
            str(value) for value in self.db.scalars(select(model.id).where(*conditions)).all()
        )

    @staticmethod
    def _digest(value: dict[str, Any]) -> str:
        payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def _token_digest(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    @staticmethod
    def _aware(value: datetime) -> datetime:
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)

    @staticmethod
    def _require_platform_admin(actor: User) -> None:
        if not is_platform_admin(actor):
            raise TenantRemovalError(
                "platform_admin_required", "Platform administrator role required.", 403
            )

    def _plan_read(self, plan: WorkspaceTenantRemovalPlan) -> WorkspaceTenantRemovalPlanRead:
        scope = plan.manifest_json["scope"]
        return WorkspaceTenantRemovalPlanRead(
            plan_id=plan.id,
            manifest_digest=plan.manifest_digest,
            variant=plan.variant,
            status=plan.status,
            target=scope["target"],
            remove=scope["remove_counts"],
            retain=scope["retain_counts"],
            historical_ownership_changes=scope["historical_ownership_changes"],
            credential_cleanup=scope["credential_cleanup"],
            identity_reservation=scope["identity_reservation"],
            blockers=scope["blockers"],
            required_approvals=plan.required_approvals,
            approval_count=self._approval_count(plan.id, datetime.now(UTC)),
            created_at=plan.created_at,
            expires_at=plan.expires_at,
        )

    @staticmethod
    def _receipt_read(
        receipt: WorkspaceTenantRemovalReceipt, *, replay: bool = False
    ) -> WorkspaceTenantRemovalReceiptRead:
        return WorkspaceTenantRemovalReceiptRead(
            receipt_id=receipt.id,
            manifest_digest=receipt.manifest_digest,
            variant=receipt.variant,
            customer_id=receipt.customer_id,
            original_organization_id=receipt.original_organization_id,
            original_connector_config_id=receipt.original_connector_config_id,
            outcome=receipt.outcome,
            cleanup_status=receipt.cleanup_status,
            removed_counts=receipt.removed_counts_json,
            retained_counts=receipt.retained_counts_json,
            external_revocation_performed=receipt.external_revocation_performed,
            completed_at=receipt.completed_at,
            idempotent_replay=replay,
        )
