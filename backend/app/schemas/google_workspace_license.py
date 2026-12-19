from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class GoogleWorkspaceLicenseSummaryRequest(BaseModel):
    # Optional subset of WGASuite's reviewed product catalogue; empty means the whole catalogue.
    product_ids: list[str] = Field(default_factory=list, max_length=50)


class GoogleWorkspaceUserLicenseRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=30, pattern=r"^[0-9]+$")
    product_ids: list[str] = Field(default_factory=list, max_length=50)


class GoogleWorkspaceLicenseSkuRead(BaseModel):
    sku_id: str
    sku_name: str
    catalogued: bool
    assigned_count: int


class GoogleWorkspaceLicenseProductRead(BaseModel):
    product_id: str
    product_name: str
    availability: Literal["available", "not_available", "incomplete", "not_checked"]
    unavailable_reason: Literal["not_found", "forbidden"] | None
    assigned_count: int | None
    skus: list[GoogleWorkspaceLicenseSkuRead]


class GoogleWorkspaceLicenseSummaryRead(BaseModel):
    products: list[GoogleWorkspaceLicenseProductRead]
    incomplete: bool
    total_assigned_count: int
    available_product_count: int
    google_request_count: int
    read_only: bool = True


class GoogleWorkspaceUserLicenseAssignmentRead(BaseModel):
    product_id: str
    product_name: str
    sku_id: str
    sku_name: str


class GoogleWorkspaceLicenseUserRead(BaseModel):
    id: str
    primary_email: str
    display_name: str | None


class GoogleWorkspaceUserLicenseInventoryRead(BaseModel):
    user: GoogleWorkspaceLicenseUserRead
    assignments: list[GoogleWorkspaceUserLicenseAssignmentRead]
    unavailable_product_ids: list[str]
    incomplete: bool
    unchecked_sku_count: int
    checked_product_count: int
    google_request_count: int
    read_only: bool = True
