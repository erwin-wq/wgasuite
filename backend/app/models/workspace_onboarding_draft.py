from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class WorkspaceOnboardingDraft(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "workspace_onboarding_drafts"

    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customers.id", ondelete="RESTRICT"), index=True
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="RESTRICT"), index=True
    )
    activated_connector_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("connector_configs.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft")
    setup_path: Mapped[str] = mapped_column(String(16), default="quick", server_default="quick")
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    customer_name: Mapped[str | None] = mapped_column(String(255))
    customer_slug: Mapped[str | None] = mapped_column(String(120))
    organization_name: Mapped[str | None] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(
        String(255), default="Google Workspace", server_default="Google Workspace"
    )
    primary_domain: Mapped[str | None] = mapped_column(String(255))
    admin_subject_email: Mapped[str | None] = mapped_column(String(255))
    credential_provider: Mapped[str | None] = mapped_column(String(80))
    candidate_credential_ref: Mapped[str | None] = mapped_column(String(255))
    service_account_email: Mapped[str | None] = mapped_column(String(255))
    service_account_client_id: Mapped[str | None] = mapped_column(String(255))
    dwd_acknowledged: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    optional_scope_ids: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    verified_google_customer_id: Mapped[str | None] = mapped_column(String(255))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_revision: Mapped[int | None] = mapped_column(Integer)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
