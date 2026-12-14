from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.google_workspace_user import EMAIL_PATTERN


class UserAliasInventoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_google_id: str = Field(min_length=1, max_length=255)


class UserAliasInventoryRead(BaseModel):
    target_google_id: str
    primary_email: str
    editable_aliases: list[str]
    non_editable_aliases: list[str]
    eligible_domains: list[str]
    alias_limit: int
    inventory_status: Literal["available"]


class UserAliasPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_google_id: str = Field(min_length=1, max_length=255)
    alias: str = Field(min_length=3, max_length=254, pattern=EMAIL_PATTERN)

    @field_validator("alias", mode="before")
    @classmethod
    def normalize_alias(cls, value: object) -> object:
        return value.strip().casefold() if isinstance(value, str) else value


class UserAliasPreviewRead(BaseModel):
    operation: Literal["user_alias_add", "user_alias_remove"]
    target_google_id: str
    primary_email: str
    alias: str
    editable_alias_count: int
    alias_limit: int
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str


class UserAliasMutationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    alias: str = Field(min_length=3, max_length=254, pattern=EMAIL_PATTERN)
    typed_confirmation: str = Field(min_length=3, max_length=254)

    @field_validator("alias", "typed_confirmation", mode="before")
    @classmethod
    def normalize_alias(cls, value: object) -> object:
        return value.strip().casefold() if isinstance(value, str) else value


class UserAliasMutationRead(BaseModel):
    operation: Literal["user_alias_add", "user_alias_remove"]
    target_google_id: str
    primary_email: str
    alias: str
    outcome: Literal["added", "removed"]
    message: str


class UserAliasReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    alias: str = Field(min_length=3, max_length=254, pattern=EMAIL_PATTERN)

    @field_validator("alias", mode="before")
    @classmethod
    def normalize_alias(cls, value: object) -> object:
        return value.strip().casefold() if isinstance(value, str) else value


class UserAliasReconciliationRead(BaseModel):
    operation: Literal["user_alias_add", "user_alias_remove"]
    status: Literal["observed_unattributed", "unknown"]
    target_google_id: str
    alias: str
    alias_present: bool | None
    attempts: int
    correlation_id: str
    message: str
