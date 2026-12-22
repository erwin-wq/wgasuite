"""add guarded user-security write confirmations (DIR-001.5)

One digest-only, single-use confirmation per (organization, user ID, operation, item) for a
guarded ``tokens.delete`` (revoke one connected OAuth app by client ID) or ``asps.delete``
(delete one app-specific password by code ID). Bindings: customer, connector id + configuration
revision, bearer-session digest, the consumed purpose-scoped reauthentication grant, verified
Google customer, immutable user ID + primary email, and a state fingerprint over the user
identity and the exact item state. No token or password material is stored.

The downgrade refuses to run while any row exists so write evidence is never dropped silently.

Revision ID: 0036_user_security_writes
Revises: 0035_group_changes
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0036_user_security_writes"
down_revision: str | None = "0035_group_changes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "google_workspace_user_security_confirmations"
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
        sa.Column("target_google_id", sa.String(64), nullable=False),
        sa.Column("expected_primary_email", sa.String(320), nullable=False),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("item_key", sa.String(512), nullable=False),
        sa.Column("item_claim", sa.String(560), nullable=False),
        sa.Column("item_label", sa.String(512), nullable=True),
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
            name="ck_google_user_security_status",
        ),
        sa.CheckConstraint(
            "operation IN ('oauth_app_revoke','app_password_delete')",
            name="ck_google_user_security_operation",
        ),
        sa.CheckConstraint("item_key <> ''", name="ck_google_user_security_item"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "target_google_id",
            "operation",
            "item_claim",
            name="uq_google_user_security_item",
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
            "Downgrade blocked: retain guarded user-security write evidence before removing "
            "revision 0036."
        )
    for column in reversed(INDEXED_COLUMNS):
        op.drop_index(op.f(f"ix_{TABLE}_{column}"), table_name=TABLE)
    op.drop_table(TABLE)
