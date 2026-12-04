from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.google_workspace_capability_evidence import GoogleWorkspaceCapabilityEvidence
    from app.models.organization import Organization


class ConnectorConfig(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "connector_configs"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "connector_type",
            name="uq_connector_configs_organization_type",
        ),
        Index(
            "uq_connector_configs_google_customer_id",
            "google_customer_id",
            unique=True,
            postgresql_where=text("google_customer_id IS NOT NULL"),
            sqlite_where=text("google_customer_id IS NOT NULL"),
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    connector_type: Mapped[str] = mapped_column(
        String(80),
        default="google_workspace",
        server_default="google_workspace",
        nullable=False,
    )
    auth_method: Mapped[str] = mapped_column(
        String(80),
        default="service_account_domain_wide_delegation",
        server_default="service_account_domain_wide_delegation",
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(40),
        default="not_configured",
        server_default="not_configured",
        nullable=False,
    )
    lifecycle_state: Mapped[str] = mapped_column(
        String(24),
        default="draft",
        server_default="draft",
        nullable=False,
    )
    connection_health: Mapped[str] = mapped_column(
        String(24),
        default="untested",
        server_default="untested",
        nullable=False,
    )
    identity_verification_status: Mapped[str] = mapped_column(
        String(32),
        default="legacy_unverified",
        server_default="legacy_unverified",
        nullable=False,
    )
    google_customer_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    identity_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_successful_verification_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_failed_verification_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    display_name: Mapped[str] = mapped_column(
        String(255),
        default="Google Workspace",
        server_default="Google Workspace",
        nullable=False,
    )
    primary_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    admin_subject_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    credential_provider: Mapped[str] = mapped_column(
        String(80),
        default="file",
        server_default="file",
        nullable=False,
    )
    credential_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    service_account_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    service_account_client_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    connection_config_revision: Mapped[int] = mapped_column(
        Integer,
        default=1,
        server_default="1",
        nullable=False,
    )
    lifecycle_revision: Mapped[int] = mapped_column(
        Integer,
        default=1,
        server_default="1",
        nullable=False,
    )
    connection_test_generation: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        nullable=False,
    )

    organization: Mapped["Organization"] = relationship(back_populates="connector_configs")
    capability_evidence: Mapped[list["GoogleWorkspaceCapabilityEvidence"]] = relationship(
        back_populates="connector_config",
        cascade="all, delete-orphan",
    )

    @property
    def credentials_configured(self) -> bool:
        return bool(self.credential_provider and self.credential_ref)
