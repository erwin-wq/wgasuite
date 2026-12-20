"""DIR-001.4 read-only user security overview schemas.

Explicit allowlists: no token material, ``userKey`` echoes, etags or backup verification code
values exist in these models. Backup codes are represented by a count only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

SectionStatus = Literal["ok", "unavailable"]
UnavailableReason = Literal[
    "scope_missing",
    "forbidden",
    "rate_limited",
    "temporarily_unavailable",
    "invalid_response",
    "error",
]


class GoogleWorkspaceUserSecurityRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=30, pattern=r"^[0-9]+$")


class GoogleWorkspaceUserSecurityUserRead(BaseModel):
    id: str
    primary_email: str
    display_name: str | None


class GoogleWorkspaceTwoStepVerificationRead(BaseModel):
    status: SectionStatus
    reason: UnavailableReason | None
    enrolled: bool | None
    enforced: bool | None


class GoogleWorkspaceOAuthTokenRead(BaseModel):
    client_id: str
    display_text: str | None
    anonymous: bool
    native_app: bool
    scopes: list[str]


class GoogleWorkspaceOAuthTokenSectionRead(BaseModel):
    status: SectionStatus
    reason: UnavailableReason | None
    items: list[GoogleWorkspaceOAuthTokenRead]
    truncated: bool


class GoogleWorkspaceAppPasswordRead(BaseModel):
    code_id: int
    name: str | None
    creation_time: datetime | None
    last_time_used: datetime | None


class GoogleWorkspaceAppPasswordSectionRead(BaseModel):
    status: SectionStatus
    reason: UnavailableReason | None
    items: list[GoogleWorkspaceAppPasswordRead]
    truncated: bool


class GoogleWorkspaceBackupCodeSectionRead(BaseModel):
    """Count only. Backup verification code values are secrets and never leave the backend."""

    status: SectionStatus
    reason: UnavailableReason | None
    available_count: int | None


class GoogleWorkspaceUserSecurityRead(BaseModel):
    user: GoogleWorkspaceUserSecurityUserRead
    two_step_verification: GoogleWorkspaceTwoStepVerificationRead
    oauth_tokens: GoogleWorkspaceOAuthTokenSectionRead
    app_passwords: GoogleWorkspaceAppPasswordSectionRead
    backup_codes: GoogleWorkspaceBackupCodeSectionRead
    required_scope: str
    google_request_count: int
    read_only: bool = True
