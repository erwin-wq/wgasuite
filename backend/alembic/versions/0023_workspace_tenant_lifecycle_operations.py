"""add durable workspace tenant lifecycle operations

Revision ID: 0023_tenant_lifecycle_ops
Revises: 0022_connection_replacement
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0023_tenant_lifecycle_ops"
down_revision: str | None = "0022_connection_replacement"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "connector_configs",
        sa.Column("lifecycle_revision", sa.Integer(), server_default="1", nullable=False),
    )
    op.create_table(
        "workspace_tenant_lifecycle_operations",
        sa.Column("connector_config_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(length=24), nullable=False),
        sa.Column("from_state", sa.String(length=24), nullable=False),
        sa.Column("to_state", sa.String(length=24), nullable=False),
        sa.Column("expected_config_revision", sa.Integer(), nullable=False),
        sa.Column("resulting_config_revision", sa.Integer(), nullable=True),
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="pending", nullable=False),
        sa.Column("failure_code", sa.String(length=80), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["connector_config_id"], ["connector_configs.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key"),
    )
    for column in ("connector_config_id", "customer_id", "organization_id", "actor_user_id"):
        op.create_index(
            f"ix_workspace_tenant_lifecycle_operations_{column}",
            "workspace_tenant_lifecycle_operations",
            [column],
        )
    op.add_column(
        "workspace_credential_cleanup_jobs",
        sa.Column("lifecycle_operation_id", sa.Uuid(), nullable=True),
    )
    op.create_index(
        "ix_workspace_credential_cleanup_jobs_lifecycle_operation_id",
        "workspace_credential_cleanup_jobs",
        ["lifecycle_operation_id"],
    )
    op.create_foreign_key(
        "fk_workspace_cleanup_lifecycle_operation",
        "workspace_credential_cleanup_jobs",
        "workspace_tenant_lifecycle_operations",
        ["lifecycle_operation_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.alter_column("workspace_credential_cleanup_jobs", "candidate_id", nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM workspace_credential_cleanup_jobs WHERE candidate_id IS NULL")
    op.alter_column("workspace_credential_cleanup_jobs", "candidate_id", nullable=False)
    op.drop_constraint(
        "fk_workspace_cleanup_lifecycle_operation",
        "workspace_credential_cleanup_jobs",
        type_="foreignkey",
    )
    op.drop_index("ix_workspace_credential_cleanup_jobs_lifecycle_operation_id")
    op.drop_column("workspace_credential_cleanup_jobs", "lifecycle_operation_id")
    op.drop_table("workspace_tenant_lifecycle_operations")
    op.drop_column("connector_configs", "lifecycle_revision")
