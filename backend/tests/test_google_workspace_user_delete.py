from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError
from httplib2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_credentials import (
    DIRECTORY_USER_READONLY_SCOPE,
    DIRECTORY_USER_WRITE_SCOPE,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import (
    AuditEvent,
    ConnectorConfig,
    GoogleWorkspaceUserStatusConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_admin_roles import (
    WorkspaceAdminPrincipal,
    WorkspaceAdminRole,
    WorkspaceRoleAssignment,
    WorkspaceRolePrivilege,
    WorkspaceUserRoleAssignment,
    WorkspaceUserRoleAssignmentInventory,
)
from app.services.google_workspace_deleted_users import GoogleWorkspaceDeletedUsers
from app.services.google_workspace_mutation_safety import BoundedReconciliationWindow
from app.services.google_workspace_user_delete import (
    GoogleWorkspaceUserDeleteService,
    UserDeleteAmbiguousError,
    UserDeletePreview,
    UserDeleteResult,
)
from app.services.google_workspace_user_lifecycle import EXECUTION_LEASE
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService
from tests.conftest import DEMO_PASSWORD
from tests.test_customer_data_scoping import (
    add_membership,
    add_user,
    create_customer,
    create_organization,
    login_headers,
)
from tests.test_google_workspace_connection import create_connector

TARGET_EMAIL = "casey@example.test"
SESSION = "session-binding"


def identity(email: str, user_id: str, *, admin: bool = False) -> GoogleWorkspaceUserLookupResult:
    return GoogleWorkspaceUserLookupResult(
        id=user_id,
        customer_id="C-google-1",
        full_name="Example User",
        primary_email=email,
        aliases=["alias@example.test"] if not admin else [],
        non_editable_aliases=[],
        suspended=True,
        archived=False,
        org_unit_path="/Leavers",
        is_mailbox_setup=True,
        matched_by="immutable_id",
        is_super_admin=admin,
        is_delegated_admin=False,
        is_guest_user=False,
    )


class FakeLookup:
    def __init__(self) -> None:
        self.admin = identity("admin@example.com", "admin-1", admin=True)
        self.target: GoogleWorkspaceUserLookupResult | None = identity(TARGET_EMAIL, "user-1")
        self.by_id_calls = 0

    def lookup_by_id(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        self.by_id_calls += 1
        if self.target is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND)
        assert kwargs["user_id"] == self.target.id
        return self.target

    def lookup(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        assert kwargs["email"].casefold() == self.admin.primary_email
        return self.admin


def role_assignment(
    admin: GoogleWorkspaceUserLookupResult,
    privileges: tuple[str, ...],
    *,
    super_admin: bool = False,
    scope: str = "CUSTOMER",
) -> WorkspaceUserRoleAssignment:
    role = WorkspaceAdminRole(
        role_id="role-1",
        name="User lifecycle administrator",
        description=None,
        is_system_role=False,
        is_super_admin_role=super_admin,
        privileges=tuple(WorkspaceRolePrivilege("directory", name) for name in privileges),
    )
    return WorkspaceUserRoleAssignment(
        assignment=WorkspaceRoleAssignment(
            assignment_id="assignment-1",
            role_id=role.role_id,
            assigned_to=admin.id,
            assignee_type="USER",
            scope_type=scope,
            org_unit_id=None,
            condition=None,
        ),
        role=role,
        provenance="DIRECT",
        principal=WorkspaceAdminPrincipal(
            outcome="verified",
            identity_type="USER",
            principal_id=admin.id,
            primary_email=admin.primary_email,
        ),
    )


class FakeRoles:
    def __init__(self, lookup: FakeLookup) -> None:
        self.lookup = lookup
        self.admin_assignments: tuple[WorkspaceUserRoleAssignment, ...] = (
            role_assignment(lookup.admin, ("USERS_DELETE", "USERS_RETRIEVE")),
        )
        self.target_assignments: tuple[WorkspaceUserRoleAssignment, ...] = ()

    def list_user_assignments(self, **kwargs: Any) -> WorkspaceUserRoleAssignmentInventory:
        if kwargs["user_id"] == self.lookup.admin.id:
            return WorkspaceUserRoleAssignmentInventory(self.lookup.admin, self.admin_assignments)
        assert self.lookup.target is not None
        return WorkspaceUserRoleAssignmentInventory(self.lookup.target, self.target_assignments)


class FakeRequest:
    def __init__(self, client: FakeClient) -> None:
        self.client = client

    def execute(self, **kwargs: Any) -> Any:
        self.client.calls[-1]["execute_kwargs"] = kwargs
        if isinstance(self.client.response, Exception):
            raise self.client.response
        return self.client.response


class FakeUsers:
    def __init__(self, client: FakeClient) -> None:
        self.client = client

    def delete(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "delete", "kwargs": kwargs})
        return FakeRequest(self.client)

    def list(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "list", "kwargs": kwargs})
        return FakeRequest(self.client)

    def undelete(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "undelete", "kwargs": kwargs})
        return FakeRequest(self.client)


class FakeClient:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    def users(self) -> FakeUsers:
        return FakeUsers(self)

    def close(self) -> None:
        self.closed = True


class FakeFactory:
    def __init__(self, responses: list[Any]) -> None:
        self.clients = [FakeClient(response) for response in responses]
        self.used: list[FakeClient] = []
        self.calls: list[dict[str, Any]] = []

    def for_directory_users(self, **kwargs: Any) -> FakeClient:
        self.calls.append(kwargs)
        if not self.clients:
            raise AssertionError("unexpected Google client construction")
        client = self.clients.pop(0)
        self.used.append(client)
        return client

    def write_calls(self) -> list[dict[str, Any]]:
        return [
            call
            for client in self.used
            for call in client.calls
            if call["method"] in {"delete", "undelete", "update", "insert"}
        ]


@dataclass
class Setup:
    service: GoogleWorkspaceUserDeleteService
    factory: FakeFactory
    lookup: FakeLookup
    roles: FakeRoles
    actor: Any
    organization: Any
    connector: ConnectorConfig


def setup_service(db: Session, responses: list[Any]) -> Setup:
    connector, actor = create_connector(db)
    connector.service_account_email = "svc@project.iam.gserviceaccount.com"
    db.commit()
    lookup = FakeLookup()
    roles = FakeRoles(lookup)
    factory = FakeFactory(responses)
    updates = GoogleWorkspaceUserUpdateService(
        db,
        factory,
        lookup,
        SimpleNamespace(),
        roles,  # type: ignore[arg-type]
    )
    deleted = GoogleWorkspaceDeletedUsers(db, factory, lookup)  # type: ignore[arg-type]
    service = GoogleWorkspaceUserDeleteService(
        db,
        updates,
        deleted,
        SimpleNamespace(
            google_workspace_recovery_lockdown=False,
            workspace_tenant_removal_reauthentication_minutes=5,
        ),  # type: ignore[arg-type]
        reconciliation_window=BoundedReconciliationWindow(
            poll_delays=(0.0,), sleeper=lambda _seconds: None
        ),
    )
    return Setup(service, factory, lookup, roles, actor, connector.organization, connector)


def reauthenticate(setup: Setup, *, session: str = SESSION) -> str:
    return setup.service.reauthenticate(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        password=DEMO_PASSWORD,
        session_binding=session,
    ).reauthentication_token


def authorize(setup: Setup, *, session: str = SESSION) -> UserDeletePreview:
    token = reauthenticate(setup, session=session)
    return setup.service.preview(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        reason="offboarding",
        data_impact_acknowledged=True,
        reauthentication_token=token,
        session_binding=session,
    )


def execute(
    setup: Setup,
    preview: UserDeletePreview,
    *,
    typed: str | None = None,
    session: str = SESSION,
    reason: str = "offboarding",
) -> UserDeleteResult:
    return setup.service.execute(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        typed_confirmation=typed if typed is not None else preview.typed_confirmation,
        reason=reason,  # type: ignore[arg-type]
        data_impact_acknowledged=True,
        session_binding=session,
    )


def test_wrong_local_password_fails_before_google_or_grant(db_session: Session) -> None:
    setup = setup_service(db_session, [])

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.reauthenticate(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            password="not-the-password",
            session_binding=SESSION,
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_REAUTHENTICATION_FAILED
    assert setup.lookup.by_id_calls == 0
    assert db_session.query(WorkspaceTenantReauthenticationGrant).count() == 0


def test_preview_binds_digest_only_confirmation_and_warns_about_data_impact(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)

    grant = db_session.query(WorkspaceTenantReauthenticationGrant).one()
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    persisted = " ".join(str(value) for value in vars(confirmation).values())
    assert grant.purpose == "google_workspace_user_delete"
    assert grant.operation == "user_delete"
    assert grant.consumed_at is not None
    assert confirmation.operation == "user_delete"
    assert confirmation.reauthentication_grant_id == grant.id
    assert confirmation.connector_config_revision == setup.connector.connection_config_revision
    assert preview.confirmation_token not in persisted
    assert DEMO_PASSWORD not in persisted
    assert preview.typed_confirmation == f"DELETE {TARGET_EMAIL}"
    assert preview.alias_count == 1
    warnings = " ".join(preview.impact_warnings)
    assert "not transferred by WGASuite" in warnings
    assert "20 days" in warnings
    assert "not necessarily all of its data" in warnings
    assert setup.factory.calls == []


def test_delete_sends_exactly_one_no_retry_delete_and_rejects_replay(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [""])
    preview = authorize(setup)

    result = execute(setup, preview)

    assert result.outcome == "deleted"
    assert "not necessarily all of its data" in result.message
    assert setup.factory.calls[0]["scopes"] == (DIRECTORY_USER_WRITE_SCOPE,)
    assert setup.factory.used[0].calls == [
        {
            "method": "delete",
            "kwargs": {"userKey": "user-1"},
            "execute_kwargs": {"num_retries": 0},
        }
    ]
    assert setup.factory.used[0].closed is True
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "succeeded"
    with pytest.raises(GoogleWorkspaceError) as replay:
        execute(setup, preview)
    assert replay.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_USED
    assert len(setup.factory.write_calls()) == 1


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (
            lambda lookup, _roles, _connector, _actor: setattr(
                lookup, "target", replace(lookup.target, is_super_admin=True)
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        ),
        (
            lambda lookup, _roles, _connector, _actor: setattr(
                lookup, "target", replace(lookup.target, is_delegated_admin=True)
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        ),
        (
            lambda lookup, roles, _connector, _actor: setattr(
                roles,
                "target_assignments",
                (role_assignment(lookup.target, ("USERS_RETRIEVE",)),),
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        ),
        (
            lambda lookup, _roles, _connector, _actor: setattr(
                lookup, "target", replace(lookup.target, aliases=["admin@example.com"])
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        ),
        (
            lambda lookup, _roles, _connector, actor: setattr(
                lookup, "target", replace(lookup.target, aliases=[actor.email])
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_SELF_PROTECTED,
        ),
        (
            lambda lookup, _roles, connector, _actor: setattr(
                lookup,
                "target",
                replace(lookup.target, primary_email=connector.service_account_email),
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED,
        ),
        (
            lambda lookup, _roles, _connector, _actor: setattr(
                lookup, "target", replace(lookup.target, is_guest_user=True)
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED,
        ),
        (
            lambda lookup, _roles, _connector, _actor: setattr(
                lookup, "target", replace(lookup.target, archived=True)
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED,
        ),
        (
            lambda lookup, _roles, _connector, _actor: setattr(
                lookup, "target", replace(lookup.target, id="admin-1")
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        ),
    ],
    ids=[
        "super-admin",
        "delegated-admin",
        "role-holder",
        "delegated-subject-alias",
        "acting-admin",
        "service-identity",
        "guest",
        "archived",
        "delegated-subject-id",
    ],
)
def test_protected_accounts_are_never_deletable(
    db_session: Session, mutate: Any, expected: GoogleWorkspaceErrorCode
) -> None:
    setup = setup_service(db_session, [])
    mutate(setup.lookup, setup.roles, setup.connector, setup.actor)
    if setup.lookup.target is not None and setup.lookup.target.id == "admin-1":
        setup.service.user_updates.user_lookup.lookup_by_id = (  # type: ignore[method-assign]
            lambda **_kwargs: setup.lookup.target
        )

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup)

    assert raised.value.code == expected
    assert db_session.query(WorkspaceTenantReauthenticationGrant).count() == 0
    assert setup.factory.calls == []


def test_protection_appearing_after_preview_blocks_execution_without_write(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [""])
    preview = authorize(setup)
    assert setup.lookup.target is not None
    setup.lookup.target = replace(setup.lookup.target, is_delegated_admin=True)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED
    assert setup.factory.write_calls() == []


def test_missing_delete_privilege_blocks_before_grant(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    setup.roles.admin_assignments = (role_assignment(setup.lookup.admin, ("USERS_RETRIEVE",)),)

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_PRIVILEGE_REQUIRED
    assert db_session.query(WorkspaceTenantReauthenticationGrant).count() == 0


def test_org_unit_scoped_delete_privilege_is_not_sufficient(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    setup.roles.admin_assignments = (
        role_assignment(setup.lookup.admin, ("USERS_DELETE", "USERS_RETRIEVE"), scope="ORG_UNIT"),
    )

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_PRIVILEGE_REQUIRED


def test_super_admin_role_satisfies_delete_privileges(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    setup.roles.admin_assignments = (role_assignment(setup.lookup.admin, (), super_admin=True),)

    assert authorize(setup).typed_confirmation == f"DELETE {TARGET_EMAIL}"


@pytest.mark.parametrize(
    "reason, acknowledged",
    [("offboarding", False), ("because", True)],
)
def test_preview_requires_data_impact_acknowledgement_and_known_reason(
    db_session: Session, reason: str, acknowledged: bool
) -> None:
    setup = setup_service(db_session, [])
    token = reauthenticate(setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.preview(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            reason=reason,  # type: ignore[arg-type]
            data_impact_acknowledged=acknowledged,
            reauthentication_token=token,
            session_binding=SESSION,
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_INPUT_INVALID


def test_wrong_typed_confirmation_is_rejected_without_consuming(db_session: Session) -> None:
    setup = setup_service(db_session, [""])
    preview = authorize(setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview, typed=TARGET_EMAIL)

    assert (
        raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_TYPED_CONFIRMATION_INVALID
    )
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "pending"
    assert setup.factory.write_calls() == []
    execute(setup, preview)
    assert len(setup.factory.write_calls()) == 1


def test_changed_intent_does_not_match_confirmation(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview, reason="security_incident")

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_INVALID
    assert setup.factory.calls == []


@pytest.mark.parametrize("change", ["session", "revision", "connector", "email", "ou"])
def test_bound_state_change_rejects_before_google_write(db_session: Session, change: str) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)
    session = SESSION
    assert setup.lookup.target is not None
    if change == "session":
        session = "another-session"
    elif change == "revision":
        setup.connector.connection_config_revision += 1
        db_session.commit()
    elif change == "connector":
        confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
        other, _ = create_connector(db_session)
        confirmation.connector_config_id = other.id
        db_session.commit()
    elif change == "email":
        setup.lookup.target = replace(setup.lookup.target, primary_email="renamed@example.test")
    else:
        setup.lookup.target = replace(setup.lookup.target, org_unit_path="/Elsewhere")

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview, session=session, typed=f"DELETE {TARGET_EMAIL}")

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_STATE_CHANGED
    assert setup.factory.calls == []
    assert (
        db_session.query(GoogleWorkspaceUserUpdateConfirmation)
        .filter_by(operation="user_delete")
        .one()
        .status
        == "rejected"
    )


def test_expired_confirmation_cannot_execute(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    confirmation.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_EXPIRED
    assert setup.factory.calls == []


def test_reauthentication_is_single_use_session_bound_and_purpose_bound(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [])
    token = reauthenticate(setup)

    def preview(reauth_token: str, session: str = SESSION) -> UserDeletePreview:
        return setup.service.preview(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            reason="offboarding",
            data_impact_acknowledged=True,
            reauthentication_token=reauth_token,
            session_binding=session,
        )

    with pytest.raises(GoogleWorkspaceError) as wrong_session:
        preview(token, "another-session")
    assert (
        wrong_session.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_REAUTHENTICATION_REQUIRED
    )
    db_session.rollback()

    grant = db_session.query(WorkspaceTenantReauthenticationGrant).one()
    grant.purpose = "google_workspace_password_mutation"
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as wrong_purpose:
        preview(token)
    assert (
        wrong_purpose.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_REAUTHENTICATION_REQUIRED
    )
    db_session.rollback()
    grant = db_session.query(WorkspaceTenantReauthenticationGrant).one()
    grant.purpose = "google_workspace_user_delete"
    db_session.commit()
    preview(token)
    db_session.query(GoogleWorkspaceUserUpdateConfirmation).delete()
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as reused:
        preview(token)
    assert (
        reused.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_REAUTHENTICATION_REQUIRED
    )


def test_pending_status_change_claim_blocks_delete_preview(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    token = reauthenticate(setup)
    db_session.add(
        GoogleWorkspaceUserStatusConfirmation(
            organization_id=setup.organization.id,
            customer_id=setup.organization.customer_id,
            connector_config_id=setup.connector.id,
            actor_user_id=setup.actor.id,
            google_customer_id="C-google-1",
            target_google_id="user-1",
            target_primary_email=TARGET_EMAIL,
            operation="suspend",
            expected_suspended=False,
            requested_suspended=True,
            token_digest="0" * 64,
            status="pending",
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.preview(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            reason="offboarding",
            data_impact_acknowledged=True,
            reauthentication_token=token,
            session_binding=SESSION,
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_USED


def test_rate_limit_is_definitive_failure_and_not_retried(db_session: Session) -> None:
    error = HttpError(Response({"status": "429"}), b'{"error":{"message":"private detail"}}')
    setup = setup_service(db_session, [error])
    preview = authorize(setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED
    assert "private detail" not in str(raised.value)
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "failed"
    assert len(setup.factory.write_calls()) == 1


def test_ambiguous_delete_is_unknown_and_reconciles_read_only(db_session: Session) -> None:
    deleted_listing = {
        "users": [
            {
                "id": "user-1",
                "primaryEmail": TARGET_EMAIL,
                "customerId": "C-google-1",
                "deletionTime": datetime.now(UTC).isoformat(),
            }
        ]
    }
    setup = setup_service(db_session, [TimeoutError("timeout marker"), deleted_listing])
    preview = authorize(setup)

    with pytest.raises(UserDeleteAmbiguousError) as raised:
        execute(setup, preview)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "unknown"

    setup.lookup.target = None  # users.get now returns 404
    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        reason="offboarding",
        data_impact_acknowledged=True,
    )

    assert result.status == "observed_deleted_unattributed"
    assert result.observed_state == "deleted"
    assert result.attempts == 1
    assert len(setup.factory.write_calls()) == 1
    reconciliation_client = setup.factory.used[1]
    assert setup.factory.calls[1]["scopes"] == (DIRECTORY_USER_READONLY_SCOPE,)
    assert reconciliation_client.calls[0]["method"] == "list"
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "reconciled"


def test_ambiguous_delete_with_user_still_active_closes_as_failed_without_retry(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [ConnectionError("network")])
    preview = authorize(setup)
    with pytest.raises(UserDeleteAmbiguousError):
        execute(setup, preview)

    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        reason="offboarding",
        data_impact_acknowledged=True,
    )

    assert result.status == "observed_not_deleted"
    assert result.observed_state == "active"
    assert "not retried" in result.message
    assert len(setup.factory.write_calls()) == 1
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "failed"
    # The target is no longer blocked: a fresh, fully re-authorized review is possible.
    second = authorize(setup)
    assert second.confirmation_token != preview.confirmation_token
    assert len(setup.factory.write_calls()) == 1
    # The closed confirmation cannot be reconciled again.
    with pytest.raises(GoogleWorkspaceError) as again:
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            reason="offboarding",
            data_impact_acknowledged=True,
        )
    assert (
        again.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_RECONCILIATION_NOT_AVAILABLE
    )


def test_ambiguous_delete_with_user_gone_from_both_listings_is_reconciled(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [TimeoutError("timeout"), {"users": []}, {"users": []}])
    preview = authorize(setup)
    with pytest.raises(UserDeleteAmbiguousError):
        execute(setup, preview)
    setup.lookup.target = None

    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        reason="offboarding",
        data_impact_acknowledged=True,
    )

    assert result.status == "observed_deleted_unattributed"
    assert result.observed_state == "not_found"
    assert len(setup.factory.write_calls()) == 1
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "reconciled"


def test_stale_executing_delete_is_reconcilable_only_after_the_lease(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    # An interrupted request: consumed, never finished.
    confirmation.status = "executing"
    confirmation.consumed_at = datetime.now(UTC) - EXECUTION_LEASE + timedelta(minutes=1)
    db_session.commit()

    def reconcile_now() -> Any:
        return setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            reason="offboarding",
            data_impact_acknowledged=True,
        )

    with pytest.raises(GoogleWorkspaceError) as within_lease:
        reconcile_now()
    assert (
        within_lease.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_RECONCILIATION_NOT_AVAILABLE
    )

    confirmation.consumed_at = datetime.now(UTC) - EXECUTION_LEASE - timedelta(seconds=1)
    db_session.commit()
    result = reconcile_now()

    assert result.status == "observed_not_deleted"
    assert setup.factory.write_calls() == []
    db_session.expire_all()
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "failed"


def test_reconciliation_only_for_unknown_delete(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            reason="offboarding",
            data_impact_acknowledged=True,
        )

    assert (
        raised.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_RECONCILIATION_NOT_AVAILABLE
    )
    assert setup.factory.calls == []


def test_recovery_lockdown_fails_closed(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    setup.service.settings.google_workspace_recovery_lockdown = True

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup)

    assert raised.value.code == GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN
    assert setup.lookup.by_id_calls == 0


def test_tenant_isolation_confirmation_from_other_tenant_is_invalid(db_session: Session) -> None:
    first = setup_service(db_session, [])
    preview = authorize(first)
    second = setup_service(db_session, [])

    with pytest.raises(GoogleWorkspaceError) as raised:
        second.service.execute(
            actor=second.actor,
            organization_id=second.organization.id,
            confirmation_token=preview.confirmation_token,
            typed_confirmation=preview.typed_confirmation,
            reason="offboarding",
            data_impact_acknowledged=True,
            session_binding=SESSION,
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_INVALID
    assert second.factory.calls == []
    assert first.factory.calls == []


def test_password_confirmation_cannot_execute_delete(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    confirmation.operation = "password_change_required"
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_INVALID
    assert setup.factory.calls == []


# --- API boundary -------------------------------------------------------------------------


def _result() -> UserDeleteResult:
    return UserDeleteResult(
        target_google_id="immutable-user-1",
        primary_email="person@example.test",
        outcome="deleted",
        message="Google accepted the deletion request.",
    )


def test_delete_endpoint_audits_without_secrets_or_identities(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization = create_organization(client, auth_headers, None, "Delete Audit Org")
    token = "safe-synthetic-confirmation-token-1234567890"
    fake = type("FakeDelete", (), {"execute": lambda self, **kwargs: _result()})()

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserDeleteService.from_settings",
        return_value=fake,
    ):
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/delete",
            json={
                "confirmation_token": token,
                "typed_confirmation": "DELETE person@example.test",
                "reason": "offboarding",
                "data_impact_acknowledged": True,
            },
            headers=auth_headers,
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, max-age=0"
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.user.deleted")
    )
    assert event is not None
    assert event.object_id == "immutable-user-1"
    assert event.metadata_json == {
        "lifecycle_operation": "user_delete",
        "reason_category": "offboarding",
        "outcome": "deleted",
        "confirmation_consumed": True,
    }
    assert token not in str(event.metadata_json)
    assert "person@example.test" not in str(event.metadata_json)


def test_ambiguous_delete_endpoint_reports_reconciliation_and_audits_unknown(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization = create_organization(client, auth_headers, None, "Delete Unknown Org")
    from uuid import uuid4

    correlation = uuid4()

    def raise_ambiguous(self: Any, **kwargs: Any) -> None:
        raise UserDeleteAmbiguousError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, correlation)

    fake = type("FakeDelete", (), {"execute": raise_ambiguous})()
    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserDeleteService.from_settings",
        return_value=fake,
    ):
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/delete",
            json={
                "confirmation_token": "x" * 40,
                "typed_confirmation": "DELETE person@example.test",
                "reason": "offboarding",
                "data_impact_acknowledged": True,
            },
            headers=auth_headers,
        )

    assert response.status_code == 504
    assert response.json()["detail"]["reconciliation_available"] is True
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.user.deleted")
    )
    assert event is not None and event.outcome == "unknown"
    assert event.metadata_json["correlation_id"] == str(correlation)


@pytest.mark.parametrize(
    "path, body",
    [
        ("delete/reauthenticate", {"target_google_id": "u", "password": "x"}),
        (
            "delete/preview",
            {
                "target_google_id": "u",
                "reason": "offboarding",
                "data_impact_acknowledged": True,
                "reauthentication_token": "x" * 40,
            },
        ),
        (
            "delete",
            {
                "confirmation_token": "x" * 40,
                "typed_confirmation": "DELETE u@example.test",
                "reason": "offboarding",
                "data_impact_acknowledged": True,
            },
        ),
    ],
)
def test_delete_endpoints_require_customer_admin(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
    path: str,
    body: dict[str, Any],
) -> None:
    customer = create_customer(client, auth_headers, f"Delete RBAC {path}")
    organization = create_organization(client, auth_headers, customer["id"], "Delete RBAC")
    operator = add_user(db_session, f"delete-operator-{path.replace('/', '-')}@example.test")
    add_membership(db_session, operator, customer["id"], "customer_user")

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserDeleteService.from_settings"
    ) as from_settings:
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/{path}",
            json=body,
            headers=login_headers(client, operator.email),
        )

    assert response.status_code == 403
    from_settings.assert_not_called()


def test_delete_request_validation_never_reflects_password(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    organization = create_organization(client, auth_headers, None, "Delete Validation Org")
    marker = "fictional-delete-password-marker"

    response = client.post(
        f"/api/v1/organizations/{organization['id']}/google-workspace/users/delete/reauthenticate",
        json={"target_google_id": "u", "password": {"nested": marker}},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert marker not in response.text


def test_customer_admin_of_other_tenant_cannot_delete(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    own = create_customer(client, auth_headers, "Delete Own")
    other = create_customer(client, auth_headers, "Delete Other")
    other_org = create_organization(client, auth_headers, other["id"], "Delete Other Org")
    admin = add_user(db_session, "delete-own-admin@example.test")
    add_membership(db_session, admin, own["id"], "customer_admin")

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserDeleteService.from_settings"
    ) as from_settings:
        response = client.post(
            f"/api/v1/organizations/{other_org['id']}/google-workspace/users/delete",
            json={
                "confirmation_token": "x" * 40,
                "typed_confirmation": "DELETE u@example.test",
                "reason": "offboarding",
                "data_impact_acknowledged": True,
            },
            headers=login_headers(client, admin.email),
        )

    assert response.status_code in {403, 404}
    from_settings.assert_not_called()


def test_tenant_disable_invalidates_pending_delete_confirmation_and_grants(
    db_session: Session, tmp_path: Any
) -> None:
    from tests.test_workspace_connection_replacement import active_tenant
    from tests.test_workspace_tenant_lifecycle import lifecycle_service, request

    actor, customer, organization, connector, _ = active_tenant(db_session, tmp_path)
    grant = WorkspaceTenantReauthenticationGrant(
        actor_user_id=actor.id,
        purpose="google_workspace_user_delete",
        customer_id=customer.id,
        organization_id=organization.id,
        connector_config_id=connector.id,
        connector_config_revision=connector.connection_config_revision,
        target_google_id="synthetic-user",
        operation="user_delete",
        session_binding_digest="b" * 64,
        token_digest="c" * 64,
        created_at=datetime.now(UTC),
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    db_session.add(grant)
    db_session.flush()
    confirmation = GoogleWorkspaceUserUpdateConfirmation(
        organization_id=organization.id,
        customer_id=customer.id,
        connector_config_id=connector.id,
        connector_config_revision=connector.connection_config_revision,
        actor_user_id=actor.id,
        reauthentication_grant_id=grant.id,
        google_customer_id=connector.google_customer_id,
        target_google_id="synthetic-user",
        expected_primary_email="fixture@example.invalid",
        destination_email_key=None,
        operation="user_delete",
        changed_fields='["account"]',
        requested_changes_digest="d" * 64,
        state_fingerprint="e" * 64,
        token_digest="a" * 64,
        status="pending",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    db_session.add(confirmation)
    db_session.commit()

    lifecycle_service(db_session, tmp_path).disable(actor, connector.id, request(connector))

    db_session.refresh(confirmation)
    db_session.refresh(grant)
    assert confirmation.status == "invalidated"
    assert confirmation.consumed_at is not None
    assert grant.consumed_at is not None
