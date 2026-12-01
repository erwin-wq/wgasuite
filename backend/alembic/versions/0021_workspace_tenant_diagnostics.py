"""extend revision-bound Workspace capability evidence

Revision ID: 0021_workspace_tenant_diagnostics
Revises: 0020_workspace_tenant_onboarding
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0021_tenant_diagnostics"
down_revision: str | None = "0020_workspace_tenant_onboarding"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for column in (
        sa.Column("error_category", sa.String(32), nullable=True),
        sa.Column("google_reason", sa.String(80), nullable=True),
        sa.Column("result_message", sa.Text(), nullable=True),
        sa.Column("last_successful_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("probe_contract_version", sa.String(64), nullable=True),
        sa.Column("api_method", sa.String(160), nullable=True),
        sa.Column("required_scope", sa.String(512), nullable=True),
        sa.Column("request_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("verification_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("active_run_id", sa.Uuid(), nullable=True),
    ):
        op.add_column("google_workspace_capability_evidence", column)

    # MT-002.2 used a probe-specific key for the same canonical users-read capability.
    op.execute(
        """
        DELETE FROM google_workspace_capability_evidence legacy
        WHERE legacy.capability_key = 'directory.users.get.delegated_admin'
          AND EXISTS (
              SELECT 1
              FROM google_workspace_capability_evidence canonical
              WHERE canonical.connector_config_id = legacy.connector_config_id
                AND canonical.capability_key = 'directory.users.read'
          )
        """
    )
    op.execute(
        """
        UPDATE google_workspace_capability_evidence
        SET capability_key = 'directory.users.read',
            probe_contract_version = COALESCE(probe_contract_version, 'users-read-v1'),
            api_method = COALESCE(api_method, 'admin.directory_v1.users.get'),
            required_scope = COALESCE(
                required_scope,
                'https://www.googleapis.com/auth/admin.directory.user.readonly'
            ),
            last_successful_at = CASE
                WHEN status = 'verified' THEN COALESCE(last_successful_at, checked_at)
                ELSE last_successful_at
            END,
            last_failed_at = CASE
                WHEN status = 'failed' THEN COALESCE(last_failed_at, checked_at)
                ELSE last_failed_at
            END
        WHERE capability_key = 'directory.users.get.delegated_admin'
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE google_workspace_capability_evidence
        SET capability_key = 'directory.users.get.delegated_admin'
        WHERE capability_key = 'directory.users.read'
        """
    )
    for column in (
        "active_run_id",
        "verification_started_at",
        "request_count",
        "required_scope",
        "api_method",
        "probe_contract_version",
        "last_failed_at",
        "last_successful_at",
        "result_message",
        "google_reason",
        "error_category",
    ):
        op.drop_column("google_workspace_capability_evidence", column)
