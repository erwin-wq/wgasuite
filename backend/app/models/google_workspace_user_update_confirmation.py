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


class GoogleWorkspaceUserUpdateConfirmation(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "google_workspace_user_update_confirmations"
    __table_args__ = (
        CheckConstraint(
            "operation IN ('profile_update','primary_email_rename','user_alias_add',"
            "'user_alias_remove','password_reset','password_change_required','user_delete',"
            "'user_undelete')",
            name="ck_google_user_update_operation",
        ),
        CheckConstraint(
            "status IN ('pending','executing','succeeded','failed','unknown','reconciled',"
            "'rejected','expired','invalidated')",
            name="ck_google_user_update_status",
        ),
        CheckConstraint(
            "(operation IN ('profile_update','password_reset','password_change_required',"
            "'user_delete','user_undelete') AND destination_email_key IS NULL) OR "
            "(operation IN ('primary_email_rename','user_alias_add','user_alias_remove') "
            "AND destination_email_key IS NOT NULL)",
            name="ck_google_user_update_destination",
        ),
        UniqueConstraint(
            "organization_id", "target_google_id", name="uq_google_user_update_target"
        ),
        UniqueConstraint(
            "organization_id", "destination_email_key", name="uq_google_user_update_destination"
        ),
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
    reauthentication_grant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspace_tenant_reauthentication_grants.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    google_customer_id: Mapped[str] = mapped_column(String(255))
    target_google_id: Mapped[str] = mapped_column(String(255))
    expected_primary_email: Mapped[str] = mapped_column(String(254))
    destination_email_key: Mapped[str | None] = mapped_column(String(254), nullable=True)
    operation: Mapped[str] = mapped_column(String(32))
    changed_fields: Mapped[str] = mapped_column(String(512))
    requested_changes_digest: Mapped[str] = mapped_column(String(64))
    state_fingerprint: Mapped[str] = mapped_column(String(64))
    token_digest: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
