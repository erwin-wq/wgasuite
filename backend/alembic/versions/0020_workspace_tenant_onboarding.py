"""add resumable workspace tenant onboarding drafts

Revision ID: 0020_workspace_tenant_onboarding
Revises: 0019_workspace_tenant_lifecycle
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0020_workspace_tenant_onboarding"
down_revision: str | None = "0019_workspace_tenant_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "workspace_onboarding_drafts",
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("organization_id", sa.Uuid(), nullable=True),
        sa.Column("activated_connector_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(24), server_default="draft", nullable=False),
        sa.Column("setup_path", sa.String(16), server_default="quick", nullable=False),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("customer_name", sa.String(255), nullable=True),
        sa.Column("customer_slug", sa.String(120), nullable=True),
        sa.Column("organization_name", sa.String(255), nullable=True),
        sa.Column(
            "display_name", sa.String(255), server_default="Google Workspace", nullable=False
        ),
        sa.Column("primary_domain", sa.String(255), nullable=True),
        sa.Column("admin_subject_email", sa.String(255), nullable=True),
        sa.Column("credential_provider", sa.String(80), nullable=True),
        sa.Column("candidate_credential_ref", sa.String(255), nullable=True),
        sa.Column("service_account_email", sa.String(255), nullable=True),
        sa.Column("service_account_client_id", sa.String(255), nullable=True),
        sa.Column("dwd_acknowledged", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("optional_scope_ids", sa.Text(), server_default="[]", nullable=False),
        sa.Column("verified_google_customer_id", sa.String(255), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_revision", sa.Integer(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["activated_connector_id"], ["connector_configs.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('draft','cancelled','activated')", name="ck_workspace_onboarding_status"
        ),
        sa.CheckConstraint("setup_path IN ('quick','guided')", name="ck_workspace_onboarding_path"),
    )
    op.create_index(
        "ix_workspace_onboarding_drafts_created_by_user_id",
        "workspace_onboarding_drafts",
        ["created_by_user_id"],
    )
    op.create_index(
        "ix_workspace_onboarding_drafts_customer_id", "workspace_onboarding_drafts", ["customer_id"]
    )
    op.create_index(
        "ix_workspace_onboarding_drafts_organization_id",
        "workspace_onboarding_drafts",
        ["organization_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_workspace_onboarding_drafts_organization_id", table_name="workspace_onboarding_drafts"
    )
    op.drop_index(
        "ix_workspace_onboarding_drafts_customer_id", table_name="workspace_onboarding_drafts"
    )
    op.drop_index(
        "ix_workspace_onboarding_drafts_created_by_user_id",
        table_name="workspace_onboarding_drafts",
    )
    op.drop_table("workspace_onboarding_drafts")
