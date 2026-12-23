from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.db.base import Base
from app.models import GoogleWorkspaceUserStatusConfirmation, User
from app.services.google_workspace_user_change_resolution import (
    TYPED_ACKNOWLEDGEMENT,
    GoogleWorkspaceUserChangeResolutionService,
)
from tests.test_google_workspace_user_creation_postgres import _create_connector

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
@pytest.mark.parametrize("status", ["unknown", "executing"])
def test_postgres_stuck_suspend_is_closed_exactly_once_under_race(status: str) -> None:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    try:
        with session_local() as db:
            connector, actor = _create_connector(db)
            submitted = datetime.now(UTC) - timedelta(hours=1)
            row = GoogleWorkspaceUserStatusConfirmation(
                organization_id=connector.organization_id,
                customer_id=connector.organization.customer_id,
                connector_config_id=connector.id,
                google_customer_id="C-user-create-postgres",
                actor_user_id=actor.id,
                operation="suspend",
                target_google_id="user-1",
                target_primary_email="person@example.invalid",
                expected_suspended=False,
                requested_suspended=True,
                token_digest="a" * 64,
                status=status,
                expires_at=submitted + timedelta(minutes=5),
                consumed_at=submitted,
            )
            db.add(row)
            db.commit()
            row_id, organization_id, actor_id = row.id, connector.organization_id, actor.id

        barrier = threading.Barrier(2)

        def observe(**_: Any) -> Any:
            # Both racers read Google before either one closes the row.
            barrier.wait(timeout=10)
            return SimpleNamespace(
                customer_id="C-user-create-postgres", deletion_time=None, suspended=True
            )

        def resolve(_: int) -> str:
            with session_local() as db:
                user = db.get(User, actor_id)
                assert user is not None
                service = GoogleWorkspaceUserChangeResolutionService(
                    db,
                    SimpleNamespace(  # type: ignore[arg-type]
                        google_workspace_recovery_lockdown=False
                    ),
                    SimpleNamespace(lookup_by_id=observe),  # type: ignore[arg-type]
                    None,
                    SimpleNamespace(),  # type: ignore[arg-type]
                    SimpleNamespace(),  # type: ignore[arg-type]
                )
                try:
                    return service.resolve_unknown(
                        actor=user,
                        organization_id=organization_id,
                        correlation_id=row_id,
                        typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
                    ).status
                except GoogleWorkspaceError as error:
                    return error.code.value

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = sorted(executor.map(resolve, range(2)))

        assert results == ["observed_unattributed", "user_change_resolution_not_available"]
        with session_local() as db:
            closed = db.get(GoogleWorkspaceUserStatusConfirmation, row_id)
            assert closed is not None and closed.status == "reconciled"
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
