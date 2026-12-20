from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from app.connectors.google_workspace_credentials import (
    DIRECTORY_USER_READONLY_SCOPE,
    DIRECTORY_USER_WRITE_SCOPE,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import (
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserOrgUnitConfirmation,
    GoogleWorkspaceUserStatusConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
)
from app.services.google_workspace_admin_roles import WorkspaceUserRoleAssignmentInventory
from app.services.google_workspace_domains import WorkspaceDomain, WorkspaceDomainInventory
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService
from tests.group_alias_claims import group_alias_claim
from tests.test_customer_data_scoping import add_user
from tests.test_google_workspace_connection import create_connector


def identity(email: str, user_id: str, *, admin: bool = False) -> GoogleWorkspaceUserLookupResult:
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
        matched_by="primary_email",
        is_super_admin=admin,
        is_delegated_admin=False,
        is_guest_user=False,
    )


class FakeLookup:
    def __init__(self) -> None:
        self.admin = identity("admin@example.com", "admin-1", admin=True)
        self.target = identity("casey@example.test", "user-1")
        self.manager = identity("manager@example.test", "manager-1")
        self.conflict = False

    def lookup_by_id(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        assert kwargs["user_id"] == self.target.id
        return self.target

    def lookup(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        email = kwargs["email"].casefold()
        if email == self.admin.primary_email:
            return self.admin
        if email == self.manager.primary_email:
            return self.manager
        if self.conflict or email == self.target.primary_email:
            return self.target
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND)


class FakeDomains:
    def list_inventory(self, **kwargs: Any) -> WorkspaceDomainInventory:
        return WorkspaceDomainInventory(
            domains=(WorkspaceDomain("example.test", "primary", True, None),),
            aliases=(),
        )


class FakeRoles:
    def __init__(self, lookup: FakeLookup) -> None:
        self.lookup = lookup
        self.has_assignment = False

    def list_user_assignments(self, **kwargs: Any) -> WorkspaceUserRoleAssignmentInventory:
        assignments: tuple[Any, ...] = (object(),) if self.has_assignment else ()
        return WorkspaceUserRoleAssignmentInventory(self.lookup.target, assignments)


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

    def get(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "get", "kwargs": kwargs})
        return FakeRequest(self.client)

    def update(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "update", "kwargs": kwargs})
        return FakeRequest(self.client)

    def list(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "list", "kwargs": kwargs})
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
    def __init__(self, clients: list[FakeClient]) -> None:
        self.clients = clients
        self.issued: list[FakeClient] = []
        self.calls: list[dict[str, Any]] = []

    def for_directory_users(self, **kwargs: Any) -> FakeClient:
        self.calls.append(kwargs)
        if not self.clients:
            raise AssertionError("unexpected client construction")
        client = self.clients.pop(0)
        self.issued.append(client)
        return client

    def assert_verified_customer_id(self, **kwargs: Any) -> None:
        assert kwargs["observed_customer_id"] == "C-google-1"


def raw_user(*, email: str = "casey@example.test") -> dict[str, Any]:
    return {
        "id": "user-1",
        "customerId": "C-google-1",
        "primaryEmail": email,
        "name": {"givenName": "Casey", "familyName": "Example", "displayName": "C. Example"},
        "aliases": [],
        "nonEditableAliases": [],
        "suspended": False,
        "archived": False,
        "isAdmin": False,
        "isDelegatedAdmin": False,
        "isGuestUser": False,
        "organizations": [
            {"primary": True, "name": "Example Co", "title": "Engineer", "costCenter": "hidden"},
            {"name": "Unrelated volunteer record", "customType": "private"},
        ],
        "relations": [
            {"type": "manager", "value": "old-manager@example.test"},
            {"type": "assistant", "value": "private-person@example.invalid"},
        ],
        "phones": [
            {"type": "work", "value": "+31 20 100 2000", "primary": True},
            {"type": "home", "value": "fictional-private-phone-marker"},
        ],
        "emails": [
            {"type": "work", "address": "casey@example.test", "primary": True},
            {"type": "work", "address": "casey.work@example.test", "customType": "desk"},
            {"type": "home", "address": "fictional-private-email-marker@example.invalid"},
        ],
    }


@dataclass
class Setup:
    service: GoogleWorkspaceUserUpdateService
    factory: FakeFactory
    lookup: FakeLookup
    roles: FakeRoles
    actor: Any
    organization: Any


def setup_service(db: Session, responses: list[Any]) -> Setup:
    connector, actor = create_connector(db)
    lookup = FakeLookup()
    roles = FakeRoles(lookup)
    factory = FakeFactory([FakeClient(value) for value in responses])
    return Setup(
        GoogleWorkspaceUserUpdateService(
            db,
            factory,
            lookup,
            FakeDomains(),
            roles,  # type: ignore[arg-type]
        ),
        factory,
        lookup,
        roles,
        actor,
        connector.organization,
    )


def test_profile_merge_preserves_hidden_and_unrelated_arrays(db_session: Session) -> None:
    setup = setup_service(db_session, [raw_user()])
    preview = setup.service.preview_profile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        changes={
            "job_title": "Senior Engineer",
            "manager_email": "manager@example.test",
            "work_phones": ["+31 20 999 0000"],
            "work_emails": [],
        },
    )
    assert {change.field for change in preview.changes} == {
        "job_title",
        "manager_email",
        "work_phones",
        "work_emails",
    }
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    persisted = " ".join(str(value) for value in vars(confirmation).values())
    assert "fictional-private" not in persisted
    assert preview.confirmation_token not in persisted


def test_profile_execution_sends_complete_merged_arrays_once_without_retry(
    db_session: Session,
) -> None:
    before = raw_user()
    after = raw_user()
    after["organizations"][0]["title"] = "Senior Engineer"
    after["phones"][0]["value"] = "+31 20 999 0000"
    setup = setup_service(db_session, [before, before, after])
    changes = {"job_title": "Senior Engineer", "work_phones": ["+31 20 999 0000"]}
    preview = setup.service.preview_profile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        changes=changes,
    )
    result = setup.service.execute_profile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        changes=changes,
    )
    assert result.outcome == "updated"
    write_factory_call = setup.factory.calls[-1]
    assert write_factory_call["scopes"] == (DIRECTORY_USER_WRITE_SCOPE,)
    write_call = setup.factory.issued[-1].calls[0]
    assert write_call["method"] == "update"
    assert write_call["kwargs"]["userKey"] == "user-1"
    assert write_call["kwargs"]["body"]["organizations"][0]["costCenter"] == "hidden"
    assert write_call["kwargs"]["body"]["phones"][1]["value"] == ("fictional-private-phone-marker")
    assert write_call["execute_kwargs"] == {"num_retries": 0}
    assert setup.factory.clients == []


def test_profile_payload_preserves_personal_values_and_metadata(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    payload, _ = setup.service._build_profile_payload(
        raw_user(),
        {"work_phones": ["new-work"], "work_emails": []},
        setup.actor,
        setup.organization.id,
    )
    assert {"type": "home", "value": "fictional-private-phone-marker"} in payload["phones"]
    assert payload["phones"][0]["primary"] is True
    assert any(value.get("type") == "home" for value in payload["emails"])
    assert any(value.get("primary") is True for value in payload["emails"])


def test_ambiguous_organization_selection_is_blocked(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    raw = raw_user()
    raw["organizations"] = [{"name": "One"}, {"name": "Two"}]
    with pytest.raises(GoogleWorkspaceError) as error:
        setup.service._build_profile_payload(
            raw, {"department": "Engineering"}, setup.actor, setup.organization.id
        )
    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_AMBIGUOUS_PROFILE


def test_protected_role_assignment_fails_before_raw_profile_client(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [])
    setup.roles.has_assignment = True
    with pytest.raises(GoogleWorkspaceError) as error:
        setup.service.preview_profile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            changes={"department": "Engineering"},
        )
    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED
    assert setup.factory.calls == []


def test_stale_profile_state_rejects_before_write(db_session: Session) -> None:
    changed = raw_user()
    changed["phones"][1]["value"] = "external-private-change"
    setup = setup_service(db_session, [raw_user(), changed])
    preview = setup.service.preview_profile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        changes={"department": "Engineering"},
    )
    with pytest.raises(GoogleWorkspaceError) as error:
        setup.service.execute_profile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=preview.confirmation_token,
            changes={"department": "Engineering"},
        )
    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_STATE_CHANGED
    assert all(call["scopes"] == (DIRECTORY_USER_READONLY_SCOPE,) for call in setup.factory.calls)


def test_rename_uses_immutable_id_and_observes_old_alias(db_session: Session) -> None:
    before = raw_user()
    no_deleted = {"users": []}
    after = raw_user(email="renamed@example.test")
    after["aliases"] = ["casey@example.test"]
    setup = setup_service(db_session, [no_deleted, before, no_deleted, before, after])
    preview = setup.service.preview_rename(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        new_primary_email="renamed@example.test",
    )
    result = setup.service.execute_rename(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        new_primary_email="renamed@example.test",
        typed_confirmation="renamed@example.test",
    )
    assert result.target_google_id == "user-1"
    assert result.old_address_alias_observed is True
    write_call = setup.factory.issued[-1].calls[0]
    assert write_call["kwargs"]["userKey"] == "user-1"
    assert write_call["kwargs"]["body"] == {"primaryEmail": "renamed@example.test"}
    assert write_call["execute_kwargs"] == {"num_retries": 0}


def test_rename_requires_exact_typed_confirmation(db_session: Session) -> None:
    setup = setup_service(db_session, [raw_user()])
    with pytest.raises(GoogleWorkspaceError) as error:
        setup.service.execute_rename(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token="x" * 43,
            new_primary_email="renamed@example.test",
            typed_confirmation="wrong@example.test",
        )
    assert (
        error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_RENAME_TYPED_CONFIRMATION_INVALID
    )
    assert setup.factory.calls == []


def test_unrelated_customer_cannot_construct_google_client(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    outsider = add_user(db_session, "outsider@example.test", role="customer_admin")
    with pytest.raises(GoogleWorkspaceError) as error:
        setup.service.preview_profile(
            actor=outsider,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            changes={"department": "Engineering"},
        )
    assert error.value.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED
    assert setup.factory.calls == []


def test_unknown_profile_fields_are_rejected_by_schema(client: Any, db_session: Session) -> None:
    connector, actor = create_connector(db_session)
    from tests.test_customer_data_scoping import login_headers

    response = client.post(
        f"/api/v1/organizations/{connector.organization_id}/google-workspace/users/profile/preview",
        headers=login_headers(client, actor.email),
        json={"target_google_id": "user-1", "changes": {"isAdmin": True}},
    )
    assert response.status_code == 422


def _status_confirmation(setup: Setup, *, status: str, expires_at: datetime) -> Any:
    return GoogleWorkspaceUserStatusConfirmation(
        organization_id=setup.organization.id,
        customer_id=setup.organization.customer_id,
        connector_config_id=setup.organization.connector_configs[0].id,
        google_customer_id="C-google-1",
        actor_user_id=setup.actor.id,
        operation="suspend",
        target_google_id="user-1",
        target_primary_email="casey@example.test",
        expected_suspended=False,
        requested_suspended=True,
        expected_suspension_reason=None,
        token_digest="a" * 64,
        status=status,
        expires_at=expires_at,
    )


def test_unknown_status_mutation_blocks_profile_preview(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    db_session.add(
        _status_confirmation(
            setup,
            status="unknown",
            expires_at=datetime.now(UTC) - timedelta(days=1),
        )
    )
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as error:
        setup.service.preview_profile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            changes={"department": "Engineering"},
        )

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_USED
    assert setup.factory.calls == []


def test_expired_successful_status_mutation_does_not_permanently_block_profile(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [raw_user()])
    db_session.add(
        _status_confirmation(
            setup,
            status="succeeded",
            expires_at=datetime.now(UTC) - timedelta(days=1),
        )
    )
    db_session.commit()

    preview = setup.service.preview_profile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        changes={"department": "Engineering"},
    )

    assert preview.target_google_id == "user-1"


@pytest.mark.parametrize("claim_status", ["pending", "unknown"])
def test_group_alias_claim_blocks_rename_to_same_normalized_address(
    db_session: Session, claim_status: str
) -> None:
    setup = setup_service(db_session, [{"users": []}, raw_user()])
    connector = setup.organization.connector_configs[0]
    db_session.add(
        group_alias_claim(
            organization_id=setup.organization.id,
            customer_id=setup.organization.customer_id,
            connector=connector,
            actor_id=setup.actor.id,
            address="renamed@example.test",
            status=claim_status,
        )
    )
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as error:
        setup.service.preview_rename(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            new_primary_email="RENAMED@example.test",
        )

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_RENAME_ADDRESS_CONFLICT


def test_pending_creation_claim_blocks_rename_to_same_normalized_address(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [{"users": []}, raw_user()])
    connector = setup.organization.connector_configs[0]
    db_session.add(
        GoogleWorkspaceUserCreationConfirmation(
            organization_id=setup.organization.id,
            customer_id=setup.organization.customer_id,
            connector_config_id=connector.id,
            connector_config_revision=connector.connection_config_revision,
            actor_user_id=setup.actor.id,
            google_customer_id="C-google-1",
            target_primary_email="renamed@example.test",
            target_email_key="renamed@example.test",
            given_name="Rename",
            family_name="Conflict",
            domain_name="example.test",
            org_unit_id="id:root",
            org_unit_path="/",
            change_password_at_next_login=True,
            token_digest="b" * 64,
            status="pending",
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as error:
        setup.service.preview_rename(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            new_primary_email="RENAMED@example.test",
        )

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_RENAME_ADDRESS_CONFLICT


def test_pending_orgunit_move_blocks_profile_preview(db_session: Session) -> None:
    setup = setup_service(db_session, [])
    connector = setup.organization.connector_configs[0]
    db_session.add(
        GoogleWorkspaceUserOrgUnitConfirmation(
            organization_id=setup.organization.id,
            customer_id=setup.organization.customer_id,
            connector_config_id=connector.id,
            actor_user_id=setup.actor.id,
            google_customer_id="C-google-1",
            target_google_id="user-1",
            target_primary_email="casey@example.test",
            expected_source_path="/",
            destination_org_unit_id="id:engineering",
            destination_path="/Engineering",
            token_digest="d" * 64,
            status="pending",
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as error:
        setup.service.preview_profile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            changes={"department": "Engineering"},
        )

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_USED
    assert setup.factory.calls == []


def test_pending_profile_preview_blocks_rename_for_same_user(db_session: Session) -> None:
    setup = setup_service(db_session, [raw_user()])
    setup.service.preview_profile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        changes={"department": "Engineering"},
    )

    with pytest.raises(GoogleWorkspaceError) as error:
        setup.service.preview_rename(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            new_primary_email="renamed@example.test",
        )

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_USED
    assert len(setup.factory.calls) == 1
