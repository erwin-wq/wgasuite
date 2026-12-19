from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

UserDeleteReason = Literal[
    "offboarding", "duplicate_account", "security_incident", "test_account_cleanup"
]


class UserDeleteReauthenticateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_google_id: str = Field(min_length=1, max_length=255)
    password: SecretStr


class UserDeleteReauthenticateRead(BaseModel):
    reauthentication_token: str
    expires_at: datetime


class UserDeletePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_google_id: str = Field(min_length=1, max_length=255)
    reason: UserDeleteReason
    data_impact_acknowledged: bool
    reauthentication_token: str = Field(min_length=32, max_length=512)


class UserDeletePreviewRead(BaseModel):
    operation: Literal["user_delete"] = "user_delete"
    target_google_id: str
    primary_email: str
    full_name: str | None
    org_unit_path: str | None
    suspended: bool
    alias_count: int
    last_login_time: datetime | None
    reason: UserDeleteReason
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    impact_warnings: list[str]


class UserDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    typed_confirmation: str = Field(min_length=1, max_length=300)
    reason: UserDeleteReason
    data_impact_acknowledged: bool


class UserDeleteRead(BaseModel):
    operation: Literal["user_delete"] = "user_delete"
    target_google_id: str
    primary_email: str
    outcome: Literal["deleted"]
    message: str


class UserDeleteReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    reason: UserDeleteReason
    data_impact_acknowledged: bool


class UserDeleteReconciliationRead(BaseModel):
    operation: Literal["user_delete"] = "user_delete"
    status: Literal["observed_deleted_unattributed", "observed_not_deleted", "unknown"]
    target_google_id: str
    observed_state: Literal["deleted", "active", "not_found"] | None
    attempts: int
    correlation_id: str
    message: str
