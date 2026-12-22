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

USER_SECURITY_STATUS_CHECK = (
    "status IN ('pending','executing','succeeded','failed','unknown','reconciled',"
    "'rejected','expired','invalidated')"
)
USER_SECURITY_OPERATION_CHECK = "operation IN ('oauth_app_revoke','app_password_delete')"
USER_SECURITY_ITEM_CHECK = "item_key <> ''"


class GoogleWorkspaceUserSecurityConfirmation(UUIDPrimaryKeyMixin, Base):
    """DIR-001.5 digest-only, single-use approval for one guarded user-security write.

    One live row per (organization, user ID, operation, item) plus preserved history rows:
    ``oauth_app_revoke`` deletes the OAuth grant of one client ID, ``app_password_delete``
    deletes one app-specific password by its code ID. Only the SHA-256 digest of the
    confirmation token is stored, every row references the consumed purpose-scoped
    reauthentication grant, and the state fingerprint covers the user identity and the exact
    item state (client ID + scope digest, or code ID + name + creation time). No token
    or password material is ever stored.
    """

    __tablename__ = "google_workspace_user_security_confirmations"
    __table_args__ = (
        CheckConstraint(USER_SECURITY_STATUS_CHECK, name="ck_google_user_security_status"),
        CheckConstraint(USER_SECURITY_OPERATION_CHECK, name="ck_google_user_security_operation"),
        CheckConstraint(USER_SECURITY_ITEM_CHECK, name="ck_google_user_security_item"),
        UniqueConstraint(
            "organization_id",
            "target_google_id",
            "operation",
            "item_claim",
            name="uq_google_user_security_item",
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
    target_google_id: Mapped[str] = mapped_column(String(64))
    expected_primary_email: Mapped[str] = mapped_column(String(320))
    operation: Mapped[str] = mapped_column(String(32))
    item_key: Mapped[str] = mapped_column(String(512))
    # The live row claims ``item_key``; a succeeded/reconciled row that a new preview replaces is
    # moved to ``item_key#<row id>`` so its history survives the (org, user, operation, claim) key.
    item_claim: Mapped[str] = mapped_column(String(560))
    item_label: Mapped[str | None] = mapped_column(String(512), nullable=True)
    state_fingerprint: Mapped[str] = mapped_column(String(64))
    token_digest: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
