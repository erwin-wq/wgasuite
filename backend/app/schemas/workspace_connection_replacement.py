from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class WorkspaceConnectionCandidateCreate(BaseModel):
    workflow: Literal[
        "credential_rotation", "administrator_change", "connection_repair", "reconnect"
    ]
    expected_active_revision: int = Field(ge=1)
    admin_subject_email: str | None = Field(default=None, max_length=255)
    selected_capability_ids: list[str] = Field(default_factory=list, max_length=5)


class WorkspaceConnectionCandidateUpdate(BaseModel):
    revision: int = Field(ge=1)
    admin_subject_email: str | None = Field(default=None, max_length=255)
    selected_capability_ids: list[str] | None = Field(default=None, max_length=5)


class WorkspaceConnectionCandidateRevisionRequest(BaseModel):
    revision: int = Field(ge=1)


class WorkspaceConnectionCandidateExternalCredentialRequest(BaseModel):
    revision: int = Field(ge=1)
    credential_ref: str = Field(
        min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
    )


class WorkspaceConnectionCandidateCapabilityRequest(BaseModel):
    revision: int = Field(ge=1)
    capability_id: str = Field(min_length=1, max_length=160)


class WorkspaceConnectionCandidatePromoteRequest(BaseModel):
    revision: int = Field(ge=1)
    expected_active_revision: int = Field(ge=1)
    idempotency_key: UUID


class WorkspaceConnectionCandidateEvidenceRead(BaseModel):
    capability_key: str
    status: str
    current_revision: bool
    checked_at: datetime
    error_code: str | None
    result_message: str | None
    probe_contract_version: str | None
    api_method: str | None
    required_scope: str | None
    request_count: int


class WorkspaceConnectionCandidateRead(BaseModel):
    id: UUID
    connector_config_id: UUID
    organization_id: UUID
    customer_id: UUID
    workflow: str
    status: str
    expected_active_revision: int
    revision: int
    credential_provider: str
    credential_ownership: str
    credentials_configured: bool
    service_account_email: str
    service_account_client_id: str
    admin_subject_email: str
    selected_capability_ids: list[str]
    identity_verification_status: str
    verified_at: datetime | None
    promoted_at: datetime | None
    cancelled_at: datetime | None
    promoted_active_revision: int | None
    cleanup_status: str | None = None
    evidence: list[WorkspaceConnectionCandidateEvidenceRead]
    created_at: datetime
    updated_at: datetime
