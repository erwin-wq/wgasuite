"""add guarded Google group alias confirmations

Revision ID: 0030_group_alias_lifecycle
Revises: 0029_google_group_member_role
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0030_group_alias_lifecycle"
down_revision: str | None = "0029_google_group_member_role"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "google_workspace_group_alias_confirmations"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("connector_config_id", sa.Uuid(), nullable=False),
        sa.Column("connector_config_revision", sa.Integer(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("session_binding_digest", sa.String(64), nullable=False),
        sa.Column("google_customer_id", sa.String(255), nullable=False),
        sa.Column("group_google_id", sa.String(255), nullable=False),
        sa.Column("expected_group_email", sa.String(254), nullable=False),
        sa.Column("alias_key", sa.String(254), nullable=False),
        sa.Column("operation", sa.String(32), nullable=False),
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
            "operation IN ('group_alias_add','group_alias_remove')",
            name="ck_google_group_alias_operation",
        ),
        sa.CheckConstraint(
            "status IN ('pending','executing','succeeded','failed','unknown','reconciled',"
            "'rejected','expired','invalidated')",
            name="ck_google_group_alias_status",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id", "group_google_id", name="uq_google_group_alias_target"
        ),
        sa.UniqueConstraint("token_digest"),
    )
    for column in (
        "organization_id",
        "customer_id",
        "connector_config_id",
        "actor_user_id",
        "alias_key",
    ):
        op.create_index(op.f(f"ix_{TABLE}_{column}"), TABLE, [column])


def downgrade() -> None:
    bind = op.get_bind()
    evidence_count = bind.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar_one()
    if evidence_count:
        raise RuntimeError(
            "Downgrade blocked: retain guarded group-alias evidence before removing revision 0030."
        )
    for column in (
        "alias_key",
        "actor_user_id",
        "connector_config_id",
        "customer_id",
        "organization_id",
    ):
        op.drop_index(op.f(f"ix_{TABLE}_{column}"), table_name=TABLE)
    op.drop_table(TABLE)
