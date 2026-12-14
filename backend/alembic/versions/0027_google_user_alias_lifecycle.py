"""extend guarded user updates with alias lifecycle operations

Revision ID: 0027_google_user_alias_lifecycle
Revises: 0026_google_user_profile_update
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0027_google_user_alias_lifecycle"
down_revision: str | None = "0026_google_user_profile_update"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(
        "ck_google_user_update_operation",
        "google_workspace_user_update_confirmations",
        type_="check",
    )
    op.drop_constraint(
        "ck_google_user_update_destination",
        "google_workspace_user_update_confirmations",
        type_="check",
    )
    op.create_check_constraint(
        "ck_google_user_update_operation",
        "google_workspace_user_update_confirmations",
        "operation IN ('profile_update','primary_email_rename','user_alias_add',"
        "'user_alias_remove')",
    )
    op.create_check_constraint(
        "ck_google_user_update_destination",
        "google_workspace_user_update_confirmations",
        "(operation = 'profile_update' AND destination_email_key IS NULL) OR "
        "(operation IN ('primary_email_rename','user_alias_add','user_alias_remove') "
        "AND destination_email_key IS NOT NULL)",
    )


def downgrade() -> None:
    bind = op.get_bind()
    alias_count = bind.execute(
        sa.text(
            "SELECT count(*) FROM google_workspace_user_update_confirmations "
            "WHERE operation IN ('user_alias_add','user_alias_remove')"
        )
    ).scalar_one()
    if alias_count:
        raise RuntimeError(
            "Downgrade blocked: retain guarded user-alias evidence before removing revision 0027."
        )
    op.drop_constraint(
        "ck_google_user_update_destination",
        "google_workspace_user_update_confirmations",
        type_="check",
    )
    op.drop_constraint(
        "ck_google_user_update_operation",
        "google_workspace_user_update_confirmations",
        type_="check",
    )
    op.create_check_constraint(
        "ck_google_user_update_operation",
        "google_workspace_user_update_confirmations",
        "operation IN ('profile_update','primary_email_rename')",
    )
    op.create_check_constraint(
        "ck_google_user_update_destination",
        "google_workspace_user_update_confirmations",
        "(operation = 'profile_update' AND destination_email_key IS NULL) OR "
        "(operation = 'primary_email_rename' AND destination_email_key IS NOT NULL)",
    )
