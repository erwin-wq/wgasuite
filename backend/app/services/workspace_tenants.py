from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.api.deps import (
    get_active_customer_ids_for_user,
    is_platform_admin,
    is_platform_user,
    user_can_admin_customer,
    user_can_operate_customer_connector,
)
from app.models import (
    ConnectorConfig,
    Organization,
    User,
    WorkspaceConnectionCandidate,
    WorkspaceCredentialCleanupJob,
)
from app.schemas.workspace_tenant import (
    WorkspaceTenantCapabilityEvidenceRead,
    WorkspaceTenantRead,
)
from app.services.workspace_tenant_diagnostics import remediation_for_error


class WorkspaceTenantInventory:
    """Build a bounded local projection without Google API calls or secret resolution."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def list_for_actor(self, actor: User) -> list[WorkspaceTenantRead]:
        statement = self._base_statement().order_by(
            ConnectorConfig.display_name, ConnectorConfig.id
        )
        if not is_platform_user(actor):
            customer_ids = get_active_customer_ids_for_user(actor)
            if not customer_ids:
                return []
            statement = statement.where(
                ConnectorConfig.organization.has(Organization.customer_id.in_(customer_ids))
            )
        connectors = list(self.db.scalars(statement).unique().all())
        return [self._project(actor, connector) for connector in connectors]

    def get_for_actor(self, actor: User, connector_id: UUID) -> WorkspaceTenantRead | None:
        connector = self.db.scalar(self._base_statement().where(ConnectorConfig.id == connector_id))
        if connector is None:
            return None
        customer_id = connector.organization.customer_id
        if not is_platform_user(actor) and customer_id not in get_active_customer_ids_for_user(
            actor
        ):
            return None
        return self._project(actor, connector)

    @staticmethod
    def _base_statement():
        return (
            select(ConnectorConfig)
            .where(ConnectorConfig.connector_type == "google_workspace")
            .options(
                joinedload(ConnectorConfig.organization).joinedload(Organization.customer),
                selectinload(ConnectorConfig.capability_evidence),
            )
        )

    def _project(self, actor: User, connector: ConnectorConfig) -> WorkspaceTenantRead:
        organization = connector.organization
        customer = organization.customer
        if customer is None or organization.customer_id is None:
            raise RuntimeError("Workspace tenant connector has no customer boundary.")
        can_view_operational_identity = is_platform_user(actor) or user_can_admin_customer(
            actor, customer.id
        )
        can_test = (
            customer.status == "active"
            and connector.lifecycle_state in {"draft", "active"}
            and user_can_operate_customer_connector(actor, customer.id)
        )
        actions: list[str] = ["view_connection"]
        if can_test:
            actions.append("test_connection")
        if (
            can_test
            and connector.lifecycle_state == "active"
            and connector.identity_verification_status == "verified"
            and connector.google_customer_id
        ):
            actions.append("run_diagnostics")
        if (
            customer.status == "active"
            and connector.lifecycle_state == "active"
            and connector.identity_verification_status == "verified"
            and user_can_admin_customer(actor, customer.id)
        ):
            actions.append("replace_connection")
        can_manage_lifecycle = customer.status == "active" and user_can_admin_customer(
            actor, customer.id
        )
        if can_manage_lifecycle and connector.lifecycle_state == "active":
            actions.extend(("disable", "disconnect"))
        elif can_manage_lifecycle and connector.lifecycle_state == "disabled":
            actions.extend(("resume", "disconnect"))
        elif can_manage_lifecycle and connector.lifecycle_state == "disconnected":
            actions.append("reconnect")
        if is_platform_admin(actor) and connector.lifecycle_state == "disconnected":
            actions.append("permanent_remove")
        now = datetime.now(UTC)
        capabilities = []
        for evidence in sorted(connector.capability_evidence, key=lambda item: item.capability_key):
            expires_at = evidence.expires_at
            if expires_at is not None and expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            current_revision = evidence.config_revision == connector.connection_config_revision
            evidence_status = (
                "stale"
                if not current_revision or (expires_at is not None and expires_at <= now)
                else evidence.status
            )
            capabilities.append(
                WorkspaceTenantCapabilityEvidenceRead(
                    capability_key=evidence.capability_key,
                    status=evidence_status,
                    checked_at=evidence.checked_at,
                    expires_at=evidence.expires_at,
                    current_revision=current_revision,
                    last_successful_at=evidence.last_successful_at,
                    last_failed_at=evidence.last_failed_at,
                    error_code=evidence.error_code,
                    error_category=evidence.error_category,
                    result_message=evidence.result_message,
                    probe_contract_version=evidence.probe_contract_version,
                    api_method=evidence.api_method,
                    required_scope=evidence.required_scope,
                    request_count=evidence.request_count,
                    in_progress=evidence.active_run_id is not None,
                    remediation_steps=remediation_for_error(evidence.error_code),
                )
            )
        ownership = "unconfigured"
        if connector.credentials_configured:
            ownership = "managed" if connector.credential_provider == "managed_file" else "external"
        open_candidate_count = (
            self.db.scalar(
                select(func.count(WorkspaceConnectionCandidate.id)).where(
                    WorkspaceConnectionCandidate.connector_config_id == connector.id,
                    WorkspaceConnectionCandidate.status.in_(("draft", "verified")),
                )
            )
            or 0
        )
        cleanup_states = list(
            self.db.scalars(
                select(WorkspaceCredentialCleanupJob.status).where(
                    WorkspaceCredentialCleanupJob.connector_config_id == connector.id,
                    WorkspaceCredentialCleanupJob.lifecycle_operation_id.is_not(None),
                )
            ).all()
        )
        cleanup_status = "not_required"
        if any(state == "failed" for state in cleanup_states):
            cleanup_status = "failed"
            if can_manage_lifecycle:
                actions.append("retry_cleanup")
        elif any(state == "pending" for state in cleanup_states):
            cleanup_status = "pending"
            if can_manage_lifecycle:
                actions.append("retry_cleanup")
        elif cleanup_states:
            cleanup_status = "completed"
        pending_activity = []
        if open_candidate_count:
            pending_activity.append("connection_candidate")
        if any(item.active_run_id is not None for item in connector.capability_evidence):
            pending_activity.append("capability_diagnostic")
        if self.db.scalar(
            select(WorkspaceCredentialCleanupJob.id).where(
                WorkspaceCredentialCleanupJob.connector_config_id == connector.id,
                WorkspaceCredentialCleanupJob.status.in_(("pending", "failed")),
            )
        ):
            pending_activity.append("credential_cleanup")
        return WorkspaceTenantRead(
            id=connector.id,
            display_name=connector.display_name,
            customer_id=customer.id,
            customer_name=customer.name,
            customer_status=customer.status,
            organization_id=organization.id,
            organization_name=organization.name,
            lifecycle_state=connector.lifecycle_state,
            connection_health=connector.connection_health,
            identity_verification_status=connector.identity_verification_status,
            configured_domain=connector.primary_domain,
            google_customer_id=(
                connector.google_customer_id if can_view_operational_identity else None
            ),
            service_account_client_id=(
                connector.service_account_client_id if can_view_operational_identity else None
            ),
            delegated_administrator_configured=bool(connector.admin_subject_email),
            credential_ownership=ownership,
            last_successful_verification_at=connector.last_successful_verification_at,
            last_failed_verification_at=connector.last_failed_verification_at,
            last_error_code=connector.last_error_code,
            connection_config_revision=connector.connection_config_revision,
            lifecycle_revision=connector.lifecycle_revision,
            cleanup_status=cleanup_status,
            open_candidate_count=open_candidate_count,
            pending_activity=pending_activity,
            capabilities=capabilities,
            available_actions=actions,
        )
