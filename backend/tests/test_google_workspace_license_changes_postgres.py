"""LIC-001.2 license-change confirmations on PostgreSQL: constraints and single consumption."""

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
    GoogleWorkspaceLicenseChangeConfirmation,
    User,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_license_changes import GoogleWorkspaceLicenseChangeService
from tests.test_google_workspace_license_changes import (
    PRODUCT,
    STANDARD,
    STARTER,
    TARGET_ID,
    FakeFactory,
    FakeLookup,
    LicenseState,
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


def _service(db: Session, state: LicenseState) -> tuple[Any, FakeFactory]:
    factory = FakeFactory(state)
    service = GoogleWorkspaceLicenseChangeService(
        db,
        factory,  # type: ignore[arg-type]
        FakeLookup(),  # type: ignore[arg-type]
        SimpleNamespace(
            google_workspace_recovery_lockdown=False,
            workspace_tenant_removal_reauthentication_minutes=5,
        ),  # type: ignore[arg-type]
    )
    return service, factory


def _base_row(db: Session) -> tuple[dict[str, Any], Any]:
    connector, actor = _create_connector(db)
    db.commit()
    grant = WorkspaceTenantReauthenticationGrant(
        actor_user_id=actor.id,
        purpose="google_workspace_license_remove:synthetic",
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
        "reauthentication_grant_id": None,
        "google_customer_id": "C-synthetic",
        "target_google_id": TARGET_ID,
        "expected_primary_email": "synthetic@example.invalid",
        "operation": "license_assign",
        "product_id": PRODUCT,
        "sku_id": STARTER,
        "new_sku_id": None,
        "requested_changes_digest": "0" * 64,
        "state_fingerprint": "0" * 64,
        "status": "pending",
        "expires_at": datetime.now(UTC) + timedelta(minutes=5),
    }
    return values, grant


@pytest.mark.parametrize(
    "mutate",
    [
        lambda values, _grant: values.update(operation="license_sync"),
        lambda values, _grant: values.update(status="done"),
        # Reassign needs a distinct destination SKU and a reauthentication grant.
        lambda values, grant: values.update(
            operation="license_reassign", reauthentication_grant_id=grant.id
        ),
        lambda values, grant: values.update(
            operation="license_reassign", new_sku_id=STARTER, reauthentication_grant_id=grant.id
        ),
        lambda values, _grant: values.update(operation="license_reassign", new_sku_id=STANDARD),
        # Assign/remove never carry a destination; remove always needs a grant.
        lambda values, _grant: values.update(new_sku_id=STANDARD),
        lambda values, _grant: values.update(operation="license_remove"),
        lambda values, grant: values.update(reauthentication_grant_id=grant.id),
    ],
    ids=[
        "operation",
        "status",
        "reassign-without-destination",
        "reassign-same-sku",
        "reassign-without-grant",
        "assign-with-destination",
        "remove-without-grant",
        "assign-with-grant",
    ],
)
def test_postgres_check_constraints_reject_invalid_rows(
    pg: sessionmaker[Session], mutate: Callable[[dict[str, Any], Any], None]
) -> None:
    with pg() as db:
        values, grant = _base_row(db)
        mutate(values, grant)
        db.add(
            GoogleWorkspaceLicenseChangeConfirmation(token_digest=uuid4().hex * 2, **values)
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_postgres_valid_rows_and_one_row_per_target(pg: sessionmaker[Session]) -> None:
    with pg() as db:
        values, grant = _base_row(db)
        db.add(GoogleWorkspaceLicenseChangeConfirmation(token_digest="a" * 64, **values))
        db.commit()
        reassign = {
            **values,
            "target_google_id": "100000000000000000002",
            "operation": "license_reassign",
            "new_sku_id": STANDARD,
            "reauthentication_grant_id": grant.id,
        }
        db.add(GoogleWorkspaceLicenseChangeConfirmation(token_digest="b" * 64, **reassign))
        db.commit()
        db.add(GoogleWorkspaceLicenseChangeConfirmation(token_digest="c" * 64, **values))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_postgres_concurrent_execution_consumes_once_and_writes_once(
    pg: sessionmaker[Session],
) -> None:
    with pg() as db:
        connector, actor = _create_connector(db)
        connector.admin_subject_email = "admin@example.com"
        db.commit()
        organization_id = connector.organization_id
        actor_id = actor.id
        service, _ = _service(db, LicenseState(held=set()))
        preview = service.preview(
            actor=actor,
            organization_id=organization_id,
            target_google_id=TARGET_ID,
            operation="license_assign",
            product_id=PRODUCT,
            sku_id=STARTER,
            new_sku_id=None,
            impact_acknowledged=True,
            reauthentication_token=None,
            session_binding=SESSION,
        )

    barrier = threading.Barrier(2)
    factories: list[FakeFactory] = []
    lock = threading.Lock()

    def execute() -> str:
        with pg() as db:
            actor = db.get(User, actor_id)
            assert actor is not None
            service, factory = _service(db, LicenseState(held=set()))
            factory.write_response = {"productId": PRODUCT, "skuId": STARTER}
            with lock:
                factories.append(factory)
            barrier.wait(timeout=10)
            try:
                result = service.execute(
                    actor=actor,
                    organization_id=organization_id,
                    confirmation_token=preview.confirmation_token,
                    typed_confirmation=None,
                    operation="license_assign",
                    product_id=PRODUCT,
                    sku_id=STARTER,
                    new_sku_id=None,
                    impact_acknowledged=True,
                    session_binding=SESSION,
                )
            except GoogleWorkspaceError as error:
                return error.code.value
            return result.outcome

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: execute(), range(2)))

    assert sorted(results) == ["assigned", "license_change_confirmation_used"]
    assert sum(len(factory.write_calls()) for factory in factories) == 1
    with pg() as db:
        row = db.query(GoogleWorkspaceLicenseChangeConfirmation).one()
        assert row.status == "succeeded"
