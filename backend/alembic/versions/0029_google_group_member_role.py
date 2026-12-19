"""bind guarded Google group member role changes to tenant, connector and session state

Revision ID: 0029_google_group_member_role
Revises: 0028_user_password_lifecycle
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0029_google_group_member_role"
down_revision: str | None = "0028_user_password_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "google_workspace_group_membership_confirmations"
NEW_COLUMNS = (
    ("customer_id", sa.Uuid()),
    ("connector_config_id", sa.Uuid()),
    ("connector_config_revision", sa.Integer()),
    ("google_customer_id", sa.String(length=255)),
    ("expected_role", sa.String(length=16)),
    ("target_role", sa.String(length=16)),
    ("state_fingerprint", sa.String(length=64)),
    ("session_binding_digest", sa.String(length=64)),
    ("reauthentication_grant_id", sa.Uuid()),
)


def upgrade() -> None:
    for name, column_type in NEW_COLUMNS:
        op.add_column(TABLE, sa.Column(name, column_type, nullable=True))
    op.create_check_constraint(
        "ck_google_group_membership_role_change",
        TABLE,
        "operation <> 'role_change' OR ("
        "customer_id IS NOT NULL AND connector_config_id IS NOT NULL "
        "AND connector_config_revision IS NOT NULL AND google_customer_id IS NOT NULL "
        "AND expected_role IN ('MEMBER','MANAGER','OWNER') "
        "AND target_role IN ('MEMBER','MANAGER','OWNER') "
        "AND expected_role <> target_role "
        "AND state_fingerprint IS NOT NULL AND session_binding_digest IS NOT NULL)",
    )


def downgrade() -> None:
    bind = op.get_bind()
    count = bind.execute(
        sa.text(f"SELECT count(*) FROM {TABLE} WHERE operation = 'role_change'")
    ).scalar_one()
    if count:
        raise RuntimeError(
            "Downgrade blocked: retain group role-change evidence before removing revision 0029."
        )
    op.drop_constraint("ck_google_group_membership_role_change", TABLE, type_="check")
    for name, _ in reversed(NEW_COLUMNS):
        op.drop_column(TABLE, name)
