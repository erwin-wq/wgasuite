"""Add Workspace tenant lifecycle, verified identity, and capability evidence.

Revision ID: 0019_workspace_tenant_lifecycle
Revises: 0018_google_orgunit_description
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0019_workspace_tenant_lifecycle"
down_revision: str | None = "0018_google_orgunit_description"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "connector_configs",
        sa.Column("lifecycle_state", sa.String(24), server_default="draft", nullable=False),
    )
    op.add_column(
        "connector_configs",
        sa.Column("connection_health", sa.String(24), server_default="untested", nullable=False),
    )
    op.add_column(
        "connector_configs",
        sa.Column(
            "identity_verification_status",
            sa.String(32),
            server_default="legacy_unverified",
            nullable=False,
        ),
    )
    op.add_column(
        "connector_configs", sa.Column("google_customer_id", sa.String(255), nullable=True)
    )
    op.add_column(
        "connector_configs",
        sa.Column("identity_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "connector_configs",
        sa.Column("last_successful_verification_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "connector_configs",
        sa.Column("last_failed_verification_at", sa.DateTime(timezone=True), nullable=True),
    )

    # Legacy status is preserved. It is translated conservatively into independent dimensions;
    # no Google identity is invented and every existing connector remains explicitly unverified.
    op.execute(
        """
        UPDATE connector_configs
        SET lifecycle_state = CASE
                WHEN status IN ('connected', 'connection_failed') THEN 'active'
                ELSE 'draft'
            END,
            connection_health = CASE
                WHEN status = 'connected' THEN 'stale'
                WHEN status = 'connection_failed' THEN 'failed'
                ELSE 'untested'
            END,
            identity_verification_status = 'legacy_unverified'
        """
    )
    op.create_check_constraint(
        "ck_connector_configs_lifecycle_state",
        "connector_configs",
        "lifecycle_state IN ('draft', 'active', 'disabled', 'disconnected')",
    )
    op.create_check_constraint(
        "ck_connector_configs_connection_health",
        "connector_configs",
        "connection_health IN ('unknown', 'untested', 'healthy', 'degraded', 'failed', 'stale')",
    )
    op.create_check_constraint(
        "ck_connector_configs_identity_verification_status",
        "connector_configs",
        "identity_verification_status IN ('legacy_unverified', 'verified')",
    )
    op.create_index(
        "uq_connector_configs_google_customer_id",
        "connector_configs",
        ["google_customer_id"],
        unique=True,
        postgresql_where=sa.text("google_customer_id IS NOT NULL"),
    )

    op.create_table(
        "google_workspace_capability_evidence",
        sa.Column("connector_config_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("capability_key", sa.String(160), nullable=False),
        sa.Column("config_revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(24), server_default="unknown", nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["connector_config_id"], ["connector_configs.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "connector_config_id",
            "capability_key",
            name="uq_google_workspace_capability_evidence_connector_key",
        ),
    )
    op.create_index(
        op.f("ix_google_workspace_capability_evidence_connector_config_id"),
        "google_workspace_capability_evidence",
        ["connector_config_id"],
    )


def downgrade() -> None:
    op.drop_table("google_workspace_capability_evidence")
    op.drop_index("uq_connector_configs_google_customer_id", table_name="connector_configs")
    op.drop_constraint(
        "ck_connector_configs_identity_verification_status", "connector_configs", type_="check"
    )
    op.drop_constraint(
        "ck_connector_configs_connection_health", "connector_configs", type_="check"
    )
    op.drop_constraint(
        "ck_connector_configs_lifecycle_state", "connector_configs", type_="check"
    )
    for column in (
        "last_failed_verification_at",
        "last_successful_verification_at",
        "identity_verified_at",
        "google_customer_id",
        "identity_verification_status",
        "connection_health",
        "lifecycle_state",
    ):
        op.drop_column("connector_configs", column)
