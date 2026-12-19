"""bind Organizational Unit write confirmations to connector revision and session

DIR-003.5 retrofits the three pre-existing OU write families (OU creation, OU description update
and user OU move) with the connector-configuration revision and exact bearer-session binding the
newer guarded families already carry. The columns are additive and nullable: rows issued before
this revision have no binding and the services refuse them at execution, so an unbound approval
can never reach Google. No existing row is rewritten.

The downgrade refuses to run while any row carries a binding, because dropping the columns
would silently turn bound approvals back into unbound ones and discard the evidence.

Revision ID: 0032_orgunit_write_bindings
Revises: 0031_user_delete_undelete
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0032_orgunit_write_bindings"
down_revision: str | None = "0031_user_delete_undelete"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "google_workspace_orgunit_creation_confirmations",
    "google_workspace_orgunit_description_confirmations",
    "google_workspace_user_orgunit_confirmations",
)


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("connector_config_revision", sa.Integer(), nullable=True))
        op.add_column(table, sa.Column("session_binding_digest", sa.String(64), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    for table in TABLES:
        bound = bind.execute(
            sa.text(
                f"SELECT count(*) FROM {table} "  # noqa: S608 - constant table names
                "WHERE connector_config_revision IS NOT NULL "
                "OR session_binding_digest IS NOT NULL"
            )
        ).scalar_one()
        if bound:
            raise RuntimeError(
                "Downgrade blocked: retain bound Organizational Unit write confirmations "
                f"({table}) before removing revision 0032."
            )
    for table in reversed(TABLES):
        op.drop_column(table, "session_binding_digest")
        op.drop_column(table, "connector_config_revision")
