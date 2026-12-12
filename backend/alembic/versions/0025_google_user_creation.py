"""add guarded Google user creation confirmations

Revision ID: 0025_google_user_creation
Revises: 0024_tenant_removal
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0025_google_user_creation"
down_revision: str | None = "0024_tenant_removal"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "google_workspace_user_creation_confirmations",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("connector_config_id", sa.Uuid(), nullable=False),
        sa.Column("connector_config_revision", sa.Integer(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("google_customer_id", sa.String(length=255), nullable=False),
        sa.Column("target_primary_email", sa.String(length=254), nullable=False),
        sa.Column("target_email_key", sa.String(length=254), nullable=False),
        sa.Column("given_name", sa.String(length=60), nullable=False),
        sa.Column("family_name", sa.String(length=60), nullable=False),
        sa.Column("domain_name", sa.String(length=253), nullable=False),
        sa.Column("org_unit_id", sa.String(length=256), nullable=False),
        sa.Column("org_unit_path", sa.String(length=1000), nullable=False),
        sa.Column("change_password_at_next_login", sa.Boolean(), nullable=False),
        sa.Column("token_digest", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="pending", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_google_user_id", sa.String(length=255), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["connector_config_id"], ["connector_configs.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id", "target_email_key", name="uq_google_user_creation_target_email"
        ),
        sa.UniqueConstraint("token_digest"),
    )
    op.create_index(
        op.f("ix_google_workspace_user_creation_confirmations_actor_user_id"),
        "google_workspace_user_creation_confirmations",
        ["actor_user_id"],
    )
    op.create_index(
        op.f("ix_google_workspace_user_creation_confirmations_connector_config_id"),
        "google_workspace_user_creation_confirmations",
        ["connector_config_id"],
    )
    op.create_index(
        op.f("ix_google_workspace_user_creation_confirmations_customer_id"),
        "google_workspace_user_creation_confirmations",
        ["customer_id"],
    )
    op.create_index(
        op.f("ix_google_workspace_user_creation_confirmations_organization_id"),
        "google_workspace_user_creation_confirmations",
        ["organization_id"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    confirmation_count = bind.execute(
        sa.text("SELECT count(*) FROM google_workspace_user_creation_confirmations")
    ).scalar_one()
    if confirmation_count:
        raise RuntimeError(
            "Downgrade blocked: export and retain guarded user-creation operation evidence "
            "before removing revision 0025."
        )
    op.drop_index(
        op.f("ix_google_workspace_user_creation_confirmations_organization_id"),
        table_name="google_workspace_user_creation_confirmations",
    )
    op.drop_index(
        op.f("ix_google_workspace_user_creation_confirmations_customer_id"),
        table_name="google_workspace_user_creation_confirmations",
    )
    op.drop_index(
        op.f("ix_google_workspace_user_creation_confirmations_connector_config_id"),
        table_name="google_workspace_user_creation_confirmations",
    )
    op.drop_index(
        op.f("ix_google_workspace_user_creation_confirmations_actor_user_id"),
        table_name="google_workspace_user_creation_confirmations",
    )
    op.drop_table("google_workspace_user_creation_confirmations")
