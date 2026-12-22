"""DIR-001.5 guarded user-security write schemas.

Only identifiers and metadata: a connected app's client ID, display name and scopes, or an app
password's code ID, name and creation time. No token value, app password value or backup code
exists in these models.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr

SecurityOperation = Literal["oauth_app_revoke", "app_password_delete"]


class UserSecurityWriteTargetFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: str = Field(min_length=1, max_length=30, pattern=r"^[0-9]+$")
    operation: SecurityOperation


class UserSecurityWriteReauthenticateRequest(UserSecurityWriteTargetFields):
    password: SecretStr


class UserSecurityWriteReauthenticateRead(BaseModel):
    reauthentication_token: str
    expires_at: datetime


class UserSecurityWritePreviewRequest(UserSecurityWriteTargetFields):
    # Client ID (connected app) or numeric code ID (app password); validated per operation.
    item_key: str = Field(min_length=1, max_length=500)
    reauthentication_token: str = Field(min_length=32, max_length=512)


class UserSecurityWritePreviewRead(BaseModel):
    operation: SecurityOperation
    user_id: str
    primary_email: str
    item_key: str
    item_label: str | None
    scopes: list[str]
    creation_time: str | None
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    impact_warnings: list[str]


class UserSecurityWriteExecuteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    typed_confirmation: str = Field(min_length=1, max_length=600)


class UserSecurityWriteRead(BaseModel):
    operation: SecurityOperation
    user_id: str
    item_key: str
    outcome: Literal["revoked", "deleted"]
    message: str


class UserSecurityWriteReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)


class UserSecurityWriteResolveUnknownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    correlation_id: UUID
    typed_acknowledgement: str = Field(min_length=1, max_length=40)


class UserSecurityWriteReconciliationRead(BaseModel):
    operation: SecurityOperation
    status: Literal["observed_absent_unattributed", "observed_present", "unknown"]
    user_id: str
    item_key: str
    attempts: int
    correlation_id: str
    previous_status: Literal["unknown", "executing"]
    resolved_by_original_actor: bool
    message: str
