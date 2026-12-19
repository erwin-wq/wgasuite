from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

UserUndeleteReason = Literal[
    "deleted_in_error", "offboarding_reversed", "security_review_cleared", "business_request"
]
ORGUNIT_ID_PATTERN = r"^[A-Za-z0-9:_-]+$"
FormerAdministrator = Literal["none", "super_admin", "delegated_admin", "unknown"]


class UserUndeleteReauthenticateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_google_id: str = Field(min_length=1, max_length=255)
    primary_email: str = Field(min_length=3, max_length=254)
    password: SecretStr


class UserUndeleteReauthenticateRead(BaseModel):
    reauthentication_token: str
    expires_at: datetime


class UserUndeletePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_google_id: str = Field(min_length=1, max_length=255)
    primary_email: str = Field(min_length=3, max_length=254)
    org_unit_id: str = Field(min_length=1, max_length=256, pattern=ORGUNIT_ID_PATTERN)
    reason: UserUndeleteReason
    restore_limits_acknowledged: bool
    reauthentication_token: str = Field(min_length=32, max_length=512)


class UserUndeletePreviewRead(BaseModel):
    operation: Literal["user_undelete"] = "user_undelete"
    target_google_id: str
    primary_email: str
    full_name: str | None
    previous_org_unit_path: str | None
    deletion_time: datetime
    restore_window_ends_at: datetime
    org_unit_id: str
    org_unit_path: str
    reason: UserUndeleteReason
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    former_administrator: FormerAdministrator
    restore_warnings: list[str]
    replaced_completed_delete: bool = False


class UserUndeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    typed_confirmation: str = Field(min_length=1, max_length=300)
    reason: UserUndeleteReason
    org_unit_id: str = Field(min_length=1, max_length=256, pattern=ORGUNIT_ID_PATTERN)
    restore_limits_acknowledged: bool


class UserUndeleteRead(BaseModel):
    operation: Literal["user_undelete"] = "user_undelete"
    target_google_id: str
    primary_email: str
    org_unit_path: str
    outcome: Literal["restore_accepted"]
    message: str
    former_administrator: FormerAdministrator


class UserUndeleteReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    reason: UserUndeleteReason
    org_unit_id: str = Field(min_length=1, max_length=256, pattern=ORGUNIT_ID_PATTERN)
    restore_limits_acknowledged: bool


class UserUndeleteReconciliationRead(BaseModel):
    operation: Literal["user_undelete"] = "user_undelete"
    status: Literal["observed_active_unattributed", "observed_not_restored", "unknown"]
    target_google_id: str
    observed_state: Literal["active", "deleted", "not_found"] | None
    observed_org_unit_path: str | None
    attempts: int
    correlation_id: str
    message: str
