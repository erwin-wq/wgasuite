from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError
from httplib2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_credentials import DIRECTORY_GROUP_MEMBER_SCOPE
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import (
    AuditEvent,
    ConnectorConfig,
    GoogleWorkspaceGroupMembershipConfirmation,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_group_member_role import (
    GoogleWorkspaceGroupMemberRoleService,
    GroupMemberRoleAmbiguousError,
    GroupMemberRoleReconciliationError,
)
from app.services.google_workspace_groups import GoogleWorkspaceGroupsService
from tests.conftest import DEMO_PASSWORD
from tests.test_customer_data_scoping import (
    add_membership,
    add_user,
    create_customer,
    create_organization,
    login_headers,
)
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_groups import (
    FakeClientFactory,
    FakeDirectoryClient,
    FakeUserLookup,
    group_resolution_client,
    identity,
    member_response,
)

SESSION = "session-binding-digest"
PERSON = "person@primary.example"


@dataclass
class Setup:
    service: GoogleWorkspaceGroupMemberRoleService
    factory: FakeClientFactory
    lookup: FakeUserLookup
    actor: Any
    organization_id: UUID
    connector: ConnectorConfig


def members(*items: dict[str, str]) -> FakeDirectoryClient:
    return FakeDirectoryClient({"members": list(items)})


def resolution(*items: dict[str, str]) -> list[FakeDirectoryClient]:
    """Clients consumed by one group/member resolution: group get+verify, then members list."""

    return [group_resolution_client(), members(*items)]


def other_owner() -> dict[str, str]:
    return member_response("owner@primary.example", google_id="owner-1", role="OWNER")


def setup_service(
    db: Session,
    clients: list[FakeDirectoryClient],
    *,
    extra_identities: dict[str, Any] | None = None,
) -> Setup:
    connector, actor = create_connector(db)
    lookup = FakeUserLookup(
        {
            "admin@example.com": identity("admin@example.com", "admin-1"),
            PERSON: identity(PERSON, "user-1"),
            **(extra_identities or {}),
        }
    )
    factory = FakeClientFactory(clients)
    groups = GoogleWorkspaceGroupsService(db, factory, lookup)  # type: ignore[arg-type]
    service = GoogleWorkspaceGroupMemberRoleService(
        db,
        groups,
        SimpleNamespace(  # type: ignore[arg-type]
            google_workspace_recovery_lockdown=False,
            workspace_tenant_removal_reauthentication_minutes=5,
        ),
        poll_delays=(0,),
    )
    return Setup(service, factory, lookup, actor, connector.organization_id, connector)


def write_calls(setup: Setup) -> list[dict[str, Any]]:
    return [
        call for call in setup.factory.calls if call["scopes"] == (DIRECTORY_GROUP_MEMBER_SCOPE,)
    ]


def preview(setup: Setup, target_role: str, token: str | None = None, session: str = SESSION):
    return setup.service.preview(
        actor=setup.actor,
        organization_id=setup.organization_id,
        group_email="team@primary.example",
        member_email=PERSON,
        target_role=target_role,
        session_binding=session,
        reauthentication_token=token,
    )


def reauthenticate(setup: Setup, target_role: str, session: str = SESSION) -> str:
    return setup.service.reauthenticate(
        actor=setup.actor,
        organization_id=setup.organization_id,
        group_email="team@primary.example",
        member_email=PERSON,
        target_role=target_role,
        password=DEMO_PASSWORD,
        session_binding=session,
    ).reauthentication_token


def execute(
    setup: Setup,
    token: str,
    target_role: str,
    typed: str | None = None,
    session: str = SESSION,
):
    return setup.service.execute(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=token,
        target_role=target_role,
        typed_confirmation=typed,
        session_binding=session,
    )


def only_confirmation(db: Session) -> GoogleWorkspaceGroupMembershipConfirmation:
    rows = db.scalars(
        select(GoogleWorkspaceGroupMembershipConfirmation).where(
            GoogleWorkspaceGroupMembershipConfirmation.operation == "role_change"
        )
    ).all()
    assert len(rows) == 1
    return rows[0]


def test_member_to_manager_sends_one_role_only_patch_without_retry(db_session: Session) -> None:
    write = FakeDirectoryClient(member_response(role="MANAGER"))
    setup = setup_service(
        db_session,
        [*resolution(member_response()), *resolution(member_response()), write],
    )

    previewed = preview(setup, "MANAGER")
    result = execute(setup, previewed.confirmation_token, "MANAGER")

    assert previewed.current_role == "MEMBER"
    assert previewed.owner_change is False
    assert previewed.requires_reauthentication is False
    assert previewed.typed_confirmation is None
    assert result.previous_role == "MEMBER"
    assert result.role == "MANAGER"
    assert len(write_calls(setup)) == 1
    assert len(write.calls) == 1
    assert write.calls[0]["method"] == "patch"
    assert write.calls[0]["kwargs"]["groupKey"] == "group-1"
    assert write.calls[0]["kwargs"]["memberKey"] == "user-1"
    assert write.calls[0]["kwargs"]["body"] == {"role": "MANAGER"}
    assert write.calls[0]["execute_kwargs"] == {"num_retries": 0}
    confirmation = only_confirmation(db_session)
    assert confirmation.status == "succeeded"
    assert confirmation.token_digest != previewed.confirmation_token
    assert confirmation.connector_config_id == setup.connector.id
    assert confirmation.connector_config_revision == setup.connector.connection_config_revision
    assert confirmation.session_binding_digest == SESSION
    assert confirmation.reauthentication_grant_id is None

    with pytest.raises(GoogleWorkspaceError) as replay:
        execute(setup, previewed.confirmation_token, "MANAGER")
    assert replay.value.code == GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED
    assert len(write_calls(setup)) == 1


def test_granting_owner_requires_bound_reauthentication_and_typed_confirmation(
    db_session: Session,
) -> None:
    write = FakeDirectoryClient(member_response(role="OWNER"))
    setup = setup_service(
        db_session,
        [
            *resolution(member_response()),  # preview without reauthentication
            *resolution(member_response()),  # reauthenticate
            *resolution(member_response()),  # preview
            *resolution(member_response()),  # execute without typed confirmation
            *resolution(member_response()),  # execute
            write,
        ],
    )

    with pytest.raises(GoogleWorkspaceError) as missing:
        preview(setup, "OWNER")
    assert missing.value.code == GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_REQUIRED
    assert db_session.scalar(select(GoogleWorkspaceGroupMembershipConfirmation)) is None

    grant_token = reauthenticate(setup, "OWNER")
    grant = db_session.scalar(select(WorkspaceTenantReauthenticationGrant))
    assert grant is not None
    assert grant.token_digest != grant_token
    assert grant.target_google_id == "group-1:user-1"
    assert grant.operation == "group_member_role:OWNER"
    assert grant.connector_config_revision == setup.connector.connection_config_revision
    previewed = preview(setup, "OWNER", grant_token)
    assert previewed.owner_change is True
    assert previewed.typed_confirmation == PERSON
    assert previewed.warnings

    with pytest.raises(GoogleWorkspaceError) as untyped:
        execute(setup, previewed.confirmation_token, "OWNER", typed="someone@primary.example")
    assert untyped.value.code == GoogleWorkspaceErrorCode.GROUP_ROLE_TYPED_CONFIRMATION_INVALID
    assert write_calls(setup) == []

    result = execute(setup, previewed.confirmation_token, "OWNER", typed=PERSON.upper())
    assert result.role == "OWNER"
    assert write.calls[0]["kwargs"]["body"] == {"role": "OWNER"}
    assert len(write_calls(setup)) == 1


def test_reauthentication_grant_is_single_use_and_bound_to_session_and_role(
    db_session: Session,
) -> None:
    setup = setup_service(
        db_session,
        [
            *resolution(member_response()),  # reauthenticate for OWNER
            *resolution(member_response()),  # preview MANAGER->? with other session
            *resolution(member_response()),  # preview OWNER
            *resolution(member_response()),  # replayed grant
        ],
    )
    token = reauthenticate(setup, "OWNER")

    with pytest.raises(GoogleWorkspaceError) as other_session:
        preview(setup, "OWNER", token, session="another-session")
    assert other_session.value.code == GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_REQUIRED

    preview(setup, "OWNER", token)
    with pytest.raises(GoogleWorkspaceError) as replay:
        preview(setup, "OWNER", token)
    assert replay.value.code in {
        GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_REQUIRED,
        GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED,
    }
    assert write_calls(setup) == []


def test_wrong_password_creates_no_grant_and_reads_nothing(db_session: Session) -> None:
    setup = setup_service(db_session, [])

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.reauthenticate(
            actor=setup.actor,
            organization_id=setup.organization_id,
            group_email="team@primary.example",
            member_email=PERSON,
            target_role="OWNER",
            password="not-the-password",
            session_binding=SESSION,
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_FAILED
    assert db_session.scalar(select(WorkspaceTenantReauthenticationGrant)) is None
    assert setup.factory.calls == []


def test_reauthentication_is_refused_for_non_owner_changes(db_session: Session) -> None:
    setup = setup_service(db_session, resolution(member_response()))

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup, "MANAGER")

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_ROLE_INPUT_INVALID
    assert db_session.scalar(select(WorkspaceTenantReauthenticationGrant)) is None


def test_last_direct_owner_cannot_be_demoted(db_session: Session) -> None:
    setup = setup_service(db_session, resolution(member_response(role="OWNER")))

    with pytest.raises(GoogleWorkspaceError) as raised:
        reauthenticate(setup, "MANAGER")

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_ROLE_LAST_OWNER_PROTECTED
    assert write_calls(setup) == []


def test_owner_demotion_binds_owner_count_and_rejects_concurrent_owner_change(
    db_session: Session,
) -> None:
    owner = member_response(role="OWNER")
    setup = setup_service(
        db_session,
        [
            *resolution(owner, other_owner()),
            *resolution(owner, other_owner()),
            # The other owner was demoted elsewhere after preview.
            *resolution(owner, member_response("owner@primary.example", google_id="owner-1")),
        ],
    )
    previewed = preview(setup, "MEMBER", reauthenticate(setup, "MEMBER"))
    assert previewed.current_role == "OWNER"
    assert any("2 direct owners" in warning for warning in previewed.warnings)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, previewed.confirmation_token, "MEMBER", typed=PERSON)

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_ROLE_STATE_CHANGED
    assert only_confirmation(db_session).status == "rejected"
    assert write_calls(setup) == []


def test_owner_demotion_succeeds_when_another_owner_remains(db_session: Session) -> None:
    owner = member_response(role="OWNER")
    write = FakeDirectoryClient(member_response(role="MANAGER"))
    setup = setup_service(
        db_session,
        [
            *resolution(owner, other_owner()),
            *resolution(owner, other_owner()),
            *resolution(owner, other_owner()),
            write,
        ],
    )
    previewed = preview(setup, "MANAGER", reauthenticate(setup, "MANAGER"))

    result = execute(setup, previewed.confirmation_token, "MANAGER", typed=PERSON)

    assert result.previous_role == "OWNER"
    assert write.calls[0]["kwargs"]["body"] == {"role": "MANAGER"}
    assert len(write_calls(setup)) == 1


def test_connector_revision_change_rejects_before_any_google_write(db_session: Session) -> None:
    setup = setup_service(
        db_session, [*resolution(member_response()), *resolution(member_response())]
    )
    previewed = preview(setup, "MANAGER")
    setup.connector.connection_config_revision += 1
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, previewed.confirmation_token, "MANAGER")

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_ROLE_STATE_CHANGED
    assert only_confirmation(db_session).status == "rejected"
    assert write_calls(setup) == []


def test_owner_grant_is_invalidated_by_connector_revision_change(db_session: Session) -> None:
    setup = setup_service(
        db_session,
        [*resolution(member_response()), *resolution(member_response())],
    )
    token = reauthenticate(setup, "OWNER")
    setup.connector.connection_config_revision += 1
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, "OWNER", token)

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_REQUIRED


@pytest.mark.parametrize(
    ("observed", "session"),
    [
        (member_response(role="MANAGER"), SESSION),  # role changed elsewhere
        (member_response(), "another-session"),  # different bearer session
    ],
)
def test_stale_role_or_session_rejects_without_write(
    db_session: Session, observed: dict[str, str], session: str
) -> None:
    setup = setup_service(
        db_session, [*resolution(member_response()), *resolution(observed)]
    )
    previewed = preview(setup, "MANAGER")

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, previewed.confirmation_token, "MANAGER", session=session)

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_ROLE_STATE_CHANGED
    assert write_calls(setup) == []


def test_member_removed_after_preview_is_state_changed(db_session: Session) -> None:
    setup = setup_service(db_session, [*resolution(member_response()), *resolution()])
    previewed = preview(setup, "MANAGER")

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, previewed.confirmation_token, "MANAGER")

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_ROLE_STATE_CHANGED
    assert write_calls(setup) == []


def test_target_role_must_match_confirmation_and_expiry_is_enforced(db_session: Session) -> None:
    setup = setup_service(db_session, resolution(member_response()))
    previewed = preview(setup, "MANAGER")

    with pytest.raises(GoogleWorkspaceError) as mismatch:
        execute(setup, previewed.confirmation_token, "OWNER")
    assert mismatch.value.code == GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_INVALID

    confirmation = only_confirmation(db_session)
    confirmation.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as expired:
        execute(setup, previewed.confirmation_token, "MANAGER")
    assert expired.value.code == GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_EXPIRED
    db_session.refresh(confirmation)
    assert confirmation.status == "expired"
    assert write_calls(setup) == []


@pytest.mark.parametrize(
    ("member_email", "observed", "extra", "expected"),
    [
        (
            PERSON,
            member_response(role="MANAGER"),
            None,
            GoogleWorkspaceErrorCode.GROUP_ROLE_UNCHANGED,
        ),
        (PERSON, None, None, GoogleWorkspaceErrorCode.GROUP_MEMBER_NOT_FOUND),
        (
            "admin@example.local",
            member_response("admin@example.local", google_id="self-1"),
            {"admin@example.local": identity("admin@example.local", "self-1")},
            GoogleWorkspaceErrorCode.GROUP_ROLE_MEMBER_PROTECTED,
        ),
        (
            "admin@example.com",
            member_response("admin@example.com", google_id="admin-1"),
            None,
            GoogleWorkspaceErrorCode.GROUP_ROLE_MEMBER_PROTECTED,
        ),
        (
            "nested@primary.example",
            member_response("nested@primary.example", google_id="group-2", member_type="GROUP"),
            None,
            GoogleWorkspaceErrorCode.GROUP_MEMBER_UNSUPPORTED,
        ),
    ],
)
def test_ineligible_role_changes_fail_closed_at_preview(
    db_session: Session,
    member_email: str,
    observed: dict[str, str] | None,
    extra: dict[str, Any] | None,
    expected: GoogleWorkspaceErrorCode,
) -> None:
    clients = (
        resolution(observed) if observed is not None else resolution()
    )
    if expected == GoogleWorkspaceErrorCode.GROUP_MEMBER_UNSUPPORTED:
        # The nested group has no Directory user identity; CORE-003 resolution lists members.
        clients = [group_resolution_client(), members(observed)]  # type: ignore[arg-type]
    setup = setup_service(db_session, clients, extra_identities=extra)

    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.preview(
            actor=setup.actor,
            organization_id=setup.organization_id,
            group_email="team@primary.example",
            member_email=member_email,
            target_role="MANAGER",
            session_binding=SESSION,
            reauthentication_token=None,
        )

    assert raised.value.code == expected
    assert write_calls(setup) == []
    assert db_session.scalar(select(GoogleWorkspaceGroupMembershipConfirmation)) is None


def test_cross_tenant_member_is_rejected_before_member_listing(db_session: Session) -> None:
    setup = setup_service(
        db_session,
        [group_resolution_client()],
        extra_identities={
            PERSON: identity(PERSON, "foreign", customer_id="customer-google-2"),
        },
    )

    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, "MANAGER")

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH
    assert len(setup.factory.calls) == 1


def test_recovery_lockdown_blocks_before_google_clients(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    setup.service.settings.google_workspace_recovery_lockdown = True

    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, "MANAGER")

    assert raised.value.code == GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN
    assert setup.factory.calls == []


def test_invalid_role_is_rejected_locally(db_session: Session) -> None:
    setup = setup_service(db_session, [])

    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup, "SUPERUSER")

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_ROLE_INPUT_INVALID
    assert setup.factory.calls == []


@pytest.mark.parametrize(
    ("status_code", "expected_status", "ambiguous"),
    [(429, "failed", False), (503, "unknown", True), (404, "failed", False)],
)
def test_write_outcomes_are_single_attempt_and_classified(
    db_session: Session, status_code: int, expected_status: str, ambiguous: bool
) -> None:
    upstream = HttpError(
        Response({"status": str(status_code)}), b'{"error":{"message":"private detail"}}'
    )
    write = FakeDirectoryClient(upstream)
    setup = setup_service(
        db_session,
        [*resolution(member_response()), *resolution(member_response()), write],
    )
    previewed = preview(setup, "MANAGER")

    expected_error = GroupMemberRoleAmbiguousError if ambiguous else GoogleWorkspaceError
    with pytest.raises(expected_error) as raised:
        execute(setup, previewed.confirmation_token, "MANAGER")

    assert "private detail" not in str(raised.value)
    assert len(write.calls) == 1
    assert write.calls[0]["execute_kwargs"] == {"num_retries": 0}
    assert only_confirmation(db_session).status == expected_status


def test_unexpected_write_response_is_unknown_not_success(db_session: Session) -> None:
    write = FakeDirectoryClient(member_response(role="MEMBER"))
    setup = setup_service(
        db_session,
        [*resolution(member_response()), *resolution(member_response()), write],
    )
    previewed = preview(setup, "MANAGER")

    with pytest.raises(GroupMemberRoleAmbiguousError):
        execute(setup, previewed.confirmation_token, "MANAGER")

    assert only_confirmation(db_session).status == "unknown"


def test_ambiguous_change_reconciles_read_only_without_resubmitting(db_session: Session) -> None:
    write = FakeDirectoryClient(TimeoutError("private timeout"))
    setup = setup_service(
        db_session,
        [
            *resolution(member_response()),
            *resolution(member_response()),
            write,
            group_resolution_client(),
            members(member_response(role="MANAGER")),
        ],
    )
    previewed = preview(setup, "MANAGER")
    with pytest.raises(GroupMemberRoleAmbiguousError):
        execute(setup, previewed.confirmation_token, "MANAGER")

    result = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=previewed.confirmation_token,
        target_role="MANAGER",
    )

    assert result.status == "verified"
    assert result.observed_role == "MANAGER"
    assert "does not prove" in result.message
    assert len(write_calls(setup)) == 1
    assert only_confirmation(db_session).status == "reconciled"


def test_in_flight_add_blocks_role_preview_and_in_flight_role_blocks_remove(
    db_session: Session,
) -> None:
    setup = setup_service(
        db_session,
        [*resolution(member_response()), group_resolution_client(), members(member_response())],
    )
    in_flight_add = GoogleWorkspaceGroupMembershipConfirmation(
        organization_id=setup.organization_id,
        actor_user_id=setup.actor.id,
        operation="add",
        group_google_id="group-1",
        group_primary_email="team@primary.example",
        member_google_id="user-1",
        member_primary_email=PERSON,
        token_digest="a" * 64,
        status="unknown",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    db_session.add(in_flight_add)
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as role_blocked:
        preview(setup, "MANAGER")
    assert role_blocked.value.code == GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED

    in_flight_add.operation = "role_change"
    in_flight_add.customer_id = UUID(int=1)
    in_flight_add.connector_config_id = setup.connector.id
    in_flight_add.connector_config_revision = 1
    in_flight_add.google_customer_id = "customer-google-1"
    in_flight_add.expected_role = "MEMBER"
    in_flight_add.target_role = "MANAGER"
    in_flight_add.state_fingerprint = "b" * 64
    in_flight_add.session_binding_digest = SESSION
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as remove_blocked:
        setup.service.groups.preview_change(
            actor=setup.actor,
            organization_id=setup.organization_id,
            operation="remove",
            session_binding=SESSION,
            group_email="team@primary.example",
            member_email=PERSON,
        )
    assert remove_blocked.value.code == GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED
    assert write_calls(setup) == []


def test_member_listing_marks_role_change_support() -> None:
    owner = GoogleWorkspaceGroupsService._member_from_response(member_response(role="OWNER"))
    nested = GoogleWorkspaceGroupsService._member_from_response(
        member_response("nested@primary.example", google_id="g", member_type="GROUP")
    )
    assert owner.mutation_supported is False
    assert owner.role_change_supported is True
    assert nested.role_change_supported is False


def _route(organization_id: object, suffix: str = "") -> str:
    return (
        f"/api/v1/organizations/{organization_id}/google-workspace/groups/members/role{suffix}"
    )


def test_api_flow_is_session_bound_no_store_and_audit_redacted(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
    testing_session_local: Any,
) -> None:
    write = FakeDirectoryClient(member_response(role="OWNER"))
    setup = setup_service(
        db_session,
        [
            *resolution(member_response()),
            *resolution(member_response()),
            *resolution(member_response()),
            write,
        ],
    )
    with patch(
        "app.api.v1.router.GoogleWorkspaceGroupMemberRoleService.from_settings",
        return_value=setup.service,
    ):
        reauth = client.post(
            _route(setup.organization_id, "/reauthenticate"),
            headers=auth_headers,
            json={
                "group_email": "team@primary.example",
                "member_email": PERSON,
                "target_role": "OWNER",
                "password": DEMO_PASSWORD,
            },
        )
        assert reauth.status_code == 200, reauth.text
        assert reauth.headers["cache-control"] == "no-store, max-age=0"
        grant_token = reauth.json()["reauthentication_token"]
        previewed = client.post(
            _route(setup.organization_id, "/preview"),
            headers=auth_headers,
            json={
                "group_email": "team@primary.example",
                "member_email": PERSON,
                "target_role": "OWNER",
                "reauthentication_token": grant_token,
            },
        )
        assert previewed.status_code == 200, previewed.text
        body = previewed.json()
        assert body["typed_confirmation"] == PERSON
        changed = client.post(
            _route(setup.organization_id),
            headers=auth_headers,
            json={
                "confirmation_token": body["confirmation_token"],
                "target_role": "OWNER",
                "typed_confirmation": PERSON,
            },
        )
    assert changed.status_code == 200, changed.text
    assert changed.json()["role"] == "OWNER"
    assert len(write.calls) == 1
    confirmation = only_confirmation(db_session)
    assert confirmation.session_binding_digest not in {None, "", SESSION}
    assert auth_headers["Authorization"].split()[1] not in json.dumps(
        [confirmation.session_binding_digest]
    )

    with testing_session_local() as audit_db:
        events = audit_db.scalars(
            select(AuditEvent).where(AuditEvent.action.like("google_workspace.group_member_role.%"))
        ).all()
    assert {event.action for event in events} == {
        "google_workspace.group_member_role.reauthenticated",
        "google_workspace.group_member_role.previewed",
        "google_workspace.group_member_role.changed",
    }
    serialized = json.dumps([event.metadata_json for event in events], default=str)
    for secret in (DEMO_PASSWORD, grant_token, body["confirmation_token"]):
        assert secret not in serialized
    changed_event = next(e for e in events if e.action.endswith(".changed"))
    assert changed_event.metadata_json["member_role"] == "OWNER"
    assert changed_event.metadata_json["owner_change"] is True


def test_customer_user_and_foreign_admin_cannot_change_roles(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
) -> None:
    customer = create_customer(client, auth_headers, "Group Role Customer")
    organization = create_organization(client, auth_headers, customer["id"], "Group Role Org")
    customer_user = add_user(db_session, "group-role-user@example.test")
    add_membership(db_session, customer_user, customer["id"], "customer_user")
    other = create_customer(client, auth_headers, "Group Role Other")
    foreign_admin = add_user(db_session, "group-role-foreign@example.test")
    add_membership(db_session, foreign_admin, other["id"], "customer_admin")

    with patch(
        "app.api.v1.router.GoogleWorkspaceGroupMemberRoleService.from_settings"
    ) as factory:
        for email in (customer_user.email, foreign_admin.email):
            headers = login_headers(client, email)
            for suffix, payload in (
                (
                    "/preview",
                    {
                        "group_email": "team@example.test",
                        "member_email": "person@example.test",
                        "target_role": "MANAGER",
                    },
                ),
                ("", {"confirmation_token": "x" * 32, "target_role": "MANAGER"}),
            ):
                response = client.post(
                    _route(organization["id"], suffix), headers=headers, json=payload
                )
                assert response.status_code == 403
    factory.assert_not_called()
    denied = db_session.scalars(
        select(AuditEvent).where(
            AuditEvent.customer_id == UUID(customer["id"]),
            AuditEvent.action.like("google_workspace.group_member_role.%"),
        )
    ).all()
    assert denied and all(event.outcome == "rejected" for event in denied)


def test_validation_errors_do_not_reflect_password_input(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    connector, _ = create_connector(db_session)
    marker = "fictional-group-role-secret-marker"

    response = client.post(
        _route(connector.organization_id, "/reauthenticate"),
        headers=auth_headers,
        json={
            "group_email": "team@primary.example",
            "member_email": PERSON,
            "target_role": "OWNER",
            "password": {"unexpected": marker},
        },
    )

    assert response.status_code == 422
    assert marker not in response.text


# --------------------------------------------------------------- post-release hardening


def ledger_row(
    setup: Setup,
    *,
    operation: str = "role_change",
    member_google_id: str = "owner-1",
    member_email: str = "owner@primary.example",
    status: str = "succeeded",
    expected_role: str | None = "OWNER",
    target_role: str | None = "MEMBER",
    consumed_minutes_ago: float = 0.5,
) -> GoogleWorkspaceGroupMembershipConfirmation:
    now = datetime.now(UTC)
    values: dict[str, Any] = {}
    if operation == "role_change":
        values = {
            "customer_id": UUID(int=1),
            "connector_config_id": setup.connector.id,
            "connector_config_revision": setup.connector.connection_config_revision,
            "google_customer_id": "customer-google-1",
            "expected_role": expected_role,
            "target_role": target_role,
            "state_fingerprint": "b" * 64,
            "session_binding_digest": SESSION,
        }
    row = GoogleWorkspaceGroupMembershipConfirmation(
        organization_id=setup.organization_id,
        actor_user_id=setup.actor.id,
        operation=operation,
        group_google_id="group-1",
        group_primary_email="team@primary.example",
        member_google_id=member_google_id,
        member_primary_email=member_email,
        token_digest=(operation[0] + member_google_id[0]) * 32,
        status=status,
        expires_at=now + timedelta(minutes=5),
        consumed_at=now - timedelta(minutes=consumed_minutes_ago),
        **values,
    )
    setup.service.db.add(row)
    setup.service.db.commit()
    return row


def role_row(
    db: Session, member_google_id: str = "user-1"
) -> GoogleWorkspaceGroupMembershipConfirmation:
    row = db.scalar(
        select(GoogleWorkspaceGroupMembershipConfirmation).where(
            GoogleWorkspaceGroupMembershipConfirmation.operation == "role_change",
            GoogleWorkspaceGroupMembershipConfirmation.member_google_id == member_google_id,
        )
    )
    assert row is not None
    return row


@pytest.mark.parametrize("ledger_status", ["executing", "unknown", "succeeded", "reconciled"])
def test_owner_demotion_uses_local_ledger_when_directory_listing_lags(
    db_session: Session, ledger_status: str
) -> None:
    owner = member_response(role="OWNER")
    setup = setup_service(
        db_session,
        [
            *resolution(owner, other_owner()),
            *resolution(owner, other_owner()),
            # Google still lists the other owner as OWNER although WGASuite demoted it.
            *resolution(owner, other_owner()),
        ],
    )
    previewed = preview(setup, "MEMBER", reauthenticate(setup, "MEMBER"))
    ledger_row(setup, status=ledger_status)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, previewed.confirmation_token, "MEMBER", typed=PERSON)

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_ROLE_LAST_OWNER_PROTECTED
    assert role_row(db_session).status == "rejected"
    assert write_calls(setup) == []


@pytest.mark.parametrize(
    ("ledger_status", "consumed_minutes_ago", "expected_role", "target_role"),
    [
        ("succeeded", 30, "OWNER", "MEMBER"),  # settled: the Directory listing is authoritative
        ("failed", 0.5, "OWNER", "MEMBER"),  # definitive failure: nothing was demoted
        ("succeeded", 0.5, "MEMBER", "OWNER"),  # promotion, not a demotion
    ],
)
def test_owner_demotion_ignores_settled_failed_or_non_demotion_ledger_rows(
    db_session: Session,
    ledger_status: str,
    consumed_minutes_ago: float,
    expected_role: str,
    target_role: str,
) -> None:
    owner = member_response(role="OWNER")
    write = FakeDirectoryClient(member_response(role="MEMBER"))
    setup = setup_service(
        db_session,
        [
            *resolution(owner, other_owner()),
            *resolution(owner, other_owner()),
            *resolution(owner, other_owner()),
            write,
        ],
    )
    previewed = preview(setup, "MEMBER", reauthenticate(setup, "MEMBER"))
    ledger_row(
        setup,
        status=ledger_status,
        consumed_minutes_ago=consumed_minutes_ago,
        expected_role=expected_role,
        target_role=target_role,
    )

    result = execute(setup, previewed.confirmation_token, "MEMBER", typed=PERSON)

    assert result.role == "MEMBER"
    assert len(write_calls(setup)) == 1


def test_non_owner_role_change_is_not_blocked_by_owner_demotion_ledger(
    db_session: Session,
) -> None:
    write = FakeDirectoryClient(member_response(role="MANAGER"))
    setup = setup_service(
        db_session,
        [
            *resolution(member_response(), other_owner()),
            *resolution(member_response(), other_owner()),
            write,
        ],
    )
    previewed = preview(setup, "MANAGER")
    ledger_row(setup, status="unknown")

    assert execute(setup, previewed.confirmation_token, "MANAGER").role == "MANAGER"
    assert len(write_calls(setup)) == 1


@pytest.mark.parametrize("operation", ["add", "remove"])
def test_role_execute_rejects_when_add_or_remove_started_after_preview(
    db_session: Session, operation: str
) -> None:
    setup = setup_service(
        db_session, [*resolution(member_response()), *resolution(member_response())]
    )
    previewed = preview(setup, "MANAGER")
    ledger_row(
        setup,
        operation=operation,
        member_google_id="user-1",
        member_email=PERSON,
        status="unknown",
    )

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, previewed.confirmation_token, "MANAGER")

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED
    assert role_row(db_session).status == "rejected"
    assert write_calls(setup) == []


def test_remove_execute_rejects_when_role_change_started_after_preview(
    db_session: Session,
) -> None:
    """A timed-out X -> OWNER change must stop a later remove that trusts a lagging list."""

    setup = setup_service(
        db_session, [*resolution(member_response()), *resolution(member_response())]
    )
    groups = setup.service.groups
    previewed = groups.preview_change(
        actor=setup.actor,
        organization_id=setup.organization_id,
        operation="remove",
        session_binding=SESSION,
        group_email="team@primary.example",
        member_email=PERSON,
    )
    ledger_row(
        setup,
        member_google_id="user-1",
        member_email=PERSON,
        status="unknown",
        expected_role="MEMBER",
        target_role="OWNER",
    )

    with pytest.raises(GoogleWorkspaceError) as raised:
        groups.execute_change(
            actor=setup.actor,
            organization_id=setup.organization_id,
            operation="remove",
            session_binding=SESSION,
            confirmation_token=previewed.confirmation_token,
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED
    remove_row = db_session.scalar(
        select(GoogleWorkspaceGroupMembershipConfirmation).where(
            GoogleWorkspaceGroupMembershipConfirmation.operation == "remove"
        )
    )
    assert remove_row is not None
    assert remove_row.status == "rejected"
    assert write_calls(setup) == []


def test_reconcile_authorizes_before_returning_reconciled_state(db_session: Session) -> None:
    write = FakeDirectoryClient(TimeoutError("private timeout"))
    setup = setup_service(
        db_session,
        [
            *resolution(member_response()),
            *resolution(member_response()),
            write,
            group_resolution_client(),
            members(member_response(role="MANAGER")),
        ],
    )
    previewed = preview(setup, "MANAGER")
    with pytest.raises(GroupMemberRoleAmbiguousError):
        execute(setup, previewed.confirmation_token, "MANAGER")
    reconcile_kwargs = {
        "actor": setup.actor,
        "organization_id": setup.organization_id,
        "confirmation_token": previewed.confirmation_token,
        "target_role": "MANAGER",
    }
    assert setup.service.reconcile(**reconcile_kwargs).status == "verified"
    assert only_confirmation(db_session).status == "reconciled"

    setup.service.settings.google_workspace_recovery_lockdown = True
    with pytest.raises(GoogleWorkspaceError) as locked:
        setup.service.reconcile(**reconcile_kwargs)
    assert locked.value.code == GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN

    setup.service.settings.google_workspace_recovery_lockdown = False
    with patch(
        "app.services.google_workspace_group_member_role.user_can_admin_customer",
        return_value=False,
    ):
        with pytest.raises(GoogleWorkspaceError) as denied:
            setup.service.reconcile(**reconcile_kwargs)
    assert denied.value.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED


def _unknown_role_change(db: Session) -> tuple[Setup, str]:
    write = FakeDirectoryClient(TimeoutError("private timeout"))
    setup = setup_service(
        db,
        [*resolution(member_response()), *resolution(member_response()), write],
    )
    previewed = preview(setup, "MANAGER")
    with pytest.raises(GroupMemberRoleAmbiguousError):
        execute(setup, previewed.confirmation_token, "MANAGER")
    assert only_confirmation(db).status == "unknown"
    return setup, previewed.confirmation_token


def _reconcile(setup: Setup, token: str):
    return setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization_id,
        confirmation_token=token,
        target_role="MANAGER",
    )


def test_reconcile_rejects_reconfigured_connector_and_recovers_once_restored(
    db_session: Session,
) -> None:
    setup, token = _unknown_role_change(db_session)
    setup.connector.connection_config_revision += 1
    db_session.commit()
    calls_before = len(setup.factory.calls)

    with pytest.raises(GroupMemberRoleReconciliationError) as raised:
        _reconcile(setup, token)

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_INVALID
    assert raised.value.attempts == 0
    assert len(setup.factory.calls) == calls_before
    assert only_confirmation(db_session).status == "unknown"

    # Restoring the bound revision makes the read-only observation available again; the
    # reconcile path carries no session binding, so a re-login can still resolve the outcome.
    setup.connector.connection_config_revision -= 1
    db_session.commit()
    setup.factory.clients = [group_resolution_client(), members(member_response(role="MANAGER"))]

    result = _reconcile(setup, token)

    assert result.status == "verified"
    assert len(write_calls(setup)) == 1
    assert only_confirmation(db_session).status == "reconciled"


def test_reconcile_rejects_replaced_connector_without_google_reads(db_session: Session) -> None:
    setup, token = _unknown_role_change(db_session)
    only_confirmation(db_session).connector_config_id = uuid4()
    db_session.commit()
    calls_before = len(setup.factory.calls)

    with pytest.raises(GroupMemberRoleReconciliationError) as raised:
        _reconcile(setup, token)

    assert raised.value.code == GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_INVALID
    assert len(setup.factory.calls) == calls_before
    assert only_confirmation(db_session).status == "unknown"
