from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import AuditEvent, GoogleWorkspaceUserUpdateConfirmation, User
from app.services.google_workspace_user_delete import UserDeleteAmbiguousError
from app.services.google_workspace_user_lifecycle import EXECUTION_LEASE
from app.services.google_workspace_user_mutation_resolution import (
    TYPED_ACKNOWLEDGEMENT,
    GoogleWorkspaceUserMutationResolutionService,
)
from app.services.google_workspace_user_undelete import UserUndeleteAmbiguousError
from tests.test_customer_data_scoping import (
    add_membership,
    add_user,
    create_customer,
    create_organization,
    login_headers,
)
from tests.test_google_workspace_user_delete import authorize as authorize_delete
from tests.test_google_workspace_user_delete import execute as execute_delete
from tests.test_google_workspace_user_delete import setup_service as delete_setup
from tests.test_google_workspace_user_undelete import authorize as authorize_restore
from tests.test_google_workspace_user_undelete import execute as execute_restore
from tests.test_google_workspace_user_undelete import identity
from tests.test_google_workspace_user_undelete import setup_service as restore_setup

NOT_AVAILABLE = GoogleWorkspaceErrorCode.GOOGLE_USER_MUTATION_RESOLUTION_NOT_AVAILABLE
SETTINGS = SimpleNamespace(google_workspace_recovery_lockdown=False)


def resolution_service(
    db: Session, *, delete: Any = None, restore: Any = None
) -> GoogleWorkspaceUserMutationResolutionService:
    return GoogleWorkspaceUserMutationResolutionService(
        db,
        SETTINGS,  # type: ignore[arg-type]
        delete.service if delete is not None else SimpleNamespace(),  # type: ignore[arg-type]
        restore.service if restore is not None else SimpleNamespace(),  # type: ignore[arg-type]
    )


def unknown_delete(db: Session, responses: list[Any]) -> tuple[Any, UUID]:
    setup = delete_setup(db, [TimeoutError("timeout"), *responses])
    preview = authorize_delete(setup)
    with pytest.raises(UserDeleteAmbiguousError) as raised:
        execute_delete(setup, preview)
    return setup, UUID(raised.value.correlation_id)


def unknown_restore(db: Session) -> tuple[Any, UUID]:
    setup = restore_setup(db, [TimeoutError("timeout")])
    preview = authorize_restore(setup)
    with pytest.raises(UserUndeleteAmbiguousError) as raised:
        execute_restore(setup, preview)
    return setup, UUID(raised.value.correlation_id)


def resolve(service: Any, setup: Any, correlation_id: UUID, actor: User | None = None) -> Any:
    return service.resolve(
        actor=actor or setup.actor,
        organization_id=setup.organization.id,
        correlation_id=correlation_id,
        typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
    )


def row(db: Session) -> GoogleWorkspaceUserUpdateConfirmation:
    db.expire_all()
    return db.query(GoogleWorkspaceUserUpdateConfirmation).one()


def test_platform_admin_closes_unknown_delete_still_active_as_failed(db_session: Session) -> None:
    setup, correlation_id = unknown_delete(db_session, [])
    service = resolution_service(db_session, delete=setup)

    result = resolve(service, setup, correlation_id)

    assert result.operation == "user_delete"
    assert result.previous_status == "unknown"
    assert result.observed_state == "active"
    assert result.final_status == "failed"
    assert result.resolution == "observed_not_applied"
    assert result.resolved_by_original_actor is True
    assert row(db_session).status == "failed"
    assert len(setup.factory.write_calls()) == 1  # only the original, never a retry
    # The target is free again for a fresh, fully authorized review.
    authorize_delete(setup)


def test_platform_admin_closes_unknown_delete_observed_deleted_as_reconciled(
    db_session: Session,
) -> None:
    listing = {
        "users": [
            {
                "id": "user-1",
                "primaryEmail": "casey@example.test",
                "customerId": "C-google-1",
                "deletionTime": datetime.now(UTC).isoformat(),
            }
        ]
    }
    setup, correlation_id = unknown_delete(db_session, [listing])
    setup.lookup.target = None
    service = resolution_service(db_session, delete=setup)

    result = resolve(service, setup, correlation_id)

    assert result.observed_state == "deleted"
    assert result.final_status == "reconciled"
    assert result.resolution == "observed_target_state"
    assert row(db_session).status == "reconciled"
    assert len(setup.factory.write_calls()) == 1


@pytest.mark.parametrize("active", [True, False], ids=["restored", "still-deleted"])
def test_platform_admin_resolves_unknown_restore_by_observation(
    db_session: Session, active: bool
) -> None:
    setup, correlation_id = unknown_restore(db_session)
    if active:
        setup.lookup.active = identity("casey@example.test", "deleted-1")
    service = resolution_service(db_session, restore=setup)

    result = resolve(service, setup, correlation_id)

    assert result.operation == "user_undelete"
    assert result.observed_state == ("active" if active else "deleted")
    assert result.final_status == ("reconciled" if active else "failed")
    assert row(db_session).status == result.final_status
    assert len(setup.factory.write_calls()) == 1


def test_another_platform_admin_can_resolve_without_the_token(db_session: Session) -> None:
    setup, correlation_id = unknown_delete(db_session, [])
    other = User(
        email=f"second-platform-admin-{uuid4().hex}@example.test",
        full_name="Second Platform Admin",
        hashed_password="x",
        role="platform_admin",
        is_active=True,
    )
    db_session.add(other)
    db_session.commit()
    service = resolution_service(db_session, delete=setup)

    result = resolve(service, setup, correlation_id, actor=other)

    assert result.resolved_by_original_actor is False
    assert result.final_status == "failed"


@pytest.mark.parametrize("operation", ["password_reset", "password_change_required"])
def test_unknown_password_change_is_acknowledged_without_observation(
    db_session: Session, operation: str
) -> None:
    setup, correlation_id = unknown_delete(db_session, [])
    confirmation = row(db_session)
    confirmation.operation = operation
    db_session.commit()
    service = resolution_service(db_session)  # no Google services are reachable

    result = resolve(service, setup, correlation_id)

    assert result.operation == operation
    assert result.observed_state is None
    assert result.final_status == "reconciled"
    assert result.resolution == "acknowledged_without_observation"
    assert "without observing or claiming success" in result.message
    assert row(db_session).status == "reconciled"


def test_stale_executing_row_is_resolvable_only_after_the_lease(db_session: Session) -> None:
    setup = delete_setup(db_session, [])
    authorize_delete(setup)
    confirmation = row(db_session)
    confirmation.status = "executing"
    confirmation.consumed_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()
    service = resolution_service(db_session, delete=setup)

    with pytest.raises(GoogleWorkspaceError) as within_lease:
        resolve(service, setup, confirmation.id)
    assert (
        within_lease.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_MUTATION_RESOLUTION_NOT_AVAILABLE
    )
    assert row(db_session).status == "executing"

    confirmation = row(db_session)
    confirmation.consumed_at = datetime.now(UTC) - EXECUTION_LEASE - timedelta(seconds=1)
    db_session.commit()
    result = resolve(service, setup, confirmation.id)

    assert result.previous_status == "executing"
    assert result.final_status == "failed"
    assert setup.factory.write_calls() == []


@pytest.mark.parametrize("status", ["pending", "succeeded", "failed", "reconciled", "rejected"])
def test_resolved_or_live_rows_are_not_resolvable(db_session: Session, status: str) -> None:
    setup = delete_setup(db_session, [])
    authorize_delete(setup)
    confirmation = row(db_session)
    confirmation.status = status
    db_session.commit()
    service = resolution_service(db_session, delete=setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        resolve(service, setup, confirmation.id)

    assert raised.value.code == NOT_AVAILABLE
    assert row(db_session).status == status


def test_profile_update_rows_are_out_of_scope(db_session: Session) -> None:
    setup, correlation_id = unknown_delete(db_session, [])
    confirmation = row(db_session)
    confirmation.operation = "profile_update"
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        resolve(resolution_service(db_session, delete=setup), setup, correlation_id)

    assert raised.value.code == NOT_AVAILABLE
    assert row(db_session).status == "unknown"


def test_correlation_id_of_another_tenant_is_not_resolvable(db_session: Session) -> None:
    first, correlation_id = unknown_delete(db_session, [])
    second = delete_setup(db_session, [])
    service = resolution_service(db_session, delete=second)

    with pytest.raises(GoogleWorkspaceError) as raised:
        resolve(service, second, correlation_id)

    assert raised.value.code == NOT_AVAILABLE
    assert row(db_session).status == "unknown"
    assert second.lookup.by_id_calls == 0  # no observation happened


def test_non_platform_admin_and_wrong_acknowledgement_are_refused(db_session: Session) -> None:
    setup, correlation_id = unknown_delete(db_session, [])
    service = resolution_service(db_session, delete=setup)
    customer_admin = add_user(db_session, f"resolver-{uuid4().hex}@example.test")
    add_membership(
        db_session, customer_admin, str(setup.organization.customer_id), "customer_admin"
    )

    with pytest.raises(GoogleWorkspaceError) as not_platform:
        resolve(service, setup, correlation_id, actor=customer_admin)
    with pytest.raises(GoogleWorkspaceError) as wrong_ack:
        service.resolve(
            actor=setup.actor,
            organization_id=setup.organization.id,
            correlation_id=correlation_id,
            typed_acknowledgement="acknowledge",
        )

    assert (
        not_platform.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_MUTATION_RESOLUTION_PLATFORM_ADMIN_REQUIRED
    )
    assert wrong_ack.value.code == NOT_AVAILABLE
    assert row(db_session).status == "unknown"


def test_observation_failure_leaves_the_row_unresolved(db_session: Session) -> None:
    setup, correlation_id = unknown_delete(db_session, [])

    def broken(**_kwargs: Any) -> Any:
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE)

    setup.lookup.lookup_by_id = broken
    service = resolution_service(db_session, delete=setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        resolve(service, setup, correlation_id)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE
    assert row(db_session).status == "unknown"


# --- API boundary -------------------------------------------------------------------------


def test_resolve_endpoint_audits_resolution_without_identities(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    setup, correlation_id = unknown_delete(db_session, [])
    service = resolution_service(db_session, delete=setup)

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserMutationResolutionService.from_settings",
        return_value=service,
    ):
        response = client.post(
            f"/api/v1/organizations/{setup.organization.id}/google-workspace/users/"
            "unresolved-changes/resolve",
            json={
                "correlation_id": str(correlation_id),
                "typed_acknowledgement": TYPED_ACKNOWLEDGEMENT,
            },
            headers=auth_headers,
        )

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store, max-age=0"
    assert response.json()["final_status"] == "failed"
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.user_change.resolved")
    )
    assert event is not None and event.outcome == "success"
    assert event.object_id == "user-1"
    assert event.metadata_json == {
        "lifecycle_operation": "user_delete",
        "correlation_id": str(correlation_id),
        "previous_state": "unknown",
        "observed_state": "active",
        "final_state": "failed",
        "resolution": "observed_not_applied",
        "resolved_by_original_actor": True,
    }
    assert "casey@example.test" not in str(event.metadata_json)


def test_resolve_endpoint_rejects_unknown_correlation_with_conflict(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    customer = create_customer(client, auth_headers, "Resolve Missing Customer")
    organization = create_organization(client, auth_headers, customer["id"], "Resolve Missing")
    correlation_id = uuid4()
    service = GoogleWorkspaceUserMutationResolutionService(
        db_session,
        SETTINGS,  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
    )

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserMutationResolutionService.from_settings",
        return_value=service,
    ):
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/"
            "unresolved-changes/resolve",
            json={
                "correlation_id": str(correlation_id),
                "typed_acknowledgement": TYPED_ACKNOWLEDGEMENT,
            },
            headers=auth_headers,
        )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "google_user_mutation_resolution_not_available"
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.user_change.resolved")
    )
    assert event is not None and event.outcome == "rejected"
    assert event.object_id == str(correlation_id)


@pytest.mark.parametrize("role", ["customer_admin", "customer_user", "customer_viewer"])
def test_resolve_endpoint_requires_platform_admin(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, role: str
) -> None:
    customer = create_customer(client, auth_headers, f"Resolve RBAC {role}")
    organization = create_organization(client, auth_headers, customer["id"], "Resolve RBAC")
    operator = add_user(db_session, f"resolve-{role}@example.test")
    add_membership(db_session, operator, customer["id"], role)

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserMutationResolutionService.from_settings"
    ) as from_settings:
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/"
            "unresolved-changes/resolve",
            json={"correlation_id": str(uuid4()), "typed_acknowledgement": TYPED_ACKNOWLEDGEMENT},
            headers=login_headers(client, operator.email),
        )

    assert response.status_code == 403
    if role == "customer_admin":
        assert (
            response.json()["detail"]["code"]
            == "google_user_mutation_resolution_platform_admin_required"
        )
    from_settings.assert_not_called()


def test_platform_support_cannot_resolve(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    customer = create_customer(client, auth_headers, "Resolve Support Customer")
    organization = create_organization(client, auth_headers, customer["id"], "Resolve Support")
    support = add_user(db_session, "resolve-support@example.test", role="platform_support")

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserMutationResolutionService.from_settings"
    ) as from_settings:
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/"
            "unresolved-changes/resolve",
            json={"correlation_id": str(uuid4()), "typed_acknowledgement": TYPED_ACKNOWLEDGEMENT},
            headers=login_headers(client, support.email),
        )

    assert response.status_code == 403
    from_settings.assert_not_called()


def test_resolve_endpoint_requires_exact_typed_acknowledgement(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    organization = create_organization(client, auth_headers, None, "Resolve Ack Org")
    response = client.post(
        f"/api/v1/organizations/{organization['id']}/google-workspace/users/"
        "unresolved-changes/resolve",
        json={"correlation_id": str(uuid4()), "typed_acknowledgement": "ok"},
        headers=auth_headers,
    )
    assert response.status_code == 422
