from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.db.base import Base
from app.models import GoogleWorkspaceUserUpdateConfirmation, User
from app.services.google_workspace_user_undelete import GoogleWorkspaceUserUndeleteService
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService
from tests.test_google_workspace_user_creation_postgres import _create_connector
from tests.test_google_workspace_user_undelete import (
    OU_ID,
    TARGET_EMAIL,
    TARGET_ID,
    FakeDeletedUsers,
    FakeLookup,
    FakeOrgUnits,
    FakeRoles,
    GroupAwareFactory,
)

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")
LOCAL_PASSWORD = "UserCreationPostgresPassword123!"


def undelete_service(db: Session, responses: list[Any]) -> tuple[Any, GroupAwareFactory]:
    lookup = FakeLookup()
    factory = GroupAwareFactory(responses)
    updates = GoogleWorkspaceUserUpdateService(
        db,
        factory,
        lookup,
        SimpleNamespace(),
        FakeRoles(lookup),  # type: ignore[arg-type]
    )
    service = GoogleWorkspaceUserUndeleteService(
        db,
        updates,
        FakeDeletedUsers(),  # type: ignore[arg-type]
        FakeOrgUnits(),  # type: ignore[arg-type]
        SimpleNamespace(
            google_workspace_recovery_lockdown=False,
            workspace_tenant_removal_reauthentication_minutes=5,
        ),  # type: ignore[arg-type]
    )
    return service, factory


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_concurrent_restore_execution_consumes_once_and_writes_once() -> None:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    try:
        with session_local() as db:
            connector, actor = _create_connector(db)
            connector.admin_subject_email = "admin@example.com"
            organization_id = connector.organization_id
            actor_id = actor.id
            service, _ = undelete_service(db, [])
            token = service.reauthenticate(
                actor=actor,
                organization_id=organization_id,
                target_google_id=TARGET_ID,
                primary_email=TARGET_EMAIL,
                password=LOCAL_PASSWORD,
                session_binding="session-binding",
            ).reauthentication_token
            preview = service.preview(
                actor=actor,
                organization_id=organization_id,
                target_google_id=TARGET_ID,
                primary_email=TARGET_EMAIL,
                org_unit_id=OU_ID,
                reason="deleted_in_error",
                restore_limits_acknowledged=True,
                reauthentication_token=token,
                session_binding="session-binding",
            )
            confirmation_id = db.query(GoogleWorkspaceUserUpdateConfirmation).one().id

        barrier = threading.Barrier(2)
        factories: list[GroupAwareFactory] = []
        lock = threading.Lock()

        def execute() -> str:
            with session_local() as db:
                actor = db.get(User, actor_id)
                assert actor is not None
                service, factory = undelete_service(db, [""])
                with lock:
                    factories.append(factory)
                barrier.wait(timeout=10)
                try:
                    result = service.execute(
                        actor=actor,
                        organization_id=organization_id,
                        confirmation_token=preview.confirmation_token,
                        typed_confirmation=preview.typed_confirmation,
                        reason="deleted_in_error",
                        org_unit_id=OU_ID,
                        restore_limits_acknowledged=True,
                        session_binding="session-binding",
                    )
                except GoogleWorkspaceError as error:
                    return error.code.value
                return result.outcome

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: execute(), range(2)))

        assert sorted(results) == ["google_user_undelete_confirmation_used", "restore_accepted"]
        assert sum(len(factory.write_calls()) for factory in factories) == 1
        with session_local() as db:
            confirmation = db.get(GoogleWorkspaceUserUpdateConfirmation, confirmation_id)
            assert confirmation is not None
            assert confirmation.status == "succeeded"
            assert confirmation.operation == "user_undelete"
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
