import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ConnectorType = Literal["google_workspace"]
ConnectorAuthMethod = Literal[
    "service_account_domain_wide_delegation",
    "oauth_admin_consent",
    "manual_import",
]
ConnectorStatus = Literal[
    "not_configured",
    "configured",
    "connected",
    "connection_failed",
]
CredentialProviderInputName = Literal["file"]
CredentialProviderName = Literal["file", "managed_file"]
TenantLifecycleState = Literal["draft", "active", "disabled", "disconnected"]
ConnectionHealth = Literal["unknown", "untested", "healthy", "degraded", "failed", "stale"]
IdentityVerificationStatus = Literal["legacy_unverified", "verified"]


class ConnectorConfigCreate(BaseModel):
    display_name: str = Field(default="Google Workspace", min_length=1, max_length=255)
    primary_domain: str | None = Field(default=None, max_length=255)
    admin_subject_email: str | None = Field(default=None, max_length=255)
    auth_method: ConnectorAuthMethod = "service_account_domain_wide_delegation"
    credential_provider: CredentialProviderInputName = "file"
    credential_ref: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )
    notes: str | None = None


class ConnectorConfigUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    primary_domain: str | None = Field(default=None, max_length=255)
    admin_subject_email: str | None = Field(default=None, max_length=255)
    auth_method: ConnectorAuthMethod | None = None
    credential_provider: CredentialProviderInputName = "file"
    credential_ref: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )
    notes: str | None = None


class ConnectorConfigRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    connector_type: ConnectorType
    auth_method: ConnectorAuthMethod
    status: ConnectorStatus
    lifecycle_state: TenantLifecycleState
    connection_health: ConnectionHealth
    identity_verification_status: IdentityVerificationStatus
    google_customer_id: str | None
    identity_verified_at: datetime | None
    last_successful_verification_at: datetime | None
    last_failed_verification_at: datetime | None
    display_name: str
    primary_domain: str | None
    admin_subject_email: str | None
    credential_provider: CredentialProviderName
    credentials_configured: bool
    service_account_email: str | None
    service_account_client_id: str | None
    notes: str | None
    created_at: datetime
    updated_at: datetime
    last_tested_at: datetime | None
    last_error_code: str | None
    last_error: str | None


class ConnectorConfigTestRead(BaseModel):
    status: Literal["connected", "connection_failed"]
    tested_at: datetime
    message: str
    error_code: str | None = None
    error_category: Literal["configuration", "google", "network", "unexpected"] | None = None
    retryable: bool = False
    persisted: bool = True


class ExternalCredentialReference(BaseModel):
    credential_ref: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )


class ConnectorCredentialRead(BaseModel):
    credential_provider: CredentialProviderName
    credentials_configured: bool
    service_account_email: str
    service_account_client_id: str
