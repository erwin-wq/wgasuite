from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.schemas.connector_config import (
    ConnectionHealth,
    IdentityVerificationStatus,
    TenantLifecycleState,
)


class WorkspaceTenantCapabilityEvidenceRead(BaseModel):
    capability_key: str
    status: Literal["unknown", "verified", "failed", "stale"] | str
    checked_at: datetime | None
    expires_at: datetime | None
    current_revision: bool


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
    delegated_administrator_configured: bool
    credential_ownership: Literal["managed", "external", "unconfigured"]
    last_successful_verification_at: datetime | None
    last_failed_verification_at: datetime | None
    last_error_code: str | None
    capabilities: list[WorkspaceTenantCapabilityEvidenceRead]
    available_actions: list[Literal["view_connection", "test_connection"]]

