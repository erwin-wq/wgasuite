from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httplib2
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import build
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import user_can_admin_customer
from app.connectors.google_workspace_credentials import (
    DIRECTORY_USER_READONLY_SCOPE,
    CredentialProviderRegistry,
    DelegatedCredentialFactory,
    FileCredentialProvider,
    ManagedFileCredentialProvider,
)
from app.connectors.google_workspace_errors import map_google_api_error
from app.connectors.google_workspace_recovery import require_google_workspace_recovery_unlocked
from app.core.config import get_settings
from app.models import (
    ConnectorConfig,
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
    WorkspaceCredentialCleanupJob,
    WorkspaceTenantLifecycleOperation,
    WorkspaceTenantReauthenticationGrant,
)
from app.schemas.workspace_tenant import WorkspaceTenantLifecycleOperationRead
from app.services.audit import record_audit_event
from app.services.google_workspace_credential_import import (
    CredentialImportError,
    ManagedCredentialStore,
)

logger = logging.getLogger(__name__)
DIAGNOSTIC_LEASE = timedelta(minutes=2)


class LifecycleError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class WorkspaceTenantLifecycleService:
    """Apply local lifecycle transitions without creating a disabled-tenant API bypass."""

    def __init__(self, db: Session, *, client_builder: Any = build) -> None:
        self.db = db
        self.settings = get_settings()
        self.client_builder = client_builder
        self.store = ManagedCredentialStore(
            self.settings.google_workspace_managed_credentials_directory
        )
        providers = CredentialProviderRegistry(
            [
                FileCredentialProvider(self.settings.google_workspace_credentials_directory),
                ManagedFileCredentialProvider(
                    self.settings.google_workspace_managed_credentials_directory
                ),
            ]
        )
        self.credential_factory = DelegatedCredentialFactory(providers)

    def disable(
        self, actor: User, tenant_id: UUID, payload: Any
    ) -> WorkspaceTenantLifecycleOperationRead:
        replay = self._replay(actor, tenant_id, "disable", payload.idempotency_key)
        if replay:
            return self._read(replay, replay=True)
        connector = self._connector(actor, tenant_id, lock=True)
        replay = self._replay(actor, tenant_id, "disable", payload.idempotency_key)
        if replay:
            return self._read(replay, replay=True)
        self._require_transition(connector, payload, {"active"})
        self._require_quiescent(connector)
        operation = self._new_operation(actor, connector, "disable", "disabled", payload)
        self._invalidate_confirmations(connector.organization_id)
        connector.lifecycle_state = "disabled"
        connector.lifecycle_revision += 1
        connector.connection_health = "stale"
        self._finish(operation, connector)
        self.db.commit()
        self._audit(actor, connector, operation, google_requests=0)
        return self._read(operation)

    def resume(
        self, actor: User, tenant_id: UUID, payload: Any
    ) -> WorkspaceTenantLifecycleOperationRead:
        replay = self._replay(actor, tenant_id, "resume", payload.idempotency_key)
        if replay:
            return self._read(replay, replay=True)
        connector = self._connector(actor, tenant_id, lock=True)
        replay = self._replay(actor, tenant_id, "resume", payload.idempotency_key)
        if replay:
            return self._read(replay, replay=True)
        self._require_transition(connector, payload, {"disabled"})
        self._require_quiescent(connector)
        self._require_current_capability_evidence(connector)
        expected_lifecycle_revision = connector.lifecycle_revision
        expected_config_revision = connector.connection_config_revision
        operation = self._new_operation(actor, connector, "resume", "active", payload)
        self.db.commit()

        try:
            self._verify_existing_binding(connector)
        except LifecycleError as error:
            self._fail_operation(operation.id, error.code)
            self._audit_resume_failure(actor, connector, error.code)
            raise
        except Exception as error:
            mapped = map_google_api_error(error)
            self._fail_operation(operation.id, mapped.code.value)
            self._audit_resume_failure(actor, connector, mapped.code.value)
            raise LifecycleError(mapped.code.value, str(mapped), 422) from None

        connector = self._connector(actor, tenant_id, lock=True)
        operation = self.db.scalar(
            select(WorkspaceTenantLifecycleOperation)
            .where(WorkspaceTenantLifecycleOperation.id == operation.id)
            .with_for_update()
        )
        if operation is None or operation.status != "pending":
            raise LifecycleError(
                "lifecycle_operation_conflict",
                "The resume operation is no longer pending. The tenant remains disabled.",
                409,
            )
        if (
            connector.lifecycle_state != "disabled"
            or connector.lifecycle_revision != expected_lifecycle_revision
            or connector.connection_config_revision != expected_config_revision
        ):
            self._fail_operation(operation.id, "stale_tenant_revision")
            raise LifecycleError(
                "stale_tenant_revision",
                "The tenant changed during verification. It remains disabled.",
                409,
            )
        now = datetime.now(UTC)
        connector.lifecycle_state = "active"
        connector.lifecycle_revision += 1
        connector.connection_health = "healthy"
        connector.status = "connected"
        connector.last_successful_verification_at = now
        connector.last_tested_at = now
        connector.last_error = None
        connector.last_error_code = None
        self._finish(operation, connector)
        self.db.commit()
        self._audit(actor, connector, operation, google_requests=1)
        return self._read(operation)

    def disconnect(
        self, actor: User, tenant_id: UUID, payload: Any
    ) -> WorkspaceTenantLifecycleOperationRead:
        replay = self._replay(actor, tenant_id, "disconnect", payload.idempotency_key)
        if replay:
            return self._read(replay, replay=True)
        if payload.confirmation != "DISCONNECT":
            raise LifecycleError(
                "disconnect_confirmation_required",
                "Type DISCONNECT to confirm this local connection removal.",
                422,
            )
        connector = self._connector(actor, tenant_id, lock=True)
        replay = self._replay(actor, tenant_id, "disconnect", payload.idempotency_key)
        if replay:
            return self._read(replay, replay=True)
        self._require_transition(connector, payload, {"active", "disabled"})
        self._require_quiescent(connector)
        operation = self._new_operation(actor, connector, "disconnect", "disconnected", payload)
        self.db.flush()
        old_provider = connector.credential_provider
        old_ref = connector.credential_ref
        cleanup: WorkspaceCredentialCleanupJob | None = None
        if old_provider == "managed_file" and old_ref:
            cleanup = WorkspaceCredentialCleanupJob(
                connector_config_id=connector.id,
                candidate_id=None,
                lifecycle_operation_id=operation.id,
                customer_id=connector.organization.customer_id,
                organization_id=connector.organization_id,
                storage_owner_id=connector.organization_id,
                credential_provider="managed_file",
                credential_ownership="managed",
                credential_ref=old_ref,
            )
            self.db.add(cleanup)
        self._invalidate_confirmations(connector.organization_id)
        connector.lifecycle_state = "disconnected"
        connector.lifecycle_revision += 1
        connector.connection_config_revision += 1
        connector.connection_test_generation += 1
        connector.connection_health = "stale"
        connector.status = "not_configured"
        connector.credential_ref = None
        connector.service_account_email = None
        connector.service_account_client_id = None
        connector.last_error = None
        connector.last_error_code = None
        self._finish(operation, connector)
        self.db.commit()
        if cleanup is not None:
            self.process_cleanup(actor, cleanup.id)
        self._audit(
            actor,
            connector,
            operation,
            google_requests=0,
            metadata={
                "credential_provider": old_provider,
                "credential_cleanup": self._cleanup_status(operation.id),
                "external_revocation_performed": False,
            },
        )
        return self._read(operation)

    def process_cleanup(self, actor: User, cleanup_id: UUID) -> WorkspaceCredentialCleanupJob:
        job = self.db.scalar(
            select(WorkspaceCredentialCleanupJob)
            .where(WorkspaceCredentialCleanupJob.id == cleanup_id)
            .with_for_update()
        )
        if job is None or job.lifecycle_operation_id is None:
            raise LifecycleError("cleanup_job_not_found", "Lifecycle cleanup job not found.", 404)
        connector = self._connector(actor, job.connector_config_id, lock=False)
        if (
            job.customer_id != connector.organization.customer_id
            or job.organization_id != connector.organization_id
            or job.storage_owner_id != job.organization_id
            or job.credential_provider != "managed_file"
            or job.credential_ownership != "managed"
        ):
            raise LifecycleError(
                "cleanup_ownership_mismatch", "Cleanup ownership verification failed.", 409
            )
        if job.status == "completed":
            return job
        active_ref = self.db.scalar(
            select(ConnectorConfig.id).where(
                ConnectorConfig.credential_provider == "managed_file",
                ConnectorConfig.credential_ref == job.credential_ref,
            )
        )
        candidate_ref = self.db.scalar(
            select(WorkspaceConnectionCandidate.id).where(
                WorkspaceConnectionCandidate.status.in_(("draft", "verified")),
                WorkspaceConnectionCandidate.credential_provider == "managed_file",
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

    def retry_cleanup(self, actor: User, tenant_id: UUID) -> WorkspaceTenantLifecycleOperationRead:
        connector = self._connector(actor, tenant_id)
        operation = self.db.scalar(
            select(WorkspaceTenantLifecycleOperation)
            .where(
                WorkspaceTenantLifecycleOperation.connector_config_id == connector.id,
                WorkspaceTenantLifecycleOperation.operation == "disconnect",
                WorkspaceTenantLifecycleOperation.status == "completed",
            )
            .order_by(WorkspaceTenantLifecycleOperation.completed_at.desc())
        )
        if operation is None:
            raise LifecycleError(
                "cleanup_job_not_found", "No disconnect cleanup is available.", 404
            )
        jobs = list(
            self.db.scalars(
                select(WorkspaceCredentialCleanupJob).where(
                    WorkspaceCredentialCleanupJob.lifecycle_operation_id == operation.id,
                    WorkspaceCredentialCleanupJob.status.in_(("pending", "failed")),
                )
            ).all()
        )
        for job in jobs:
            self.process_cleanup(actor, job.id)
        return self._read(operation, replay=True)

    def _connector(self, actor: User, tenant_id: UUID, *, lock: bool = False) -> ConnectorConfig:
        statement = (
            select(ConnectorConfig)
            .where(
                ConnectorConfig.id == tenant_id,
                ConnectorConfig.connector_type == "google_workspace",
            )
            .options(
                selectinload(ConnectorConfig.capability_evidence),
                selectinload(ConnectorConfig.organization),
            )
        )
        if lock:
            statement = statement.with_for_update()
        connector = self.db.scalar(statement)
        if connector is None:
            raise LifecycleError("workspace_tenant_not_found", "Workspace tenant not found.", 404)
        customer = connector.organization.customer
        if customer is None or not user_can_admin_customer(actor, customer.id):
            raise LifecycleError("workspace_tenant_not_found", "Workspace tenant not found.", 404)
        if customer.status != "active":
            raise LifecycleError(
                "customer_inactive", "An inactive customer cannot change tenant lifecycle.", 409
            )
        return connector

    def _replay(
        self, actor: User, tenant_id: UUID, operation: str, key: UUID
    ) -> WorkspaceTenantLifecycleOperation | None:
        existing = self.db.scalar(
            select(WorkspaceTenantLifecycleOperation).where(
                WorkspaceTenantLifecycleOperation.idempotency_key == key
            )
        )
        if existing is None:
            return None
        connector = self._connector(actor, tenant_id)
        if (
            existing.connector_config_id != connector.id
            or existing.actor_user_id != actor.id
            or existing.operation != operation
            or existing.status != "completed"
        ):
            raise LifecycleError(
                "idempotency_key_conflict", "This idempotency key belongs to another request.", 409
            )
        return existing

    @staticmethod
    def _require_transition(connector: ConnectorConfig, payload: Any, allowed: set[str]) -> None:
        if connector.lifecycle_state not in allowed:
            raise LifecycleError(
                "illegal_lifecycle_transition",
                f"The requested transition is unavailable from {connector.lifecycle_state}.",
                409,
            )
        if (
            connector.connection_config_revision != payload.expected_config_revision
            or connector.lifecycle_revision != payload.expected_lifecycle_revision
        ):
            raise LifecycleError(
                "stale_tenant_revision", "The tenant changed. Refresh before continuing.", 409
            )

    def _require_quiescent(self, connector: ConnectorConfig) -> None:
        now = datetime.now(UTC)
        pending_operation = self.db.scalar(
            select(WorkspaceTenantLifecycleOperation)
            .where(
                WorkspaceTenantLifecycleOperation.connector_config_id == connector.id,
                WorkspaceTenantLifecycleOperation.status == "pending",
            )
            .order_by(WorkspaceTenantLifecycleOperation.created_at)
            .with_for_update()
        )
        if pending_operation is not None:
            started = pending_operation.created_at
            if started.tzinfo is None:
                started = started.replace(tzinfo=UTC)
            if started > now - DIAGNOSTIC_LEASE:
                raise LifecycleError(
                    "tenant_lifecycle_operation_in_progress",
                    "Wait for the active tenant lifecycle operation to finish.",
                    409,
                )
            pending_operation.status = "failed"
            pending_operation.failure_code = "lifecycle_operation_abandoned"
            pending_operation.completed_at = now
            self.db.add(pending_operation)
            self.db.flush()
        if self.db.scalar(
            select(WorkspaceConnectionCandidate.id).where(
                WorkspaceConnectionCandidate.connector_config_id == connector.id,
                WorkspaceConnectionCandidate.status.in_(("draft", "verified")),
            )
        ):
            raise LifecycleError(
                "open_connection_candidate",
                "Cancel the open connection candidate before changing lifecycle state.",
                409,
            )
        for evidence in connector.capability_evidence:
            started = evidence.verification_started_at
            if started is not None and started.tzinfo is None:
                started = started.replace(tzinfo=UTC)
            if evidence.active_run_id and started and started > now - DIAGNOSTIC_LEASE:
                raise LifecycleError(
                    "tenant_activity_in_progress",
                    "Wait for the active tenant diagnostic to finish before continuing.",
                    409,
                )

    @staticmethod
    def _require_current_capability_evidence(connector: ConnectorConfig) -> None:
        if not any(
            item.capability_key == "directory.users.read"
            and item.status == "verified"
            and item.config_revision == connector.connection_config_revision
            for item in connector.capability_evidence
        ):
            raise LifecycleError(
                "current_capability_evidence_required",
                "Current delegated-user capability evidence is required before resume.",
                409,
            )

    def _verify_existing_binding(self, connector: ConnectorConfig) -> None:
        if (
            not connector.credentials_configured
            or not connector.admin_subject_email
            or not connector.google_customer_id
        ):
            raise LifecycleError(
                "active_credential_unavailable", "The preserved connection is incomplete.", 409
            )
        require_google_workspace_recovery_unlocked(self.settings)
        credentials, _ = self.credential_factory.create(connector, [DIRECTORY_USER_READONLY_SCOPE])
        client = self.client_builder(
            "admin",
            "directory_v1",
            http=AuthorizedHttp(
                credentials,
                http=httplib2.Http(timeout=self.settings.google_workspace_request_timeout_seconds),
            ),
            cache_discovery=False,
        )
        try:
            response = (
                client.users()
                .get(
                    userKey=connector.admin_subject_email,
                    projection="basic",
                    viewType="admin_view",
                    fields="id,primaryEmail,customerId",
                )
                .execute(num_retries=0)
            )
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()
        if (
            not isinstance(response, dict)
            or str(response.get("primaryEmail", "")).casefold()
            != connector.admin_subject_email.casefold()
            or response.get("customerId") != connector.google_customer_id
        ):
            raise LifecycleError(
                "google_tenant_mismatch",
                "The preserved connection did not verify the immutable tenant identity.",
                409,
            )

    def _invalidate_confirmations(self, organization_id: UUID) -> int:
        count = 0
        now = datetime.now(UTC)
        for model in (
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
        ):
            rows = list(
                self.db.scalars(
                    select(model).where(
                        model.organization_id == organization_id,
                        model.status == "pending",
                    )
                ).all()
            )
            for row in rows:
                row.status = "invalidated"
                row.consumed_at = now
                self.db.add(row)
            count += len(rows)
        reauthentication_grants = list(
            self.db.scalars(
                select(WorkspaceTenantReauthenticationGrant).where(
                    WorkspaceTenantReauthenticationGrant.organization_id == organization_id,
                    WorkspaceTenantReauthenticationGrant.consumed_at.is_(None),
                )
            ).all()
        )
        for grant in reauthentication_grants:
            grant.consumed_at = now
            self.db.add(grant)
        count += len(reauthentication_grants)
        return count

    def _new_operation(
        self, actor: User, connector: ConnectorConfig, operation: str, to_state: str, payload: Any
    ) -> WorkspaceTenantLifecycleOperation:
        record = WorkspaceTenantLifecycleOperation(
            connector_config_id=connector.id,
            customer_id=connector.organization.customer_id,
            organization_id=connector.organization_id,
            actor_user_id=actor.id,
            operation=operation,
            from_state=connector.lifecycle_state,
            to_state=to_state,
            expected_config_revision=payload.expected_config_revision,
            idempotency_key=payload.idempotency_key,
            reason=payload.reason,
        )
        self.db.add(record)
        return record

    def _fail_operation(self, operation_id: UUID, code: str) -> None:
        operation = self.db.get(WorkspaceTenantLifecycleOperation, operation_id)
        if operation is None:
            return
        operation.status = "failed"
        operation.failure_code = code
        operation.completed_at = datetime.now(UTC)
        self.db.add(operation)
        self.db.commit()

    @staticmethod
    def _finish(operation: WorkspaceTenantLifecycleOperation, connector: ConnectorConfig) -> None:
        operation.status = "completed"
        operation.resulting_config_revision = connector.connection_config_revision
        operation.completed_at = datetime.now(UTC)

    def _cleanup_status(self, operation_id: UUID) -> str:
        jobs = list(
            self.db.scalars(
                select(WorkspaceCredentialCleanupJob).where(
                    WorkspaceCredentialCleanupJob.lifecycle_operation_id == operation_id
                )
            ).all()
        )
        if not jobs:
            return "not_required"
        if any(job.status == "failed" for job in jobs):
            return "failed"
        if any(job.status == "pending" for job in jobs):
            return "pending"
        return "completed"

    def _read(
        self, operation: WorkspaceTenantLifecycleOperation, *, replay: bool = False
    ) -> WorkspaceTenantLifecycleOperationRead:
        connector = self.db.get(ConnectorConfig, operation.connector_config_id)
        if connector is None:
            raise LifecycleError("workspace_tenant_not_found", "Workspace tenant not found.", 404)
        return WorkspaceTenantLifecycleOperationRead(
            operation_id=operation.id,
            operation=operation.operation,
            lifecycle_state=connector.lifecycle_state,
            connection_config_revision=connector.connection_config_revision,
            lifecycle_revision=connector.lifecycle_revision,
            cleanup_status=self._cleanup_status(operation.id),
            google_requests=1 if operation.operation in {"resume", "reconnect"} else 0,
            idempotent_replay=replay,
        )

    def _audit(
        self,
        actor: User,
        connector: ConnectorConfig,
        operation: WorkspaceTenantLifecycleOperation,
        *,
        google_requests: int,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        record_audit_event(
            db=self.db,
            actor=actor,
            action=f"workspace_tenant.{operation.operation}",
            object_type="connector_config",
            object_id=connector.id,
            customer_id=connector.organization.customer_id,
            outcome="success",
            metadata={
                "from_state": operation.from_state,
                "to_state": operation.to_state,
                "resulting_config_revision": operation.resulting_config_revision,
                "lifecycle_revision": connector.lifecycle_revision,
                "google_requests": google_requests,
                **(metadata or {}),
            },
        )

    def _audit_resume_failure(self, actor: User, connector: ConnectorConfig, reason: str) -> None:
        record_audit_event(
            db=self.db,
            actor=actor,
            action="workspace_tenant.resume",
            object_type="connector_config",
            object_id=connector.id,
            customer_id=connector.organization.customer_id,
            outcome="failed",
            reason=reason,
            metadata={
                "from_state": "disabled",
                "to_state": "active",
                "connection_config_revision": connector.connection_config_revision,
                "lifecycle_revision": connector.lifecycle_revision,
                "google_requests": 1,
            },
        )
