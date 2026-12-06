from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class BackupReadinessEvidence(BaseModel):
    backup_set_id: str = Field(min_length=8, max_length=255)
    attestation_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    verified_at: datetime
    database_recovery_verified: bool
    credential_recovery_verified: bool


class WorkspaceTenantRemovalPlanRequest(BaseModel):
    variant: Literal["connector_only", "connector_and_organization"]
    backup_readiness: BackupReadinessEvidence


class WorkspaceTenantRemovalPlanRead(BaseModel):
    plan_id: UUID
    manifest_digest: str
    variant: Literal["connector_only", "connector_and_organization"]
    status: str
    target: dict[str, Any]
    remove: dict[str, int]
    retain: dict[str, int]
    historical_ownership_changes: dict[str, int]
    credential_cleanup: dict[str, Any]
    identity_reservation: dict[str, Any]
    blockers: list[dict[str, str]]
    required_approvals: int
    approval_count: int = 0
    created_at: datetime
    expires_at: datetime


class WorkspaceTenantReauthenticateRequest(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


class WorkspaceTenantReauthenticateRead(BaseModel):
    reauthentication_token: str
    expires_at: datetime


class WorkspaceTenantRemovalApprovalRequest(BaseModel):
    manifest_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    reauthentication_token: str = Field(min_length=32, max_length=512)
    typed_confirmation: str = Field(min_length=1, max_length=300)


class WorkspaceTenantRemovalApprovalRead(BaseModel):
    plan_id: UUID
    manifest_digest: str
    approval_count: int
    required_approvals: int
    ready_to_execute: bool
    expires_at: datetime


class WorkspaceTenantRemovalExecuteRequest(BaseModel):
    manifest_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    idempotency_key: UUID
    password: str = Field(min_length=1, max_length=1024)
    typed_confirmation: str = Field(min_length=1, max_length=300)


class WorkspaceTenantRemovalReceiptRead(BaseModel):
    receipt_id: UUID
    manifest_digest: str
    variant: str
    customer_id: UUID
    original_organization_id: UUID
    original_connector_config_id: UUID
    outcome: str
    cleanup_status: str
    removed_counts: dict[str, int]
    retained_counts: dict[str, int]
    external_revocation_performed: bool
    completed_at: datetime | None
    idempotent_replay: bool = False

    @field_validator("removed_counts", "retained_counts")
    @classmethod
    def integer_counts(cls, value: dict[str, int]) -> dict[str, int]:
        return {key: int(count) for key, count in value.items()}
