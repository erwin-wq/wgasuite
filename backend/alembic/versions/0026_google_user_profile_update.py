"""add guarded Google user profile and rename confirmations

Revision ID: 0026_google_user_profile_update
Revises: 0025_google_user_creation
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0026_google_user_profile_update"
down_revision: str | None = "0025_google_user_creation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "google_workspace_user_update_confirmations",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("connector_config_id", sa.Uuid(), nullable=False),
        sa.Column("connector_config_revision", sa.Integer(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("google_customer_id", sa.String(255), nullable=False),
        sa.Column("target_google_id", sa.String(255), nullable=False),
        sa.Column("expected_primary_email", sa.String(254), nullable=False),
        sa.Column("destination_email_key", sa.String(254), nullable=True),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("changed_fields", sa.String(512), nullable=False),
        sa.Column("requested_changes_digest", sa.String(64), nullable=False),
        sa.Column("state_fingerprint", sa.String(64), nullable=False),
        sa.Column("token_digest", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), server_default="pending", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(
            "operation IN ('profile_update','primary_email_rename')",
            name="ck_google_user_update_operation",
        ),
        sa.CheckConstraint(
            "status IN ('pending','executing','succeeded','failed','unknown','reconciled',"
            "'rejected','expired')",
            name="ck_google_user_update_status",
        ),
        sa.CheckConstraint(
            "(operation = 'profile_update' AND destination_email_key IS NULL) OR "
            "(operation = 'primary_email_rename' AND destination_email_key IS NOT NULL)",
            name="ck_google_user_update_destination",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id", "target_google_id", name="uq_google_user_update_target"
        ),
        sa.UniqueConstraint(
            "organization_id", "destination_email_key", name="uq_google_user_update_destination"
        ),
        sa.UniqueConstraint("token_digest"),
    )
    for column in ("organization_id", "customer_id", "connector_config_id", "actor_user_id"):
        op.create_index(
            op.f(f"ix_google_workspace_user_update_confirmations_{column}"),
            "google_workspace_user_update_confirmations",
            [column],
        )


def downgrade() -> None:
    bind = op.get_bind()
    count = bind.execute(
        sa.text("SELECT count(*) FROM google_workspace_user_update_confirmations")
    ).scalar_one()
    if count:
        raise RuntimeError(
            "Downgrade blocked: retain guarded user-update evidence before removing revision 0026."
        )
    for column in ("actor_user_id", "connector_config_id", "customer_id", "organization_id"):
        op.drop_index(
            op.f(f"ix_google_workspace_user_update_confirmations_{column}"),
            table_name="google_workspace_user_update_confirmations",
        )
    op.drop_table("google_workspace_user_update_confirmations")
