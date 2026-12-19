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


class GoogleWorkspaceGroupAliasConfirmation(UUIDPrimaryKeyMixin, Base):
    """Digest-only, single-use approval for one guarded group-alias insert or delete."""

    __tablename__ = "google_workspace_group_alias_confirmations"
    __table_args__ = (
        CheckConstraint(
            "operation IN ('group_alias_add','group_alias_remove')",
            name="ck_google_group_alias_operation",
        ),
        CheckConstraint(
            "status IN ('pending','executing','succeeded','failed','unknown','reconciled',"
            "'rejected','expired','invalidated')",
            name="ck_google_group_alias_status",
        ),
        UniqueConstraint("organization_id", "group_google_id", name="uq_google_group_alias_target"),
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
    google_customer_id: Mapped[str] = mapped_column(String(255))
    group_google_id: Mapped[str] = mapped_column(String(255))
    expected_group_email: Mapped[str] = mapped_column(String(254))
    alias_key: Mapped[str] = mapped_column(String(254), index=True)
    operation: Mapped[str] = mapped_column(String(32))
    requested_changes_digest: Mapped[str] = mapped_column(String(64))
    state_fingerprint: Mapped[str] = mapped_column(String(64))
    token_digest: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
