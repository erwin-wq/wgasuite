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

LICENSE_CHANGE_OPERATION_CHECK = (
    "operation IN ('license_assign','license_reassign','license_remove')"
)
LICENSE_CHANGE_STATUS_CHECK = (
    "status IN ('pending','executing','succeeded','failed','unknown','reconciled',"
    "'rejected','expired','invalidated')"
)
# Reassign is the only operation with a destination SKU, and it must differ from the source.
LICENSE_CHANGE_DESTINATION_CHECK = (
    "(operation = 'license_reassign' AND new_sku_id IS NOT NULL AND new_sku_id <> sku_id) OR "
    "(operation IN ('license_assign','license_remove') AND new_sku_id IS NULL)"
)
# Remove and reassign drop a license and always need a purpose-scoped reauthentication grant.
LICENSE_CHANGE_REAUTH_CHECK = (
    "(operation = 'license_assign' AND reauthentication_grant_id IS NULL) OR "
    "(operation IN ('license_reassign','license_remove') "
    "AND reauthentication_grant_id IS NOT NULL)"
)


class GoogleWorkspaceLicenseChangeConfirmation(UUIDPrimaryKeyMixin, Base):
    """LIC-001.2 digest-only, single-use approval for one guarded license write.

    One row per (organization, target user): a user has at most one license change in flight.
    Only the SHA-256 digest of the confirmation token is stored.
    """

    __tablename__ = "google_workspace_license_change_confirmations"
    __table_args__ = (
        CheckConstraint(LICENSE_CHANGE_OPERATION_CHECK, name="ck_google_license_change_operation"),
        CheckConstraint(LICENSE_CHANGE_STATUS_CHECK, name="ck_google_license_change_status"),
        CheckConstraint(
            LICENSE_CHANGE_DESTINATION_CHECK, name="ck_google_license_change_destination"
        ),
        CheckConstraint(LICENSE_CHANGE_REAUTH_CHECK, name="ck_google_license_change_reauth"),
        UniqueConstraint(
            "organization_id", "target_google_id", name="uq_google_license_change_target"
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
    reauthentication_grant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspace_tenant_reauthentication_grants.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    google_customer_id: Mapped[str] = mapped_column(String(255))
    target_google_id: Mapped[str] = mapped_column(String(255))
    expected_primary_email: Mapped[str] = mapped_column(String(254))
    operation: Mapped[str] = mapped_column(String(32))
    product_id: Mapped[str] = mapped_column(String(100))
    sku_id: Mapped[str] = mapped_column(String(100))
    new_sku_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    requested_changes_digest: Mapped[str] = mapped_column(String(64))
    state_fingerprint: Mapped[str] = mapped_column(String(64))
    token_digest: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
