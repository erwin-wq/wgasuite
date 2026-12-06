from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class OnboardingCapabilityRead(BaseModel):
    id: str
    module_name: str
    required_apis: list[str]
    read_scopes: list[str]
    write_scopes: list[str]
    required_for_activation: bool
    verification_supported: bool
    verification_method: str | None
    verification_api_method: str | None
    probe_contract_version: str | None
    required_admin_privileges: list[str]
    verification_evidence: str
    verification_limitations: str
    max_google_requests: int
    documentation_url: str


class WorkspaceOnboardingManifestRead(BaseModel):
    capabilities: list[OnboardingCapabilityRead]
    required_read_scopes: list[str]
    optional_write_scopes: list[str]
    google_cloud_console_url: str
    domain_wide_delegation_url: str
    documentation_url: str


class WorkspaceOnboardingDraftCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    setup_path: Literal["quick", "guided"] = "quick"
    customer_id: uuid.UUID | None = None
    customer_name: str | None = Field(default=None, max_length=255)
    customer_slug: str | None = Field(default=None, max_length=120)
    organization_id: uuid.UUID | None = None
    organization_name: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def validate_targets(self) -> "WorkspaceOnboardingDraftCreate":
        if self.customer_id is None and not (self.customer_name and self.customer_slug):
            raise ValueError("Select an existing customer or provide a new customer name and slug.")
        if self.customer_id is not None and (self.customer_name or self.customer_slug):
            raise ValueError("Do not combine an existing customer with new customer fields.")
        if self.organization_id is None and not self.organization_name:
            raise ValueError("Select an existing organization or provide a new organization name.")
        return self


class WorkspaceOnboardingDraftUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    revision: int = Field(..., ge=1)
    setup_path: Literal["quick", "guided"] | None = None
    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    primary_domain: str | None = Field(default=None, min_length=3, max_length=255)
    admin_subject_email: str | None = Field(default=None, min_length=3, max_length=255)
    dwd_acknowledged: bool | None = None
    optional_scope_ids: list[str] | None = None


class WorkspaceOnboardingExternalCredentialRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    revision: int = Field(..., ge=1)
    credential_ref: str = Field(..., min_length=1, max_length=128)


class WorkspaceOnboardingRevisionRequest(BaseModel):
    revision: int = Field(..., ge=1)
    identity_reservation_revision: int | None = Field(default=None, ge=1)
    reregistration_confirmation: str | None = Field(default=None, max_length=320)


class WorkspaceOnboardingDraftRead(BaseModel):
    id: uuid.UUID
    status: Literal["draft", "cancelled", "activated"]
    setup_path: Literal["quick", "guided"]
    revision: int
    customer_id: uuid.UUID | None
    customer_name: str | None
    organization_id: uuid.UUID | None
    organization_name: str | None
    display_name: str
    primary_domain: str | None
    admin_subject_email: str | None
    credential_provider: str | None
    credentials_configured: bool
    service_account_email: str | None
    service_account_client_id: str | None
    dwd_acknowledged: bool
    optional_scope_ids: list[str]
    verification_status: Literal["not_verified", "verified", "stale"]
    verified_google_customer_id: str | None
    reregistration_required: bool = False
    identity_reservation_revision: int | None = None
    verified_at: datetime | None
    expires_at: datetime | None
    activated_connector_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class WorkspaceOnboardingVerificationRead(BaseModel):
    draft: WorkspaceOnboardingDraftRead
    message: str
    verified_capability_ids: list[str]


class WorkspaceOnboardingActivationRead(BaseModel):
    draft: WorkspaceOnboardingDraftRead
    connector_id: uuid.UUID
    organization_id: uuid.UUID
    customer_id: uuid.UUID
    lifecycle_state: Literal["active"] = "active"
    connection_health: Literal["healthy"] = "healthy"
