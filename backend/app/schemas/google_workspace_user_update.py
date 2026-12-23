from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.google_workspace_user import EMAIL_PATTERN


class GoogleWorkspaceUserProfileChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")

    given_name: str | None = Field(default=None, max_length=60)
    family_name: str | None = Field(default=None, max_length=60)
    job_title: str | None = Field(default=None, max_length=100)
    department: str | None = Field(default=None, max_length=100)
    organization_name: str | None = Field(default=None, max_length=100)
    work_location: str | None = Field(default=None, max_length=100)
    manager_email: str | None = Field(default=None, max_length=254)
    work_phones: list[str] | None = Field(default=None, max_length=10)
    work_emails: list[str] | None = Field(default=None, max_length=10)

    @field_validator(
        "given_name",
        "family_name",
        "job_title",
        "department",
        "organization_name",
        "work_location",
        "manager_email",
        mode="before",
    )
    @classmethod
    def normalize_scalar(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        value = value.strip()
        return value.casefold() if "@" in value else value

    @field_validator("work_phones", "work_emails", mode="before")
    @classmethod
    def normalize_lists(cls, value: object) -> object:
        if not isinstance(value, list):
            return value
        normalized: list[object] = []
        for item in value:
            if isinstance(item, str):
                item = item.strip()
            normalized.append(item)
        return normalized

    @model_validator(mode="after")
    def validate_changes(self) -> "GoogleWorkspaceUserProfileChanges":
        if not self.model_fields_set:
            raise ValueError("at least one profile field must be supplied")
        for field in ("given_name", "family_name"):
            if field in self.model_fields_set and not getattr(self, field):
                raise ValueError(f"{field} cannot be cleared")
        for field in ("work_phones", "work_emails"):
            values = getattr(self, field)
            if values is not None and (
                any(not value for value in values) or len(set(values)) != len(values)
            ):
                raise ValueError(f"{field} values must be nonempty and unique")
        if self.manager_email and not __import__("re").fullmatch(EMAIL_PATTERN, self.manager_email):
            raise ValueError("manager_email must be a valid email address")
        if self.work_emails is not None:
            if any(
                not __import__("re").fullmatch(EMAIL_PATTERN, value) for value in self.work_emails
            ):
                raise ValueError("work_emails must contain valid email addresses")
        return self


class GoogleWorkspaceUserProfilePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_google_id: str = Field(min_length=1, max_length=255)
    changes: GoogleWorkspaceUserProfileChanges


class GoogleWorkspaceUserFieldChangeRead(BaseModel):
    # The service returns dataclasses; without this the preview response fails validation (500).
    model_config = ConfigDict(from_attributes=True)
    field: str
    current: str | list[str] | None
    proposed: str | list[str] | None
    clearing: bool


class GoogleWorkspaceUserProfilePreviewRead(BaseModel):
    target_google_id: str
    primary_email: str
    changes: list[GoogleWorkspaceUserFieldChangeRead]
    confirmation_token: str
    expires_at: datetime
    effect: str


class GoogleWorkspaceUserProfileMutationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    changes: GoogleWorkspaceUserProfileChanges


class GoogleWorkspaceUserProfileMutationRead(BaseModel):
    target_google_id: str
    primary_email: str
    changed_fields: list[str]
    outcome: Literal["updated"]
    message: str


class GoogleWorkspaceUserRenamePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_google_id: str = Field(min_length=1, max_length=255)
    new_primary_email: str = Field(min_length=3, max_length=254, pattern=EMAIL_PATTERN)

    @field_validator("new_primary_email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> object:
        return value.strip().casefold() if isinstance(value, str) else value


class GoogleWorkspaceUserRenamePreviewRead(BaseModel):
    target_google_id: str
    current_primary_email: str
    new_primary_email: str
    destination_domain: str
    domain_verified: bool
    collision_check: Literal["no_directory_user_found"]
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str


class GoogleWorkspaceUserRenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    new_primary_email: str = Field(min_length=3, max_length=254, pattern=EMAIL_PATTERN)
    typed_confirmation: str = Field(min_length=1, max_length=254)

    @field_validator("new_primary_email", "typed_confirmation", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> object:
        return value.strip().casefold() if isinstance(value, str) else value


class GoogleWorkspaceUserRenameRead(BaseModel):
    target_google_id: str
    previous_primary_email: str
    primary_email: str
    old_address_alias_observed: bool | None
    outcome: Literal["renamed"]
    message: str


class GoogleWorkspaceUserUpdateReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    changes: GoogleWorkspaceUserProfileChanges | None = None
    new_primary_email: str | None = Field(
        default=None, min_length=3, max_length=254, pattern=EMAIL_PATTERN
    )

    @field_validator("new_primary_email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> object:
        return value.strip().casefold() if isinstance(value, str) else value


class GoogleWorkspaceUserUpdateReconciliationRead(BaseModel):
    operation: Literal["profile_update", "primary_email_rename"]
    status: Literal["verified", "observed_unattributed", "unknown"]
    target_google_id: str
    observed_primary_email: str | None
    attempts: int
    correlation_id: str
    message: str
