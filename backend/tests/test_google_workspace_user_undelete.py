from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError
from httplib2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_credentials import (
    DIRECTORY_GROUP_READONLY_SCOPE,
    DIRECTORY_USER_WRITE_SCOPE,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import (
    AuditEvent,
    ConnectorConfig,
    GoogleWorkspaceGroupAliasConfirmation,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserSecurityConfirmation,
    GoogleWorkspaceUserStatusConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_deleted_users import (
    GOOGLE_RESTORE_WINDOW,
    GoogleWorkspaceDeletedUser,
)
from app.services.google_workspace_mutation_safety import (
    BoundedReconciliationWindow,
    conflicting_user_mutation_exists,
)
from app.services.google_workspace_orgunits import OrganizationalUnit
from app.services.google_workspace_user_lifecycle import EXECUTION_LEASE
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult
from app.services.google_workspace_user_undelete import (
    GoogleWorkspaceUserUndeleteService,
    UserUndeleteAmbiguousError,
    UserUndeletePreview,
    UserUndeleteResult,
)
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
from tests.test_google_workspace_user_delete import (
    FakeFactory,
    identity,
    role_assignment,
)

TARGET_EMAIL = "casey@example.test"
TARGET_ID = "deleted-1"
SESSION = "session-binding"
OU_ID = "id:03ph8a2z1"


DELETION_TIME = (datetime.now(UTC) - timedelta(days=2)).replace(microsecond=0)


def deleted_record(**changes: Any) -> GoogleWorkspaceDeletedUser:
    deletion_time = DELETION_TIME
    values: dict[str, Any] = {
        "id": TARGET_ID,
        "primary_email": TARGET_EMAIL,
        "full_name": "Casey Example",
        "org_unit_path": "/Leavers",
        "deletion_time": deletion_time,
        "restore_window_ends_at": deletion_time + GOOGLE_RESTORE_WINDOW,
        "within_estimated_restore_window": True,
        "was_super_admin": False,
        "was_delegated_admin": False,
    }
    values.update(changes)
    return GoogleWorkspaceDeletedUser(**values)


def unit(**changes: Any) -> OrganizationalUnit:
    values: dict[str, Any] = {
        "id": OU_ID,
        "name": "Returners",
        "description": None,
        "path": "/Returners",
        "parent_id": "id:root",
        "parent_path": "/",
    }
    values.update(changes)
    return OrganizationalUnit(**values)


class FakeLookup:
    """Admin lookup by address, address-availability lookups and post-write observation."""

    def __init__(self) -> None:
        self.admin = identity("admin@example.com", "admin-1", admin=True)
        self.address_holder: GoogleWorkspaceUserLookupResult | None = None
        self.address_error: GoogleWorkspaceErrorCode | None = None
        self.active: GoogleWorkspaceUserLookupResult | None = None
        self.address_lookups = 0

    def lookup(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        email = kwargs["email"].casefold()
        if email == self.admin.primary_email:
            return self.admin
        assert email == TARGET_EMAIL
        self.address_lookups += 1
        if self.address_error is not None:
            raise GoogleWorkspaceError(self.address_error)
        if self.address_holder is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND)
        return self.address_holder

    def lookup_by_id(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        assert kwargs["user_id"] == TARGET_ID
        if self.active is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND)
        return self.active


class FakeRoles:
    def __init__(self, lookup: FakeLookup) -> None:
        self.lookup = lookup
        self.admin_assignments = (role_assignment(lookup.admin, (), super_admin=True),)

    def list_user_assignments(self, **kwargs: Any) -> Any:
        from app.services.google_workspace_admin_roles import (
            WorkspaceUserRoleAssignmentInventory,
        )

        assert kwargs["user_id"] == self.lookup.admin.id
        return WorkspaceUserRoleAssignmentInventory(self.lookup.admin, self.admin_assignments)


class FakeDeletedUsers:
    def __init__(self) -> None:
        self.record: GoogleWorkspaceDeletedUser | None = deleted_record()
        self.calls: list[dict[str, Any]] = []

    def find_deleted_user(self, **kwargs: Any) -> GoogleWorkspaceDeletedUser | None:
        self.calls.append(kwargs)
        assert kwargs["user_id"] == TARGET_ID
        assert kwargs["google_customer_id"] == "C-google-1"
        return self.record


class FakeOrgUnits:
    def __init__(self) -> None:
        self.unit: OrganizationalUnit | GoogleWorkspaceErrorCode = unit()
        self.calls: list[str] = []

    def get_organizational_unit(self, **kwargs: Any) -> OrganizationalUnit:
        self.calls.append(kwargs["org_unit_id"])
        if isinstance(self.unit, GoogleWorkspaceErrorCode):
            raise GoogleWorkspaceError(self.unit)
        assert kwargs["org_unit_id"] == self.unit.id
        return self.unit


class GroupAwareFactory(FakeFactory):
    """Adds the read-only ``groups.get`` address check; by default no group holds the address."""

    def __init__(self, responses: list[Any]) -> None:
        super().__init__(responses)
        self.group_response: Any = HttpError(Response({"status": "404"}), b"{}")
        self.group_calls: list[dict[str, Any]] = []
        self.group_scopes: list[Any] = []

    def for_directory_groups(self, **kwargs: Any) -> Any:
        self.group_scopes.append(kwargs["scopes"])
        factory = self

        class _Request:
            def __init__(self, call: dict[str, Any]) -> None:
                self.call = call

            def execute(self, **execute_kwargs: Any) -> Any:
                self.call["execute_kwargs"] = execute_kwargs
                if isinstance(factory.group_response, Exception):
                    raise factory.group_response
                return factory.group_response

        class _Groups:
            def get(self, **get_kwargs: Any) -> _Request:
                call = {"method": "groups.get", "kwargs": get_kwargs}
                factory.group_calls.append(call)
                return _Request(call)

        return SimpleNamespace(groups=lambda: _Groups(), close=lambda: None)


@dataclass
class Setup:
    service: GoogleWorkspaceUserUndeleteService
    factory: GroupAwareFactory
    lookup: FakeLookup
    roles: FakeRoles
    deleted: FakeDeletedUsers
    orgunits: FakeOrgUnits
    actor: Any
    organization: Any
    connector: ConnectorConfig


def setup_service(db: Session, responses: list[Any]) -> Setup:
    connector, actor = create_connector(db)
    connector.service_account_email = "svc@project.iam.gserviceaccount.com"
    db.commit()
    lookup = FakeLookup()
    roles = FakeRoles(lookup)
    factory = GroupAwareFactory(responses)
    deleted = FakeDeletedUsers()
    orgunits = FakeOrgUnits()
    updates = GoogleWorkspaceUserUpdateService(
        db, factory, lookup, SimpleNamespace(), roles  # type: ignore[arg-type]
    )
    service = GoogleWorkspaceUserUndeleteService(
        db,
        updates,
        deleted,  # type: ignore[arg-type]
        orgunits,  # type: ignore[arg-type]
        SimpleNamespace(
            google_workspace_recovery_lockdown=False,
            workspace_tenant_removal_reauthentication_minutes=5,
        ),  # type: ignore[arg-type]
        reconciliation_window=BoundedReconciliationWindow(
            poll_delays=(0.0,), sleeper=lambda _seconds: None
        ),
    )
    return Setup(
        service, factory, lookup, roles, deleted, orgunits, actor, connector.organization, connector
    )


def reauthenticate(setup: Setup, *, session: str = SESSION) -> str:
    return setup.service.reauthenticate(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id=TARGET_ID,
        primary_email=TARGET_EMAIL,
        password=DEMO_PASSWORD,
        session_binding=session,
    ).reauthentication_token


def preview_with(setup: Setup, token: str, *, session: str = SESSION) -> UserUndeletePreview:
    return setup.service.preview(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id=TARGET_ID,
        primary_email=TARGET_EMAIL,
        org_unit_id=OU_ID,
        reason="deleted_in_error",
        restore_limits_acknowledged=True,
        reauthentication_token=token,
        session_binding=session,
    )


def authorize(setup: Setup, *, session: str = SESSION) -> UserUndeletePreview:
    return preview_with(setup, reauthenticate(setup, session=session), session=session)


def execute(
    setup: Setup,
    preview: UserUndeletePreview,
    *,
    typed: str | None = None,
    session: str = SESSION,
    org_unit_id: str = OU_ID,
) -> UserUndeleteResult:
    return setup.service.execute(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        typed_confirmation=typed if typed is not None else preview.typed_confirmation,
        reason="deleted_in_error",
        org_unit_id=org_unit_id,
        restore_limits_acknowledged=True,
        session_binding=session,
    )


def reconcile(setup: Setup, preview: UserUndeletePreview) -> Any:
    return setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        reason="deleted_in_error",
        org_unit_id=OU_ID,
        restore_limits_acknowledged=True,
    )


def test_wrong_local_password_fails_before_google_or_grant(db_session: Session) -> None:
    setup = setup_service(db_session, [])

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.reauthenticate(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id=TARGET_ID,
            primary_email=TARGET_EMAIL,
            password="not-the-password",
            session_binding=SESSION,
        )

    assert (
        raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_REAUTHENTICATION_FAILED
    )
    assert setup.deleted.calls == []
    assert db_session.query(WorkspaceTenantReauthenticationGrant).count() == 0


def test_preview_binds_restore_only_confirmation_and_states_restore_limits(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)

    grant = db_session.query(WorkspaceTenantReauthenticationGrant).one()
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    persisted = " ".join(str(value) for value in vars(confirmation).values())
    assert grant.purpose == "google_workspace_user_undelete"
    assert grant.operation == "user_undelete"
    assert grant.consumed_at is not None
    assert confirmation.operation == "user_undelete"
    assert confirmation.target_google_id == TARGET_ID
    assert confirmation.destination_email_key is None
    assert confirmation.reauthentication_grant_id == grant.id
    assert confirmation.connector_config_revision == setup.connector.connection_config_revision
    assert preview.confirmation_token not in persisted
    assert DEMO_PASSWORD not in persisted
    assert preview.typed_confirmation == f"RESTORE {TARGET_EMAIL}"
    assert preview.org_unit_path == "/Returners"
    assert preview.previous_org_unit_path == "/Leavers"
    warnings = " ".join(preview.restore_warnings)
    assert "does not claim" in warnings
    assert "fully restored" in warnings
    assert "20 days" in warnings
    assert setup.factory.calls == []


def test_restore_sends_exactly_one_no_retry_undelete_to_verified_unit(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [""])
    preview = authorize(setup)

    result = execute(setup, preview)

    assert result.outcome == "restore_accepted"
    assert result.org_unit_path == "/Returners"
    assert "does not mean that all data" in result.message
    assert "fully restored" not in result.message
    assert setup.factory.calls[0]["scopes"] == (DIRECTORY_USER_WRITE_SCOPE,)
    assert setup.factory.used[0].calls == [
        {
            "method": "undelete",
            "kwargs": {"userKey": TARGET_ID, "body": {"orgUnitPath": "/Returners"}},
            "execute_kwargs": {"num_retries": 0},
        }
    ]
    assert setup.factory.used[0].closed is True
    assert setup.orgunits.calls == [OU_ID, OU_ID]
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "succeeded"
    with pytest.raises(GoogleWorkspaceError) as replay:
        execute(setup, preview)
    assert replay.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_USED
    assert len(setup.factory.write_calls()) == 1


@pytest.mark.parametrize(
    "mutate",
    [
        lambda setup: setattr(
            setup.lookup, "admin", replace(setup.lookup.admin, is_super_admin=False)
        ),
        lambda setup: setattr(
            setup.lookup, "admin", replace(setup.lookup.admin, is_super_admin=None)
        ),
        lambda setup: setattr(
            setup.roles,
            "admin_assignments",
            (role_assignment(setup.lookup.admin, ("USERS_UNDELETE", "USERS_RETRIEVE")),),
        ),
        lambda setup: setattr(
            setup.roles,
            "admin_assignments",
            (role_assignment(setup.lookup.admin, (), super_admin=True, scope="ORG_UNIT"),),
        ),
    ],
    ids=["user-flag-false", "user-flag-unknown", "delegated-role", "org-unit-scoped"],
)
def test_only_a_verified_super_administrator_can_restore(db_session: Session, mutate: Any) -> None:
    setup = setup_service(db_session, [])
    mutate(setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_SUPER_ADMIN_REQUIRED
    assert setup.deleted.calls == []
    assert db_session.query(WorkspaceTenantReauthenticationGrant).count() == 0


def test_super_admin_loss_after_preview_rejects_execution_without_write(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [""])
    preview = authorize(setup)
    setup.lookup.admin = replace(setup.lookup.admin, is_super_admin=False)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_STATE_CHANGED
    assert setup.factory.write_calls() == []
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "rejected"


@pytest.mark.parametrize(
    "record, expected",
    [
        (None, GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_NOT_DELETED),
        (
            deleted_record(primary_email="admin@example.com"),
            GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_TARGET_PROTECTED,
        ),
        (
            deleted_record(primary_email="svc@project.iam.gserviceaccount.com"),
            GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_TARGET_PROTECTED,
        ),
        (
            deleted_record(within_estimated_restore_window=False),
            GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_WINDOW_EXPIRED,
        ),
        (
            deleted_record(
                deletion_time=None,
                restore_window_ends_at=None,
                within_estimated_restore_window=None,
            ),
            GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_WINDOW_EXPIRED,
        ),
    ],
    ids=[
        "not-deleted",
        "admin-subject",
        "service-identity",
        "window-expired",
        "deletion-time-unknown",
    ],
)
def test_ineligible_deleted_records_are_refused_before_any_grant(
    db_session: Session, record: GoogleWorkspaceDeletedUser | None, expected: Any
) -> None:
    setup = setup_service(db_session, [])
    setup.deleted.record = record

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup)

    assert raised.value.code == expected
    assert db_session.query(WorkspaceTenantReauthenticationGrant).count() == 0
    assert setup.factory.calls == []


@pytest.mark.parametrize(
    "flags, expected, phrase",
    [
        ({"was_super_admin": True}, "super_admin", "was a super administrator"),
        ({"was_delegated_admin": True}, "delegated_admin", "was a delegated administrator"),
        ({"was_super_admin": None}, "unknown", "did not report whether"),
        (
            {"was_super_admin": False, "was_delegated_admin": None},
            "unknown",
            "did not report whether",
        ),
    ],
    ids=["former-super-admin", "former-delegated-admin", "super-flag-unknown", "delegated-unknown"],
)
def test_former_administrators_are_restorable_with_explicit_privilege_warning(
    db_session: Session, flags: dict[str, Any], expected: str, phrase: str
) -> None:
    setup = setup_service(db_session, [""])
    setup.deleted.record = deleted_record(**flags)

    preview = authorize(setup)

    assert preview.former_administrator == expected
    assert phrase in preview.restore_warnings[0]
    assert "can return with the account" in preview.restore_warnings[0]
    result = execute(setup, preview)
    assert result.outcome == "restore_accepted"
    assert result.former_administrator == expected
    assert len(setup.factory.write_calls()) == 1


def test_standard_account_preview_has_no_admin_warning(db_session: Session) -> None:
    setup = setup_service(db_session, [])

    preview = authorize(setup)

    assert preview.former_administrator == "none"
    assert not any("administrator privileges" in warning for warning in preview.restore_warnings)


def test_admin_flag_change_after_preview_rejects_execution(db_session: Session) -> None:
    setup = setup_service(db_session, [""])
    preview = authorize(setup)
    assert setup.deleted.record is not None
    setup.deleted.record = replace(setup.deleted.record, was_super_admin=True)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_STATE_CHANGED
    assert setup.factory.write_calls() == []


@pytest.mark.parametrize("role", ["platform_support", "customer_user"])
def test_service_requires_highest_wgasuite_role_before_google(
    db_session: Session, role: str
) -> None:
    setup = setup_service(db_session, [""])
    preview = authorize(setup)
    setup.actor.role = role
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup)
    assert raised.value.code in {
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_PLATFORM_ADMIN_REQUIRED,
        GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED,
    }
    with pytest.raises(GoogleWorkspaceError):
        execute(setup, preview)
    with pytest.raises(GoogleWorkspaceError):
        reconcile(setup, preview)
    assert setup.factory.write_calls() == []
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "pending"


def test_customer_admin_is_refused_by_the_service_with_platform_admin_code(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [])
    customer_admin = add_user(db_session, "restore-service-customer-admin@example.test")
    add_membership(
        db_session, customer_admin, str(setup.organization.customer_id), "customer_admin"
    )

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.reauthenticate(
            actor=customer_admin,
            organization_id=setup.organization.id,
            target_google_id=TARGET_ID,
            primary_email=TARGET_EMAIL,
            password="ChangeMe123!",
            session_binding=SESSION,
        )

    assert (
        raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_PLATFORM_ADMIN_REQUIRED
    )
    assert setup.deleted.calls == []
    assert db_session.query(WorkspaceTenantReauthenticationGrant).count() == 0


def test_acting_wgasuite_administrator_account_is_protected(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    setup.deleted.record = deleted_record(primary_email=setup.actor.email.upper())

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_TARGET_PROTECTED


@pytest.mark.parametrize(
    "configure",
    [
        lambda lookup: setattr(lookup, "address_holder", identity(TARGET_EMAIL, "new-user-9")),
        lambda lookup: setattr(
            lookup, "address_error", GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH
        ),
    ],
    ids=["active-user-holds-address", "address-is-an-alias-elsewhere"],
)
def test_address_in_use_blocks_restore(db_session: Session, configure: Any) -> None:
    setup = setup_service(db_session, [])
    configure(setup.lookup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT


@pytest.mark.parametrize(
    "group",
    [{"id": "group-7"}, {"id": "group-8", "email": "team@example.test"}],
    ids=["group-primary-address", "group-alias"],
)
def test_google_group_or_group_alias_on_address_blocks_restore(
    db_session: Session, group: dict[str, str]
) -> None:
    setup = setup_service(db_session, [])
    setup.factory.group_response = group

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT
    assert setup.factory.group_scopes == [(DIRECTORY_GROUP_READONLY_SCOPE,)]
    assert setup.factory.group_calls == [
        {
            "method": "groups.get",
            "kwargs": {"groupKey": TARGET_EMAIL, "fields": "id"},
            "execute_kwargs": {"num_retries": 0},
        }
    ]


def test_group_address_check_failure_fails_closed(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    setup.factory.group_response = HttpError(Response({"status": "503"}), b"{}")

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup)

    assert raised.value.code != GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT
    assert db_session.query(WorkspaceTenantReauthenticationGrant).count() == 0


def test_group_created_on_address_after_preview_rejects_execution_without_write(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [""])
    preview = authorize(setup)
    assert len(setup.factory.group_calls) == 2  # reauthenticate and preview both check
    setup.factory.group_response = {"id": "group-7"}

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_STATE_CHANGED
    assert setup.factory.write_calls() == []
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    assert confirmation.status == "rejected"


def test_pending_creation_claim_for_address_blocks_restore_preview(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    token = reauthenticate(setup)
    db_session.add(
        GoogleWorkspaceUserCreationConfirmation(
            organization_id=setup.organization.id,
            customer_id=setup.organization.customer_id,
            connector_config_id=setup.connector.id,
            connector_config_revision=setup.connector.connection_config_revision,
            actor_user_id=setup.actor.id,
            google_customer_id="C-google-1",
            target_primary_email=TARGET_EMAIL,
            target_email_key=TARGET_EMAIL,
            given_name="New",
            family_name="Person",
            domain_name="example.test",
            org_unit_id=OU_ID,
            org_unit_path="/Returners",
            token_digest="1" * 64,
            status="pending",
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        preview_with(setup, token)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).count() == 0


def test_active_group_alias_claim_for_address_blocks_restore_preview(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    token = reauthenticate(setup)
    db_session.add(
        GoogleWorkspaceGroupAliasConfirmation(
            organization_id=setup.organization.id,
            customer_id=setup.organization.customer_id,
            connector_config_id=setup.connector.id,
            connector_config_revision=setup.connector.connection_config_revision,
            actor_user_id=setup.actor.id,
            session_binding_digest="s" * 64,
            google_customer_id="C-google-1",
            group_google_id="group-2",
            expected_group_email="other@example.test",
            alias_key=TARGET_EMAIL,
            operation="group_alias_add",
            requested_changes_digest="d" * 64,
            state_fingerprint="e" * 64,
            token_digest="9" * 64,
            status="unknown",
            expires_at=datetime.now(UTC) - timedelta(days=1),
        )
    )
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        preview_with(setup, token)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).count() == 0


def test_address_taken_after_preview_rejects_execution_without_write(db_session: Session) -> None:
    setup = setup_service(db_session, [""])
    preview = authorize(setup)
    setup.lookup.address_holder = identity(TARGET_EMAIL, "new-user-9")

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_STATE_CHANGED
    assert setup.factory.write_calls() == []


@pytest.mark.parametrize(
    "configured, expected",
    [
        (
            unit(id=OU_ID, name="Workspace Guests", path="/Workspace Guests"),
            GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_GUEST_PROTECTED,
        ),
        (
            unit(
                id=OU_ID, name="Sub", path="/Workspace Guests/Sub", parent_path="/Workspace Guests"
            ),
            GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_GUEST_PROTECTED,
        ),
        (
            GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND,
            GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND,
        ),
    ],
    ids=["guests-unit", "guests-descendant", "unknown-unit"],
)
def test_target_unit_must_be_verified_and_not_guest(
    db_session: Session, configured: Any, expected: Any
) -> None:
    setup = setup_service(db_session, [])
    token = reauthenticate(setup)
    setup.orgunits.unit = configured

    with pytest.raises(GoogleWorkspaceError) as raised:
        preview_with(setup, token)

    assert raised.value.code == expected
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).count() == 0


@pytest.mark.parametrize(
    "reason, org_unit_id, acknowledged",
    [
        ("not-a-reason", OU_ID, True),
        ("deleted_in_error", OU_ID, False),
        ("deleted_in_error", "/Returners", True),
        ("deleted_in_error", "", True),
    ],
)
def test_preview_requires_acknowledgement_reason_and_unit_id(
    db_session: Session, reason: str, org_unit_id: str, acknowledged: bool
) -> None:
    setup = setup_service(db_session, [])
    token = reauthenticate(setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.preview(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id=TARGET_ID,
            primary_email=TARGET_EMAIL,
            org_unit_id=org_unit_id,
            reason=reason,  # type: ignore[arg-type]
            restore_limits_acknowledged=acknowledged,
            reauthentication_token=token,
            session_binding=SESSION,
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_INPUT_INVALID


def test_wrong_typed_confirmation_is_rejected_without_consuming(db_session: Session) -> None:
    setup = setup_service(db_session, [""])
    preview = authorize(setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview, typed=f"DELETE {TARGET_EMAIL}")

    assert (
        raised.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_TYPED_CONFIRMATION_INVALID
    )
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "pending"
    assert execute(setup, preview).outcome == "restore_accepted"
    assert len(setup.factory.write_calls()) == 1


def test_different_target_unit_does_not_match_confirmation(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview, org_unit_id="id:other")

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_INVALID
    assert setup.factory.write_calls() == []


@pytest.mark.parametrize(
    "change", ["session", "revision", "connector", "deletion_time", "unit_path", "window"]
)
def test_bound_state_change_rejects_before_google_write(db_session: Session, change: str) -> None:
    setup = setup_service(db_session, [""])
    preview = authorize(setup)
    session = SESSION
    if change == "session":
        session = "another-session"
    elif change == "revision":
        setup.connector.connection_config_revision += 1
        db_session.commit()
    elif change == "connector":
        confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
        confirmation.connector_config_id = uuid4()
        db_session.commit()
    elif change == "deletion_time":
        assert setup.deleted.record is not None
        setup.deleted.record = replace(
            setup.deleted.record, deletion_time=datetime.now(UTC) - timedelta(days=1)
        )
    elif change == "unit_path":
        setup.orgunits.unit = unit(path="/Renamed")
    elif change == "window":
        assert setup.deleted.record is not None
        setup.deleted.record = replace(
            setup.deleted.record, within_estimated_restore_window=False
        )

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview, session=session)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_STATE_CHANGED
    assert setup.factory.write_calls() == []
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "rejected"


def test_expired_confirmation_cannot_execute(db_session: Session) -> None:
    setup = setup_service(db_session, [""])
    preview = authorize(setup)
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    confirmation.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_EXPIRED
    assert setup.factory.write_calls() == []


def test_delete_and_restore_approvals_are_not_interchangeable(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    token = reauthenticate(setup)
    grant = db_session.query(WorkspaceTenantReauthenticationGrant).one()

    grant.purpose = "google_workspace_user_delete"
    grant.operation = "user_delete"
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as delete_grant:
        preview_with(setup, token)
    assert (
        delete_grant.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_REAUTHENTICATION_REQUIRED
    )
    db_session.rollback()

    grant = db_session.query(WorkspaceTenantReauthenticationGrant).one()
    grant.purpose = "google_workspace_user_undelete"
    grant.operation = "user_undelete"
    db_session.commit()
    preview = preview_with(setup, token)
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    confirmation.operation = "user_delete"
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as delete_confirmation:
        execute(setup, preview)
    assert (
        delete_confirmation.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_INVALID
    )
    assert setup.factory.write_calls() == []


def test_restore_confirmation_cannot_execute_a_delete(db_session: Session) -> None:
    from app.services.google_workspace_user_delete import GoogleWorkspaceUserDeleteService

    setup = setup_service(db_session, [])
    preview = authorize(setup)
    delete_service = GoogleWorkspaceUserDeleteService(
        db_session,
        setup.service.user_updates,
        setup.service.deleted_users,
        setup.service.settings,
    )

    with pytest.raises(GoogleWorkspaceError) as raised:
        delete_service.execute(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            typed_confirmation=preview.typed_confirmation,
            reason="offboarding",
            data_impact_acknowledged=True,
            session_binding=SESSION,
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_INVALID
    assert setup.factory.write_calls() == []


def test_reauthentication_is_single_use_and_session_bound(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    token = reauthenticate(setup)

    with pytest.raises(GoogleWorkspaceError) as wrong_session:
        preview_with(setup, token, session="another-session")
    assert (
        wrong_session.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_REAUTHENTICATION_REQUIRED
    )
    db_session.rollback()
    preview_with(setup, token)
    db_session.query(GoogleWorkspaceUserUpdateConfirmation).delete()
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as reused:
        preview_with(setup, token)
    assert (
        reused.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_REAUTHENTICATION_REQUIRED
    )


def _delete_row(setup: Setup, status: str, *, expires_in: timedelta) -> Any:
    return GoogleWorkspaceUserUpdateConfirmation(
        organization_id=setup.organization.id,
        customer_id=setup.organization.customer_id,
        connector_config_id=setup.connector.id,
        connector_config_revision=setup.connector.connection_config_revision,
        actor_user_id=setup.actor.id,
        google_customer_id="C-google-1",
        target_google_id=TARGET_ID,
        expected_primary_email=TARGET_EMAIL,
        destination_email_key=None,
        operation="user_delete",
        changed_fields='["account"]',
        requested_changes_digest="d" * 64,
        state_fingerprint="e" * 64,
        token_digest="2" * 64,
        status=status,
        expires_at=datetime.now(UTC) + expires_in,
        consumed_at=None if status == "pending" else datetime.now(UTC),
    )


@pytest.mark.parametrize(
    "status, expires_in",
    [
        ("unknown", timedelta(minutes=-5)),
        ("executing", timedelta(minutes=-5)),
        ("pending", timedelta(minutes=4)),
    ],
)
def test_unresolved_delete_for_same_target_blocks_restore_preview(
    db_session: Session, status: str, expires_in: timedelta
) -> None:
    setup = setup_service(db_session, [])
    token = reauthenticate(setup)
    db_session.add(_delete_row(setup, status, expires_in=expires_in))
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        preview_with(setup, token)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_DELETE_UNRESOLVED
    assert "Finish or reconcile that deletion" in str(raised.value)
    row = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    assert row.operation == "user_delete" and row.status == status


@pytest.mark.parametrize("status", ["succeeded", "reconciled"])
def test_restore_preview_replaces_a_just_completed_delete_row(
    db_session: Session, status: str
) -> None:
    """A completed delete no longer blocks restore for its five-minute confirmation lifetime."""

    setup = setup_service(db_session, [""])
    token = reauthenticate(setup)
    db_session.add(_delete_row(setup, status, expires_in=timedelta(minutes=4)))
    db_session.commit()

    preview = preview_with(setup, token)

    assert preview.replaced_completed_delete is True
    row = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    assert row.operation == "user_undelete" and row.status == "pending"
    assert execute(setup, preview).outcome == "restore_accepted"
    assert len(setup.factory.write_calls()) == 1


def test_restore_preview_without_prior_delete_row_does_not_claim_a_replacement(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [])
    assert authorize(setup).replaced_completed_delete is False


def test_completed_delete_on_another_family_still_blocks_restore(db_session: Session) -> None:
    """Only the replaced delete row is ignored; other unresolved user claims still conflict."""

    from app.models import GoogleWorkspaceUserStatusConfirmation

    setup = setup_service(db_session, [])
    token = reauthenticate(setup)
    db_session.add(_delete_row(setup, "succeeded", expires_in=timedelta(minutes=4)))
    db_session.add(
        GoogleWorkspaceUserStatusConfirmation(
            organization_id=setup.organization.id,
            customer_id=setup.organization.customer_id,
            connector_config_id=setup.connector.id,
            google_customer_id="C-google-1",
            actor_user_id=setup.actor.id,
            operation="reactivate",
            target_google_id=TARGET_ID,
            target_primary_email=TARGET_EMAIL,
            expected_suspended=True,
            requested_suspended=False,
            token_digest="3" * 64,
            status="unknown",
            expires_at=datetime.now(UTC) - timedelta(minutes=5),
        )
    )
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        preview_with(setup, token)

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_USED


def test_conflict_from_google_is_definitive_failure_and_not_retried(db_session: Session) -> None:
    error = HttpError(Response({"status": "409"}), b'{"error":{"message":"private detail"}}')
    setup = setup_service(db_session, [error])
    preview = authorize(setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, preview)

    assert "private detail" not in str(raised.value)
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "failed"
    assert len(setup.factory.write_calls()) == 1


def test_ambiguous_restore_is_unknown_and_reconciles_read_only(db_session: Session) -> None:
    setup = setup_service(db_session, [TimeoutError("timeout marker")])
    preview = authorize(setup)

    with pytest.raises(UserUndeleteAmbiguousError) as raised:
        execute(setup, preview)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "unknown"

    setup.lookup.active = replace(
        identity(TARGET_EMAIL, TARGET_ID), org_unit_path="/Returners", suspended=False
    )
    result = reconcile(setup, preview)

    assert result.status == "observed_active_unattributed"
    assert result.observed_state == "active"
    assert result.observed_org_unit_path == "/Returners"
    assert "fully restored" not in result.message
    assert len(setup.factory.write_calls()) == 1
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "reconciled"


def test_ambiguous_restore_still_deleted_closes_as_failed_without_retry(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [ConnectionError("network"), ""])
    preview = authorize(setup)
    with pytest.raises(UserUndeleteAmbiguousError):
        execute(setup, preview)

    result = reconcile(setup, preview)

    assert result.status == "observed_not_restored"
    assert result.observed_state == "deleted"
    assert "not retried" in result.message
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "failed"
    assert len(setup.factory.write_calls()) == 1
    # No longer blocked: a fresh, fully re-authorized restore review is possible.
    second = preview_with(setup, reauthenticate(setup))
    assert second.confirmation_token != preview.confirmation_token
    assert len(setup.factory.write_calls()) == 1


def test_stale_executing_restore_is_reconcilable_after_the_lease(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)
    row = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    row.status = "executing"
    row.consumed_at = datetime.now(UTC) - timedelta(minutes=2)
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as within_lease:
        reconcile(setup, preview)
    assert (
        within_lease.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_RECONCILIATION_NOT_AVAILABLE
    )

    row.consumed_at = datetime.now(UTC) - EXECUTION_LEASE - timedelta(seconds=1)
    db_session.commit()
    setup.lookup.active = replace(identity(TARGET_EMAIL, TARGET_ID), org_unit_path="/Elsewhere")
    result = reconcile(setup, preview)

    assert result.status == "observed_active_unattributed"
    assert result.observed_org_unit_path == "/Elsewhere"
    assert setup.factory.write_calls() == []
    db_session.expire_all()
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "reconciled"


def test_reconciliation_only_for_unknown_restore(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    preview = authorize(setup)

    with pytest.raises(GoogleWorkspaceError) as raised:
        reconcile(setup, preview)

    assert (
        raised.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_RECONCILIATION_NOT_AVAILABLE
    )


def test_recovery_lockdown_fails_closed(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    setup.service.settings.google_workspace_recovery_lockdown = True

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup)

    assert raised.value.code == GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN
    assert setup.deleted.calls == []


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
            reason="deleted_in_error",
            org_unit_id=OU_ID,
            restore_limits_acknowledged=True,
            session_binding=SESSION,
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_INVALID
    assert second.factory.calls == []
    assert first.factory.calls == []
    assert second.deleted.calls == []


def _result() -> UserUndeleteResult:
    return UserUndeleteResult(
        target_google_id="immutable-user-1",
        primary_email="person@example.test",
        org_unit_path="/Returners",
        outcome="restore_accepted",
        message="Google accepted the restore request for the account.",
    )


def test_restore_endpoint_audits_without_secrets_or_identities(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization = create_organization(client, auth_headers, None, "Restore Audit Org")
    token = "safe-synthetic-confirmation-token-1234567890"
    fake = type("FakeRestore", (), {"execute": lambda self, **kwargs: _result()})()

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserUndeleteService.from_settings",
        return_value=fake,
    ):
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/undelete",
            json={
                "confirmation_token": token,
                "typed_confirmation": "RESTORE person@example.test",
                "reason": "deleted_in_error",
                "org_unit_id": OU_ID,
                "restore_limits_acknowledged": True,
            },
            headers=auth_headers,
        )

    assert response.status_code == 200
    assert response.json()["outcome"] == "restore_accepted"
    assert response.headers["cache-control"] == "no-store, max-age=0"
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.user.undeleted")
    )
    assert event is not None
    assert event.object_id == "immutable-user-1"
    assert event.metadata_json == {
        "lifecycle_operation": "user_undelete",
        "reason_category": "deleted_in_error",
        "former_administrator": "none",
        "org_unit_id": OU_ID,
        "outcome": "restore_accepted",
        "confirmation_consumed": True,
    }
    assert token not in str(event.metadata_json)
    assert "person@example.test" not in str(event.metadata_json)


def test_ambiguous_restore_endpoint_reports_reconciliation_and_audits_unknown(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization = create_organization(client, auth_headers, None, "Restore Unknown Org")
    correlation = uuid4()

    def raise_ambiguous(self: Any, **kwargs: Any) -> None:
        raise UserUndeleteAmbiguousError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, correlation)

    fake = type("FakeRestore", (), {"execute": raise_ambiguous})()
    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserUndeleteService.from_settings",
        return_value=fake,
    ):
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/undelete",
            json={
                "confirmation_token": "x" * 40,
                "typed_confirmation": "RESTORE person@example.test",
                "reason": "deleted_in_error",
                "org_unit_id": OU_ID,
                "restore_limits_acknowledged": True,
            },
            headers=auth_headers,
        )

    assert response.status_code == 504
    assert response.json()["detail"]["reconciliation_available"] is True
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.user.undeleted")
    )
    assert event is not None and event.outcome == "unknown"
    assert event.metadata_json["correlation_id"] == str(correlation)


def test_super_admin_requirement_maps_to_forbidden(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    organization = create_organization(client, auth_headers, None, "Restore Super Admin Org")

    def refuse(self: Any, **kwargs: Any) -> None:
        raise GoogleWorkspaceError(
            GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_SUPER_ADMIN_REQUIRED
        )

    fake = type("FakeRestore", (), {"reauthenticate": refuse})()
    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserUndeleteService.from_settings",
        return_value=fake,
    ):
        response = client.post(
            f"/api/v1/organizations/{organization['id']}"
            "/google-workspace/users/undelete/reauthenticate",
            json={"target_google_id": "u", "primary_email": "u@example.test", "password": "x"},
            headers=auth_headers,
        )

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "google_user_undelete_super_admin_required"


@pytest.mark.parametrize(
    "path, body",
    [
        (
            "undelete/reauthenticate",
            {"target_google_id": "u", "primary_email": "u@example.test", "password": "x"},
        ),
        (
            "undelete/preview",
            {
                "target_google_id": "u",
                "primary_email": "u@example.test",
                "org_unit_id": OU_ID,
                "reason": "deleted_in_error",
                "restore_limits_acknowledged": True,
                "reauthentication_token": "x" * 40,
            },
        ),
        (
            "undelete",
            {
                "confirmation_token": "x" * 40,
                "typed_confirmation": "RESTORE u@example.test",
                "reason": "deleted_in_error",
                "org_unit_id": OU_ID,
                "restore_limits_acknowledged": True,
            },
        ),
        (
            "undelete/reconcile",
            {
                "confirmation_token": "x" * 40,
                "reason": "deleted_in_error",
                "org_unit_id": OU_ID,
                "restore_limits_acknowledged": True,
            },
        ),
    ],
)
@pytest.mark.parametrize("role", ["customer_user", "customer_viewer", "customer_admin"])
def test_restore_endpoints_require_highest_wgasuite_role(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
    path: str,
    body: dict[str, Any],
    role: str,
) -> None:
    customer = create_customer(client, auth_headers, f"Restore RBAC {path} {role}")
    organization = create_organization(client, auth_headers, customer["id"], "Restore RBAC")
    operator = add_user(db_session, f"restore-{role}-{path.replace('/', '-')}@example.test")
    add_membership(db_session, operator, customer["id"], role)

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserUndeleteService.from_settings"
    ) as from_settings:
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/{path}",
            json=body,
            headers=login_headers(client, operator.email),
        )

    assert response.status_code == 403
    if role == "customer_admin":
        assert response.json()["detail"]["code"] == "google_user_undelete_platform_admin_required"
        event = db_session.scalar(
            select(AuditEvent).where(
                AuditEvent.reason == "google_user_undelete_platform_admin_required"
            )
        )
        assert event is not None and event.outcome == "rejected"
    from_settings.assert_not_called()


def test_platform_support_cannot_restore(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    customer = create_customer(client, auth_headers, "Restore Support Customer")
    organization = create_organization(client, auth_headers, customer["id"], "Restore Support")
    support = add_user(db_session, "restore-support@example.test", role="platform_support")

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserUndeleteService.from_settings"
    ) as from_settings:
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/undelete",
            json={
                "confirmation_token": "x" * 40,
                "typed_confirmation": "RESTORE u@example.test",
                "reason": "deleted_in_error",
                "org_unit_id": OU_ID,
                "restore_limits_acknowledged": True,
            },
            headers=login_headers(client, support.email),
        )

    assert response.status_code == 403
    from_settings.assert_not_called()


def test_customer_admin_keeps_delete_access(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    customer = create_customer(client, auth_headers, "Delete Still Customer Admin")
    organization = create_organization(client, auth_headers, customer["id"], "Delete Admin Org")
    admin = add_user(db_session, "delete-still-admin@example.test")
    add_membership(db_session, admin, customer["id"], "customer_admin")
    from app.services.google_workspace_user_delete import UserDeleteResult

    fake = type(
        "FakeDelete",
        (),
        {
            "execute": lambda self, **kwargs: UserDeleteResult(
                target_google_id="u-1",
                primary_email="u@example.test",
                outcome="deleted",
                message="Google accepted the deletion request.",
            )
        },
    )()
    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserDeleteService.from_settings",
        return_value=fake,
    ):
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/delete",
            json={
                "confirmation_token": "x" * 40,
                "typed_confirmation": "DELETE u@example.test",
                "reason": "offboarding",
                "data_impact_acknowledged": True,
            },
            headers=login_headers(client, admin.email),
        )

    assert response.status_code == 200


def test_restore_request_validation_never_reflects_password(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    organization = create_organization(client, auth_headers, None, "Restore Validation Org")
    marker = "fictional-restore-password-marker"

    response = client.post(
        f"/api/v1/organizations/{organization['id']}"
        "/google-workspace/users/undelete/reauthenticate",
        json={
            "target_google_id": "u",
            "primary_email": "u@example.test",
            "password": {"nested": marker},
        },
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert marker not in response.text


def test_restore_request_rejects_org_unit_path_instead_of_id(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    organization = create_organization(client, auth_headers, None, "Restore Path Org")

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserUndeleteService.from_settings"
    ) as from_settings:
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/undelete",
            json={
                "confirmation_token": "x" * 40,
                "typed_confirmation": "RESTORE u@example.test",
                "reason": "deleted_in_error",
                "org_unit_id": "/Returners",
                "restore_limits_acknowledged": True,
            },
            headers=auth_headers,
        )

    assert response.status_code == 422
    from_settings.assert_not_called()


def test_customer_admin_of_other_tenant_cannot_restore(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    own = create_customer(client, auth_headers, "Restore Own")
    other = create_customer(client, auth_headers, "Restore Other")
    other_org = create_organization(client, auth_headers, other["id"], "Restore Other Org")
    admin = add_user(db_session, "restore-own-admin@example.test")
    add_membership(db_session, admin, own["id"], "customer_admin")

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceUserUndeleteService.from_settings"
    ) as from_settings:
        response = client.post(
            f"/api/v1/organizations/{other_org['id']}/google-workspace/users/undelete",
            json={
                "confirmation_token": "x" * 40,
                "typed_confirmation": "RESTORE u@example.test",
                "reason": "deleted_in_error",
                "org_unit_id": OU_ID,
                "restore_limits_acknowledged": True,
            },
            headers=login_headers(client, admin.email),
        )

    assert response.status_code in {403, 404}
    from_settings.assert_not_called()


def test_tenant_disable_invalidates_pending_restore_confirmation_and_grants(
    db_session: Session, tmp_path: Any
) -> None:
    from tests.test_workspace_connection_replacement import active_tenant
    from tests.test_workspace_tenant_lifecycle import lifecycle_service, request

    actor, customer, organization, connector, _ = active_tenant(db_session, tmp_path)
    grant = WorkspaceTenantReauthenticationGrant(
        actor_user_id=actor.id,
        purpose="google_workspace_user_undelete",
        customer_id=customer.id,
        organization_id=organization.id,
        connector_config_id=connector.id,
        connector_config_revision=connector.connection_config_revision,
        target_google_id="synthetic-deleted-user",
        operation="user_undelete",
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
        target_google_id="synthetic-deleted-user",
        expected_primary_email="fixture@example.invalid",
        destination_email_key=None,
        operation="user_undelete",
        changed_fields='["account","org_unit"]',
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


# --- DIR-001.5: an unresolved user-security write never blocks a restore ---------------------


def _unresolved_security_write(setup: Setup, db: Session, status: str) -> None:
    """An unknown or crashed executing token/app-password delete on the (now deleted) user."""

    grant = WorkspaceTenantReauthenticationGrant(
        actor_user_id=setup.actor.id,
        purpose="google_workspace_user_security_write",
        token_digest=uuid4().hex + uuid4().hex,
        expires_at=datetime.now(UTC) - timedelta(minutes=30),
        created_at=datetime.now(UTC) - timedelta(minutes=35),
    )
    db.add(grant)
    db.flush()
    db.add(
        GoogleWorkspaceUserSecurityConfirmation(
            organization_id=setup.organization.id,
            customer_id=setup.organization.customer_id,
            connector_config_id=setup.connector.id,
            connector_config_revision=setup.connector.connection_config_revision,
            actor_user_id=setup.actor.id,
            session_binding_digest="s" * 64,
            reauthentication_grant_id=grant.id,
            google_customer_id="C0synthetic",
            target_google_id=TARGET_ID,
            expected_primary_email=TARGET_EMAIL,
            operation="oauth_app_revoke",
            item_key="123456789-synthetic.apps.googleusercontent.com",
            item_claim="123456789-synthetic.apps.googleusercontent.com",
            state_fingerprint="0" * 64,
            token_digest=uuid4().hex + uuid4().hex,
            status=status,
            expires_at=datetime.now(UTC) - timedelta(minutes=25),
            consumed_at=datetime.now(UTC) - timedelta(minutes=26),
        )
    )
    db.commit()


@pytest.mark.parametrize("status", ["unknown", "executing"])
def test_unresolved_security_write_does_not_block_restore(
    db_session: Session, status: str
) -> None:
    setup = setup_service(db_session, [""])
    _unresolved_security_write(setup, db_session, status)
    # It still blocks the other user write families for this user ...
    assert conflicting_user_mutation_exists(
        db_session, organization_id=setup.organization.id, target_google_id=TARGET_ID
    )

    # ... but not the restore, the only way to make it reconcilable again.
    preview = authorize(setup)
    assert execute(setup, preview).outcome == "restore_accepted"
    assert len(setup.factory.write_calls()) == 1
    security = db_session.scalars(select(GoogleWorkspaceUserSecurityConfirmation)).one()
    assert security.status == status


def test_active_sibling_user_write_still_blocks_restore(db_session: Session) -> None:
    setup = setup_service(db_session, [""])
    db_session.add(
        GoogleWorkspaceUserStatusConfirmation(
            organization_id=setup.organization.id,
            customer_id=setup.organization.customer_id,
            connector_config_id=setup.connector.id,
            google_customer_id="C0synthetic",
            actor_user_id=setup.actor.id,
            operation="suspend",
            target_google_id=TARGET_ID,
            target_primary_email=TARGET_EMAIL,
            expected_suspended=False,
            requested_suspended=True,
            token_digest=uuid4().hex + uuid4().hex,
            status="unknown",
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        )
    )
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as blocked:
        authorize(setup)
    assert blocked.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_USED
    assert setup.factory.write_calls() == []
