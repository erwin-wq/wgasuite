from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError
from httplib2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_session_binding
from app.connectors.google_workspace_credentials import (
    DIRECTORY_GROUP_READONLY_SCOPE,
    DIRECTORY_GROUP_WRITE_SCOPE,
    DIRECTORY_USER_READONLY_SCOPE,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.main import app
from app.models import (
    AuditEvent,
    ConnectorConfig,
    GoogleWorkspaceGroupAliasConfirmation,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
)
from app.services.google_workspace_group_alias import (
    GROUP_ALIAS_LIMIT,
    GoogleWorkspaceGroupAliasService,
    GroupAliasAmbiguousError,
)
from app.services.google_workspace_groups import GoogleWorkspaceGroupsService
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult
from tests.group_alias_claims import group_alias_claim
from tests.test_customer_data_scoping import (
    add_membership,
    add_user,
    create_customer,
    create_organization,
    login_headers,
)
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_user_update import FakeDomains

GROUP_ID = "group-1"
GROUP_EMAIL = "team@example.test"
CUSTOMER = "customer-google-1"
SESSION = "session-binding-a"
WRITE_METHODS = {"groups.aliases.insert", "groups.aliases.delete"}


def not_found() -> HttpError:
    return HttpError(Response({"status": 404}), b"{}")


def http_error(status: int) -> HttpError:
    return HttpError(Response({"status": status}), b"{}")


class FakeRequest:
    def __init__(self, factory: FakeFactory, record: dict[str, Any]) -> None:
        self.factory = factory
        self.record = record

    def execute(self, **kwargs: Any) -> Any:
        self.record["execute_kwargs"] = kwargs
        if not self.factory.responses:
            raise AssertionError(f"unexpected Google request {self.record['method']}")
        response = self.factory.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeResource:
    def __init__(self, client: FakeClient, name: str) -> None:
        self.client = client
        self.name = name

    def aliases(self) -> FakeResource:
        return FakeResource(self.client, f"{self.name}.aliases")

    def __getattr__(self, method: str) -> Any:
        def invoke(**kwargs: Any) -> FakeRequest:
            record = {
                "method": f"{self.name}.{method}",
                "kwargs": kwargs,
                "scopes": self.client.scopes,
            }
            self.client.factory.calls.append(record)
            return FakeRequest(self.client.factory, record)

        return invoke


class FakeClient:
    def __init__(self, factory: FakeFactory, scopes: tuple[str, ...]) -> None:
        self.factory = factory
        self.scopes = scopes
        self.closed = False

    def groups(self) -> FakeResource:
        return FakeResource(self, "groups")

    def users(self) -> FakeResource:
        return FakeResource(self, "users")

    def close(self) -> None:
        self.closed = True


class FakeFactory:
    """Every Google request pops the next scripted response, in order."""

    def __init__(self, responses: list[Any] | None = None) -> None:
        self.responses: list[Any] = list(responses or [])
        self.calls: list[dict[str, Any]] = []
        self.constructed: list[tuple[str, tuple[str, ...]]] = []

    def for_directory_groups(self, **kwargs: Any) -> FakeClient:
        scopes = tuple(kwargs["scopes"])
        self.constructed.append(("groups", scopes))
        return FakeClient(self, scopes)

    def for_directory_users(self, **kwargs: Any) -> FakeClient:
        scopes = tuple(kwargs["scopes"])
        self.constructed.append(("users", scopes))
        return FakeClient(self, scopes)

    def writes(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["method"] in WRITE_METHODS]


def identity(email: str, google_id: str) -> GoogleWorkspaceUserLookupResult:
    return GoogleWorkspaceUserLookupResult(
        id=google_id,
        customer_id=CUSTOMER,
        full_name="Example User",
        primary_email=email,
        aliases=[],
        non_editable_aliases=[],
        suspended=False,
        archived=False,
        org_unit_path="/",
        is_mailbox_setup=True,
        matched_by="primary_email",
    )


class FakeLookup:
    def __init__(self) -> None:
        self.users = {"admin@example.com": identity("admin@example.com", "admin-1")}

    def lookup(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        email = str(kwargs["email"]).casefold()
        if email in self.users:
            return self.users[email]
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND)


def group(
    aliases: list[str] | None = None, non_editable: list[str] | None = None, **overrides: Any
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "id": GROUP_ID,
        "email": GROUP_EMAIL,
        "name": "Team",
        "aliases": aliases or [],
        "nonEditableAliases": non_editable or [],
        "directMembersCount": "2",
    }
    value.update(overrides)
    return value


def resolution(aliases: list[str] | None = None, **overrides: Any) -> list[Any]:
    value = group(aliases, **overrides)
    return [value, {"groups": [value]}]


def alias_list(*aliases: str, group_id: str = GROUP_ID) -> dict[str, Any]:
    return {
        "aliases": [
            {"id": group_id, "primaryEmail": GROUP_EMAIL, "alias": alias, "etag": "e"}
            for alias in aliases
        ]
    }


def add_preview_script(existing: list[str] | None = None) -> list[Any]:
    current = existing or []
    return [*resolution(current), alias_list(*current), not_found(), {"users": []}]


@dataclass
class Setup:
    service: GoogleWorkspaceGroupAliasService
    factory: FakeFactory
    lookup: FakeLookup
    connector: ConnectorConfig
    actor: Any
    organization_id: UUID


def setup_service(db: Session, responses: list[Any] | None = None) -> Setup:
    connector, actor = create_connector(db)
    connector.google_customer_id = CUSTOMER
    connector.identity_verification_status = "verified"
    db.commit()
    factory = FakeFactory(responses)
    lookup = FakeLookup()
    groups = GoogleWorkspaceGroupsService(db, factory, lookup)  # type: ignore[arg-type]
    service = GoogleWorkspaceGroupAliasService(
        db,
        factory,  # type: ignore[arg-type]
        groups,
        lookup,  # type: ignore[arg-type]
        FakeDomains(),  # type: ignore[arg-type]
    )
    return Setup(service, factory, lookup, connector, actor, connector.organization_id)


def preview_add(setup: Setup, alias: str = "sales@example.test", session: str = SESSION) -> Any:
    return setup.service.preview_add(
        actor=setup.actor,
        organization_id=setup.organization_id,
        group_google_id=GROUP_ID,
        alias=alias,
        session_binding=session,
    )


def preview_remove(setup: Setup, alias: str, session: str = SESSION) -> Any:
    return setup.service.preview_remove(
        actor=setup.actor,
        organization_id=setup.organization_id,
        group_google_id=GROUP_ID,
        alias=alias,
        session_binding=session,
    )


def execute(
    setup: Setup,
    preview: Any,
    *,
    session: str = SESSION,
    typed: str | None = None,
    organization_id: UUID | None = None,
    actor: Any = None,
) -> Any:
    return setup.service.execute(
        actor=actor or setup.actor,
        organization_id=organization_id or setup.organization_id,
        operation=preview.operation,
        confirmation_token=preview.confirmation_token,
        alias=preview.alias,
        typed_confirmation=typed if typed is not None else preview.alias,
        session_binding=session,
    )


def confirmation(db: Session) -> GoogleWorkspaceGroupAliasConfirmation:
    return db.scalars(select(GoogleWorkspaceGroupAliasConfirmation)).one()


# Inventory -----------------------------------------------------------------------------------


def test_inventory_separates_editable_and_non_editable_with_read_scope_only(
    db_session: Session,
) -> None:
    value = group(["sales@example.test"], ["team@domain-alias.test"])
    setup = setup_service(
        db_session, [value, {"groups": [value]}, alias_list("sales@example.test")]
    )

    result = setup.service.inventory(
        actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
    )

    assert result.primary_email == GROUP_EMAIL
    assert result.editable_aliases == ["sales@example.test"]
    assert result.non_editable_aliases == ["team@domain-alias.test"]
    assert result.eligible_domains == ["example.test"]
    assert result.alias_limit == GROUP_ALIAS_LIMIT
    assert [call["method"] for call in setup.factory.calls] == [
        "groups.get",
        "groups.list",
        "groups.aliases.list",
    ]
    assert setup.factory.calls[0]["kwargs"]["groupKey"] == GROUP_ID
    assert setup.factory.calls[1]["kwargs"]["customer"] == CUSTOMER
    assert setup.factory.calls[2]["kwargs"]["groupKey"] == GROUP_ID
    assert {scopes for _, scopes in setup.factory.constructed} == {
        (DIRECTORY_GROUP_READONLY_SCOPE,)
    }
    assert all(call["execute_kwargs"] == {"num_retries": 0} for call in setup.factory.calls)
    assert db_session.scalars(select(GoogleWorkspaceGroupAliasConfirmation)).all() == []


def test_inventory_rejects_alias_rows_owned_by_another_group(db_session: Session) -> None:
    setup = setup_service(
        db_session,
        [*resolution(["sales@example.test"]), alias_list("sales@example.test", group_id="other")],
    )
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.inventory(
            actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_LOOKUP_MISMATCH


def test_inventory_rejects_group_outside_verified_customer(db_session: Session) -> None:
    setup = setup_service(db_session, [group(), {"groups": []}])
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.inventory(
            actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH


def test_inventory_rejects_group_returned_for_a_different_immutable_id(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [group(id="group-2")])
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.inventory(
            actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_LOOKUP_MISMATCH


def test_connector_customer_mismatch_is_rejected_before_any_group_read(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [])
    setup.connector.google_customer_id = "another-customer"
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.inventory(
            actor=setup.actor, organization_id=setup.organization_id, group_google_id=GROUP_ID
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH
    assert setup.factory.calls == []


def test_actor_without_customer_admin_access_is_rejected_without_google_calls(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [])
    outsider = add_user(db_session, "outsider@example.test")
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.preview_add(
            actor=outsider,
            organization_id=setup.organization_id,
            group_google_id=GROUP_ID,
            alias="sales@example.test",
            session_binding=SESSION,
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED
    assert setup.factory.calls == []


# Preview -------------------------------------------------------------------------------------


def test_add_preview_persists_only_digest_and_all_bindings(db_session: Session) -> None:
    setup = setup_service(db_session, add_preview_script())
    result = preview_add(setup, "Sales@Example.Test")

    row = confirmation(db_session)
    assert result.alias == "sales@example.test"
    assert result.typed_confirmation == "sales@example.test"
    assert row.operation == "group_alias_add"
    assert row.alias_key == "sales@example.test"
    assert row.group_google_id == GROUP_ID
    assert row.expected_group_email == GROUP_EMAIL
    assert row.google_customer_id == CUSTOMER
    assert row.connector_config_id == setup.connector.id
    assert row.connector_config_revision == setup.connector.connection_config_revision
    assert row.session_binding_digest == SESSION
    assert row.status == "pending"
    assert row.token_digest != result.confirmation_token
    assert result.confirmation_token not in json.dumps(
        {key: str(value) for key, value in vars(row).items()}
    )
    assert setup.factory.writes() == []
    deleted_check = next(call for call in setup.factory.calls if call["method"] == "users.list")
    assert deleted_check["scopes"] == (DIRECTORY_USER_READONLY_SCOPE,)
    assert deleted_check["kwargs"]["customer"] == CUSTOMER
    assert deleted_check["kwargs"]["showDeleted"] == "true"


@pytest.mark.parametrize(
    ("aliases", "non_editable", "alias", "operation", "expected"),
    [
        ([], [], GROUP_EMAIL, "remove", "google_group_alias_non_editable"),
        ([], [], GROUP_EMAIL, "add", "google_group_alias_already_exists"),
        (
            [],
            ["team@domain-alias.test"],
            "team@domain-alias.test",
            "remove",
            "google_group_alias_non_editable",
        ),
        (["sales@example.test"], [], "sales@example.test", "add", "group_alias_exists"),
        ([], [], "missing@example.test", "remove", "google_group_alias_not_found"),
        ([], [], "sales@unverified.test", "add", "google_group_alias_domain_invalid"),
    ],
)
def test_preview_rejects_ineligible_alias_state(
    db_session: Session,
    aliases: list[str],
    non_editable: list[str],
    alias: str,
    operation: str,
    expected: str,
) -> None:
    if expected == "group_alias_exists":
        expected = "google_group_alias_already_exists"
    value = group(aliases, non_editable)
    setup = setup_service(db_session, [value, {"groups": [value]}, alias_list(*aliases)])
    with pytest.raises(GoogleWorkspaceError) as caught:
        if operation == "add":
            preview_add(setup, alias)
        else:
            preview_remove(setup, alias)
    assert caught.value.code.value == expected
    assert setup.factory.writes() == []
    assert db_session.scalars(select(GoogleWorkspaceGroupAliasConfirmation)).all() == []


def test_add_preview_rejects_quota_before_collision_reads(db_session: Session) -> None:
    aliases = [f"alias-{index}@example.test" for index in range(GROUP_ALIAS_LIMIT)]
    setup = setup_service(db_session, [*resolution(aliases), alias_list(*aliases)])
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_add(setup, "another@example.test")
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_QUOTA_EXCEEDED
    assert len(setup.factory.calls) == 3


def test_add_preview_rejects_existing_user_address(db_session: Session) -> None:
    setup = setup_service(db_session, [*resolution(), alias_list()])
    setup.lookup.users["sales@example.test"] = identity("sales@example.test", "user-9")
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_add(setup)
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ADDRESS_CONFLICT


@pytest.mark.parametrize(
    ("owner_id", "expected"),
    [
        ("group-2", GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ADDRESS_CONFLICT),
        (GROUP_ID, GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ALREADY_EXISTS),
    ],
)
def test_add_preview_rejects_address_used_by_a_group(
    db_session: Session, owner_id: str, expected: GoogleWorkspaceErrorCode
) -> None:
    setup = setup_service(
        db_session, [*resolution(), alias_list(), {"id": owner_id, "email": "x@example.test"}]
    )
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_add(setup)
    assert caught.value.code == expected


def test_add_preview_rejects_address_reserved_by_deleted_user(db_session: Session) -> None:
    deleted = {
        "users": [
            {
                "id": "deleted-1",
                "primaryEmail": "sales@example.test",
                "customerId": CUSTOMER,
                "deletionTime": "2026-12-01T00:00:00Z",
            }
        ]
    }
    setup = setup_service(db_session, [*resolution(), alias_list(), not_found(), deleted])
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_add(setup)
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_DELETED_CONFLICT


def _creation_claim(setup: Setup, address: str) -> GoogleWorkspaceUserCreationConfirmation:
    return GoogleWorkspaceUserCreationConfirmation(
        organization_id=setup.organization_id,
        customer_id=setup.connector.organization.customer_id,
        connector_config_id=setup.connector.id,
        connector_config_revision=setup.connector.connection_config_revision,
        actor_user_id=setup.actor.id,
        google_customer_id=CUSTOMER,
        target_primary_email=address,
        target_email_key=address,
        given_name="Claim",
        family_name="Holder",
        domain_name="example.test",
        org_unit_id="id:root",
        org_unit_path="/",
        change_password_at_next_login=True,
        token_digest="c" * 64,
        status="pending",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )


def _user_alias_claim(setup: Setup, address: str) -> GoogleWorkspaceUserUpdateConfirmation:
    return GoogleWorkspaceUserUpdateConfirmation(
        organization_id=setup.organization_id,
        customer_id=setup.connector.organization.customer_id,
        connector_config_id=setup.connector.id,
        connector_config_revision=setup.connector.connection_config_revision,
        actor_user_id=setup.actor.id,
        google_customer_id=CUSTOMER,
        target_google_id="user-1",
        expected_primary_email="casey@example.test",
        destination_email_key=address,
        operation="user_alias_add",
        changed_fields='["aliases"]',
        requested_changes_digest="d" * 64,
        state_fingerprint="e" * 64,
        token_digest="f" * 64,
        status="pending",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )


def _group_alias_claim(setup: Setup, address: str) -> GoogleWorkspaceGroupAliasConfirmation:
    return GoogleWorkspaceGroupAliasConfirmation(
        organization_id=setup.organization_id,
        customer_id=setup.connector.organization.customer_id,
        connector_config_id=setup.connector.id,
        connector_config_revision=setup.connector.connection_config_revision,
        actor_user_id=setup.actor.id,
        session_binding_digest=SESSION,
        google_customer_id=CUSTOMER,
        group_google_id="group-2",
        expected_group_email="other@example.test",
        alias_key=address,
        operation="group_alias_add",
        requested_changes_digest="d" * 64,
        state_fingerprint="e" * 64,
        token_digest="9" * 64,
        status="unknown",
        expires_at=datetime.now(UTC) - timedelta(days=1),
    )


@pytest.mark.parametrize("claim", [_creation_claim, _user_alias_claim, _group_alias_claim])
def test_active_cross_workflow_address_claim_blocks_group_alias_add(
    db_session: Session, claim: Any
) -> None:
    setup = setup_service(db_session, [*resolution(), alias_list()])
    db_session.add(claim(setup, "sales@example.test"))
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_add(setup, "SALES@example.test")
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ADDRESS_CONFLICT
    assert [call["method"] for call in setup.factory.calls] == [
        "groups.get",
        "groups.list",
        "groups.aliases.list",
    ]


def test_pending_group_alias_claim_blocks_second_preview_for_same_group(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [*add_preview_script(), *resolution(), alias_list()])
    preview_add(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_add(setup, "other@example.test")
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_USED


# Execute -------------------------------------------------------------------------------------


def test_add_executes_exactly_one_insert_with_write_scope_and_no_retries(
    db_session: Session,
) -> None:
    setup = setup_service(
        db_session,
        [
            *add_preview_script(),
            *resolution(),
            alias_list(),
            not_found(),
            {"users": []},
            {"id": GROUP_ID, "primaryEmail": GROUP_EMAIL, "alias": "sales@example.test"},
            alias_list("sales@example.test"),
        ],
    )
    preview = preview_add(setup)
    result = execute(setup, preview)

    assert result.outcome == "added"
    assert setup.factory.writes() == [
        {
            "method": "groups.aliases.insert",
            "kwargs": {
                "groupKey": GROUP_ID,
                "body": {"alias": "sales@example.test"},
                "fields": "id,primaryEmail,alias,etag",
            },
            "scopes": (DIRECTORY_GROUP_WRITE_SCOPE,),
            "execute_kwargs": {"num_retries": 0},
        }
    ]
    assert [s for _, s in setup.factory.constructed].count((DIRECTORY_GROUP_WRITE_SCOPE,)) == 1
    assert confirmation(db_session).status == "succeeded"
    assert setup.factory.responses == []


def test_remove_executes_exactly_one_delete(db_session: Session) -> None:
    existing = ["sales@example.test"]
    setup = setup_service(
        db_session,
        [
            *resolution(existing),
            alias_list(*existing),
            *resolution(existing),
            alias_list(*existing),
            "",
            alias_list(),
        ],
    )
    preview = preview_remove(setup, "sales@example.test")
    result = execute(setup, preview)

    assert result.outcome == "removed"
    assert setup.factory.writes() == [
        {
            "method": "groups.aliases.delete",
            "kwargs": {"groupKey": GROUP_ID, "alias": "sales@example.test"},
            "scopes": (DIRECTORY_GROUP_WRITE_SCOPE,),
            "execute_kwargs": {"num_retries": 0},
        }
    ]
    assert confirmation(db_session).status == "succeeded"


def test_connector_revision_change_rejects_with_state_changed_before_any_google_call(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, add_preview_script())
    preview = preview_add(setup)
    calls_after_preview = len(setup.factory.calls)
    setup.connector.connection_config_revision += 1
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, preview)

    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED
    assert len(setup.factory.calls) == calls_after_preview
    assert setup.factory.writes() == []
    assert confirmation(db_session).status == "rejected"


def test_connector_replacement_rejects_with_state_changed_before_any_google_call(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, add_preview_script())
    preview = preview_add(setup)
    calls_after_preview = len(setup.factory.calls)
    row = confirmation(db_session)
    replacement, _ = create_connector(db_session)
    row.connector_config_id = replacement.id
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, preview)

    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED
    assert len(setup.factory.calls) == calls_after_preview


def test_different_session_cannot_execute_and_burns_the_confirmation(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, add_preview_script())
    preview = preview_add(setup)
    calls_after_preview = len(setup.factory.calls)

    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, preview, session="session-binding-b")

    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED
    assert len(setup.factory.calls) == calls_after_preview
    with pytest.raises(GoogleWorkspaceError) as replay:
        execute(setup, preview)
    assert replay.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_USED
    assert setup.factory.writes() == []


def test_alias_inventory_change_after_preview_is_rejected_without_write(
    db_session: Session,
) -> None:
    changed = ["late@example.test"]
    setup = setup_service(
        db_session,
        [
            *add_preview_script(),
            *resolution(changed),
            alias_list(*changed),
            not_found(),
            {"users": []},
        ],
    )
    preview = preview_add(setup)

    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, preview)

    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED
    assert setup.factory.writes() == []
    assert confirmation(db_session).status == "rejected"


def test_removed_alias_disappearing_before_execute_is_rejected_without_write(
    db_session: Session,
) -> None:
    existing = ["sales@example.test"]
    setup = setup_service(
        db_session,
        [*resolution(existing), alias_list(*existing), *resolution(), alias_list()],
    )
    preview = preview_remove(setup, "sales@example.test")
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, preview)
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED
    assert setup.factory.writes() == []


def test_group_primary_email_change_is_rejected_without_write(db_session: Session) -> None:
    renamed = group(email="renamed@example.test")
    setup = setup_service(
        db_session,
        [
            *add_preview_script(),
            renamed,
            {"groups": [renamed]},
            {"aliases": []},
            not_found(),
            {"users": []},
        ],
    )
    preview = preview_add(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, preview)
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED
    assert setup.factory.writes() == []


def test_replay_expiry_typed_confirmation_and_foreign_actor_never_reach_google(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, add_preview_script())
    preview = preview_add(setup)
    calls_after_preview = len(setup.factory.calls)

    with pytest.raises(GoogleWorkspaceError) as typed:
        execute(setup, preview, typed="wrong@example.test")
    assert (
        typed.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_TYPED_CONFIRMATION_INVALID
    )

    other = add_user(db_session, "other-admin@example.test", role="platform_admin")
    with pytest.raises(GoogleWorkspaceError) as foreign:
        execute(setup, preview, actor=other)
    assert foreign.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_INVALID

    other_connector, _ = create_connector(db_session)
    with pytest.raises(GoogleWorkspaceError) as cross_tenant:
        execute(setup, preview, organization_id=other_connector.organization_id)
    assert (
        cross_tenant.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_INVALID
    )

    row = confirmation(db_session)
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as expired:
        execute(setup, preview)
    assert expired.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_EXPIRED
    with pytest.raises(GoogleWorkspaceError) as replay:
        execute(setup, preview)
    assert replay.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_USED
    assert len(setup.factory.calls) == calls_after_preview


def test_successful_add_cannot_be_replayed(db_session: Session) -> None:
    setup = setup_service(
        db_session,
        [
            *add_preview_script(),
            *resolution(),
            alias_list(),
            not_found(),
            {"users": []},
            {"id": GROUP_ID, "primaryEmail": GROUP_EMAIL, "alias": "sales@example.test"},
            alias_list("sales@example.test"),
        ],
    )
    preview = preview_add(setup)
    execute(setup, preview)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, preview)
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_USED
    assert len(setup.factory.writes()) == 1


def test_google_conflict_on_insert_is_definitive_and_not_retried(db_session: Session) -> None:
    setup = setup_service(
        db_session,
        [
            *add_preview_script(),
            *resolution(),
            alias_list(),
            not_found(),
            {"users": []},
            http_error(409),
        ],
    )
    preview = preview_add(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, preview)
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ADDRESS_CONFLICT
    assert len(setup.factory.writes()) == 1
    assert confirmation(db_session).status == "failed"


def test_ambiguous_insert_is_not_retried_and_reconciles_read_only(db_session: Session) -> None:
    setup = setup_service(
        db_session,
        [
            *add_preview_script(),
            *resolution(),
            alias_list(),
            not_found(),
            {"users": []},
            GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, retryable=True),
            *resolution(["sales@example.test"]),
            alias_list("sales@example.test"),
        ],
    )
    preview = preview_add(setup)
    with pytest.raises(GroupAliasAmbiguousError) as caught:
        execute(setup, preview)
    assert caught.value.correlation_id == str(confirmation(db_session).id)
    assert confirmation(db_session).status == "unknown"

    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=preview.confirmation_token,
        alias=preview.alias,
        sleeper=lambda _: None,
    )

    assert result.status == "observed_unattributed"
    assert result.alias_present is True
    assert len(setup.factory.writes()) == 1
    assert confirmation(db_session).status == "reconciled"


def test_unknown_claim_blocks_new_preview_even_after_expiry(db_session: Session) -> None:
    setup = setup_service(db_session, [*add_preview_script(), *resolution(), alias_list()])
    preview_add(setup)
    row = confirmation(db_session)
    row.status = "unknown"
    row.expires_at = datetime.now(UTC) - timedelta(days=1)
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_add(setup, "other@example.test")
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_USED


def test_reconcile_is_unavailable_for_pending_or_foreign_confirmation(db_session: Session) -> None:
    setup = setup_service(db_session, add_preview_script())
    preview = preview_add(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization_id,
            confirmation_token=preview.confirmation_token,
            alias=preview.alias,
        )
    assert (
        caught.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_NOT_AVAILABLE
    )


# API -----------------------------------------------------------------------------------------


def _api_service_factory(responses: list[Any]) -> tuple[FakeFactory, Any]:
    factory = FakeFactory(responses)
    lookup = FakeLookup()

    def build(db: Session) -> GoogleWorkspaceGroupAliasService:
        groups = GoogleWorkspaceGroupsService(db, factory, lookup)  # type: ignore[arg-type]
        return GoogleWorkspaceGroupAliasService(
            db,
            factory,  # type: ignore[arg-type]
            groups,
            lookup,  # type: ignore[arg-type]
            FakeDomains(),  # type: ignore[arg-type]
        )

    return factory, build


def _api_connector(db_session: Session) -> UUID:
    connector, _ = create_connector(db_session)
    connector.google_customer_id = CUSTOMER
    connector.identity_verification_status = "verified"
    db_session.commit()
    return connector.organization_id


def test_api_add_flow_is_session_bound_and_audits_without_secrets(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    factory, build = _api_service_factory(
        [
            *add_preview_script(),
            *resolution(),
            alias_list(),
            not_found(),
            {"users": []},
            {"id": GROUP_ID, "primaryEmail": GROUP_EMAIL, "alias": "sales@example.test"},
            alias_list("sales@example.test"),
        ]
    )
    base = f"/api/v1/organizations/{organization_id}/google-workspace/groups/aliases"
    with patch(
        "app.api.v1.router.GoogleWorkspaceGroupAliasService.from_settings", side_effect=build
    ):
        preview = client.post(
            f"{base}/add/preview",
            json={"group_google_id": GROUP_ID, "alias": " Sales@Example.Test "},
            headers=auth_headers,
        )
        assert preview.status_code == 200
        assert preview.headers["cache-control"] == "no-store, max-age=0"
        token = preview.json()["confirmation_token"]
        executed = client.post(
            f"{base}/add",
            json={
                "confirmation_token": token,
                "alias": "sales@example.test",
                "typed_confirmation": "sales@example.test",
            },
            headers=auth_headers,
        )

    assert executed.status_code == 200
    assert executed.json()["outcome"] == "added"
    assert len(factory.writes()) == 1
    events = db_session.scalars(
        select(AuditEvent).where(AuditEvent.action.like("google_workspace.group_alias.%"))
    ).all()
    assert {event.action for event in events} == {
        "google_workspace.group_alias.add_previewed",
        "google_workspace.group_alias.added",
    }
    serialized = json.dumps([event.metadata_json for event in events], default=str)
    assert token not in serialized
    assert "confirmation_token" not in serialized
    assert all(event.object_type == "google_workspace_group" for event in events)


def test_api_execute_from_another_login_session_is_rejected_before_write(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    factory, build = _api_service_factory(add_preview_script())
    base = f"/api/v1/organizations/{organization_id}/google-workspace/groups/aliases"
    with patch(
        "app.api.v1.router.GoogleWorkspaceGroupAliasService.from_settings", side_effect=build
    ):
        preview = client.post(
            f"{base}/add/preview",
            json={"group_google_id": GROUP_ID, "alias": "sales@example.test"},
            headers=auth_headers,
        )
        calls_after_preview = len(factory.calls)
        # A different bearer session (for example a second login) yields another binding.
        app.dependency_overrides[get_current_session_binding] = lambda: "f" * 64
        executed = client.post(
            f"{base}/add",
            json={
                "confirmation_token": preview.json()["confirmation_token"],
                "alias": "sales@example.test",
                "typed_confirmation": "sales@example.test",
            },
            headers=auth_headers,
        )
    app.dependency_overrides.pop(get_current_session_binding, None)

    assert executed.status_code == 409
    assert executed.json()["detail"]["code"] == "google_group_alias_state_changed"
    assert len(factory.calls) == calls_after_preview
    rejected = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.group_alias.added")
    )
    assert rejected is not None
    assert rejected.outcome == "rejected"
    assert rejected.reason == "google_group_alias_state_changed"


def test_api_ambiguous_execute_returns_correlation_for_reconciliation(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    _, build = _api_service_factory(
        [
            *add_preview_script(),
            *resolution(),
            alias_list(),
            not_found(),
            {"users": []},
            GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, retryable=True),
        ]
    )
    base = f"/api/v1/organizations/{organization_id}/google-workspace/groups/aliases"
    with patch(
        "app.api.v1.router.GoogleWorkspaceGroupAliasService.from_settings", side_effect=build
    ):
        preview = client.post(
            f"{base}/add/preview",
            json={"group_google_id": GROUP_ID, "alias": "sales@example.test"},
            headers=auth_headers,
        )
        executed = client.post(
            f"{base}/add",
            json={
                "confirmation_token": preview.json()["confirmation_token"],
                "alias": "sales@example.test",
                "typed_confirmation": "sales@example.test",
            },
            headers=auth_headers,
        )
    assert executed.status_code == 504
    detail = executed.json()["detail"]
    assert detail["code"] == "google_timeout"
    assert detail["reconciliation_available"] is True
    assert detail["correlation_id"]


def test_customer_user_cannot_inventory_or_preview_group_aliases(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    customer = create_customer(client, auth_headers, "Group Alias Role Customer")
    organization = create_organization(
        client, auth_headers, customer["id"], "Group Alias Role Organization"
    )
    user = add_user(db_session, "group-alias-user@example.test")
    add_membership(db_session, user, customer["id"], "customer_user")
    headers = login_headers(client, user.email)
    base = f"/api/v1/organizations/{organization['id']}/google-workspace/groups/aliases"

    with patch("app.api.v1.router.GoogleWorkspaceGroupAliasService.from_settings") as factory:
        inventory = client.post(
            f"{base}/inventory", json={"group_google_id": GROUP_ID}, headers=headers
        )
        preview = client.post(
            f"{base}/add/preview",
            json={"group_google_id": GROUP_ID, "alias": "sales@example.test"},
            headers=headers,
        )

    assert inventory.status_code == 403
    assert preview.status_code == 403
    factory.assert_not_called()
    denied = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.customer_id == UUID(customer["id"]),
            AuditEvent.action == "google_workspace.group_alias.add_previewed",
        )
    )
    assert denied is not None
    assert denied.outcome == "rejected"
    assert denied.reason == "organization_access_denied"


def test_foreign_customer_admin_cannot_execute_group_alias_change(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    customer = create_customer(client, auth_headers, "Group Alias Owner Customer")
    organization = create_organization(
        client, auth_headers, customer["id"], "Group Alias Owner Organization"
    )
    other = create_customer(client, auth_headers, "Group Alias Foreign Customer")
    foreign = add_user(db_session, "group-alias-foreign@example.test")
    add_membership(db_session, foreign, other["id"], "customer_admin")
    headers = login_headers(client, foreign.email)

    with patch("app.api.v1.router.GoogleWorkspaceGroupAliasService.from_settings") as factory:
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/groups/aliases/add",
            json={
                "confirmation_token": "x" * 43,
                "alias": "sales@example.test",
                "typed_confirmation": "sales@example.test",
            },
            headers=headers,
        )

    assert response.status_code == 403
    factory.assert_not_called()


def test_api_rejects_unknown_fields_and_invalid_alias_input(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    base = f"/api/v1/organizations/{organization_id}/google-workspace/groups/aliases"
    with patch("app.api.v1.router.GoogleWorkspaceGroupAliasService.from_settings") as factory:
        extra = client.post(
            f"{base}/add/preview",
            json={"group_google_id": GROUP_ID, "alias": "a@example.test", "role": "OWNER"},
            headers=auth_headers,
        )
        invalid = client.post(
            f"{base}/add/preview",
            json={"group_google_id": GROUP_ID, "alias": "not an address"},
            headers=auth_headers,
        )
    assert extra.status_code == 422
    assert invalid.status_code == 422
    factory.assert_not_called()


# Post-release hardening ----------------------------------------------------------------------


def execute_add_checks_until_deleted_user_read(failure: Any) -> list[Any]:
    """Execute reads up to the deleted-user check, which returns ``failure``."""

    return [*resolution(), alias_list(), not_found(), failure]


@pytest.mark.parametrize(
    "failure",
    [
        GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, retryable=True),
        GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_NETWORK_ERROR, retryable=True),
        http_error(503),
        http_error(429),
    ],
)
def test_transient_read_error_before_write_keeps_confirmation_retryable(
    db_session: Session, failure: Any
) -> None:
    setup = setup_service(
        db_session,
        [
            *add_preview_script(),
            *execute_add_checks_until_deleted_user_read(failure),
            *resolution(),
            alias_list(),
            not_found(),
            {"users": []},
            {"id": GROUP_ID, "primaryEmail": GROUP_EMAIL, "alias": "sales@example.test"},
            alias_list("sales@example.test"),
        ],
    )
    preview = preview_add(setup)

    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, preview)
    assert caught.value.code not in {
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_USED,
    }
    assert confirmation(db_session).status == "pending"
    assert setup.factory.writes() == []

    assert execute(setup, preview).outcome == "added"
    assert len(setup.factory.writes()) == 1


def test_eligibility_change_before_write_still_rejects_confirmation(db_session: Session) -> None:
    deleted = {
        "users": [{"id": "deleted-1", "primaryEmail": "sales@example.test", "customerId": CUSTOMER}]
    }
    setup = setup_service(
        db_session, [*add_preview_script(), *execute_add_checks_until_deleted_user_read(deleted)]
    )
    preview = preview_add(setup)

    with pytest.raises(GoogleWorkspaceError) as caught:
        execute(setup, preview)
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_DELETED_CONFLICT
    assert confirmation(db_session).status == "rejected"
    assert setup.factory.writes() == []


def ambiguous_add(setup: Setup, extra: list[Any]) -> Any:
    setup.factory.responses = [
        *add_preview_script(),
        *resolution(),
        alias_list(),
        not_found(),
        {"users": []},
        GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, retryable=True),
        *extra,
    ]
    preview = preview_add(setup)
    with pytest.raises(GroupAliasAmbiguousError):
        execute(setup, preview)
    assert confirmation(setup.service.db).status == "unknown"
    return preview


def reconcile(setup: Setup, preview: Any) -> Any:
    return setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=preview.confirmation_token,
        alias=preview.alias,
        poll_delays=(0,),
        sleeper=lambda _: None,
    )


def test_reconcile_concludes_not_applied_and_releases_the_group(db_session: Session) -> None:
    setup = setup_service(db_session)
    preview = ambiguous_add(setup, [*resolution(), alias_list()])

    result = reconcile(setup, preview)

    assert result.status == "observed_not_applied"
    assert result.alias_present is False
    assert confirmation(db_session).status == "failed"
    assert len(setup.factory.writes()) == 1
    # The group is no longer locked: a fresh preview is possible.
    setup.factory.responses = add_preview_script()
    assert preview_add(setup, "other@example.test").alias == "other@example.test"


def test_remove_reconcile_concludes_from_observed_state(db_session: Session) -> None:
    setup = setup_service(
        db_session,
        [
            *resolution(["old@example.test"]),
            alias_list("old@example.test"),
            *resolution(["old@example.test"]),
            alias_list("old@example.test"),
            GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, retryable=True),
            *resolution(),
            alias_list(),
        ],
    )
    preview = preview_remove(setup, "old@example.test")
    with pytest.raises(GroupAliasAmbiguousError):
        execute(setup, preview)

    result = reconcile(setup, preview)

    assert result.status == "observed_unattributed"
    assert result.alias_present is False
    assert confirmation(db_session).status == "reconciled"


def test_reconcile_after_expiry_is_refused_and_unknown_is_kept(db_session: Session) -> None:
    setup = setup_service(db_session)
    preview = ambiguous_add(setup, [*resolution()])
    row = confirmation(db_session)
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as caught:
        reconcile(setup, preview)

    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_EXPIRED
    assert confirmation(db_session).status == "unknown"
    # Only the authorization/tenant resolution was read; no alias observation was made.
    assert setup.factory.responses == []


@pytest.mark.parametrize(
    ("observed", "expected_status", "expected_row"),
    [
        (["sales@example.test"], "observed_unattributed", "reconciled"),
        ([], "observed_not_applied", "failed"),
    ],
)
def test_customer_admin_can_resolve_unknown_outcome_without_token(
    db_session: Session, observed: list[str], expected_status: str, expected_row: str
) -> None:
    setup = setup_service(db_session)
    ambiguous_add(setup, [])
    row = confirmation(db_session)
    row.expires_at = datetime.now(UTC) - timedelta(days=1)  # token and window are long gone
    db_session.commit()
    setup.factory.responses = [*resolution(observed), alias_list(*observed)]
    writes_before = len(setup.factory.writes())

    result = setup.service.acknowledge_unknown(
        actor=setup.actor, organization_id=setup.organization_id, correlation_id=row.id
    )

    assert result.status == expected_status
    assert result.correlation_id == str(row.id)
    assert confirmation(db_session).status == expected_row
    assert len(setup.factory.writes()) == writes_before
    with pytest.raises(GoogleWorkspaceError) as again:
        setup.service.acknowledge_unknown(
            actor=setup.actor, organization_id=setup.organization_id, correlation_id=row.id
        )
    assert (
        again.value.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_NOT_AVAILABLE
    )


def test_resolving_unknown_add_on_deleted_group_records_not_applied(db_session: Session) -> None:
    setup = setup_service(db_session)
    ambiguous_add(setup, [])
    row = confirmation(db_session)
    setup.factory.responses = [not_found()]

    result = setup.service.acknowledge_unknown(
        actor=setup.actor, organization_id=setup.organization_id, correlation_id=row.id
    )

    assert result.status == "observed_not_applied"
    assert confirmation(db_session).status == "failed"


@pytest.mark.parametrize(
    ("status", "consumed_minutes_ago", "available"),
    [
        ("pending", None, False),
        ("succeeded", 30, False),
        ("executing", 0, False),  # the single write may still be running
        ("executing", 9, False),  # past the confirmation window, still inside the lease
        ("executing", 30, True),  # crashed mid-write long ago
    ],
)
def test_resolve_unknown_only_accepts_settled_unresolved_rows(
    db_session: Session, status: str, consumed_minutes_ago: int | None, available: bool
) -> None:
    setup = setup_service(db_session, add_preview_script())
    preview_add(setup)
    row = confirmation(db_session)
    row.status = status
    if consumed_minutes_ago is not None:
        row.consumed_at = datetime.now(UTC) - timedelta(minutes=consumed_minutes_ago)
    db_session.commit()
    setup.factory.responses = [*resolution(), alias_list()]

    if available:
        result = setup.service.acknowledge_unknown(
            actor=setup.actor, organization_id=setup.organization_id, correlation_id=row.id
        )
        assert result.status == "observed_not_applied"
        return
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.acknowledge_unknown(
            actor=setup.actor, organization_id=setup.organization_id, correlation_id=row.id
        )
    assert (
        caught.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_NOT_AVAILABLE
    )
    assert confirmation(db_session).status == status


def test_reconcile_never_closes_a_live_executing_row(db_session: Session) -> None:
    setup = setup_service(db_session)
    preview = ambiguous_add(setup, [])
    row = confirmation(db_session)
    row.status = "executing"
    row.consumed_at = datetime.now(UTC)
    db_session.commit()
    # Google would already show the alias, but the original request may still be running.
    setup.factory.responses = [
        *resolution(["sales@example.test"]),
        alias_list("sales@example.test"),
    ]

    with pytest.raises(GoogleWorkspaceError) as caught:
        reconcile(setup, preview)

    assert (
        caught.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_NOT_AVAILABLE
    )
    assert confirmation(db_session).status == "executing"


def test_api_resolve_unknown_is_customer_admin_only_and_audited(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    connector = db_session.scalar(
        select(ConnectorConfig).where(ConnectorConfig.organization_id == organization_id)
    )
    assert connector is not None
    row = group_alias_claim(
        organization_id=organization_id,
        customer_id=connector.organization.customer_id,
        connector=connector,
        actor_id=add_user(db_session, "original-actor@example.test").id,
        address="sales@example.test",
        status="unknown",
    )
    row.group_google_id = GROUP_ID
    row.expected_group_email = GROUP_EMAIL
    db_session.add(row)
    db_session.commit()
    _, build = _api_service_factory(
        [*resolution(["sales@example.test"]), alias_list("sales@example.test")]
    )
    url = f"/api/v1/organizations/{organization_id}/google-workspace/groups/aliases/resolve-unknown"
    body = {"correlation_id": str(row.id), "typed_acknowledgement": "RESOLVE UNKNOWN"}

    with patch(
        "app.api.v1.router.GoogleWorkspaceGroupAliasService.from_settings", side_effect=build
    ):
        missing_ack = client.post(
            url, json={"correlation_id": str(row.id)}, headers=auth_headers
        )
        resolved = client.post(url, json=body, headers=auth_headers)

    assert missing_ack.status_code == 422
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "observed_unattributed"
    db_session.refresh(row)
    assert row.status == "reconciled"
    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "google_workspace.group_alias.unknown_resolved"
        )
    )
    assert event is not None
    assert event.outcome == "success"
    assert event.metadata_json["correlation_id"] == str(row.id)

    customer_user = add_user(db_session, "group-alias-resolver@example.test")
    add_membership(
        db_session, customer_user, str(connector.organization.customer_id), "customer_user"
    )
    with patch("app.api.v1.router.GoogleWorkspaceGroupAliasService.from_settings") as factory:
        denied = client.post(url, json=body, headers=login_headers(client, customer_user.email))
    assert denied.status_code == 403
    factory.assert_not_called()


@pytest.mark.parametrize("claim_status", ["pending", "unknown"])
def test_group_alias_claim_helper_reports_pending_and_unresolved_claims(
    db_session: Session, claim_status: str
) -> None:
    from app.services.google_workspace_address_claims import group_alias_claim_exists

    setup = setup_service(db_session)
    db_session.add(
        group_alias_claim(
            organization_id=setup.organization_id,
            customer_id=setup.connector.organization.customer_id,
            connector=setup.connector,
            actor_id=setup.actor.id,
            address="shared@example.test",
            status=claim_status,
            expires_at=(
                datetime.now(UTC) - timedelta(days=1) if claim_status == "unknown" else None
            ),
        )
    )
    db_session.commit()

    assert group_alias_claim_exists(
        db_session, organization_id=setup.organization_id, address=" Shared@Example.test "
    )
    assert not group_alias_claim_exists(
        db_session,
        organization_id=setup.organization_id,
        address="shared@example.test",
        exclude_group_google_id="group-claim",
    )


def test_deleted_user_query_escapes_quotes_and_backslashes(db_session: Session) -> None:
    setup = setup_service(db_session, [{"users": []}])
    from app.services.google_workspace_address_claims import (
        ensure_no_deleted_user_reserves_address,
    )

    ensure_no_deleted_user_reserves_address(
        setup.factory,
        actor=setup.actor,
        organization_id=setup.organization_id,
        google_customer_id=CUSTOMER,
        address="o'brien\\x@example.test",
        conflict_code=GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_DELETED_CONFLICT,
    )

    assert setup.factory.calls[0]["kwargs"]["query"] == "email='o\\'brien\\\\x@example.test'"


def test_add_preview_for_apostrophe_address_sends_escaped_deleted_user_query(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, add_preview_script())

    preview = preview_add(setup, "O'Brien@example.test")

    assert preview.alias == "o'brien@example.test"
    deleted_query = [
        call for call in setup.factory.calls if call["method"] == "users.list"
    ][0]["kwargs"]["query"]
    assert deleted_query == "email='o\\'brien@example.test'"
