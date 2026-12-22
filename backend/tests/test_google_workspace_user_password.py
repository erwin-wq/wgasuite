from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.orm import Session

from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import (
    ConnectorConfig,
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
from app.services.google_workspace_user_lookup import (
    GoogleWorkspaceUserLookupResult,
    GoogleWorkspaceUserProfile,
    GoogleWorkspaceUserProfileContacts,
    GoogleWorkspaceUserProfileValue,
)
from app.services.google_workspace_user_password import (
    GoogleWorkspaceUserPasswordService,
    UserPasswordAmbiguousError,
)
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService
from tests.conftest import DEMO_PASSWORD
from tests.test_google_workspace_connection import create_connector


def profile(flag: bool) -> GoogleWorkspaceUserProfile:
    unavailable = GoogleWorkspaceUserProfileValue(status="unavailable")
    contacts = GoogleWorkspaceUserProfileContacts(status="unavailable", items=[])
    return GoogleWorkspaceUserProfile(
        first_name=unavailable,
        last_name=unavailable,
        display_name=unavailable,
        employee_id=unavailable,
        department=unavailable,
        job_title=unavailable,
        manager=unavailable,
        organization_name=unavailable,
        organization_location=unavailable,
        work_phones=contacts,
        work_emails=contacts,
        recovery_email=unavailable,
        recovery_phone=unavailable,
        password_change_required=GoogleWorkspaceUserProfileValue(
            status="available", value=flag
        ),
    )


def identity(
    email: str,
    user_id: str,
    *,
    admin: bool = False,
    flag: bool = False,
) -> GoogleWorkspaceUserLookupResult:
    return GoogleWorkspaceUserLookupResult(
        id=user_id,
        customer_id="C-google-1",
        full_name="Example User",
        primary_email=email,
        aliases=[],
        non_editable_aliases=[],
        suspended=False,
        archived=False,
        org_unit_path="/",
        is_mailbox_setup=True,
        matched_by="immutable_id",
        is_super_admin=admin,
        is_delegated_admin=False,
        is_guest_user=False,
        profile=profile(flag),
    )


class FakeLookup:
    def __init__(self) -> None:
        self.admin = identity("admin@example.com", "admin-1", admin=True)
        self.target = identity("casey@example.test", "user-1")
        self.by_id_calls = 0

    def lookup_by_id(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        self.by_id_calls += 1
        assert kwargs["user_id"] == self.target.id
        return self.target

    def lookup(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        assert kwargs["email"].casefold() == self.admin.primary_email
        return self.admin


def admin_assignment(admin: GoogleWorkspaceUserLookupResult) -> WorkspaceUserRoleAssignment:
    role = WorkspaceAdminRole(
        role_id="role-1",
        name="User password administrator",
        description=None,
        is_system_role=False,
        is_super_admin_role=False,
        privileges=(
            WorkspaceRolePrivilege("directory", "USERS_RESET_PASSWORD"),
            WorkspaceRolePrivilege("directory", "USERS_FORCE_PASSWORD_CHANGE"),
            WorkspaceRolePrivilege("directory", "USERS_RETRIEVE"),
            WorkspaceRolePrivilege("directory", "ORGANIZATION_UNITS_RETRIEVE"),
        ),
    )
    return WorkspaceUserRoleAssignment(
        assignment=WorkspaceRoleAssignment(
            assignment_id="assignment-1",
            role_id=role.role_id,
            assigned_to=admin.id,
            assignee_type="USER",
            scope_type="CUSTOMER",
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
            admin_assignment(lookup.admin),
        )

    def list_user_assignments(self, **kwargs: Any) -> WorkspaceUserRoleAssignmentInventory:
        if kwargs["user_id"] == self.lookup.target.id:
            return WorkspaceUserRoleAssignmentInventory(self.lookup.target, ())
        assert kwargs["user_id"] == self.lookup.admin.id
        return WorkspaceUserRoleAssignmentInventory(
            self.lookup.admin, self.admin_assignments
        )


class FakeRequest:
    def __init__(self, client: "FakeClient") -> None:
        self.client = client

    def execute(self, **kwargs: Any) -> Any:
        self.client.calls[-1]["execute_kwargs"] = kwargs
        if isinstance(self.client.response, Exception):
            raise self.client.response
        return self.client.response


class FakeUsers:
    def __init__(self, client: "FakeClient") -> None:
        self.client = client

    def update(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "update", "kwargs": kwargs})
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
        self.calls: list[dict[str, Any]] = []

    def for_directory_users(self, **kwargs: Any) -> FakeClient:
        self.calls.append(kwargs)
        if not self.clients:
            raise AssertionError("unexpected Google client construction")
        return self.clients.pop(0)


@dataclass
class Setup:
    service: GoogleWorkspaceUserPasswordService
    factory: FakeFactory
    lookup: FakeLookup
    roles: FakeRoles
    actor: Any
    organization: Any


def setup_service(db: Session, responses: list[Any]) -> Setup:
    connector, actor = create_connector(db)
    lookup = FakeLookup()
    roles = FakeRoles(lookup)
    factory = FakeFactory(responses)
    updates = GoogleWorkspaceUserUpdateService(
        db, factory, lookup, SimpleNamespace(), roles  # type: ignore[arg-type]
    )
    service = GoogleWorkspaceUserPasswordService(
        db,
        updates,
        SimpleNamespace(
            google_workspace_recovery_lockdown=False,
            workspace_tenant_removal_reauthentication_minutes=5,
        ),  # type: ignore[arg-type]
    )
    return Setup(service, factory, lookup, roles, actor, connector.organization)


def authorize(
    setup: Setup,
    *,
    operation: str = "password_reset",
    flag: bool = True,
    session: str = "session-binding",
) -> Any:
    reauthentication = setup.service.reauthenticate(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        operation=operation,  # type: ignore[arg-type]
        password=DEMO_PASSWORD,
        session_binding=session,
    )
    return setup.service.preview(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        operation=operation,  # type: ignore[arg-type]
        reason="account_recovery",
        change_password_at_next_login=flag,
        reauthentication_token=reauthentication.reauthentication_token,
        session_binding=session,
    )


def test_wrong_local_password_fails_before_google_or_grant(db_session: Session) -> None:
    setup = setup_service(db_session, [])

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.reauthenticate(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            operation="password_reset",
            password="wrong-local-password",
            session_binding="session-binding",
        )

    assert (
        raised.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_REAUTHENTICATION_FAILED
    )
    assert setup.lookup.by_id_calls == 0
    assert db_session.query(WorkspaceTenantReauthenticationGrant).count() == 0


def test_preview_consumes_session_bound_reauthentication_without_secret_persistence(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [])
    reauthentication = setup.service.reauthenticate(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        operation="password_reset",
        password=DEMO_PASSWORD,
        session_binding="session-binding",
    )
    preview = setup.service.preview(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        operation="password_reset",
        reason="account_recovery",
        change_password_at_next_login=True,
        reauthentication_token=reauthentication.reauthentication_token,
        session_binding="session-binding",
    )

    grant = db_session.query(WorkspaceTenantReauthenticationGrant).one()
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    persisted = " ".join(str(value) for value in vars(grant).values()) + " " + " ".join(
        str(value) for value in vars(confirmation).values()
    )
    assert grant.consumed_at is not None
    assert grant.session_binding_digest == "session-binding"
    assert reauthentication.reauthentication_token not in persisted
    assert preview.confirmation_token not in persisted
    assert DEMO_PASSWORD not in persisted
    assert preview.typed_confirmation == "RESET casey@example.test"

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.preview(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            operation="password_reset",
            reason="account_recovery",
            change_password_at_next_login=True,
            reauthentication_token=reauthentication.reauthentication_token,
            session_binding="session-binding",
        )
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_USED


def test_reset_sends_exact_secret_payload_once_without_retry(db_session: Session) -> None:
    setup = setup_service(
        db_session,
        [{"id": "user-1", "customerId": "C-google-1", "changePasswordAtNextLogin": True}],
    )
    issued_client = setup.factory.clients[0]
    preview = authorize(setup)
    new_password = "Temporary-Only-Password-27!"

    result = setup.service.execute_reset(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        typed_confirmation=preview.typed_confirmation,
        reason="account_recovery",
        change_password_at_next_login=True,
        new_password=new_password,
        session_binding="session-binding",
    )

    assert result.outcome == "updated"
    assert setup.factory.calls[0]["scopes"]
    assert issued_client.calls == [
        {
            "method": "update",
            "kwargs": {
                "userKey": "user-1",
                "body": {
                    "password": new_password,
                    "changePasswordAtNextLogin": True,
                },
                "fields": "id,customerId,changePasswordAtNextLogin",
            },
            "execute_kwargs": {"num_retries": 0},
        }
    ]
    assert issued_client.closed is True
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    assert confirmation.status == "succeeded"
    assert new_password not in " ".join(str(value) for value in vars(confirmation).values())


def test_setting_sends_only_setting_and_rejects_replay(db_session: Session) -> None:
    response = {"id": "user-1", "customerId": "C-google-1", "changePasswordAtNextLogin": True}
    setup = setup_service(db_session, [response])
    issued_client = setup.factory.clients[0]
    preview = authorize(setup, operation="password_change_required")

    setup.service.execute_setting(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        typed_confirmation=preview.typed_confirmation,
        reason="account_recovery",
        change_password_at_next_login=True,
        session_binding="session-binding",
    )

    assert issued_client.calls == [
        {
            "method": "update",
            "kwargs": {
                "userKey": "user-1",
                "body": {"changePasswordAtNextLogin": True},
                "fields": "id,customerId,changePasswordAtNextLogin",
            },
            "execute_kwargs": {"num_retries": 0},
        }
    ]
    assert issued_client.closed is True
    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.execute_setting(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            typed_confirmation=preview.typed_confirmation,
            reason="account_recovery",
            change_password_at_next_login=True,
            session_binding="session-binding",
        )
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_USED


def test_session_change_and_stale_target_block_execution_without_write(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.execute_reset(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            typed_confirmation=preview.typed_confirmation,
            reason="account_recovery",
            change_password_at_next_login=True,
            new_password="Temporary-Only-Password-27!",
            session_binding="different-session",
        )
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_STATE_CHANGED
    assert setup.factory.calls == []


def test_ambiguous_reset_stays_unknown_and_reconciliation_performs_no_google_read(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [TimeoutError("fictional secret marker")])
    setup.lookup.target = replace(setup.lookup.target, profile=profile(True))
    preview = authorize(setup)
    lookups_before_execution = setup.lookup.by_id_calls

    with pytest.raises(UserPasswordAmbiguousError) as raised:
        setup.service.execute_reset(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            typed_confirmation=preview.typed_confirmation,
            reason="account_recovery",
            change_password_at_next_login=True,
            new_password="Temporary-Only-Password-27!",
            session_binding="session-binding",
        )
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT
    lookups_after_execution = setup.lookup.by_id_calls
    assert lookups_after_execution > lookups_before_execution

    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        reason="account_recovery",
        change_password_at_next_login=True,
    )
    assert result.status == "unknown"
    assert result.attempts == 0
    assert setup.lookup.by_id_calls == lookups_after_execution
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "unknown"

    acknowledged = setup.service.acknowledge_unknown_reset(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
    )
    assert acknowledged.status == "acknowledged_unknown"
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "reconciled"


def test_ambiguous_setting_can_only_reconcile_to_observed_unattributed(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [TimeoutError("simulated timeout")])
    preview = authorize(setup, operation="password_change_required")
    with pytest.raises(UserPasswordAmbiguousError):
        setup.service.execute_setting(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            typed_confirmation=preview.typed_confirmation,
            reason="account_recovery",
            change_password_at_next_login=True,
            session_binding="session-binding",
        )
    setup.lookup.target = replace(setup.lookup.target, profile=profile(True))

    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        reason="account_recovery",
        change_password_at_next_login=True,
    )

    assert result.status == "observed_unattributed"
    assert result.attempts == 1
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "reconciled"


@pytest.mark.parametrize("password", ["short", "contains\nnewline", "x" * 101])
def test_password_policy_validation_is_local_and_sanitized(
    db_session: Session, password: str
) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.execute_reset(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            typed_confirmation=preview.typed_confirmation,
            reason="account_recovery",
            change_password_at_next_login=True,
            new_password=password,
            session_binding="session-binding",
        )
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_INPUT_INVALID
    assert password not in str(raised.value)
    assert setup.factory.calls == []


def test_missing_delegated_privilege_blocks_reauthentication(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    setup.roles.admin_assignments = ()

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.reauthenticate(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            operation="password_reset",
            password=DEMO_PASSWORD,
            session_binding="session-binding",
        )
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_PRIVILEGE_REQUIRED
    assert db_session.query(WorkspaceTenantReauthenticationGrant).count() == 0


def test_recovery_lockdown_and_protected_target_fail_closed_before_google_write(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [])
    setup.service.settings.google_workspace_recovery_lockdown = True
    with pytest.raises(GoogleWorkspaceError) as lockdown:
        setup.service.reauthenticate(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            operation="password_reset",
            password=DEMO_PASSWORD,
            session_binding="session-binding",
        )
    assert lockdown.value.code == GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN
    assert setup.lookup.by_id_calls == 0

    setup.service.settings.google_workspace_recovery_lockdown = False
    setup.lookup.target = replace(setup.lookup.target, is_guest_user=True)
    with pytest.raises(GoogleWorkspaceError) as protected:
        setup.service.reauthenticate(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            operation="password_reset",
            password=DEMO_PASSWORD,
            session_binding="session-binding",
        )
    assert protected.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED
    assert setup.factory.calls == []


def test_expired_reauthentication_and_confirmation_cannot_be_used(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    reauthentication = setup.service.reauthenticate(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        operation="password_reset",
        password=DEMO_PASSWORD,
        session_binding="session-binding",
    )
    grant = db_session.query(WorkspaceTenantReauthenticationGrant).one()
    grant.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as expired_reauth:
        setup.service.preview(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            operation="password_reset",
            reason="account_recovery",
            change_password_at_next_login=True,
            reauthentication_token=reauthentication.reauthentication_token,
            session_binding="session-binding",
        )
    assert (
        expired_reauth.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_REAUTHENTICATION_REQUIRED
    )

    # A fresh service setup uses another tenant because the expired grant remains evidence.
    second = setup_service(db_session, [])
    preview = authorize(second)
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).filter_by(
        organization_id=second.organization.id
    ).one()
    confirmation.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as expired_confirmation:
        second.service.execute_reset(
            actor=second.actor,
            organization_id=second.organization.id,
            confirmation_token=preview.confirmation_token,
            typed_confirmation=preview.typed_confirmation,
            reason="account_recovery",
            change_password_at_next_login=True,
            new_password="Temporary-Only-Password-27!",
            session_binding="session-binding",
        )
    assert (
        expired_confirmation.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_EXPIRED
    )
    assert second.factory.calls == []


def test_target_state_change_invalidates_confirmation(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)
    setup.lookup.target = replace(setup.lookup.target, primary_email="renamed@example.test")

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.execute_reset(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            typed_confirmation=preview.typed_confirmation,
            reason="account_recovery",
            change_password_at_next_login=True,
            new_password="Temporary-Only-Password-27!",
            session_binding="session-binding",
        )
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_STATE_CHANGED
    assert setup.factory.calls == []


@pytest.mark.parametrize("operation", ["password_reset", "password_change_required"])
def test_connector_revision_change_invalidates_confirmation(
    db_session: Session, operation: str
) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup, operation=operation)
    connector = (
        db_session.query(ConnectorConfig)
        .filter(ConnectorConfig.organization_id == setup.organization.id)
        .one()
    )
    connector.connection_config_revision += 1
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        if operation == "password_reset":
            setup.service.execute_reset(
                actor=setup.actor,
                organization_id=setup.organization.id,
                confirmation_token=preview.confirmation_token,
                typed_confirmation=preview.typed_confirmation,
                reason="account_recovery",
                change_password_at_next_login=True,
                new_password="Temporary-Only-Password-27!",
                session_binding="session-binding",
            )
        else:
            setup.service.execute_setting(
                actor=setup.actor,
                organization_id=setup.organization.id,
                confirmation_token=preview.confirmation_token,
                typed_confirmation=preview.typed_confirmation,
                reason="account_recovery",
                change_password_at_next_login=True,
                session_binding="session-binding",
            )
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_STATE_CHANGED
    assert setup.factory.calls == []
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "rejected"


def test_request_validation_never_reflects_malformed_password_input(
    db_session: Session, client: Any, auth_headers: dict[str, str]
) -> None:
    connector, _ = create_connector(db_session)
    marker = "fictional-validation-secret-marker"

    response = client.post(
        f"/api/v1/organizations/{connector.organization_id}"
        "/google-workspace/users/password/reset",
        headers=auth_headers,
        json={
            "confirmation_token": "x" * 32,
            "typed_confirmation": "RESET casey@example.test",
            "reason": "account_recovery",
            "change_password_at_next_login": True,
            "new_password": {"unexpected": marker},
        },
    )

    assert response.status_code == 422
    assert marker not in response.text
    assert "input" not in response.text
    assert response.headers["cache-control"] == "no-store, max-age=0"


def _ambiguous_setting(setup: Setup) -> Any:
    preview = authorize(setup, operation="password_change_required")
    with pytest.raises(UserPasswordAmbiguousError):
        setup.service.execute_setting(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            typed_confirmation=preview.typed_confirmation,
            reason="account_recovery",
            change_password_at_next_login=True,
            session_binding="session-binding",
        )
    return preview


def _force_status(db: Session, status: str, *, consumed_minutes_ago: int | None = None) -> None:
    confirmation = db.query(GoogleWorkspaceUserUpdateConfirmation).one()
    confirmation.status = status
    if consumed_minutes_ago is not None:
        confirmation.consumed_at = datetime.now(UTC) - timedelta(minutes=consumed_minutes_ago)
    db.commit()


def test_reconcile_finalizes_row_left_executing_after_crash(db_session: Session) -> None:
    setup = setup_service(db_session, [TimeoutError("simulated timeout")])
    preview = _ambiguous_setting(setup)
    # Simulate a worker that died after consuming the confirmation but before recording; the
    # row is only reconcilable once it is past the execution lease.
    _force_status(db_session, "executing", consumed_minutes_ago=11)
    setup.lookup.target = replace(setup.lookup.target, profile=profile(True))

    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        reason="account_recovery",
        change_password_at_next_login=True,
    )

    assert result.status == "observed_unattributed"
    db_session.expire_all()
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "reconciled"


def test_reconcile_of_executing_reset_moves_to_unknown_so_it_can_be_acknowledged(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [TimeoutError("simulated timeout")])
    preview = authorize(setup)
    with pytest.raises(UserPasswordAmbiguousError):
        setup.service.execute_reset(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            typed_confirmation=preview.typed_confirmation,
            reason="account_recovery",
            change_password_at_next_login=True,
            new_password="Temporary-Only-Password-27!",
            session_binding="session-binding",
        )
    _force_status(db_session, "executing", consumed_minutes_ago=11)

    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        reason="account_recovery",
        change_password_at_next_login=True,
    )

    assert result.status == "unknown"
    db_session.expire_all()
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "unknown"
    acknowledged = setup.service.acknowledge_unknown_reset(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
    )
    assert acknowledged.status == "acknowledged_unknown"


def test_reconcile_refuses_executing_row_inside_the_lease(db_session: Session) -> None:
    setup = setup_service(db_session, [TimeoutError("simulated timeout")])
    preview = _ambiguous_setting(setup)
    _force_status(db_session, "executing", consumed_minutes_ago=1)
    setup.lookup.target = replace(setup.lookup.target, profile=profile(True))

    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            reason="account_recovery",
            change_password_at_next_login=True,
        )

    assert (
        caught.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_RECONCILIATION_NOT_AVAILABLE
    )
    db_session.expire_all()
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "executing"


def test_reconcile_does_not_claim_observation_when_row_cannot_be_finalized(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = setup_service(db_session, [TimeoutError("simulated timeout")])
    preview = _ambiguous_setting(setup)
    setup.lookup.target = replace(setup.lookup.target, profile=profile(True))
    monkeypatch.setattr(
        "app.services.google_workspace_user_password.mark_confirmation_reconciled",
        lambda *_args, **_kwargs: False,
    )

    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        reason="account_recovery",
        change_password_at_next_login=True,
    )

    assert result.status == "unknown"
    assert result.observed_change_password_at_next_login is True


def test_profile_update_reconcile_ignores_password_confirmations(db_session: Session) -> None:
    setup = setup_service(db_session, [TimeoutError("simulated timeout")])
    preview = _ambiguous_setting(setup)
    lookups = setup.lookup.by_id_calls

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.user_updates.reconcile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            changes=None,
            new_primary_email=None,
        )

    assert (
        raised.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_RECONCILIATION_NOT_AVAILABLE
    )
    assert setup.lookup.by_id_calls == lookups
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "unknown"
