from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.connector_config import ConnectorConfig


class GoogleWorkspaceCapabilityEvidence(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Revision-bound, sanitized evidence for one connector capability probe."""

    __tablename__ = "google_workspace_capability_evidence"
    __table_args__ = (
        UniqueConstraint(
            "connector_config_id",
            "capability_key",
            name="uq_google_workspace_capability_evidence_connector_key",
        ),
    )

    connector_config_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("connector_configs.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    capability_key: Mapped[str] = mapped_column(String(160), nullable=False)
    config_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), default="unknown", server_default="unknown", nullable=False
    )
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    error_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    google_reason: Mapped[str | None] = mapped_column(String(80), nullable=True)
    result_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_successful_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_failed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    probe_contract_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    api_method: Mapped[str | None] = mapped_column(String(160), nullable=True)
    required_scope: Mapped[str | None] = mapped_column(String(512), nullable=True)
    request_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    verification_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    active_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)

    connector_config: Mapped["ConnectorConfig"] = relationship(
        back_populates="capability_evidence"
    )
