"""add guarded single-user license change confirmations (LIC-001.2)

One digest-only, single-use confirmation per (organization, target user) for a guarded
``licenseAssignments`` insert (assign), patch (reassign within one product) or delete (remove).
Bindings: customer, connector id + configuration revision, bearer-session digest, verified Google
customer, immutable target id + primary email, product/SKU(s), requested-intent digest and a
state fingerprint of the user's observed assignments for the product. Remove and reassign also
reference the consumed purpose-scoped reauthentication grant.

The downgrade refuses to run while any row exists so license-change evidence is never dropped
silently.

Revision ID: 0033_license_changes
Revises: 0032_orgunit_write_bindings
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0033_license_changes"
down_revision: str | None = "0032_orgunit_write_bindings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "google_workspace_license_change_confirmations"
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
        sa.Column("reauthentication_grant_id", sa.Uuid(), nullable=True),
        sa.Column("google_customer_id", sa.String(255), nullable=False),
        sa.Column("target_google_id", sa.String(255), nullable=False),
        sa.Column("expected_primary_email", sa.String(254), nullable=False),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("product_id", sa.String(100), nullable=False),
        sa.Column("sku_id", sa.String(100), nullable=False),
        sa.Column("new_sku_id", sa.String(100), nullable=True),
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
        sa.ForeignKeyConstraint(
            ["reauthentication_grant_id"],
            ["workspace_tenant_reauthentication_grants.id"],
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "operation IN ('license_assign','license_reassign','license_remove')",
            name="ck_google_license_change_operation",
        ),
        sa.CheckConstraint(
            "status IN ('pending','executing','succeeded','failed','unknown','reconciled',"
            "'rejected','expired','invalidated')",
            name="ck_google_license_change_status",
        ),
        sa.CheckConstraint(
            "(operation = 'license_reassign' AND new_sku_id IS NOT NULL AND new_sku_id <> sku_id) "
            "OR (operation IN ('license_assign','license_remove') AND new_sku_id IS NULL)",
            name="ck_google_license_change_destination",
        ),
        sa.CheckConstraint(
            "(operation = 'license_assign' AND reauthentication_grant_id IS NULL) OR "
            "(operation IN ('license_reassign','license_remove') "
            "AND reauthentication_grant_id IS NOT NULL)",
            name="ck_google_license_change_reauth",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id", "target_google_id", name="uq_google_license_change_target"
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
            "Downgrade blocked: retain guarded license-change evidence before removing "
            "revision 0033."
        )
    for column in reversed(INDEXED_COLUMNS):
        op.drop_index(op.f(f"ix_{TABLE}_{column}"), table_name=TABLE)
    op.drop_table(TABLE)
