from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator

from app.schemas.google_workspace_user import EMAIL_PATTERN


class GoogleWorkspaceUserCreationPreviewRequest(BaseModel):
    given_name: str = Field(min_length=1, max_length=60)
    family_name: str = Field(min_length=1, max_length=60)
    primary_email: str = Field(min_length=3, max_length=254, pattern=EMAIL_PATTERN)
    domain_name: str = Field(min_length=1, max_length=253)
    org_unit_id: str = Field(min_length=1, max_length=256)
    change_password_at_next_login: Literal[True] = True

    @field_validator(
        "given_name", "family_name", "primary_email", "domain_name", "org_unit_id", mode="before"
    )
    @classmethod
    def normalize_strings(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        normalized = value.strip()
        return normalized.casefold() if "@" in normalized else normalized


class GoogleWorkspaceUserCreationPreviewRead(BaseModel):
    primary_email: str
    given_name: str
    family_name: str
    domain_name: str
    org_unit_id: str
    org_unit_path: str
    change_password_at_next_login: bool
    domain_verified: bool
    collision_check: Literal["no_directory_user_found"]
    confirmation_token: str
    expires_at: datetime
    effect: str


class GoogleWorkspaceUserCreationRequest(BaseModel):
    confirmation_token: str = Field(min_length=32, max_length=512)
    initial_password: SecretStr


class GoogleWorkspaceUserCreationRead(BaseModel):
    google_user_id: str
    primary_email: str
    full_name: str | None
    org_unit_path: str
    change_password_at_next_login: bool
    outcome: Literal["created"]
    message: str


class GoogleWorkspaceUserCreationReconciliationRead(BaseModel):
    status: Literal["observed_unattributed", "not_observed", "unknown"]
    primary_email: str
    observed_google_user_id: str | None
    attempts: int
    correlation_id: str
    message: str
