"""DIR-001.5 guarded single-item user-security writes. All Google calls are mocked."""

from __future__ import annotations

import ast
import inspect
import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError
from httplib2 import Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.api.deps import get_current_session_binding
from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import (
    DIRECTORY_USER_READONLY_SCOPE,
    DIRECTORY_USER_SECURITY_SCOPE,
    CredentialProviderRegistry,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.main import app
from app.models import (
    AuditEvent,
    ConnectorConfig,
    CustomerMembership,
    GoogleWorkspaceUserSecurityConfirmation,
    GoogleWorkspaceUserStatusConfirmation,
    User,
    WorkspaceTenantReauthenticationGrant,
)
from app.services import google_workspace_user_security_writes as writes_module
from app.services import (
    workspace_connection_replacement,
    workspace_tenant_lifecycle,
    workspace_tenant_removal,
)
from app.services.google_workspace_admin_roles import WorkspaceUserRoleAssignmentInventory
from app.services.google_workspace_mutation_safety import (
    BoundedReconciliationWindow,
    confirmation_token_digest,
    conflicting_user_mutation_exists,
)
from app.services.google_workspace_user_lifecycle import EXECUTION_LEASE
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult
from app.services.google_workspace_user_security_writes import (
    ALLOWED_GOOGLE_METHODS,
    TYPED_ACKNOWLEDGEMENT,
    GoogleWorkspaceUserSecurityWriteService,
    SecurityWriteAmbiguousError,
    SecurityWritePreview,
)
from tests.conftest import DEMO_PASSWORD
from tests.orgunit_write_fakes import role_assignment
from tests.test_customer_data_scoping import (
    add_membership,
    add_user,
    create_customer,
    create_organization,
    login_headers,
)
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_foundation import (
    FakeBaseCredentials,
    InMemoryCredentialProvider,
    create_tenant_data,
)

SESSION = "session-binding"
OTHER_SESSION = "other-session-binding"
CUSTOMER = "C0synthetic"
ADMIN_ID = "100000000000000000009"
USER_ID = "100000000000000000001"
USER_EMAIL = "synthetic.user@example.com"
CLIENT_ID = "123456789-synthetic.apps.googleusercontent.com"
OTHER_CLIENT_ID = "987654321-other.apps.googleusercontent.com"
CODE_ID = 42
TYPED_REVOKE = f"REVOKE APP {CLIENT_ID}"
TYPED_ASP = f"DELETE APP PASSWORD {CODE_ID}"
BASE = "/api/v1/organizations/{org}/google-workspace/users/security"
WRITE_METHODS = frozenset({"tokens.delete", "asps.delete"})


def http_error(status: int, reason: str | None = None) -> HttpError:
    content = json.dumps({"error": {"errors": [{"reason": reason}]}}).encode() if reason else b"{}"
    return HttpError(Response({"status": str(status)}), content)


def token_item(client_id: str = CLIENT_ID, scopes: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "clientId": client_id,
        "displayText": "Synthetic Mail App",
        "anonymous": False,
        "nativeApp": False,
        "scopes": list(scopes or ("https://mail.google.com/",)),
    }


def asp_item(code_id: int = CODE_ID, name: str = "Synthetic phone") -> dict[str, Any]:
    return {"codeId": code_id, "name": name, "creationTime": "1700000000000"}


def user_result(**overrides: Any) -> GoogleWorkspaceUserLookupResult:
    values: dict[str, Any] = {
        "id": USER_ID,
        "customer_id": CUSTOMER,
        "full_name": "Synthetic User",
        "primary_email": USER_EMAIL,
        "aliases": [],
        "non_editable_aliases": [],
        "suspended": False,
        "archived": False,
        "org_unit_path": "/",
        "is_mailbox_setup": True,
        "matched_by": "id",
        "is_super_admin": False,
        "is_delegated_admin": False,
        "is_guest_user": False,
    }
    values.update(overrides)
    return GoogleWorkspaceUserLookupResult(**values)


@dataclass
class SecState:
    tokens: list[Any] = field(default_factory=lambda: [token_item()])
    asps: list[Any] = field(default_factory=lambda: [asp_item()])
    list_error: Exception | None = None
    delete_response: Any = ""
    delete_removes: bool = True
    target: GoogleWorkspaceUserLookupResult = field(default_factory=user_result)
    target_error: Exception | None = None
    admin_customer: str = CUSTOMER
    admin_super: bool = True
    target_assignments: tuple[Any, ...] = ()


class FakeRequest:
    def __init__(self, call: dict[str, Any], response: Any, after: Any = None) -> None:
        self.call = call
        self.response = response
        self.after = after

    def execute(self, **kwargs: Any) -> Any:
        self.call["execute_kwargs"] = kwargs
        if isinstance(self.response, Exception):
            raise self.response
        if self.after is not None:
            self.after()
        return self.response


class FakeClient:
    def __init__(self, factory: FakeFactory, kind: str) -> None:
        self.factory = factory
        self.kind = kind
        self.closed = False

    def _resource(self, name: str) -> Any:
        factory = self.factory
        kind = self.kind

        class Resource:
            def list(self, **kwargs: Any) -> FakeRequest:
                assert kind == "read", "list calls must use the read factory"
                call = {"method": f"{name}.list", "kwargs": kwargs}
                factory.calls.append(call)
                state = factory.state
                if state.list_error is not None:
                    return FakeRequest(call, state.list_error)
                items = state.tokens if name == "tokens" else state.asps
                return FakeRequest(call, {"items": list(items)})

            def delete(self, **kwargs: Any) -> FakeRequest:
                assert kind == "write", "delete calls must use the write factory"
                call = {"method": f"{name}.delete", "kwargs": kwargs}
                factory.calls.append(call)
                state = factory.state

                def remove() -> None:
                    if not state.delete_removes:
                        return
                    if name == "tokens":
                        state.tokens = [
                            item for item in state.tokens if item["clientId"] != kwargs["clientId"]
                        ]
                    else:
                        state.asps = [
                            item for item in state.asps if item["codeId"] != kwargs["codeId"]
                        ]

                return FakeRequest(call, state.delete_response, remove)

        return Resource()

    def tokens(self) -> Any:
        return self._resource("tokens")

    def asps(self) -> Any:
        return self._resource("asps")

    def close(self) -> None:
        self.closed = True


class FakeFactory:
    def __init__(self, state: SecState) -> None:
        self.state = state
        self.calls: list[dict[str, Any]] = []
        self.read_factory_calls: list[dict[str, Any]] = []
        self.write_factory_calls: list[dict[str, Any]] = []

    def for_user_security_reads(self, **kwargs: Any) -> FakeClient:
        self.read_factory_calls.append(kwargs)
        return FakeClient(self, "read")

    def for_user_security_writes(self, **kwargs: Any) -> FakeClient:
        self.write_factory_calls.append(kwargs)
        return FakeClient(self, "write")

    def writes(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["method"] in WRITE_METHODS]


class FakeLookup:
    def __init__(self, state: SecState) -> None:
        self.state = state
        self.by_id_calls = 0

    def lookup(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        return user_result(
            id=ADMIN_ID,
            customer_id=self.state.admin_customer,
            primary_email=kwargs["email"],
            full_name="Admin",
            is_super_admin=True,
        )

    def lookup_by_id(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        self.by_id_calls += 1
        if self.state.target_error is not None:
            raise self.state.target_error
        assert kwargs["user_id"] == self.state.target.id
        return self.state.target


class FakeRoles:
    def __init__(self, state: SecState) -> None:
        self.state = state
        self.calls: list[str] = []

    def list_user_assignments(self, **kwargs: Any) -> WorkspaceUserRoleAssignmentInventory:
        user_id = kwargs["user_id"]
        self.calls.append(user_id)
        if user_id == ADMIN_ID:
            assignments = (
                (role_assignment(ADMIN_ID, super_admin=True),)
                if self.state.admin_super
                else (role_assignment(ADMIN_ID, privileges=("USERS_RETRIEVE",)),)
            )
            return WorkspaceUserRoleAssignmentInventory(user_result(id=ADMIN_ID), assignments)
        return WorkspaceUserRoleAssignmentInventory(
            self.state.target, tuple(self.state.target_assignments)
        )


@dataclass
class Setup:
    service: GoogleWorkspaceUserSecurityWriteService
    state: SecState
    factory: FakeFactory
    lookup: FakeLookup
    roles: FakeRoles
    actor: Any
    organization: Any
    connector: ConnectorConfig


def build_service(db: Session, state: SecState) -> tuple[Any, FakeFactory, FakeLookup, FakeRoles]:
    factory = FakeFactory(state)
    lookup = FakeLookup(state)
    roles = FakeRoles(state)
    service = GoogleWorkspaceUserSecurityWriteService(
        db,
        factory,  # type: ignore[arg-type]
        lookup,  # type: ignore[arg-type]
        SimpleNamespace(
            google_workspace_recovery_lockdown=False,
            workspace_tenant_removal_reauthentication_minutes=5,
        ),  # type: ignore[arg-type]
        admin_roles=roles,  # type: ignore[arg-type]
        reconciliation_window=lambda: BoundedReconciliationWindow(
            poll_delays=(0.0, 0.5), sleeper=lambda _seconds: None
        ),
    )
    return service, factory, lookup, roles


def setup_service(db: Session, state: SecState | None = None) -> Setup:
    connector, actor = create_connector(db)
    state = state or SecState()
    service, factory, lookup, roles = build_service(db, state)
    return Setup(service, state, factory, lookup, roles, actor, connector.organization, connector)


def customer_admin(db: Session, setup: Setup) -> User:
    user = add_user(db, f"customer-admin-{uuid4().hex[:8]}@example.test")
    add_membership(db, user, str(setup.organization.customer_id), "customer_admin")
    db.refresh(user)
    return user


def reauthenticate(
    setup: Setup,
    *,
    operation: str = "oauth_app_revoke",
    actor: Any = None,
    session: str = SESSION,
    user_id: str = USER_ID,
) -> str:
    return setup.service.reauthenticate(
        actor=actor or setup.actor,
        organization_id=setup.organization.id,
        user_id=user_id,
        operation=operation,
        password=DEMO_PASSWORD,
        session_binding=session,
    ).reauthentication_token


def preview(
    setup: Setup,
    *,
    operation: str = "oauth_app_revoke",
    item_key: Any = CLIENT_ID,
    actor: Any = None,
    session: str = SESSION,
    token: str | None = None,
) -> SecurityWritePreview:
    return setup.service.preview(
        actor=actor or setup.actor,
        organization_id=setup.organization.id,
        user_id=USER_ID,
        operation=operation,
        item_key=item_key,
        reauthentication_token=token
        if token is not None
        else reauthenticate(setup, operation=operation, actor=actor, session=session),
        session_binding=session,
    )


def execute(
    setup: Setup,
    result: SecurityWritePreview,
    *,
    typed: str | None = None,
    actor: Any = None,
    session: str = SESSION,
) -> Any:
    return setup.service.execute(
        actor=actor or setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=result.confirmation_token,
        typed_confirmation=typed if typed is not None else result.typed_confirmation,
        session_binding=session,
    )


def confirmation(db: Session) -> GoogleWorkspaceUserSecurityConfirmation:
    db.expire_all()
    return db.scalars(select(GoogleWorkspaceUserSecurityConfirmation)).one()


def assert_only_allowed_methods(setup: Setup) -> None:
    assert {call["method"] for call in setup.factory.calls} <= ALLOWED_GOOGLE_METHODS


# --- happy paths ---------------------------------------------------------------------------


def test_revoke_sends_exactly_one_no_retry_tokens_delete_and_rejects_replay(
    db_session: Session,
) -> None:
    setup = setup_service(db_session)

    result = preview(setup)
    assert result.typed_confirmation == TYPED_REVOKE
    assert result.item_label == "Synthetic Mail App"
    assert result.scopes == ("https://mail.google.com/",)
    assert any("does not block the app" in warning for warning in result.impact_warnings)
    assert setup.factory.writes() == []
    row = confirmation(db_session)
    assert row.status == "pending" and row.token_digest != result.confirmation_token
    assert row.operation == "oauth_app_revoke" and row.item_key == CLIENT_ID

    outcome = execute(setup, result)

    assert outcome.outcome == "revoked" and outcome.item_key == CLIENT_ID
    [write] = setup.factory.writes()
    assert write["method"] == "tokens.delete"
    assert write["kwargs"] == {"userKey": USER_ID, "clientId": CLIENT_ID}
    assert write["execute_kwargs"] == {"num_retries": 0}
    assert setup.factory.write_factory_calls[0]["scopes"] == (DIRECTORY_USER_SECURITY_SCOPE,)
    assert all(
        call["kwargs"].get("fields", "").startswith("items(")
        and call["execute_kwargs"] == {"num_retries": 0}
        for call in setup.factory.calls
        if call["method"].endswith(".list")
    )
    assert confirmation(db_session).status == "succeeded"
    with pytest.raises(GoogleWorkspaceError) as replay:
        execute(setup, result)
    assert replay.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_USED
    assert len(setup.factory.writes()) == 1
    assert_only_allowed_methods(setup)


def test_app_password_delete_sends_one_asps_delete_by_integer_code_id(
    db_session: Session,
) -> None:
    setup = setup_service(db_session)

    result = preview(setup, operation="app_password_delete", item_key=str(CODE_ID))
    assert result.typed_confirmation == TYPED_ASP
    assert result.item_label == "Synthetic phone"
    assert result.creation_time == "1700000000000"
    outcome = execute(setup, result)

    assert outcome.outcome == "deleted"
    [write] = setup.factory.writes()
    assert write["method"] == "asps.delete"
    assert write["kwargs"] == {"userKey": USER_ID, "codeId": CODE_ID}
    assert write["execute_kwargs"] == {"num_retries": 0}
    assert confirmation(db_session).status == "succeeded"
    assert_only_allowed_methods(setup)


# --- reauthentication and confirmation ----------------------------------------------------


def test_preview_requires_a_grant_for_this_exact_user_and_operation(db_session: Session) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as missing:
        setup.service.preview(
            actor=setup.actor,
            organization_id=setup.organization.id,
            user_id=USER_ID,
            operation="oauth_app_revoke",
            item_key=CLIENT_ID,
            reauthentication_token=None,
            session_binding=SESSION,
        )
    assert missing.value.code == (
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REAUTHENTICATION_REQUIRED
    )

    asp_grant = reauthenticate(setup, operation="app_password_delete")
    with pytest.raises(GoogleWorkspaceError) as wrong_operation:
        preview(setup, token=asp_grant)
    assert wrong_operation.value.code == (
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REAUTHENTICATION_REQUIRED
    )

    other_session = reauthenticate(setup, session=OTHER_SESSION)
    with pytest.raises(GoogleWorkspaceError) as wrong_session:
        preview(setup, token=other_session)
    assert wrong_session.value.code == (
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REAUTHENTICATION_REQUIRED
    )

    grant = reauthenticate(setup)
    preview(setup, token=grant)
    with pytest.raises(GoogleWorkspaceError) as reused:
        preview(setup, token=grant)
    assert reused.value.code == (
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REAUTHENTICATION_REQUIRED
    )
    assert setup.factory.writes() == []


def test_wrong_password_never_issues_a_grant(db_session: Session) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as failed:
        setup.service.reauthenticate(
            actor=setup.actor,
            organization_id=setup.organization.id,
            user_id=USER_ID,
            operation="oauth_app_revoke",
            password="not-the-password",
            session_binding=SESSION,
        )
    assert failed.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REAUTHENTICATION_FAILED
    assert db_session.scalars(select(WorkspaceTenantReauthenticationGrant)).all() == []


def test_typed_confirmation_must_match_the_item(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = preview(setup)
    for typed in ("", f"REVOKE APP {OTHER_CLIENT_ID}", TYPED_REVOKE.lower(), TYPED_ASP):
        with pytest.raises(GoogleWorkspaceError) as wrong:
            execute(setup, result, typed=typed)
        assert wrong.value.code == (
            GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_TYPED_CONFIRMATION_INVALID
        )
    assert setup.factory.writes() == []
    assert execute(setup, result, typed=f"  {TYPED_REVOKE} ").outcome == "revoked"


def test_missing_item_refuses_preview_without_burning_the_grant(db_session: Session) -> None:
    setup = setup_service(db_session)
    grant = reauthenticate(setup)
    with pytest.raises(GoogleWorkspaceError) as missing:
        preview(setup, item_key=OTHER_CLIENT_ID, token=grant)
    assert missing.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_ITEM_NOT_FOUND
    grant_row = db_session.scalars(select(WorkspaceTenantReauthenticationGrant)).one()
    assert grant_row.consumed_at is None
    assert db_session.scalars(select(GoogleWorkspaceUserSecurityConfirmation)).all() == []


@pytest.mark.parametrize(
    "operation, item_key",
    [
        ("oauth_app_revoke", "has space"),
        ("oauth_app_revoke", ""),
        ("oauth_app_revoke", "x" * 501),
        ("oauth_app_revoke", "ünicode"),
        ("app_password_delete", "abc"),
        ("app_password_delete", "0"),
        ("app_password_delete", "-1"),
        ("app_password_delete", True),
        ("app_password_delete", "9" * 20),
        ("token_generate", CLIENT_ID),
    ],
)
def test_invalid_item_or_operation_is_refused_before_google(
    db_session: Session, operation: str, item_key: Any
) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as invalid:
        setup.service.preview(
            actor=setup.actor,
            organization_id=setup.organization.id,
            user_id=USER_ID,
            operation=operation,
            item_key=item_key,
            reauthentication_token="x" * 40,
            session_binding=SESSION,
        )
    assert invalid.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_INPUT_INVALID
    assert setup.factory.calls == []


def test_invalid_user_id_is_refused_before_google(db_session: Session) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as invalid:
        reauthenticate(setup, user_id="user@example.com")
    assert invalid.value.code == GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID
    assert setup.lookup.by_id_calls == 0


# --- state re-read immediately before the write -------------------------------------------


@pytest.mark.parametrize(
    "mutate, code",
    [
        (
            lambda s: setattr(
                s, "tokens", [token_item(scopes=("https://www.googleapis.com/auth/drive",))]
            ),
            GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_STATE_CHANGED,
        ),
        (
            lambda s: setattr(s, "tokens", []),
            GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_ITEM_NOT_FOUND,
        ),
        (
            lambda s: setattr(s, "tokens", [token_item(), token_item()]),
            GoogleWorkspaceErrorCode.GOOGLE_API_ERROR,
        ),
        (
            lambda s: setattr(s, "list_error", http_error(503)),
            GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE,
        ),
        (
            lambda s: setattr(s, "target", user_result(primary_email="renamed@example.com")),
            GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_STATE_CHANGED,
        ),
        (
            lambda s: setattr(s, "target", user_result(archived=True)),
            GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED,
        ),
    ],
)
def test_changed_state_rejects_the_confirmation_without_a_write(
    db_session: Session, mutate: Any, code: GoogleWorkspaceErrorCode
) -> None:
    setup = setup_service(db_session)
    result = preview(setup)
    mutate(setup.state)

    with pytest.raises(GoogleWorkspaceError) as changed:
        execute(setup, result)

    assert changed.value.code == code
    assert setup.factory.writes() == [] and setup.factory.write_factory_calls == []
    assert confirmation(db_session).status == "rejected"


def test_asp_rename_or_recreate_changes_the_fingerprint(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = preview(setup, operation="app_password_delete", item_key=CODE_ID)
    setup.state.asps = [asp_item(name="Renamed")]
    with pytest.raises(GoogleWorkspaceError) as changed:
        execute(setup, result)
    assert changed.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_STATE_CHANGED
    assert setup.factory.writes() == []


def test_session_or_connector_change_rejects_before_any_google_client(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = preview(setup)
    calls_after_preview = len(setup.factory.read_factory_calls)
    lookups_after_preview = setup.lookup.by_id_calls

    with pytest.raises(GoogleWorkspaceError) as other_session:
        execute(setup, result, session=OTHER_SESSION)
    assert other_session.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_STATE_CHANGED
    assert confirmation(db_session).status == "rejected"

    result = preview(setup)
    setup.connector.connection_config_revision += 1
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as revision:
        execute(setup, result)
    assert revision.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_STATE_CHANGED
    # Only the second reauthentication + preview reached Google; neither execute did.
    assert len(setup.factory.read_factory_calls) == calls_after_preview + 1
    assert setup.lookup.by_id_calls == lookups_after_preview + 2
    assert setup.factory.writes() == []


def test_another_actor_cannot_use_the_confirmation(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = preview(setup)
    other = customer_admin(db_session, setup)
    with pytest.raises(GoogleWorkspaceError) as foreign:
        execute(setup, result, actor=other)
    assert foreign.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_INVALID
    assert setup.factory.writes() == []


def test_expired_and_unknown_confirmations_never_write(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = preview(setup)
    db_session.execute(
        update(GoogleWorkspaceUserSecurityConfirmation).values(
            expires_at=datetime.now(UTC) - timedelta(seconds=1)
        )
    )
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as expired:
        execute(setup, result)
    assert expired.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_EXPIRED
    assert confirmation(db_session).status == "expired"
    with pytest.raises(GoogleWorkspaceError) as unknown:
        execute(setup, replace(result, confirmation_token="y" * 43))
    assert unknown.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_INVALID
    assert setup.factory.writes() == []


# --- protected targets and privileges ------------------------------------------------------


@pytest.mark.parametrize(
    "target, code",
    [
        (user_result(id=ADMIN_ID), GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED),
        (
            user_result(aliases=["admin@example.com"]),
            GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        ),
        (
            user_result(primary_email="admin@example.local"),
            GoogleWorkspaceErrorCode.GOOGLE_USER_SELF_PROTECTED,
        ),
        (user_result(is_guest_user=True), GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED),
        (user_result(is_guest_user=None), GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED),
        (user_result(archived=True), GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED),
        (
            user_result(deletion_time=datetime.now(UTC)),
            GoogleWorkspaceErrorCode.GOOGLE_USER_DELETED,
        ),
        (user_result(customer_id="C0other"), GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH),
    ],
)
def test_always_protected_targets_are_refused_even_for_platform_admins(
    db_session: Session, target: GoogleWorkspaceUserLookupResult, code: GoogleWorkspaceErrorCode
) -> None:
    setup = setup_service(db_session)
    setup.state.target = target
    with pytest.raises(GoogleWorkspaceError) as protected:
        setup.service.reauthenticate(
            actor=setup.actor,
            organization_id=setup.organization.id,
            user_id=target.id,
            operation="oauth_app_revoke",
            password=DEMO_PASSWORD,
            session_binding=SESSION,
        )
    assert protected.value.code == code
    assert setup.factory.calls == []


def test_service_account_target_is_protected(db_session: Session) -> None:
    setup = setup_service(db_session)
    setup.connector.service_account_email = "robot@project.iam.gserviceaccount.com"
    db_session.commit()
    setup.state.target = user_result(aliases=["robot@project.iam.gserviceaccount.com"])
    with pytest.raises(GoogleWorkspaceError) as protected:
        reauthenticate(setup)
    assert protected.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED


@pytest.mark.parametrize(
    "target, assignments",
    [
        (user_result(is_super_admin=True), ()),
        (user_result(is_delegated_admin=True), ()),
        (user_result(is_super_admin=None), ()),
        (user_result(), (role_assignment(USER_ID, privileges=("USERS_RETRIEVE",)),)),
    ],
)
def test_admin_targets_need_the_platform_admin_role(
    db_session: Session, target: GoogleWorkspaceUserLookupResult, assignments: tuple[Any, ...]
) -> None:
    setup = setup_service(db_session)
    setup.state.target = target
    setup.state.target_assignments = assignments
    operator = customer_admin(db_session, setup)

    with pytest.raises(GoogleWorkspaceError) as protected:
        reauthenticate(setup, actor=operator)
    assert protected.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_TARGET_PROTECTED

    # The highest WGASuite role may act on an administrator account.
    result = preview(setup)
    assert execute(setup, result).outcome == "revoked"
    assert len(setup.factory.writes()) == 1


def test_customer_admin_can_act_on_a_standard_user(db_session: Session) -> None:
    setup = setup_service(db_session)
    operator = customer_admin(db_session, setup)
    result = preview(setup, actor=operator)
    assert execute(setup, result, actor=operator).outcome == "revoked"
    assert USER_ID in setup.roles.calls


def test_promotion_to_admin_after_preview_blocks_a_customer_admin(db_session: Session) -> None:
    setup = setup_service(db_session)
    operator = customer_admin(db_session, setup)
    result = preview(setup, actor=operator)
    setup.state.target = user_result(is_super_admin=True)
    with pytest.raises(GoogleWorkspaceError) as protected:
        execute(setup, result, actor=operator)
    assert protected.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_TARGET_PROTECTED
    assert confirmation(db_session).status == "rejected"
    assert setup.factory.writes() == []


def test_delegated_subject_without_super_admin_role_is_refused(db_session: Session) -> None:
    setup = setup_service(db_session)
    setup.state.admin_super = False
    with pytest.raises(GoogleWorkspaceError) as refused:
        reauthenticate(setup)
    assert refused.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_PRIVILEGE_REQUIRED
    assert setup.lookup.by_id_calls == 0


def test_customer_user_cannot_use_the_service(db_session: Session) -> None:
    setup = setup_service(db_session)
    operator = add_user(db_session, "security-write-operator@example.test")
    add_membership(db_session, operator, str(setup.organization.customer_id), "customer_user")
    with pytest.raises(GoogleWorkspaceError) as denied:
        reauthenticate(setup, actor=operator)
    assert denied.value.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED
    assert setup.factory.calls == []


# --- write outcomes ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error, code",
    [
        (http_error(400, "invalid"), GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REJECTED),
        (http_error(412), GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REJECTED),
        (http_error(404), GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_ITEM_NOT_FOUND),
        (http_error(403), GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN),
        (
            http_error(403, "insufficientPermissions"),
            GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION,
        ),
    ],
)
def test_definitive_rejections_fail_without_retry(
    db_session: Session, error: Exception, code: GoogleWorkspaceErrorCode
) -> None:
    setup = setup_service(db_session)
    setup.state.delete_response = error
    result = preview(setup)
    with pytest.raises(GoogleWorkspaceError) as failed:
        execute(setup, result)
    assert failed.value.code == code
    assert not isinstance(failed.value, SecurityWriteAmbiguousError)
    assert len(setup.factory.writes()) == 1
    assert confirmation(db_session).status == "failed"


@pytest.mark.parametrize(
    "error",
    [TimeoutError("timed out"), http_error(503), http_error(500), ConnectionError("reset")],
)
def test_ambiguous_write_is_unknown_with_correlation_and_never_retried(
    db_session: Session, error: Exception
) -> None:
    setup = setup_service(db_session)
    setup.state.delete_response = error
    result = preview(setup)
    with pytest.raises(SecurityWriteAmbiguousError) as ambiguous:
        execute(setup, result)
    row = confirmation(db_session)
    assert ambiguous.value.correlation_id == str(row.id)
    assert row.status == "unknown" and row.consumed_at is not None
    assert len(setup.factory.writes()) == 1
    with pytest.raises(GoogleWorkspaceError) as blocked:
        preview(setup)
    assert blocked.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_UNRESOLVED
    assert len(setup.factory.writes()) == 1


def test_unresolved_item_does_not_block_another_item_of_the_same_user(
    db_session: Session,
) -> None:
    setup = setup_service(db_session)
    setup.state.tokens = [token_item(), token_item(OTHER_CLIENT_ID)]
    setup.state.delete_response = TimeoutError("timed out")
    with pytest.raises(SecurityWriteAmbiguousError):
        execute(setup, preview(setup))
    setup.state.delete_response = ""
    other = preview(setup, item_key=OTHER_CLIENT_ID)
    assert execute(setup, other).outcome == "revoked"


# --- reconciliation ------------------------------------------------------------------------


def _unknown(setup: Setup, *, removes: bool) -> SecurityWritePreview:
    setup.state.delete_response = TimeoutError("timed out")
    result = preview(setup)
    with pytest.raises(SecurityWriteAmbiguousError):
        execute(setup, result)
    setup.state.delete_response = ""
    if removes:
        setup.state.tokens = []
    return result


def test_reconcile_observes_absence_read_only(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = _unknown(setup, removes=True)
    writes_before = len(setup.factory.writes())

    reconciled = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=result.confirmation_token,
    )

    assert reconciled.status == "observed_absent_unattributed"
    assert reconciled.attempts == 1 and reconciled.resolved_by_original_actor is True
    assert confirmation(db_session).status == "reconciled"
    assert len(setup.factory.writes()) == writes_before
    assert_only_allowed_methods(setup)


def test_reconcile_present_after_window_is_failed_not_retried(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = _unknown(setup, removes=False)

    reconciled = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=result.confirmation_token,
    )

    assert reconciled.status == "observed_present"
    assert reconciled.attempts == 2
    assert "authorized again" in reconciled.message
    assert confirmation(db_session).status == "failed"
    assert len(setup.factory.writes()) == 1
    # The item is no longer blocked: a new, fully guarded preview is possible.
    preview(setup)


def test_reconcile_without_observation_stays_unknown(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = _unknown(setup, removes=False)
    setup.state.list_error = TimeoutError("timed out")

    reconciled = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=result.confirmation_token,
    )

    assert reconciled.status == "unknown"
    assert confirmation(db_session).status == "unknown"
    assert len(setup.factory.writes()) == 1


def test_reconcile_is_only_for_the_original_actor_and_unresolved_rows(
    db_session: Session,
) -> None:
    setup = setup_service(db_session)
    result = preview(setup)
    with pytest.raises(GoogleWorkspaceError) as pending:
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=result.confirmation_token,
        )
    assert pending.value.code == (
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
    )
    other = customer_admin(db_session, setup)
    with pytest.raises(GoogleWorkspaceError) as foreign:
        setup.service.reconcile(
            actor=other,
            organization_id=setup.organization.id,
            confirmation_token=result.confirmation_token,
        )
    assert foreign.value.code == (
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
    )


def test_resolve_unknown_by_another_admin_with_one_read(db_session: Session) -> None:
    setup = setup_service(db_session)
    _unknown(setup, removes=True)
    row = confirmation(db_session)
    other = customer_admin(db_session, setup)

    with pytest.raises(GoogleWorkspaceError) as wrong_ack:
        setup.service.resolve_unknown(
            actor=other,
            organization_id=setup.organization.id,
            correlation_id=row.id,
            typed_acknowledgement="acknowledge unknown",
        )
    assert wrong_ack.value.code == (
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
    )
    lists_before = sum(1 for call in setup.factory.calls if call["method"] == "tokens.list")

    resolved = setup.service.resolve_unknown(
        actor=other,
        organization_id=setup.organization.id,
        correlation_id=row.id,
        typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
    )

    assert resolved.status == "observed_absent_unattributed"
    assert resolved.resolved_by_original_actor is False
    assert sum(1 for call in setup.factory.calls if call["method"] == "tokens.list") == (
        lists_before + 1
    )
    assert confirmation(db_session).status == "reconciled"
    assert len(setup.factory.writes()) == 1


def test_resolve_unknown_handles_stale_executing_but_not_live_ones(db_session: Session) -> None:
    setup = setup_service(db_session)
    execute_result = preview(setup)
    row = confirmation(db_session)
    db_session.execute(
        update(GoogleWorkspaceUserSecurityConfirmation)
        .where(GoogleWorkspaceUserSecurityConfirmation.id == row.id)
        .values(status="executing", consumed_at=datetime.now(UTC))
    )
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as live:
        setup.service.resolve_unknown(
            actor=setup.actor,
            organization_id=setup.organization.id,
            correlation_id=row.id,
            typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
        )
    assert live.value.code == (
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
    )

    db_session.execute(
        update(GoogleWorkspaceUserSecurityConfirmation)
        .where(GoogleWorkspaceUserSecurityConfirmation.id == row.id)
        .values(consumed_at=datetime.now(UTC) - EXECUTION_LEASE - timedelta(seconds=1))
    )
    db_session.commit()
    resolved = setup.service.resolve_unknown(
        actor=setup.actor,
        organization_id=setup.organization.id,
        correlation_id=row.id,
        typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
    )
    assert resolved.status == "observed_present"
    assert resolved.previous_status == "executing"
    assert confirmation(db_session).status == "failed"
    assert execute_result.confirmation_token  # never executed; nothing was written
    assert setup.factory.writes() == []


@pytest.mark.parametrize("path", ["reconcile", "resolve"])
def test_reconciliation_refuses_another_google_customer_or_user(
    db_session: Session, path: str
) -> None:
    setup = setup_service(db_session)
    result = _unknown(setup, removes=True)
    row = confirmation(db_session)
    setup.state.target = user_result(customer_id="C0other")

    with pytest.raises(GoogleWorkspaceError) as refused:
        if path == "reconcile":
            setup.service.reconcile(
                actor=setup.actor,
                organization_id=setup.organization.id,
                confirmation_token=result.confirmation_token,
            )
        else:
            setup.service.resolve_unknown(
                actor=setup.actor,
                organization_id=setup.organization.id,
                correlation_id=row.id,
                typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
            )
    assert refused.value.code == (
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
    )
    assert confirmation(db_session).status == "unknown"


def test_reconciliation_requires_the_super_admin_preflight(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = _unknown(setup, removes=True)
    setup.state.admin_super = False
    with pytest.raises(GoogleWorkspaceError) as refused:
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=result.confirmation_token,
        )
    assert refused.value.code == (
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
    )
    assert confirmation(db_session).status == "unknown"


# --- tenant lifecycle wiring ---------------------------------------------------------------


def test_confirmations_are_part_of_tenant_removal_and_invalidation_guards() -> None:
    assert GoogleWorkspaceUserSecurityConfirmation in workspace_tenant_removal.CONFIRMATION_MODELS
    table = GoogleWorkspaceUserSecurityConfirmation.__tablename__
    for referenced in ("organizations", "connector_configs"):
        assert table in workspace_tenant_removal.KNOWN_REMOVAL_FK_TABLES[referenced]
    for module in (workspace_tenant_lifecycle, workspace_connection_replacement):
        assert "GoogleWorkspaceUserSecurityConfirmation" in inspect.getsource(module)


# --- static and factory guards -------------------------------------------------------------


def test_module_only_calls_list_and_delete_on_the_security_resources() -> None:
    tree = ast.parse(inspect.getsource(writes_module))
    attribute_calls = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    forbidden = {"insert", "invalidate", "generate", "update", "patch", "signOut", "turnOff"}
    # ``update`` appears only as the SQLAlchemy statement function, never as an attribute call.
    assert not attribute_calls & forbidden
    assert ALLOWED_GOOGLE_METHODS == {"tokens.list", "asps.list", "tokens.delete", "asps.delete"}


def test_write_factory_requires_customer_admin_and_the_security_scope(
    db_session: Session,
) -> None:
    organization, _, actor = create_tenant_data(db_session)
    builder_calls: list[tuple[tuple, dict]] = []

    def client_builder(*args: Any, **kwargs: Any) -> object:
        builder_calls.append((args, kwargs))
        return object()

    factory = GoogleWorkspaceClientFactory(
        db_session,
        CredentialProviderRegistry([InMemoryCredentialProvider()]),
        client_builder=client_builder,
    )
    with patch(
        "app.connectors.google_workspace_credentials."
        "service_account.Credentials.from_service_account_info",
        side_effect=[FakeBaseCredentials()],
    ) as constructor:
        factory.for_user_security_writes(
            actor=actor,
            organization_id=organization.id,
            scopes=(DIRECTORY_USER_SECURITY_SCOPE,),
        )
        with pytest.raises(GoogleWorkspaceError) as other_scope:
            factory.for_user_security_writes(
                actor=actor,
                organization_id=organization.id,
                scopes=(DIRECTORY_USER_READONLY_SCOPE,),
            )
    assert [call[0] for call in builder_calls] == [("admin", "directory_v1")]
    assert constructor.call_args_list[0].kwargs["scopes"] == (DIRECTORY_USER_SECURITY_SCOPE,)
    assert other_scope.value.code == GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION

    membership = db_session.scalars(
        select(CustomerMembership).where(CustomerMembership.user_id == actor.id)
    ).one()
    membership.role = "customer_user"
    db_session.commit()
    db_session.refresh(actor)
    with pytest.raises(GoogleWorkspaceError) as denied:
        factory.for_user_security_writes(
            actor=actor,
            organization_id=organization.id,
            scopes=(DIRECTORY_USER_SECURITY_SCOPE,),
        )
    assert denied.value.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED


# --- API -----------------------------------------------------------------------------------


def test_endpoints_bind_the_bearer_session_and_audit_ids_only(
    client: TestClient, db_session: Session
) -> None:
    setup = setup_service(db_session)
    headers = login_headers(client, setup.actor.email, DEMO_PASSWORD)
    url = BASE.format(org=setup.organization.id)
    with patch(
        "app.api.v1.user_security_writes.GoogleWorkspaceUserSecurityWriteService.from_settings",
        return_value=setup.service,
    ):
        reauth = client.post(
            url + "/reauthenticate",
            json={"user_id": USER_ID, "operation": "oauth_app_revoke", "password": DEMO_PASSWORD},
            headers=headers,
        )
        assert reauth.status_code == 200, reauth.text
        assert reauth.headers["cache-control"] == "no-store, max-age=0"
        previewed = client.post(
            url + "/preview",
            json={
                "user_id": USER_ID,
                "operation": "oauth_app_revoke",
                "item_key": CLIENT_ID,
                "reauthentication_token": reauth.json()["reauthentication_token"],
            },
            headers=headers,
        )
        assert previewed.status_code == 200, previewed.text
        assert previewed.headers["cache-control"] == "no-store, max-age=0"
        token = previewed.json()["confirmation_token"]
        assert previewed.json()["typed_confirmation"] == TYPED_REVOKE
        app.dependency_overrides[get_current_session_binding] = lambda: OTHER_SESSION
        try:
            other_session = client.post(
                url + "/execute",
                json={"confirmation_token": token, "typed_confirmation": TYPED_REVOKE},
                headers=headers,
            )
        finally:
            app.dependency_overrides.pop(get_current_session_binding, None)
        assert other_session.status_code == 409
        assert other_session.json()["detail"]["code"] == "user_security_write_state_changed"

        second = client.post(
            url + "/reauthenticate",
            json={
                "user_id": USER_ID,
                "operation": "app_password_delete",
                "password": DEMO_PASSWORD,
            },
            headers=headers,
        ).json()["reauthentication_token"]
        asp_preview = client.post(
            url + "/preview",
            json={
                "user_id": USER_ID,
                "operation": "app_password_delete",
                "item_key": str(CODE_ID),
                "reauthentication_token": second,
            },
            headers=headers,
        ).json()
        executed = client.post(
            url + "/execute",
            json={
                "confirmation_token": asp_preview["confirmation_token"],
                "typed_confirmation": TYPED_ASP,
            },
            headers=headers,
        )
    assert executed.status_code == 200, executed.text
    assert executed.headers["cache-control"] == "no-store, max-age=0"
    assert executed.json()["outcome"] == "deleted"
    assert len(setup.factory.writes()) == 1

    events = db_session.scalars(
        select(AuditEvent).where(AuditEvent.action.like("google_workspace.user_security.write%"))
    ).all()
    assert {event.action for event in events} >= {
        "google_workspace.user_security.write_reauthenticated",
        "google_workspace.user_security.write_previewed",
        "google_workspace.user_security.write_executed",
    }
    for event in events:
        text = str(event.metadata_json)
        assert token not in text and asp_preview["confirmation_token"] not in text
        assert DEMO_PASSWORD not in text
    done = next(
        event
        for event in events
        if event.action.endswith("write_executed") and event.outcome == "success"
    )
    assert done.object_id == USER_ID
    assert done.metadata_json["security_operation"] == "app_password_delete"
    assert done.metadata_json["item_id"] == str(CODE_ID)


def test_execute_endpoint_reports_ambiguous_outcome_with_correlation(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization = create_organization(client, auth_headers, None, "Security Unknown Org")
    correlation = uuid4()

    def raise_ambiguous(self: Any, **kwargs: Any) -> None:
        raise SecurityWriteAmbiguousError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, correlation)

    fake = type("FakeService", (), {"execute": raise_ambiguous})()
    with patch(
        "app.api.v1.user_security_writes.GoogleWorkspaceUserSecurityWriteService.from_settings",
        return_value=fake,
    ):
        response = client.post(
            BASE.format(org=organization["id"]) + "/execute",
            json={"confirmation_token": "x" * 40, "typed_confirmation": TYPED_REVOKE},
            headers=auth_headers,
        )
    assert response.status_code == 504
    assert response.json()["detail"]["reconciliation_available"] is True
    assert response.json()["detail"]["correlation_id"] == str(correlation)
    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "google_workspace.user_security.write_executed"
        )
    )
    assert event is not None and event.outcome == "unknown"


@pytest.mark.parametrize(
    "path, body",
    [
        (
            "/reauthenticate",
            {"user_id": USER_ID, "operation": "oauth_app_revoke", "password": "x"},
        ),
        (
            "/preview",
            {
                "user_id": USER_ID,
                "operation": "oauth_app_revoke",
                "item_key": CLIENT_ID,
                "reauthentication_token": "x" * 40,
            },
        ),
        ("/execute", {"confirmation_token": "x" * 40, "typed_confirmation": TYPED_REVOKE}),
        ("/reconcile", {"confirmation_token": "x" * 40}),
        (
            "/resolve-unknown",
            {"correlation_id": str(uuid4()), "typed_acknowledgement": TYPED_ACKNOWLEDGEMENT},
        ),
    ],
)
def test_endpoints_require_customer_admin(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
    path: str,
    body: dict[str, Any],
) -> None:
    customer = create_customer(client, auth_headers, f"Security RBAC {path.strip('/')}")
    organization = create_organization(client, auth_headers, customer["id"], "Security RBAC")
    operator = add_user(db_session, f"security-rbac{path.replace('/', '-')}@example.test")
    add_membership(db_session, operator, customer["id"], "customer_user")
    with patch(
        "app.api.v1.user_security_writes.GoogleWorkspaceUserSecurityWriteService.from_settings"
    ) as from_settings:
        response = client.post(
            BASE.format(org=organization["id"]) + path,
            json=body,
            headers=login_headers(client, operator.email),
        )
    assert response.status_code == 403
    from_settings.assert_not_called()


def test_request_validation_never_reflects_password_and_refuses_unknown_operations(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    organization = create_organization(client, auth_headers, None, "Security Validation Org")
    marker = "fictional-security-write-password-marker"
    response = client.post(
        BASE.format(org=organization["id"]) + "/reauthenticate",
        json={"user_id": USER_ID, "operation": "oauth_app_revoke", "password": {"n": marker}},
        headers=auth_headers,
    )
    assert response.status_code == 422
    assert marker not in response.text
    unknown = client.post(
        BASE.format(org=organization["id"]) + "/reauthenticate",
        json={"user_id": USER_ID, "operation": "backup_codes_invalidate", "password": "x"},
        headers=auth_headers,
    )
    assert unknown.status_code == 422


# --- review hardening: cross-workflow claims, stale rejects, foreign previews, history -----


def _sibling_status_row(setup: Setup, db: Session, *, status: str = "pending") -> Any:
    row = GoogleWorkspaceUserStatusConfirmation(
        organization_id=setup.organization.id,
        customer_id=setup.organization.customer_id,
        connector_config_id=setup.connector.id,
        google_customer_id=CUSTOMER,
        actor_user_id=setup.actor.id,
        operation="suspend",
        target_google_id=USER_ID,
        target_primary_email=USER_EMAIL,
        expected_suspended=False,
        requested_suspended=True,
        token_digest=uuid4().hex + uuid4().hex,
        status=status,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    db.add(row)
    db.commit()
    return row


def test_active_sibling_user_write_blocks_security_preview_and_execute(
    db_session: Session,
) -> None:
    setup = setup_service(db_session)
    result = preview(setup)
    sibling = _sibling_status_row(setup, db_session)
    with pytest.raises(GoogleWorkspaceError) as blocked_execute:
        execute(setup, result)
    assert blocked_execute.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_IN_PROGRESS
    # The preview stays usable for a retry once the sibling claim is gone.
    assert confirmation(db_session).status == "pending"
    setup.state.tokens = [token_item(), token_item(OTHER_CLIENT_ID)]
    with pytest.raises(GoogleWorkspaceError) as blocked_preview:
        preview(setup, item_key=OTHER_CLIENT_ID)
    assert blocked_preview.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_IN_PROGRESS
    assert setup.factory.writes() == []

    sibling.status = "rejected"
    db_session.commit()
    assert execute(setup, result).outcome == "revoked"


@pytest.mark.parametrize(
    "status, blocks",
    [("executing", True), ("unknown", True), ("pending", False), ("succeeded", False)],
)
def test_security_write_in_flight_blocks_sibling_user_writes(
    db_session: Session, status: str, blocks: bool
) -> None:
    setup = setup_service(db_session)
    preview(setup)
    db_session.execute(update(GoogleWorkspaceUserSecurityConfirmation).values(status=status))
    db_session.commit()
    assert (
        conflicting_user_mutation_exists(
            db_session, organization_id=setup.organization.id, target_google_id=USER_ID
        )
        is blocks
    )
    # The security family itself serializes per item, not per user.
    assert not conflicting_user_mutation_exists(
        db_session,
        organization_id=setup.organization.id,
        target_google_id=USER_ID,
        include_user_security=False,
    )


def test_security_rows_of_another_user_do_not_block_siblings(db_session: Session) -> None:
    setup = setup_service(db_session)
    preview(setup)
    db_session.execute(update(GoogleWorkspaceUserSecurityConfirmation).values(status="unknown"))
    db_session.commit()
    assert not conflicting_user_mutation_exists(
        db_session, organization_id=setup.organization.id, target_google_id="100000000000000000002"
    )


def test_stale_execute_cannot_reject_a_newer_preview_on_the_same_row(
    db_session: Session,
) -> None:
    setup = setup_service(db_session)
    stale = preview(setup)
    fresh = preview(setup)
    assert stale.confirmation_token != fresh.confirmation_token
    # The stale token no longer matches the row, so it is refused and leaves the row alone.
    with pytest.raises(GoogleWorkspaceError):
        execute(setup, stale)
    assert confirmation(db_session).status == "pending"
    # Even with a direct reject call for the reused row id, only the matching token rejects.
    row = confirmation(db_session)
    setup.service._reject_pending(row.id, stale.confirmation_token)
    assert confirmation(db_session).status == "pending"
    setup.service._reject_pending(row.id, fresh.confirmation_token)
    assert confirmation(db_session).status == "rejected"
    assert setup.factory.writes() == []


def test_failed_checks_reject_only_with_the_presented_token(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = preview(setup)
    setup.state.target = user_result(primary_email="renamed.user@example.com")
    with pytest.raises(GoogleWorkspaceError) as changed:
        execute(setup, result)
    assert changed.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_STATE_CHANGED
    assert confirmation(db_session).status == "rejected"


def test_unexpired_preview_of_another_actor_is_not_overwritten(db_session: Session) -> None:
    setup = setup_service(db_session)
    first = preview(setup)
    other = customer_admin(db_session, setup)
    with pytest.raises(GoogleWorkspaceError) as busy:
        preview(setup, actor=other)
    assert busy.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_IN_PROGRESS
    row = confirmation(db_session)
    assert row.actor_user_id == setup.actor.id and row.status == "pending"
    # The refused preview did not burn the other admin's reauthentication grant either.
    assert execute(setup, first).outcome == "revoked"

    # Once the first preview has expired, another admin may take the item over.
    setup.state.tokens = [token_item()]
    db_session.execute(
        update(GoogleWorkspaceUserSecurityConfirmation).values(
            status="pending", expires_at=datetime.now(UTC) - timedelta(seconds=1)
        )
    )
    db_session.commit()
    taken = preview(setup, actor=other)
    assert confirmation(db_session).actor_user_id == other.id
    assert taken.confirmation_token


def test_new_preview_preserves_succeeded_and_reconciled_history(db_session: Session) -> None:
    setup = setup_service(db_session)
    first = preview(setup)
    assert execute(setup, first).outcome == "revoked"
    setup.state.tokens = [token_item()]  # the app was authorized again
    second = preview(setup)
    db_session.expire_all()
    rows = db_session.scalars(select(GoogleWorkspaceUserSecurityConfirmation)).all()
    assert len(rows) == 2
    history = next(row for row in rows if row.status == "succeeded")
    live = next(row for row in rows if row.status == "pending")
    assert history.item_key == live.item_key == CLIENT_ID
    assert history.item_claim == f"{CLIENT_ID}#{history.id}"
    assert live.item_claim == CLIENT_ID
    assert execute(setup, second).outcome == "revoked"

    # Rejected/failed rows carry no history worth keeping and are reused in place.
    setup.state.tokens = [token_item()]
    third = preview(setup)
    db_session.execute(
        update(GoogleWorkspaceUserSecurityConfirmation)
        .where(GoogleWorkspaceUserSecurityConfirmation.item_claim == CLIENT_ID)
        .values(status="rejected")
    )
    db_session.commit()
    preview(setup)
    db_session.expire_all()
    assert len(db_session.scalars(select(GoogleWorkspaceUserSecurityConfirmation)).all()) == 3
    assert third.confirmation_token


@pytest.mark.parametrize(
    "pasted",
    [
        "ya29.fictional-secret-marker",  # passes client-ID normalization
        "fictional secret marker with spaces",  # fails normalization
    ],
)
def test_preview_failure_audit_never_contains_the_raw_item_input(
    client: TestClient, db_session: Session, pasted: str
) -> None:
    setup = setup_service(db_session)
    headers = login_headers(client, setup.actor.email, DEMO_PASSWORD)
    url = BASE.format(org=setup.organization.id)
    with patch(
        "app.api.v1.user_security_writes.GoogleWorkspaceUserSecurityWriteService.from_settings",
        return_value=setup.service,
    ):
        reauth = client.post(
            url + "/reauthenticate",
            json={"user_id": USER_ID, "operation": "oauth_app_revoke", "password": DEMO_PASSWORD},
            headers=headers,
        ).json()["reauthentication_token"]
        refused = client.post(
            url + "/preview",
            json={
                "user_id": USER_ID,
                "operation": "oauth_app_revoke",
                "item_key": pasted,
                "reauthentication_token": reauth,
            },
            headers=headers,
        )
    assert refused.status_code in {404, 422}
    assert pasted not in refused.text
    events = db_session.scalars(
        select(AuditEvent).where(
            AuditEvent.action == "google_workspace.user_security.write_previewed"
        )
    ).all()
    assert events
    for event in events:
        text = json.dumps(event.metadata_json)
        assert pasted not in text and "fictional" not in text
        assert "item_id" not in event.metadata_json
        assert len(event.metadata_json["item_ref"]) == 16


# --- attempt-bound transitions (kernel contract of PR #102) ----------------------------------


def test_late_conclusion_of_attempt_one_never_closes_attempt_two(db_session: Session) -> None:
    setup = setup_service(db_session)
    first = _unknown(setup, removes=False)
    first_digest = confirmation_token_digest(first.confirmation_token)
    assert (
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=first.confirmation_token,
        ).status
        == "observed_present"
    )
    setup.state.delete_response = TimeoutError("timed out")
    second = preview(setup)
    with pytest.raises(SecurityWriteAmbiguousError):
        execute(setup, second)
    row = confirmation(db_session)
    assert row.status == "unknown"

    # Attempt 1's late reconcile/resolve matches id + "unknown" but not the digest.
    assert not setup.service._finalize(row.id, "reconciled", first_digest)
    assert not setup.service._finish_execution(row.id, "succeeded", first_digest)
    with pytest.raises(GoogleWorkspaceError) as stale:
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=first.confirmation_token,
        )
    assert (
        stale.value.code
        == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
    )
    assert confirmation(db_session).status == "unknown"
    assert setup.service._finalize(
        row.id, "failed", confirmation_token_digest(second.confirmation_token)
    )
    assert confirmation(db_session).status == "failed"


def test_resolve_refuses_when_a_concurrent_resolver_concluded_first(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = setup_service(db_session)
    _unknown(setup, removes=True)
    row = confirmation(db_session)
    real = setup.service.observe_absent

    def racing(*args: Any, **kwargs: Any) -> bool:
        absent = real(*args, **kwargs)
        db_session.execute(
            update(GoogleWorkspaceUserSecurityConfirmation).values(status="reconciled")
        )
        db_session.commit()
        return absent

    monkeypatch.setattr(setup.service, "observe_absent", racing)
    with pytest.raises(GoogleWorkspaceError) as lost:
        setup.service.resolve_unknown(
            actor=customer_admin(db_session, setup),
            organization_id=setup.organization.id,
            correlation_id=row.id,
            typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
        )
    assert (
        lost.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
    )
    assert confirmation(db_session).status == "reconciled"


def test_history_move_is_refused_when_the_row_changed_after_the_read(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = setup_service(db_session)
    assert execute(setup, preview(setup)).outcome == "revoked"
    setup.state.tokens = [token_item()]
    real = writes_module.consume_reauthentication_grant

    def racing(db: Session, **kwargs: Any) -> Any:
        grant = real(db, **kwargs)
        # A concurrent request changes the succeeded row after this preview read it.
        db.execute(update(GoogleWorkspaceUserSecurityConfirmation).values(token_digest="e" * 64))
        return grant

    monkeypatch.setattr(writes_module, "consume_reauthentication_grant", racing)
    with pytest.raises(GoogleWorkspaceError) as refused:
        preview(setup)
    assert refused.value.code == GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_USED
    db_session.expire_all()
    [row] = db_session.scalars(select(GoogleWorkspaceUserSecurityConfirmation)).all()
    assert row.status == "succeeded" and row.item_claim == CLIENT_ID


def test_stale_sibling_recovery_does_not_release_a_security_write_in_flight(
    db_session: Session,
) -> None:
    """Both kernel protections hold together: ``own_model_recovering_stale`` skips only the
    caller's own stale row, never an executing/unknown security write of the same user."""

    setup = setup_service(db_session)
    sibling = _sibling_status_row(setup, db_session, status="unknown")
    sibling.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()
    kwargs: dict[str, Any] = {
        "organization_id": setup.organization.id,
        "target_google_id": USER_ID,
        "own_model_recovering_stale": GoogleWorkspaceUserStatusConfirmation,
    }
    assert conflicting_user_mutation_exists(
        db_session, **{**kwargs, "own_model_recovering_stale": None}
    )
    assert not conflicting_user_mutation_exists(db_session, **kwargs)

    sibling.status = "rejected"
    db_session.commit()
    preview(setup)
    db_session.execute(update(GoogleWorkspaceUserSecurityConfirmation).values(status="unknown"))
    sibling.status = "unknown"
    db_session.commit()
    assert conflicting_user_mutation_exists(db_session, **kwargs)
