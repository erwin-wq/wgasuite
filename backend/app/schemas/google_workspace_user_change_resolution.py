from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class UserChangeResolveUnknownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    correlation_id: UUID
    typed_acknowledgement: Literal["ACKNOWLEDGE UNKNOWN"]


class UserChangeResolutionRead(BaseModel):
    correlation_id: str
    operation: Literal[
        "suspend",
        "reactivate",
        "user_orgunit_move",
        "profile_update",
        "primary_email_rename",
        "user_alias_add",
        "user_alias_remove",
    ]
    target_google_id: str
    target_primary_email: str
    status: Literal[
        "observed_unattributed",
        "observed_not_applied",
        "observed_not_visible",
        "acknowledged_not_comparable",
    ]
    observed_state: Literal[
        "requested_state", "previous_state", "other_state", "user_absent", "not_comparable"
    ]
    previous_status: Literal["unknown", "executing"]
    resolved_by_original_actor: bool
    message: str
