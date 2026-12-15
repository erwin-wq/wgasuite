from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class WorkspaceInstallationIdentity(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "workspace_installation_identities"

    singleton_key: Mapped[str] = mapped_column(String(32), unique=True, default="primary")


class HistoricalOrganizationAnchor(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "historical_organization_anchors"

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customers.id", ondelete="RESTRICT"), index=True
    )
    original_organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), unique=True, index=True
    )
    original_name: Mapped[str] = mapped_column(String(255))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkspaceTenantIdentityReservation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "workspace_tenant_identity_reservations"

    google_customer_id: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customers.id", ondelete="RESTRICT"), index=True
    )
    historical_organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("historical_organization_anchors.id", ondelete="RESTRICT"),
        index=True,
    )
    active_connector_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("connector_configs.id", ondelete="SET NULL"), index=True
    )
    state: Mapped[str] = mapped_column(String(24), default="claimed", server_default="claimed")
    reservation_revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkspaceTenantReauthenticationGrant(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "workspace_tenant_reauthentication_grants"

    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(80))
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customers.id", ondelete="CASCADE"), nullable=True
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True
    )
    connector_config_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("connector_configs.id", ondelete="CASCADE"), nullable=True
    )
    connector_config_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_google_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    operation: Mapped[str | None] = mapped_column(String(40), nullable=True)
    session_binding_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    token_digest: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class WorkspaceTenantRemovalPlan(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "workspace_tenant_removal_plans"

    connector_config_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("connector_configs.id", ondelete="CASCADE"), index=True
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customers.id", ondelete="RESTRICT"), index=True
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    installation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspace_installation_identities.id", ondelete="RESTRICT"),
    )
    variant: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(24), default="planned", server_default="planned")
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    manifest_digest: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    retention_policy_version: Mapped[str] = mapped_column(String(32))
    approval_policy_version: Mapped[str] = mapped_column(String(32))
    required_approvals: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkspaceTenantRemovalApproval(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "workspace_tenant_removal_approvals"

    plan_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspace_tenant_removal_plans.id", ondelete="CASCADE"),
        index=True,
    )
    manifest_digest: Mapped[str] = mapped_column(String(64), index=True)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    reauthentication_grant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspace_tenant_reauthentication_grants.id", ondelete="RESTRICT"),
    )
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkspaceTenantRemovalReceipt(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "workspace_tenant_removal_receipts"

    idempotency_key: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), unique=True, index=True)
    plan_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), unique=True)
    manifest_digest: Mapped[str] = mapped_column(String(64), unique=True)
    variant: Mapped[str] = mapped_column(String(32))
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customers.id", ondelete="RESTRICT"), index=True
    )
    original_organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    original_connector_config_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), index=True)
    historical_organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("historical_organization_anchors.id", ondelete="RESTRICT"),
        index=True,
    )
    identity_reservation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspace_tenant_identity_reservations.id", ondelete="RESTRICT"),
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    outcome: Mapped[str] = mapped_column(String(32))
    cleanup_status: Mapped[str] = mapped_column(String(24))
    removed_counts_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    retained_counts_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    external_revocation_performed: Mapped[bool] = mapped_column(
        default=False, server_default="false"
    )
    failure_code: Mapped[str | None] = mapped_column(String(80))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HistoricalWorkspaceMutationEvidence(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "historical_workspace_mutation_evidence"

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("customers.id", ondelete="RESTRICT"), index=True
    )
    historical_organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("historical_organization_anchors.id", ondelete="RESTRICT"),
        index=True,
    )
    source_type: Mapped[str] = mapped_column(String(120))
    source_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), unique=True)
    operation: Mapped[str] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(String(32))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    notes: Mapped[str | None] = mapped_column(Text())
