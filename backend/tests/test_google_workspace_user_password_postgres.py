from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.db.base import Base
from app.models import GoogleWorkspaceUserUpdateConfirmation, User
from app.services.google_workspace_user_password import GoogleWorkspaceUserPasswordService
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService
from tests.test_google_workspace_user_creation_postgres import _create_connector
from tests.test_google_workspace_user_password import FakeFactory, FakeLookup, FakeRoles

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")
LOCAL_PASSWORD = "UserCreationPostgresPassword123!"


def password_service(db, responses):
    lookup = FakeLookup()
    roles = FakeRoles(lookup)
    factory = FakeFactory(responses)
    update = GoogleWorkspaceUserUpdateService(
        db,
        factory,
        lookup,
        SimpleNamespace(),
        roles,  # type: ignore[arg-type]
    )
    service = GoogleWorkspaceUserPasswordService(
        db,
        update,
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
def test_postgres_concurrent_password_execution_consumes_once_and_writes_once() -> None:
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
            service, _ = password_service(db, [])
            reauthentication = service.reauthenticate(
                actor=actor,
                organization_id=organization_id,
                target_google_id="user-1",
                operation="password_reset",
                password=LOCAL_PASSWORD,
                session_binding="session-binding",
            )
            preview = service.preview(
                actor=actor,
                organization_id=organization_id,
                target_google_id="user-1",
                operation="password_reset",
                reason="account_recovery",
                change_password_at_next_login=True,
                reauthentication_token=reauthentication.reauthentication_token,
                session_binding="session-binding",
            )
            confirmation_id = db.query(GoogleWorkspaceUserUpdateConfirmation).one().id

        barrier = threading.Barrier(2)
        factories: list[FakeFactory] = []
        factories_lock = threading.Lock()

        def execute() -> str:
            with session_local() as db:
                actor = db.get(User, actor_id)
                assert actor is not None
                service, factory = password_service(
                    db,
                    [
                        {
                            "id": "user-1",
                            "customerId": "C-google-1",
                            "changePasswordAtNextLogin": True,
                        }
                    ],
                )
                with factories_lock:
                    factories.append(factory)
                barrier.wait(timeout=10)
                try:
                    result = service.execute_reset(
                        actor=actor,
                        organization_id=organization_id,
                        confirmation_token=preview.confirmation_token,
                        typed_confirmation=preview.typed_confirmation,
                        reason="account_recovery",
                        change_password_at_next_login=True,
                        new_password="Fictional-Concurrent-Password-27!",
                        session_binding="session-binding",
                    )
                except GoogleWorkspaceError as error:
                    return error.code.value
                return result.outcome

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: execute(), range(2)))

        assert sorted(results) == ["google_user_password_confirmation_used", "updated"]
        assert sum(len(factory.calls) for factory in factories) == 1
        issued_clients = [client for factory in factories for client in factory.clients]
        # The writing factory consumes its client; the losing factory retains its unused one.
        assert len(issued_clients) == 1
        with session_local() as db:
            confirmation = db.get(GoogleWorkspaceUserUpdateConfirmation, confirmation_id)
            assert confirmation is not None
            assert confirmation.status == "succeeded"
            assert confirmation.consumed_at is not None
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
