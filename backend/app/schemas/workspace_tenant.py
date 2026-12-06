from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.connector_config import (
    ConnectionHealth,
    IdentityVerificationStatus,
    TenantLifecycleState,
)


class WorkspaceTenantCapabilityEvidenceRead(BaseModel):
    capability_key: str
    status: Literal["unknown", "verified", "failed", "stale", "unsupported"] | str
    checked_at: datetime | None
    expires_at: datetime | None
    current_revision: bool
    last_successful_at: datetime | None = None
    last_failed_at: datetime | None = None
    error_code: str | None = None
    error_category: str | None = None
    result_message: str | None = None
    probe_contract_version: str | None = None
    api_method: str | None = None
    required_scope: str | None = None
    request_count: int = 0
    in_progress: bool = False
    remediation_steps: list[str] = Field(default_factory=list)


class WorkspaceTenantCapabilityVerifyRequest(BaseModel):
    expected_config_revision: int = Field(..., ge=1)


class WorkspaceTenantTransitionRequest(BaseModel):
    expected_config_revision: int = Field(..., ge=1)
    expected_lifecycle_revision: int = Field(..., ge=1)
    idempotency_key: UUID
    reason: str | None = Field(default=None, max_length=500)


class WorkspaceTenantDisconnectRequest(WorkspaceTenantTransitionRequest):
    confirmation: Literal["DISCONNECT"]


class WorkspaceTenantLifecycleOperationRead(BaseModel):
    operation_id: UUID
    operation: Literal["disable", "resume", "disconnect", "reconnect"]
    lifecycle_state: TenantLifecycleState
    connection_config_revision: int
    lifecycle_revision: int
    cleanup_status: Literal["not_required", "pending", "completed", "failed"]
    google_requests: int
    idempotent_replay: bool = False


class WorkspaceTenantRead(BaseModel):
    id: UUID
    display_name: str
    customer_id: UUID
    customer_name: str
    customer_status: str
    organization_id: UUID
    organization_name: str
    lifecycle_state: TenantLifecycleState
    connection_health: ConnectionHealth
    identity_verification_status: IdentityVerificationStatus
    configured_domain: str | None
    verified_primary_domain: str | None = None
    google_customer_id: str | None
    service_account_client_id: str | None = None
    delegated_administrator_configured: bool
    credential_ownership: Literal["managed", "external", "unconfigured"]
    last_successful_verification_at: datetime | None
    last_failed_verification_at: datetime | None
    last_error_code: str | None
    connection_config_revision: int
    lifecycle_revision: int
    cleanup_status: Literal["not_required", "pending", "completed", "failed"]
    open_candidate_count: int
    pending_activity: list[str]
    capabilities: list[WorkspaceTenantCapabilityEvidenceRead]
    available_actions: list[
        Literal[
            "view_connection",
            "test_connection",
            "run_diagnostics",
            "replace_connection",
            "disable",
            "resume",
            "disconnect",
            "reconnect",
            "retry_cleanup",
            "permanent_remove",
        ]
    ]
