"""DIR-001.5 user-security write confirmations on PostgreSQL: constraints, single consumption."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.db.base import Base
from app.models import (
    GoogleWorkspaceUserSecurityConfirmation,
    User,
    WorkspaceTenantReauthenticationGrant,
)
from tests.test_google_workspace_user_creation_postgres import _create_connector
from tests.test_google_workspace_user_security_writes import (
    CLIENT_ID,
    TYPED_REVOKE,
    USER_ID,
    SecState,
    build_service,
)

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
SESSION = "session-binding"
PASSWORD = "UserCreationPostgresPassword123!"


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


def _base_row(db: Session) -> dict[str, Any]:
    connector, actor = _create_connector(db)
    db.commit()
    grant = WorkspaceTenantReauthenticationGrant(
        actor_user_id=actor.id,
        purpose="google_workspace_user_security_write",
        token_digest=uuid4().hex + uuid4().hex,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        created_at=datetime.now(UTC),
    )
    db.add(grant)
    db.commit()
    return {
        "organization_id": connector.organization_id,
        "customer_id": connector.organization.customer_id,
        "connector_config_id": connector.id,
        "connector_config_revision": 1,
        "actor_user_id": actor.id,
        "session_binding_digest": "s" * 64,
        "reauthentication_grant_id": grant.id,
        "google_customer_id": "C-synthetic",
        "target_google_id": USER_ID,
        "expected_primary_email": "synthetic.user@example.com",
        "operation": "oauth_app_revoke",
        "item_key": CLIENT_ID,
        "item_claim": CLIENT_ID,
        "item_label": "Synthetic Mail App",
        "state_fingerprint": "0" * 64,
        "status": "pending",
        "expires_at": datetime.now(UTC) + timedelta(minutes=5),
    }


@pytest.mark.parametrize(
    "mutate",
    [
        lambda values: values.update(status="done"),
        lambda values: values.update(operation="backup_codes_invalidate"),
        lambda values: values.update(item_key=""),
        lambda values: values.update(reauthentication_grant_id=None),
    ],
    ids=["status", "operation", "empty-item", "no-reauthentication-grant"],
)
def test_postgres_constraints_reject_invalid_rows(
    pg: sessionmaker[Session], mutate: Callable[[dict[str, Any]], None]
) -> None:
    with pg() as db:
        values = _base_row(db)
        mutate(values)
        db.add(GoogleWorkspaceUserSecurityConfirmation(token_digest=uuid4().hex * 2, **values))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_postgres_one_row_per_user_operation_and_item(pg: sessionmaker[Session]) -> None:
    with pg() as db:
        values = _base_row(db)
        db.add(GoogleWorkspaceUserSecurityConfirmation(token_digest="a" * 64, **values))
        db.commit()
        db.add(
            GoogleWorkspaceUserSecurityConfirmation(
                token_digest="c" * 64,
                **{**values, "item_key": "other-client", "item_claim": "other-client"},
            )
        )
        db.commit()
        # A preserved history row of the same item lives beside the live claim.
        db.add(
            GoogleWorkspaceUserSecurityConfirmation(
                token_digest="d" * 64,
                **{**values, "status": "succeeded", "item_claim": f"{CLIENT_ID}#{uuid4()}"},
            )
        )
        db.commit()
        db.add(GoogleWorkspaceUserSecurityConfirmation(token_digest="b" * 64, **values))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_postgres_concurrent_execution_consumes_once_and_writes_once(
    pg: sessionmaker[Session],
) -> None:
    with pg() as db:
        connector, actor = _create_connector(db)
        db.commit()
        organization_id = connector.organization_id
        actor_id = actor.id
        service, _, _, _ = build_service(db, SecState())
        token = service.reauthenticate(
            actor=actor,
            organization_id=organization_id,
            user_id=USER_ID,
            operation="oauth_app_revoke",
            password=PASSWORD,
            session_binding=SESSION,
        ).reauthentication_token
        preview = service.preview(
            actor=actor,
            organization_id=organization_id,
            user_id=USER_ID,
            operation="oauth_app_revoke",
            item_key=CLIENT_ID,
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
            service, factory, _, _ = build_service(db, SecState())
            with lock:
                factories.append(factory)
            barrier.wait(timeout=10)
            try:
                result = service.execute(
                    actor=actor,
                    organization_id=organization_id,
                    confirmation_token=preview.confirmation_token,
                    typed_confirmation=TYPED_REVOKE,
                    session_binding=SESSION,
                )
            except GoogleWorkspaceError as error:
                return error.code.value
            return result.outcome

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: execute(), range(2)))

    assert sorted(results) == ["revoked", "user_security_write_confirmation_used"]
    assert sum(len(factory.writes()) for factory in factories) == 1
    with pg() as db:
        row = db.query(GoogleWorkspaceUserSecurityConfirmation).one()
        assert row.status == "succeeded"
