"""add guarded permanent Workspace tenant removal

Revision ID: 0024_tenant_removal
Revises: 0023_tenant_lifecycle_ops
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0024_tenant_removal"
down_revision: str | None = "0023_tenant_lifecycle_ops"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "workspace_installation_identities",
        sa.Column("singleton_key", sa.String(32), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("singleton_key"),
    )
    op.execute(
        "INSERT INTO workspace_installation_identities "
        "(id, singleton_key, created_at, updated_at) VALUES "
        "('5bcaf7dd-0b66-4d10-9b2b-61d9504456c8', 'primary', now(), now())"
    )
    op.create_table(
        "historical_organization_anchors",
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("original_organization_id", sa.Uuid(), nullable=False),
        sa.Column("original_name", sa.String(255), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("original_organization_id"),
    )
    op.create_index(
        "ix_historical_organization_anchors_customer_id",
        "historical_organization_anchors",
        ["customer_id"],
    )
    op.create_index(
        "ix_historical_organization_anchors_original_organization_id",
        "historical_organization_anchors",
        ["original_organization_id"],
    )
    op.execute(
        "INSERT INTO historical_organization_anchors "
        "(id, customer_id, original_organization_id, original_name, created_at, updated_at) "
        "SELECT id, customer_id, id, name, now(), now() FROM organizations "
        "WHERE customer_id IS NOT NULL"
    )
    op.create_table(
        "workspace_tenant_identity_reservations",
        sa.Column("google_customer_id", sa.String(255), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("historical_organization_id", sa.Uuid(), nullable=False),
        sa.Column("active_connector_id", sa.Uuid(), nullable=True),
        sa.Column("state", sa.String(24), server_default="claimed", nullable=False),
        sa.Column("reservation_revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["historical_organization_id"],
            ["historical_organization_anchors.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["active_connector_id"], ["connector_configs.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("google_customer_id"),
    )
    identity_index_names = {
        "google_customer_id": "ix_tenant_identity_reservation_google_customer",
        "customer_id": "ix_tenant_identity_reservation_customer",
        "historical_organization_id": "ix_tenant_identity_reservation_history",
        "active_connector_id": "ix_tenant_identity_reservation_connector",
    }
    for column, index_name in identity_index_names.items():
        op.create_index(
            index_name,
            "workspace_tenant_identity_reservations",
            [column],
        )
    # PostgreSQL provides gen_random_uuid in the supported image. Only verified
    # identities are reserved.
    op.execute(
        "INSERT INTO workspace_tenant_identity_reservations "
        "(id, google_customer_id, customer_id, historical_organization_id, "
        "active_connector_id, state, reservation_revision, last_claimed_at, "
        "created_at, updated_at) "
        "SELECT gen_random_uuid(), c.google_customer_id, o.customer_id, o.id, c.id, "
        "'claimed', 1, now(), now(), now() "
        "FROM connector_configs c JOIN organizations o ON o.id=c.organization_id "
        "WHERE c.google_customer_id IS NOT NULL AND c.identity_verification_status='verified'"
    )
    op.create_table(
        "workspace_tenant_reauthentication_grants",
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(80), nullable=False),
        sa.Column("token_digest", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_digest"),
    )
    op.create_index(
        "ix_workspace_tenant_reauthentication_grants_actor_user_id",
        "workspace_tenant_reauthentication_grants",
        ["actor_user_id"],
    )
    op.create_index(
        "ix_workspace_tenant_reauthentication_grants_expires_at",
        "workspace_tenant_reauthentication_grants",
        ["expires_at"],
    )
    op.create_table(
        "workspace_tenant_removal_plans",
        sa.Column("connector_config_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("variant", sa.String(32), nullable=False),
        sa.Column("status", sa.String(24), server_default="planned", nullable=False),
        sa.Column("manifest_json", sa.JSON(), nullable=False),
        sa.Column("manifest_digest", sa.String(64), nullable=False),
        sa.Column("retention_policy_version", sa.String(32), nullable=False),
        sa.Column("approval_policy_version", sa.String(32), nullable=False),
        sa.Column("required_approvals", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["connector_config_id"], ["connector_configs.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["installation_id"], ["workspace_installation_identities.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("manifest_digest"),
    )
    for column in (
        "connector_config_id",
        "customer_id",
        "organization_id",
        "actor_user_id",
        "manifest_digest",
        "expires_at",
    ):
        op.create_index(
            f"ix_workspace_tenant_removal_plans_{column}",
            "workspace_tenant_removal_plans",
            [column],
        )
    op.create_table(
        "workspace_tenant_removal_approvals",
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("manifest_digest", sa.String(64), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("reauthentication_grant_id", sa.Uuid(), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["plan_id"], ["workspace_tenant_removal_plans.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["reauthentication_grant_id"],
            ["workspace_tenant_reauthentication_grants.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "plan_id", "actor_user_id", name="uq_workspace_tenant_removal_approval_actor"
        ),
    )
    for column in ("plan_id", "manifest_digest", "actor_user_id"):
        op.create_index(
            f"ix_workspace_tenant_removal_approvals_{column}",
            "workspace_tenant_removal_approvals",
            [column],
        )
    op.create_table(
        "workspace_tenant_removal_receipts",
        sa.Column("idempotency_key", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("manifest_digest", sa.String(64), nullable=False),
        sa.Column("variant", sa.String(32), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("original_organization_id", sa.Uuid(), nullable=False),
        sa.Column("original_connector_config_id", sa.Uuid(), nullable=False),
        sa.Column("historical_organization_id", sa.Uuid(), nullable=False),
        sa.Column("identity_reservation_id", sa.Uuid(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("cleanup_status", sa.String(24), nullable=False),
        sa.Column("removed_counts_json", sa.JSON(), nullable=False),
        sa.Column("retained_counts_json", sa.JSON(), nullable=False),
        sa.Column(
            "external_revocation_performed", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column("failure_code", sa.String(80), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["historical_organization_id"],
            ["historical_organization_anchors.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["identity_reservation_id"],
            ["workspace_tenant_identity_reservations.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key"),
        sa.UniqueConstraint("plan_id"),
        sa.UniqueConstraint("manifest_digest"),
    )
    receipt_index_names = {
        "idempotency_key": "ix_tenant_removal_receipt_idempotency",
        "customer_id": "ix_tenant_removal_receipt_customer",
        "original_organization_id": "ix_tenant_removal_receipt_original_org",
        "original_connector_config_id": "ix_tenant_removal_receipt_original_connector",
        "historical_organization_id": "ix_tenant_removal_receipt_history",
        "actor_user_id": "ix_tenant_removal_receipt_actor",
    }
    for column, index_name in receipt_index_names.items():
        op.create_index(
            index_name,
            "workspace_tenant_removal_receipts",
            [column],
        )
    op.create_table(
        "historical_workspace_mutation_evidence",
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("historical_organization_id", sa.Uuid(), nullable=False),
        sa.Column("source_type", sa.String(120), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(64), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("evidence_json", sa.JSON(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["historical_organization_id"],
            ["historical_organization_anchors.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_id"),
    )
    op.create_index(
        "ix_historical_workspace_mutation_evidence_customer_id",
        "historical_workspace_mutation_evidence",
        ["customer_id"],
    )
    op.create_index(
        "ix_historical_mutation_evidence_organization",
        "historical_workspace_mutation_evidence",
        ["historical_organization_id"],
    )

    for table in ("assessments", "assets"):
        op.add_column(table, sa.Column("historical_organization_id", sa.Uuid(), nullable=True))
        op.create_index(
            f"ix_{table}_historical_organization_id", table, ["historical_organization_id"]
        )
        op.create_foreign_key(
            f"fk_{table}_historical_organization",
            table,
            "historical_organization_anchors",
            ["historical_organization_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        op.execute(f"UPDATE {table} SET historical_organization_id=organization_id")
        op.alter_column(table, "historical_organization_id", nullable=False)
        op.drop_constraint(f"{table}_organization_id_fkey", table, type_="foreignkey")
        op.create_foreign_key(
            f"fk_{table}_live_organization",
            table,
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="SET NULL",
        )
        op.alter_column(table, "organization_id", nullable=True)

    op.add_column(
        "workspace_credential_cleanup_jobs",
        sa.Column("removal_receipt_id", sa.Uuid(), nullable=True),
    )
    op.create_index(
        "ix_workspace_credential_cleanup_jobs_removal_receipt_id",
        "workspace_credential_cleanup_jobs",
        ["removal_receipt_id"],
    )
    op.create_foreign_key(
        "fk_workspace_cleanup_removal_receipt",
        "workspace_credential_cleanup_jobs",
        "workspace_tenant_removal_receipts",
        ["removal_receipt_id"],
        ["id"],
        ondelete="CASCADE",
    )
    for column, target in (
        ("connector_config_id", "connector_configs"),
        ("organization_id", "organizations"),
        ("lifecycle_operation_id", "workspace_tenant_lifecycle_operations"),
        ("candidate_id", "workspace_connection_candidates"),
    ):
        constraint = (
            "fk_workspace_cleanup_lifecycle_operation"
            if column == "lifecycle_operation_id"
            else f"workspace_credential_cleanup_jobs_{column}_fkey"
        )
        op.drop_constraint(constraint, "workspace_credential_cleanup_jobs", type_="foreignkey")
        op.create_foreign_key(
            f"fk_workspace_cleanup_{column}_survives_removal",
            "workspace_credential_cleanup_jobs",
            target,
            [column],
            ["id"],
            ondelete="SET NULL",
        )
        op.alter_column("workspace_credential_cleanup_jobs", column, nullable=True)


def downgrade() -> None:
    connection = op.get_bind()
    receipts = connection.scalar(sa.text("SELECT count(*) FROM workspace_tenant_removal_receipts"))
    removed_anchors = connection.scalar(
        sa.text("SELECT count(*) FROM historical_organization_anchors WHERE removed_at IS NOT NULL")
    )
    if receipts or removed_anchors:
        raise RuntimeError(
            "Cannot downgrade after permanent removal; preserve receipts and historical ownership."
        )

    for column in (
        "connector_config_id",
        "organization_id",
        "lifecycle_operation_id",
        "candidate_id",
    ):
        op.drop_constraint(
            f"fk_workspace_cleanup_{column}_survives_removal",
            "workspace_credential_cleanup_jobs",
            type_="foreignkey",
        )
    op.create_foreign_key(
        "workspace_credential_cleanup_jobs_connector_config_id_fkey",
        "workspace_credential_cleanup_jobs",
        "connector_configs",
        ["connector_config_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "workspace_credential_cleanup_jobs_organization_id_fkey",
        "workspace_credential_cleanup_jobs",
        "organizations",
        ["organization_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_workspace_cleanup_lifecycle_operation",
        "workspace_credential_cleanup_jobs",
        "workspace_tenant_lifecycle_operations",
        ["lifecycle_operation_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "workspace_credential_cleanup_jobs_candidate_id_fkey",
        "workspace_credential_cleanup_jobs",
        "workspace_connection_candidates",
        ["candidate_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.alter_column("workspace_credential_cleanup_jobs", "connector_config_id", nullable=False)
    op.alter_column("workspace_credential_cleanup_jobs", "organization_id", nullable=False)
    op.drop_constraint(
        "fk_workspace_cleanup_removal_receipt",
        "workspace_credential_cleanup_jobs",
        type_="foreignkey",
    )
    op.drop_index(
        "ix_workspace_credential_cleanup_jobs_removal_receipt_id",
        table_name="workspace_credential_cleanup_jobs",
    )
    op.drop_column("workspace_credential_cleanup_jobs", "removal_receipt_id")

    for table in ("assets", "assessments"):
        op.execute(
            f"UPDATE {table} SET organization_id=historical_organization_id "
            "WHERE organization_id IS NULL"
        )
        op.alter_column(table, "organization_id", nullable=False)
        op.drop_constraint(f"fk_{table}_live_organization", table, type_="foreignkey")
        op.create_foreign_key(
            f"{table}_organization_id_fkey",
            table,
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.drop_constraint(f"fk_{table}_historical_organization", table, type_="foreignkey")
        op.drop_index(f"ix_{table}_historical_organization_id", table_name=table)
        op.drop_column(table, "historical_organization_id")

    op.drop_table("historical_workspace_mutation_evidence")
    op.drop_table("workspace_tenant_removal_approvals")
    op.drop_table("workspace_tenant_reauthentication_grants")
    op.drop_table("workspace_tenant_removal_plans")
    op.drop_table("workspace_tenant_removal_receipts")
    op.drop_table("workspace_tenant_identity_reservations")
    op.drop_table("historical_organization_anchors")
    op.drop_table("workspace_installation_identities")
