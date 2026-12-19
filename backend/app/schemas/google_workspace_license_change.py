from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr

LicenseOperation = Literal["license_assign", "license_reassign", "license_remove"]
IDENTIFIER = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$"


class LicenseChangeIntentFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: LicenseOperation
    product_id: str = Field(min_length=1, max_length=100, pattern=IDENTIFIER)
    sku_id: str = Field(min_length=1, max_length=100, pattern=IDENTIFIER)
    new_sku_id: str | None = Field(default=None, min_length=1, max_length=100, pattern=IDENTIFIER)


class LicenseWritableSkuRead(BaseModel):
    sku_id: str
    sku_name: str


class LicenseWritableProductRead(BaseModel):
    product_id: str
    product_name: str
    skus: list[LicenseWritableSkuRead]


class LicenseWritableCatalogueRead(BaseModel):
    products: list[LicenseWritableProductRead]


class LicenseChangeReauthenticateRequest(LicenseChangeIntentFields):
    target_google_id: str = Field(min_length=1, max_length=30, pattern=r"^[0-9]+$")
    password: SecretStr


class LicenseChangeReauthenticateRead(BaseModel):
    reauthentication_token: str
    expires_at: datetime


class LicenseChangePreviewRequest(LicenseChangeIntentFields):
    target_google_id: str = Field(min_length=1, max_length=30, pattern=r"^[0-9]+$")
    impact_acknowledged: bool
    reauthentication_token: str | None = Field(default=None, min_length=32, max_length=512)


class LicenseChangePreviewRead(BaseModel):
    operation: LicenseOperation
    target_google_id: str
    primary_email: str
    full_name: str | None
    product_id: str
    product_name: str
    sku_id: str
    sku_name: str
    new_sku_id: str | None
    new_sku_name: str | None
    current_sku_ids: list[str]
    requires_reauthentication: bool
    typed_confirmation: str | None
    confirmation_token: str
    expires_at: datetime
    effect: str
    impact_warnings: list[str]


class LicenseChangeExecuteRequest(LicenseChangeIntentFields):
    confirmation_token: str = Field(min_length=32, max_length=512)
    typed_confirmation: str | None = Field(default=None, min_length=1, max_length=300)
    impact_acknowledged: bool


class LicenseChangeRead(BaseModel):
    operation: LicenseOperation
    target_google_id: str
    primary_email: str
    product_id: str
    sku_id: str
    new_sku_id: str | None
    outcome: Literal["assigned", "reassigned", "removed"]
    message: str


class LicenseChangeReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_token: str = Field(min_length=32, max_length=512)


class LicenseChangeResolveUnknownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    correlation_id: UUID
    typed_acknowledgement: str = Field(min_length=1, max_length=40)


class LicenseChangeReconciliationRead(BaseModel):
    operation: LicenseOperation
    status: Literal["observed_applied_unattributed", "observed_not_applied", "unknown"]
    target_google_id: str
    product_id: str
    sku_id: str
    new_sku_id: str | None
    attempts: int
    correlation_id: str
    previous_status: Literal["unknown", "executing"]
    resolved_by_original_actor: bool
    message: str
