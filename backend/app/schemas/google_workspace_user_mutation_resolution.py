from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class UserMutationResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    correlation_id: UUID
    typed_acknowledgement: Literal["ACKNOWLEDGE UNKNOWN"]


class UserMutationResolutionRead(BaseModel):
    correlation_id: str
    operation: Literal["user_delete", "user_undelete", "password_reset", "password_change_required"]
    target_google_id: str
    previous_status: Literal["unknown", "executing"]
    observed_state: Literal["deleted", "active", "not_found"] | None
    final_status: Literal["reconciled", "failed"]
    resolution: Literal[
        "observed_target_state", "observed_not_applied", "acknowledged_without_observation"
    ]
    resolved_by_original_actor: bool
    message: str
