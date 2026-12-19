from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.google_workspace_user import EMAIL_PATTERN

GroupAliasOperationValue = Literal["group_alias_add", "group_alias_remove"]


def _normalize_address(value: object) -> object:
    return value.strip().casefold() if isinstance(value, str) else value


class GroupAliasInventoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_google_id: str = Field(min_length=1, max_length=255)


class GroupAliasInventoryRead(BaseModel):
    group_google_id: str
    primary_email: str
    name: str
    editable_aliases: list[str]
    non_editable_aliases: list[str]
    eligible_domains: list[str]
    alias_limit: int
    inventory_status: Literal["available"]


class GroupAliasPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_google_id: str = Field(min_length=1, max_length=255)
    alias: str = Field(min_length=3, max_length=254, pattern=EMAIL_PATTERN)

    @field_validator("alias", mode="before")
    @classmethod
    def normalize_alias(cls, value: object) -> object:
        return _normalize_address(value)


class GroupAliasPreviewRead(BaseModel):
    operation: GroupAliasOperationValue
    group_google_id: str
    primary_email: str
    alias: str
    editable_alias_count: int
    alias_limit: int
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str


class GroupAliasMutationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    alias: str = Field(min_length=3, max_length=254, pattern=EMAIL_PATTERN)
    typed_confirmation: str = Field(min_length=3, max_length=254)

    @field_validator("alias", "typed_confirmation", mode="before")
    @classmethod
    def normalize_alias(cls, value: object) -> object:
        return _normalize_address(value)


class GroupAliasMutationRead(BaseModel):
    operation: GroupAliasOperationValue
    group_google_id: str
    primary_email: str
    alias: str
    outcome: Literal["added", "removed"]
    message: str


class GroupAliasReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    alias: str = Field(min_length=3, max_length=254, pattern=EMAIL_PATTERN)

    @field_validator("alias", mode="before")
    @classmethod
    def normalize_alias(cls, value: object) -> object:
        return _normalize_address(value)


class GroupAliasUnknownResolutionRequest(BaseModel):
    """Close an unresolved outcome by correlation id; no confirmation token is required."""

    model_config = ConfigDict(extra="forbid")
    correlation_id: UUID
    typed_acknowledgement: Literal["RESOLVE UNKNOWN"]


class GroupAliasReconciliationRead(BaseModel):
    operation: GroupAliasOperationValue
    status: Literal["observed_unattributed", "observed_not_applied", "unknown"]
    group_google_id: str
    alias: str
    alias_present: bool | None
    attempts: int
    correlation_id: str
    message: str
