"""DIR-002.2 guarded group creation and name/description update (mocked Google only)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_credentials import (
    DIRECTORY_GROUP_READONLY_SCOPE,
    DIRECTORY_GROUP_WRITE_SCOPE,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.core.config import get_settings
from app.models import (
    AuditEvent,
    ConnectorConfig,
    GoogleWorkspaceGroupChangeConfirmation,
    GoogleWorkspaceUserCreationConfirmation,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_address_claims import (
    group_alias_claim_exists,
    group_creation_claim_exists,
)
from app.services.google_workspace_domains import (
    WorkspaceDomain,
    WorkspaceDomainAlias,
    WorkspaceDomainInventory,
)
from app.services.google_workspace_group_changes import (
    GoogleWorkspaceGroupChangeService,
    GroupChangeAmbiguousError,
    group_eligible_domains,
)
from app.services.google_workspace_groups import GoogleWorkspaceGroupsService
from app.services.google_workspace_mutation_safety import (
    BoundedReconciliationWindow,
    confirmation_token_digest,
)
from tests.conftest import DEMO_PASSWORD
from tests.group_alias_claims import group_alias_claim
from tests.test_customer_data_scoping import add_membership, add_user, login_headers
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_group_alias import (
    CUSTOMER,
    SESSION,
    FakeFactory,
    FakeLookup,
    http_error,
    identity,
    not_found,
)

NEW_EMAIL = "projects@example.test"
NEW_NAME = "Projects"
NEW_DESCRIPTION = "Synthetic project coordination group."
GROUP_ID = "group-new-1"
EXISTING_ID = "group-existing-1"
EXISTING_EMAIL = "team@example.test"
WRITES = {"groups.insert", "groups.patch"}


class FakeDomains:
    def list_inventory(self, **kwargs: Any) -> WorkspaceDomainInventory:
        return WorkspaceDomainInventory(
            domains=(
                WorkspaceDomain("example.test", "primary", True, None),
                WorkspaceDomain("second.test", "secondary", True, None),
                WorkspaceDomain("unverified.test", "secondary", False, None),
            ),
            aliases=(
                WorkspaceDomainAlias("alias.test", "example.test", True, None),
                WorkspaceDomainAlias("pending-alias.test", "example.test", False, None),
            ),
        )


def writes(factory: FakeFactory) -> list[dict[str, Any]]:
    return [call for call in factory.calls if call["method"] in WRITES]


def created_group(
    email: str = NEW_EMAIL, name: str = NEW_NAME, description: str | None = NEW_DESCRIPTION
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "id": GROUP_ID,
        "email": email,
        "name": name,
        "aliases": [],
        "nonEditableAliases": [],
        "directMembersCount": "0",
        "etag": '"etag-new"',
    }
    if description is not None:
        value["description"] = description
    return value


def existing_group(
    name: str = "Team", description: str | None = "Old description", etag: str = '"etag-1"'
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "id": EXISTING_ID,
        "email": EXISTING_EMAIL,
        "name": name,
        "aliases": [],
        "nonEditableAliases": [],
        "directMembersCount": "3",
        "etag": etag,
    }
    if description is not None:
        value["description"] = description
    return value


def read_existing(**overrides: Any) -> list[Any]:
    value = existing_group(**overrides)
    return [value, {"groups": [value]}]


def read_created(**overrides: Any) -> list[Any]:
    value = created_group(**overrides)
    return [value, {"groups": [value]}]


ADDRESS_FREE = [not_found(), {"users": []}]


@dataclass
class Setup:
    service: GoogleWorkspaceGroupChangeService
    factory: FakeFactory
    lookup: FakeLookup
    connector: ConnectorConfig
    actor: Any
    organization_id: UUID


def quick_window() -> BoundedReconciliationWindow:
    return BoundedReconciliationWindow(poll_delays=(0.0, 0.0), sleeper=lambda _: None)


def build_service(db: Session, factory: FakeFactory, lookup: FakeLookup) -> Any:
    groups = GoogleWorkspaceGroupsService(db, factory, lookup)  # type: ignore[arg-type]
    return GoogleWorkspaceGroupChangeService(
        db,
        factory,  # type: ignore[arg-type]
        groups,
        lookup,  # type: ignore[arg-type]
        FakeDomains(),  # type: ignore[arg-type]
        get_settings(),
        reconciliation_window=quick_window,
    )


def setup_service(db: Session, responses: list[Any] | None = None) -> Setup:
    connector, actor = create_connector(db)
    connector.google_customer_id = CUSTOMER
    connector.identity_verification_status = "verified"
    db.commit()
    factory = FakeFactory(responses)
    lookup = FakeLookup()
    service = build_service(db, factory, lookup)
    return Setup(service, factory, lookup, connector, actor, connector.organization_id)


def create_values(**overrides: Any) -> dict[str, Any]:
    return {"email": NEW_EMAIL, "name": NEW_NAME, "description": NEW_DESCRIPTION, **overrides}


def reauthenticate(setup: Setup, values: dict[str, Any] | None = None, session: str = SESSION):
    return setup.service.reauthenticate_create(
        actor=setup.actor,
        organization_id=setup.organization_id,
        password=DEMO_PASSWORD,
        session_binding=session,
        **(values or create_values()),
    ).reauthentication_token


def preview_create(setup: Setup, values: dict[str, Any] | None = None, session: str = SESSION):
    values = values or create_values()
    token = reauthenticate(setup, values, session=session)
    return setup.service.preview_create(
        actor=setup.actor,
        organization_id=setup.organization_id,
        reauthentication_token=token,
        session_binding=session,
        **values,
    )


def execute_create(
    setup: Setup, preview: Any, *, session: str = SESSION, typed: str | None = None
) -> Any:
    return setup.service.execute_create(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=preview.confirmation_token,
        email=preview.email,
        name=preview.name,
        description=preview.description,
        typed_confirmation=typed if typed is not None else preview.typed_confirmation,
        session_binding=session,
    )


def update_values(**overrides: Any) -> dict[str, Any]:
    return {
        "group_google_id": EXISTING_ID,
        "name": "Team renamed",
        "description": None,
        "impact_acknowledged": True,
        **overrides,
    }


def preview_update(setup: Setup, values: dict[str, Any] | None = None, session: str = SESSION):
    return setup.service.preview_update(
        actor=setup.actor,
        organization_id=setup.organization_id,
        session_binding=session,
        **(values or update_values()),
    )


def execute_update(
    setup: Setup, preview: Any, values: dict[str, Any] | None = None, session: str = SESSION
):
    return setup.service.execute_update(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=preview.confirmation_token,
        session_binding=session,
        **(values or update_values()),
    )


def confirmation(db: Session) -> GoogleWorkspaceGroupChangeConfirmation:
    return db.scalars(select(GoogleWorkspaceGroupChangeConfirmation)).one()


def code_of(caught: pytest.ExceptionInfo[GoogleWorkspaceError]) -> GoogleWorkspaceErrorCode:
    return caught.value.code


# Domains and input ---------------------------------------------------------------------------


def test_eligible_domains_are_verified_primary_and_secondary_domains_only() -> None:
    # Verified domain aliases are excluded on purpose (see DIR-0022_RECOVERY.md).
    assert group_eligible_domains(FakeDomains().list_inventory()) == [
        "example.test",
        "second.test",
    ]


def test_eligible_domains_endpoint_service_makes_no_google_request(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = setup.service.eligible_domains(
        actor=setup.actor, organization_id=setup.organization_id
    )
    assert result.eligible_domains == ["example.test", "second.test"]
    assert setup.factory.calls == []


@pytest.mark.parametrize(
    "values",
    [
        create_values(email="no-at-sign.example.test"),
        create_values(email=".leading@example.test"),
        create_values(email="trailing.@example.test"),
        create_values(email="double..dot@example.test"),
        create_values(email="sp ace@example.test"),
        create_values(email="plus+tag@example.test"),
        create_values(email=f"{'a' * 65}@example.test"),
        create_values(name=""),
        create_values(name="   "),
        create_values(name="x" * 74),
        create_values(name="Bad\x00name"),
        create_values(name="Line\nbreak"),
        create_values(name="Zero\u200bwidth"),
        create_values(description="d" * 4097),
        create_values(description="bell\x07"),
    ],
)
def test_invalid_create_input_is_rejected_before_any_google_request(
    db_session: Session, values: dict[str, Any]
) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as caught:
        reauthenticate(setup, values)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_INPUT_INVALID
    assert setup.factory.calls == []


def test_name_limit_and_multiline_description_are_accepted(db_session: Session) -> None:
    setup = setup_service(db_session, ADDRESS_FREE)
    values = create_values(name="n" * 73, description="Line one\nLine two\twith tab")
    preview = preview_create(setup, values)
    assert preview.name == "n" * 73
    assert preview.description == "Line one\nLine two\twith tab"


@pytest.mark.parametrize(
    "email",
    ["x@unverified.test", "x@pending-alias.test", "x@foreign.test", "Team@Alias.Test"],
)
def test_create_refuses_unverified_or_foreign_domains(db_session: Session, email: str) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_create(setup, create_values(email=email))
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_DOMAIN_INVALID
    assert setup.factory.calls == []


# Reauthentication ------------------------------------------------------------------------------


def test_wrong_password_never_issues_a_grant(db_session: Session) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.reauthenticate_create(
            actor=setup.actor,
            organization_id=setup.organization_id,
            password="not-the-password",
            session_binding=SESSION,
            **create_values(),
        )
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_FAILED
    assert db_session.scalars(select(WorkspaceTenantReauthenticationGrant)).all() == []


@pytest.mark.parametrize(
    ("grant_values", "preview_values", "grant_session"),
    [
        (create_values(), create_values(name="Other name"), SESSION),
        (create_values(), create_values(description="Other"), SESSION),
        (create_values(), create_values(email="other@example.test"), SESSION),
        (create_values(), create_values(), "another-session"),
    ],
)
def test_grant_is_bound_to_exact_intent_and_session(
    db_session: Session,
    grant_values: dict[str, Any],
    preview_values: dict[str, Any],
    grant_session: str,
) -> None:
    setup = setup_service(db_session, ADDRESS_FREE)
    token = reauthenticate(setup, grant_values, session=grant_session)
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.preview_create(
            actor=setup.actor,
            organization_id=setup.organization_id,
            reauthentication_token=token,
            session_binding=SESSION,
            **preview_values,
        )
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_REQUIRED
    assert db_session.scalars(select(GoogleWorkspaceGroupChangeConfirmation)).all() == []
    assert writes(setup.factory) == []


def test_grant_is_single_use(db_session: Session) -> None:
    setup = setup_service(db_session, [*ADDRESS_FREE, *ADDRESS_FREE])
    token = reauthenticate(setup)
    setup.service.preview_create(
        actor=setup.actor,
        organization_id=setup.organization_id,
        reauthentication_token=token,
        session_binding=SESSION,
        **create_values(),
    )
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.preview_create(
            actor=setup.actor,
            organization_id=setup.organization_id,
            reauthentication_token=token,
            session_binding=SESSION,
            **create_values(),
        )
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_REQUIRED


# Create preview --------------------------------------------------------------------------------


def test_create_preview_persists_only_digests_and_all_bindings(db_session: Session) -> None:
    setup = setup_service(db_session, ADDRESS_FREE)
    preview = preview_create(setup, create_values(email=" Projects@Example.TEST "))

    assert preview.email == NEW_EMAIL
    assert preview.typed_confirmation == f"CREATE GROUP {NEW_EMAIL}"
    row = confirmation(db_session)
    assert row.operation == "group_create"
    assert row.target_key == f"email:{NEW_EMAIL}"
    assert row.group_email_key == NEW_EMAIL
    assert row.group_google_id is None
    assert row.status == "pending"
    assert row.session_binding_digest == SESSION
    assert row.connector_config_id == setup.connector.id
    assert row.connector_config_revision == setup.connector.connection_config_revision
    assert row.google_customer_id == CUSTOMER
    assert row.reauthentication_grant_id is not None
    assert row.token_digest != preview.confirmation_token
    stored = json.dumps(
        {column: str(getattr(row, column)) for column in row.__table__.columns.keys()}
    )
    assert preview.confirmation_token not in stored
    assert NEW_NAME not in stored and NEW_DESCRIPTION not in stored
    # Read-only address checks: groups.get with the read scope and the deleted-user listing.
    assert [call["method"] for call in setup.factory.calls] == ["groups.get", "users.list"]
    assert setup.factory.calls[0]["scopes"] == (DIRECTORY_GROUP_READONLY_SCOPE,)
    assert writes(setup.factory) == []


def test_create_preview_rejects_address_of_existing_user_or_alias(db_session: Session) -> None:
    setup = setup_service(db_session)
    setup.lookup.users[NEW_EMAIL] = identity(NEW_EMAIL, "user-9")
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_create(setup)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_ADDRESS_CONFLICT
    assert setup.factory.calls == []


def test_create_preview_rejects_address_of_existing_group_or_group_alias(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [{"id": "group-other", "email": "other@example.test"}])
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_create(setup)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_ADDRESS_CONFLICT


def test_create_preview_rejects_address_reserved_by_deleted_user(db_session: Session) -> None:
    deleted = {"users": [{"id": "deleted-1", "primaryEmail": NEW_EMAIL, "customerId": CUSTOMER}]}
    setup = setup_service(db_session, [not_found(), deleted])
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_create(setup)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_DELETED_CONFLICT


def test_create_preview_rejects_active_cross_workflow_claims(db_session: Session) -> None:
    setup = setup_service(db_session)
    db_session.add(
        group_alias_claim(
            organization_id=setup.organization_id,
            customer_id=setup.connector.organization.customer_id,
            connector=setup.connector,
            actor_id=setup.actor.id,
            address=NEW_EMAIL,
        )
    )
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_create(setup)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_ADDRESS_CONFLICT
    assert setup.factory.calls == []


def test_create_preview_rejects_pending_user_creation_claim(db_session: Session) -> None:
    setup = setup_service(db_session)
    db_session.add(
        GoogleWorkspaceUserCreationConfirmation(
            organization_id=setup.organization_id,
            customer_id=setup.connector.organization.customer_id,
            connector_config_id=setup.connector.id,
            connector_config_revision=setup.connector.connection_config_revision,
            actor_user_id=setup.actor.id,
            google_customer_id=CUSTOMER,
            target_primary_email=NEW_EMAIL,
            target_email_key=NEW_EMAIL,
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
    )
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_create(setup)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_ADDRESS_CONFLICT


def test_pending_group_creation_claims_the_address_for_other_workflows(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, ADDRESS_FREE)
    preview_create(setup)
    assert group_creation_claim_exists(
        db_session, organization_id=setup.organization_id, address=NEW_EMAIL.upper()
    )
    # User creation, rename, user aliases and group aliases consult this shared helper.
    assert group_alias_claim_exists(
        db_session, organization_id=setup.organization_id, address=NEW_EMAIL
    )
    row = confirmation(db_session)
    row.status = "failed"
    db_session.commit()
    assert not group_creation_claim_exists(
        db_session, organization_id=setup.organization_id, address=NEW_EMAIL
    )


def test_unknown_creation_blocks_a_new_preview_for_the_address(db_session: Session) -> None:
    setup = setup_service(db_session, ADDRESS_FREE)
    preview_create(setup)
    row = confirmation(db_session)
    row.status = "unknown"
    row.expires_at = datetime.now(UTC) - timedelta(days=1)
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_create(setup)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_UNRESOLVED


# Create execute --------------------------------------------------------------------------------


def test_create_executes_exactly_one_insert_with_write_scope_and_no_retries(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [*ADDRESS_FREE, *ADDRESS_FREE, created_group()])
    preview = preview_create(setup)

    result = execute_create(setup, preview, typed=f"  create group {NEW_EMAIL.upper()} ")

    assert result.outcome == "created"
    assert result.group_google_id == GROUP_ID
    [write] = writes(setup.factory)
    assert write["method"] == "groups.insert"
    assert write["scopes"] == (DIRECTORY_GROUP_WRITE_SCOPE,)
    assert write["execute_kwargs"] == {"num_retries": 0}
    assert write["kwargs"]["body"] == {
        "email": NEW_EMAIL,
        "name": NEW_NAME,
        "description": NEW_DESCRIPTION,
    }
    row = confirmation(db_session)
    assert row.status == "succeeded"
    assert row.group_google_id == GROUP_ID
    # Every read before the write used the read-only group scope.
    assert all(
        call["scopes"] == (DIRECTORY_GROUP_READONLY_SCOPE,)
        for call in setup.factory.calls
        if call["method"].startswith("groups.") and call["method"] not in WRITES
    )


def test_create_without_description_omits_it_from_the_body(db_session: Session) -> None:
    setup = setup_service(
        db_session, [*ADDRESS_FREE, *ADDRESS_FREE, created_group(description=None)]
    )
    preview = preview_create(setup, create_values(description="  "))
    assert preview.description is None
    execute_create(setup, preview)
    assert writes(setup.factory)[0]["kwargs"]["body"] == {"email": NEW_EMAIL, "name": NEW_NAME}


def test_wrong_typed_confirmation_never_writes_and_keeps_approval(db_session: Session) -> None:
    setup = setup_service(db_session, [*ADDRESS_FREE, *ADDRESS_FREE, created_group()])
    preview = preview_create(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute_create(setup, preview, typed=NEW_EMAIL)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_TYPED_CONFIRMATION_INVALID
    assert confirmation(db_session).status == "pending"
    assert writes(setup.factory) == []
    assert execute_create(setup, preview).outcome == "created"


def test_successful_create_cannot_be_replayed(db_session: Session) -> None:
    setup = setup_service(db_session, [*ADDRESS_FREE, *ADDRESS_FREE, created_group()])
    preview = preview_create(setup)
    execute_create(setup, preview)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute_create(setup, preview)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_USED
    assert len(writes(setup.factory)) == 1


def test_changed_request_values_do_not_match_the_confirmation(db_session: Session) -> None:
    setup = setup_service(db_session, ADDRESS_FREE)
    preview = preview_create(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.execute_create(
            actor=setup.actor,
            organization_id=setup.organization_id,
            confirmation_token=preview.confirmation_token,
            email=NEW_EMAIL,
            name="Different",
            description=NEW_DESCRIPTION,
            typed_confirmation=preview.typed_confirmation,
            session_binding=SESSION,
        )
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_INVALID
    assert writes(setup.factory) == []


def test_other_session_is_rejected_before_any_google_call(db_session: Session) -> None:
    setup = setup_service(db_session, ADDRESS_FREE)
    preview = preview_create(setup)
    calls = len(setup.factory.calls)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute_create(setup, preview, session="session-binding-b")
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED
    assert len(setup.factory.calls) == calls
    assert confirmation(db_session).status == "rejected"


def test_connector_revision_change_is_rejected_before_any_google_call(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, ADDRESS_FREE)
    preview = preview_create(setup)
    setup.connector.connection_config_revision += 1
    db_session.commit()
    calls = len(setup.factory.calls)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute_create(setup, preview)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED
    assert len(setup.factory.calls) == calls
    assert confirmation(db_session).status == "rejected"


def test_address_taken_after_preview_rejects_without_write(db_session: Session) -> None:
    setup = setup_service(db_session, [*ADDRESS_FREE, {"id": "group-x", "email": NEW_EMAIL}])
    preview = preview_create(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute_create(setup, preview)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_ADDRESS_CONFLICT
    assert confirmation(db_session).status == "rejected"
    assert writes(setup.factory) == []


@pytest.mark.parametrize(
    "failure",
    [
        GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, retryable=True),
        http_error(503),
        http_error(429),
    ],
)
def test_transient_read_error_before_write_keeps_confirmation_pending(
    db_session: Session, failure: Any
) -> None:
    setup = setup_service(db_session, [*ADDRESS_FREE, failure, *ADDRESS_FREE, created_group()])
    preview = preview_create(setup)
    with pytest.raises(GoogleWorkspaceError):
        execute_create(setup, preview)
    assert confirmation(db_session).status == "pending"
    assert writes(setup.factory) == []
    assert execute_create(setup, preview).outcome == "created"
    assert len(writes(setup.factory)) == 1


def test_insert_conflict_is_definitive_and_not_retried(db_session: Session) -> None:
    setup = setup_service(db_session, [*ADDRESS_FREE, *ADDRESS_FREE, http_error(409)])
    preview = preview_create(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute_create(setup, preview)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_ADDRESS_CONFLICT
    assert not isinstance(caught.value, GroupChangeAmbiguousError)
    assert confirmation(db_session).status == "failed"
    assert len(writes(setup.factory)) == 1


def ambiguous_create(setup: Setup, failure: Any = None) -> Any:
    preview = preview_create(setup)
    with pytest.raises(GroupChangeAmbiguousError) as caught:
        execute_create(setup, preview)
    assert caught.value.correlation_id == str(confirmation(setup.service.db).id)
    assert confirmation(setup.service.db).status == "unknown"
    return preview


TIMEOUT = GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, retryable=True)


def test_absent_group_after_ambiguous_insert_stays_unknown_and_keeps_the_claim(
    db_session: Session,
) -> None:
    # Google can take minutes to show a new group: absence never concludes a create.
    setup = setup_service(
        db_session,
        [*ADDRESS_FREE, *ADDRESS_FREE, TIMEOUT, not_found(), not_found(), not_found()],
    )
    preview = ambiguous_create(setup)
    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=preview.confirmation_token,
    )
    assert result.status == "unknown"
    assert "several minutes" in result.message
    assert confirmation(db_session).status == "unknown"
    assert group_creation_claim_exists(
        db_session, organization_id=setup.organization_id, address=NEW_EMAIL
    )

    # Resolve-unknown refuses to close an absent create too early.
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.resolve_unknown(
            actor=setup.actor,
            organization_id=setup.organization_id,
            correlation_id=confirmation(db_session).id,
            typed_acknowledgement="RESOLVE UNKNOWN",
        )
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_RESOLUTION_TOO_EARLY
    assert confirmation(db_session).status == "unknown"
    assert len(writes(setup.factory)) == 1


def test_absent_create_can_be_resolved_as_not_applied_after_the_minimum_age(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [*ADDRESS_FREE, *ADDRESS_FREE, TIMEOUT, not_found()])
    ambiguous_create(setup)
    row = confirmation(db_session)
    row.consumed_at = datetime.now(UTC) - timedelta(minutes=11)
    db_session.commit()
    resolved = setup.service.resolve_unknown(
        actor=setup.actor,
        organization_id=setup.organization_id,
        correlation_id=row.id,
        typed_acknowledgement="RESOLVE UNKNOWN",
    )
    assert resolved.status == "observed_not_applied"
    assert confirmation(db_session).status == "failed"
    assert not group_creation_claim_exists(
        db_session, organization_id=setup.organization_id, address=NEW_EMAIL
    )
    assert len(writes(setup.factory)) == 1


def test_failed_reconcile_read_discards_an_earlier_observation(db_session: Session) -> None:
    # Attempt 1 sees the previous state; attempt 2 fails. The stale first read must not conclude
    # the update as not applied.
    setup = setup_service(
        db_session, [*read_existing(), *read_existing(), TIMEOUT, *read_existing(), TIMEOUT]
    )
    preview = preview_update(setup)
    with pytest.raises(GroupChangeAmbiguousError):
        execute_update(setup, preview)
    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=preview.confirmation_token,
    )
    assert result.status == "unknown"
    assert confirmation(db_session).status == "unknown"


def test_ambiguous_insert_reconciles_matching_group_as_applied(db_session: Session) -> None:
    setup = setup_service(db_session, [*ADDRESS_FREE, *ADDRESS_FREE, TIMEOUT, *read_created()])
    preview = ambiguous_create(setup)
    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=preview.confirmation_token,
    )
    assert result.status == "observed_applied_unattributed"
    assert result.group_google_id == GROUP_ID
    row = confirmation(db_session)
    assert row.status == "reconciled"
    assert row.group_google_id == GROUP_ID
    assert len(writes(setup.factory)) == 1


def test_unverifiable_write_response_is_unknown(db_session: Session) -> None:
    setup = setup_service(
        db_session, [*ADDRESS_FREE, *ADDRESS_FREE, created_group(name="Not requested")]
    )
    ambiguous_create(setup)


def test_mismatching_group_stays_unknown_until_an_administrator_resolves_it(
    db_session: Session,
) -> None:
    setup = setup_service(
        db_session,
        [
            *ADDRESS_FREE,
            *ADDRESS_FREE,
            TIMEOUT,
            *read_created(name="Someone else's"),
            *read_created(name="Someone else's"),
            *read_created(name="Someone else's"),
        ],
    )
    preview = ambiguous_create(setup)
    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=preview.confirmation_token,
    )
    assert result.status == "unknown"
    assert confirmation(db_session).status == "unknown"

    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.resolve_unknown(
            actor=setup.actor,
            organization_id=setup.organization_id,
            correlation_id=confirmation(db_session).id,
            typed_acknowledgement="resolve",
        )
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_TYPED_CONFIRMATION_INVALID

    resolved = setup.service.resolve_unknown(
        actor=setup.actor,
        organization_id=setup.organization_id,
        correlation_id=confirmation(db_session).id,
        typed_acknowledgement="RESOLVE UNKNOWN",
    )
    assert resolved.status == "observed_conflicting"
    assert confirmation(db_session).status == "reconciled"
    assert len(writes(setup.factory)) == 1


def test_reconcile_is_unavailable_for_pending_confirmation(db_session: Session) -> None:
    setup = setup_service(db_session, ADDRESS_FREE)
    preview = preview_create(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization_id,
            confirmation_token=preview.confirmation_token,
        )
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_RECONCILIATION_NOT_AVAILABLE


def test_resolve_unknown_refuses_executing_row_within_its_lease(db_session: Session) -> None:
    setup = setup_service(db_session, ADDRESS_FREE)
    preview_create(setup)
    row = confirmation(db_session)
    row.status = "executing"
    row.consumed_at = datetime.now(UTC)
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.resolve_unknown(
            actor=setup.actor,
            organization_id=setup.organization_id,
            correlation_id=row.id,
            typed_acknowledgement="RESOLVE UNKNOWN",
        )
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_RECONCILIATION_NOT_AVAILABLE


# Update ----------------------------------------------------------------------------------------


def test_update_preview_shows_diff_and_binds_state_without_reauthentication(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, read_existing())
    preview = preview_update(
        setup, update_values(name="Team renamed", description="New description")
    )
    assert preview.before_name == "Team"
    assert preview.after_name == "Team renamed"
    assert preview.before_description == "Old description"
    assert preview.after_description == "New description"
    assert preview.changed_fields == ["name", "description"]
    row = confirmation(db_session)
    assert row.operation == "group_update"
    assert row.target_key == f"group:{EXISTING_ID}"
    assert row.group_google_id == EXISTING_ID
    assert row.group_email_key == EXISTING_EMAIL
    assert row.reauthentication_grant_id is None
    assert row.previous_state_digest is not None
    assert [call["method"] for call in setup.factory.calls] == ["groups.get", "groups.list"]
    assert setup.factory.calls[0]["kwargs"]["fields"].endswith(",etag")


@pytest.mark.parametrize(
    ("values", "code"),
    [
        (update_values(name="Team"), GoogleWorkspaceErrorCode.GROUP_CHANGE_UNCHANGED),
        (
            update_values(name=None, description="Old description"),
            GoogleWorkspaceErrorCode.GROUP_CHANGE_UNCHANGED,
        ),
    ],
)
def test_update_preview_rejects_no_op(
    db_session: Session, values: dict[str, Any], code: GoogleWorkspaceErrorCode
) -> None:
    setup = setup_service(db_session, read_existing())
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_update(setup, values)
    assert code_of(caught) == code
    assert db_session.scalars(select(GoogleWorkspaceGroupChangeConfirmation)).all() == []


@pytest.mark.parametrize(
    ("values", "code"),
    [
        (update_values(name=None), GoogleWorkspaceErrorCode.GROUP_CHANGE_INPUT_INVALID),
        (
            update_values(name=None, description="  "),
            GoogleWorkspaceErrorCode.GROUP_CHANGE_DESCRIPTION_CLEAR_UNSUPPORTED,
        ),
        (
            update_values(impact_acknowledged=False),
            GoogleWorkspaceErrorCode.GROUP_CHANGE_INPUT_INVALID,
        ),
        (update_values(name="x" * 74), GoogleWorkspaceErrorCode.GROUP_CHANGE_INPUT_INVALID),
        (
            update_values(group_google_id="bad id"),
            GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID,
        ),
    ],
)
def test_update_preview_rejects_invalid_input_without_google_calls(
    db_session: Session, values: dict[str, Any], code: GoogleWorkspaceErrorCode
) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_update(setup, values)
    assert code_of(caught) == code
    assert setup.factory.calls == []


def test_update_rejects_group_outside_verified_customer(db_session: Session) -> None:
    setup = setup_service(db_session, [existing_group(), {"groups": []}])
    with pytest.raises(GoogleWorkspaceError) as caught:
        preview_update(setup)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH


def test_update_executes_one_patch_with_only_changed_fields(db_session: Session) -> None:
    setup = setup_service(
        db_session,
        [*read_existing(), *read_existing(), existing_group(name="Team renamed", etag='"e2"')],
    )
    preview = preview_update(setup)
    result = execute_update(setup, preview)
    assert result.outcome == "updated"
    [write] = writes(setup.factory)
    assert write["method"] == "groups.patch"
    assert write["kwargs"]["groupKey"] == EXISTING_ID
    assert write["kwargs"]["body"] == {"name": "Team renamed"}
    assert write["scopes"] == (DIRECTORY_GROUP_WRITE_SCOPE,)
    assert write["execute_kwargs"] == {"num_retries": 0}
    assert confirmation(db_session).status == "succeeded"


def test_update_rejects_state_change_after_preview_without_write(db_session: Session) -> None:
    setup = setup_service(db_session, [*read_existing(), *read_existing(etag='"etag-changed"')])
    preview = preview_update(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute_update(setup, preview)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED
    assert confirmation(db_session).status == "rejected"
    assert writes(setup.factory) == []


def test_update_execute_requires_same_values_and_acknowledgement(db_session: Session) -> None:
    setup = setup_service(db_session, read_existing())
    preview = preview_update(setup)
    with pytest.raises(GoogleWorkspaceError) as caught:
        execute_update(setup, preview, update_values(name="Something else"))
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_INVALID
    with pytest.raises(GoogleWorkspaceError) as unacknowledged:
        execute_update(setup, preview, update_values(impact_acknowledged=False))
    assert code_of(unacknowledged) == GoogleWorkspaceErrorCode.GROUP_CHANGE_INPUT_INVALID
    assert writes(setup.factory) == []


def test_unknown_update_reconciles_previous_state_as_not_applied(db_session: Session) -> None:
    setup = setup_service(
        db_session,
        [
            *read_existing(),
            *read_existing(),
            TIMEOUT,
            *read_existing(),
            *read_existing(etag='"e3"'),
            *read_existing(etag='"e3"'),
        ],
    )
    preview = preview_update(setup)
    with pytest.raises(GroupChangeAmbiguousError):
        execute_update(setup, preview)
    assert confirmation(db_session).status == "unknown"
    with pytest.raises(GoogleWorkspaceError) as blocked:
        preview_update(setup)
    assert code_of(blocked) == GoogleWorkspaceErrorCode.GROUP_CHANGE_UNRESOLVED
    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=preview.confirmation_token,
    )
    assert result.status == "observed_not_applied"
    assert confirmation(db_session).status == "failed"


def test_unknown_update_blocks_new_preview_and_reconciles_applied(db_session: Session) -> None:
    setup = setup_service(
        db_session,
        [
            *read_existing(),
            *read_existing(),
            http_error(503),
            *read_existing(),
            *read_existing(name="Team renamed", etag='"e4"'),
        ],
    )
    preview = preview_update(setup)
    with pytest.raises(GroupChangeAmbiguousError):
        execute_update(setup, preview)
    with pytest.raises(GoogleWorkspaceError) as blocked:
        preview_update(setup)
    assert code_of(blocked) == GoogleWorkspaceErrorCode.GROUP_CHANGE_UNRESOLVED
    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=preview.confirmation_token,
    )
    assert result.status == "observed_applied_unattributed"
    assert confirmation(db_session).status == "reconciled"
    assert len(writes(setup.factory)) == 1


# API -------------------------------------------------------------------------------------------


def _api_factory(responses: list[Any]) -> tuple[FakeFactory, Any]:
    factory = FakeFactory(responses)
    lookup = FakeLookup()
    return factory, lambda db: build_service(db, factory, lookup)


def _api_connector(db_session: Session) -> UUID:
    connector, _ = create_connector(db_session)
    connector.google_customer_id = CUSTOMER
    connector.identity_verification_status = "verified"
    db_session.commit()
    return connector.organization_id


SERVICE_PATH = "app.api.v1.group_changes.GoogleWorkspaceGroupChangeService.from_settings"


def test_api_create_flow_is_no_store_and_audits_without_names_or_secrets(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    factory, build = _api_factory([*ADDRESS_FREE, *ADDRESS_FREE, created_group()])
    base = f"/api/v1/organizations/{organization_id}/google-workspace/groups"
    values = create_values()
    with patch(SERVICE_PATH, side_effect=build):
        domains = client.get(f"{base}/changes/domains", headers=auth_headers)
        reauth = client.post(
            f"{base}/create/reauthenticate",
            json={**values, "password": DEMO_PASSWORD},
            headers=auth_headers,
        )
        preview = client.post(
            f"{base}/create/preview",
            json={**values, "reauthentication_token": reauth.json()["reauthentication_token"]},
            headers=auth_headers,
        )
        executed = client.post(
            f"{base}/create/execute",
            json={
                **values,
                "confirmation_token": preview.json()["confirmation_token"],
                "typed_confirmation": preview.json()["typed_confirmation"],
            },
            headers=auth_headers,
        )

    for response in (domains, reauth, preview, executed):
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store, max-age=0"
    assert domains.json() == {"eligible_domains": ["example.test", "second.test"]}
    assert executed.json()["outcome"] == "created"
    assert len(writes(factory)) == 1
    events = db_session.scalars(
        select(AuditEvent).where(AuditEvent.action.like("google_workspace.group_change.%"))
    ).all()
    assert {event.action for event in events} == {
        "google_workspace.group_change.create_reauthenticated",
        "google_workspace.group_change.create_previewed",
        "google_workspace.group_change.created",
    }
    serialized = json.dumps([event.metadata_json for event in events], default=str)
    for secret in (
        reauth.json()["reauthentication_token"],
        preview.json()["confirmation_token"],
        DEMO_PASSWORD,
        NEW_NAME,
        NEW_DESCRIPTION,
    ):
        assert secret not in serialized
    assert all(event.object_type == "google_workspace_group" for event in events)


def test_api_update_flow_and_ambiguous_detail(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    factory, build = _api_factory([*read_existing(), *read_existing(), TIMEOUT])
    base = f"/api/v1/organizations/{organization_id}/google-workspace/groups"
    values = update_values()
    with patch(SERVICE_PATH, side_effect=build):
        preview = client.post(f"{base}/update/preview", json=values, headers=auth_headers)
        executed = client.post(
            f"{base}/update/execute",
            json={**values, "confirmation_token": preview.json()["confirmation_token"]},
            headers=auth_headers,
        )
    assert preview.status_code == 200
    assert preview.json()["changed_fields"] == ["name"]
    assert executed.status_code == 504 or executed.status_code >= 500
    detail = executed.json()["detail"]
    assert detail["reconciliation_available"] is True
    assert detail["correlation_id"] == str(confirmation(db_session).id)
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.group_change.updated")
    )
    assert event is not None
    assert event.outcome == "unknown"
    assert event.metadata_json["confirmation_consumed"] is True
    assert len(writes(factory)) == 1


def test_api_resolve_unknown_requires_acknowledgement_and_is_audited(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    factory, build = _api_factory([*read_existing(), *read_existing(), TIMEOUT, not_found()])
    base = f"/api/v1/organizations/{organization_id}/google-workspace/groups"
    with patch(SERVICE_PATH, side_effect=build):
        preview = client.post(f"{base}/update/preview", json=update_values(), headers=auth_headers)
        client.post(
            f"{base}/update/execute",
            json={**update_values(), "confirmation_token": preview.json()["confirmation_token"]},
            headers=auth_headers,
        )
        correlation = str(confirmation(db_session).id)
        missing = client.post(
            f"{base}/changes/resolve-unknown",
            json={"correlation_id": correlation},
            headers=auth_headers,
        )
        resolved = client.post(
            f"{base}/changes/resolve-unknown",
            json={"correlation_id": correlation, "typed_acknowledgement": "RESOLVE UNKNOWN"},
            headers=auth_headers,
        )
    assert missing.status_code == 422
    assert resolved.status_code == 200, resolved.text
    # The group disappeared: neither the approved nor the previous state is visible.
    assert resolved.json()["status"] == "observed_conflicting"
    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "google_workspace.group_change.unknown_resolved"
        )
    )
    assert event is not None
    assert event.metadata_json["correlation_id"] == correlation


def test_api_customer_user_and_foreign_admin_are_rejected_before_the_service(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    connector = db_session.scalar(
        select(ConnectorConfig).where(ConnectorConfig.organization_id == organization_id)
    )
    assert connector is not None
    member = add_user(db_session, "group-change-member@example.test")
    add_membership(db_session, member, str(connector.organization.customer_id), "customer_user")
    base = f"/api/v1/organizations/{organization_id}/google-workspace/groups"
    with patch(SERVICE_PATH) as factory:
        headers = login_headers(client, member.email)
        responses = [
            client.get(f"{base}/changes/domains", headers=headers),
            client.post(
                f"{base}/create/reauthenticate",
                json={**create_values(), "password": "x"},
                headers=headers,
            ),
            client.post(f"{base}/update/preview", json=update_values(), headers=headers),
            client.post(
                f"{base}/changes/resolve-unknown",
                json={
                    "correlation_id": "00000000-0000-0000-0000-000000000000",
                    "typed_acknowledgement": "RESOLVE UNKNOWN",
                },
                headers=headers,
            ),
        ]
    assert [response.status_code for response in responses] == [403, 403, 403, 403]
    factory.assert_not_called()
    rejected = db_session.scalars(
        select(AuditEvent).where(
            AuditEvent.action.like("google_workspace.group_change.%"),
            AuditEvent.outcome == "rejected",
        )
    ).all()
    assert len(rejected) == 4


def test_api_rejects_unknown_fields_and_never_reflects_password(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization_id = _api_connector(db_session)
    base = f"/api/v1/organizations/{organization_id}/google-workspace/groups"
    marker = "fictional-group-password-marker"
    with patch(SERVICE_PATH) as factory:
        extra = client.post(
            f"{base}/update/preview",
            json={**update_values(), "email": "rename@example.test"},
            headers=auth_headers,
        )
        bad_password = client.post(
            f"{base}/create/reauthenticate",
            json={**create_values(), "password": {"nested": marker}},
            headers=auth_headers,
        )
    assert extra.status_code == 422
    assert bad_password.status_code == 422
    assert marker not in bad_password.text
    factory.assert_not_called()


def test_tenant_removal_and_replacement_know_the_group_change_table() -> None:
    from app.services import workspace_tenant_removal

    assert GoogleWorkspaceGroupChangeConfirmation in workspace_tenant_removal.CONFIRMATION_MODELS
    for parent in ("connector_configs", "organizations"):
        assert (
            "google_workspace_group_change_confirmations"
            in workspace_tenant_removal.KNOWN_REMOVAL_FK_TABLES[parent]
        )


# Review hardening ------------------------------------------------------------------------------


def test_failing_execute_never_rejects_a_newer_preview_on_the_reused_row(
    db_session: Session,
) -> None:
    # Another administrator re-previews the same group (the row is reused with a new token)
    # while an older execute is running; the older execute's rejection must not touch it.
    setup = setup_service(db_session, [*read_existing(), *read_existing(etag='"etag-changed"')])
    preview = preview_update(setup)
    original_read = setup.service._read_group

    def read_then_repreview(*args: Any, **kwargs: Any) -> Any:
        result = original_read(*args, **kwargs)
        row = confirmation(db_session)
        row.token_digest = confirmation_token_digest("newer-preview-token")
        db_session.commit()
        return result

    with patch.object(setup.service, "_read_group", side_effect=read_then_repreview):
        with pytest.raises(GoogleWorkspaceError) as caught:
            execute_update(setup, preview)
    assert code_of(caught) == GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED
    row = confirmation(db_session)
    assert row.status == "pending"
    assert row.token_digest == confirmation_token_digest("newer-preview-token")
    assert writes(setup.factory) == []


def test_reject_pending_requires_the_callers_token(db_session: Session) -> None:
    setup = setup_service(db_session, read_existing())
    preview = preview_update(setup)
    row_id = confirmation(db_session).id
    setup.service._reject_pending(row_id, confirmation_token_digest("someone-else"))
    assert confirmation(db_session).status == "pending"
    setup.service._reject_pending(row_id, confirmation_token_digest(preview.confirmation_token))
    assert confirmation(db_session).status == "rejected"


def test_succeeded_rows_are_kept_as_history_when_the_target_is_reused(
    db_session: Session,
) -> None:
    setup = setup_service(
        db_session,
        [
            *read_existing(),
            *read_existing(),
            existing_group(name="Team renamed", etag='"etag-2"'),
            *read_existing(name="Team renamed", etag='"etag-2"'),
        ],
    )
    first = preview_update(setup)
    execute_update(setup, first)
    second = preview_update(setup, update_values(name="Team renamed again"))
    rows = db_session.scalars(select(GoogleWorkspaceGroupChangeConfirmation)).all()
    assert len(rows) == 2
    history = next(row for row in rows if row.status == "succeeded")
    current = next(row for row in rows if row.status == "pending")
    assert history.target_key == f"group:{EXISTING_ID}#{history.id}"
    assert current.target_key == f"group:{EXISTING_ID}"
    assert current.token_digest == confirmation_token_digest(second.confirmation_token)
    assert history.requested_changes_digest != current.requested_changes_digest


def test_succeeded_create_is_kept_when_the_address_is_free_again(db_session: Session) -> None:
    setup = setup_service(
        db_session, [*ADDRESS_FREE, *ADDRESS_FREE, created_group(), *ADDRESS_FREE]
    )
    execute_create(setup, preview_create(setup))
    # The group was later deleted in Google Admin; a new creation keeps the old evidence row.
    preview_create(setup)
    rows = db_session.scalars(select(GoogleWorkspaceGroupChangeConfirmation)).all()
    assert sorted(row.status for row in rows) == ["pending", "succeeded"]
    history = next(row for row in rows if row.status == "succeeded")
    assert history.target_key == f"email:{NEW_EMAIL}#{history.id}"
    assert history.group_google_id == GROUP_ID


def test_harmless_whitespace_normalisation_by_google_is_still_verified(
    db_session: Session,
) -> None:
    setup = setup_service(
        db_session,
        [
            *ADDRESS_FREE,
            *ADDRESS_FREE,
            created_group(name=f" {NEW_NAME} ", description=f"{NEW_DESCRIPTION}\r\n"),
        ],
    )
    result = execute_create(setup, preview_create(setup))
    assert result.outcome == "created"
    assert confirmation(db_session).status == "succeeded"


def test_update_rereads_the_group_under_the_claim_lock_before_patching(
    db_session: Session,
) -> None:
    setup = setup_service(
        db_session,
        [*read_existing(), *read_existing(), existing_group(name="Team renamed", etag='"e2"')],
    )
    preview = preview_update(setup)
    events: list[str] = []
    original_read = setup.service._read_group

    def record_read(*args: Any, **kwargs: Any) -> Any:
        events.append("read")
        return original_read(*args, **kwargs)

    def record_lock(_db: Any, _organization_id: Any, claim: str) -> None:
        events.append(f"lock:{claim}")

    with (
        patch.object(setup.service, "_read_group", side_effect=record_read),
        patch(
            "app.services.google_workspace_group_changes.acquire_mutation_claim_lock",
            side_effect=record_lock,
        ),
    ):
        execute_update(setup, preview)
    assert events == [f"lock:group:{EXISTING_ID}", "read"]
    assert [call["method"] for call in writes(setup.factory)] == ["groups.patch"]
