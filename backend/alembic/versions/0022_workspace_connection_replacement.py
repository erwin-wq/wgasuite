"""add staged Workspace connection replacement and cleanup outbox

Revision ID: 0022_connection_replacement
Revises: 0021_tenant_diagnostics
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0022_connection_replacement"
down_revision: str | None = "0021_tenant_diagnostics"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "workspace_connection_candidates",
        sa.Column("connector_config_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("workflow", sa.String(32), nullable=False),
        sa.Column("status", sa.String(24), server_default="draft", nullable=False),
        sa.Column("expected_active_revision", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("credential_provider", sa.String(80), nullable=False),
        sa.Column("credential_ownership", sa.String(24), nullable=False),
        sa.Column(
            "credential_storage_owner", sa.String(24), server_default="active", nullable=False
        ),
        sa.Column("candidate_credential_ref", sa.String(255), nullable=False),
        sa.Column("service_account_email", sa.String(255), nullable=False),
        sa.Column("service_account_client_id", sa.String(255), nullable=False),
        sa.Column("admin_subject_email", sa.String(255), nullable=False),
        sa.Column("selected_capability_ids", sa.Text(), server_default="[]", nullable=False),
        sa.Column("verified_google_customer_id", sa.String(255), nullable=True),
        sa.Column("verified_revision", sa.Integer(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("promoted_active_revision", sa.Integer(), nullable=True),
        sa.Column("promotion_idempotency_key", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["connector_config_id"], ["connector_configs.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("promotion_idempotency_key"),
        sa.CheckConstraint(
            "workflow IN ('credential_rotation','administrator_change','connection_repair')",
            name="ck_workspace_candidate_workflow",
        ),
        sa.CheckConstraint(
            "status IN ('draft','verified','promoted','cancelled')",
            name="ck_workspace_candidate_status",
        ),
        sa.CheckConstraint(
            "credential_ownership IN ('managed','external')",
            name="ck_workspace_candidate_ownership",
        ),
        sa.CheckConstraint(
            "credential_storage_owner IN ('active','candidate','external')",
            name="ck_workspace_candidate_storage_owner",
        ),
    )
    for column in ("connector_config_id", "organization_id", "customer_id", "created_by_user_id"):
        op.create_index(
            f"ix_workspace_connection_candidates_{column}",
            "workspace_connection_candidates",
            [column],
        )
    op.create_index(
        "uq_workspace_connection_candidate_open_connector",
        "workspace_connection_candidates",
        ["connector_config_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('draft','verified')"),
        sqlite_where=sa.text("status IN ('draft','verified')"),
    )

    op.create_table(
        "workspace_connection_candidate_evidence",
        sa.Column("candidate_id", sa.Uuid(), nullable=False),
        sa.Column("capability_key", sa.String(160), nullable=False),
        sa.Column("candidate_revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column("result_message", sa.Text(), nullable=True),
        sa.Column("probe_contract_version", sa.String(64), nullable=True),
        sa.Column("api_method", sa.String(160), nullable=True),
        sa.Column("required_scope", sa.String(512), nullable=True),
        sa.Column("request_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["candidate_id"], ["workspace_connection_candidates.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "candidate_id", "capability_key", name="uq_workspace_candidate_evidence_key"
        ),
    )
    op.create_index(
        "ix_workspace_connection_candidate_evidence_candidate_id",
        "workspace_connection_candidate_evidence",
        ["candidate_id"],
    )

    op.create_table(
        "workspace_credential_cleanup_jobs",
        sa.Column("connector_config_id", sa.Uuid(), nullable=False),
        sa.Column("candidate_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("storage_owner_id", sa.Uuid(), nullable=False),
        sa.Column("credential_provider", sa.String(80), nullable=False),
        sa.Column("credential_ownership", sa.String(24), nullable=False),
        sa.Column("credential_ref", sa.String(255), nullable=False),
        sa.Column("status", sa.String(24), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error_code", sa.String(80), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["connector_config_id"], ["connector_configs.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["candidate_id"], ["workspace_connection_candidates.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "storage_owner_id", "credential_ref", name="uq_workspace_cleanup_exact_ref"
        ),
        sa.CheckConstraint(
            "credential_ownership = 'managed'", name="ck_workspace_cleanup_managed_only"
        ),
        sa.CheckConstraint(
            "status IN ('pending','completed','failed')", name="ck_workspace_cleanup_status"
        ),
    )
    for column in ("connector_config_id", "candidate_id", "customer_id", "organization_id"):
        op.create_index(
            f"ix_workspace_credential_cleanup_jobs_{column}",
            "workspace_credential_cleanup_jobs",
            [column],
        )


def downgrade() -> None:
    op.drop_table("workspace_credential_cleanup_jobs")
    op.drop_table("workspace_connection_candidate_evidence")
    op.drop_index(
        "uq_workspace_connection_candidate_open_connector",
        table_name="workspace_connection_candidates",
    )
    op.drop_table("workspace_connection_candidates")
