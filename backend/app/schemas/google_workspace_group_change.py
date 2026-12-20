from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr

GROUP_ID = r"^[A-Za-z0-9._-]{1,255}$"


class GroupCreateFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)


class GroupChangeDomainsRead(BaseModel):
    eligible_domains: list[str]


class GroupCreateReauthenticateRequest(GroupCreateFields):
    password: SecretStr


class GroupChangeReauthenticateRead(BaseModel):
    reauthentication_token: str
    expires_at: datetime


class GroupCreatePreviewRequest(GroupCreateFields):
    reauthentication_token: str = Field(min_length=32, max_length=512)


class GroupCreatePreviewRead(BaseModel):
    operation: Literal["group_create"]
    email: str
    name: str
    description: str | None
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    checks: list[str]


class GroupCreateExecuteRequest(GroupCreateFields):
    confirmation_token: str = Field(min_length=32, max_length=512)
    typed_confirmation: str = Field(min_length=1, max_length=300)


class GroupUpdateFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_google_id: str = Field(min_length=1, max_length=255, pattern=GROUP_ID)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    impact_acknowledged: bool


class GroupUpdatePreviewRequest(GroupUpdateFields):
    pass


class GroupUpdatePreviewRead(BaseModel):
    operation: Literal["group_update"]
    group_google_id: str
    primary_email: str
    before_name: str
    before_description: str | None
    after_name: str
    after_description: str | None
    changed_fields: list[str]
    confirmation_token: str
    expires_at: datetime
    effect: str


class GroupUpdateExecuteRequest(GroupUpdateFields):
    confirmation_token: str = Field(min_length=32, max_length=512)


class GroupChangeRead(BaseModel):
    operation: Literal["group_create", "group_update"]
    group_google_id: str
    primary_email: str
    name: str
    description: str | None
    outcome: Literal["created", "updated"]
    message: str


class GroupChangeReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)


class GroupChangeResolveUnknownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    correlation_id: UUID
    typed_acknowledgement: str = Field(min_length=1, max_length=40)


class GroupChangeReconciliationRead(BaseModel):
    operation: Literal["group_create", "group_update"]
    status: Literal[
        "observed_applied_unattributed", "observed_not_applied", "observed_conflicting", "unknown"
    ]
    group_google_id: str | None
    primary_email: str
    attempts: int
    correlation_id: str
    previous_status: Literal["unknown", "executing"]
    resolved_by_original_actor: bool
    message: str
