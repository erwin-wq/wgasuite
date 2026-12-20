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

ORGUNIT_DELETE_STATUS_CHECK = (
    "status IN ('pending','executing','succeeded','failed','unknown','reconciled',"
    "'rejected','expired','invalidated')"
)
# The root OU can never be a delete target, so a parent is always recorded.
ORGUNIT_DELETE_TARGET_CHECK = "target_path <> '/' AND parent_org_unit_id <> ''"


class GoogleWorkspaceOrgUnitDeleteConfirmation(UUIDPrimaryKeyMixin, Base):
    """DIR-003.7 digest-only, single-use approval for one guarded Organizational Unit delete.

    One row per (organization, target OU ID). Only the SHA-256 digest of the confirmation token
    is stored. Every row references the consumed purpose-scoped reauthentication grant, and the
    state fingerprint covers the OU identity plus the emptiness evidence gathered at preview.
    """

    __tablename__ = "google_workspace_orgunit_delete_confirmations"
    __table_args__ = (
        CheckConstraint(ORGUNIT_DELETE_STATUS_CHECK, name="ck_google_orgunit_delete_status"),
        CheckConstraint(ORGUNIT_DELETE_TARGET_CHECK, name="ck_google_orgunit_delete_target"),
        UniqueConstraint(
            "organization_id", "target_org_unit_id", name="uq_google_orgunit_delete_target"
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
    session_binding_digest: Mapped[str] = mapped_column(String(64))
    reauthentication_grant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspace_tenant_reauthentication_grants.id", ondelete="RESTRICT"),
        index=True,
    )
    google_customer_id: Mapped[str] = mapped_column(String(255))
    target_org_unit_id: Mapped[str] = mapped_column(String(256))
    target_name: Mapped[str] = mapped_column(String(255))
    target_path: Mapped[str] = mapped_column(String(1024))
    parent_org_unit_id: Mapped[str] = mapped_column(String(256))
    parent_path: Mapped[str] = mapped_column(String(1024))
    state_fingerprint: Mapped[str] = mapped_column(String(64))
    token_digest: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
