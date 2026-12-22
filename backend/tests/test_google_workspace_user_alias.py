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
    GoogleWorkspaceUserUpdateConfirmation,
)
from app.services.google_workspace_user_alias import (
    ALIAS_LIMIT,
    GoogleWorkspaceUserAliasService,
    UserAliasAmbiguousError,
)
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService
from tests.group_alias_claims import group_alias_claim
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_user_update import FakeDomains, FakeLookup, FakeRoles


class FakeRequest:
    def __init__(self, client: "FakeClient") -> None:
        self.client = client

    def execute(self, **kwargs: Any) -> Any:
        self.client.calls[-1]["execute_kwargs"] = kwargs
        if isinstance(self.client.response, Exception):
            raise self.client.response
        return self.client.response


class FakeAliases:
    def __init__(self, client: "FakeClient") -> None:
        self.client = client

    def list(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "aliases.list", "kwargs": kwargs})
        return FakeRequest(self.client)

    def insert(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "aliases.insert", "kwargs": kwargs})
        return FakeRequest(self.client)

    def delete(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "aliases.delete", "kwargs": kwargs})
        return FakeRequest(self.client)


class FakeUsers:
    def __init__(self, client: "FakeClient") -> None:
        self.client = client

    def aliases(self) -> FakeAliases:
        return FakeAliases(self.client)

    def list(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "users.list", "kwargs": kwargs})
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
        self.issued: list[FakeClient] = []

    def for_directory_users(self, **kwargs: Any) -> FakeClient:
        self.calls.append(kwargs)
        if not self.clients:
            raise AssertionError("unexpected client construction")
        client = self.clients.pop(0)
        self.issued.append(client)
        return client


def alias_list(*aliases: str) -> dict[str, Any]:
    return {
        "aliases": [
            {
                "id": "user-1",
                "primaryEmail": "casey@example.test",
                "alias": alias,
                "etag": f"etag-{index}",
            }
            for index, alias in enumerate(aliases)
        ]
    }


@dataclass
class Setup:
    service: GoogleWorkspaceUserAliasService
    factory: FakeFactory
    lookup: FakeLookup
    roles: FakeRoles
    actor: Any
    organization: Any


def setup_service(db: Session, responses: list[Any], *, aliases: list[str] | None = None) -> Setup:
    connector, actor = create_connector(db)
    lookup = FakeLookup()
    lookup.target.aliases.extend(aliases or [])
    roles = FakeRoles(lookup)
    factory = FakeFactory(responses)
    update = GoogleWorkspaceUserUpdateService(
        db, factory, lookup, FakeDomains(), roles  # type: ignore[arg-type]
    )
    return Setup(
        GoogleWorkspaceUserAliasService(
            db, factory, update, FakeDomains()  # type: ignore[arg-type]
        ),
        factory,
        lookup,
        roles,
        actor,
        connector.organization,
    )


def test_alias_inventory_distinguishes_primary_editable_and_non_editable(
    db_session: Session,
) -> None:
    setup = setup_service(
        db_session,
        [alias_list("casey.alias@example.test")],
        aliases=["casey.alias@example.test"],
    )
    setup.lookup.target.non_editable_aliases.append("casey@domain-alias.test")
    result = setup.service.inventory(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
    )
    assert result.primary_email == "casey@example.test"
    assert result.editable_aliases == ["casey.alias@example.test"]
    assert result.non_editable_aliases == ["casey@domain-alias.test"]
    assert result.eligible_domains == ["example.test"]
    assert setup.factory.calls[0]["scopes"] == (DIRECTORY_USER_READONLY_SCOPE,)


def test_alias_inventory_rejects_mismatched_alias_owner(db_session: Session) -> None:
    response = alias_list("casey.alias@example.test")
    response["aliases"][0]["id"] = "other-user"
    setup = setup_service(
        db_session, [response], aliases=["casey.alias@example.test"]
    )
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.inventory(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH


def test_add_preview_binds_alias_without_persisting_token_or_private_payload(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [alias_list(), {"users": []}])
    result = setup.service.preview_add(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        alias="Casey.Alias@Example.Test",
    )
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    assert result.alias == "casey.alias@example.test"
    assert confirmation.operation == "user_alias_add"
    assert confirmation.destination_email_key == result.alias
    assert confirmation.token_digest != result.confirmation_token
    assert result.confirmation_token not in " ".join(
        str(value) for value in vars(confirmation).values()
    )


def test_add_alias_executes_exactly_once_without_retry_and_verifies_state(
    db_session: Session,
) -> None:
    setup = setup_service(
        db_session,
        [
            alias_list(),
            {"users": []},
            alias_list(),
            {"users": []},
            {
                "id": "user-1",
                "primaryEmail": "casey@example.test",
                "alias": "casey.alias@example.test",
            },
            alias_list("casey.alias@example.test"),
        ],
    )
    preview = setup.service.preview_add(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        alias="casey.alias@example.test",
    )
    result = setup.service.execute(
        actor=setup.actor,
        organization_id=setup.organization.id,
        operation="user_alias_add",
        confirmation_token=preview.confirmation_token,
        alias=preview.alias,
        typed_confirmation=preview.alias,
    )
    write_client = setup.factory.issued[4]
    assert result.outcome == "added"
    assert write_client.calls == [
        {
            "method": "aliases.insert",
            "kwargs": {
                "userKey": "user-1",
                "body": {"alias": "casey.alias@example.test"},
                "fields": "id,primaryEmail,alias,etag",
            },
            "execute_kwargs": {"num_retries": 0},
        }
    ]
    assert setup.factory.calls[4]["scopes"] == (DIRECTORY_USER_WRITE_SCOPE,)
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "succeeded"


def test_remove_alias_executes_exact_delete_and_does_not_promote_another_alias(
    db_session: Session,
) -> None:
    existing = ["casey.alias@example.test"]
    setup = setup_service(
        db_session,
        [alias_list(*existing), alias_list(*existing), {}, alias_list()],
        aliases=existing,
    )
    preview = setup.service.preview_remove(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        alias=existing[0],
    )
    result = setup.service.execute(
        actor=setup.actor,
        organization_id=setup.organization.id,
        operation="user_alias_remove",
        confirmation_token=preview.confirmation_token,
        alias=preview.alias,
        typed_confirmation=preview.alias,
    )
    assert result.outcome == "removed"
    assert setup.factory.issued[2].calls[0] == {
        "method": "aliases.delete",
        "kwargs": {"userKey": "user-1", "alias": existing[0]},
        "execute_kwargs": {"num_retries": 0},
    }


@pytest.mark.parametrize(
    ("target_aliases", "non_editable", "alias", "operation", "expected"),
    [
        ([], [], "casey@example.test", "remove", "google_user_alias_non_editable"),
        (
            [],
            ["casey@domain-alias.test"],
            "casey@domain-alias.test",
            "remove",
            "google_user_alias_non_editable",
        ),
        (
            ["casey.alias@example.test"],
            [],
            "casey.alias@example.test",
            "add",
            "google_user_alias_already_exists",
        ),
        ([], [], "casey.missing@example.test", "remove", "google_user_alias_not_found"),
    ],
)
def test_alias_preview_rejects_ineligible_current_state(
    db_session: Session,
    target_aliases: list[str],
    non_editable: list[str],
    alias: str,
    operation: str,
    expected: str,
) -> None:
    setup = setup_service(
        db_session, [alias_list(*target_aliases)], aliases=target_aliases
    )
    setup.lookup.target.non_editable_aliases.extend(non_editable)
    method = setup.service.preview_add if operation == "add" else setup.service.preview_remove
    with pytest.raises(GoogleWorkspaceError) as caught:
        method(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            alias=alias,
        )
    assert caught.value.code.value == expected


def test_add_rejects_unverified_or_domain_alias_domain(db_session: Session) -> None:
    setup = setup_service(db_session, [alias_list()])
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.preview_add(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            alias="casey@domain-alias.test",
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_DOMAIN_INVALID


def test_add_rejects_alias_quota_before_collision_reads(db_session: Session) -> None:
    aliases = [f"casey-{index}@example.test" for index in range(ALIAS_LIMIT)]
    setup = setup_service(db_session, [alias_list(*aliases)], aliases=aliases)
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.preview_add(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            alias="another@example.test",
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_QUOTA_EXCEEDED


def test_alias_execution_rejects_replay_and_wrong_typed_confirmation(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [alias_list(), {"users": []}])
    preview = setup.service.preview_add(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        alias="casey.alias@example.test",
    )
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.execute(
            actor=setup.actor,
            organization_id=setup.organization.id,
            operation="user_alias_add",
            confirmation_token=preview.confirmation_token,
            alias=preview.alias,
            typed_confirmation="wrong@example.test",
        )
    assert (
        caught.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_TYPED_CONFIRMATION_INVALID
    )


def test_ambiguous_add_is_not_retried_and_preserves_unknown_claim(
    db_session: Session,
) -> None:
    setup = setup_service(
        db_session,
        [
            alias_list(),
            {"users": []},
            alias_list(),
            {"users": []},
            GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT),
        ],
    )
    preview = setup.service.preview_add(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        alias="casey.alias@example.test",
    )
    with pytest.raises(UserAliasAmbiguousError):
        setup.service.execute(
            actor=setup.actor,
            organization_id=setup.organization.id,
            operation="user_alias_add",
            confirmation_token=preview.confirmation_token,
            alias=preview.alias,
            typed_confirmation=preview.alias,
        )
    assert setup.factory.issued[-1].calls[0]["execute_kwargs"] == {"num_retries": 0}
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "unknown"


def test_protected_admin_is_rejected_before_alias_client_construction(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [])
    setup.roles.has_assignment = True
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.preview_add(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            alias="casey.alias@example.test",
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED
    assert setup.factory.calls == []


def test_pending_user_creation_claim_blocks_alias_add_for_same_address(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [alias_list(), {"users": []}])
    connector = setup.organization.connector_configs[0]
    db_session.add(
        GoogleWorkspaceUserCreationConfirmation(
            organization_id=setup.organization.id,
            customer_id=setup.organization.customer_id,
            connector_config_id=connector.id,
            connector_config_revision=connector.connection_config_revision,
            actor_user_id=setup.actor.id,
            google_customer_id="C-google-1",
            target_primary_email="casey.alias@example.test",
            target_email_key="casey.alias@example.test",
            given_name="Alias",
            family_name="Conflict",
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
        setup.service.preview_add(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            alias="CASEY.ALIAS@example.test",
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_ADDRESS_CONFLICT


@pytest.mark.parametrize("claim_status", ["pending", "unknown"])
def test_group_alias_claim_blocks_user_alias_add_for_same_address(
    db_session: Session, claim_status: str
) -> None:
    setup = setup_service(db_session, [alias_list(), {"users": []}])
    connector = setup.organization.connector_configs[0]
    db_session.add(
        group_alias_claim(
            organization_id=setup.organization.id,
            customer_id=setup.organization.customer_id,
            connector=connector,
            actor_id=setup.actor.id,
            address="casey.alias@example.test",
            status=claim_status,
        )
    )
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.preview_add(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            alias="CASEY.ALIAS@example.test",
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_ADDRESS_CONFLICT


def test_pending_alias_claim_blocks_remove_profile_and_rename_for_same_user(
    db_session: Session,
) -> None:
    setup = setup_service(db_session, [alias_list(), {"users": []}])
    setup.service.preview_add(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        alias="casey.alias@example.test",
    )

    with pytest.raises(GoogleWorkspaceError) as remove_error:
        setup.service.preview_remove(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            alias="casey.alias@example.test",
        )
    assert remove_error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_USED
    # Each API request ends its transaction (releasing its claim locks) before the next one.
    db_session.rollback()

    with pytest.raises(GoogleWorkspaceError) as profile_error:
        setup.service.update_service.preview_profile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            changes={"department": "Security"},
        )
    assert profile_error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_USED

    with pytest.raises(GoogleWorkspaceError) as rename_error:
        setup.service.update_service.preview_rename(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            new_primary_email="casey.renamed@example.test",
        )
    assert rename_error.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_USED
    assert len(setup.factory.calls) == 2


@pytest.mark.parametrize("status", ["executing", "unknown"])
def test_unresolved_alias_claim_blocks_new_alias_preview(
    db_session: Session, status: str
) -> None:
    setup = setup_service(db_session, [alias_list(), {"users": []}])
    setup.service.preview_add(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        alias="casey.alias@example.test",
    )
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    confirmation.status = status
    confirmation.expires_at = datetime.now(UTC) - timedelta(days=1)
    db_session.commit()

    with pytest.raises(GoogleWorkspaceError) as caught:
        setup.service.preview_add(
            actor=setup.actor,
            organization_id=setup.organization.id,
            target_google_id="user-1",
            alias="casey.other@example.test",
        )
    assert caught.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_USED
    assert len(setup.factory.calls) == 2


def test_expired_successful_alias_removal_releases_target_and_address_claim(
    db_session: Session,
) -> None:
    alias = "casey.alias@example.test"
    setup = setup_service(
        db_session,
        [alias_list(alias), alias_list(), {"users": []}],
        aliases=[alias],
    )
    setup.service.preview_remove(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        alias=alias,
    )
    confirmation = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    confirmation.status = "succeeded"
    confirmation.expires_at = datetime.now(UTC) - timedelta(days=1)
    setup.lookup.target.aliases.clear()
    db_session.commit()

    preview = setup.service.preview_add(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        alias=alias,
    )
    db_session.refresh(confirmation)
    assert preview.operation == "user_alias_add"
    assert confirmation.operation == "user_alias_add"
    assert confirmation.status == "pending"


def _ambiguous_add(db_session: Session) -> tuple[Setup, Any]:
    setup = setup_service(
        db_session,
        [
            alias_list(),
            {"users": []},
            alias_list(),
            {"users": []},
            GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT),
        ],
    )
    preview = setup.service.preview_add(
        actor=setup.actor,
        organization_id=setup.organization.id,
        target_google_id="user-1",
        alias="casey.alias@example.test",
    )
    with pytest.raises(UserAliasAmbiguousError):
        setup.service.execute(
            actor=setup.actor,
            organization_id=setup.organization.id,
            operation="user_alias_add",
            confirmation_token=preview.confirmation_token,
            alias=preview.alias,
            typed_confirmation=preview.alias,
        )
    return setup, preview


def _set_row(db: Session, status: str, *, consumed_minutes_ago: int | None = None) -> None:
    row = db.query(GoogleWorkspaceUserUpdateConfirmation).one()
    row.status = status
    if consumed_minutes_ago is not None:
        row.consumed_at = datetime.now(UTC) - timedelta(minutes=consumed_minutes_ago)
    db.commit()


def _reconcile(setup: Setup, preview: Any) -> Any:
    return setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=preview.confirmation_token,
        alias=preview.alias,
        poll_delays=(0.0,),
        sleeper=lambda _: None,
    )


@pytest.mark.parametrize(
    ("status", "consumed_minutes_ago"), [("unknown", None), ("executing", 11)]
)
def test_alias_reconcile_concludes_unknown_or_lease_expired_executing(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    consumed_minutes_ago: int | None,
) -> None:
    setup, preview = _ambiguous_add(db_session)
    _set_row(db_session, status, consumed_minutes_ago=consumed_minutes_ago)
    monkeypatch.setattr(
        setup.service, "_read_editable_aliases", lambda *a, **k: ["casey.alias@example.test"]
    )

    result = _reconcile(setup, preview)

    assert result.status == "observed_unattributed"
    db_session.expire_all()
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "reconciled"


def test_alias_reconcile_refuses_executing_row_inside_the_lease_before_any_read(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup, preview = _ambiguous_add(db_session)
    _set_row(db_session, "executing", consumed_minutes_ago=1)

    def forbidden(*args: Any, **kwargs: Any) -> list[str]:
        raise AssertionError("no Google read for a live request")

    monkeypatch.setattr(setup.service, "_read_editable_aliases", forbidden)

    with pytest.raises(GoogleWorkspaceError) as caught:
        _reconcile(setup, preview)

    assert (
        caught.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_RECONCILIATION_NOT_AVAILABLE
    )
    db_session.expire_all()
    assert db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().status == "executing"


@pytest.mark.parametrize("concurrent", ["concluded", "reissued"])
def test_alias_reconcile_never_reports_a_conclusion_it_did_not_write(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, concurrent: str
) -> None:
    setup, preview = _ambiguous_add(db_session)
    row_id = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one().id

    def observe_then_lose_the_race(*args: Any, **kwargs: Any) -> list[str]:
        # Between the read-only observation and the conclusion, another resolver closed the
        # row or a new preview re-issued it for a later attempt.
        row = db_session.get(GoogleWorkspaceUserUpdateConfirmation, row_id)
        assert row is not None
        if concurrent == "concluded":
            row.status = "failed"
        else:
            row.status = "pending"
            row.token_digest = "d" * 64
        db_session.commit()
        return ["casey.alias@example.test"]

    monkeypatch.setattr(setup.service, "_read_editable_aliases", observe_then_lose_the_race)

    with pytest.raises(GoogleWorkspaceError) as caught:
        _reconcile(setup, preview)

    assert (
        caught.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_RECONCILIATION_NOT_AVAILABLE
    )
    db_session.expire_all()
    row = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    assert row.status == ("failed" if concurrent == "concluded" else "pending")


def test_late_outcome_of_an_earlier_alias_attempt_never_closes_the_reissued_row(
    db_session: Session,
) -> None:
    from app.services.google_workspace_mutation_safety import (
        confirmation_token_digest,
        finish_confirmation_execution,
        set_confirmation_status,
    )

    setup, first = _ambiguous_add(db_session)
    first_digest = confirmation_token_digest(first.confirmation_token)
    row = db_session.query(GoogleWorkspaceUserUpdateConfirmation).one()
    row_id = row.id
    # Attempt 2 re-issued and consumed the same per-target row.
    row.status = "executing"
    row.token_digest = "e" * 64
    row.consumed_at = datetime.now(UTC)
    db_session.commit()

    assert not finish_confirmation_execution(
        db_session,
        GoogleWorkspaceUserUpdateConfirmation,
        row_id,
        "failed",
        token_digest=first_digest,
    )
    assert not set_confirmation_status(
        db_session,
        GoogleWorkspaceUserUpdateConfirmation,
        row_id,
        "rejected",
        token_digest=first_digest,
    )
    db_session.expire_all()
    current = db_session.get(GoogleWorkspaceUserUpdateConfirmation, row_id)
    assert current is not None
    assert (current.status, current.token_digest) == ("executing", "e" * 64)
