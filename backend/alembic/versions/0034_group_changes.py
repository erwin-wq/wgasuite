"""add guarded Google group create/update confirmations (DIR-002.2)

One digest-only, single-use confirmation per (organization, target key) for a guarded
``groups.insert`` (``target_key = email:<address>``) or a name/description-only ``groups.patch``
(``target_key = group:<immutable id>``). Bindings: customer, connector id + configuration
revision, bearer-session digest, verified Google customer, address/group, requested-intent digest,
target-state digest and a state fingerprint. Creation also references the consumed
purpose-scoped reauthentication grant. Only digests of names/descriptions are stored.

The downgrade refuses to run while any row exists so group-change evidence is never dropped
silently.

Revision ID: 0034_group_changes
Revises: 0033_license_changes
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0034_group_changes"
down_revision: str | None = "0033_license_changes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "google_workspace_group_change_confirmations"
INDEXED_COLUMNS = (
    "organization_id",
    "customer_id",
    "connector_config_id",
    "actor_user_id",
    "reauthentication_grant_id",
    "group_email_key",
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
        sa.Column("reauthentication_grant_id", sa.Uuid(), nullable=True),
        sa.Column("google_customer_id", sa.String(255), nullable=False),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("target_key", sa.String(300), nullable=False),
        sa.Column("group_google_id", sa.String(255), nullable=True),
        sa.Column("group_email_key", sa.String(254), nullable=False),
        sa.Column("requested_changes_digest", sa.String(64), nullable=False),
        sa.Column("target_state_digest", sa.String(64), nullable=False),
        sa.Column("previous_state_digest", sa.String(64), nullable=True),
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
            "operation IN ('group_create','group_update')",
            name="ck_google_group_change_operation",
        ),
        sa.CheckConstraint(
            "status IN ('pending','executing','succeeded','failed','unknown','reconciled',"
            "'rejected','expired','invalidated')",
            name="ck_google_group_change_status",
        ),
        sa.CheckConstraint(
            "(operation = 'group_create' AND reauthentication_grant_id IS NOT NULL) OR "
            "(operation = 'group_update' AND reauthentication_grant_id IS NULL)",
            name="ck_google_group_change_reauth",
        ),
        sa.CheckConstraint(
            "operation = 'group_create' OR group_google_id IS NOT NULL",
            name="ck_google_group_change_target",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "target_key", name="uq_google_group_change_target"),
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
            "Downgrade blocked: retain guarded group-change evidence before removing revision 0034."
        )
    for column in reversed(INDEXED_COLUMNS):
        op.drop_index(op.f(f"ix_{TABLE}_{column}"), table_name=TABLE)
    op.drop_table(TABLE)
