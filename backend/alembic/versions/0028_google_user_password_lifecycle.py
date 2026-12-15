"""extend guarded user updates with secret-safe password lifecycle

Revision ID: 0028_google_user_password_lifecycle
Revises: 0027_google_user_alias_lifecycle
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0028_google_user_password_lifecycle"
down_revision: str | None = "0027_google_user_alias_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for column in (
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("organization_id", sa.Uuid(), nullable=True),
        sa.Column("connector_config_id", sa.Uuid(), nullable=True),
        sa.Column("connector_config_revision", sa.Integer(), nullable=True),
        sa.Column("target_google_id", sa.String(length=255), nullable=True),
        sa.Column("operation", sa.String(length=40), nullable=True),
        sa.Column("session_binding_digest", sa.String(length=64), nullable=True),
    ):
        op.add_column("workspace_tenant_reauthentication_grants", column)
    op.create_foreign_key(
        "fk_workspace_reauth_customer",
        "workspace_tenant_reauthentication_grants",
        "customers",
        ["customer_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_workspace_reauth_connector",
        "workspace_tenant_reauthentication_grants",
        "connector_configs",
        ["connector_config_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_workspace_reauth_organization",
        "workspace_tenant_reauthentication_grants",
        "organizations",
        ["organization_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.add_column(
        "google_workspace_user_update_confirmations",
        sa.Column("reauthentication_grant_id", sa.Uuid(), nullable=True),
    )
    op.create_index(
        op.f("ix_google_workspace_user_update_confirmations_reauthentication_grant_id"),
        "google_workspace_user_update_confirmations",
        ["reauthentication_grant_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_google_user_update_reauthentication_grant",
        "google_workspace_user_update_confirmations",
        "workspace_tenant_reauthentication_grants",
        ["reauthentication_grant_id"],
        ["id"],
        ondelete="RESTRICT",
    )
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
        "'user_alias_remove','password_reset','password_change_required')",
    )
    op.create_check_constraint(
        "ck_google_user_update_destination",
        "google_workspace_user_update_confirmations",
        "(operation IN ('profile_update','password_reset','password_change_required') "
        "AND destination_email_key IS NULL) OR "
        "(operation IN ('primary_email_rename','user_alias_add','user_alias_remove') "
        "AND destination_email_key IS NOT NULL)",
    )


def downgrade() -> None:
    bind = op.get_bind()
    count = bind.execute(
        sa.text(
            "SELECT count(*) FROM google_workspace_user_update_confirmations "
            "WHERE operation IN ('password_reset','password_change_required')"
        )
    ).scalar_one()
    if count:
        raise RuntimeError(
            "Downgrade blocked: retain password-operation evidence before removing revision 0028."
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
    op.drop_constraint(
        "fk_google_user_update_reauthentication_grant",
        "google_workspace_user_update_confirmations",
        type_="foreignkey",
    )
    op.drop_index(
        op.f("ix_google_workspace_user_update_confirmations_reauthentication_grant_id"),
        table_name="google_workspace_user_update_confirmations",
    )
    op.drop_column("google_workspace_user_update_confirmations", "reauthentication_grant_id")
    op.drop_constraint(
        "fk_workspace_reauth_connector",
        "workspace_tenant_reauthentication_grants",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_workspace_reauth_organization",
        "workspace_tenant_reauthentication_grants",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_workspace_reauth_customer",
        "workspace_tenant_reauthentication_grants",
        type_="foreignkey",
    )
    for name in (
        "session_binding_digest",
        "operation",
        "target_google_id",
        "connector_config_revision",
        "connector_config_id",
        "organization_id",
        "customer_id",
    ):
        op.drop_column("workspace_tenant_reauthentication_grants", name)
