from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class WorkspaceConnectionCandidate(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Isolated replacement configuration for one existing Workspace connector."""

    __tablename__ = "workspace_connection_candidates"

    connector_config_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("connector_configs.id", ondelete="CASCADE"), index=True
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customers.id", ondelete="CASCADE"), index=True
    )
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    workflow: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft")
    expected_active_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    credential_provider: Mapped[str] = mapped_column(String(80), nullable=False)
    credential_ownership: Mapped[str] = mapped_column(String(24), nullable=False)
    credential_storage_owner: Mapped[str] = mapped_column(
        String(24), default="active", server_default="active", nullable=False
    )
    candidate_credential_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    service_account_email: Mapped[str] = mapped_column(String(255), nullable=False)
    service_account_client_id: Mapped[str] = mapped_column(String(255), nullable=False)
    admin_subject_email: Mapped[str] = mapped_column(String(255), nullable=False)
    selected_capability_ids: Mapped[str] = mapped_column(
        Text(), default="[]", server_default="[]", nullable=False
    )
    verified_google_customer_id: Mapped[str | None] = mapped_column(String(255))
    verified_revision: Mapped[int | None] = mapped_column(Integer)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    promoted_active_revision: Mapped[int | None] = mapped_column(Integer)
    promotion_idempotency_key: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), unique=True
    )

    evidence: Mapped[list["WorkspaceConnectionCandidateEvidence"]] = relationship(
        back_populates="candidate", cascade="all, delete-orphan"
    )


class WorkspaceConnectionCandidateEvidence(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "workspace_connection_candidate_evidence"

    candidate_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspace_connection_candidates.id", ondelete="CASCADE"),
        index=True,
    )
    capability_key: Mapped[str] = mapped_column(String(160), nullable=False)
    candidate_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(80))
    result_message: Mapped[str | None] = mapped_column(Text())
    probe_contract_version: Mapped[str | None] = mapped_column(String(64))
    api_method: Mapped[str | None] = mapped_column(String(160))
    required_scope: Mapped[str | None] = mapped_column(String(512))
    request_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    candidate: Mapped[WorkspaceConnectionCandidate] = relationship(back_populates="evidence")


class WorkspaceCredentialCleanupJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Durable, ownership-aware post-commit deletion of one managed credential file."""

    __tablename__ = "workspace_credential_cleanup_jobs"

    connector_config_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("connector_configs.id", ondelete="SET NULL"), index=True
    )
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspace_connection_candidates.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    lifecycle_operation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspace_tenant_lifecycle_operations.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customers.id", ondelete="CASCADE"), index=True
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="SET NULL"), index=True
    )
    removal_receipt_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspace_tenant_removal_receipts.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    storage_owner_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    credential_provider: Mapped[str] = mapped_column(String(80), nullable=False)
    credential_ownership: Mapped[str] = mapped_column(String(24), nullable=False)
    credential_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_error_code: Mapped[str | None] = mapped_column(String(80))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
