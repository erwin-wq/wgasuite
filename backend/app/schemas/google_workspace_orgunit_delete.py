from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.schemas.google_workspace_orgunit import ORGUNIT_ID_PATTERN

CheckKey = Literal["users", "child_org_units", "chromeos_devices", "admin_role_assignments"]
CheckStatus = Literal["empty", "not_empty", "unverifiable"]


class OrgUnitDeleteTargetFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    org_unit_id: str = Field(min_length=1, max_length=256, pattern=ORGUNIT_ID_PATTERN)

    @field_validator("org_unit_id", mode="before")
    @classmethod
    def normalize_org_unit_id(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class OrgUnitDeleteCheckRequest(OrgUnitDeleteTargetFields):
    pass


class OrgUnitDeleteEmptinessCheckRead(BaseModel):
    key: CheckKey
    status: CheckStatus
    count: int | None
    count_complete: bool
    unverifiable_reason: str | None
    detail: str


class OrgUnitDeleteCheckRead(BaseModel):
    org_unit_id: str
    name: str
    path: str
    parent_org_unit_id: str
    parent_path: str
    checks: list[OrgUnitDeleteEmptinessCheckRead]
    deletable: bool
    blocking_code: str | None
    typed_confirmation: str
    known_limitations: list[str]


class OrgUnitDeleteReauthenticateRequest(OrgUnitDeleteTargetFields):
    password: SecretStr


class OrgUnitDeleteReauthenticateRead(BaseModel):
    reauthentication_token: str
    expires_at: datetime


class OrgUnitDeletePreviewRequest(OrgUnitDeleteTargetFields):
    reauthentication_token: str = Field(min_length=32, max_length=512)


class OrgUnitDeletePreviewRead(BaseModel):
    org_unit_id: str
    name: str
    path: str
    parent_path: str
    checks: list[OrgUnitDeleteEmptinessCheckRead]
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    impact_warnings: list[str]
    known_limitations: list[str]


class OrgUnitDeleteExecuteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)
    typed_confirmation: str = Field(min_length=1, max_length=1100)


class OrgUnitDeleteRead(BaseModel):
    org_unit_id: str
    path: str
    outcome: Literal["deleted"]
    message: str


class OrgUnitDeleteReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)


class OrgUnitDeleteResolveUnknownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    correlation_id: UUID
    typed_acknowledgement: str = Field(min_length=1, max_length=40)


class OrgUnitDeleteReconciliationRead(BaseModel):
    status: Literal["observed_deleted_unattributed", "observed_present", "unknown"]
    org_unit_id: str
    path: str
    attempts: int
    correlation_id: str
    previous_status: Literal["unknown", "executing"]
    resolved_by_original_actor: bool
    message: str
