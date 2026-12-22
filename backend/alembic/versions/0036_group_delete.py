"""allow guarded Google group deletion confirmations (DIR-002.3)

Extends ``google_workspace_group_change_confirmations`` (revision 0035) with the operation
``group_delete``: one digest-only, single-use confirmation per group (``target_key =
group:<immutable id>``, shared with name/description updates so both serialize on the group),
bound to the same customer, connector id + revision, bearer session, Google customer and a state
fingerprint of the deletion evidence. A deletion always references the consumed purpose-scoped
reauthentication grant, like a creation.

Only the operation and reauthentication check constraints change; no column is added. The
downgrade refuses to run while any ``group_delete`` row exists so deletion evidence is never
dropped silently.

Revision ID: 0036_group_delete
Revises: 0035_group_changes
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0036_group_delete"
down_revision: str | None = "0035_group_changes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "google_workspace_group_change_confirmations"
OPERATION = "ck_google_group_change_operation"
REAUTH = "ck_google_group_change_reauth"


def upgrade() -> None:
    op.drop_constraint(OPERATION, TABLE, type_="check")
    op.drop_constraint(REAUTH, TABLE, type_="check")
    op.create_check_constraint(
        OPERATION, TABLE, "operation IN ('group_create','group_update','group_delete')"
    )
    op.create_check_constraint(
        REAUTH,
        TABLE,
        "(operation IN ('group_create','group_delete') AND reauthentication_grant_id IS NOT NULL)"
        " OR (operation = 'group_update' AND reauthentication_grant_id IS NULL)",
    )


def downgrade() -> None:
    bind = op.get_bind()
    evidence_count = bind.execute(
        sa.text(
            f"SELECT count(*) FROM {TABLE} WHERE operation = 'group_delete'"  # noqa: S608
        )
    ).scalar_one()
    if evidence_count:
        raise RuntimeError(
            "Downgrade blocked: retain guarded group-deletion evidence before removing "
            "revision 0036."
        )
    op.drop_constraint(OPERATION, TABLE, type_="check")
    op.drop_constraint(REAUTH, TABLE, type_="check")
    op.create_check_constraint(OPERATION, TABLE, "operation IN ('group_create','group_update')")
    op.create_check_constraint(
        REAUTH,
        TABLE,
        "(operation = 'group_create' AND reauthentication_grant_id IS NOT NULL) OR "
        "(operation = 'group_update' AND reauthentication_grant_id IS NULL)",
    )
