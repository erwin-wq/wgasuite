from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

PasswordOperation = Literal["password_reset", "password_change_required"]
PasswordReason = Literal[
    "user_requested",
    "suspected_compromise",
    "account_recovery",
    "security_policy",
]


class UserPasswordReauthenticateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_google_id: str = Field(min_length=1, max_length=255)
    operation: PasswordOperation
    password: SecretStr


class UserPasswordReauthenticateRead(BaseModel):
    reauthentication_token: str
    expires_at: datetime


class UserPasswordPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_google_id: str = Field(min_length=1, max_length=255)
    operation: PasswordOperation
    reason: PasswordReason
    change_password_at_next_login: bool
    reauthentication_token: str = Field(min_length=32, max_length=512)


class UserPasswordPreviewRead(BaseModel):
    operation: PasswordOperation
    target_google_id: str
    primary_email: str
    current_change_password_at_next_login: bool
    proposed_change_password_at_next_login: bool
    reason: PasswordReason
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    external_sso_limitation: str


class UserPasswordResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    typed_confirmation: str = Field(min_length=1, max_length=300)
    reason: PasswordReason
    change_password_at_next_login: bool
    new_password: SecretStr


class UserPasswordSettingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    typed_confirmation: str = Field(min_length=1, max_length=300)
    reason: PasswordReason
    change_password_at_next_login: bool


class UserPasswordMutationRead(BaseModel):
    operation: PasswordOperation
    target_google_id: str
    primary_email: str
    change_password_at_next_login: bool
    outcome: Literal["updated"]
    message: str


class UserPasswordReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    reason: PasswordReason
    change_password_at_next_login: bool


class UserPasswordReconciliationRead(BaseModel):
    operation: PasswordOperation
    status: Literal["observed_unattributed", "unknown"]
    target_google_id: str
    observed_change_password_at_next_login: bool | None
    attempts: int
    correlation_id: str
    message: str


class UserPasswordUnknownResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    typed_acknowledgement: Literal["ACKNOWLEDGE UNKNOWN"]


class UserPasswordUnknownResolutionRead(BaseModel):
    operation: Literal["password_reset"]
    status: Literal["acknowledged_unknown"]
    target_google_id: str
    message: str
