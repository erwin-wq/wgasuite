"""allow guarded user delete/undelete confirmations and lifecycle invalidation

GW-006.3 reuses the existing single-row-per-target user mutation confirmation table so the
established cross-workflow claim, tenant lifecycle invalidation, connection-replacement pending
guard, tenant removal and synthetic-cleanup coverage apply unchanged. Only the operation,
destination and status invariants are widened; no column is added.

The status widening also repairs a latent defect: tenant lifecycle invalidation marks pending
confirmations ``invalidated``, which the original 0026 status constraint rejected for this table.

Revision ID: 0029_user_delete_undelete
Revises: 0028_user_password_lifecycle
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0029_user_delete_undelete"
down_revision: str | None = "0028_user_password_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "google_workspace_user_update_confirmations"
BASE_STATUSES = (
    "'pending','executing','succeeded','failed','unknown','reconciled','rejected','expired'"
)


def _replace_constraints(operations: str, without_destination: str, statuses: str) -> None:
    op.drop_constraint("ck_google_user_update_destination", TABLE, type_="check")
    op.drop_constraint("ck_google_user_update_operation", TABLE, type_="check")
    op.drop_constraint("ck_google_user_update_status", TABLE, type_="check")
    op.create_check_constraint(
        "ck_google_user_update_operation", TABLE, f"operation IN ({operations})"
    )
    op.create_check_constraint(
        "ck_google_user_update_destination",
        TABLE,
        f"(operation IN ({without_destination}) AND destination_email_key IS NULL) OR "
        "(operation IN ('primary_email_rename','user_alias_add','user_alias_remove') "
        "AND destination_email_key IS NOT NULL)",
    )
    op.create_check_constraint("ck_google_user_update_status", TABLE, f"status IN ({statuses})")


def upgrade() -> None:
    _replace_constraints(
        "'profile_update','primary_email_rename','user_alias_add','user_alias_remove',"
        "'password_reset','password_change_required','user_delete','user_undelete'",
        "'profile_update','password_reset','password_change_required','user_delete',"
        "'user_undelete'",
        f"{BASE_STATUSES},'invalidated'",
    )


def downgrade() -> None:
    count = (
        op.get_bind()
        .execute(
            sa.text(
                f"SELECT count(*) FROM {TABLE} "  # noqa: S608 - constant table name
                "WHERE operation IN ('user_delete','user_undelete') OR status = 'invalidated'"
            )
        )
        .scalar_one()
    )
    if count:
        raise RuntimeError(
            "Downgrade blocked: retain user delete/undelete and invalidation evidence before "
            "removing revision 0029."
        )
    _replace_constraints(
        "'profile_update','primary_email_rename','user_alias_add','user_alias_remove',"
        "'password_reset','password_change_required'",
        "'profile_update','password_reset','password_change_required'",
        BASE_STATUSES,
    )
