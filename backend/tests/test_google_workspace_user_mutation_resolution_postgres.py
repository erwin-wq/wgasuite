from __future__ import annotations

import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.db.base import Base
from app.models import GoogleWorkspaceUserUpdateConfirmation, User
from app.services.google_workspace_mutation_safety import BoundedReconciliationWindow
from app.services.google_workspace_user_mutation_resolution import (
    TYPED_ACKNOWLEDGEMENT,
    GoogleWorkspaceUserMutationResolutionService,
)
from tests.test_google_workspace_user_creation_postgres import _create_connector
from tests.test_google_workspace_user_delete_postgres import LOCAL_PASSWORD, delete_service

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")


def _barrier_lookup(service: Any, barrier: threading.Barrier) -> None:
    """Make both racers observe Google before either one closes the confirmation."""

    lookup = service.user_updates.user_lookup
    original: Callable[..., Any] = lookup.lookup_by_id

    def observed(**kwargs: Any) -> Any:
        # Neither path calls resolve_mutable_target; the by-ID read is the observation.
        barrier.wait(timeout=10)
        return original(**kwargs)

    lookup.lookup_by_id = observed


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
@pytest.mark.parametrize("second_racer", ["platform_resolution", "original_reconcile"])
def test_postgres_unknown_delete_is_closed_exactly_once_under_race(second_racer: str) -> None:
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
            service, _ = delete_service(db, [])
            token = service.reauthenticate(
                actor=actor,
                organization_id=organization_id,
                target_google_id="user-1",
                password=LOCAL_PASSWORD,
                session_binding="session-binding",
            ).reauthentication_token
            preview = service.preview(
                actor=actor,
                organization_id=organization_id,
                target_google_id="user-1",
                reason="offboarding",
                data_impact_acknowledged=True,
                reauthentication_token=token,
                session_binding="session-binding",
            )
            confirmation = db.query(GoogleWorkspaceUserUpdateConfirmation).one()
            # The single write timed out: unknown outcome.
            confirmation.status = "unknown"
            confirmation.consumed_at = datetime.now(UTC)
            db.commit()
            confirmation_id = confirmation.id

        barrier = threading.Barrier(2)

        def platform_resolution() -> str:
            with session_local() as db:
                user = db.get(User, actor_id)
                assert user is not None
                delete, _ = delete_service(db, [])
                _barrier_lookup(delete, barrier)
                resolver = GoogleWorkspaceUserMutationResolutionService(
                    db,
                    SimpleNamespace(  # type: ignore[arg-type]
                        google_workspace_recovery_lockdown=False
                    ),
                    delete,
                    SimpleNamespace(),  # type: ignore[arg-type]
                )
                try:
                    return resolver.resolve(
                        actor=user,
                        organization_id=organization_id,
                        correlation_id=confirmation_id,
                        typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
                    ).final_status
                except GoogleWorkspaceError as error:
                    return error.code.value

        def original_reconcile() -> str:
            with session_local() as db:
                user = db.get(User, actor_id)
                assert user is not None
                delete, _ = delete_service(db, [])
                delete.reconciliation_window = BoundedReconciliationWindow(
                    poll_delays=(0.0,), sleeper=lambda _seconds: None
                )
                _barrier_lookup(delete, barrier)
                try:
                    return delete.reconcile(
                        actor=user,
                        organization_id=organization_id,
                        confirmation_token=preview.confirmation_token,
                        reason="offboarding",
                        data_impact_acknowledged=True,
                    ).status
                except GoogleWorkspaceError as error:
                    return error.code.value

        racers = [
            platform_resolution,
            platform_resolution if second_racer == "platform_resolution" else original_reconcile,
        ]
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda racer: racer(), racers))

        losers = {
            "google_user_mutation_resolution_not_available",
            "google_user_delete_reconciliation_not_available",
        }
        winners = [result for result in results if result not in losers]
        assert len(winners) == 1, results
        assert winners[0] in {"failed", "observed_not_deleted"}
        with session_local() as db:
            closed = db.get(GoogleWorkspaceUserUpdateConfirmation, confirmation_id)
            assert closed is not None
            assert closed.status == "failed"  # the target stayed active in the fake directory
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
