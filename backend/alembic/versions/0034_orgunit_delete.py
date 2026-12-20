"""add guarded single Organizational Unit delete confirmations (DIR-003.7)

One digest-only, single-use confirmation per (organization, target OU ID) for a guarded
``orgunits.delete``. Bindings: customer, connector id + configuration revision, bearer-session
digest, the consumed purpose-scoped reauthentication grant, verified Google customer, immutable
OU ID + name + path + parent, and a state fingerprint over the OU identity and the emptiness
evidence (users, child OUs, ChromeOS devices, OU-scoped admin role assignments).

The downgrade refuses to run while any row exists so OU delete evidence is never dropped
silently.

Revision ID: 0034_orgunit_delete
Revises: 0033_license_changes
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0034_orgunit_delete"
down_revision: str | None = "0033_license_changes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "google_workspace_orgunit_delete_confirmations"
INDEXED_COLUMNS = (
    "organization_id",
    "customer_id",
    "connector_config_id",
    "actor_user_id",
    "reauthentication_grant_id",
)


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("connector_config_id", sa.Uuid(), nullable=False),
        sa.Column("connector_config_revision", sa.Integer(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("session_binding_digest", sa.String(64), nullable=False),
        sa.Column("reauthentication_grant_id", sa.Uuid(), nullable=False),
        sa.Column("google_customer_id", sa.String(255), nullable=False),
        sa.Column("target_org_unit_id", sa.String(256), nullable=False),
        sa.Column("target_name", sa.String(255), nullable=False),
        sa.Column("target_path", sa.String(1024), nullable=False),
        sa.Column("parent_org_unit_id", sa.String(256), nullable=False),
        sa.Column("parent_path", sa.String(1024), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["reauthentication_grant_id"],
            ["workspace_tenant_reauthentication_grants.id"],
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('pending','executing','succeeded','failed','unknown','reconciled',"
            "'rejected','expired','invalidated')",
            name="ck_google_orgunit_delete_status",
        ),
        sa.CheckConstraint(
            "target_path <> '/' AND parent_org_unit_id <> ''",
            name="ck_google_orgunit_delete_target",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id", "target_org_unit_id", name="uq_google_orgunit_delete_target"
        ),
        sa.UniqueConstraint("token_digest"),
    )
    for column in INDEXED_COLUMNS:
        op.create_index(op.f(f"ix_{TABLE}_{column}"), TABLE, [column])


def downgrade() -> None:
    bind = op.get_bind()
    evidence_count = bind.execute(
        sa.text(f"SELECT count(*) FROM {TABLE}")  # noqa: S608 - constant table name
    ).scalar_one()
    if evidence_count:
        raise RuntimeError(
            "Downgrade blocked: retain guarded Organizational Unit delete evidence before "
            "removing revision 0034."
        )
    for column in reversed(INDEXED_COLUMNS):
        op.drop_index(op.f(f"ix_{TABLE}_{column}"), table_name=TABLE)
    op.drop_table(TABLE)
