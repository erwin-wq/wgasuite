from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class GoogleWorkspaceDeletedUserListRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_size: Literal[25, 50, 100] = 50
    page_token: str | None = Field(default=None, max_length=2048)


class GoogleWorkspaceDeletedUserRead(BaseModel):
    id: str
    primary_email: str
    full_name: str | None
    org_unit_path: str | None
    deletion_time: datetime | None
    restore_window_ends_at: datetime | None
    within_estimated_restore_window: bool | None
    was_super_admin: bool | None
    was_delegated_admin: bool | None


class GoogleWorkspaceDeletedUserListRead(BaseModel):
    users: list[GoogleWorkspaceDeletedUserRead]
    next_page_token: str | None
    restore_window_notice: str
    read_only: Literal[True] = True
