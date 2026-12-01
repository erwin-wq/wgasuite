from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import user_can_operate_customer_connector
from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.models import (
    ConnectorConfig,
    GoogleWorkspaceCapabilityEvidence,
    User,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_capabilities import (
    CAPABILITY_BY_ID,
    WorkspaceCapability,
)
from app.services.google_workspace_connection import categorize_error

logger = logging.getLogger(__name__)

RUN_LEASE = timedelta(minutes=2)


class DiagnosticError(Exception):
    def __init__(self, code: str, message: str, status_code: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class DiagnosticContext:
    connector_id: UUID
    organization_id: UUID
    customer_id: UUID
    google_customer_id: str
    admin_subject_email: str
    config_revision: int
    run_id: UUID


@dataclass(frozen=True)
class DiagnosticOutcome:
    evidence: GoogleWorkspaceCapabilityEvidence
    persisted: bool


def _connector_claim_statement(tenant_id: UUID):
    """Lock only the connector row; PostgreSQL rejects FOR UPDATE on outer-joined rows."""

    return (
        select(ConnectorConfig)
        .where(
            ConnectorConfig.id == tenant_id,
            ConnectorConfig.connector_type == "google_workspace",
        )
        .with_for_update()
    )


def remediation_for_error(error_code: str | None) -> list[str]:
    if not error_code:
        return []
    mapping = {
        "credentials_not_found": [
            "Confirm that the configured credential still exists in its managed or external "
            "provider."
        ],
        "invalid_credentials": [
            "Replace or repair the service-account credential through the approved rotation "
            "workflow."
        ],
        "invalid_admin_subject": [
            "Review the configured delegated administrator in the connection settings."
        ],
        "delegation_rejected": [
            "Compare the active numeric OAuth client ID with the Google Admin DWD entry.",
            "Confirm the exact capability scope and delegated administrator, then allow for "
            "propagation.",
        ],
        "google_authentication_rejected": [
            "Verify the service-account key state and delegated authentication configuration."
        ],
        "missing_scope_or_permission": [
            "Confirm the exact listed scope in Domain-Wide Delegation.",
            "Confirm the delegated administrator has the documented read privilege.",
        ],
        "google_api_unavailable": [
            "Confirm that the required Google API is enabled in the credential's Cloud project."
        ],
        "google_forbidden": [
            "Review API enablement, the exact DWD scope, delegated administrator privileges, "
            "and tenant selection.",
            "Google's generic 403 response does not prove which of those causes applies.",
        ],
        "google_unauthorized": [
            "Verify the active credential and delegated authentication configuration."
        ],
        "google_not_found": [
            "Verify that the active connector still targets the expected Google Workspace customer."
        ],
        "google_rate_limited": ["Wait before manually running this diagnostic again."],
        "google_service_unavailable": [
            "Wait for the Google service to recover before manually running this diagnostic again."
        ],
        "google_timeout": [
            "Check outbound connectivity and retry the read-only diagnostic manually after the "
            "timeout."
        ],
        "google_network_error": [
            "Check DNS, proxy, firewall, and outbound HTTPS connectivity from the backend."
        ],
        "google_tenant_mismatch": [
            "Stop and verify the connector's immutable Google customer identity and delegated "
            "administrator."
        ],
    }
    return mapping.get(
        error_code,
        ["Review the connection configuration and the capability's official Google documentation."],
    )


class WorkspaceTenantDiagnostics:
    """Run one explicitly selected, bounded, read-only capability probe."""

    def __init__(
        self,
        db: Session,
        client_factory: GoogleWorkspaceClientFactory,
    ) -> None:
        self.db = db
        self.client_factory = client_factory

    @classmethod
    def from_settings(cls, db: Session) -> "WorkspaceTenantDiagnostics":
        return cls(db, GoogleWorkspaceClientFactory.from_settings(db))

    def verify(
        self,
        *,
        actor: User,
        tenant_id: UUID,
        capability_id: str,
        expected_config_revision: int,
    ) -> DiagnosticOutcome:
        capability = CAPABILITY_BY_ID.get(capability_id)
        if capability is None:
            raise DiagnosticError(
                "diagnostic_capability_unknown", "Diagnostic capability not found.", 404
            )
        if not capability.verification_supported:
            raise DiagnosticError(
                "diagnostic_verification_unsupported",
                capability.verification_limitations,
                422,
            )

        context = self._claim(
            actor=actor,
            tenant_id=tenant_id,
            capability=capability,
            expected_config_revision=expected_config_revision,
        )
        checked_at = datetime.now(UTC)
        client: Any | None = None
        request_count = 0
        error: GoogleWorkspaceError | None = None
        try:
            client = self._build_client(actor, context, capability)
            request_count = 1
            self._execute_probe(client, context, capability)
        except GoogleWorkspaceError as exc:
            error = exc
        except Exception as exc:
            error = map_google_api_error(exc)
        finally:
            if client is not None:
                close = getattr(client, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        logger.warning(
                            "Closing diagnostic Google client failed connector_id=%s capability=%s",
                            context.connector_id,
                            capability.id,
                        )

        evidence = self._finish(
            context=context,
            capability=capability,
            checked_at=checked_at,
            request_count=request_count,
            error=error,
        )
        record_audit_event(
            db=self.db,
            actor=actor,
            action="workspace_tenant.capability_verified",
            object_type="connector_config",
            object_id=context.connector_id,
            customer_id=context.customer_id,
            outcome="success" if error is None else "failed",
            reason=error.code.value if error else None,
            metadata={
                "capability_id": capability.id,
                "config_revision": context.config_revision,
                "probe_contract_version": capability.probe_contract_version,
                "request_count": request_count,
            },
        )
        return DiagnosticOutcome(evidence=evidence, persisted=True)

    def _claim(
        self,
        *,
        actor: User,
        tenant_id: UUID,
        capability: WorkspaceCapability,
        expected_config_revision: int,
    ) -> DiagnosticContext:
        connector = self.db.scalar(_connector_claim_statement(tenant_id))
        if connector is None:
            raise DiagnosticError("workspace_tenant_not_found", "Workspace tenant not found.", 404)
        organization = connector.organization
        customer = organization.customer
        if customer is None or not user_can_operate_customer_connector(actor, customer.id):
            raise DiagnosticError("workspace_tenant_not_found", "Workspace tenant not found.", 404)
        if customer.status != "active":
            raise DiagnosticError(
                "customer_inactive", "Diagnostics are unavailable for an inactive customer.", 409
            )
        if connector.lifecycle_state != "active":
            raise DiagnosticError(
                "tenant_lifecycle_blocked",
                "Diagnostics require an active Workspace tenant connection.",
                409,
            )
        if (
            connector.identity_verification_status != "verified"
            or not connector.google_customer_id
        ):
            raise DiagnosticError(
                "tenant_identity_unverified",
                "Verify the immutable Google customer identity before running diagnostics.",
                409,
            )
        if not connector.admin_subject_email:
            raise DiagnosticError(
                "invalid_admin_subject",
                "Configure a delegated administrator before running diagnostics.",
                409,
            )
        if connector.connection_config_revision != expected_config_revision:
            raise DiagnosticError(
                "stale_connector_revision",
                "The connector configuration changed. Refresh before running diagnostics.",
                409,
            )

        evidence = self.db.scalar(
            select(GoogleWorkspaceCapabilityEvidence)
            .where(
                GoogleWorkspaceCapabilityEvidence.connector_config_id == connector.id,
                GoogleWorkspaceCapabilityEvidence.capability_key == capability.id,
            )
            .with_for_update()
        )
        now = datetime.now(UTC)
        if evidence is None:
            evidence = GoogleWorkspaceCapabilityEvidence(
                connector_config_id=connector.id,
                capability_key=capability.id,
                config_revision=connector.connection_config_revision,
            )
        elif evidence.active_run_id and evidence.verification_started_at:
            started_at = evidence.verification_started_at
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=UTC)
            if started_at > now - RUN_LEASE:
                raise DiagnosticError(
                    "diagnostic_already_running",
                    "This capability diagnostic is already running.",
                    409,
                )

        run_id = uuid4()
        evidence.config_revision = connector.connection_config_revision
        evidence.probe_contract_version = capability.probe_contract_version
        evidence.api_method = capability.verification_api_method
        evidence.required_scope = capability.read_scopes[0]
        evidence.verification_started_at = now
        evidence.active_run_id = run_id
        self.db.add(evidence)
        self.db.commit()
        return DiagnosticContext(
            connector_id=connector.id,
            organization_id=organization.id,
            customer_id=customer.id,
            google_customer_id=connector.google_customer_id,
            admin_subject_email=connector.admin_subject_email,
            config_revision=connector.connection_config_revision,
            run_id=run_id,
        )

    def _build_client(
        self,
        actor: User,
        context: DiagnosticContext,
        capability: WorkspaceCapability,
    ) -> Any:
        kwargs = {
            "actor": actor,
            "organization_id": context.organization_id,
            "scopes": list(capability.read_scopes),
        }
        if capability.probe_kind == "delegated_admin_get":
            return self.client_factory.for_directory_users(**kwargs)
        if capability.probe_kind == "groups_list":
            return self.client_factory.for_directory_groups(**kwargs)
        if capability.probe_kind == "root_orgunit_get":
            return self.client_factory.for_directory_orgunits(**kwargs)
        if capability.probe_kind == "domains_list":
            return self.client_factory.for_directory_domains(**kwargs)
        if capability.probe_kind == "roles_list":
            return self.client_factory.for_directory_role_management(**kwargs)
        raise DiagnosticError(
            "diagnostic_verification_unsupported", capability.verification_limitations, 422
        )

    @staticmethod
    def _execute_probe(
        client: Any,
        context: DiagnosticContext,
        capability: WorkspaceCapability,
    ) -> int:
        if capability.probe_kind == "delegated_admin_get":
            response = (
                client.users()
                .get(
                    userKey=context.admin_subject_email,
                    projection="basic",
                    viewType="admin_view",
                    fields="id,primaryEmail,customerId",
                )
                .execute(num_retries=0)
            )
            if not isinstance(response, dict):
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
            primary_email = response.get("primaryEmail")
            if (
                not isinstance(primary_email, str)
                or primary_email.casefold() != context.admin_subject_email.casefold()
            ):
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_SUBJECT_MISMATCH)
            if response.get("customerId") != context.google_customer_id:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
            return 1
        if capability.probe_kind == "groups_list":
            response = (
                client.groups()
                .list(
                    customer=context.google_customer_id,
                    maxResults=1,
                    fields="groups(id),nextPageToken",
                )
                .execute(num_retries=0)
            )
        elif capability.probe_kind == "root_orgunit_get":
            response = (
                client.orgunits()
                .get(
                    customerId=context.google_customer_id,
                    orgUnitPath="/",
                    fields="orgUnitId,orgUnitPath,parentOrgUnitId,parentOrgUnitPath",
                )
                .execute(num_retries=0)
            )
            if not isinstance(response, dict) or response.get("orgUnitPath") != "/":
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
            return 1
        elif capability.probe_kind == "domains_list":
            response = (
                client.domains()
                .list(
                    customer=context.google_customer_id,
                    fields="domains(domainName,isPrimary)",
                )
                .execute(num_retries=0)
            )
        elif capability.probe_kind == "roles_list":
            response = (
                client.roles()
                .list(
                    customer=context.google_customer_id,
                    maxResults=1,
                    fields="items(roleId),nextPageToken",
                )
                .execute(num_retries=0)
            )
        else:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        if not isinstance(response, dict):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        return 1

    def _finish(
        self,
        *,
        context: DiagnosticContext,
        capability: WorkspaceCapability,
        checked_at: datetime,
        request_count: int,
        error: GoogleWorkspaceError | None,
    ) -> GoogleWorkspaceCapabilityEvidence:
        connector = self.db.scalar(
            select(ConnectorConfig)
            .where(ConnectorConfig.id == context.connector_id)
            .with_for_update()
        )
        evidence = self.db.scalar(
            select(GoogleWorkspaceCapabilityEvidence)
            .where(
                GoogleWorkspaceCapabilityEvidence.connector_config_id == context.connector_id,
                GoogleWorkspaceCapabilityEvidence.capability_key == capability.id,
            )
            .with_for_update()
        )
        if connector is None or evidence is None or evidence.active_run_id != context.run_id:
            self.db.rollback()
            raise DiagnosticError(
                "diagnostic_result_superseded",
                "A newer diagnostic replaced this result. Refresh the tenant.",
                409,
            )
        if connector.connection_config_revision != context.config_revision:
            evidence.active_run_id = None
            evidence.verification_started_at = None
            self.db.add(evidence)
            self.db.commit()
            raise DiagnosticError(
                "stale_connector_revision",
                "The connector changed while the diagnostic was running; the result was discarded.",
                409,
            )

        evidence.checked_at = checked_at
        evidence.expires_at = None
        evidence.request_count = request_count
        evidence.active_run_id = None
        evidence.verification_started_at = None
        if error is None:
            evidence.status = "verified"
            evidence.last_successful_at = checked_at
            evidence.error_code = None
            evidence.error_category = None
            evidence.google_reason = None
            evidence.result_message = capability.verification_evidence
        else:
            error_code = error.code.value
            if (
                error.code == GoogleWorkspaceErrorCode.GOOGLE_SUBJECT_NOT_FOUND
                and capability.probe_kind != "delegated_admin_get"
            ):
                error_code = "google_not_found"
            evidence.status = "failed"
            evidence.last_failed_at = checked_at
            evidence.error_code = error_code
            evidence.error_category = categorize_error(error.code)
            evidence.google_reason = error.google_reason
            evidence.result_message = str(error)

        self.db.add_all([connector, evidence])
        self.db.flush()
        current_evidence = list(
            self.db.scalars(
                select(GoogleWorkspaceCapabilityEvidence).where(
                    GoogleWorkspaceCapabilityEvidence.connector_config_id == connector.id,
                    GoogleWorkspaceCapabilityEvidence.config_revision
                    == connector.connection_config_revision,
                )
            )
        )
        failed_capabilities = {
            item.capability_key for item in current_evidence if item.status == "failed"
        }
        users_verified = any(
            item.capability_key == "directory.users.read" and item.status == "verified"
            for item in current_evidence
        )
        if "directory.users.read" in failed_capabilities:
            connector.connection_health = "failed"
        elif failed_capabilities:
            connector.connection_health = "degraded"
        elif users_verified:
            connector.connection_health = "healthy"
        if error is not None:
            connector.last_failed_verification_at = checked_at
        else:
            connector.last_successful_verification_at = checked_at
        self.db.commit()
        self.db.refresh(evidence)
        return evidence
