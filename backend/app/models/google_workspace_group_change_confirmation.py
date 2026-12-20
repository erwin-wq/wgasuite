from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDPrimaryKeyMixin

GROUP_CHANGE_OPERATION_CHECK = "operation IN ('group_create','group_update','group_delete')"
GROUP_CHANGE_STATUS_CHECK = (
    "status IN ('pending','executing','succeeded','failed','unknown','reconciled',"
    "'rejected','expired','invalidated')"
)
# Creation and deletion always need a purpose-scoped reauthentication grant; the
# name/description update is a non-destructive change confirmed by an impact acknowledgement only.
GROUP_CHANGE_REAUTH_CHECK = (
    "(operation IN ('group_create','group_delete') AND reauthentication_grant_id IS NOT NULL) OR "
    "(operation = 'group_update' AND reauthentication_grant_id IS NULL)"
)
# An update or a deletion always targets an existing group by immutable ID.
GROUP_CHANGE_TARGET_CHECK = "operation = 'group_create' OR group_google_id IS NOT NULL"


class GoogleWorkspaceGroupChangeConfirmation(UUIDPrimaryKeyMixin, Base):
    """Digest-only, single-use approval for one guarded ``groups.insert``, ``groups.patch`` or
    ``groups.delete``.

    ``target_key`` is ``email:<address>`` for a creation (the address claim) and
    ``group:<immutable id>`` for an update or deletion, so one row per address or group
    serializes changes.
    Only digests of the requested name/description are stored, never the values themselves.
    """

    __tablename__ = "google_workspace_group_change_confirmations"
    __table_args__ = (
        CheckConstraint(GROUP_CHANGE_OPERATION_CHECK, name="ck_google_group_change_operation"),
        CheckConstraint(GROUP_CHANGE_STATUS_CHECK, name="ck_google_group_change_status"),
        CheckConstraint(GROUP_CHANGE_REAUTH_CHECK, name="ck_google_group_change_reauth"),
        CheckConstraint(GROUP_CHANGE_TARGET_CHECK, name="ck_google_group_change_target"),
        UniqueConstraint("organization_id", "target_key", name="uq_google_group_change_target"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customers.id", ondelete="CASCADE"), index=True
    )
    connector_config_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("connector_configs.id", ondelete="CASCADE"), index=True
    )
    connector_config_revision: Mapped[int] = mapped_column(Integer)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    session_binding_digest: Mapped[str] = mapped_column(String(64))
    reauthentication_grant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspace_tenant_reauthentication_grants.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    google_customer_id: Mapped[str] = mapped_column(String(255))
    operation: Mapped[str] = mapped_column(String(32))
    target_key: Mapped[str] = mapped_column(String(300))
    group_google_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    group_email_key: Mapped[str] = mapped_column(String(254), index=True)
    requested_changes_digest: Mapped[str] = mapped_column(String(64))
    target_state_digest: Mapped[str] = mapped_column(String(64))
    previous_state_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state_fingerprint: Mapped[str] = mapped_column(String(64))
    token_digest: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
