from __future__ import annotations

from typing import Any

from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
)


def require_google_workspace_recovery_unlocked(settings: Any) -> None:
    """Block every Google client path while a restored environment is reconciled."""

    if bool(getattr(settings, "google_workspace_recovery_lockdown", False)):
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN)
