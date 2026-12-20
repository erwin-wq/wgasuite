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


class GoogleWorkspaceGroupMembershipConfirmation(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "google_workspace_group_membership_confirmations"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "operation",
            "group_google_id",
            "member_google_id",
            name="uq_google_group_membership_confirmation_operation",
        ),
        CheckConstraint(
            "operation <> 'role_change' OR ("
            "customer_id IS NOT NULL AND connector_config_id IS NOT NULL "
            "AND connector_config_revision IS NOT NULL AND google_customer_id IS NOT NULL "
            "AND expected_role IN ('MEMBER','MANAGER','OWNER') "
            "AND target_role IN ('MEMBER','MANAGER','OWNER') "
            "AND expected_role <> target_role "
            "AND state_fingerprint IS NOT NULL AND session_binding_digest IS NOT NULL)",
            name="ck_google_group_membership_role_change",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    group_google_id: Mapped[str] = mapped_column(String(255), nullable=False)
    group_primary_email: Mapped[str] = mapped_column(String(255), nullable=False)
    member_google_id: Mapped[str] = mapped_column(String(255), nullable=False)
    member_primary_email: Mapped[str] = mapped_column(String(255), nullable=False)
    # Bindings (GW-007.1 role changes; add/remove since the CORE-003 binding fix). Role-only
    # columns (roles, fingerprint, grant) stay NULL for add/remove, and add/remove rows issued
    # before that fix have NULL bindings and are rejected at execution. The identifiers are
    # bound values compared at execution, not foreign keys, so tenant removal and connection
    # replacement keep their existing cascade inventory.
    customer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    connector_config_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    connector_config_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    google_customer_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    expected_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    target_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    state_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    session_binding_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reauthentication_grant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    token_digest: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), default="pending", server_default="pending", nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
