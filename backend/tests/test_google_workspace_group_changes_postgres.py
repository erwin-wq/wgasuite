"""DIR-002.2 group-change confirmations on PostgreSQL: constraints and single consumption."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.db.base import Base
from app.models import (
    GoogleWorkspaceGroupChangeConfirmation,
    User,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_group_changes import GoogleWorkspaceGroupChangeService
from app.services.google_workspace_groups import GoogleWorkspaceGroupsService
from tests.test_google_workspace_group_alias import CUSTOMER, FakeFactory, FakeLookup
from tests.test_google_workspace_group_changes import (
    EXISTING_ID,
    FakeDomains,
    existing_group,
    read_existing,
    update_values,
)
from tests.test_google_workspace_user_creation_postgres import _create_connector

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
SESSION = "session-binding"


@pytest.fixture
def pg() -> Iterator[sessionmaker[Session]]:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _service(db: Session, responses: list[Any]) -> tuple[Any, FakeFactory]:
    factory = FakeFactory(responses)
    lookup = FakeLookup()
    lookup.users["admin@example.invalid"] = lookup.users["admin@example.com"]
    service = GoogleWorkspaceGroupChangeService(
        db,
        factory,  # type: ignore[arg-type]
        GoogleWorkspaceGroupsService(db, factory, lookup),  # type: ignore[arg-type]
        lookup,  # type: ignore[arg-type]
        FakeDomains(),  # type: ignore[arg-type]
        SimpleNamespace(
            google_workspace_recovery_lockdown=False,
            workspace_tenant_removal_reauthentication_minutes=5,
        ),  # type: ignore[arg-type]
    )
    return service, factory


def _connector(db: Session) -> tuple[Any, User]:
    connector, actor = _create_connector(db)
    connector.google_customer_id = CUSTOMER
    db.commit()
    return connector, actor


def _base_row(db: Session) -> tuple[dict[str, Any], Any]:
    connector, actor = _connector(db)
    grant = WorkspaceTenantReauthenticationGrant(
        actor_user_id=actor.id,
        purpose="google_workspace_group_create:synthetic",
        token_digest=uuid4().hex + uuid4().hex,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        created_at=datetime.now(UTC),
    )
    db.add(grant)
    db.commit()
    values: dict[str, Any] = {
        "organization_id": connector.organization_id,
        "customer_id": connector.organization.customer_id,
        "connector_config_id": connector.id,
        "connector_config_revision": 1,
        "actor_user_id": actor.id,
        "session_binding_digest": "s" * 64,
        "reauthentication_grant_id": grant.id,
        "google_customer_id": CUSTOMER,
        "operation": "group_create",
        "target_key": "email:new@example.invalid",
        "group_google_id": None,
        "group_email_key": "new@example.invalid",
        "requested_changes_digest": "0" * 64,
        "target_state_digest": "1" * 64,
        "previous_state_digest": None,
        "state_fingerprint": "2" * 64,
        "status": "pending",
        "expires_at": datetime.now(UTC) + timedelta(minutes=5),
    }
    return values, grant


@pytest.mark.parametrize(
    "mutate",
    [
        lambda values: values.update(operation="group_rename", group_google_id="g-1"),
        lambda values: values.update(status="done"),
        # Creation always carries a reauthentication grant; update never does.
        lambda values: values.update(reauthentication_grant_id=None),
        lambda values: values.update(operation="group_update", group_google_id="g-1"),
        # An update always names the immutable group.
        lambda values: values.update(operation="group_update", reauthentication_grant_id=None),
        # DIR-002.3: a deletion always carries a grant and names the immutable group.
        lambda values: values.update(
            operation="group_delete", group_google_id="g-1", reauthentication_grant_id=None
        ),
        lambda values: values.update(operation="group_delete"),
    ],
    ids=[
        "operation",
        "status",
        "create-without-grant",
        "update-with-grant",
        "update-without-group",
        "delete-without-grant",
        "delete-without-group",
    ],
)
def test_postgres_check_constraints_reject_invalid_rows(
    pg: sessionmaker[Session], mutate: Callable[[dict[str, Any]], None]
) -> None:
    with pg() as db:
        values, _ = _base_row(db)
        mutate(values)
        db.add(GoogleWorkspaceGroupChangeConfirmation(token_digest=uuid4().hex * 2, **values))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_postgres_valid_rows_and_one_row_per_target(pg: sessionmaker[Session]) -> None:
    with pg() as db:
        values, _ = _base_row(db)
        db.add(GoogleWorkspaceGroupChangeConfirmation(token_digest="a" * 64, **values))
        db.commit()
        update_row = {
            **values,
            "operation": "group_update",
            "target_key": "group:g-1",
            "group_google_id": "g-1",
            "reauthentication_grant_id": None,
            "previous_state_digest": "3" * 64,
        }
        db.add(GoogleWorkspaceGroupChangeConfirmation(token_digest="b" * 64, **update_row))
        db.commit()
        delete_row = {
            **values,
            "operation": "group_delete",
            "target_key": "group:g-2",
            "group_google_id": "g-2",
            "group_email_key": "old@example.invalid",
        }
        db.add(GoogleWorkspaceGroupChangeConfirmation(token_digest="d" * 64, **delete_row))
        db.commit()
        db.add(GoogleWorkspaceGroupChangeConfirmation(token_digest="c" * 64, **values))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_postgres_concurrent_update_execution_consumes_once_and_writes_once(
    pg: sessionmaker[Session],
) -> None:
    with pg() as db:
        connector, actor = _connector(db)
        organization_id = connector.organization_id
        actor_id = actor.id
        service, _ = _service(db, read_existing())
        preview = service.preview_update(
            actor=actor,
            organization_id=organization_id,
            session_binding=SESSION,
            **update_values(),
        )

    barrier = threading.Barrier(2)
    factories: list[FakeFactory] = []
    lock = threading.Lock()

    def execute() -> str:
        with pg() as db:
            actor = db.get(User, actor_id)
            assert actor is not None
            service, factory = _service(
                db, [*read_existing(), existing_group(name="Team renamed", etag='"e2"')]
            )
            with lock:
                factories.append(factory)
            barrier.wait(timeout=10)
            try:
                result = service.execute_update(
                    actor=actor,
                    organization_id=organization_id,
                    confirmation_token=preview.confirmation_token,
                    session_binding=SESSION,
                    **update_values(),
                )
            except GoogleWorkspaceError as error:
                return error.code.value
            return result.outcome

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: execute(), range(2)))

    assert sorted(results) == ["group_change_confirmation_used", "updated"]
    assert (
        sum(
            1 for factory in factories for call in factory.calls if call["method"] == "groups.patch"
        )
        == 1
    )
    with pg() as db:
        row = db.query(GoogleWorkspaceGroupChangeConfirmation).one()
        assert row.status == "succeeded"
        assert row.group_google_id == EXISTING_ID


def test_postgres_concurrent_delete_execution_consumes_once_and_deletes_once(
    pg: sessionmaker[Session],
) -> None:
    from tests.test_google_workspace_group_delete import (
        GROUP_ID,
        DeleteFakeFactory,
        FakeRoles,
        evidence_script,
    )

    settings = SimpleNamespace(
        google_workspace_recovery_lockdown=False,
        workspace_tenant_removal_reauthentication_minutes=5,
    )

    def delete_service(db: Session, responses: list[Any]) -> tuple[Any, DeleteFakeFactory]:
        from app.services.google_workspace_group_delete import GoogleWorkspaceGroupDeleteService

        factory = DeleteFakeFactory(responses)
        lookup = FakeLookup()
        lookup.users["admin@example.invalid"] = lookup.users["admin@example.com"]
        service = GoogleWorkspaceGroupDeleteService(
            db,
            factory,  # type: ignore[arg-type]
            GoogleWorkspaceGroupsService(db, factory, lookup),  # type: ignore[arg-type]
            lookup,  # type: ignore[arg-type]
            FakeDomains(),  # type: ignore[arg-type]
            settings,  # type: ignore[arg-type]
            FakeRoles(),
        )
        return service, factory

    with pg() as db:
        connector, actor = _connector(db)
        organization_id = connector.organization_id
        actor_id = actor.id
        service, _ = delete_service(db, evidence_script())
        token = service.reauthenticate_delete(
            actor=actor,
            organization_id=organization_id,
            group_google_id=GROUP_ID,
            password="UserCreationPostgresPassword123!",
            session_binding=SESSION,
        ).reauthentication_token
        preview = service.preview_delete(
            actor=actor,
            organization_id=organization_id,
            group_google_id=GROUP_ID,
            reauthentication_token=token,
            session_binding=SESSION,
        )

    barrier = threading.Barrier(2)
    factories: list[Any] = []
    lock = threading.Lock()

    def execute() -> str:
        with pg() as db:
            actor = db.get(User, actor_id)
            assert actor is not None
            service, factory = delete_service(db, [*evidence_script(), ""])
            with lock:
                factories.append(factory)
            barrier.wait(timeout=10)
            try:
                result = service.execute_delete(
                    actor=actor,
                    organization_id=organization_id,
                    group_google_id=GROUP_ID,
                    confirmation_token=preview.confirmation_token,
                    typed_confirmation=preview.typed_confirmation,
                    session_binding=SESSION,
                )
            except GoogleWorkspaceError as error:
                return error.code.value
            return result.outcome

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: execute(), range(2)))

    assert sorted(results) == ["deleted", "group_change_confirmation_used"]
    assert (
        sum(
            1
            for factory in factories
            for call in factory.calls
            if call["method"] == "groups.delete"
        )
        == 1
    )
    with pg() as db:
        row = db.query(GoogleWorkspaceGroupChangeConfirmation).one()
        assert row.status == "succeeded"
        assert row.operation == "group_delete"
