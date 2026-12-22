from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httplib2
from google.oauth2 import service_account
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import build
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.api.deps import user_can_admin_customer
from app.connectors.google_workspace_credentials import (
    DIRECTORY_USER_READONLY_SCOPE,
    FileCredentialProvider,
    is_valid_admin_subject,
)
from app.connectors.google_workspace_errors import map_google_api_error
from app.connectors.google_workspace_recovery import require_google_workspace_recovery_unlocked
from app.core.config import get_settings
from app.models import (
    ConnectorConfig,
    GoogleWorkspaceCapabilityEvidence,
    GoogleWorkspaceDelegateConfirmation,
    GoogleWorkspaceGroupAliasConfirmation,
    GoogleWorkspaceGroupChangeConfirmation,
    GoogleWorkspaceGroupMembershipConfirmation,
    GoogleWorkspaceLicenseChangeConfirmation,
    GoogleWorkspaceOrgUnitCreationConfirmation,
    GoogleWorkspaceOrgUnitDeleteConfirmation,
    GoogleWorkspaceOrgUnitDescriptionConfirmation,
    GoogleWorkspaceUserOrgUnitConfirmation,
    GoogleWorkspaceUserSecurityConfirmation,
    GoogleWorkspaceUserStatusConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
    User,
    WorkspaceConnectionCandidate,
    WorkspaceConnectionCandidateEvidence,
    WorkspaceCredentialCleanupJob,
    WorkspaceTenantLifecycleOperation,
)
from app.schemas.workspace_connection_replacement import (
    WorkspaceConnectionCandidateEvidenceRead,
    WorkspaceConnectionCandidateRead,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_capabilities import CAPABILITY_BY_ID
from app.services.google_workspace_credential_import import (
    MANAGED_CREDENTIAL_REFERENCE,
    CredentialImportError,
    ManagedCredentialStore,
    validate_service_account_json,
)
from app.services.workspace_tenant_diagnostics import DiagnosticContext, WorkspaceTenantDiagnostics

logger = logging.getLogger(__name__)


class ReplacementError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class WorkspaceConnectionReplacementService:
    """Prepare, prove, and atomically promote an isolated connector replacement."""

    def __init__(self, db: Session, *, client_builder: Any = build) -> None:
        self.db = db
        self.settings = get_settings()
        self.store = ManagedCredentialStore(
            self.settings.google_workspace_managed_credentials_directory
        )
        self.external = FileCredentialProvider(self.settings.google_workspace_credentials_directory)
        self.client_builder = client_builder

    def _connector(
        self,
        actor: User,
        connector_id: UUID,
        *,
        lock: bool = False,
        allow_disconnected: bool = False,
    ) -> ConnectorConfig:
        statement = select(ConnectorConfig).where(
            ConnectorConfig.id == connector_id,
            ConnectorConfig.connector_type == "google_workspace",
        )
        if lock:
            statement = statement.with_for_update()
        connector = self.db.scalar(statement)
        if connector is None:
            raise ReplacementError("workspace_tenant_not_found", "Workspace tenant not found.", 404)
        customer = connector.organization.customer
        if customer is None or not user_can_admin_customer(actor, customer.id):
            raise ReplacementError("workspace_tenant_not_found", "Workspace tenant not found.", 404)
        if customer.status != "active":
            raise ReplacementError(
                "customer_inactive",
                "Connection replacement is unavailable for an inactive customer.",
                409,
            )
        allowed_states = {"active", "disconnected"} if allow_disconnected else {"active"}
        if connector.lifecycle_state not in allowed_states:
            raise ReplacementError(
                "tenant_lifecycle_blocked",
                "Only an active tenant can prepare a replacement. Reconnect is handled separately.",
                409,
            )
        if connector.identity_verification_status != "verified" or not connector.google_customer_id:
            raise ReplacementError(
                "tenant_identity_unverified",
                "Verify the immutable Google customer identity first.",
                409,
            )
        return connector

    def _candidate(
        self, actor: User, connector_id: UUID, candidate_id: UUID, *, lock: bool = False
    ) -> tuple[ConnectorConfig, WorkspaceConnectionCandidate]:
        connector = self._connector(actor, connector_id, lock=lock, allow_disconnected=True)
        statement = select(WorkspaceConnectionCandidate).where(
            WorkspaceConnectionCandidate.id == candidate_id,
            WorkspaceConnectionCandidate.connector_config_id == connector.id,
            WorkspaceConnectionCandidate.customer_id == connector.organization.customer_id,
            WorkspaceConnectionCandidate.organization_id == connector.organization_id,
            WorkspaceConnectionCandidate.created_by_user_id == actor.id,
        )
        if lock:
            statement = statement.with_for_update()
        candidate = self.db.scalar(statement)
        if candidate is None:
            raise ReplacementError(
                "replacement_candidate_not_found", "Replacement candidate not found.", 404
            )
        expected_state = (
            "disconnected"
            if candidate.workflow == "reconnect" and candidate.status != "promoted"
            else "active"
        )
        if connector.lifecycle_state != expected_state:
            raise ReplacementError(
                "tenant_lifecycle_blocked",
                "The candidate no longer matches the tenant lifecycle state.",
                409,
            )
        return connector, candidate

    @staticmethod
    def _active_verified_capabilities(connector: ConnectorConfig) -> set[str]:
        return {
            item.capability_key
            for item in connector.capability_evidence
            if item.config_revision == connector.connection_config_revision
            and item.status == "verified"
            and item.capability_key in CAPABILITY_BY_ID
            and CAPABILITY_BY_ID[item.capability_key].verification_supported
        }

    @staticmethod
    def _historically_verified_capabilities(connector: ConnectorConfig) -> set[str]:
        return {
            item.capability_key
            for item in connector.capability_evidence
            if item.status == "verified"
            and item.capability_key in CAPABILITY_BY_ID
            and CAPABILITY_BY_ID[item.capability_key].verification_supported
        }

    def create(self, actor: User, connector_id: UUID, payload: Any) -> WorkspaceConnectionCandidate:
        connector = self._connector(
            actor,
            connector_id,
            lock=True,
            allow_disconnected=payload.workflow == "reconnect",
        )
        if payload.workflow == "reconnect" and connector.lifecycle_state != "disconnected":
            raise ReplacementError(
                "tenant_lifecycle_blocked", "Reconnect requires a disconnected tenant.", 409
            )
        if payload.workflow != "reconnect" and connector.lifecycle_state != "active":
            raise ReplacementError(
                "tenant_lifecycle_blocked", "Replacement requires an active tenant.", 409
            )
        if connector.connection_config_revision != payload.expected_active_revision:
            raise ReplacementError(
                "stale_connector_revision",
                "The active connection changed. Refresh and try again.",
                409,
            )
        if payload.workflow == "connection_repair" and connector.connection_health not in {
            "degraded",
            "failed",
            "stale",
        }:
            raise ReplacementError(
                "connection_repair_not_required",
                "Connection repair is available only for degraded, failed, or stale health.",
                409,
            )
        if payload.workflow != "reconnect" and (
            not connector.credentials_configured
            or not connector.service_account_email
            or not connector.service_account_client_id
        ):
            raise ReplacementError(
                "active_credential_unavailable",
                "The active credential metadata is incomplete.",
                409,
            )
        if self.db.scalar(
            select(WorkspaceConnectionCandidate.id).where(
                WorkspaceConnectionCandidate.connector_config_id == connector.id,
                WorkspaceConnectionCandidate.status.in_(("draft", "verified")),
            )
        ):
            raise ReplacementError(
                "replacement_candidate_exists",
                "An editable replacement candidate already exists.",
                409,
            )
        admin = payload.admin_subject_email or connector.admin_subject_email
        if not is_valid_admin_subject(admin):
            raise ReplacementError(
                "invalid_admin_subject", "Enter a valid delegated administrator email."
            )
        required = (
            self._historically_verified_capabilities(connector)
            if payload.workflow == "reconnect"
            else self._active_verified_capabilities(connector)
        )
        selected = set(payload.selected_capability_ids or required)
        if not selected.issubset(CAPABILITY_BY_ID) or any(
            not CAPABILITY_BY_ID[item].verification_supported for item in selected
        ):
            raise ReplacementError(
                "invalid_capability", "One or more selected diagnostics are unavailable."
            )
        if not required.issubset(selected):
            raise ReplacementError(
                "capability_degradation_blocked",
                "Previously verified capabilities cannot be omitted from promotion checks.",
                409,
            )
        candidate = WorkspaceConnectionCandidate(
            connector_config_id=connector.id,
            organization_id=connector.organization_id,
            customer_id=connector.organization.customer_id,
            created_by_user_id=actor.id,
            workflow=payload.workflow,
            expected_active_revision=connector.connection_config_revision,
            credential_provider=(
                connector.credential_provider if payload.workflow != "reconnect" else "unconfigured"
            ),
            credential_ownership=(
                "managed"
                if payload.workflow != "reconnect"
                and connector.credential_provider == "managed_file"
                else "external"
            ),
            credential_storage_owner=(
                "active"
                if payload.workflow != "reconnect"
                and connector.credential_provider == "managed_file"
                else "external"
            ),
            candidate_credential_ref=connector.credential_ref or "",
            service_account_email=connector.service_account_email or "",
            service_account_client_id=connector.service_account_client_id or "",
            admin_subject_email=admin,
            selected_capability_ids=json.dumps(sorted(selected)),
        )
        self.db.add(candidate)
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise ReplacementError(
                "replacement_candidate_exists",
                "An editable replacement candidate already exists.",
                409,
            ) from None
        self.db.refresh(candidate)
        self._audit(actor, connector, candidate, "workspace_tenant.replacement_created")
        return candidate

    def update(
        self, actor: User, connector_id: UUID, candidate_id: UUID, payload: Any
    ) -> WorkspaceConnectionCandidate:
        connector, candidate = self._candidate(actor, connector_id, candidate_id, lock=True)
        self._editable(candidate, payload.revision, allow_verified=True)
        selected = set(json.loads(candidate.selected_capability_ids))
        if payload.selected_capability_ids is not None:
            selected = set(payload.selected_capability_ids)
            required = (
                self._historically_verified_capabilities(connector)
                if candidate.workflow == "reconnect"
                else self._active_verified_capabilities(connector)
            )
            if not selected.issubset(CAPABILITY_BY_ID) or any(
                not CAPABILITY_BY_ID[item].verification_supported for item in selected
            ):
                raise ReplacementError(
                    "invalid_capability", "One or more selected diagnostics are unavailable."
                )
            if not required.issubset(selected):
                raise ReplacementError(
                    "capability_degradation_blocked",
                    "Previously verified capabilities cannot be omitted from promotion checks.",
                    409,
                )
            candidate.selected_capability_ids = json.dumps(sorted(selected))
        if payload.admin_subject_email is not None:
            if not is_valid_admin_subject(payload.admin_subject_email):
                raise ReplacementError(
                    "invalid_admin_subject", "Enter a valid delegated administrator email."
                )
            candidate.admin_subject_email = payload.admin_subject_email
        self._invalidate(candidate)
        self.db.commit()
        self.db.refresh(candidate)
        return candidate

    def import_managed(
        self, actor: User, connector_id: UUID, candidate_id: UUID, revision: int, raw: bytes
    ) -> WorkspaceConnectionCandidate:
        _, candidate = self._candidate(actor, connector_id, candidate_id, lock=True)
        self._editable(candidate, revision, allow_verified=True)
        info, metadata = validate_service_account_json(raw)
        self.store.store(candidate.id, info)
        candidate.credential_provider = "managed_file"
        candidate.credential_ownership = "managed"
        candidate.credential_storage_owner = "candidate"
        candidate.candidate_credential_ref = MANAGED_CREDENTIAL_REFERENCE
        candidate.service_account_email = metadata.email
        candidate.service_account_client_id = metadata.client_id
        self._invalidate(candidate)
        self.db.commit()
        self.db.refresh(candidate)
        return candidate

    def select_external(
        self,
        actor: User,
        connector_id: UUID,
        candidate_id: UUID,
        revision: int,
        credential_ref: str,
    ) -> WorkspaceConnectionCandidate:
        connector, candidate = self._candidate(actor, connector_id, candidate_id, lock=True)
        self._editable(candidate, revision, allow_verified=True)
        try:
            info = dict(
                self.external.load_service_account_info(
                    organization_id=connector.organization_id, credential_ref=credential_ref
                )
            )
            _, metadata = validate_service_account_json(json.dumps(info).encode())
        except Exception:
            raise ReplacementError(
                "external_credential_unavailable",
                "The provisioned credential is missing or invalid.",
                422,
            ) from None
        if (
            candidate.credential_storage_owner == "candidate"
            and candidate.credential_ownership == "managed"
        ):
            self.store.remove(candidate.id)
        candidate.credential_provider = "file"
        candidate.credential_ownership = "external"
        candidate.credential_storage_owner = "external"
        candidate.candidate_credential_ref = credential_ref
        candidate.service_account_email = metadata.email
        candidate.service_account_client_id = metadata.client_id
        self._invalidate(candidate)
        self.db.commit()
        self.db.refresh(candidate)
        return candidate

    def verify_identity(
        self, actor: User, connector_id: UUID, candidate_id: UUID, revision: int
    ) -> WorkspaceConnectionCandidate:
        connector, candidate = self._candidate(actor, connector_id, candidate_id)
        self._editable(candidate, revision)
        self._require_active_revision(connector, candidate)
        if (
            candidate.credential_provider not in {"managed_file", "file"}
            or not candidate.candidate_credential_ref
            or not candidate.service_account_email
            or not candidate.service_account_client_id
        ):
            raise ReplacementError(
                "candidate_credential_required",
                "Select and validate a candidate credential before verification.",
                409,
            )
        client = None
        try:
            client = self._build_client(connector, candidate, DIRECTORY_USER_READONLY_SCOPE)
            response = (
                client.users()
                .get(
                    userKey=candidate.admin_subject_email,
                    projection="basic",
                    viewType="admin_view",
                    fields="id,primaryEmail,customerId",
                )
                .execute(num_retries=0)
            )
            if (
                not isinstance(response, dict)
                or str(response.get("primaryEmail", "")).casefold()
                != candidate.admin_subject_email.casefold()
            ):
                raise ReplacementError(
                    "google_identity_mismatch",
                    "Google returned an unexpected delegated administrator identity.",
                )
            if response.get("customerId") != connector.google_customer_id:
                raise ReplacementError(
                    "google_tenant_mismatch",
                    "The candidate belongs to a different Google Workspace customer.",
                    409,
                )
        except ReplacementError as error:
            self._record_candidate_evidence(
                candidate, "directory.users.read", "failed", error.code, 1
            )
            self.db.commit()
            self._audit(
                actor,
                connector,
                candidate,
                "workspace_tenant.replacement_identity_verified",
                outcome="failed",
                reason=error.code,
            )
            raise
        except Exception as exc:
            mapped = map_google_api_error(exc)
            self._record_candidate_evidence(
                candidate, "directory.users.read", "failed", mapped.code.value, 1, str(mapped)
            )
            self.db.commit()
            self._audit(
                actor,
                connector,
                candidate,
                "workspace_tenant.replacement_identity_verified",
                outcome="failed",
                reason=mapped.code.value,
            )
            raise ReplacementError(mapped.code.value, str(mapped), 400) from None
        finally:
            self._close(client)
        candidate.verified_google_customer_id = connector.google_customer_id
        candidate.verified_revision = candidate.revision
        candidate.verified_at = datetime.now(UTC)
        candidate.status = "verified"
        self._record_candidate_evidence(candidate, "directory.users.read", "verified", None, 1)
        self.db.add(candidate)
        self.db.commit()
        self.db.refresh(candidate)
        self._audit(actor, connector, candidate, "workspace_tenant.replacement_identity_verified")
        return candidate

    def verify_capability(
        self, actor: User, connector_id: UUID, candidate_id: UUID, revision: int, capability_id: str
    ) -> WorkspaceConnectionCandidateEvidence:
        connector, candidate = self._candidate(actor, connector_id, candidate_id)
        self._editable(candidate, revision, allow_verified=True)
        self._require_active_revision(connector, candidate)
        if (
            candidate.verified_revision != candidate.revision
            or candidate.verified_google_customer_id != connector.google_customer_id
        ):
            raise ReplacementError(
                "fresh_identity_verification_required",
                "Verify the current candidate identity first.",
                409,
            )
        selected = set(json.loads(candidate.selected_capability_ids))
        capability = CAPABILITY_BY_ID.get(capability_id)
        if (
            capability is None
            or capability_id not in selected
            or not capability.verification_supported
        ):
            raise ReplacementError(
                "invalid_capability",
                "This capability is not selected for candidate verification.",
                422,
            )
        client = None
        error_code = None
        message = capability.verification_evidence
        try:
            client = self._build_client(connector, candidate, capability.read_scopes[0])
            context = DiagnosticContext(
                connector_id=connector.id,
                organization_id=connector.organization_id,
                customer_id=connector.organization.customer_id,
                google_customer_id=connector.google_customer_id,
                admin_subject_email=candidate.admin_subject_email,
                config_revision=connector.connection_config_revision,
                run_id=candidate.id,
            )
            WorkspaceTenantDiagnostics._execute_probe(client, context, capability)
        except Exception as exc:
            mapped = map_google_api_error(exc)
            error_code = mapped.code.value
            message = str(mapped)
        finally:
            self._close(client)
        evidence = self._record_candidate_evidence(
            candidate, capability_id, "failed" if error_code else "verified", error_code, 1, message
        )
        self.db.commit()
        self.db.refresh(evidence)
        self._audit(
            actor,
            connector,
            candidate,
            "workspace_tenant.replacement_capability_verified",
            outcome="failed" if error_code else "success",
            reason=error_code,
            metadata={"capability_id": capability_id, "request_count": 1},
        )
        return evidence

    def promote(
        self, actor: User, connector_id: UUID, candidate_id: UUID, payload: Any
    ) -> WorkspaceConnectionCandidate:
        connector, candidate = self._candidate(actor, connector_id, candidate_id, lock=True)
        if candidate.status == "promoted":
            if candidate.promotion_idempotency_key == payload.idempotency_key:
                return candidate
            raise ReplacementError(
                "replacement_already_promoted", "This replacement was already promoted.", 409
            )
        self._editable(candidate, payload.revision, allow_verified=True)
        if (
            payload.expected_active_revision != connector.connection_config_revision
            or candidate.expected_active_revision != connector.connection_config_revision
        ):
            raise ReplacementError(
                "stale_connector_revision",
                "The active connection changed. Prepare a new candidate.",
                409,
            )
        if (
            candidate.verified_revision != candidate.revision
            or candidate.verified_google_customer_id != connector.google_customer_id
        ):
            raise ReplacementError(
                "fresh_identity_verification_required",
                "Fresh matching identity verification is required.",
                409,
            )
        required = (
            self._historically_verified_capabilities(connector)
            if candidate.workflow == "reconnect"
            else self._active_verified_capabilities(connector)
        )
        verified = {
            item.capability_key
            for item in candidate.evidence
            if item.candidate_revision == candidate.revision and item.status == "verified"
        }
        missing = sorted(required - verified)
        if missing:
            raise ReplacementError(
                "capability_degradation_blocked",
                "Every previously verified capability must pass for the candidate.",
                409,
            )
        self._deny_pending_mutations(connector.organization_id)

        old_provider = connector.credential_provider
        old_ref = connector.credential_ref
        new_ref = candidate.candidate_credential_ref
        staged_ref: str | None = None
        if (
            candidate.credential_provider == "managed_file"
            and candidate.credential_storage_owner == "candidate"
        ):
            staged_ref = f"active-{candidate.id.hex}"
            self.store.store_reference(
                connector.organization_id, staged_ref, self.store.load(candidate.id)
            )
            new_ref = staged_ref
        cleanup_jobs: list[WorkspaceCredentialCleanupJob] = []
        now = datetime.now(UTC)
        try:
            connector.credential_provider = candidate.credential_provider
            connector.credential_ref = new_ref
            connector.service_account_email = candidate.service_account_email
            connector.service_account_client_id = candidate.service_account_client_id
            connector.admin_subject_email = candidate.admin_subject_email
            connector.connection_config_revision += 1
            connector.connection_test_generation += 1
            connector.status = "connected"
            connector.connection_health = "healthy"
            connector.last_error = None
            connector.last_error_code = None
            connector.last_tested_at = now
            connector.last_successful_verification_at = now
            if candidate.workflow == "reconnect":
                connector.lifecycle_state = "active"
                connector.lifecycle_revision += 1
            candidate.status = "promoted"
            candidate.promoted_at = now
            candidate.promoted_active_revision = connector.connection_config_revision
            candidate.promotion_idempotency_key = payload.idempotency_key
            if candidate.workflow == "reconnect":
                self.db.add(
                    WorkspaceTenantLifecycleOperation(
                        connector_config_id=connector.id,
                        customer_id=connector.organization.customer_id,
                        organization_id=connector.organization_id,
                        actor_user_id=actor.id,
                        operation="reconnect",
                        from_state="disconnected",
                        to_state="active",
                        expected_config_revision=payload.expected_active_revision,
                        resulting_config_revision=connector.connection_config_revision,
                        idempotency_key=payload.idempotency_key,
                        status="completed",
                        completed_at=now,
                    )
                )
            for item in candidate.evidence:
                if item.candidate_revision != candidate.revision:
                    continue
                active = next(
                    (
                        value
                        for value in connector.capability_evidence
                        if value.capability_key == item.capability_key
                    ),
                    None,
                )
                if active is None:
                    active = GoogleWorkspaceCapabilityEvidence(
                        connector_config_id=connector.id,
                        capability_key=item.capability_key,
                        config_revision=connector.connection_config_revision,
                    )
                    connector.capability_evidence.append(active)
                active.config_revision = connector.connection_config_revision
                active.status = item.status
                active.checked_at = item.checked_at
                active.last_successful_at = (
                    item.checked_at if item.status == "verified" else active.last_successful_at
                )
                active.last_failed_at = (
                    item.checked_at if item.status == "failed" else active.last_failed_at
                )
                active.error_code = item.error_code
                active.result_message = item.result_message
                active.probe_contract_version = item.probe_contract_version
                active.api_method = item.api_method
                active.required_scope = item.required_scope
                active.request_count = item.request_count
            if old_provider == "managed_file" and old_ref and old_ref != new_ref:
                cleanup = WorkspaceCredentialCleanupJob(
                    connector_config_id=connector.id,
                    candidate_id=candidate.id,
                    customer_id=connector.organization.customer_id,
                    organization_id=connector.organization_id,
                    storage_owner_id=connector.organization_id,
                    credential_provider="managed_file",
                    credential_ownership="managed",
                    credential_ref=old_ref,
                )
                self.db.add(cleanup)
                cleanup_jobs.append(cleanup)
            if candidate.credential_storage_owner == "candidate":
                candidate_cleanup = WorkspaceCredentialCleanupJob(
                    connector_config_id=connector.id,
                    candidate_id=candidate.id,
                    customer_id=connector.organization.customer_id,
                    organization_id=connector.organization_id,
                    storage_owner_id=candidate.id,
                    credential_provider="managed_file",
                    credential_ownership="managed",
                    credential_ref=MANAGED_CREDENTIAL_REFERENCE,
                )
                self.db.add(candidate_cleanup)
                cleanup_jobs.append(candidate_cleanup)
            self.db.add_all([connector, candidate])
            self.db.commit()
        except Exception:
            self.db.rollback()
            if staged_ref:
                try:
                    self.store.remove_reference(connector.organization_id, staged_ref)
                except CredentialImportError:
                    pass
            raise
        for cleanup in cleanup_jobs:
            self.process_cleanup(actor, cleanup.id)
        self._audit(
            actor,
            connector,
            candidate,
            "workspace_tenant.replacement_promoted",
            metadata={
                "active_revision": connector.connection_config_revision,
                "cleanup_status": self._cleanup_status(cleanup_jobs),
            },
        )
        if candidate.workflow == "reconnect":
            record_audit_event(
                db=self.db,
                actor=actor,
                action="workspace_tenant.reconnect",
                object_type="connector_config",
                object_id=connector.id,
                customer_id=connector.organization.customer_id,
                outcome="success",
                metadata={
                    "from_state": "disconnected",
                    "to_state": "active",
                    "resulting_config_revision": connector.connection_config_revision,
                    "lifecycle_revision": connector.lifecycle_revision,
                    "google_requests": 1 + len(verified),
                },
            )
        return candidate

    def cancel(
        self, actor: User, connector_id: UUID, candidate_id: UUID, revision: int
    ) -> WorkspaceConnectionCandidate:
        connector, candidate = self._candidate(actor, connector_id, candidate_id, lock=True)
        self._editable(candidate, revision, allow_verified=True)
        if (
            candidate.credential_storage_owner == "candidate"
            and candidate.credential_ownership == "managed"
        ):
            self.store.remove(candidate.id)
        candidate.status = "cancelled"
        candidate.cancelled_at = datetime.now(UTC)
        candidate.revision += 1
        self.db.add(candidate)
        self.db.commit()
        self.db.refresh(candidate)
        self._audit(actor, connector, candidate, "workspace_tenant.replacement_cancelled")
        return candidate

    def process_cleanup(self, actor: User, cleanup_id: UUID) -> WorkspaceCredentialCleanupJob:
        job = self.db.scalar(
            select(WorkspaceCredentialCleanupJob)
            .where(WorkspaceCredentialCleanupJob.id == cleanup_id)
            .with_for_update()
        )
        if job is None:
            raise ReplacementError("cleanup_job_not_found", "Cleanup job not found.", 404)
        connector = self._connector(actor, job.connector_config_id, allow_disconnected=True)
        if (
            job.customer_id != connector.organization.customer_id
            or job.organization_id != connector.organization_id
            or job.storage_owner_id not in {job.organization_id, job.candidate_id}
            or job.credential_provider != "managed_file"
            or job.credential_ownership != "managed"
        ):
            raise ReplacementError(
                "cleanup_ownership_mismatch", "Cleanup ownership verification failed.", 409
            )
        if job.status == "completed":
            return job
        active_ref = self.db.scalar(
            select(ConnectorConfig.id).where(
                ConnectorConfig.organization_id == job.organization_id,
                ConnectorConfig.credential_provider == "managed_file",
                ConnectorConfig.credential_ref == job.credential_ref,
            )
        )
        candidate_ref = self.db.scalar(
            select(WorkspaceConnectionCandidate.id).where(
                WorkspaceConnectionCandidate.organization_id == job.organization_id,
                WorkspaceConnectionCandidate.status.in_(("draft", "verified")),
                WorkspaceConnectionCandidate.credential_provider == "managed_file",
                WorkspaceConnectionCandidate.credential_storage_owner == "active",
                WorkspaceConnectionCandidate.candidate_credential_ref == job.credential_ref,
            )
        )
        if active_ref or candidate_ref:
            job.status = "failed"
            job.last_error_code = "credential_still_referenced"
        else:
            try:
                self.store.remove_reference(job.storage_owner_id, job.credential_ref)
                job.status = "completed"
                job.completed_at = datetime.now(UTC)
                job.last_error_code = None
            except CredentialImportError as error:
                job.status = "failed"
                job.last_error_code = error.code
        job.attempts += 1
        self.db.add(job)
        self.db.commit()
        self.db.refresh(job)
        return job

    def retry_cleanup(
        self, actor: User, connector_id: UUID, candidate_id: UUID
    ) -> list[WorkspaceCredentialCleanupJob]:
        _, candidate = self._candidate(actor, connector_id, candidate_id)
        if candidate.status != "promoted":
            raise ReplacementError(
                "replacement_not_promoted", "Cleanup applies only after promotion.", 409
            )
        jobs = list(
            self.db.scalars(
                select(WorkspaceCredentialCleanupJob).where(
                    WorkspaceCredentialCleanupJob.candidate_id == candidate.id,
                    WorkspaceCredentialCleanupJob.status.in_(("pending", "failed")),
                )
            ).all()
        )
        return [self.process_cleanup(actor, item.id) for item in jobs]

    def list(self, actor: User, connector_id: UUID) -> list[WorkspaceConnectionCandidate]:
        connector = self._connector(actor, connector_id, allow_disconnected=True)
        return list(
            self.db.scalars(
                select(WorkspaceConnectionCandidate)
                .where(
                    WorkspaceConnectionCandidate.connector_config_id == connector.id,
                    WorkspaceConnectionCandidate.created_by_user_id == actor.id,
                )
                .options(selectinload(WorkspaceConnectionCandidate.evidence))
                .order_by(WorkspaceConnectionCandidate.created_at.desc())
            ).all()
        )

    def read(self, candidate: WorkspaceConnectionCandidate) -> WorkspaceConnectionCandidateRead:
        cleanup_status = None
        if candidate.status == "promoted":
            jobs = list(
                self.db.scalars(
                    select(WorkspaceCredentialCleanupJob).where(
                        WorkspaceCredentialCleanupJob.candidate_id == candidate.id
                    )
                ).all()
            )
            cleanup_status = self._cleanup_status(jobs)
        evidence = [
            WorkspaceConnectionCandidateEvidenceRead(
                capability_key=item.capability_key,
                status=item.status,
                current_revision=item.candidate_revision == candidate.revision,
                checked_at=item.checked_at,
                error_code=item.error_code,
                result_message=item.result_message,
                probe_contract_version=item.probe_contract_version,
                api_method=item.api_method,
                required_scope=item.required_scope,
                request_count=item.request_count,
            )
            for item in sorted(candidate.evidence, key=lambda value: value.capability_key)
        ]
        return WorkspaceConnectionCandidateRead(
            id=candidate.id,
            connector_config_id=candidate.connector_config_id,
            organization_id=candidate.organization_id,
            customer_id=candidate.customer_id,
            workflow=candidate.workflow,
            status=candidate.status,
            expected_active_revision=candidate.expected_active_revision,
            revision=candidate.revision,
            credential_provider=candidate.credential_provider,
            credential_ownership=candidate.credential_ownership,
            credentials_configured=bool(
                candidate.candidate_credential_ref
                and candidate.service_account_email
                and candidate.service_account_client_id
                and candidate.credential_provider in {"managed_file", "file"}
            ),
            service_account_email=candidate.service_account_email,
            service_account_client_id=candidate.service_account_client_id,
            admin_subject_email=candidate.admin_subject_email,
            selected_capability_ids=json.loads(candidate.selected_capability_ids),
            identity_verification_status=(
                "verified" if candidate.verified_revision == candidate.revision else "not_verified"
            ),
            verified_at=candidate.verified_at,
            promoted_at=candidate.promoted_at,
            cancelled_at=candidate.cancelled_at,
            promoted_active_revision=candidate.promoted_active_revision,
            cleanup_status=cleanup_status,
            evidence=evidence,
            created_at=candidate.created_at,
            updated_at=candidate.updated_at,
        )

    @staticmethod
    def _editable(
        candidate: WorkspaceConnectionCandidate, revision: int, *, allow_verified: bool = False
    ) -> None:
        allowed = {"draft", "verified"} if allow_verified else {"draft"}
        if candidate.status not in allowed:
            raise ReplacementError(
                "replacement_candidate_not_editable",
                "This replacement candidate is no longer editable.",
                409,
            )
        if candidate.revision != revision:
            raise ReplacementError(
                "stale_candidate_revision",
                "The replacement candidate changed. Refresh and try again.",
                409,
            )

    @staticmethod
    def _require_active_revision(
        connector: ConnectorConfig, candidate: WorkspaceConnectionCandidate
    ) -> None:
        if connector.connection_config_revision != candidate.expected_active_revision:
            raise ReplacementError(
                "stale_connector_revision",
                "The active connection changed. Prepare a new candidate.",
                409,
            )

    def _invalidate(self, candidate: WorkspaceConnectionCandidate) -> None:
        candidate.revision += 1
        candidate.status = "draft"
        candidate.verified_google_customer_id = None
        candidate.verified_revision = None
        candidate.verified_at = None
        self.db.add(candidate)

    def _candidate_info(
        self, connector: ConnectorConfig, candidate: WorkspaceConnectionCandidate
    ) -> dict[str, Any]:
        if candidate.credential_provider == "managed_file":
            if candidate.credential_storage_owner == "candidate":
                return self.store.load(candidate.id)
            return self.store.load_reference(
                connector.organization_id, candidate.candidate_credential_ref
            )
        return dict(
            self.external.load_service_account_info(
                organization_id=connector.organization_id,
                credential_ref=candidate.candidate_credential_ref,
            )
        )

    def _build_client(
        self, connector: ConnectorConfig, candidate: WorkspaceConnectionCandidate, scope: str
    ) -> Any:
        require_google_workspace_recovery_unlocked(self.settings)
        credentials = service_account.Credentials.from_service_account_info(
            self._candidate_info(connector, candidate), scopes=[scope]
        ).with_subject(candidate.admin_subject_email)
        return self.client_builder(
            "admin",
            "directory_v1",
            http=AuthorizedHttp(
                credentials,
                http=httplib2.Http(timeout=self.settings.google_workspace_request_timeout_seconds),
            ),
            cache_discovery=False,
        )

    def _record_candidate_evidence(
        self,
        candidate: WorkspaceConnectionCandidate,
        capability_id: str,
        status: str,
        error_code: str | None,
        request_count: int,
        message: str | None = None,
    ) -> WorkspaceConnectionCandidateEvidence:
        capability = CAPABILITY_BY_ID[capability_id]
        evidence = self.db.scalar(
            select(WorkspaceConnectionCandidateEvidence).where(
                WorkspaceConnectionCandidateEvidence.candidate_id == candidate.id,
                WorkspaceConnectionCandidateEvidence.capability_key == capability_id,
            )
        )
        if evidence is None:
            evidence = WorkspaceConnectionCandidateEvidence(
                candidate_id=candidate.id,
                capability_key=capability_id,
                candidate_revision=candidate.revision,
                status=status,
                checked_at=datetime.now(UTC),
            )
        evidence.candidate_revision = candidate.revision
        evidence.status = status
        evidence.checked_at = datetime.now(UTC)
        evidence.error_code = error_code
        evidence.result_message = message or (
            capability.verification_evidence
            if status == "verified"
            else "Candidate verification failed."
        )
        evidence.probe_contract_version = capability.probe_contract_version
        evidence.api_method = capability.verification_api_method
        evidence.required_scope = capability.read_scopes[0]
        evidence.request_count = request_count
        self.db.add(evidence)
        return evidence

    def _deny_pending_mutations(self, organization_id: UUID) -> None:
        confirmation_models = (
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
            GoogleWorkspaceUserSecurityConfirmation,
            GoogleWorkspaceUserUpdateConfirmation,
        )
        for model in confirmation_models:
            row = self.db.scalar(
                select(model.id).where(
                    model.organization_id == organization_id,
                    model.status == "pending",
                    model.expires_at > datetime.now(UTC),
                )
            )
            if row:
                raise ReplacementError(
                    "pending_mutation_confirmation",
                    "Resolve or allow pending Workspace mutation confirmations to expire "
                    "before promotion.",
                    409,
                )

    def _audit(
        self,
        actor: User,
        connector: ConnectorConfig,
        candidate: WorkspaceConnectionCandidate,
        action: str,
        *,
        outcome: str = "success",
        reason: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        safe = {
            "workflow": candidate.workflow,
            "candidate_revision": candidate.revision,
            "expected_active_revision": candidate.expected_active_revision,
            "credential_provider": candidate.credential_provider,
            **(metadata or {}),
        }
        record_audit_event(
            db=self.db,
            actor=actor,
            action=action,
            object_type="workspace_connection_candidate",
            object_id=candidate.id,
            customer_id=connector.organization.customer_id,
            outcome=outcome,
            reason=reason,
            metadata=safe,
        )

    @staticmethod
    def _close(client: Any | None) -> None:
        close = getattr(client, "close", None)
        if callable(close):
            close()

    @staticmethod
    def _cleanup_status(jobs: list[WorkspaceCredentialCleanupJob]) -> str:
        if not jobs:
            return "not_required"
        if any(item.status == "failed" for item in jobs):
            return "failed"
        if any(item.status == "pending" for item in jobs):
            return "pending"
        return "completed"
