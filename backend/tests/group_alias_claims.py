"""Shared group-alias claim fixture for cross-workflow address-claim tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.models import ConnectorConfig, GoogleWorkspaceGroupAliasConfirmation


def group_alias_claim(
    *,
    organization_id: UUID,
    customer_id: UUID,
    connector: ConnectorConfig,
    actor_id: UUID,
    address: str,
    status: str = "pending",
    expires_at: datetime | None = None,
) -> GoogleWorkspaceGroupAliasConfirmation:
    """A group-alias confirmation that may claim ``address`` for other workflows' tests."""

    return GoogleWorkspaceGroupAliasConfirmation(
        organization_id=organization_id,
        customer_id=customer_id,
        connector_config_id=connector.id,
        connector_config_revision=connector.connection_config_revision,
        actor_user_id=actor_id,
        session_binding_digest="group-alias-claim-session",
        google_customer_id="customer-google-1",
        group_google_id="group-claim",
        expected_group_email="claim@example.test",
        alias_key=address,
        operation="group_alias_add",
        requested_changes_digest="d" * 64,
        state_fingerprint="e" * 64,
        token_digest="8" * 64,
        status=status,
        expires_at=expires_at or datetime.now(UTC) + timedelta(minutes=5),
    )
